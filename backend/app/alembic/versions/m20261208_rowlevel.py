"""行级隔离（第三刀）业务库：16 表 tenant_id、复合唯一/主键/外键、回填 default。

Revision ID: m20261208
Revises: m20261207
Create Date: 2026-12-08

顺序（spec v3.3 §三.3）：加 nullable tenant_id → 按父行回填 default →
drop 旧全局唯一/主键 → 建新复合唯一/主键 → tenant_id NOT NULL → 加复合外键。

默认租户 id 解析优先级：``alembic -x default_tenant_id=<uuid>`` →
``ROWLEVEL_DEFAULT_TENANT_ID`` → 控制库 ``tenant.slug='default'`` → 稳定常量。
非 default 租户的中止与备份不在 Alembic 内，由 ``scripts/migrate_rowlevel.py``
在 DDL 前完成。
"""

import os
import uuid

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.mysql import DATETIME as MySQL_DATETIME

revision = "m20261208"
down_revision = "m20261207"
branch_labels = None
depends_on = None

UUID = sa.CHAR(36, collation="ascii_bin")
FALLBACK_TENANT_ID = "00000000-0000-0000-0000-000000000001"

TENANT_TABLES = (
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

TENANT_ID_UNIQUE_TABLES = (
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
)

COMPOSITE_FOREIGN_KEYS = (
    (
        "fk_task_tenant_project",
        "task",
        "project",
        ["tenant_id", "project_id"],
    ),
    (
        "fk_comment_tenant_task",
        "comment",
        "task",
        ["tenant_id", "task_id"],
    ),
    (
        "fk_activity_tenant_project",
        "activity",
        "project",
        ["tenant_id", "project_id"],
    ),
    (
        "fk_notif_tenant_member",
        "notif",
        "member",
        ["tenant_id", "member_id"],
    ),
    (
        "fk_file_tenant_project",
        "file",
        "project",
        ["tenant_id", "project_id"],
    ),
    (
        "fk_saved_view_tenant_project",
        "saved_view",
        "project",
        ["tenant_id", "project_id"],
    ),
    (
        "fk_project_member_link_tenant_project",
        "project_member_link",
        "project",
        ["tenant_id", "project_id"],
    ),
    (
        "fk_project_member_link_tenant_member",
        "project_member_link",
        "member",
        ["tenant_id", "member_id"],
    ),
    (
        "fk_task_dep_link_tenant_task",
        "task_dep_link",
        "task",
        ["tenant_id", "task_id"],
    ),
    (
        "fk_task_dep_link_tenant_dep",
        "task_dep_link",
        "task",
        ["tenant_id", "depends_on_task_id"],
    ),
    (
        "fk_task_subtask_link_tenant_parent",
        "task_subtask_link",
        "task",
        ["tenant_id", "parent_task_id"],
    ),
    (
        "fk_task_subtask_link_tenant_subtask",
        "task_subtask_link",
        "subtask",
        ["tenant_id", "subtask_id"],
    ),
)

NEW_UNIQUE_CONSTRAINTS = (
    ("uq_member_tenant_email", "member", ["tenant_id", "email"]),
    ("uq_project_tenant_key", "project", ["tenant_id", "key"]),
    ("uq_task_tenant_key", "task", ["tenant_id", "key"]),
    ("uq_preference_tenant_user", "preference", ["tenant_id", "user_id"]),
    (
        "uq_notif_tenant_type_task_member",
        "notif",
        ["tenant_id", "type", "task_id", "member_id"],
    ),
    (
        "uq_task_subtask_link_tenant_subtask",
        "task_subtask_link",
        ["tenant_id", "subtask_id"],
    ),
)

OLD_LINK_PRIMARY_KEYS = (
    ("project_member_link", "project_id, member_id"),
    ("task_dep_link", "task_id, depends_on_task_id"),
    ("task_subtask_link", "parent_task_id, subtask_id"),
    ("project_creation_intent", "user_id, nonce"),
)

NEW_LINK_PRIMARY_KEYS = (
    ("project_member_link", "tenant_id, project_id, member_id"),
    ("task_dep_link", "tenant_id, task_id, depends_on_task_id"),
    ("task_subtask_link", "tenant_id, parent_task_id, subtask_id"),
    ("project_creation_intent", "tenant_id, user_id, nonce"),
)


def _bind():
    return op.get_bind()


def _exec(sql: str, **params: object) -> None:
    _bind().execute(sa.text(sql), params)


def _inspector() -> sa.Inspector:
    return sa.inspect(_bind())


def _default_tenant_id() -> str:
    xargs = context.get_x_argument(as_dictionary=True)
    value = xargs.get("default_tenant_id") or os.environ.get(
        "ROWLEVEL_DEFAULT_TENANT_ID"
    )
    if value:
        return str(uuid.UUID(value))
    try:
        from sqlalchemy import create_engine, text

        from app.core.config import settings

        engine = create_engine(settings.control_database_url)
        try:
            with engine.connect() as connection:
                row = connection.execute(
                    text("SELECT id FROM tenant WHERE slug = 'default' LIMIT 1")
                ).first()
                if row is not None:
                    return str(uuid.UUID(str(row[0])))
        finally:
            engine.dispose()
    except Exception:  # 控制库尚未建立时回退稳定常量
        pass
    return FALLBACK_TENANT_ID


def _drop_foreign_key(table: str, columns: list[str]) -> None:
    wanted = [column.lower() for column in columns]
    for fk in _inspector().get_foreign_keys(table):
        if [column.lower() for column in fk["constrained_columns"]] == wanted:
            name = fk["name"]
            if not name:
                raise RuntimeError(f"{table} 外键缺少名称：{columns}")
            op.drop_constraint(name, table, type_="foreignkey")
            return
    raise RuntimeError(f"{table} 未找到外键：{columns}")


def _drop_unique(table: str, columns: list[str]) -> None:
    wanted = [column.lower() for column in columns]
    inspector = _inspector()
    for constraint in inspector.get_unique_constraints(table):
        if [(column or "").lower() for column in constraint["column_names"]] == wanted:
            name = constraint["name"]
            if name is None:
                raise RuntimeError(f"{table} 唯一约束缺少名称：{columns}")
            op.drop_constraint(name, table, type_="unique")
            return
    for index in inspector.get_indexes(table):
        if index.get("unique") and [
            (column or "").lower() for column in index["column_names"]
        ] == wanted:
            name = index["name"]
            if name is None:
                raise RuntimeError(f"{table} 唯一索引缺少名称：{columns}")
            op.drop_index(name, table_name=table)
            return
    raise RuntimeError(f"{table} 未找到唯一约束：{columns}")


def _add_tenant_columns() -> None:
    for table in TENANT_TABLES:
        op.add_column(table, sa.Column("tenant_id", UUID, nullable=True))
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])


