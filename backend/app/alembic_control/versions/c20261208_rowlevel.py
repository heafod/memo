"""行级隔离（第三刀）控制库：生命周期字段、角色/设置、操作与 bypass 审计。

Revision ID: c20261208
Revises: c20261207
Create Date: 2026-12-08

- tenant 增加 current_step / retention_days / deleted_at / pre_delete_status /
  updated_at，drop db_name（单业务库后不再按租户绑库）；
- schema_version 保留（cut1 回滚依赖），本刀起 deprecated；
- tenant_role / tenant_setting shape 取自 cut2 e1a00bd，不做 cherry-pick；
- tenant_membership 维持 PK(user_id, tenant_id) + UNIQUE(tenant_id, member_id)，
  member_id 已是 NOT NULL；
- 跨库无外键：membership.user_id / member_id 只做应用校验。
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME as MySQL_DATETIME

revision = "c20261208"
down_revision = "c20261207"
branch_labels = None
depends_on = None

UUID = sa.CHAR(36, collation="ascii_bin")


def upgrade() -> None:
    op.add_column(
        "tenant", sa.Column("current_step", sa.String(length=64), nullable=True)
    )
    op.add_column(
        "tenant",
        sa.Column("retention_days", sa.Integer(), nullable=False, server_default="30"),
    )
    op.add_column(
        "tenant", sa.Column("deleted_at", MySQL_DATETIME(fsp=6), nullable=True)
    )
    op.add_column(
        "tenant",
        sa.Column("pre_delete_status", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "tenant", sa.Column("updated_at", MySQL_DATETIME(fsp=6), nullable=True)
    )
    op.execute("UPDATE tenant SET updated_at = created_at WHERE updated_at IS NULL")
    op.alter_column(
        "tenant",
        "updated_at",
        existing_type=MySQL_DATETIME(fsp=6),
        nullable=False,
    )

    op.drop_index("ix_tenant_db_name", table_name="tenant")
    op.drop_column("tenant", "db_name")

    op.create_table(
        "tenant_role",
        sa.Column("tenant_id", UUID, nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("is_builtin", sa.Boolean(), nullable=False),
        sa.Column("created_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "role"),
    )
    op.create_table(
        "tenant_setting",
        sa.Column("tenant_id", UUID, nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "key"),
    )
    op.create_table(
        "operation_ledger",
        sa.Column("id", UUID, nullable=False),
        sa.Column("operator", sa.String(length=255), nullable=False),
        sa.Column("reviewer", sa.String(length=255), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", UUID, nullable=True),
        sa.Column("tenant_slug", sa.String(length=64), nullable=True),
        sa.Column("before_status", sa.String(length=16), nullable=True),
        sa.Column("after_status", sa.String(length=16), nullable=True),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.String(length=1000), nullable=True),
        sa.Column("created_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_operation_ledger_tenant_id"),
        "operation_ledger",
        ["tenant_id"],
        unique=False,
    )
    op.create_table(
        "tenant_bypass_audit",
        sa.Column("id", UUID, nullable=False),
        sa.Column("operator", sa.String(length=255), nullable=False),
        sa.Column("tenant_id", UUID, nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_tenant_bypass_audit_tenant_id"),
        "tenant_bypass_audit",
        ["tenant_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("tenant_bypass_audit")
    op.drop_table("operation_ledger")
    op.drop_table("tenant_setting")
    op.drop_table("tenant_role")

    op.add_column("tenant", sa.Column("db_name", sa.String(length=64), nullable=True))
    op.execute("UPDATE tenant SET db_name = slug WHERE db_name IS NULL")
    op.alter_column(
        "tenant", "db_name", existing_type=sa.String(length=64), nullable=False
    )
    op.create_index(op.f("ix_tenant_db_name"), "tenant", ["db_name"], unique=True)

    for name in (
        "updated_at",
        "pre_delete_status",
        "deleted_at",
        "retention_days",
        "current_step",
    ):
        op.drop_column("tenant", name)
