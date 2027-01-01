# TLMC AutoSolver Dashboard Server

[中文版](./README.zh-CN.md) | [Architecture Wiki](https://honglouwang.github.io/The-Last-Math-Competition-AutoSolver/dashboard-server/) ([GitHub Markdown](https://github.com/HongLouWang/The-Last-Math-Competition-AutoSolver/blob/main/docs/wiki/dashboard-server/index.md)) | [Full-Stack Wiki](https://honglouwang.github.io/The-Last-Math-Competition-AutoSolver/fullstack/)

Django + Uvicorn (ASGI) dashboard service for **[TLMC AutoSolver](https://github.com/HongLouWang/The-Last-Math-Competition-AutoSolver)**, an unofficial pipeline for [The Last Math Competition](https://github.com/RSI-Labs/The-Last-Math-Competition).

> **Disclaimer:** This project is not affiliated with, endorsed by, or maintained by RSI-Labs. Please respect the competition rules and the terms of service of any third-party AI provider or platform you connect.

## Security & Secrets (`SK/sk.json`)

All sensitive settings are loaded from `SK/sk.json` (git-ignored; never committed). Copy `SK/sk.json.example` to `SK/sk.json` and fill in real values:

- `Django_Secret_Key`: cryptographically random Django signing key (env override: `DJANGO_SECRET_KEY`).
- `allowed_hosts`: list of accepted `Host` headers, such as your `<YOUR_SERVER_HOST>` or domain (env override: `DJANGO_ALLOWED_HOSTS`). `127.0.0.1` and `localhost` are always retained.
- `csrf_trusted_origins`: list of trusted origins when accessing POST endpoints, e.g. `http://<YOUR_SERVER_HOST>:8080` (env override: `DJANGO_CSRF_TRUSTED_ORIGINS`).
- `pg_url`: optional read-only PostgreSQL (`tlmc` schema) probe target for `/healthz` (env override: `TLMC_PG_URL`).
- `redis_url`: required Redis connection for `/healthz` and the signed Redis Streams control channel (`tlmc:ctl:*`) backing all `/api/v1/*` endpoints (env override: `TLMC_REDIS_URL`).

Additional runtime environment variables (used in Docker / `entrypoint.sh`): `DJANGO_DEBUG`, `DJANGO_HOST` (default `127.0.0.1`, `0.0.0.0` in Compose), `DJANGO_PORT` (default `8011`), `DJANGO_WORKERS` (default `2`), `DJANGO_SK_FILE`, `DJANGO_DB_PATH`, and `DJANGO_STATIC_ROOT`.

## Local Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp SK/sk.json.example SK/sk.json
# Edit SK/sk.json with a real Django_Secret_Key (or run with DJANGO_DEBUG=1)
.venv/bin/python manage.py migrate
.venv/bin/python manage.py test
DJANGO_DEBUG=1 .venv/bin/uvicorn config.asgi:application --host 127.0.0.1 --port 8011 --reload
```

## Standalone Docker Deployment

This repository can be cloned and deployed independently of the parent AutoSolver repository:

```bash
cp SK/sk.json.example SK/sk.json
# Edit SK/sk.json with a real Django_Secret_Key (and optional pg_url / redis_url)
docker compose up -d --build
curl -fsS http://127.0.0.1:8011/healthz
```

## Host Docker + Apache Deployment

1. Prepare `SK/sk.json` on the host with permissions readable by UID `1000` (`chmod 0750 SK && chmod 0640 SK/sk.json && chown root:1000 SK SK/sk.json`).
2. Prepare host runtime directories:
   ```bash
   mkdir -p /opt/tlmc-dashboard-server/var /var/www/tlmc-dashboard-static
   chown -R 1000:1000 /opt/tlmc-dashboard-server/var
   chown -R 1000:www-data /var/www/tlmc-dashboard-static
   chmod 0755 /var/www/tlmc-dashboard-static
   cp deploy/docker/compose.host.yaml /opt/tlmc-dashboard-server/docker-compose.yml
   ```
3. Build and start the container (Uvicorn binds to `127.0.0.1:8011` only):
   ```bash
   cd /opt/tlmc-dashboard-server
   docker compose up -d --build
   ```
4. Enable the Apache reverse proxy on dedicated port `8080` using `deploy/apache/tlmc-dashboard.conf.example` and allow `8080/tcp` in UFW.

## Access Key, CORS, and Redis Control Channel

1. Set or rotate the single shared browser access key (stores an scrypt hash in `SK/sk.json` and revokes all active
   sessions):
   ```bash
   .venv/bin/python manage.py set_access_key
   ```
   The plaintext key is printed once; browsers exchange it at `POST /api/auth/login` for a 30-day sliding Bearer session
   token (rate-limited to 5 failed attempts/minute/IP).
2. Configure `SK/sk.json` (or env overrides):
   - `access_key_hash` (`DASHBOARD_ACCESS_KEY_HASH`): written by `set_access_key`.
   - `control_hmac_key` (`TLMC_CONTROL_HMAC_KEY`): 64-hex shared key matching AutoSolver's `SK/sk.json`.
   - `cors_allowed_origins` (`DJANGO_CORS_ALLOWED_ORIGINS`): explicit frontend origin list (never `*`).
   - `redis_url` (`TLMC_REDIS_URL`): recommended to use a dedicated Redis ACL user restricted to `~tlmc:ctl:*`
     (`-@all +xadd +blpop +ping`).
3. All `/api/v1/*` requests (70 facade routes covering status, statistics, problems, tasks, PRs, context search, providers/models & 6-rate pricing, accounts, profiles, role routes, GitHub pool, routing export/import, rework, system health, and slimmed config) are mapped through an allow-list in `dashboard/facade.py` to signed Redis RPC actions handled by `tlmc run control`, with secret body fields (`api_key`, `coding_plan_key`, `monitor_api_key`, `oauth_token`, `token`) automatically redacted before audit logging. No solver HTTP server or direct PostgreSQL write access is required.

## Streamable HTTP MCP Server (`/mcp`)

`Dashboard-Server` embeds a zero-dependency, **stateless Streamable HTTP MCP server** at `/mcp` (and `/mcp/`) so external AI clients (Antigravity, Claude Code, Cursor, etc.) can monitor and operate `tlmc` directly over JSON-RPC 2.0 without any local wrapper or extra ports.

- **Multi-Worker & Apache Compatible:** Every `POST /mcp` request is self-contained (`application/json` replies; `202 Accepted` for notifications; `405` on `GET`/`DELETE`), working cleanly under multi-worker Uvicorn (`DJANGO_WORKERS=2+`) behind Apache `mod_proxy_http` with no sticky sessions or long-lived SSE streams.
- **Dual Bearer Authentication:** Send `Authorization: Bearer <secret>` using either an active 30-day sliding `Session` token (audited as `mcp:session-<id>`) or the static `Access Key` (audited as `mcp:access-key`, protected by the 5-failures/minute/IP `LoginAttempt` rate limit and a 5-minute process-local SHA-256 verification cache).
- **Client Configuration (Antigravity / Claude Code / Cursor):**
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
- **Tools, Resources & Audit Logging:** Exposes **77 1:1 flat MCP tools** (37 read + 40 write, covering all 70 facade RPC actions, chunked `artifacts_read_pdf`, and 6 Dashboard-local health/audit/session tools) with strict JSON Schema validation and MCP `annotations`, plus read-only `tlmc://*` resources (`tlmc://status`, `tlmc://config`, `tlmc://health`, `tlmc://routing/roles`, `tlmc://problems/{problem_id}`, `tlmc://tasks/{task_id}`, `tlmc://tasks/{task_id}/artifacts/pdf`, `tlmc://runs/{run_id}`). Every write tool call is recorded in `AuditLog` with `method="MCP"`, `path="/mcp/<tool_name>"`, and automatic recursive secret redaction; filter MCP activity via `GET /api/v1/audit-logs?method=MCP` (or the `audit_logs_list` MCP tool).

## License

This project is licensed under the [GNU General Public License v3.0 (GPL-3.0)](./LICENSE).
