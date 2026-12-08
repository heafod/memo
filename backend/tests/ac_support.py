"""AC 验收共用辅助：隔离库、平台账号、全量租户业务行与子进程运行。"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from app.control.bootstrap import SENTINEL_PASSWORD_HASH
from app.control.db import control_engine
from app.control.models import PlatformUser, TenantMembership
from app.core.config import settings
from app.core.db import engine as business_engine
from app.core.security import get_password_hash
from app.models import (
    Activity,
    Comment,
    Event,
    File,
    Member,
    Notif,
    Preference,
    Project,
    ProjectCreationIntent,
    ProjectMemberLink,
    SavedView,
    Subtask,
    Task,
    TaskDepLink,
    TaskSubtaskLink,
    Team,
    User,
)
from app.tenancy import TenantSession
from tests.multitenant import tenant_session

BACKEND_DIR = Path(__file__).resolve().parents[1]
PASSWORD = "Tenant-Ac-Passw0rd-1"


@dataclass(frozen=True)
class IsolatedPair:
    business_db: str
    control_db: str
    business_url: str
    control_url: str
    business_engine: Engine
    control_engine: Engine


def _url_with_db(url: str, db_name: str) -> str:
    parsed = make_url(url)
    rendered = parsed.set(database=db_name).render_as_string(hide_password=False)
    if rendered.startswith("mysql://"):
        rendered = rendered.replace("mysql://", "mysql+pymysql://", 1)
    return rendered


@contextmanager
def isolated_pair(prefix: str = "memo_ac") -> Generator[IsolatedPair]:
    """创建一次性的业务库 + 控制库，退出时删除（走 root 授权）。"""
    from tests.mysql_isolation import drop_isolated_database, ensure_isolated_database

    suffix = uuid.uuid4().hex[:12]
    business_db = f"{prefix}_biz_{suffix}"
    control_db = f"{prefix}_ctl_{suffix}"
    dev_url = str(settings.DATABASE_URL)
    ensure_isolated_database(dev_url, business_db)
    ensure_isolated_database(dev_url, control_db)
    business_url = _url_with_db(dev_url, business_db)
    control_url = _url_with_db(dev_url, control_db)
    business = create_engine(business_url, pool_pre_ping=True)
    control = create_engine(control_url, pool_pre_ping=True)
    try:
        yield IsolatedPair(
            business_db=business_db,
            control_db=control_db,
            business_url=business_url,
            control_url=control_url,
            business_engine=business,
            control_engine=control,
        )
    finally:
        business.dispose()
        control.dispose()
        drop_isolated_database(dev_url, business_db)
        drop_isolated_database(dev_url, control_db)


def subprocess_env(pair: IsolatedPair | None = None) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "PROJECT_NAME": "memo",
            "SECRET_KEY": "changethis",
            "FIRST_SUPERUSER_PASSWORD": "changethis",
            "FASTAPI_ENV": "development",
        }
    )
    if pair is not None:
        env["DATABASE_URL"] = pair.business_url
        env["CONTROL_DATABASE_URL"] = pair.control_url
    return env


def run_python(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    timeout: int = 180,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(BACKEND_DIR),
        env=env or subprocess_env(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def create_platform_account(
    *,
    username: str | None = None,
    password: str = PASSWORD,
    is_platform_admin: bool = False,
) -> PlatformUser:
    username = username or f"ac-{uuid.uuid4().hex}@example.com"
    with Session(control_engine) as session:
        user = PlatformUser(
            username=username,
            hashed_password=get_password_hash(password),
            is_platform_admin=is_platform_admin,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        session.expunge(user)
        return user


def drop_platform_account(user_id: uuid.UUID) -> None:
    with Session(control_engine) as session:
        for row in session.exec(
            select(TenantMembership).where(TenantMembership.user_id == user_id)
        ).all():
            session.delete(row)
        stored = session.get(PlatformUser, user_id)
        if stored is not None:
            session.delete(stored)
        session.commit()
    with tenant_session() as business:
        user = business.get(User, user_id)
        if user is not None:
            business.delete(user)
            business.commit()


@dataclass(frozen=True)
class TenantRows:
    team_id: uuid.UUID
    member_id: uuid.UUID
    project_id: uuid.UUID
    task_id: uuid.UUID
    subtask_id: uuid.UUID
    comment_id: uuid.UUID
    file_id: uuid.UUID
    event_id: uuid.UUID
    view_id: uuid.UUID
    notif_id: uuid.UUID


def seed_full_tenant(
    tenant_id: uuid.UUID, *, user_id: uuid.UUID, tag: str
) -> TenantRows:
    """在指定租户写入 16 张业务表各至少一行（真实 ORM + 复合外键）。"""
    with tenant_session(tenant_id) as session:
        team = Team(name=f"{tag} team")
        session.add(team)
        session.flush()
        member = Member(
            name=f"{tag} member",
            email=f"{tag}-{uuid.uuid4().hex}@example.com",
            role="Owner",
            team_id=team.id,
        )
        session.add(member)
        session.flush()
        project = Project(
            key=f"{tag[:3].upper()}{uuid.uuid4().hex[:5].upper()}",
            name=f"{tag} project",
            team_id=team.id,
            lead_id=member.id,
        )
        session.add(project)
        session.flush()
        task = Task(
            key=f"{project.key}-1",
            project_id=project.id,
            title=f"{tag} task",
            assignee_id=member.id,
        )
        task2 = Task(
            key=f"{project.key}-2",
            project_id=project.id,
            title=f"{tag} task 2",
            assignee_id=member.id,
        )
        session.add(task)
        session.add(task2)
        session.flush()
        subtask = Subtask(title=f"{tag} subtask", assignee_id=member.id)
        session.add(subtask)
        session.flush()
        session.add(
            TaskSubtaskLink(parent_task_id=task.id, subtask_id=subtask.id, order=1)
        )
        session.add(ProjectMemberLink(project_id=project.id, member_id=member.id))
        session.add(TaskDepLink(task_id=task.id, depends_on_task_id=task2.id))
        comment = Comment(task_id=task.id, by_id=member.id, text=f"{tag} comment")
        session.add(comment)
        session.add(
            Activity(
                by_id=member.id,
                verb="created",
                task_id=task.id,
                project_id=project.id,
            )
        )
        notif = Notif(
            type="assign",
            by_id=member.id,
            task_id=task.id,
            project_id=project.id,
            member_id=member.id,
            text=f"{tag} notif",
        )
        session.add(notif)
        record = File(
            project_id=project.id,
            task_id=task.id,
            name=f"{tag}.txt",
            type="doc",
            size_bytes=12,
            by_id=member.id,
        )
        session.add(record)
        calendar_event = Event(
            title=f"{tag} event", date="2026-12-20", project_id=project.id
        )
        session.add(calendar_event)
        view = SavedView(
            project_id=project.id,
            name=f"{tag} view",
            layout="list",
            filters=[],
        )
        session.add(view)
        session.add(Preference(user_id=user_id, data={"tag": tag}))
        session.add(
            ProjectCreationIntent(
                user_id=user_id,
                nonce=uuid.uuid4(),
                request={"tag": tag},
                resolved={"tasks": []},
                state="succeeded",
                project_id=project.id,
                original_project_id=project.id,
            )
        )
        session.commit()
        return TenantRows(
            team_id=team.id,
            member_id=member.id,
            project_id=project.id,
            task_id=task.id,
            subtask_id=subtask.id,
            comment_id=comment.id,
            file_id=record.id,
            event_id=calendar_event.id,
            view_id=view.id,
            notif_id=notif.id,
        )


def business_count(
    tenant_id: uuid.UUID, table: str, engine: Engine | None = None
) -> int:
    with (engine or business_engine).connect() as connection:
        return int(
            connection.execute(
                text(f"SELECT COUNT(*) FROM `{table}` WHERE tenant_id = :tid"),
                {"tid": str(tenant_id)},
            ).scalar_one()
        )


def control_count(
    tenant_id: uuid.UUID, table: str, engine: Engine | None = None
) -> int:
    with (engine or control_engine).connect() as connection:
        return int(
            connection.execute(
                text(f"SELECT COUNT(*) FROM `{table}` WHERE tenant_id = :tid"),
                {"tid": str(tenant_id)},
            ).scalar_one()
        )


def tenant_session_for(
    tenant_id: uuid.UUID, engine: Engine | None = None
) -> TenantSession:
    return tenant_session(tenant_id, engine)


def delete_tenant_rows(
    tenant_id: uuid.UUID,
    *,
    business: Engine | None = None,
    control: Engine | None = None,
) -> None:
    """测试清理：按子→父顺序物理删除租户业务行与控制库租户三表。"""
    from app.control.lifecycle import TENANT_DELETE_ORDER
    from app.control.models import TenantMembership, TenantRole, TenantSetting

    with Session(business or business_engine) as session:
        for table in TENANT_DELETE_ORDER:
            session.execute(
                text(f"DELETE FROM `{table}` WHERE tenant_id = :tid"),
                {"tid": str(tenant_id)},
            )
        session.commit()
    with Session(control or control_engine) as session:
        for model in (TenantMembership, TenantRole, TenantSetting):
            session.execute(
                text(f"DELETE FROM `{model.__tablename__}` WHERE tenant_id = :tid"),
                {"tid": str(tenant_id)},
            )
        session.commit()


__all__ = [
    "BACKEND_DIR",
    "PASSWORD",
    "IsolatedPair",
    "TenantRows",
    "business_count",
    "control_count",
    "create_platform_account",
    "drop_platform_account",
    "isolated_pair",
    "run_python",
    "seed_full_tenant",
    "subprocess_env",
    "tenant_session_for",
    "SENTINEL_PASSWORD_HASH",
    "Iterator",
]
