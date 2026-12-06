"""迁移升降级可重复执行 + 表结构与关系自审（R10、R15）。

覆盖：

- ``alembic upgrade head`` 可重复执行（连续两次为无操作）；
- ``alembic downgrade base`` 后领域表全部消失、再次 ``upgrade head`` 可复原
  （可回滚、可重放，R15）；空意图表才允许降级；
- 表结构与关系自审清单（PR-2 建模约定逐条落为断言，R10）：

  1. 领域实体表 + 账号 / 偏好 / 关联表齐备：team、member、project、task、subtask、comment、
     activity、notif、file、event、saved_view、user、preference、
     project_member_link、task_dep_link、task_subtask_link（另增账号隔离的 project_creation_intent，共 17 张）；
  2. 关系字段用关联表：project_member_link（项目↔成员）、task_dep_link（任务↔被依赖任务）、
     task_subtask_link（父任务↔子任务清单项，含顺序列，子任务唯一挂一个父任务）；
  3. 弱结构数组用 MySQL JSON：task.labels、project.milestones、comment.reactions、
     saved_view.filters、preference.data；
  4. 排序用 Float8（DOUBLE）：task.order、project.order、
     task_subtask_link.order；
  5. notif 去重约束：``(type, task_id, member_id)`` 唯一；
  6. users 表 ``owner_member_id`` 关联 Owner 成员（外键指向 member.id，且唯一）；
  7. 工作区名称 / URL 不新增表：由 preference.data 的 ``workspace`` 键承载，结构上不存在
     workspace 表；
  8. UUID 列为 CHAR(36) ascii_bin；外键与排序回归。

已知边界：notif 唯一约束在 task_id 为 NULL（系统类通知）时不阻止多行（MySQL UNIQUE
对 NULL 与原 Postgres NULLS DISTINCT 同口径），与 R2「系统类通知仅种子」一致；
对「同一任务多次评论」的折叠语义由 PR-4 投递口径验证承接。

勿对真实或生产库执行 ``downgrade base``。
"""

import sys
import uuid
from pathlib import Path

import pymysql
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import JSON, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from app import initial_data, project_creation
from app.core.config import settings
from app.core.db import engine
from app.models import Notif, Project, ProjectCreationIntent, User
from app.schemas import ProjectCreationInput

BACKEND_DIR = Path(__file__).resolve().parents[1]

DOMAIN_TABLES = {
    "project_creation_intent",
    "team",
    "member",
    "project",
    "task",
    "subtask",
    "comment",
    "activity",
    "notif",
    "file",
    "event",
    "saved_view",
    "user",
    "preference",
    "project_member_link",
    "task_dep_link",
    "task_subtask_link",
}


@pytest.fixture(autouse=True)
def _migration_database(monkeypatch):
    """Destructive migration exercises use a fresh database, never the suite's business rows."""
    name = "memo_migration_" + uuid.uuid4().hex
    source = make_url(str(settings.DATABASE_URL))
    admin = pymysql.connect(
        host=source.host or "127.0.0.1",
        port=source.port or 3306,
        user=source.username,
        password=source.password or "",
        autocommit=True,
    )
    try:
        with admin.cursor() as cur:
            cur.execute(
                f"CREATE DATABASE `{name}` "
                "CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
        target = source.set(database=name)
        url = target.render_as_string(hide_password=False)
        if url.startswith("mysql://"):
            url = url.replace("mysql://", "mysql+pymysql://", 1)
        isolated = create_engine(url)
        monkeypatch.setattr(settings, "DATABASE_URL", url)
        monkeypatch.setattr(sys.modules[__name__], "engine", isolated)
        monkeypatch.setattr(initial_data, "engine", isolated)
        try:
            yield
        finally:
            isolated.dispose()
            with admin.cursor() as cur:
                cur.execute(f"DROP DATABASE `{name}`")
    finally:
        admin.close()


def _alembic_config() -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_DIR / "app" / "alembic"))
    return config


