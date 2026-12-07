"""Add assist_model_config singleton (R31 / IA-AC5).

Revision ID: m20261207
Revises: m20261206
Create Date: 2026-12-07

Stores instance-level OpenAI-compatible model endpoint settings.
API key is persisted in DB only (never committed to the repo); reads mask it.
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import DATETIME as MySQL_DATETIME
import sqlmodel.sql.sqltypes

revision = "m20261207"
down_revision = "m20261206"
branch_labels = None
depends_on = None

UUID = sa.CHAR(36, collation="ascii_bin")


def upgrade():
    op.create_table(
        "assist_model_config",
        sa.Column("id", UUID, nullable=False),
        sa.Column(
            "endpoint_url",
            sqlmodel.sql.sqltypes.AutoString(length=500),
            nullable=False,
        ),
        sa.Column(
            "model_id",
            sqlmodel.sql.sqltypes.AutoString(length=200),
            nullable=False,
        ),
        sa.Column(
            "api_key",
            sqlmodel.sql.sqltypes.AutoString(length=500),
            nullable=False,
        ),
        sa.Column("updated_at", MySQL_DATETIME(fsp=6), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade():
    """Refuse before dropping when creation intents exist (R15 / A-AC12).

    Head revision must guard first: otherwise a ``downgrade base`` would drop
    this table before ``m20261206`` can refuse (MySQL DDL is non-transactional).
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
    op.drop_table("assist_model_config")
