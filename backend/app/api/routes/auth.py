"""认证路由（R12 + 多租户 D3/D4）：控制库登录、选租户、切换、改密。

- 登录：控制库校验账号密码；单租户直接签发业务 Cookie；多租户返回租户列表
  并只签发“待选租户”Cookie，不直接给业务 Cookie。
- 切换：``POST /api/auth/switch-tenant`` 校验 active membership 后重签 Cookie。
- Cookie 载荷：``uid`` + ``tid`` + ``sv``（账号会话版本）+ ``mv``（成员关系版本）。
- 改密：更新控制库哈希并递增 ``sv``，旧 Cookie 立即失效。
"""

import logging
import re
import time
import uuid

from fastapi import APIRouter, HTTPException, Request, Response, status
from pwdlib.exceptions import UnknownHashError
from pydantic import BaseModel, field_validator
from sqlmodel import Session

from app.api.deps import ControlSessionDep, CurrentContext
from app.control import crud as control_crud
from app.control.models import PlatformUser, TenantMembership
from app.core.security import (
    PASSWORD_TOO_LONG_MESSAGE,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
    SessionData,
    check_password_policy,
    create_session_token,
    password_too_long,
    read_session_token,
    verify_password,
)
from app.models import User

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)

PASSWORD_POLICY_MESSAGE = "密码至少 10 位且须含数字或符号"


class LoginIn(BaseModel):
    username: str
    password: str


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _policy(cls, value: str) -> str:
        if password_too_long(value):
            raise ValueError(PASSWORD_TOO_LONG_MESSAGE)
        if not check_password_policy(value):
            raise ValueError(PASSWORD_POLICY_MESSAGE)
        return value


class TenantChoice(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    role: str


class UserPublic(BaseModel):
    id: uuid.UUID
    username: str
    owner_member_id: uuid.UUID | None
    tenant_id: uuid.UUID | None = None
    tenant_slug: str | None = None
    tenant_name: str | None = None
    role: str | None = None

    @classmethod
    def of(
        cls,
        user: User,
        tenant_id: uuid.UUID | None = None,
        tenant_slug: str | None = None,
        tenant_name: str | None = None,
        role: str | None = None,
    ) -> UserPublic:
        return cls(
            id=user.id,
            username=user.username,
            owner_member_id=None,
            tenant_id=tenant_id,
            tenant_slug=tenant_slug,
            tenant_name=tenant_name,
            role=role,
        )

    @classmethod
    def for_membership(
        cls,
        platform_user: PlatformUser,
        membership: TenantMembership,
        tenant_slug: str,
        tenant_name: str,
    ) -> UserPublic:
        return cls(
            id=platform_user.id,
            username=platform_user.username,
            owner_member_id=membership.member_id,
            tenant_id=membership.tenant_id,
            tenant_slug=tenant_slug,
            tenant_name=tenant_name,
            role=membership.role,
        )


class TenantSelection(BaseModel):
    requires_tenant_selection: bool = True
    tenants: list[TenantChoice]


class SwitchTenantIn(BaseModel):
    tenant_id: uuid.UUID


def _set_session_cookie(response: Response, token: str) -> None:
    """写会话 Cookie：HttpOnly、SameSite=Lax（R12）；生产环境补 Secure。"""
    response.set_cookie(
        SESSION_COOKIE_NAME,
        token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
    )


def _require_payload(request: Request) -> SessionData:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未认证")
    payload = read_session_token(token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    return payload


def _platform_user_for_payload(session: Session, payload: SessionData) -> PlatformUser:
    user = control_crud.get_platform_user_by_id(session, payload.user_id)
    if (
        user is None
        or user.status != "active"
        or payload.session_version is None
        or payload.session_version != user.session_version
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    return user


_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9-]{1,64}")


def _safe_request_id(request: Request) -> str:
    """只接受 ``^[A-Za-z0-9-]{1,64}$`` 的客户端 X-Request-ID，否则回退服务端生成。

    客户端头直接入日志会把 ``user_id=`` 之类的片段注进日志行，绕过 AC-L6 的
    key 白名单，因此不合规一律丢弃并改用服务端 request_id。
    """
    candidate = request.headers.get("X-Request-ID", "")
    if _REQUEST_ID_PATTERN.fullmatch(candidate):
        return candidate
    return uuid.uuid4().hex


def _log_auth_failed(request: Request, started: float) -> None:
    """登录失败审计日志：只记录白名单字段，不落任何凭据（AC-L6）。"""
    request_id = _safe_request_id(request)
    duration_ms = max(0, int((time.perf_counter() - started) * 1000))
    logger.warning(
        "event=auth_failed request_id=%s status_code=%d duration_ms=%d "
        "method=%s path=%s",
        request_id,
        status.HTTP_400_BAD_REQUEST,
        duration_ms,
        request.method,
        request.url.path,
        extra={
            "request_id": request_id,
            "event": "auth_failed",
            "status_code": status.HTTP_400_BAD_REQUEST,
            "duration_ms": duration_ms,
            "method": request.method,
            "path": request.url.path,
        },
    )


@router.post("/login", response_model=UserPublic | TenantSelection)
def login(
    payload: LoginIn,
    session: ControlSessionDep,
    response: Response,
    request: Request,
) -> UserPublic | TenantSelection:
    """登录（R12/D3）：控制库校验；多租户先返回租户列表。"""
    started = time.perf_counter()
    platform_user = control_crud.authenticate(
        session, payload.username, payload.password
    )
    if platform_user is None:
        _log_auth_failed(request, started)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="用户名或密码错误"
        )
    memberships = control_crud.active_memberships(session, platform_user.id)
    if not memberships and not platform_user.is_platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="该账号未加入任何租户"
        )
    if len(memberships) == 1:
        membership, tenant = memberships[0]
        _set_session_cookie(
            response,
            create_session_token(
                platform_user.id,
                tenant.id,
                platform_user.session_version,
                membership.membership_version,
            ),
        )
        return UserPublic.for_membership(
            platform_user, membership, tenant.slug, tenant.name
        )
    _set_session_cookie(
        response,
        create_session_token(
            platform_user.id, None, platform_user.session_version, None
        ),
    )
    return TenantSelection(
        tenants=[
            TenantChoice(
                id=tenant.id, slug=tenant.slug, name=tenant.name, role=membership.role
            )
            for membership, tenant in memberships
        ]
    )