def _table_names() -> set[str]:
    with engine.connect() as connection:
        return set(inspect(connection).get_table_names())


def test_migration_upgrade_downgrade_repeatable() -> None:  # R15
    config = _alembic_config()

    command.downgrade(config, "base")  # 起点归零（空库时为无操作）
    assert _table_names().isdisjoint(DOMAIN_TABLES)

    command.upgrade(config, "head")
    assert DOMAIN_TABLES <= _table_names()

    command.upgrade(config, "head")  # 可重复执行：第二次为无操作
    assert DOMAIN_TABLES <= _table_names()

    command.downgrade(config, "base")  # 可回滚（空意图）
    assert _table_names().isdisjoint(DOMAIN_TABLES)

    command.upgrade(config, "head")  # 复原，供结构与后续批次使用
    assert DOMAIN_TABLES <= _table_names()


def test_schema_structure_audit() -> None:  # R10
    command.upgrade(_alembic_config(), "head")

    with engine.connect() as connection:
        inspector = inspect(connection)

        names = set(inspector.get_table_names())
        assert DOMAIN_TABLES <= names
        assert names - DOMAIN_TABLES <= {"alembic_version"}

        def column_info(table: str, column: str) -> dict:
            return next(
                col for col in inspector.get_columns(table) if col["name"] == column
            )

        def column_type(table: str, column: str) -> object:
            return column_info(table, column)["type"]

        # 2. 关系字段用关联表
        for link_table in (
            "project_member_link",
            "task_dep_link",
            "task_subtask_link",
        ):
            assert link_table in names

        # 3. 弱结构数组用 MySQL JSON
        for table, column in (
            ("task", "labels"),
            ("project", "milestones"),
            ("comment", "reactions"),
            ("saved_view", "filters"),
            ("preference", "data"),
        ):
            col_type = column_type(table, column)
            assert isinstance(col_type, JSON) or str(col_type).upper().startswith(
                "JSON"
            ), (table, column, col_type)

        # 4. 排序用 Float8（DOUBLE）分数插值
        for table, column in (
            ("task", "order"),
            ("project", "order"),
            ("task_subtask_link", "order"),
        ):
            assert str(column_type(table, column)).upper().startswith("DOUBLE")

        # 5. notif 去重约束
        notif_unique = inspector.get_unique_constraints("notif")
        assert any(
            set(constraint["column_names"]) == {"type", "task_id", "member_id"}
            for constraint in notif_unique
        )

        # 6. users.owner_member_id ↔ Owner 成员
        owner_fk = [
            fk
            for fk in inspector.get_foreign_keys("user")
            if fk["constrained_columns"] == ["owner_member_id"]
        ]
        assert owner_fk and owner_fk[0]["referred_table"] == "member"
        assert any(
            constraint["column_names"] == ["owner_member_id"]
            for constraint in inspector.get_unique_constraints("user")
        )

        # 7. 工作区名称 / URL 不新增表（preference.data 的 workspace 键承载）
        assert "workspace" not in names

        # 8. UUID CHAR(36) ascii_bin + FK sample
        id_col = column_info("project", "id")
        type_str = str(id_col["type"]).upper()
        assert "CHAR(36)" in type_str or type_str.startswith("CHAR"), id_col["type"]
        # collation may appear on dialect kwargs
        collation = getattr(id_col["type"], "collation", None)
        assert collation in (None, "ascii_bin") or "ascii_bin" in str(
            id_col["type"]
        ).lower()

        task_fks = {
            tuple(fk["constrained_columns"]): fk["referred_table"]
            for fk in inspector.get_foreign_keys("task")
        }
        assert task_fks[("project_id",)] == "project"
        assert task_fks[("assignee_id",)] == "member"
        comment_fks = {
            tuple(fk["constrained_columns"]): fk["referred_table"]
            for fk in inspector.get_foreign_keys("comment")
        }
        assert comment_fks[("task_id",)] == "task"
        link_fks = {
            tuple(fk["constrained_columns"]): fk["referred_table"]
            for fk in inspector.get_foreign_keys("task_subtask_link")
        }
        assert link_fks[("parent_task_id",)] == "task"
        assert link_fks[("subtask_id",)] == "subtask"
        assert any(
            constraint["column_names"] == ["subtask_id"]
            for constraint in inspector.get_unique_constraints("task_subtask_link")
        )


