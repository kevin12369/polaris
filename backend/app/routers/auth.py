"""认证与租户管理路由。"""
from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user
from ..models import Company, KbArticle, Ticket, User, utcnow
from ..rate_limit import BackoffLimiter, WindowLimiter
from ..schemas import LoginIn, MemberCreateIn, RegisterIn, TokenOut
from ..security import create_access_token, hash_password, verify_password

router = APIRouter(prefix="/api/auth", tags=["auth"])

# 登录：IP 与邮箱双维度计数，连续失败 3 次起指数退避（5s → 10s → 20s → … 封顶 15 分钟），
# 距最后一次失败超过 15 分钟计数归零。成功登录立即清零，正常用户偶尔输错不会被锁。
_login_limiter = BackoffLimiter()
# 注册：按 IP 每小时最多 5 次。防的是「用注册接口批量探测邮箱是否存在」的枚举成本。
_register_limiter = WindowLimiter(limit=5, window=3600.0)


def _client_ip(request: Request) -> str:
    """
    取客户端 IP。

    信任反代注入的 X-Forwarded-For 首段（自托管部署前置 Nginx 是文档推荐的形态）；
    未配反代时回落到直连地址。注意：直连部署时该头可被伪造 —— 这正是文档中
    「应用层限流 + Nginx limit_req 双层」的原因之一，两层互为兜底。
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _slugify(name: str) -> str:
    """
    生成企业空间 slug。

    中文名转拼音不可靠，改用 hash 短码保证唯一。
    注意：不能只用秒级时间戳 —— 同一秒内注册两家公司会撞唯一约束。
    这里用 uuid 前 6 位，冲突概率可忽略。
    """
    base = re.sub(r"[^a-zA-Z0-9]+", "-", name).strip("-").lower()
    if not base:
        base = "company"
    return f"{base[:24]}-{uuid.uuid4().hex[:8]}"


@router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterIn, request: Request, db: Session = Depends(get_db)):
    """
    自助注册 = 新建一个租户空间 + 第一个管理员。
    小公司点开链接即可开通，无需人工介入。

    防枚举说明（issue #17）：响应里**不区分**「邮箱已存在」和「企业名已存在」，
    两者走同一条 409 文案 —— 攻击者探测某个邮箱时无法从响应确认它是否注册过。
    这是无邮件服务部署形态下的诚实边界：状态码层面的区分无法完全消除，
    但配合按 IP 限速（每小时 5 次），批量枚举的成本被抬到不划算。
    接入邮件服务后可升级为「已存在时发提醒邮件」的方案（见 issue #17 讨论）。
    """
    wait = _register_limiter.hit(f"ip:{_client_ip(request)}")
    if wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "注册尝试过于频繁，请一小时后再试",
            headers={"Retry-After": str(int(wait) + 1)},
        )

    email = payload.email.lower().strip()
    email_exists = db.execute(
        select(User).where(func.lower(User.email) == email)
    ).scalar_one_or_none()

    company_name = payload.company_name.strip()
    name_exists = db.execute(
        select(Company).where(func.lower(Company.name) == company_name.lower())
    ).scalar_one_or_none()

    if email_exists or name_exists:
        # 冲突文案统一：不告诉调用方具体是哪一项冲突
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "注册信息无法使用：邮箱或企业名称已被占用。"
            "请换一个重试、直接登录，或联系管理员加入现有空间",
        )

    company = Company(
        name=company_name,
        slug=_slugify(payload.company_name),
        industry=payload.industry,
        plan="trial",
        seats=10,
    )
    db.add(company)
    db.flush()

    try:
        pwd_hash = hash_password(payload.password)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))

    user = User(
        company_id=company.id,
        email=email,
        name=payload.name.strip(),
        password_hash=pwd_hash,
        role="admin",
    )
    db.add(user)
    db.flush()

    token = create_access_token(user.id, company.id, user.role)
    return TokenOut(
        access_token=token,
        user=user,
        company=company,
    )


@router.post("/login", response_model=TokenOut)
def login(payload: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip = _client_ip(request)
    email = payload.email.lower().strip()

    # 双维度都查：任意一个维度处于退避期就整体拒绝（issue #16）
    wait = max(
        _login_limiter.retry_after(f"ip:{ip}"),
        _login_limiter.retry_after(f"email:{email}"),
    )
    if wait > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "登录尝试过于频繁，请稍后再试",
            headers={"Retry-After": str(int(wait) + 1)},
        )

    user = db.execute(select(User).where(func.lower(User.email) == email)).scalar_one_or_none()
    ok = user is not None and user.active and verify_password(payload.password, user.password_hash)
    if not ok:
        _login_limiter.record_failure(f"ip:{ip}")
        _login_limiter.record_failure(f"email:{email}")
        # 文案保持与邮箱是否存在无关 —— 不泄露账号信息
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "邮箱或密码不正确")

    _login_limiter.record_success(f"ip:{ip}")
    _login_limiter.record_success(f"email:{email}")
    token = create_access_token(user.id, user.company_id, user.role)
    return TokenOut(access_token=token, user=user, company=user.company)


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    return {
        "user": {"id": user.id, "name": user.name, "email": user.email, "role": user.role},
        "company": {
            "id": user.company.id,
            "name": user.company.name,
            "slug": user.company.slug,
            "industry": user.company.industry,
            "plan": user.company.plan,
        },
    }


@router.post("/members")
def create_member(payload: MemberCreateIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """管理员邀请坐席。"""
    if user.role != "admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "仅管理员可添加成员")
    email = payload.email.lower().strip()
    exists = db.execute(
        select(User).where(func.lower(User.email) == email, User.company_id == user.company_id)
    ).scalar_one_or_none()
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "该邮箱已是团队成员")
    try:
        pwd_hash = hash_password(payload.password)
    except ValueError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    member = User(
        company_id=user.company_id,
        email=email,
        name=payload.name.strip(),
        password_hash=pwd_hash,
        role=payload.role if payload.role in ("admin", "agent") else "agent",
    )
    db.add(member)
    db.flush()
    return {"id": member.id, "name": member.name, "email": member.email, "role": member.role}


@router.get("/members")
def list_members(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    members = db.execute(select(User).where(User.company_id == user.company_id)).scalars().all()
    return [
        {"id": m.id, "name": m.name, "email": m.email, "role": m.role, "active": m.active}
        for m in members
    ]


@router.get("/overview")
def trial_overview(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """新租户落地引导页用的数据概览。"""
    cid = user.company_id
    tickets = db.execute(select(func.count(Ticket.id)).where(Ticket.company_id == cid)).scalar_one()
    articles = db.execute(
        select(func.count(KbArticle.id)).where(KbArticle.company_id == cid)
    ).scalar_one()
    return {"tickets": tickets, "articles": articles, "seats": user.company.seats, "plan": user.company.plan}
