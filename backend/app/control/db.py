"""控制面数据库引擎与会话。"""

from collections.abc import Generator

from sqlalchemy import create_engine
from sqlmodel import Session

from app.core.config import settings

control_engine = create_engine(
    settings.control_database_url,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=5,
)


def get_control_session() -> Generator[Session]:
    with Session(control_engine) as session:
        yield session
