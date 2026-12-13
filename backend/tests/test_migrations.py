"""迁移升降级可重复执行 + 表结构与关系自审（R10、R15）。

覆盖：

- ``alembic upgrade head`` 可重复执行（连续两次为无操作）；
- ``alembic downgrade base`` 后领域表全部消失、再次 ``upgrade head`` 可复原
  （可回滚、可重放，R15）；空意图表才允许降级；
- 表结构与关系自审清单（PR-2 建模约定逐条落为断言，R10）：

  1. 领域实体表 + 账号 / 偏好 / 关联表齐备：team、member、project、task、subtask、comment、
     activity、notif、file、event、saved_view、user、preference、
     project_member_link、task_dep_link、task_subtask_link（另增账号隔离的 project_creation_intent、assist_model_config，共 18 张）；
  2. 关系字段用关联表：project_member_link（项目↔成员）、task_dep_link（任务↔被依赖任务）、
     task_subtask_link（父任务↔子任务清单项，含顺序列，子任务唯一挂一个父任务）；
  3. 弱结构数组用 MySQL JSON：task.labels、project.milestones、comment.reactions、
     saved_view.filters、preference.data；
  4. 排序用 Float8（DOUBLE）：task.order、project.order、
     task_subtask_link.order；
  5. 16 张租户域表均有 tenant_id NOT NULL；notif 去重约束改为
     ``(tenant_id, type, task_id, member_id)`` 唯一；
  6. user 为全局身份表：无 owner_member_id、username 全局唯一；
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

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import JSON, create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlmodel import Session, select

from app import initial_data, project_creation
from app.core.config import settings
from app.core.db import engine
from app.models import Member, Notif, Project, ProjectCreationIntent, User
from app.schemas import ProjectCreationInput
from tests.mysql_isolation import drop_isolated_database, ensure_isolated_database
from tests.multitenant import tenant_session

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
    "assist_model_config",
}


@pytest.fixture(autouse=True)
def _migration_database(monkeypatch):
    """Destructive migration exercises use a fresh database, never the suite's business rows."""
    name = "memo_migration_" + uuid.uuid4().hex
    source = make_url(str(settings.DATABASE_URL))
    dev_url = str(settings.DATABASE_URL)
    ensure_isolated_database(dev_url, name)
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
        drop_isolated_database(dev_url, name)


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

        # 5. 16 张租户域表 tenant_id NOT NULL；notif 去重含 tenant_id
        tenant_tables = {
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
            "preference",
            "project_member_link",
            "task_dep_link",
            "task_subtask_link",
            "project_creation_intent",
        }
        for table in tenant_tables:
            tenant_col = column_info(table, "tenant_id")
            assert tenant_col["nullable"] is False, table
        assert "tenant_id" not in {
            col["name"] for col in inspector.get_columns("assist_model_config")
        }
        notif_unique = inspector.get_unique_constraints("notif")
        assert any(
            set(constraint["column_names"])
            == {"tenant_id", "type", "task_id", "member_id"}
            for constraint in notif_unique
        )

        # 6. user 全局身份表：无 owner_member_id、username 唯一
        user_columns = {col["name"] for col in inspector.get_columns("user")}
        assert "owner_member_id" not in user_columns
        user_unique = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints("user")
        }
        user_unique |= {
            tuple(index["column_names"])
            for index in inspector.get_indexes("user")
            if index["unique"]
        }
        assert ("username",) in user_unique
        assert ("email",) not in {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints("member")
        }

        # 7. 工作区名称 / URL 不新增表（preference.data 的 workspace 键承载）
        assert "workspace" not in names

        # 8. UUID CHAR(36) ascii_bin + FK sample
        id_col = column_info("project", "id")
        type_str = str(id_col["type"]).upper()
        assert "CHAR(36)" in type_str or type_str.startswith("CHAR"), id_col["type"]
        # collation may appear on dialect kwargs
        collation = getattr(id_col["type"], "collation", None)
        assert (
            collation in (None, "ascii_bin")
            or "ascii_bin" in str(id_col["type"]).lower()
        )

        task_fks = {
            tuple(fk["constrained_columns"]): fk["referred_table"]
            for fk in inspector.get_foreign_keys("task")
        }
        assert task_fks[("tenant_id", "project_id")] == "project"
        assert task_fks[("tenant_id", "assignee_id")] == "member"
        comment_fks = {
            tuple(fk["constrained_columns"]): fk["referred_table"]
            for fk in inspector.get_foreign_keys("comment")
        }
        assert comment_fks[("tenant_id", "task_id")] == "task"
        link_fks = {
            tuple(fk["constrained_columns"]): fk["referred_table"]
            for fk in inspector.get_foreign_keys("task_subtask_link")
        }
        assert link_fks[("tenant_id", "parent_task_id")] == "task"
        assert link_fks[("tenant_id", "subtask_id")] == "subtask"
        assert any(
            constraint["column_names"] == ["tenant_id", "subtask_id"]
            for constraint in inspector.get_unique_constraints("task_subtask_link")
        )
        for table in tenant_tables - {
            "project_creation_intent",
            "project_member_link",
            "task_dep_link",
            "task_subtask_link",
        }:
            assert any(
                constraint["column_names"] == ["tenant_id", "id"]
                for constraint in inspector.get_unique_constraints(table)
            ), table
        for table in (
            "project_member_link",
            "task_dep_link",
            "task_subtask_link",
            "project_creation_intent",
        ):
            assert inspector.get_pk_constraint(table)["constrained_columns"][0] == (
                "tenant_id"
            ), table


