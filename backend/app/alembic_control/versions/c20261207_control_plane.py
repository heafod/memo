"""控制面初始表：platform_user / tenant / tenant_membership（D1）。

Revision ID: c20261207
Revises:
Create Date: 2026-12-07
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import DATETIME as MySQL_DATETIME

revision = "c20261207"
down_revision = None
branch_labels = None
depends_on = None

UUID = sa.CHAR(36, collation="ascii_bin")


def upgrade():
    op.create_table(
        "platform_user",
        sa.Column("id", UUID, nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("is_platform_admin", sa.Boolean(), nullable=False),
        sa.Column("session_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_platform_user_username"), "platform_user", ["username"], unique=True
    )
    op.create_table(
        "tenant",
        sa.Column("id", UUID, nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("db_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("schema_version", sa.String(length=64), nullable=False),
        sa.Column("created_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_tenant_slug"), "tenant", ["slug"], unique=True)
    op.create_index(op.f("ix_tenant_db_name"), "tenant", ["db_name"], unique=True)
    op.create_table(
        "tenant_membership",
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("tenant_id", UUID, nullable=False),
        sa.Column("member_id", UUID, nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("membership_version", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenant.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["platform_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "member_id", name="uq_membership_tenant_member"
        ),
    )


def downgrade():
    op.drop_table("tenant_membership")
    op.drop_table("tenant")
    op.drop_table("platform_user")
