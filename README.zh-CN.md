# TLMC AutoSolver Dashboard Server

[English](./README.md) | [架构百科 Wiki](https://honglouwang.github.io/The-Last-Math-Competition-AutoSolver/zh/dashboard-server/)（[仓库 Markdown 版](https://github.com/HongLouWang/The-Last-Math-Competition-AutoSolver/blob/main/docs/wiki/zh/dashboard-server/index.md)） | [全栈统一架构 Wiki](https://honglouwang.github.io/The-Last-Math-Competition-AutoSolver/zh/fullstack/)

面向非官方项目 **[TLMC AutoSolver](https://github.com/HongLouWang/The-Last-Math-Competition-AutoSolver)**（[The Last Math Competition](https://github.com/RSI-Labs/The-Last-Math-Competition)）的 Django + Uvicorn (ASGI) 控制台后端服务。

> **免责声明**：本项目与 RSI-Labs 无任何隶属、赞助或官方合作关系。请遵守比赛规则以及你所接入的各第三方 AI 服务商或平台的服务条款。

## 安全与密钥配置（`SK/sk.json`）

所有敏感配置均从 `SK/sk.json` 加载（已被 git 忽略，切勿提交）。请复制 `SK/sk.json.example` 为 `SK/sk.json` 并填写真实值：

- `Django_Secret_Key`：密码学随机 Django 签名密钥（环境变量覆盖：`DJANGO_SECRET_KEY`）。
- `allowed_hosts`：允许的 `Host` 请求头列表，例如 `<YOUR_SERVER_HOST>` 或域名（环境变量覆盖：`DJANGO_ALLOWED_HOSTS`）。默认始终保留 `127.0.0.1` 与 `localhost`。
- `csrf_trusted_origins`：访问 POST 接口时的受信任来源列表，例如 `http://<YOUR_SERVER_HOST>:8080`（环境变量覆盖：`DJANGO_CSRF_TRUSTED_ORIGINS`）。
- `pg_url`：用于 `/healthz` 的可选只读 PostgreSQL（`tlmc` schema）探测目标（环境变量覆盖：`TLMC_PG_URL`）。
- `redis_url`：用于 `/healthz` 与签名 Redis Streams 控制通道（`tlmc:ctl:*`）的必需 Redis 连接，承载所有 `/api/v1/*` 接口（环境变量覆盖：`TLMC_REDIS_URL`）。

其他运行时环境变量（用于 Docker / `entrypoint.sh`）：`DJANGO_DEBUG`、`DJANGO_HOST`（默认 `127.0.0.1`，Compose 中为 `0.0.0.0`）、`DJANGO_PORT`（默认 `8011`）、`DJANGO_WORKERS`（默认 `2`）、`DJANGO_SK_FILE`、`DJANGO_DB_PATH` 与 `DJANGO_STATIC_ROOT`。

## 本地开发

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp SK/sk.json.example SK/sk.json
# 编辑 SK/sk.json 填入真实 Django_Secret_Key（或以 DJANGO_DEBUG=1 运行）
.venv/bin/python manage.py migrate
.venv/bin/python manage.py test
DJANGO_DEBUG=1 .venv/bin/uvicorn config.asgi:application --host 127.0.0.1 --port 8011 --reload
```

## 独立 Docker 部署

本仓库可以脱离父仓库 AutoSolver 独立克隆并部署：

```bash
cp SK/sk.json.example SK/sk.json
# 编辑 SK/sk.json 填入真实 Django_Secret_Key（以及可选的 pg_url / redis_url）
docker compose up -d --build
curl -fsS http://127.0.0.1:8011/healthz
```

## 宿主机 Docker + Apache 部署

1. 在宿主机准备 `SK/sk.json`，确保 UID `1000` 可读（`chmod 0750 SK && chmod 0640 SK/sk.json && chown root:1000 SK SK/sk.json`）。
2. 准备宿主机运行时目录：
   ```bash
   mkdir -p /opt/tlmc-dashboard-server/var /var/www/tlmc-dashboard-static
   chown -R 1000:1000 /opt/tlmc-dashboard-server/var
   chown -R 1000:www-data /var/www/tlmc-dashboard-static
   chmod 0755 /var/www/tlmc-dashboard-static
   cp deploy/docker/compose.host.yaml /opt/tlmc-dashboard-server/docker-compose.yml
   ```
3. 构建并启动容器（Uvicorn 仅绑定 `127.0.0.1:8011`）：
   ```bash
   cd /opt/tlmc-dashboard-server
   docker compose up -d --build
   ```
4. 使用 `deploy/apache/tlmc-dashboard.conf.example` 在专用端口 `8080` 启用 Apache 反向代理，并在 UFW 中放行 `8080/tcp`。

## 访问密钥、CORS 与 Redis 控制通道

1. 设置或轮换共享浏览器访问密钥（会在 `SK/sk.json` 中写入 scrypt 哈希并吊销所有现有会话）：
   ```bash
   .venv/bin/python manage.py set_access_key
   ```
   明文密钥仅打印一次；浏览器通过 `POST /api/auth/login` 换取 30 天滑动有效期 Bearer 会话令牌（按 IP 限流每分钟最多 5 次失败尝试）。
2. 配置 `SK/sk.json`（或对应环境变量覆盖）：
   - `access_key_hash`（`DASHBOARD_ACCESS_KEY_HASH`）：由 `set_access_key` 自动写入。
   - `control_hmac_key`（`TLMC_CONTROL_HMAC_KEY`）：与 AutoSolver 侧 `SK/sk.json` 一致的 64 位十六进制共享密钥。
   - `cors_allowed_origins`（`DJANGO_CORS_ALLOWED_ORIGINS`）：显式前端来源列表（禁止使用 `*`）。
   - `redis_url`（`TLMC_REDIS_URL`）：建议使用仅限 `~tlmc:ctl:*`（`-@all +xadd +blpop +ping`）的专用 Redis ACL 账号。
3. 所有 `/api/v1/*` 请求（涵盖状态、统计、题目、任务、PR、全文上下文、供应商/模型目录与 6 项单价、推理账号、Agent 预设、角色路由、GitHub 池、路由拓扑导入导出、返工、系统健康与瘦身配置共 70 个 Facade 路由）均经由 `dashboard/facade.py` 白名单映射为签名 Redis RPC 动作，由 `tlmc run control` 处理，且审计落库前自动脱敏 `api_key`、`coding_plan_key`、`monitor_api_key`、`oauth_token`、`token` 等密钥字段；无需求解器暴露 HTTP 端口或直接写 PostgreSQL。

## Streamable HTTP MCP 服务器（`/mcp`）

`Dashboard-Server` 原生内置了零新增第三方依赖的**无状态 Streamable HTTP MCP 服务器**，挂载于 `/mcp`（及 `/mcp/`），外部 AI 客户端（Antigravity、Claude Code、Cursor 等）无需本地桥接或额外开放端口即可通过 JSON-RPC 2.0 直接监控与运维 `tlmc`。

- **多 Worker 与 Apache 反代友好**：每个 `POST /mcp` 请求均为无状态自包含调用（返回 `application/json`，通知返回 `202 Accepted`，`GET`/`DELETE` 返回 `405`），可在多进程 Uvicorn（`DJANGO_WORKERS=2+`）与 Apache `mod_proxy_http` 拓扑下稳定运行，无需粘性会话或长连接 SSE。
- **双模 Bearer 鉴权**：通过 `Authorization: Bearer <secret>` 认证，同时支持现有 30 天滑动 `Session` 令牌（审计操作者记为 `mcp:session-<id>`）与静态 `Access Key`（审计操作者记为 `mcp:access-key`，受 `LoginAttempt` 每分钟每 IP 5 次失败限流及 5 分钟进程内 SHA-256 摘要缓存保护）。
- **客户端配置示例（Antigravity / Claude Code / Cursor）**：
  ```json
  {
    "mcpServers": {
      "tlmc": {
        "type": "http",
        "url": "https://<YOUR_SERVER_HOST>/mcp",
        "headers": {
          "Authorization": "Bearer <YOUR_ACCESS_KEY_OR_SESSION_TOKEN>"
        }
      }
    }
  }
  ```
- **工具目录、只读资源与审计过滤**：暴露 **77 个 1:1 扁平 MCP 工具**（37 个只读 + 40 个写操作，完整覆盖全部 70 个 Facade RPC 动作、分块组装的 `artifacts_read_pdf` 及 6 个 Dashboard 本地健康/审计/会话工具），附带严格 JSON Schema 校验与标准 MCP `annotations`；同时提供只读 `tlmc://*` 资源（`tlmc://status`、`tlmc://config`、`tlmc://health`、`tlmc://routing/roles`、`tlmc://problems/{problem_id}`、`tlmc://tasks/{task_id}`、`tlmc://tasks/{task_id}/artifacts/pdf`、`tlmc://runs/{run_id}`）。所有写工具均自动记录到 `AuditLog`（`method="MCP"`、`path="/mcp/<tool_name>"`）并在落库前递归脱敏敏感凭证，可通过 `GET /api/v1/audit-logs?method=MCP`（或 `audit_logs_list` 工具）过滤查看。

## 开源协议

本项目基于 [GNU General Public License v3.0 (GPL-3.0)](./LICENSE) 协议开源。
