"""控制面建库/迁移与默认租户初始化（业务库单库 + 独立控制库）。

流程（``scripts/prestart.sh`` 在业务库迁移与 ``initial_data`` 之后调用）：

1. 确保控制库存在（优先 root；否则应用账号需有 CREATE DATABASE 权限）；
2. ``alembic -c alembic_control.ini upgrade head`` 建表/升级；
3. 把当前业务库登记为 ``slug=default`` 的 tenant #1（不再有 db_name）；
4. 把业务库 ``user`` 行复制为 ``platform_user``（保留 id 与哈希）；
5. 为默认租户补齐 tenant_role 四行、tenant_setting.workspace 与 membership；
6. 业务库 ``user.hashed_password`` 改为不可验证哨兵值（认证只走控制库）。

幂等：重复执行不新增账号/租户/成员关系，不覆盖已有控制面密码或角色。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

import pymysql  # type: ignore[import-untyped]
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine
from sqlalchemy.engine.url import make_url
from sqlmodel import Session, select

from app.core.config import settings
from app.core.db import engine
from app.models import Member, User
from app.tenancy.constants import (
    BUILTIN_ROLES,
    DEFAULT_RETENTION_DAYS,
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_NAME,
    DEFAULT_TENANT_SLUG,
)

from .db import control_engine
from .models import PlatformUser, Tenant, TenantMembership, TenantRole, TenantSetting

logger = logging.getLogger(__name__)

SENTINEL_PASSWORD_HASH = "!"
_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")
BACKEND_DIR = Path(__file__).resolve().parents[2]


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.fullmatch(name):
        raise ValueError(f"非法 MySQL 标识符：{name!r}")
    return f"`{name}`"


def _connect(url: str, *, user: str | None = None, password: str | None = None) -> Any:
    parsed = make_url(url)
    return pymysql.connect(
        host=parsed.host or "127.0.0.1",
        port=parsed.port or 3306,
        user=user or parsed.username,
        password=password if password is not None else (parsed.password or ""),
        autocommit=True,
    )


def ensure_control_database() -> None:
    """创建控制库（若不存在）并授权给应用账号。"""
    control_url = settings.control_database_url
    parsed = make_url(control_url)
    db_name = parsed.database
    if not db_name:
        raise ValueError("控制库连接串缺少库名")
    db_ident = _quote_ident(db_name)
    root_password = settings.MYSQL_ROOT_PASSWORD
    create_sql = (
        f"CREATE DATABASE IF NOT EXISTS {db_ident} "
        "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
    )
    if root_password:
        app_user = parsed.username
        if not app_user or not _IDENT_RE.fullmatch(app_user):
            raise ValueError(f"无法为控制库授权：非法应用用户名：{app_user!r}")
        conn = _connect(control_url, user="root", password=root_password)
        try:
            with conn.cursor() as cur:
                cur.execute(create_sql)
                cur.execute(
                    f"GRANT ALL PRIVILEGES ON {db_ident}.* TO %s@%s",
                    (app_user, "%"),
                )
                cur.execute("FLUSH PRIVILEGES")
        finally:
            conn.close()
        return

    conn = _connect(control_url)
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT SCHEMA_NAME FROM information_schema.SCHEMATA "
                "WHERE SCHEMA_NAME = %s",
                (db_name,),
            )
            if cur.fetchone() is None:
                cur.execute(create_sql)
    finally:
        conn.close()


def upgrade_control_schema() -> None:
    config = Config(str(BACKEND_DIR / "alembic_control.ini"))
    config.set_main_option(
        "script_location", str(BACKEND_DIR / "app" / "alembic_control")
    )
    command.upgrade(config, "head")


def _workspace_value(tenant: Tenant) -> dict[str, Any]:
    return {
        "name": tenant.name,
        "url": settings.FRONTEND_HOST,
        "color": "#3B82C4",
    }


def ensure_tenant_seed_rows(session: Session, tenant: Tenant) -> None:
    for role in BUILTIN_ROLES:
        row = session.get(TenantRole, (tenant.id, role))
        if row is None:
            session.add(TenantRole(tenant_id=tenant.id, role=role))
    setting = session.get(TenantSetting, (tenant.id, "workspace"))
    if setting is None:
        session.add(
            TenantSetting(
                tenant_id=tenant.id,
                key="workspace",
                value=_workspace_value(tenant),
            )
        )
    session.commit()


def _default_owner_member(
    session: Session, tenant: Tenant, username: str
) -> Member | None:
    """按邮箱优先、Owner 角色兜底解析默认租户成员；不自动创建、不猜测。"""
    member = session.exec(
        select(Member).where(Member.tenant_id == tenant.id, Member.email == username)
    ).first()
    if member is None:
        member = session.exec(
            select(Member).where(Member.tenant_id == tenant.id, Member.role == "Owner")
        ).first()
    return member


def bootstrap_default_tenant(business_engine: Engine | None = None) -> Tenant:
    """把当前业务库登记为 tenant #1，并复制账号/成员关系（幂等）。"""
    business = business_engine or engine

    ensure_control_database()
    upgrade_control_schema()

    with Session(business) as bsession, Session(control_engine) as csession:
        tenant = csession.exec(
            select(Tenant).where(Tenant.slug == DEFAULT_TENANT_SLUG)
        ).first()
        if tenant is None:
            tenant = Tenant(
                id=DEFAULT_TENANT_ID,
                slug=DEFAULT_TENANT_SLUG,
                name=DEFAULT_TENANT_NAME,
                status="active",
                current_step=None,
                retention_days=DEFAULT_RETENTION_DAYS,
            )
            csession.add(tenant)
            csession.commit()
            csession.refresh(tenant)

        ensure_tenant_seed_rows(csession, tenant)

        users = bsession.exec(select(User)).all()
        for user in users:
            platform_user = csession.get(PlatformUser, user.id)
            if platform_user is None:
                by_name = csession.exec(
                    select(PlatformUser).where(PlatformUser.username == user.username)
                ).first()
                if by_name is not None and by_name.id != user.id:
                    raise RuntimeError(
                        f"控制库用户名 {user.username!r} 已绑定其他账号 id；拒绝自动合并"
                    )
                platform_user = PlatformUser(
                    id=user.id,
                    username=user.username,
                    hashed_password=user.hashed_password,
                )
                csession.add(platform_user)
                csession.commit()
                logger.info("控制库已复制账号：%s", user.username)
            elif platform_user.username != user.username:
                raise RuntimeError(
                    f"账号 id {user.id} 的用户名不一致："
                    f"{platform_user.username!r} != {user.username!r}"
                )

            member = _default_owner_member(bsession, tenant, user.username)
            membership = csession.get(TenantMembership, (user.id, tenant.id))
            if member is None:
                logger.warning(
                    "默认租户缺少账号 %s 对应的 member，保留既有 membership 不猜测",
                    user.username,
                )
            elif membership is None:
                membership = TenantMembership(
                    user_id=user.id,
                    tenant_id=tenant.id,
                    member_id=member.id,
                    role=member.role,
                )
                csession.add(membership)
                csession.commit()
            elif membership.member_id != member.id:
                membership.member_id = member.id
                membership.membership_version += 1
                csession.add(membership)
                csession.commit()

            if user.hashed_password != SENTINEL_PASSWORD_HASH:
                user.hashed_password = SENTINEL_PASSWORD_HASH
                bsession.add(user)
                bsession.commit()

        csession.refresh(tenant)
        csession.expunge(tenant)

    return tenant


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logger.info("控制面：确保数据库与表结构")
    tenant = bootstrap_default_tenant()
    logger.info("控制面：默认租户就绪（%s）", tenant.slug)


if __name__ == "__main__":
    main()
