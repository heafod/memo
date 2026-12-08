"""控制面建库/迁移与 tenant #1 一次性迁移（D2/D4）。

流程（``scripts/prestart.sh`` 在业务库迁移与 ``initial_data`` 之后调用）：

1. 确保控制库存在（优先 root；否则应用账号需有 CREATE DATABASE 权限）；
2. ``alembic -c alembic_control.ini upgrade head`` 建表；
3. 把当前业务库登记为 ``slug=default`` 的 tenant #1；
4. 把业务库 ``user`` 行复制为 ``platform_user``（保留 id 与哈希）；
5. 按 ``user.owner_member_id`` 建 Owner membership；
6. 业务库 ``user.hashed_password`` 改为不可验证哨兵值（认证只走控制库）。

幂等：重复执行不新增账号/租户/成员关系，不覆盖已有控制面密码或角色。
回滚：见 ``backend/scripts/migrate-tenant1.sh`` 与 ``backend/docs/multitenant-first-cut.md``。
"""

from __future__ import annotations

import logging
import re
import uuid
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

from .db import control_engine
from .models import PlatformUser, Tenant, TenantMembership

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


def _role_for(user: User, business_session: Session) -> str:
    if user.owner_member_id is None:
        return "Owner"
    member = business_session.get(Member, user.owner_member_id)
    if member is None:
        return "Owner"
    return (
        member.role
        if member.role in {"Owner", "Admin", "Member", "Guest"}
        else "Member"
    )


def bootstrap_default_tenant(business_engine: Engine | None = None) -> Tenant:
    """把当前业务库登记为 tenant #1，并复制账号/成员关系（幂等）。"""
    business = business_engine or engine
    business_db = make_url(str(settings.DATABASE_URL)).database
    if not business_db:
        raise ValueError("DATABASE_URL 缺少库名，无法登记 tenant #1")

    ensure_control_database()
    upgrade_control_schema()

    with Session(business) as bsession, Session(control_engine) as csession:
        tenant = csession.exec(select(Tenant).where(Tenant.slug == "default")).first()
        if tenant is None:
            tenant = Tenant(slug="default", name="Default", db_name=business_db)
            csession.add(tenant)
            csession.commit()
            csession.refresh(tenant)
        elif tenant.db_name != business_db:
            raise RuntimeError(
                "控制库中 default 租户已绑定其他业务库："
                f"{tenant.db_name!r} != {business_db!r}；拒绝自动改绑"
            )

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

            membership = csession.get(TenantMembership, (user.id, tenant.id))
            if membership is None:
                membership = TenantMembership(
                    user_id=user.id,
                    tenant_id=tenant.id,
                    member_id=user.owner_member_id or user.id,
                    role=_role_for(user, bsession),
                )
                csession.add(membership)
                csession.commit()
            elif (
                user.owner_member_id is not None
                and membership.member_id != user.owner_member_id
            ):
                membership.member_id = user.owner_member_id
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


def provision_tenant(
    *,
    slug: str,
    name: str,
    db_name: str,
    owner_user_id: uuid.UUID,
    owner_member_id: uuid.UUID,
    role: str = "Owner",
    business_engine: Engine | None = None,
) -> Tenant:
    """登记一个租户并为指定账号建 membership（测试/后续开通流程复用）。"""
    del business_engine  # 业务库建表/镜像由调用方负责；此处只写控制面。
    with Session(control_engine) as csession:
        tenant = csession.exec(select(Tenant).where(Tenant.slug == slug)).first()
        if tenant is None:
            tenant = Tenant(slug=slug, name=name, db_name=db_name)
            csession.add(tenant)
            csession.commit()
            csession.refresh(tenant)
        elif tenant.db_name != db_name:
            raise RuntimeError(f"租户 {slug!r} 已绑定其他业务库")
        membership = csession.get(TenantMembership, (owner_user_id, tenant.id))
        if membership is None:
            csession.add(
                TenantMembership(
                    user_id=owner_user_id,
                    tenant_id=tenant.id,
                    member_id=owner_member_id,
                    role=role,
                )
            )
            csession.commit()
        csession.refresh(tenant)
        csession.expunge(tenant)
        return tenant


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    logger.info("控制面：确保数据库与表结构")
    tenant = bootstrap_default_tenant()
    logger.info("控制面：tenant #1 就绪（%s / %s）", tenant.slug, tenant.db_name)


if __name__ == "__main__":
    main()