def _backfill(tenant_id: str) -> None:
    for table in ("team", "member", "project", "task"):
        _exec(
            f"UPDATE `{table}` SET tenant_id = :tid WHERE tenant_id IS NULL",
            tid=tenant_id,
        )
    _exec(
        "UPDATE task_subtask_link l JOIN task t ON l.parent_task_id = t.id "
        "SET l.tenant_id = t.tenant_id WHERE l.tenant_id IS NULL"
    )
    _exec(
        "UPDATE subtask s JOIN task_subtask_link l ON l.subtask_id = s.id "
        "SET s.tenant_id = l.tenant_id WHERE s.tenant_id IS NULL"
    )
    _exec(
        "UPDATE subtask SET tenant_id = :tid WHERE tenant_id IS NULL", tid=tenant_id
    )
    _exec(
        "UPDATE comment c JOIN task t ON c.task_id = t.id "
        "SET c.tenant_id = t.tenant_id WHERE c.tenant_id IS NULL"
    )
    _exec(
        "UPDATE activity a JOIN project p ON a.project_id = p.id "
        "SET a.tenant_id = p.tenant_id WHERE a.tenant_id IS NULL"
    )
    _exec(
        "UPDATE notif n JOIN member m ON n.member_id = m.id "
        "SET n.tenant_id = m.tenant_id WHERE n.tenant_id IS NULL"
    )
    _exec(
        "UPDATE file f JOIN project p ON f.project_id = p.id "
        "SET f.tenant_id = p.tenant_id WHERE f.tenant_id IS NULL"
    )
    _exec(
        "UPDATE event e JOIN project p ON e.project_id = p.id "
        "SET e.tenant_id = p.tenant_id WHERE e.tenant_id IS NULL"
    )
    _exec(
        "UPDATE event SET tenant_id = :tid WHERE tenant_id IS NULL", tid=tenant_id
    )
    _exec(
        "UPDATE saved_view v JOIN project p ON v.project_id = p.id "
        "SET v.tenant_id = p.tenant_id WHERE v.tenant_id IS NULL"
    )
    _exec(
        "UPDATE preference SET tenant_id = :tid WHERE tenant_id IS NULL",
        tid=tenant_id,
    )
    _exec(
        "UPDATE project_member_link l JOIN project p ON l.project_id = p.id "
        "SET l.tenant_id = p.tenant_id WHERE l.tenant_id IS NULL"
    )
    _exec(
        "UPDATE task_dep_link l JOIN task t ON l.task_id = t.id "
        "SET l.tenant_id = t.tenant_id WHERE l.tenant_id IS NULL"
    )
    _exec(
        "UPDATE project_creation_intent i JOIN project p ON i.project_id = p.id "
        "SET i.tenant_id = p.tenant_id WHERE i.tenant_id IS NULL"
    )
    _exec(
        "UPDATE project_creation_intent SET tenant_id = :tid WHERE tenant_id IS NULL",
        tid=tenant_id,
    )


