#!/usr/bin/env python
"""行级隔离迁移入口：备份 → 非 default 中止 → 控制库/业务库迁移 → 默认租户种子 → 对账。

用法（backend 目录）::

    python scripts/migrate_rowlevel.py --apply

中止契约（AC-24）：控制库存在 slug != 'default' 的租户时不执行任何 DDL/回填，
退出码 3，并原子写仓库根 ``migration-abort.json``（UTF-8）::

    {"tenant_id": ..., "slug": ..., "stage": "precheck",
     "detected_at": ..., "message": ...}

成功运行后自动删除该文件。

预检失败契约（fail-closed）：备份失败、控制库连接/权限错误（如 1045/1142）、
以及其他非 1049/1146 的 OperationalError 一律不执行任何 DDL/回填，退出码 2；
仅“库不存在（1049）/无 tenant/user 表（1146）”按空库继续。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
ABORT_FILE = REPO_ROOT / "migration-abort.json"

sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import settings  # noqa: E402
from app.tenancy.constants import (  # noqa: E402
    DEFAULT_RETENTION_DAYS,
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_NAME,
    DEFAULT_TENANT_SLUG,
)

EXIT_ABORT = 3
EXIT_PRECHECK = 2


def _error_code(exc: OperationalError) -> int | None:
    args = getattr(exc.orig, "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _now() -> datetime:
    return datetime.now(UTC)


def _json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _write_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, path)


def _engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def _control_tenants() -> list[dict[str, Any]]:
    engine = _engine(settings.control_database_url)
    try:
        with engine.connect() as connection:
            if not inspect(connection).has_table("tenant"):
                return []
            rows = connection.execute(
                text("SELECT id, slug FROM tenant ORDER BY slug")
            ).mappings()
            return [dict(row) for row in rows]
    except OperationalError as exc:
        if _error_code(exc) not in (1049, 1146):
            raise
        return []
    finally:
        engine.dispose()


def _owner_member_snapshot() -> dict[str, str | None]:
    engine = _engine(str(settings.DATABASE_URL))
    try:
        with engine.connect() as connection:
            inspector = inspect(connection)
            if not inspector.has_table("user"):
                return {}
            columns = {column["name"] for column in inspector.get_columns("user")}
            if "owner_member_id" not in columns:
                return {}
            rows = connection.execute(
                text("SELECT id, owner_member_id FROM user")
            ).mappings()
            return {
                str(row["id"]): (
                    str(row["owner_member_id"])
                    if row["owner_member_id"] is not None
                    else None
                )
                for row in rows
            }
    except OperationalError as exc:
        if _error_code(exc) not in (1049, 1146):
            raise
        return {}
    finally:
        engine.dispose()


def _dump_database(url: str, label: str, target_dir: Path) -> dict[str, Any]:
    engine = _engine(url)
    manifest: dict[str, Any] = {"label": label, "dump_file": str(target_dir)}
    try:
        with engine.connect() as connection:
            inspector = inspect(connection)
            tables = sorted(inspector.get_table_names())
            counts: dict[str, int] = {}
            for table in tables:
                rows = (
                    connection.execute(text(f"SELECT * FROM `{table}`"))
                    .mappings()
                    .all()
                )
                payload = [
                    {key: _json_safe(row[key]) for key in row.keys()} for row in rows
                ]
                counts[table] = len(payload)
                (target_dir / f"{table}.json").write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
                    + "\n",
                    encoding="utf-8",
                )
            manifest["tables"] = counts
    except OperationalError as exc:
        if _error_code(exc) != 1049:
            raise
        manifest["tables"] = {}
        manifest["missing_database"] = True
    finally:
        engine.dispose()
    return manifest


def _backup(target_dir: Path) -> dict[str, Any]:
    timestamp = _now().strftime("%Y%m%dT%H%M%SZ")
    root = target_dir / timestamp
    business_dir = root / "business"
    control_dir = root / "control"
    business_dir.mkdir(parents=True, exist_ok=True)
    control_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "created_at": _now().isoformat(),
        "business": _dump_database(
            str(settings.DATABASE_URL), "business", business_dir
        ),
        "control": _dump_database(
            settings.control_database_url, "control", control_dir
        ),
    }
    _write_atomic(root / "manifest.json", manifest)
    return {"path": str(root), "manifest": manifest}


def _abort(tenant: dict[str, Any], all_tenants: list[dict[str, Any]]) -> None:
    slugs = ", ".join(str(item["slug"]) for item in all_tenants)
    payload = {
        "tenant_id": str(tenant["id"]),
        "slug": str(tenant["slug"]),
        "stage": "precheck",
        "detected_at": _now().isoformat(),
        "message": (
            f"检测到非 default 租户（{slugs}）；已中止迁移，未执行任何 DDL/回填。"
        ),
    }
    _write_atomic(ABORT_FILE, payload)
    print(json.dumps(payload, ensure_ascii=False))
    raise SystemExit(EXIT_ABORT)


def _alembic_config(filename: str) -> Config:
    config = Config(str(BACKEND_DIR / filename))
    if filename == "alembic.ini":
        config.set_main_option("script_location", str(BACKEND_DIR / "app" / "alembic"))
    else:
        config.set_main_option(
            "script_location", str(BACKEND_DIR / "app" / "alembic_control")
        )
    return config


def _seed_default_tenant() -> Any:
    from app.control.bootstrap import ensure_tenant_seed_rows
    from app.control.db import control_engine
    from app.control.models import Tenant

    with Session(control_engine) as session:
        tenant = session.exec(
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
            session.add(tenant)
            session.commit()
            session.refresh(tenant)
        ensure_tenant_seed_rows(session, tenant)
        session.refresh(tenant)
        session.expunge(tenant)
        return tenant


def _migrate(default_tenant_id: uuid.UUID) -> None:
    command.upgrade(_alembic_config("alembic_control.ini"), "head")
    os.environ["ROWLEVEL_DEFAULT_TENANT_ID"] = str(default_tenant_id)
    try:
        command.upgrade(_alembic_config("alembic.ini"), "head")
    finally:
        os.environ.pop("ROWLEVEL_DEFAULT_TENANT_ID", None)


def _validate_memberships(
    owner_snapshot: dict[str, str | None],
) -> list[dict[str, Any]]:
    """迁移异常清单：membership 指向的 user/member 必须存在且同租户。"""
    from app.control.db import control_engine
    from app.control.models import Tenant, TenantMembership
    from app.core.db import engine as business_engine
    from app.models import Member, User

    anomalies: list[dict[str, Any]] = []
    with Session(business_engine) as business:
        users = {user.id for user in business.exec(select(User)).all()}
        members = {
            (member.id, member.tenant_id)
            for member in business.exec(select(Member)).all()
        }
    with Session(control_engine) as control:
        tenants = {tenant.id: tenant for tenant in control.exec(select(Tenant)).all()}
        default = next(
            (
                tenant
                for tenant in tenants.values()
                if tenant.slug == DEFAULT_TENANT_SLUG
            ),
            None,
        )
        memberships = control.exec(select(TenantMembership)).all()
        for membership in memberships:
            if membership.status != "active":
                continue
            if membership.user_id not in users:
                anomalies.append(
                    {
                        "user_id": str(membership.user_id),
                        "tenant_id": str(membership.tenant_id),
                        "member_id": str(membership.member_id),
                        "reason": "user_missing",
                    }
                )
            elif (membership.member_id, membership.tenant_id) not in members:
                anomalies.append(
                    {
                        "user_id": str(membership.user_id),
                        "tenant_id": str(membership.tenant_id),
                        "member_id": str(membership.member_id),
                        "reason": "member_missing_or_cross_tenant",
                    }
                )
            elif (
                default is not None
                and membership.tenant_id == default.id
                and owner_snapshot.get(str(membership.user_id))
                and owner_snapshot[str(membership.user_id)] != str(membership.member_id)
            ):
                anomalies.append(
                    {
                        "user_id": str(membership.user_id),
                        "tenant_id": str(membership.tenant_id),
                        "member_id": str(membership.member_id),
                        "reason": "owner_member_id_mismatch",
                        "original": owner_snapshot[str(membership.user_id)],
                    }
                )
        if default is not None:
            default_users = {
                membership.user_id
                for membership in memberships
                if membership.tenant_id == default.id and membership.status == "active"
            }
            for user_id in users - default_users:
                anomalies.append(
                    {
                        "user_id": str(user_id),
                        "tenant_id": str(default.id),
                        "member_id": None,
                        "reason": "missing_default_membership",
                    }
                )
    return anomalies


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="行级隔离迁移：备份 → 非 default 中止 → 迁移 → 默认租户种子 → 对账"
    )
    parser.add_argument(
        "--apply", action="store_true", help="执行备份与迁移（缺省为仅检查）"
    )
    parser.add_argument(
        "--backup-dir",
        type=Path,
        default=REPO_ROOT / ".tmp" / "rowlevel-backup",
        help="备份与异常清单目录（默认仓库 .tmp/rowlevel-backup）",
    )
    args = parser.parse_args(argv)

    print(f"迁移前备份 → {args.backup_dir}")
    try:
        backup = _backup(args.backup_dir)
    except Exception as exc:  # noqa: BLE001 - 备份失败必须 fail-closed
        print(f"备份失败，已中止迁移（未执行任何 DDL/回填）：{exc}")
        return EXIT_PRECHECK
    print(f"备份完成：{backup['path']}")

    try:
        tenants = _control_tenants()
    except Exception as exc:  # noqa: BLE001 - 控制库预检失败必须 fail-closed
        print(f"控制库预检失败，已中止迁移（未执行任何 DDL/回填）：{exc}")
        return EXIT_PRECHECK
    offending = [tenant for tenant in tenants if tenant["slug"] != DEFAULT_TENANT_SLUG]
    if offending:
        _abort(offending[0], tenants)

    default_tenant = next(
        (tenant for tenant in tenants if tenant["slug"] == DEFAULT_TENANT_SLUG), None
    )
    default_tenant_id = (
        uuid.UUID(str(default_tenant["id"])) if default_tenant else DEFAULT_TENANT_ID
    )
    print(f"default 租户：{default_tenant_id}")

    if not args.apply:
        if ABORT_FILE.exists():
            ABORT_FILE.unlink()
        print("仅检查模式：未执行 DDL/回填（加 --apply 执行）")
        return 0

    owner_snapshot = _owner_member_snapshot()
    _migrate(default_tenant_id)
    _seed_default_tenant()

    anomalies = _validate_memberships(owner_snapshot)
    anomaly_file = args.backup_dir / "migration-owner-anomalies.json"
    _write_atomic(
        anomaly_file,
        {
            "generated_at": _now().isoformat(),
            "count": len(anomalies),
            "anomalies": anomalies,
        },
    )

    if ABORT_FILE.exists():
        ABORT_FILE.unlink()

    print(f"迁移异常清单：{len(anomalies)} 条 → {anomaly_file}")
    if anomalies:
        print("存在迁移异常，请按清单修复后重跑（本次迁移已执行）。")
        return 1
    print("行级隔离迁移完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
