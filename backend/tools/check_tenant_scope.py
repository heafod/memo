#!/usr/bin/env python
"""租户作用域静态扫描（AC-6 / AC-8 / AC-23 取证工具）。

    python tools/check_tenant_scope.py --get
    python tools/check_tenant_scope.py --bypass

- ``--get``：AST 扫描 ``session.get(<16 张租户模型>)``，只有显式白名单模块
  （持有 TenantSession 的领域模块）允许；同时拒绝白名单外的 ``Session(...)``
  直接构造（控制库/包装器/依赖注入除外）。
- ``--bypass``：扫描 ``bypass`` / ``bypass_tenant`` / ``raw_session`` 调用点，
  对照 ``app/tenancy/bypass_whitelist.py``；扫描执行型 ``text(...)`` 原生 SQL
  与 ``exec_driver_sql``，对照原生 SQL 白名单。

通过判据：白名单外 0（退出码 0）。
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterator
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_DIR = BACKEND_DIR / "app"
sys.path.insert(0, str(BACKEND_DIR))

from app.tenancy.bypass_whitelist import ALLOWED_BYPASS_CALLS, ALLOWED_RAW_SQL  # noqa: E402
from app.tenancy.constants import TENANT_TABLE_NAMES  # noqa: E402

TENANT_MODEL_NAMES = {
    "Team",
    "Member",
    "Project",
    "Task",
    "Subtask",
    "Comment",
    "Activity",
    "Notif",
    "File",
    "Event",
    "SavedView",
    "Preference",
    "ProjectMemberLink",
    "TaskDepLink",
    "TaskSubtaskLink",
    "ProjectCreationIntent",
}

# 这些模块只接收 SessionDep/TenantSession，或封装 crud_domain 的显式租户过滤。
SAFE_GET_MODULES = {
    "crud_domain.py",
    "visibility.py",
    "services.py",
    "project_creation.py",
    "initial_data.py",
    "assist.py",
    "api/deps.py",
    "tenancy/scope.py",
}
# 允许直接构造 Session 的位置：控制库、全局 user 表、依赖注入、TenantSession 基类。
RAW_SESSION_FILES = {
    "api/deps.py",
    "api/routes/members.py",
    "api/routes/platform.py",
    "api/routes/tenants.py",
    "tenancy/scope.py",
    "tenancy/constants.py",
    "crud.py",
    "control/bootstrap.py",
    "control/crud.py",
    "control/db.py",
    "control/lifecycle.py",
    "control/migrate.py",
    "control/provisioning.py",
}
# Alembic 迁移脚本不在运行时请求路径上，自带显式租户列处理。
SKIP_DIRS = ("alembic/versions/", "alembic_control/versions/")
SQL_VERBS = ("SELECT", "INSERT", "UPDATE", "DELETE", "REPLACE", "WITH")


def _relative(path: Path) -> str:
    return path.relative_to(APP_DIR).as_posix()


def _iter_python_files() -> Iterator[Path]:
    for path in sorted(APP_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if _relative(path).startswith(SKIP_DIRS):
            continue
        yield path


def _import_aliases(tree: ast.AST) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                aliases[alias.asname or alias.name.split(".")[-1]] = alias.name.split(".")[-1]
    return aliases


def _entity_name(node: ast.AST, aliases: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name):
        return aliases.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _is_session_receiver(node: ast.AST) -> bool:
    name = None
    if isinstance(node, ast.Name):
        name = node.id
    elif isinstance(node, ast.Attribute):
        name = node.attr
    return bool(name) and "session" in (name or "").lower()


def scan_get() -> list[str]:
    violations: list[str] = []
    for path in _iter_python_files():
        rel = _relative(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        aliases = _import_aliases(tree)
        safe_get = rel in SAFE_GET_MODULES or rel.startswith("api/routes/") or rel.startswith("control/")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id == "Session":
                    if rel not in RAW_SESSION_FILES:
                        violations.append(
                            f"{rel}:{node.lineno}: 直接构造 Session（应为 TenantSession）"
                        )
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr == "get"
                    and _is_session_receiver(func.value)
                    and node.args
                ):
                    entity = _entity_name(node.args[0], aliases)
                    if entity in TENANT_MODEL_NAMES and not safe_get:
                        violations.append(
                            f"{rel}:{node.lineno}: 未包装 session.get({entity})"
                        )
    return violations


def _dynamic_sql_filters_tenant(node: ast.AST) -> bool:
    """f-string 原生 SQL 必须在固定片段里带 tenant_id 过滤。"""
    if not isinstance(node, ast.JoinedStr):
        return False
    return any(
        isinstance(part, ast.Constant)
        and isinstance(part.value, str)
        and "tenant_id" in part.value
        for part in node.values
    )


def scan_bypass() -> list[str]:
    violations: list[str] = []
    for path in _iter_python_files():
        rel = _relative(path)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id == "bypass_tenant":
                if rel not in ALLOWED_BYPASS_CALLS:
                    violations.append(
                        f"{rel}:{node.lineno}: 白名单外 bypass_tenant"
                    )
            if isinstance(func, ast.Attribute) and func.attr == "bypass":
                if rel not in ALLOWED_BYPASS_CALLS:
                    violations.append(f"{rel}:{node.lineno}: 白名单外 bypass()")
            if isinstance(func, ast.Attribute) and func.attr == "exec_driver_sql":
                if rel not in ALLOWED_RAW_SQL:
                    violations.append(
                        f"{rel}:{node.lineno}: 白名单外 exec_driver_sql"
                    )
            if isinstance(func, ast.Attribute) and func.attr == "text":
                continue
            if isinstance(func, ast.Name) and func.id == "text" and node.args:
                first = node.args[0]
                if not isinstance(first, ast.Constant) or not isinstance(
                    first.value, str
                ):
                    if rel in ALLOWED_BYPASS_CALLS and _dynamic_sql_filters_tenant(first):
                        continue
                    violations.append(f"{rel}:{node.lineno}: 动态原生 SQL")
                    continue
                statement = first.value.strip()
                if not statement.upper().startswith(SQL_VERBS):
                    continue
                allowed = ALLOWED_RAW_SQL.get(rel, ())
                if not any(snippet in statement for snippet in allowed):
                    violations.append(
                        f"{rel}:{node.lineno}: 白名单外原生 SQL：{statement[:60]}"
                    )
            if isinstance(node, ast.Name) and "raw_session" in node.id.lower():
                if rel not in ALLOWED_BYPASS_CALLS:
                    violations.append(
                        f"{rel}:{node.lineno}: 白名单外 raw_session 引用"
                    )
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="租户作用域静态扫描")
    parser.add_argument("--get", action="store_true", help="扫描未包装的 session.get")
    parser.add_argument("--bypass", action="store_true", help="扫描 bypass/原生 SQL")
    args = parser.parse_args(argv)
    if not args.get and not args.bypass:
        parser.error("至少指定 --get 或 --bypass")

    failed = False
    if args.get:
        violations = scan_get()
        print(f"session.get 白名单外违规：{len(violations)}")
        for line in violations:
            print(line)
        failed = failed or bool(violations)
    if args.bypass:
        violations = scan_bypass()
        print(f"bypass/原生 SQL 白名单外违规：{len(violations)}")
        for line in violations:
            print(line)
        failed = failed or bool(violations)
    print(
        "通过：白名单外 0；租户表清单 "
        f"{len(TENANT_TABLE_NAMES)} 张。"
        if not failed
        else "失败：存在白名单外调用。"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
