import warnings
from typing import Literal

from pydantic import AnyUrl, HttpUrl, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine.url import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Use top level .env file (one level above ./backend/)
        env_file="../.env",
        env_ignore_empty=True,
        extra="ignore",
    )
    API_PREFIX: str = "/api"
    PROJECT_NAME: str
    SECRET_KEY: str
    FASTAPI_ENV: Literal["development", "production", "staging"] | None = None
    DATABASE_URL: AnyUrl
    # 控制面独立库；未设置时由 DATABASE_URL 的库名派生 ``<db>_control``。
    CONTROL_DATABASE_URL: AnyUrl | None = None
    # 仅用于隔离环境/bootstrap 创建控制库与测试库；生产可由 DBA 预建。
    MYSQL_ROOT_PASSWORD: str | None = None
    # 生产前端与后端不同源时（本地 Vite 开发）的 CORS 白名单来源
    FRONTEND_HOST: str = "http://localhost:5173"
    # 上传文件内容存储目录（R4b；compose 卷挂载于此，元数据入库）
    FILES_DIR: str = "/data/files"
    SENTRY_DSN: HttpUrl | None = None
    # 管理员初始账号（R12）：initial_data 幂等创建；非 development 环境拒绝默认值
    FIRST_SUPERUSER: str = "admin@example.com"
    FIRST_SUPERUSER_PASSWORD: str = "changethis"

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def _use_pymysql_driver(cls, value: str | AnyUrl) -> str:
        database_url = str(value)
        for scheme in ("mysql://", "mariadb://"):
            if database_url.startswith(scheme):
                return database_url.replace(scheme, "mysql+pymysql://", 1)
        if database_url.startswith("mysql+pymysql://"):
            return database_url
        raise ValueError(
            "DATABASE_URL 须为 MySQL 连接串（mysql:// 或 mysql+pymysql://）"
        )

    @field_validator("CONTROL_DATABASE_URL", mode="before")
    @classmethod
    def _control_use_pymysql_driver(cls, value: str | AnyUrl | None) -> str | None:
        if value in (None, ""):
            return None
        database_url = str(value)
        for scheme in ("mysql://", "mariadb://"):
            if database_url.startswith(scheme):
                return database_url.replace(scheme, "mysql+pymysql://", 1)
        if database_url.startswith("mysql+pymysql://"):
            return database_url
        raise ValueError(
            "CONTROL_DATABASE_URL 须为 MySQL 连接串（mysql:// 或 mysql+pymysql://）"
        )

    @property
    def control_database_url(self) -> str:
        """控制面连接串：显式配置优先，否则派生 ``<业务库名>_control``。"""
        if self.CONTROL_DATABASE_URL is not None:
            return str(self.CONTROL_DATABASE_URL)
        parsed = make_url(str(self.DATABASE_URL))
        if not parsed.database:
            raise ValueError("DATABASE_URL 缺少库名，无法派生控制库")
        return parsed.set(database=f"{parsed.database}_control").render_as_string(
            hide_password=False
        )

    def _check_default_secret(self, var_name: str, value: str | None) -> None:
        if value == "changethis":
            # R8：部署日志中文；保留变量名与 "changethis" 便于定位
            message = (
                f'{var_name} 仍为默认值 "changethis"，存在安全风险，部署前必须修改'
            )
            if self.FASTAPI_ENV == "development":
                warnings.warn(message, stacklevel=1)
            else:
                raise ValueError(message)

    @model_validator(mode="after")
    def _enforce_non_default_secrets(self) -> Settings:
        self._check_default_secret("SECRET_KEY", self.SECRET_KEY)
        self._check_default_secret(
            "FIRST_SUPERUSER_PASSWORD", self.FIRST_SUPERUSER_PASSWORD
        )
        password = make_url(str(self.DATABASE_URL)).password
        self._check_default_secret("DATABASE_URL password", password)
        return self


settings = Settings()  # type: ignore # ty: ignore[unused-ignore-comment]