def _drop_old_constraints() -> None:
    _drop_foreign_key("user", ["owner_member_id"])
    _drop_foreign_key("task", ["project_id"])
    _drop_foreign_key("comment", ["task_id"])
    _drop_foreign_key("activity", ["project_id"])
    _drop_foreign_key("notif", ["member_id"])
    _drop_foreign_key("file", ["project_id"])
    _drop_foreign_key("saved_view", ["project_id"])
    _drop_foreign_key("preference", ["user_id"])
    for table, columns in (
        ("project_member_link", ["project_id"]),
        ("project_member_link", ["member_id"]),
        ("task_dep_link", ["task_id"]),
        ("task_dep_link", ["depends_on_task_id"]),
        ("task_subtask_link", ["parent_task_id"]),
        ("task_subtask_link", ["subtask_id"]),
    ):
        _drop_foreign_key(table, columns)

    op.drop_index("ix_member_email", table_name="member")
    op.drop_index("ix_project_key", table_name="project")
    op.drop_index("ix_task_key", table_name="task")
    op.drop_index("ix_preference_user_id", table_name="preference")
    _drop_unique("notif", ["type", "task_id", "member_id"])
    _drop_unique("task_subtask_link", ["subtask_id"])
    _drop_unique("user", ["owner_member_id"])

    for table, _ in OLD_LINK_PRIMARY_KEYS:
        op.execute(f"ALTER TABLE `{table}` DROP PRIMARY KEY")
    op.drop_column("user", "owner_member_id")


def _add_new_constraints() -> None:
    for table in TENANT_ID_UNIQUE_TABLES:
        op.create_unique_constraint(f"uq_{table}_tenant_id", table, ["tenant_id", "id"])
    for name, table, columns in NEW_UNIQUE_CONSTRAINTS:
        op.create_unique_constraint(name, table, columns)
    for table, columns in NEW_LINK_PRIMARY_KEYS:
        op.execute(f"ALTER TABLE `{table}` ADD PRIMARY KEY ({columns})")


def _enforce_not_null() -> None:
    for table in TENANT_TABLES:
        op.alter_column(
            table,
            "tenant_id",
            existing_type=UUID,
            existing_nullable=True,
            nullable=False,
        )


