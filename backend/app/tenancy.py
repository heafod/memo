"""租户业务库引擎注册表：小池 + LRU + 全局上限（D1）。

每个租户独立 database；请求按 Cookie 中的 ``tid`` 解析租户后取对应 engine。
同一进程内最多保留 ``MAX_ENGINES`` 个 engine，超出时关闭最久未使用的池。
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine.url import make_url

from app.core.config import settings

_IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")
MAX_ENGINES = 8


class TenantEngineRegistry:
    def __init__(self, max_engines: int = MAX_ENGINES) -> None:
        self._max_engines = max_engines
        self._engines: OrderedDict[str, Engine] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, db_name: str) -> Engine:
        if not _IDENT_RE.fullmatch(db_name):
            raise ValueError(f"非法租户库名：{db_name!r}")
        with self._lock:
            engine = self._engines.get(db_name)
            if engine is not None:
                self._engines.move_to_end(db_name)
                return engine
            base = make_url(str(settings.DATABASE_URL))
            url = base.set(database=db_name).render_as_string(hide_password=False)
            engine = create_engine(
                url,
                pool_pre_ping=True,
                pool_size=2,
                max_overflow=1,
                pool_recycle=1800,
            )
            self._engines[db_name] = engine
            while len(self._engines) > self._max_engines:
                _, evicted = self._engines.popitem(last=False)
                evicted.dispose()
            return engine

    def clear(self) -> None:
        with self._lock:
            for engine in self._engines.values():
                engine.dispose()
            self._engines.clear()


registry = TenantEngineRegistry()
