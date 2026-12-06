"""测试隔离库的创建 / 授权 / 删除。

官方 MySQL 镜像只把应用用户授权在 ``MYSQL_DATABASE``（CI 中为 ``app``）上，
应用用户不能 ``CREATE DATABASE`` / ``DROP DATABASE`` 其它库。本模块在提供
``MYSQL_ROOT_PASSWORD`` 时用 root 完成建库与 ``GRANT``，调用方仍以应用用户
连接隔离库跑测试，不以 root 跑测试。无 root 密码时回退为应用用户自行建删
（需具备相应权限，例如本地特权账号）。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pymysql
from sqlalchemy.engine.url import make_url

_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")
_REPO_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"


def _quote_ident(name: str) -> str:
    if not _IDENT_RE.match(name):
        raise ValueError(f"非法 MySQL 标识符：{name!r}")
    return f"`{name}`"


def _load_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        values[key] = value
    return values


def load_root_password() -> str | None:
    if os.environ.get("MYSQL_ROOT_PASSWORD"):
        return os.environ["MYSQL_ROOT_PASSWORD"]
    dotenv = _load_dotenv(_REPO_ROOT_ENV)
    return dotenv.get("MYSQL_ROOT_PASSWORD") or None


def _connect(*, host: str, port: int, user: str | None, password: str):
    return pymysql.connect(
        host=host,
        port=port,
        user=user,
        password=password,
        autocommit=True,
    )


def _admin_or_app_connect(parsed, root_password: str | None):
    host = parsed.host or "127.0.0.1"
    port = parsed.port or 3306
    if root_password:
        return _connect(host=host, port=port, user="root", password=root_password)
    return _connect(
        host=host,
        port=port,
        user=parsed.username,
        password=parsed.password or "",
    )


def ensure_isolated_database(dev_url: str, db_name: str) -> None:
    """创建 ``db_name``（若不存在）并在有 root 密码时授权给 ``dev_url`` 中的应用用户。"""
    parsed = make_url(dev_url)
    host = parsed.host or "127.0.0.1"
    port = parsed.port or 3306
    db_ident = _quote_ident(db_name)
    create_sql = (
        f"CREATE DATABASE IF NOT EXISTS {db_ident} "
        "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
    )
    root_password = load_root_password()
    if root_password:
        app_user = parsed.username
        if not app_user or not _IDENT_RE.match(app_user):
            raise ValueError(f"无法为测试库授权：非法应用用户名：{app_user!r}")
        conn = _connect(host=host, port=port, user="root", password=root_password)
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

    conn = _connect(
        host=host,
        port=port,
        user=parsed.username,
        password=parsed.password or "",
    )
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


def drop_isolated_database(dev_url: str, db_name: str) -> None:
    """删除隔离库。有 root 密码时用 root（``DROP DATABASE`` 不在库级 ``GRANT *`` 内）。"""
    parsed = make_url(dev_url)
    db_ident = _quote_ident(db_name)
    conn = _admin_or_app_connect(parsed, load_root_password())
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS {db_ident}")
    finally:
        conn.close()
