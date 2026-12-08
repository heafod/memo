"""tenant #1 迁移备份 / 恢复 CLI（隔离环境演练与回滚用）。

用法::

    python -m app.control.migrate backup <file>
    python -m app.control.migrate restore <file>

``backup`` 在 ``bootstrap_default_tenant`` 把业务库密码改为哨兵值之前保存
``user`` 表的 id / username / hashed_password / owner_member_id；``restore``
把这三列写回既有 user 行，用于回滚到旧认证代码。
"""

from __future__ import annotations

import argparse
import json
import logging
import uuid
from pathlib import Path

from sqlmodel import Session, select

from app.core.db import engine
from app.models import User

logger = logging.getLogger(__name__)


def backup_users(path: Path) -> int:
    with Session(engine) as session:
        rows = [
            {
                "id": str(user.id),
                "username": user.username,
                "hashed_password": user.hashed_password,
                "owner_member_id": (
                    str(user.owner_member_id)
                    if user.owner_member_id is not None
                    else None
                ),
            }
            for user in session.exec(select(User)).all()
        ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    return len(rows)


def restore_users(path: Path) -> int:
    rows = json.loads(path.read_text())
    with Session(engine) as session:
        for row in rows:
            user = session.get(User, uuid.UUID(row["id"]))
            if user is None:
                raise RuntimeError(f"备份中的账号不存在：{row['username']!r}")
            user.hashed_password = row["hashed_password"]
            user.owner_member_id = (
                uuid.UUID(row["owner_member_id"])
                if row["owner_member_id"] is not None
                else None
            )
            session.add(user)
        session.commit()
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="tenant #1 用户表备份/恢复")
    parser.add_argument("action", choices=["backup", "restore"])
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    if args.action == "backup":
        count = backup_users(args.file)
        logger.info("已备份 %d 个用户 → %s", count, args.file)
    else:
        count = restore_users(args.file)
        logger.info("已恢复 %d 个用户 ← %s", count, args.file)


if __name__ == "__main__":
    main()
