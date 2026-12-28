"""限流模块单元测试（纯逻辑，无需启动服务）。

用法：
    python tests/test_rate_limit.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.rate_limit import BackoffLimiter, WindowLimiter


class FakeClock:
    """可手动推进的时钟，注入 limiter 以便测试退避与窗口行为。"""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ------------------------------------------------------------------
# BackoffLimiter：登录指数退避
# ------------------------------------------------------------------

def test_below_threshold_no_lock():
    clock = FakeClock()
    lim = BackoffLimiter(clock=clock)
    for _ in range(2):  # 阈值 3，两次失败不锁
        lim.record_failure("k")
    assert lim.retry_after("k") == 0.0


def test_lock_starts_at_threshold():
    clock = FakeClock()
    lim = BackoffLimiter(clock=clock)
    for _ in range(3):
        lim.record_failure("k")
    assert lim.retry_after("k") > 0.0


def test_backoff_grows_exponentially():
    clock = FakeClock()
    lim = BackoffLimiter(threshold=3, backoff_base=5.0, clock=clock)
    for _ in range(3):
        lim.record_failure("k")
    assert 4.0 < lim.retry_after("k") <= 5.0  # 第 3 次：5s
    clock.advance(6.0)  # 等过退避期后再失败
    lim.record_failure("k")
    assert 9.0 < lim.retry_after("k") <= 10.0  # 第 4 次：10s
    clock.advance(11.0)
    lim.record_failure("k")
    assert 19.0 < lim.retry_after("k") <= 20.0  # 第 5 次：20s


def test_backoff_is_capped():
    clock = FakeClock()
    lim = BackoffLimiter(threshold=3, backoff_base=5.0, backoff_cap=900.0, clock=clock)
    for _ in range(20):  # 远超阈值
        lim.record_failure("k")
    assert lim.retry_after("k") <= 900.0


def test_lock_expires_then_can_retry():
    clock = FakeClock()
    lim = BackoffLimiter(threshold=3, backoff_base=5.0, clock=clock)
    for _ in range(3):
        lim.record_failure("k")
    clock.advance(6.0)  # 5s 退避期已过
    assert lim.retry_after("k") == 0.0


def test_counter_resets_after_window():
    clock = FakeClock()
    lim = BackoffLimiter(threshold=3, reset_window=900.0, clock=clock)
    for _ in range(2):
        lim.record_failure("k")
    clock.advance(901.0)  # 超过 reset_window，慢速攻击不累积
    lim.record_failure("k")
    assert lim.retry_after("k") == 0.0  # 计数从 1 重新开始，未到阈值


def test_success_resets_counter():
    clock = FakeClock()
    lim = BackoffLimiter(threshold=3, clock=clock)
    lim.record_failure("k")
    lim.record_failure("k")
    lim.record_success("k")
    lim.record_failure("k")
    assert lim.retry_after("k") == 0.0


def test_keys_are_independent():
    clock = FakeClock()
    lim = BackoffLimiter(clock=clock)
    for _ in range(5):
        lim.record_failure("a")
    assert lim.retry_after("a") > 0.0
    assert lim.retry_after("b") == 0.0  # 换一个 key（换 IP / 换邮箱）不连带


def test_old_entries_swept_when_over_capacity():
    clock = FakeClock()
    lim = BackoffLimiter(threshold=1, reset_window=900.0, max_entries=10, clock=clock)
    for i in range(15):
        lim.record_failure(f"u{i}")
        clock.advance(0.001)
    # 前 5 条早已过期，record_failure 触发 sweep 后应被清理
    clock.advance(901.0)
    lim.record_failure("new")
    assert len(lim._state) <= 11  # 过期条目被清掉，内存不无限增长


# ------------------------------------------------------------------
# WindowLimiter：注册固定窗口
# ------------------------------------------------------------------

def test_window_allows_up_to_limit():
    clock = FakeClock()
    lim = WindowLimiter(limit=5, window=3600.0, clock=clock)
    for _ in range(5):
        assert lim.hit("ip") == 0.0
    assert lim.hit("ip") > 0.0  # 第 6 次被拒


def test_window_resets_after_period():
    clock = FakeClock()
    lim = WindowLimiter(limit=5, window=3600.0, clock=clock)
    for _ in range(6):
        lim.hit("ip")
    clock.advance(3601.0)  # 新窗口
    assert lim.hit("ip") == 0.0


def test_window_keys_independent():
    clock = FakeClock()
    lim = WindowLimiter(limit=1, window=3600.0, clock=clock)
    assert lim.hit("ip1") == 0.0
    assert lim.hit("ip1") > 0.0
    assert lim.hit("ip2") == 0.0  # 不同 IP 互不影响


if __name__ == "__main__":
    failures = []
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  PASS  {name}")
            except AssertionError as e:
                failures.append(name)
                print(f"  FAIL  {name}: {e}")
            except Exception as e:  # noqa: BLE001
                failures.append(name)
                print(f"  ERROR {name}: {e!r}")
    print()
    if failures:
        print(f"❌ {len(failures)} 个用例失败: {', '.join(failures)}")
        raise SystemExit(1)
    print("✅ 全部通过")
