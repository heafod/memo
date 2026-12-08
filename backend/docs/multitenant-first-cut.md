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

## 5. 验收覆盖与证据（按实际断言）

不按“AC-x 已覆盖”笼统声明。下表只写现有测试或证据文件实际断言到的范围；
未显式断言的标为部分/间接，避免把需求条目当成已验证结论。

| AC                           | 级别                         | 对应测试 / 证据                                                                                                                                             | 实际断言与缺口                                                                                                                                                                                                           |
| ---------------------------- | ---------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| AC-1 归属完整性              | 部分/间接                    | `tests/api/test_multitenant.py::test_tenant1_migration_mirror_preserves_identity`                                                                           | 只断言 tenant #1 的 `platform_user.id`、membership、业务镜像 id/owner 一致；未逐表校验 Project/Team/成员关系唯一租户，也没有跨租户 `Project.team_id`/成员引用拒绝用例。                                                  |
| AC-2 读隔离                  | 部分（项目/快照通道）        | `::test_read_write_isolation_between_tenants`、`::test_channels_consistent_and_no_cross_tenant_leak`                                                        | 断言 T2 项目不出现在 T1 的 `/api/projects`、`/api/snapshot`、`/api/notifs`，直接 ID PATCH 返回 404；未覆盖 teams/members/settings 与浏览器搜索。                                                                         |
| AC-3 写隔离                  | 部分                         | `::test_read_write_isolation_between_tenants`、`::test_role_operation_matrix`                                                                               | 仅对跨租户 Project PATCH 断言拒绝；删除项目、成员添加/移除、改角色的跨租户写没有专项用例；角色矩阵覆盖的是租户内拒绝。                                                                                                   |
| AC-4 错误口径                | 直接（项目 PATCH；未测耗时） | `::test_read_write_isolation_between_tenants`、AC-8 `ac8-spot.json`                                                                                         | 跨租户项目与不存在 UUID 的 PATCH 状态码、响应体逐字一致；未对耗时做断言。                                                                                                                                                |
| AC-5 成员作用域              | 部分/间接                    | `::test_cross_tenant_role_is_independent`、`::test_role_operation_matrix`                                                                                   | 断言同账号在不同租户角色独立、租户内成员操作矩阵；没有“T1 成员列表只含 T1 用户”的专项断言。                                                                                                                              |
| AC-6 上下文与切换            | 直接（API + 页面）           | `::test_multi_tenant_login_switch_and_tamper`；`frontend/tests/tenant-session.test.ts`；页面自证 `/data/shared/verify/memo-multitenant-first-cut-r1-fix/`   | 切换 T2 后 `/users/me` 角色为 Guest；无权 tenant 403；篡改 Cookie 401，不回落默认租户。页面自证：登录/选租户后离开 `/login`；T1↔T2 双向切换后侧栏、首页项目表与前端搜索无需刷新即按新租户重建，实体 query key 带 `tid`。 |
| AC-7 成员添加边界            | 延后                         | —                                                                                                                                                           | 本刀未实现/未测试。                                                                                                                                                                                                      |
| AC-8 存量迁移                | 直接（脚本 + 原始证据）      | `backend/scripts/ac8_visible_projects.py`；`/data/shared/verify/memo-multitenant-first-cut/ac8-before.json`、`ac8-after.json`、`ac8-spot.json`、`README.md` | 三个存量账号迁移前后完整可见项目 ID 清单逐项一致；随机 UUID spot 与不存在响应逐字一致；隔离 compose 新卷执行。                                                                                                           |
| AC-9 既有规则不放宽          | 部分/间接                    | 全量后端测试中的 R23/R24/R25/R29 现有用例                                                                                                                   | 没有多租户专项断言；以既有排序、快照裁剪、分享入口、读写/归档用例不回归作为间接证据。                                                                                                                                    |
| AC-10 全链路一致             | 直接（API + 页面）           | `::test_channels_consistent_and_no_cross_tenant_leak`、`frontend/tests/search.test.ts`、`frontend/tests/tenant-session.test.ts`；页面自证同上目录           | API/snapshot/notifs 集合一致且无跨租户泄露；切换瞬间页面项目表、侧栏与 `/search?q=Beta` 均只含新租户实体（旧租户 MOB-124 不出现），与 API/snapshot 一致。                                                                |
| AC-11 退出即失效             | 部分                         | `::test_membership_revocation_invalidates_session`、`::test_password_change_invalidates_old_cookie`                                                         | 覆盖移出成员/改密后下一次请求 401；未覆盖主动登出的服务端失效，也未显式断言“其他租户不受影响”。                                                                                                                          |
| AC-12 角色矩阵               | 直接                         | `::test_role_operation_matrix`                                                                                                                              | T1/T2 × Owner/Admin/Member/Guest × 成员添加/移除/改角色、建项目、改设置逐格断言；拒绝时目标数据不变。                                                                                                                    |
| AC-13 跨租户角色独立         | 直接                         | `::test_cross_tenant_role_is_independent`                                                                                                                   | 同账号 T2 Guest 被拒建项目、T1 Owner 可建；切换后权限按当前租户生效。                                                                                                                                                    |
| AC-14 移出即失效             | 部分/间接                    | `::test_membership_revocation_invalidates_session`                                                                                                          | 只断言被移出后 `/users/me` 401；没有“同一会话继续访问 T2 正常、无需重新登录”的专项用例。                                                                                                                                 |
| AC-15 平台看板口径           | 延后                         | —                                                                                                                                                           | 平台看板未实现。                                                                                                                                                                                                         |
| AC-16 账号唯一               | 直接                         | `::test_members_api_reuses_platform_account`                                                                                                                | 复用同一 `platform_user`、只新增 T2 membership、不新建账号；登录返回两租户列表。                                                                                                                                         |
| AC-17 平台身份与租户成员解耦 | 部分/间接                    | `::test_platform_admin_without_membership_is_denied`                                                                                                        | 只断言无 membership 的平台管理员登录 403；没有平台会话直接请求项目/成员/设置明细被拒的专项用例。                                                                                                                         |

### 验收证据位置

- AC-8：`backend/scripts/ac8_visible_projects.py`（`seed-legacy` / `dump` /
  `verify --after-out` / `seed-second` / `spot --out`）与
  `/data/shared/verify/memo-multitenant-first-cut/` 下的原始 JSON、spot 请求/
  响应全文和 `README.md`（复现命令、端口、清理记录）。
- AC-6 / AC-10 页面级：`frontend/tests/tenant-session.test.ts`（租户作用域 key、会话边界保留 me 观察者、切换保留租户列表）与
  `/data/shared/verify/memo-multitenant-first-cut-r1-fix/summary.md`（隔离 compose 双租户浏览器自证、截图与网络记录）。
- AC-10：`tests/api/test_multitenant.py::test_channels_consistent_and_no_cross_tenant_leak`
  与 `frontend/tests/search.test.ts`。
- AC-12：`tests/api/test_multitenant.py::test_role_operation_matrix`。
- AC-16：`tests/api/test_multitenant.py::test_members_api_reuses_platform_account`。

页面层已补浏览器自证（登录→选租户→切换→首页表/侧栏/搜索，双向）；
其余页面（项目详情、成员/团队等）仍以 API/快照/通知断言、前端单测与
lint/tsc/build 作为替代证据。
