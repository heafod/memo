"""租户作用域公共出口（业务库单引擎 + TenantSession）。"""

from app.tenancy.bypass_whitelist import ALLOWED_BYPASS_CALLS, ALLOWED_RAW_SQL
from app.tenancy.constants import (
    BUILTIN_ROLES,
    DEFAULT_RETENTION_DAYS,
    DEFAULT_TENANT_ID,
    DEFAULT_TENANT_NAME,
    DEFAULT_TENANT_SLUG,
    TENANT_TABLE_NAMES,
    default_tenant_id,
)
from app.tenancy.scope import (
    TENANT_MODELS,
    TenantScopeError,
    TenantSession,
    bypass_tenant,
)

__all__ = [
    "ALLOWED_BYPASS_CALLS",
    "ALLOWED_RAW_SQL",
    "BUILTIN_ROLES",
    "DEFAULT_RETENTION_DAYS",
    "DEFAULT_TENANT_ID",
    "DEFAULT_TENANT_NAME",
    "DEFAULT_TENANT_SLUG",
    "TENANT_MODELS",
    "TENANT_TABLE_NAMES",
    "TenantScopeError",
    "TenantSession",
    "bypass_tenant",
    "default_tenant_id",
]
