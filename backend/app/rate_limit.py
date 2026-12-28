"""应用层限流：登录指数退避 + 注册固定窗口。

为什么是内存实现而不是 Redis：
    polaris 的定位是纯离线自托管、单容器部署，引入 Redis 违背「零外部服务」的约定。
    单进程内用 dict + Lock 即可（FastAPI 对同步端点跑线程池，必须加锁）。
    局限：多 worker / 多实例部署时各进程独立计数，防护强度按实例数稀释 ——
    此时应在反代层叠加 Nginx limit_req 兜底（docs/API.md 已有说明）。

设计要点：
    - 只对「失败」计数。成功登录立即清零，正常用户偶尔输错不会被锁。
    - 指数退避：连续失败达到阈值后，再次尝试需等待 base * 2^(超出次数) 秒，封顶 cap。
    - 计数窗口：距最后一次失败超过 reset_window 秒后计数归零 —— 攻击者慢速尝试无法累积。
    - 定期清理过期条目，长期运行内存不会无限增长。
"""
from __future__ import annotations

import threading
import time


class BackoffLimiter:
    """按 key 的失败计数 + 指数退避锁定。

    典型 key：`ip:<地址>`、`email:<规范化的邮箱>` —— 登录时两个维度同时计数，
    攻击者换 IP 打同一个邮箱、或换邮箱打同一个 IP 都会被单独卡住。
    """

    def __init__(
        self,
        *,
        threshold: int = 3,
        backoff_base: float = 5.0,
        backoff_cap: float = 900.0,
        reset_window: float = 900.0,
        max_entries: int = 10_000,
        clock=time.monotonic,
    ) -> None:
        self._threshold = threshold
        self._backoff_base = backoff_base
        self._backoff_cap = backoff_cap
        self._reset_window = reset_window
        self._max_entries = max_entries
        self._clock = clock
        # key -> (连续失败次数, 最近一次失败时刻)
        self._state: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def retry_after(self, key: str) -> float:
        """该 key 当前还需等待的秒数；0.0 表示可立即尝试。"""
        now = self._clock()
        with self._lock:
            entry = self._state.get(key)
            if entry is None:
                return 0.0
            count, last = entry
            if now - last > self._reset_window:
                return 0.0  # 窗口已过，计数事实上归零
            if count < self._threshold:
                return 0.0
            lock_seconds = min(
                self._backoff_base * (2 ** (count - self._threshold)),
                self._backoff_cap,
            )
            remaining = lock_seconds - (now - last)
            return max(0.0, remaining)

    def record_failure(self, key: str) -> None:
        now = self._clock()
        with self._lock:
            entry = self._state.get(key)
            count = 0
            if entry is not None:
                prev_count, last = entry
                if now - last <= self._reset_window:
                    count = prev_count
            self._state[key] = (count + 1, now)
            if len(self._state) > self._max_entries:
                self._sweep(now)

    def record_success(self, key: str) -> None:
        """成功即清零。"""
        with self._lock:
            self._state.pop(key, None)

    def _sweep(self, now: float) -> None:
        """超容量时先清过期条目；仍超限则丢最旧的（单窗口内涌入大量不同 key 的极端情况）。"""
        expired = [k for k, (_, last) in self._state.items() if now - last > self._reset_window]
        for k in expired:
            self._state.pop(k, None)
        if len(self._state) > self._max_entries:
            oldest = sorted(self._state.items(), key=lambda kv: kv[1][1])
            for k, _ in oldest[: len(self._state) - self._max_entries]:
                self._state.pop(k, None)


class WindowLimiter:
    """固定窗口计数限流（用于注册这类没有「成功清零」语义的端点）。"""

    def __init__(
        self,
        *,
        limit: int,
        window: float,
        max_entries: int = 10_000,
        clock=time.monotonic,
    ) -> None:
        self._limit = limit
        self._window = window
        self._max_entries = max_entries
        self._clock = clock
        # key -> (窗口内次数, 窗口起点)
        self._state: dict[str, tuple[int, float]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> float:
        """登记一次尝试。返回 0.0 表示放行；>0 为需等待的秒数。"""
        now = self._clock()
        with self._lock:
            entry = self._state.get(key)
            if entry is None or now - entry[1] >= self._window:
                self._state[key] = (1, now)
                return 0.0
            count, window_start = entry
            count += 1
            self._state[key] = (count, window_start)
            if count > self._limit:
                wait = self._window - (now - window_start)
                if len(self._state) > self._max_entries:
                    for k, (c, ws) in list(self._state.items()):
                        if now - ws >= self._window:
                            self._state.pop(k)
                return max(0.0, wait)
            return 0.0