def _add_composite_foreign_keys() -> None:
    for name, table, parent, columns in COMPOSITE_FOREIGN_KEYS:
        op.create_foreign_key(
            name,
            table,
            parent,
            columns,
            ["tenant_id", "id"],
            ondelete="CASCADE",
        )
    op.create_foreign_key(
        "fk_preference_user",
        "preference",
        "user",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )


def upgrade() -> None:
    tenant_id = _default_tenant_id()
    _add_tenant_columns()
    _backfill(tenant_id)
    _drop_old_constraints()
    _add_new_constraints()
    _enforce_not_null()
    _add_composite_foreign_keys()


def downgrade() -> None:
    bind = op.get_bind()
    nonempty = bind.execute(
        sa.text("SELECT 1 FROM project_creation_intent LIMIT 1 FOR UPDATE")
    ).first()
    if nonempty:
        raise RuntimeError(
            "创建意图非空，禁止降级删除租户列；请保留行级隔离 schema 并参阅备份回退说明。"
            "勿对真实或生产库执行 downgrade base（本切片仅隔离可重建 MySQL）。"
        )

    for name, table, _parent, _columns in COMPOSITE_FOREIGN_KEYS:
        op.drop_constraint(name, table, type_="foreignkey")
    op.drop_constraint("fk_preference_user", "preference", type_="foreignkey")

    for table in TENANT_ID_UNIQUE_TABLES:
        op.drop_constraint(f"uq_{table}_tenant_id", table, type_="unique")
    for name, table, _columns in NEW_UNIQUE_CONSTRAINTS:
        op.drop_constraint(name, table, type_="unique")
    for table, _ in NEW_LINK_PRIMARY_KEYS:
        op.execute(f"ALTER TABLE `{table}` DROP PRIMARY KEY")
    for table, columns in OLD_LINK_PRIMARY_KEYS:
        op.execute(f"ALTER TABLE `{table}` ADD PRIMARY KEY ({columns})")

    op.create_index("ix_member_email", "member", ["email"], unique=True)
    op.create_index("ix_project_key", "project", ["key"], unique=True)
    op.create_index("ix_task_key", "task", ["key"], unique=True)
    op.create_index(
        "ix_preference_user_id", "preference", ["user_id"], unique=True
    )
    op.create_unique_constraint(
        "uq_notif_type_task_member", "notif", ["type", "task_id", "member_id"]
    )
    op.create_unique_constraint(
        "uq_task_subtask_link_subtask", "task_subtask_link", ["subtask_id"]
    )

    op.add_column("user", sa.Column("owner_member_id", UUID, nullable=True))
    op.create_foreign_key(
        "fk_user_owner_member",
        "user",
        "member",
        ["owner_member_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_user_owner_member", "user", ["owner_member_id"]
    )

    for name, table, parent, columns in (
        ("task", "task", "project", ["project_id"]),
        ("comment", "comment", "task", ["task_id"]),
        ("activity", "activity", "project", ["project_id"]),
        ("notif", "notif", "member", ["member_id"]),
        ("file", "file", "project", ["project_id"]),
        ("saved_view", "saved_view", "project", ["project_id"]),
        ("project_member_link_p", "project_member_link", "project", ["project_id"]),
        ("project_member_link_m", "project_member_link", "member", ["member_id"]),
        ("task_dep_link_t", "task_dep_link", "task", ["task_id"]),
        (
            "task_dep_link_d",
            "task_dep_link",
            "task",
            ["depends_on_task_id"],
        ),
        (
            "task_subtask_link_p",
            "task_subtask_link",
            "task",
            ["parent_task_id"],
        ),
        (
            "task_subtask_link_s",
            "task_subtask_link",
            "subtask",
            ["subtask_id"],
        ),
    ):
        op.create_foreign_key(name, table, parent, columns, ["id"], ondelete="CASCADE")
    op.create_foreign_key(
        "preference_user_fk",
        "preference",
        "user",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )

    for table in TENANT_TABLES:
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)
        op.drop_column(table, "tenant_id")
