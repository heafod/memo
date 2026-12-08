"""多租户测试辅助：单业务库内建第二租户、账号与成员关系。

生产路径只有默认租户迁移与成员邀请；测试需要独立的第二账号 / 第二租户，
这里集中处理 ``platform_user`` + ``tenant_membership`` + 全局 ``user`` 镜像，
并显式携带 tenant_id，避免各用例重复拼装表。
"""

from __future__ import annotations

import uuid

from sqlalchemy import Engine
from sqlmodel import Session, select

from app.control.bootstrap import SENTINEL_PASSWORD_HASH
from app.control.db import control_engine
from app.control.models import PlatformUser, Tenant, TenantMembership
from app.core.db import engine
from app.core.security import get_password_hash
from app.models import User
from app.tenancy import TenantSession, default_tenant_id


def default_tenant() -> Tenant:
    with Session(control_engine) as session:
        tenant = session.exec(select(Tenant).where(Tenant.slug == "default")).one()
        session.expunge(tenant)
        return tenant


def create_tenant(*, slug: str, name: str) -> Tenant:
    with Session(control_engine) as session:
        tenant = Tenant(slug=slug, name=name)
        session.add(tenant)
        session.commit()
        session.refresh(tenant)
        session.expunge(tenant)
        return tenant


def tenant_session(
    tenant_id: uuid.UUID | None = None, business_engine: Engine | None = None
) -> TenantSession:
    """测试直连业务库时同样走 TenantSession，自动填充/过滤 tenant_id。"""
    return TenantSession(
        business_engine or engine,
        tenant_id=tenant_id or default_tenant_id(),
        operator="tests",
    )


def create_account(
    *,
    password: str,
    member_id: uuid.UUID | None = None,
    role: str = "Member",
    username: str | None = None,
    tenant: Tenant | None = None,
    business_engine: Engine | None = None,
) -> uuid.UUID:
    """建平台账号 + 租户 membership + 全局业务镜像；返回账号 UUID。"""
    tenant = tenant or default_tenant()
    business = business_engine or engine
    username = username or f"mt-{uuid.uuid4().hex}@example.com"

    with Session(control_engine) as session:
        platform_user = PlatformUser(
            username=username, hashed_password=get_password_hash(password)
        )
        session.add(platform_user)
        session.commit()
        session.refresh(platform_user)
        user_id = platform_user.id
        session.add(
            TenantMembership(
                user_id=user_id,
                tenant_id=tenant.id,
                member_id=member_id or user_id,
                role=role,
            )
        )
        session.commit()

    with tenant_session(tenant.id, business) as session:
        if session.get(User, user_id) is None:
            session.add(
                User(
                    id=user_id,
                    username=username,
                    hashed_password=SENTINEL_PASSWORD_HASH,
                )
            )
            session.commit()
    return user_id


def add_membership(
    user_id: uuid.UUID,
    tenant: Tenant,
    *,
    member_id: uuid.UUID,
    role: str = "Member",
) -> None:
    with Session(control_engine) as session:
        session.add(
            TenantMembership(
                user_id=user_id,
                tenant_id=tenant.id,
                member_id=member_id,
                role=role,
            )
        )
        session.commit()


def add_account_to_tenant(
    user_id: uuid.UUID,
    username: str,
    tenant: Tenant,
    *,
    member_id: uuid.UUID,
    role: str = "Member",
    business_engine: Engine | None = None,
) -> None:
    """把既有平台账号加入另一个租户（user 为全局表，不重复建镜像）。"""
    add_membership(user_id, tenant, member_id=member_id, role=role)
    with tenant_session(tenant.id, business_engine) as session:
        if session.get(User, user_id) is None:
            session.add(
                User(
                    id=user_id,
                    username=username,
                    hashed_password=SENTINEL_PASSWORD_HASH,
                )
            )
            session.commit()


def delete_account(user_id: uuid.UUID, business_engine: Engine | None = None) -> None:
    with Session(control_engine) as session:
        memberships = session.exec(
            select(TenantMembership).where(TenantMembership.user_id == user_id)
        ).all()
        for membership in memberships:
            session.delete(membership)
        platform_user = session.get(PlatformUser, user_id)
        if platform_user is not None:
            session.delete(platform_user)
        session.commit()

    with tenant_session(business_engine=business_engine) as session:
        user = session.get(User, user_id)
        if user is not None:
            session.delete(user)
            session.commit()
