"""绕开租户作用域的允许清单（AC-8 / AC-23 静态扫描对照）。

键为相对 ``backend/app`` 的文件路径；值为允许的调用形态说明。新增 bypass
必须同时在此登记并在 PR 说明理由，否则 ``tools/check_tenant_scope.py`` 失败。
"""

from __future__ import annotations

ALLOWED_BYPASS_CALLS: dict[str, str] = {
    # 平台看板：显式 bypass + 审计，只输出聚合白名单字段。
    "api/routes/platform.py": "platform dashboard aggregate_only",
    # 开通/生命周期：控制库与主库跨租户数据操作，仅平台管理员/运维路径。
    "control/provisioning.py": "tenant provisioning cross-tenant writes",
    "control/lifecycle.py": "tenant lifecycle delete/purge/reconcile",
}

# 允许出现的原生 SQL（不触及 16 张租户表，或仅 MySQL 咨询锁）。
ALLOWED_RAW_SQL: dict[str, tuple[str, ...]] = {
    "project_creation.py": ("SELECT GET_LOCK(:name, 0)", "SELECT RELEASE_LOCK(:name)"),
    "backend_pre_start.py": ("SELECT 1",),
}
