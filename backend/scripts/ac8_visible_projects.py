"""AC-8 迁移演练：存量用户可见项目 ID 清单的导出与迁移后比对。

仅在隔离环境使用（不连接生产/真实库）：

- ``seed-legacy``：在控制面尚未建立时补充存量用户、公开项目与私有项目；
- ``dump``：迁移前按 ``app.visibility`` 口径导出每个用户的可见项目 ID；
- ``verify``：迁移后用同一账号登录，比对 ``/api/projects`` 与 ``/api/snapshot``，
  可选 ``--after-out`` 输出迁移后的完整可见项目 ID 清单；
- ``seed-second``：登记第二个租户库并写入一个项目，用于跨租户抽查；
- ``spot``：用默认租户账号请求第二租户项目，与随机不存在 UUID 逐字比对
  状态码/响应体，可选 ``--out`` 输出请求与响应全文。
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import logging
import os
import re
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import pymysql
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine.url import make_url
from sqlmodel import Session, SQLModel, select

from app import visibility
from app.control.db import control_engine
from app.control.models import Tenant
from app.core.config import settings
from app.core.db import engine
from app.core.security import get_password_hash
from app.models import Member, Project, ProjectMemberLink, User

logger = logging.getLogger("ac8")
SECOND_TENANT_SLUG = "second"


def _business_visible_ids(session: Session, user: User) -> list[str]:
    mine = visibility.my_project_ids(session, user)
    return sorted(
        str(project.id)
        for project in session.exec(select(Project)).all()
        if not visibility.is_hidden(project, mine)
    )


def seed_legacy() -> None:
    """补充存量账号与项目：一个公开项目 + 每个账号一个私有项目。"""
    password = os.environ["AC8_PASSWORD"]
    with Session(engine) as session:
        if session.exec(select(Project).where(Project.key == "AC8PUB")).first() is None:
            session.add(
                Project(
                    key="AC8PUB",
                    name="AC8 shared public",
                    private=False,
                    milestones=[],
                )
            )
            session.commit()
        for index in (1, 2):
            username = f"ac8-{index}@example.com"
            if session.exec(select(User).where(User.username == username)).first():
                continue
            member = Member(name=f"AC8 User {index}", email=username, role="Member")
            session.add(member)
            session.commit()
            session.refresh(member)
            session.add(
                User(
                    username=username,
                    hashed_password=get_password_hash(password),
                    owner_member_id=member.id,
                )
            )
            session.commit()
            project = Project(
                key=f"AC8P{index}",
                name=f"AC8 private {index}",
                private=True,
                milestones=[],
            )
            session.add(project)
            session.commit()
            session.refresh(project)
            session.add(ProjectMemberLink(project_id=project.id, member_id=member.id))
            session.commit()
    logger.info("legacy users/projects seeded")


def dump(out: Path) -> dict[str, list[str]]:
    with Session(engine) as session:
        data = {
            user.username: _business_visible_ids(session, user)
            for user in session.exec(select(User)).all()
        }
    out.write_text(json.dumps(data, indent=2, sort_keys=True))
    logger.info("dumped %s users to %s", len(data), out)
    return data


def _request_detail(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any, str]:
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with opener.open(request) as response:
            raw = response.read()
            return (
                response.status,
                json.loads(raw) if raw else None,
                raw.decode("utf-8"),
            )
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        return exc.code, json.loads(raw) if raw else None, raw.decode("utf-8")


def _request(
    opener: urllib.request.OpenerDirector,
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    status, body, _ = _request_detail(opener, method, url, payload)
    return status, body


def _login(
    base_url: str, username: str, password: str
) -> urllib.request.OpenerDirector:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    status, body = _request(
        opener,
        "POST",
        f"{base_url}/api/auth/login",
        {"username": username, "password": password},
    )
    if status != 200:
        raise RuntimeError(f"登录失败 {username}: {status} {body}")
    return opener


def _password_for(username: str) -> str:
    if username == settings.FIRST_SUPERUSER:
        return os.environ["FIRST_SUPERUSER_PASSWORD"]
    return os.environ["AC8_PASSWORD"]


def _channel_ids(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(row["id"] for row in rows if "status" in row)


def verify(expected_path: Path, base_url: str, after_out: Path | None = None) -> int:
    expected = json.loads(expected_path.read_text())
    failures = 0
    observed: dict[str, list[str]] = {}
    for username, ids in expected.items():
        opener = _login(base_url, username, _password_for(username))
        status, rows = _request(opener, "GET", f"{base_url}/api/projects")
        if status != 200:
            observed[username] = []
            logger.error("%s /api/projects -> %s", username, status)
            failures += 1
            continue
        api_ids = _channel_ids(rows)
        observed[username] = api_ids
        snap_status, snapshot = _request(opener, "GET", f"{base_url}/api/snapshot")
        snapshot_ids = _channel_ids(snapshot["projects"]) if snap_status == 200 else []
        same = api_ids == sorted(ids) and snapshot_ids == api_ids
        logger.info(
            "%s %s expected=%s api=%s snapshot=%s",
            "PASS" if same else "FAIL",
            username,
            len(ids),
            len(api_ids),
            len(snapshot_ids),
        )
        if not same:
            logger.error("expected=%s", sorted(ids))
            logger.error("api=%s", api_ids)
            failures += 1
    if after_out is not None:
        after_out.write_text(json.dumps(observed, indent=2, sort_keys=True) + "\n")
        logger.info("wrote after list to %s", after_out)
    return failures


def _ensure_isolated_database(db_name: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_]+", db_name):
        raise ValueError(f"非法 MySQL 库名：{db_name!r}")
    parsed = make_url(str(settings.DATABASE_URL))
    root_password = os.environ["MYSQL_ROOT_PASSWORD"]
    connection = pymysql.connect(
        host=parsed.host or "127.0.0.1",
        port=parsed.port or 3306,
        user="root",
        password=root_password,
        autocommit=True,
    )
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                f"CREATE DATABASE IF NOT EXISTS `{db_name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
            cursor.execute(
                f"GRANT ALL PRIVILEGES ON `{db_name}`.* TO %s@%s",
                (parsed.username, "%"),
            )
            cursor.execute("FLUSH PRIVILEGES")
    finally:
        connection.close()
    return parsed.set(database=db_name).render_as_string(hide_password=False)


def _second_engine() -> Engine:
    base = make_url(str(settings.DATABASE_URL))
    db_name = f"{base.database}_t2"
    url = _ensure_isolated_database(db_name)
    second = create_engine(url, pool_pre_ping=True, pool_size=2, max_overflow=1)
    SQLModel.metadata.create_all(second)
    return second


def seed_second() -> str:
    second = _second_engine()
    with Session(second) as session:
        project = session.exec(select(Project).where(Project.key == "T2PUB")).first()
        if project is None:
            project = Project(
                key="T2PUB", name="Second tenant project", private=False, milestones=[]
            )
            session.add(project)
            session.commit()
            session.refresh(project)
        project_id = str(project.id)
    db_name = make_url(str(second.url)).database
    with Session(control_engine) as control:
        tenant = control.exec(
            select(Tenant).where(Tenant.slug == SECOND_TENANT_SLUG)
        ).first()
        if tenant is None:
            control.add(Tenant(slug=SECOND_TENANT_SLUG, name="Second", db_name=db_name))
            control.commit()
        elif tenant.db_name != db_name:
            raise RuntimeError(f"second 租户已绑定其他库：{tenant.db_name!r}")
    logger.info("second tenant project=%s db=%s", project_id, db_name)
    return project_id


def spot(base_url: str, project_id: str, out: Path | None = None) -> int:
    opener = _login(
        base_url, settings.FIRST_SUPERUSER, os.environ["FIRST_SUPERUSER_PASSWORD"]
    )
    payload = {"name": "stolen"}
    cross_path = f"/api/projects/{project_id}"
    cross_status, cross_body, cross_raw = _request_detail(
        opener, "PATCH", f"{base_url}{cross_path}", payload
    )
    missing_id = str(uuid.uuid4())
    missing_path = f"/api/projects/{missing_id}"
    missing_status, missing_body, missing_raw = _request_detail(
        opener, "PATCH", f"{base_url}{missing_path}", payload
    )
    _, rows = _request(opener, "GET", f"{base_url}/api/projects")
    absent = all(row["id"] != project_id for row in rows)
    same_response = cross_status == missing_status and cross_raw == missing_raw
    record = {
        "base_url": base_url,
        "cross_tenant": {
            "project_id": project_id,
            "request": {
                "method": "PATCH",
                "path": cross_path,
                "body": payload,
            },
            "status": cross_status,
            "body": cross_body,
            "body_raw": cross_raw,
        },
        "random_missing": {
            "project_id": missing_id,
            "request": {
                "method": "PATCH",
                "path": missing_path,
                "body": payload,
            },
            "status": missing_status,
            "body": missing_body,
            "body_raw": missing_raw,
        },
        "absent_from_projects_list": absent,
        "same_status": cross_status == missing_status,
        "same_body_raw": cross_raw == missing_raw,
        "same_response": same_response,
    }
    if out is not None:
        out.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")
        logger.info("wrote spot evidence to %s", out)
    logger.info(
        "%s cross-tenant project=%s status=%s absent_from_list=%s same_as_missing=%s",
        "PASS" if cross_status == 404 and absent and same_response else "FAIL",
        project_id,
        cross_status,
        absent,
        same_response,
    )
    return 0 if cross_status == 404 and absent and same_response else 1


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("seed-legacy")
    dump_parser = sub.add_parser("dump")
    dump_parser.add_argument("--out", type=Path, required=True)
    verify_parser = sub.add_parser("verify")
    verify_parser.add_argument("--file", type=Path, required=True)
    verify_parser.add_argument("--base-url", required=True)
    verify_parser.add_argument("--after-out", type=Path)
    second_parser = sub.add_parser("seed-second")
    second_parser.add_argument("--out", type=Path, required=True)
    spot_parser = sub.add_parser("spot")
    spot_parser.add_argument("--base-url", required=True)
    spot_parser.add_argument("--project-id", required=True)
    spot_parser.add_argument("--out", type=Path)
    args = parser.parse_args()

    if args.command == "seed-legacy":
        seed_legacy()
        return 0
    if args.command == "dump":
        dump(args.out)
        return 0
    if args.command == "verify":
        return verify(args.file, args.base_url, args.after_out)
    if args.command == "seed-second":
        project_id = seed_second()
        args.out.write_text(project_id)
        return 0
    return spot(args.base_url, args.project_id, args.out)


if __name__ == "__main__":
    raise SystemExit(main())