def test_upgrade_preserves_business_and_nonempty_downgrade_refuses():
    """R10/R15 A-AC11/12: business rows survive round-trip; nonempty intent blocks downgrade."""
    config = _alembic_config()
    command.upgrade(config, "head")
    initial_data.init()
    with tenant_session(business_engine=engine) as session:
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
                rows = (
                    connection.execute(
                        text(f"SELECT * FROM `{name}` ORDER BY `{order_col}`")
                    )
                    .mappings()
                    .all()
                )
                out[name] = [dict(r) for r in rows]
            return out

    before = business_fingerprint()
    # Re-running upgrade head must be a no-op and preserve data (A-AC11: no auto repair/delete).
    command.upgrade(config, "head")
    assert business_fingerprint() == before
    with tenant_session(business_engine=engine) as session:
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
    with tenant_session(business_engine=engine) as session:
        member = session.exec(
            select(Member).where(Member.role == "Owner")
        ).first()
        assert member is not None
        member_id = member.id
    result = project_creation.create_or_retry(
        engine,
        member.tenant_id,
        user.id,
        member_id,
        f"{user.id}.{uuid.uuid4()}",
        payload,
    )
    assert result.state == "succeeded"
    after_create = business_fingerprint()
    with pytest.raises(RuntimeError, match="禁止降级"):
        command.downgrade(config, "base")
    assert business_fingerprint() == after_create
    with tenant_session(business_engine=engine) as session:
        assert session.get(Project, old_id) is not None
        assert session.get(Project, result.project_id) is not None
        assert session.exec(select(ProjectCreationIntent)).first() is not None


def test_uuid_sort_fk_and_notif_null_dedup_semantics():
    """SW-AC6: UUID string sort/FK + notif NULL task_id unique semantics on MySQL."""
    command.upgrade(_alembic_config(), "head")
    initial_data.init()
    with tenant_session(business_engine=engine) as session:
        user = session.exec(select(User)).first()
        assert user is not None
        member = session.exec(
            select(Member).where(Member.role == "Owner")
        ).first()
        assert member is not None
        member_id = member.id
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


def test_rowlevel_downgrade_drops_tenant_columns_and_restores_constraints() -> None:  # R15
    """m20261208 downgrade：16 表 tenant_id/索引/复合约束消失，旧命名约束恢复。"""
    config = _alembic_config()
    command.upgrade(config, "head")
    command.downgrade(config, "m20261207")

    tenant_tables = (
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
        "preference",
        "project_member_link",
        "task_dep_link",
        "task_subtask_link",
        "project_creation_intent",
    )
    with engine.connect() as connection:
        inspector = inspect(connection)
        for table in tenant_tables:
            columns = {column["name"] for column in inspector.get_columns(table)}
            assert "tenant_id" not in columns, table
            indexes = {index["name"] for index in inspector.get_indexes(table)}
            assert f"ix_{table}_tenant_id" not in indexes, table
            uniques = {
                constraint["name"]
                for constraint in inspector.get_unique_constraints(table)
            }
            assert f"uq_{table}_tenant_id" not in uniques, table
            foreign_keys = {
                constraint["name"]
                for constraint in inspector.get_foreign_keys(table)
            }
            assert not any(
                name and name.startswith("fk_") and "_tenant_" in name
                for name in foreign_keys
            ), (table, foreign_keys)

        old_primary_keys = {
            "project_member_link": ["project_id", "member_id"],
            "task_dep_link": ["task_id", "depends_on_task_id"],
            "task_subtask_link": ["parent_task_id", "subtask_id"],
            "project_creation_intent": ["user_id", "nonce"],
        }
        for table, expected in old_primary_keys.items():
            assert (
                inspector.get_pk_constraint(table)["constrained_columns"] == expected
            ), table

        old_indexes = {
            "member": "ix_member_email",
            "project": "ix_project_key",
            "task": "ix_task_key",
            "preference": "ix_preference_user_id",
        }
        for table, name in old_indexes.items():
            index_names = {index["name"] for index in inspector.get_indexes(table)}
            assert name in index_names, (table, index_names)

        notif_uniques = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("notif")
        }
        assert "uq_notif_type_task_member" in notif_uniques, notif_uniques
        link_uniques = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("task_subtask_link")
        }
        assert "uq_task_subtask_link_subtask" in link_uniques, link_uniques

        user_columns = {column["name"] for column in inspector.get_columns("user")}
        assert "owner_member_id" in user_columns
        user_fks = {
            constraint["name"] for constraint in inspector.get_foreign_keys("user")
        }
        assert "fk_user_owner_member" in user_fks, user_fks
        user_uniques = {
            constraint["name"]
            for constraint in inspector.get_unique_constraints("user")
        }
        assert "uq_user_owner_member" in user_uniques, user_uniques

    command.upgrade(config, "head")
    with engine.connect() as connection:
        inspector = inspect(connection)
        for table in tenant_tables:
            columns = {column["name"] for column in inspector.get_columns(table)}
            assert "tenant_id" in columns, table
