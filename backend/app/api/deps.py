"""请求依赖：单业务库 TenantSession、控制面会话、当前账号与租户上下文。"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlmodel import Session

from app.control import crud as control_crud
from app.control.db import control_engine, get_control_session
from app.control.models import PlatformUser, Tenant, TenantMembership
from app.core.db import engine as business_engine
from app.core.security import SESSION_COOKIE_NAME, SessionData, read_session_token
from app.models import User
from app.tenancy import TenantSession


def _session_data(request: Request) -> SessionData:
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未认证")
    data = read_session_token(token)
    if data is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    return data


def _platform_user(session: Session, data: SessionData) -> PlatformUser:
    platform_user = control_crud.get_platform_user_by_id(session, data.user_id)
    if platform_user is None or platform_user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    if data.session_version != platform_user.session_version:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    return platform_user


def _request_id(request: Request) -> str | None:
    return request.headers.get("X-Request-ID")


def get_db(request: Request) -> Generator[TenantSession]:
    """为当前会话租户构造 TenantSession；平台会话不得读写业务明细。"""
    data = _session_data(request)
    with Session(control_engine) as control:
        platform_user = _platform_user(control, data)
        if data.tenant_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="平台账号不能读写业务数据",
            )
        tenant = control_crud.get_tenant(control, data.tenant_id)
        if tenant is None or tenant.status == "deleted":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="租户不存在"
            )
        if tenant.status != "active":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="租户已停用"
            )
        membership = control_crud.get_membership(
            control, platform_user.id, data.tenant_id
        )
        if (
            membership is None
            or membership.status != "active"
            or data.membership_version != membership.membership_version
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="租户访问已失效"
            )
        operator = platform_user.username
        tenant_id = data.tenant_id

    with TenantSession(
        business_engine,
        tenant_id=tenant_id,
        operator=operator,
        request_id=_request_id(request),
    ) as session:
        yield session


SessionDep = Annotated[TenantSession, Depends(get_db)]
ControlSessionDep = Annotated[Session, Depends(get_control_session)]


@dataclass(frozen=True)
class TenantContext:
    user: User
    platform_user: PlatformUser
    tenant: Tenant
    membership: TenantMembership

    @property
    def member_id(self) -> uuid.UUID:
        return self.membership.member_id

    @property
    def id(self) -> uuid.UUID:
        return self.user.id

    @property
    def username(self) -> str:
        return self.user.username


def _context_for(
    session: TenantSession, platform_user: PlatformUser, data: SessionData
) -> TenantContext:
    if data.tenant_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="平台账号不能读写业务数据"
        )
    with Session(control_engine) as control:
        tenant = control_crud.get_tenant(control, data.tenant_id)
        membership = control_crud.get_membership(
            control, platform_user.id, data.tenant_id
        )
        if tenant is None or tenant.status == "deleted":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, detail="租户不存在"
            )
        if (
            tenant is None
            or tenant.status != "active"
            or membership is None
            or membership.status != "active"
            or data.membership_version is None
            or data.membership_version != membership.membership_version
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="租户访问已失效"
            )
        user = session.get(User, platform_user.id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="租户访问已失效"
            )
        return TenantContext(
            user=user,
            platform_user=platform_user,
            tenant=tenant,
            membership=membership,
        )


def get_current_context(request: Request, session: SessionDep) -> TenantContext:
    data = _session_data(request)
    with Session(control_engine) as control:
        platform_user = _platform_user(control, data)
        return _context_for(session, platform_user, data)


CurrentContext = Annotated[TenantContext, Depends(get_current_context)]


CurrentUser = CurrentContext


@dataclass(frozen=True)
class PlatformContext:
    platform_user: PlatformUser
    request_id: str | None


def get_platform_context(request: Request) -> PlatformContext:
    data = _session_data(request)
    with Session(control_engine) as control:
        platform_user = _platform_user(control, data)
        if not platform_user.is_platform_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="需要平台管理员权限"
            )
        return PlatformContext(
            platform_user=platform_user, request_id=_request_id(request)
        )


PlatformContextDep = Annotated[PlatformContext, Depends(get_platform_context)]


def require_roles(*allowed: str) -> Callable[[TenantContext], TenantContext]:
    """路由依赖：当前租户角色必须命中白名单，否则 403。"""

    def dependency(context: CurrentContext) -> TenantContext:
        if context.membership.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="当前租户角色无此权限"
            )
        return context

    return dependency
