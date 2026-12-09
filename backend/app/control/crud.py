"""控制面账号/租户/成员关系查询与认证。"""

from __future__ import annotations

import uuid

from pwdlib.exceptions import UnknownHashError
from sqlmodel import Session, select

from app.core.security import (
    get_password_hash,
    password_too_long,
    verify_password,
)

from .models import PlatformUser, Tenant, TenantMembership

# 不存在用户也执行一次 bcrypt，抹平登录耗时差异（login500 AC-L3）。
DUMMY_PASSWORD_HASH = get_password_hash("login500-dummy-password-not-used")


def get_platform_user_by_username(
    session: Session, username: str
) -> PlatformUser | None:
    return session.exec(
        select(PlatformUser).where(PlatformUser.username == username)
    ).first()


def get_platform_user_by_id(
    session: Session, user_id: uuid.UUID
) -> PlatformUser | None:
    return session.get(PlatformUser, user_id)


def authenticate(session: Session, username: str, password: str) -> PlatformUser | None:
    user = get_platform_user_by_username(session, username)
    # bcrypt 5.0 对 >72 B 抛 ValueError：先拒绝，避免无谓哈希与异常路径。
    if password_too_long(password):
        return None
    if user is None or user.status != "active":
        # 用户不存在也走一次 bcrypt，避免靠耗时枚举账号。
        verify_password(password, DUMMY_PASSWORD_HASH)
        return None
    try:
        verified, _ = verify_password(password, user.hashed_password)
    except UnknownHashError, ValueError:
        return None
    return user if verified else None


def update_password(
    session: Session, user: PlatformUser, new_password: str
) -> PlatformUser:
    user.hashed_password = get_password_hash(new_password)
    user.session_version += 1
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


def get_tenant(session: Session, tenant_id: uuid.UUID) -> Tenant | None:
    return session.get(Tenant, tenant_id)


def get_membership(
    session: Session, user_id: uuid.UUID, tenant_id: uuid.UUID
) -> TenantMembership | None:
    return session.get(TenantMembership, (user_id, tenant_id))


def active_memberships(
    session: Session, user_id: uuid.UUID
) -> list[tuple[TenantMembership, Tenant]]:
    """返回 active membership 与其 active 租户，按租户名排序。"""
    rows = session.exec(
        select(TenantMembership, Tenant)
        .where(TenantMembership.user_id == user_id)
        .where(TenantMembership.status == "active")
        .where(Tenant.id == TenantMembership.tenant_id)
        .where(Tenant.status == "active")
        .order_by(Tenant.name)
    ).all()
    return [(membership, tenant) for membership, tenant in rows]


def bump_membership_version(session: Session, membership: TenantMembership) -> None:
    membership.membership_version += 1
    session.add(membership)
    session.commit()


def revoke_membership(session: Session, membership: TenantMembership) -> None:
    membership.status = "revoked"
    membership.membership_version += 1
    session.add(membership)
    session.commit()
