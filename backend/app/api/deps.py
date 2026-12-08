"""请求依赖：租户业务库会话、控制面会话、当前账号与租户上下文。"""

from collections.abc import Callable, Generator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlmodel import Session

from app.control import crud as control_crud
from app.control.db import control_engine, get_control_session
from app.control.models import PlatformUser, Tenant, TenantMembership
from app.core.security import SESSION_COOKIE_NAME, SessionData, read_session_token
from app.models import User
from app.tenancy import registry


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


def get_db(request: Request) -> Generator[Session]:
    """按会话 Cookie 的 ``tid`` 选择租户业务库；未选租户视为未认证。"""
    data = _session_data(request)
    if data.tenant_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="尚未选择租户"
        )
    with Session(control_engine) as control:
        tenant = control_crud.get_tenant(control, data.tenant_id)
        if tenant is None or tenant.status != "active":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="租户不可用"
            )
        db_name = tenant.db_name
    try:
        engine = registry.get(db_name)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="租户不可用"
        ) from None
    with Session(engine) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_db)]
ControlSessionDep = Annotated[Session, Depends(get_control_session)]


@dataclass(frozen=True)
class TenantContext:
    user: User
    platform_user: PlatformUser
    tenant: Tenant
    membership: TenantMembership


def _context_for(
    session: Session, platform_user: PlatformUser, data: SessionData
) -> TenantContext:
    if platform_user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="账号已停用"
        )
    if (
        data.session_version is None
        or data.session_version != platform_user.session_version
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
        )
    if data.tenant_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="尚未选择租户"
        )
    with Session(control_engine) as control:
        tenant = control_crud.get_tenant(control, data.tenant_id)
        membership = control_crud.get_membership(
            control, platform_user.id, data.tenant_id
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
                status_code=status.HTTP_401_UNAUTHORIZED, detail="租户访问已失效"
            )
        user = session.get(User, platform_user.id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="租户访问已失效"
            )
        # 已关联镜像必须与 membership 指向同一成员，防止跨租户串号；
        # 未关联（owner_member_id 为空）是历史/待修复状态，交由端点按 422 处理。
        if (
            user.owner_member_id is not None
            and user.owner_member_id != membership.member_id
        ):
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
        platform_user = control_crud.get_platform_user_by_id(control, data.user_id)
        if platform_user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="会话无效或已过期"
            )
        return _context_for(session, platform_user, data)


CurrentContext = Annotated[TenantContext, Depends(get_current_context)]


def get_current_user(context: CurrentContext) -> User:
    """会话 Cookie 认证依赖（R12）：返回当前租户业务库的 user 镜像。"""
    return context.user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_roles(*allowed: str) -> Callable[[TenantContext], TenantContext]:
    """路由依赖：当前租户角色必须命中白名单，否则 403。"""

    def dependency(context: CurrentContext) -> TenantContext:
        if context.membership.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail="当前租户角色无此权限"
            )
        return context

    return dependency