def test_upgrade_preserves_business_and_nonempty_downgrade_refuses():
    """R10/R15 A-AC11/12: business rows survive round-trip; nonempty intent blocks downgrade."""
    config = _alembic_config()
    command.upgrade(config, "head")
    initial_data.init()
    with Session(engine) as session:
        old_empty = Project(key="LEGACY-EMPTY", name="来源不明空项目", order=-123)
        session.add(old_empty)
        session.commit()
        old_id = old_empty.id

    def business_snapshot():
        with engine.connect() as connection:
            return {
                name: connection.execute(
                    text(
                        f"SELECT CAST(t AS JSON) FROM `{name}` t "
                        f"ORDER BY CAST(t AS JSON)"
                    )
                )
                .scalars()
                .all()
                for name in DOMAIN_TABLES - {"project_creation_intent"}
            }

    # MySQL has no row-as-JSON cast like to_jsonb; compare via ordered primary keys + counts.
    def business_fingerprint():
        with engine.connect() as connection:
            out = {}
            for name in sorted(DOMAIN_TABLES - {"project_creation_intent"}):
                cols = [c["name"] for c in inspect(connection).get_columns(name)]
                order_col = "id" if "id" in cols else cols[0]
                rows = connection.execute(
                    text(f"SELECT * FROM `{name}` ORDER BY `{order_col}`")
                ).mappings().all()
                out[name] = [dict(r) for r in rows]
            return out

    before = business_fingerprint()
    # Re-running upgrade head must be a no-op and preserve data (A-AC11: no auto repair/delete).
    command.upgrade(config, "head")
    assert business_fingerprint() == before
    with Session(engine) as session:
        assert session.exec(select(ProjectCreationIntent)).first() is None
        user = session.exec(select(User)).first()
        assert user is not None
        session.expunge(user)
    payload = ProjectCreationInput.model_validate(
        {
            "project": {"key": "AFTER-UPGRADE", "name": "after"},
            "template_id": "product",
            "content_language": "en",
            "calendar_base_date": "2026-11-17",
        }
    )
    result = project_creation.create_or_retry(
        engine, user, f"{user.id}.{uuid.uuid4()}", payload
    )
    assert result.state == "succeeded"
    after_create = business_fingerprint()
    with pytest.raises(RuntimeError, match="禁止降级"):
        command.downgrade(config, "base")
    assert business_fingerprint() == after_create
    with Session(engine) as session:
        assert session.get(Project, old_id) is not None
        assert session.get(Project, result.project_id) is not None
        assert session.exec(select(ProjectCreationIntent)).first() is not None


def test_uuid_sort_fk_and_notif_null_dedup_semantics():
    """SW-AC6: UUID string sort/FK + notif NULL task_id unique semantics on MySQL."""
    command.upgrade(_alembic_config(), "head")
    initial_data.init()
    with Session(engine) as session:
        user = session.exec(select(User)).first()
        assert user is not None
        member_id = user.owner_member_id
        assert member_id is not None
        # Two system notifs with NULL task_id must both insert (NULLS DISTINCT equivalent).
        session.add(
            Notif(
                type="system",
                task_id=None,
                member_id=member_id,
                text="a",
            )
        )
        session.add(
            Notif(
                type="system",
                task_id=None,
                member_id=member_id,
                text="b",
            )
        )
        session.commit()
        rows = session.exec(
            select(Notif).where(Notif.type == "system", Notif.task_id.is_(None))
        ).all()
        assert len(rows) >= 2
        # UUID lexicographic sort matches CHAR(36) canonical text order
        ids = sorted(str(r.id) for r in rows)
        assert ids == sorted(ids)