@router.post("/switch-tenant", response_model=UserPublic)
def switch_tenant(
    payload: SwitchTenantIn,
    request: Request,
    session: ControlSessionDep,
    response: Response,
) -> UserPublic:
    """切换租户（D3）：只接受当前账号的 active membership；不回落默认租户。"""
    session_payload = _require_payload(request)
    platform_user = _platform_user_for_payload(session, session_payload)
    membership = control_crud.get_membership(
        session, platform_user.id, payload.tenant_id
    )
    tenant = control_crud.get_tenant(session, payload.tenant_id)
    if tenant is None or tenant.status == "deleted":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="租户不存在")
    if membership is None or membership.status != "active" or tenant.status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="无权访问该租户"
        )
    _set_session_cookie(
        response,
        create_session_token(
            platform_user.id,
            tenant.id,
            platform_user.session_version,
            membership.membership_version,
        ),
    )
    return UserPublic.for_membership(
        platform_user, membership, tenant.slug, tenant.name
    )


@router.get("/tenants", response_model=list[TenantChoice])
def list_tenants(request: Request, session: ControlSessionDep) -> list[TenantChoice]:
    """当前账号可切换的 active 租户列表（选租户页与切换菜单共用）。"""
    payload = _require_payload(request)
    platform_user = _platform_user_for_payload(session, payload)
    return [
        TenantChoice(
            id=tenant.id, slug=tenant.slug, name=tenant.name, role=membership.role
        )
        for membership, tenant in control_crud.active_memberships(
            session, platform_user.id
        )
    ]


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    """登出（R12）：清除会话 Cookie。"""
    response.delete_cookie(SESSION_COOKIE_NAME, httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/users/me", response_model=UserPublic)
def read_me(context: CurrentContext) -> UserPublic:
    """当前登录用户与租户（R12 认证例外断言的受保护哨兵端点）。

    ``owner_member_id`` 为兼容字段，值只取 ``tenant_membership.member_id``。
    """
    return UserPublic.for_membership(
        context.platform_user,
        context.membership,
        context.tenant.slug,
        context.tenant.name,
    )


@router.post("/password", response_model=UserPublic)
def change_password(
    payload: ChangePasswordIn,
    session: ControlSessionDep,
    context: CurrentContext,
) -> UserPublic:
    """改密（R12）：控制库校验旧密码；递增 sv 使旧 Cookie 立即失效。"""
    plain_user = control_crud.get_platform_user_by_id(session, context.platform_user.id)
    if plain_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    try:
        verified, _ = verify_password(payload.old_password, plain_user.hashed_password)
    except UnknownHashError, ValueError:
        verified = False
    if not verified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="旧密码错误"
        )
    control_crud.update_password(session, plain_user, payload.new_password)
    return UserPublic.for_membership(
        context.platform_user,
        context.membership,
        context.tenant.slug,
        context.tenant.name,
    )
