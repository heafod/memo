# Memo 官方 MCP（R30）

本产品提供官方 MCP 服务，供标准 MCP 客户端以现有 memo 账号操作本实例。MCP 是附加接口，不取代 REST（R11），也不另开直写数据库路径。

## 传输与进程

- **传输**：stdio（官方首刀；MCP 进程不另占 TCP 端口）。
- **形态**：与 backend 同环境的附加进程，只调用本实例已有 HTTP API。
- **认证**：`memo_auth_login` 走 `POST /api/auth/login`，会话 Cookie（R12）只留在该 MCP 进程内存；不进仓，不出现在工具清单或返回值。不是无认证服务。

## 启动（隔离 / 本地）

1. 按仓库 README「快速开始」或 compose 拉起本实例的 MySQL 8.0、backend（以及可选前端）。
2. 确认 API 可访问（例如 `curl -sf http://127.0.0.1:8000/health`；隔离环境则换成该实例地址）。
3. 在 `backend/` 目录启动 MCP（将 API 基址指向**同一**实例）：

```bash
cd backend
export MEMO_MCP_API_BASE=http://127.0.0.1:8000   # 隔离实例改成该 API 基址
uv run python -m app.mcp
```

进程会阻塞在 stdio 上等待 MCP 客户端；日志在 stderr。

## 客户端连接示例

以 Cursor / Claude Desktop 等支持 stdio 的 MCP 宿主为例（路径按本机仓库调整）：

```json
{
  "mcpServers": {
    "memo": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/memo/backend", "python", "-m", "app.mcp"],
      "env": {
        "MEMO_MCP_API_BASE": "http://127.0.0.1:8000"
      }
    }
  }
}
```

不要把真实密码写进配置文件并提交进仓。登录时由客户端调用 `memo_auth_login` 传入账号口令。

## 首刀工具

| 工具 | HTTP |
| --- | --- |
| `memo_auth_login` | `POST /api/auth/login` |
| `memo_auth_me` | `GET /api/auth/users/me` |
| `memo_get_snapshot` | `GET /api/snapshot` |
| `memo_submit_project_creation` | `POST /api/project-creations/{intent_id}` |
| `memo_get_project_creation` | `GET /api/project-creations/{intent_id}` |
| `memo_create_task` | `POST /api/tasks` |
| `memo_update_task` | `PATCH /api/tasks/{task_id}` |

输入 schema 与现有 HTTP 请求体 / 路径参数对齐。未认证的业务调用失败，对用户可见说明为中文。

## 明确不做

- 不提供直连数据库、任意 SQL、导出连接串或绕过鉴权的工具。
- 不接入用户自带的第三方 MCP 地址作为本产品的官方入口。
- 密钥与口令不进仓。
