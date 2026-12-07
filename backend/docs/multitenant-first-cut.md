# 多租户第一刀（tenant #1）

本文件记录 D1–D4 决策在本仓库的落地方式、tenant #1 一次性迁移/回滚步骤，以及
本刀覆盖范围。需求包见 `/data/shared/intents/memo-multitenant-first-cut-spec-v2.md`。

## 1. 路线（D1–D4）

- **D1 隔离**：中心身份库（独立 `<业务库名>_control`）+ 每租户业务库。
  控制面表：`platform_user`、`tenant`、`tenant_membership`；18 张业务表不变。
- **D2 存量迁移**：现有 `app` 库登记为 `tenant.slug=default`；回滚口径为逐库备份 +
  保留切换窗口，不自动回滚。
- **D3 登录/切换**：登录先查控制库。单租户直接签发完整 Cookie；多租户返回
  `TenantSelection` 且只签发待选 Cookie（无 `tid`）。`POST /api/auth/switch-tenant`
  校验 active membership 后重签完整 Cookie。不做子域名/路径前缀。
- **D4 默认租户**：现有用户自动拥有 default 租户 membership，无需重新邀请。

Cookie 载荷：`uid`（platform_user.id）、`tid`（tenant.id）、`sv`（账号会话版本）、
`mv`（membership 版本）、`iat`。改密递增 `sv`，移出成员递增 `mv` 并置
`status=revoked`，旧 Cookie 立即失效。

## 2. 租户内 user 镜像

- `user.id == platform_user.id`；
- `user.owner_member_id == tenant_membership.member_id`；
- 业务库 `user.hashed_password` 固定为不可验证哨兵 `"!"`，认证只走控制库；
- 请求依赖在已关联时校验镜像与 membership 指向同一成员；未关联（NULL）按历史
  状态放行到端点，由端点返回 422「当前用户没有关联成员」。

## 3. 会话与切库

- `get_db` 从 Cookie 取 `tid` → 控制库 `tenant.db_name` → `TenantEngineRegistry`
  （小池 `pool_size=2`、`max_overflow=1`、LRU、上限 8 个 engine）→ 业务 Session。
- `get_current_user` 校验：账号 active、`sv`、租户 active、membership active、
  `mv`、业务镜像存在。
- 绕过 `SessionDep` 的路径：项目创建意图改用 `session.get_bind()`；
  `initial_data.init(db_engine=...)`、`backend_pre_start.wait_for_db(db_engine=...)`
  可显式传入目标库，缺省仍为 tenant #1 的全局 engine（prestart 引导用途）。

## 4. tenant #1 迁移（仅隔离 compose 演练）

入口：`backend/scripts/migrate-tenant1.sh`（先备份业务 `user` 表，再执行
`alembic upgrade head` → `app.initial_data` → `app.control.bootstrap`）。
`prestart.sh` 也会在业务初始数据后执行 `python -m app.control.bootstrap`，幂等。

```bash
cd backend
DATABASE_URL=mysql+pymysql://memo:***@db:3306/app \
CONTROL_DATABASE_URL=mysql+pymysql://memo:***@db:3306/app_control \
MYSQL_ROOT_PASSWORD=*** \
bash scripts/migrate-tenant1.sh
```

演练约束：仅使用隔离 compose 与新建库；不连接生产/真实库。迁移前必须确认
`origin/main` 基线并保留业务库备份。

### 回滚（手工，D2 不自动回滚）

1. 停止 backend，确认没有新写入；
2. `python -m app.control.migrate restore <备份文件>` 恢复 `user.hashed_password`
   与 `owner_member_id`；
3. 删除或禁用控制库中的 `tenant` / `tenant_membership`（或直接删除控制库）；
4. 回退 backend 镜像/代码并重启，继续使用旧认证路径。

## 5. 本刀覆盖与延后

- 覆盖：AC-1~6、AC-8~14、AC-16、AC-17；
- 延后：AC-7、AC-15；
- 未实现：子域名/路径前缀租户、跨租户聚合看板、平台管理后台。

### 验收断言位置

- AC-8 迁移演练：`backend/scripts/ac8_visible_projects.py`（`seed-legacy` /
  `dump` / `verify` / `seed-second` / `spot`）。隔离 compose 内先导出迁移前
  每个存量用户的可见项目 ID，迁移后用同一账号登录逐项比对，并抽查第二租户
  项目返回 404 且与「不存在」逐字一致。
- AC-10 全链路一致：`tests/api/test_multitenant.py::test_channels_consistent_and_no_cross_tenant_leak`（`/api/projects`、
  `/api/snapshot`、`/api/notifs` 集合一致且无跨租户泄露）＋ 前端搜索单测
  `frontend/tests/search.test.ts`。
- AC-12 角色矩阵：`tests/api/test_multitenant.py::test_role_operation_matrix`
  （Owner/Admin/Member/Guest × 成员添加/移除/改角色、建项目、改设置，T1/T2
  各一遍；拒绝时目标数据不变）。
- AC-16 账号复用：`::test_members_api_reuses_platform_account`（经 members
  HTTP 接口把已属 T1 的邮箱加入 T2，复用同一 `platform_user`、只新增 T2
  membership、不新建账号）。

页面层（渲染、交互、浏览器内搜索页）仍缺浏览器 E2E；当前以 API/快照/通知
断言、前端搜索单测与 lint/tsc/build 作为替代证据。
