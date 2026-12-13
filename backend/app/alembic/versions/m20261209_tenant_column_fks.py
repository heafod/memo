"""租户列外键复合化（P0-2）+ 前缀冗余索引清理（P1-1）。

Revision ID: m20261209
Revises: m20261208
Create Date: 2026-12-10

15 个 tenant-scoped 单列外键改为 ``(tenant_id, <col>) → <parent>(tenant_id, id)``，
使 DB 拒绝跨租户引用；同时删除 16 个 ``ix_<table>_tenant_id``（与各表以
``tenant_id`` 开头的 PK/唯一索引构成最左前缀冗余），并为新复合外键补
``(tenant_id, <col>)`` 最左前缀索引。

MySQL 不允许复合外键在包含 NOT NULL 列时使用 ``ON DELETE SET NULL``，故新复合
外键为 ``RESTRICT``；应用层在 ORM flush 前把引用列置 NULL（``app.models`` 的
``before_flush`` 监听），保持原先「删除父行 → 子行引用清空、子行保留」的语义。

``preference.user_id`` 指向全局 ``user``，保持单列，不在本迁移范围。

已知限制：``RESTRICT`` 对绕过 ORM 的删除（原生 SQL、Core/批量 ``delete()``）仍然
生效，不会自动清空引用列；这类路径需由调用方自行先置 NULL 或改为 ORM 删除。
"""

import sqlalchemy as sa
from alembic import op

revision = "m20261209"
down_revision = "m20261208"
branch_labels = None
depends_on = None

TENANT_COLUMN_FOREIGN_KEYS = (
    ("fk_member_tenant_team", "member", "team", "team_id"),
    ("fk_project_tenant_team", "project", "team", "team_id"),
    ("fk_project_tenant_lead", "project", "member", "lead_id"),
    ("fk_task_tenant_assignee", "task", "member", "assignee_id"),
    ("fk_subtask_tenant_assignee", "subtask", "member", "assignee_id"),
    ("fk_comment_tenant_by", "comment", "member", "by_id"),
    ("fk_activity_tenant_by", "activity", "member", "by_id"),
    ("fk_activity_tenant_task", "activity", "task", "task_id"),
    ("fk_notif_tenant_by", "notif", "member", "by_id"),
    ("fk_notif_tenant_task", "notif", "task", "task_id"),
    ("fk_notif_tenant_project", "notif", "project", "project_id"),
    ("fk_file_tenant_task", "file", "task", "task_id"),
    ("fk_file_tenant_by", "file", "member", "by_id"),
    ("fk_event_tenant_project", "event", "project", "project_id"),
    (
        "fk_project_creation_intent_tenant_project",
        "project_creation_intent",
        "project",
        "project_id",
    ),
)

REDUNDANT_TENANT_INDEX_TABLES = (
    "activity",
    "comment",
    "event",
    "file",
    "member",
    "notif",
    "preference",
    "project",
    "project_creation_intent",
    "project_member_link",
    "saved_view",
    "subtask",
    "task",
    "task_dep_link",
    "task_subtask_link",
    "team",
)

LEGACY_FOREIGN_KEY_SUFFIX = "_single"

def _inspector() -> sa.Inspector:
    return sa.inspect(op.get_bind())


def _drop_foreign_key(table: str, column: str, parent: str) -> None:
    for fk in _inspector().get_foreign_keys(table):
        constrained = [item.lower() for item in fk["constrained_columns"]]
        if constrained == [column.lower()] and fk["referred_table"] == parent:
            name = fk["name"]
            if not name:
                raise RuntimeError(f"{table}.{column} 外键缺少名称")
            op.drop_constraint(name, table, type_="foreignkey")
            return
    raise RuntimeError(f"{table} 未找到单列外键：{column} → {parent}")


def _index_name(table: str, column: str) -> str:
    return f"ix_{table}_tenant_{column}"


def upgrade() -> None:
    for _name, table, parent, column in TENANT_COLUMN_FOREIGN_KEYS:
        _drop_foreign_key(table, column, parent)

    for table in REDUNDANT_TENANT_INDEX_TABLES:
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)

    for _name, table, _parent, column in TENANT_COLUMN_FOREIGN_KEYS:
        op.create_index(_index_name(table, column), table, ["tenant_id", column])

    for name, table, parent, column in TENANT_COLUMN_FOREIGN_KEYS:
        op.create_foreign_key(
            name,
            table,
            parent,
            ["tenant_id", column],
            ["tenant_id", "id"],
            ondelete="RESTRICT",
        )


def downgrade() -> None:
    for name, table, _parent, _column in TENANT_COLUMN_FOREIGN_KEYS:
        op.drop_constraint(name, table, type_="foreignkey")

    for _name, table, _parent, column in TENANT_COLUMN_FOREIGN_KEYS:
        op.drop_index(_index_name(table, column), table_name=table)

    for table in REDUNDANT_TENANT_INDEX_TABLES:
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])

    for _name, table, parent, column in TENANT_COLUMN_FOREIGN_KEYS:
        op.create_foreign_key(
            f"fk_{table}_{column}{LEGACY_FOREIGN_KEY_SUFFIX}",
            table,
            parent,
            [column],
            ["id"],
            ondelete="SET NULL",
        )
