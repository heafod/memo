"""MySQL 8.0 baseline schema (new chain; does not reuse PostgreSQL revisions).

Revision ID: m20261206
Revises:
Create Date: 2026-12-06

UUID columns: CHAR(36) ascii_bin storing canonical lowercase hyphenated text.
JSON columns: native MySQL JSON, whole-assignment semantics, no extra CHECK.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME as MySQL_DATETIME
import sqlmodel.sql.sqltypes

revision = "m20261206"
down_revision = None
branch_labels = None
depends_on = None

UUID = sa.CHAR(36, collation="ascii_bin")


def upgrade():
    op.create_table(
        "team",
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
        sa.Column("icon", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=True),
        sa.Column("color", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=True),
        sa.Column("desc", sqlmodel.sql.sqltypes.AutoString(length=2000), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "member",
        sa.Column("id", UUID, nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column("role", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column("team_id", UUID, nullable=True),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
        sa.Column(
            "avatar_color", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=False
        ),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column("timezone", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column("last_active_at", MySQL_DATETIME(fsp=6), nullable=True),
        sa.ForeignKeyConstraint(["team_id"], ["team.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_member_email"), "member", ["email"], unique=True)
    op.create_index(op.f("ix_member_team_id"), "member", ["team_id"], unique=False)
    op.create_table(
        "project",
        sa.Column("id", UUID, nullable=False),
        sa.Column("key", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column("icon", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=True),
        sa.Column("color", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=True),
        sa.Column("team_id", UUID, nullable=True),
        sa.Column("lead_id", UUID, nullable=True),
        sa.Column("due", sa.Date(), nullable=True),
        sa.Column("start", sa.Date(), nullable=True),
        sa.Column("fav", sa.Boolean(), nullable=False),
        sa.Column("desc", sqlmodel.sql.sqltypes.AutoString(length=4000), nullable=False),
        sa.Column(
            "milestones",
            sa.JSON(),
            server_default=sa.text("(CAST('[]' AS JSON))"),
            nullable=False,
        ),
        sa.Column("private", sa.Boolean(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("last_active_at", MySQL_DATETIME(fsp=6), nullable=True),
        sa.Column("order", sa.Double(), nullable=False),
        sa.ForeignKeyConstraint(["lead_id"], ["member.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["team_id"], ["team.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_project_key"), "project", ["key"], unique=True)
    op.create_index(op.f("ix_project_lead_id"), "project", ["lead_id"], unique=False)
    op.create_index(op.f("ix_project_team_id"), "project", ["team_id"], unique=False)
    op.create_table(
        "subtask",
        sa.Column("id", UUID, nullable=False),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column("done", sa.Boolean(), nullable=False),
        sa.Column("note", sqlmodel.sql.sqltypes.AutoString(length=5000), nullable=False),
        sa.Column("assignee_id", UUID, nullable=True),
        sa.Column("due", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(["assignee_id"], ["member.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_subtask_assignee_id"), "subtask", ["assignee_id"], unique=False)
    op.create_table(
        "user",
        sa.Column("id", UUID, nullable=False),
        sa.Column(
            "username", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False
        ),
        sa.Column(
            "hashed_password",
            sqlmodel.sql.sqltypes.AutoString(length=255),
            nullable=False,
        ),
        sa.Column("owner_member_id", UUID, nullable=True),
        sa.ForeignKeyConstraint(["owner_member_id"], ["member.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_member_id"),
    )
    op.create_index(op.f("ix_user_username"), "user", ["username"], unique=True)
    op.create_table(
        "event",
        sa.Column("id", UUID, nullable=False),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("time", sqlmodel.sql.sqltypes.AutoString(length=8), nullable=True),
        sa.Column("project_id", UUID, nullable=True),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_event_project_id"), "event", ["project_id"], unique=False)
    op.create_table(
        "preference",
        sa.Column("id", UUID, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column(
            "data",
            sa.JSON(),
            server_default=sa.text("(CAST('{}' AS JSON))"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_preference_user_id"), "preference", ["user_id"], unique=True)
    op.create_table(
        "project_member_link",
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("member_id", UUID, nullable=False),
        sa.ForeignKeyConstraint(["member_id"], ["member.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("project_id", "member_id"),
    )
    op.create_table(
        "saved_view",
        sa.Column("id", UUID, nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=120), nullable=False),
        sa.Column("layout", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column(
            "filters",
            sa.JSON(),
            server_default=sa.text("(CAST('[]' AS JSON))"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_saved_view_project_id"), "saved_view", ["project_id"], unique=False
    )
    op.create_table(
        "task",
        sa.Column("id", UUID, nullable=False),
        sa.Column("key", sqlmodel.sql.sqltypes.AutoString(length=24), nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("title", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column("assignee_id", UUID, nullable=True),
        sa.Column(
            "priority", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False
        ),
        sa.Column("due", sa.Date(), nullable=True),
        sa.Column("start", sa.Date(), nullable=True),
        sa.Column(
            "labels",
            sa.JSON(),
            server_default=sa.text("(CAST('[]' AS JSON))"),
            nullable=False,
        ),
        sa.Column("desc", sa.Text(), nullable=False),
        sa.Column(
            "estimate", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=True
        ),
        sa.Column("created_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.Column("order", sa.Double(), nullable=False),
        sa.Column("fav", sa.Boolean(), nullable=False),
        sa.Column("recur", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=True),
        sa.Column("completed_at", MySQL_DATETIME(fsp=6), nullable=True),
        sa.ForeignKeyConstraint(["assignee_id"], ["member.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_task_assignee_id"), "task", ["assignee_id"], unique=False)
    op.create_index(op.f("ix_task_key"), "task", ["key"], unique=True)
    op.create_index(op.f("ix_task_project_id"), "task", ["project_id"], unique=False)
    op.create_table(
        "activity",
        sa.Column("id", UUID, nullable=False),
        sa.Column("by_id", UUID, nullable=True),
        sa.Column("verb", sqlmodel.sql.sqltypes.AutoString(length=64), nullable=False),
        sa.Column("task_id", UUID, nullable=True),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.Column("extra", sqlmodel.sql.sqltypes.AutoString(length=512), nullable=False),
        sa.ForeignKeyConstraint(["by_id"], ["member.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["task.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_activity_by_id"), "activity", ["by_id"], unique=False)
    op.create_index(op.f("ix_activity_project_id"), "activity", ["project_id"], unique=False)
    op.create_index(op.f("ix_activity_task_id"), "activity", ["task_id"], unique=False)
    op.create_table(
        "comment",
        sa.Column("id", UUID, nullable=False),
        sa.Column("task_id", UUID, nullable=False),
        sa.Column("by_id", UUID, nullable=True),
        sa.Column("at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.Column("text", sqlmodel.sql.sqltypes.AutoString(length=10000), nullable=False),
        sa.Column(
            "reactions",
            sa.JSON(),
            server_default=sa.text("(CAST('{}' AS JSON))"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["by_id"], ["member.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["task_id"], ["task.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_comment_by_id"), "comment", ["by_id"], unique=False)
    op.create_index(op.f("ix_comment_task_id"), "comment", ["task_id"], unique=False)
    op.create_table(
        "file",
        sa.Column("id", UUID, nullable=False),
        sa.Column("project_id", UUID, nullable=False),
        sa.Column("task_id", UUID, nullable=True),
        sa.Column("name", sqlmodel.sql.sqltypes.AutoString(length=200), nullable=False),
        sa.Column("type", sqlmodel.sql.sqltypes.AutoString(length=32), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("by_id", UUID, nullable=True),
        sa.Column("at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["by_id"], ["member.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["task.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_file_by_id"), "file", ["by_id"], unique=False)
    op.create_index(op.f("ix_file_project_id"), "file", ["project_id"], unique=False)
    op.create_index(op.f("ix_file_task_id"), "file", ["task_id"], unique=False)
    op.create_table(
        "notif",
        sa.Column("id", UUID, nullable=False),
        sa.Column("type", sqlmodel.sql.sqltypes.AutoString(length=16), nullable=False),
        sa.Column("by_id", UUID, nullable=True),
        sa.Column("task_id", UUID, nullable=True),
        sa.Column("project_id", UUID, nullable=True),
        sa.Column("member_id", UUID, nullable=False),
        sa.Column("text", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False),
        sa.Column(
            "snippet", sqlmodel.sql.sqltypes.AutoString(length=2000), nullable=False
        ),
        sa.Column("at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.Column("read", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(["by_id"], ["member.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["member_id"], ["member.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["task_id"], ["task.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "type", "task_id", "member_id", name="uq_notif_type_task_member"
        ),
    )
    op.create_index(op.f("ix_notif_by_id"), "notif", ["by_id"], unique=False)
    op.create_index(op.f("ix_notif_member_id"), "notif", ["member_id"], unique=False)
    op.create_index(op.f("ix_notif_project_id"), "notif", ["project_id"], unique=False)
    op.create_index(op.f("ix_notif_task_id"), "notif", ["task_id"], unique=False)
    op.create_table(
        "task_dep_link",
        sa.Column("task_id", UUID, nullable=False),
        sa.Column("depends_on_task_id", UUID, nullable=False),
        sa.ForeignKeyConstraint(["depends_on_task_id"], ["task.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["task_id"], ["task.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("task_id", "depends_on_task_id"),
    )
    op.create_table(
        "task_subtask_link",
        sa.Column("parent_task_id", UUID, nullable=False),
        sa.Column("subtask_id", UUID, nullable=False),
        sa.Column("order", sa.Double(), nullable=False),
        sa.ForeignKeyConstraint(["parent_task_id"], ["task.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["subtask_id"], ["subtask.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("parent_task_id", "subtask_id"),
        sa.UniqueConstraint("subtask_id", name="uq_task_subtask_link_subtask"),
    )
    op.create_table(
        "project_creation_intent",
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("nonce", UUID, nullable=False),
        sa.Column(
            "request",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(CAST('{}' AS JSON))"),
        ),
        sa.Column(
            "resolved",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("(CAST('{}' AS JSON))"),
        ),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("original_project_id", UUID, nullable=True),
        sa.Column("project_id", UUID, nullable=True),
        sa.Column("failure_detail", sa.Text(), nullable=True),
        sa.Column("automatic_order_attempted", sa.Boolean(), nullable=False),
        sa.Column("created_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.Column("updated_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("user_id", "nonce"),
        sa.CheckConstraint("state IN ('processing', 'succeeded', 'failed')"),
        sa.CheckConstraint(
            "(state = 'succeeded' AND original_project_id IS NOT NULL) "
            "OR (state <> 'succeeded' AND original_project_id IS NULL)"
        ),
        # MySQL rejects CHECK on project_id when the column has ON DELETE SET NULL FK.
        # Application path still enforces: project_id set only when state=succeeded.
    )
    op.create_index(
        "ix_project_creation_intent_project_id",
        "project_creation_intent",
        ["project_id"],
    )


def downgrade():
    """Refuse schema downgrade when creation intents exist (R15 / A-AC12).

    Risk: downgrade drops the entire MySQL schema including durable creation
    mappings. Never run ``downgrade base`` against a real or production database
    (this slice uses only isolated rebuildable MySQL).
    """
    bind = op.get_bind()
    nonempty = bind.execute(
        sa.text("SELECT 1 FROM project_creation_intent LIMIT 1 FOR UPDATE")
    ).first()
    if nonempty:
        raise RuntimeError(
            "创建意图非空，禁止降级删除持久映射；请保留扩展表并参阅备份回退说明。"
            "勿对真实或生产库执行 downgrade base（本切片仅隔离可重建 MySQL）。"
        )

    op.drop_table("project_creation_intent")
    op.drop_table("task_subtask_link")
    op.drop_table("task_dep_link")
    op.drop_table("notif")
    op.drop_table("file")
    op.drop_table("comment")
    op.drop_table("activity")
    op.drop_table("task")
    op.drop_table("saved_view")
    op.drop_table("project_member_link")
    op.drop_table("preference")
    op.drop_table("event")
    op.drop_table("user")
    op.drop_table("subtask")
    op.drop_table("project")
    op.drop_table("member")
    op.drop_table("team")
