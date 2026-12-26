# TLMC AutoSolver Dashboard Server

[中文版](./README.zh-CN.md)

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
3. All `/api/v1/*` requests (69 facade routes covering status, problems, tasks, PRs, context search, providers/models & 6-rate pricing, accounts, profiles, role routes, GitHub pool, routing export/import, rework, system health, and slimmed config) are mapped through an allow-list in `dashboard/facade.py` to signed Redis RPC actions handled by `tlmc run control`, with secret body fields (`api_key`, `coding_plan_key`, `monitor_api_key`, `oauth_token`, `token`) automatically redacted before audit logging. No solver HTTP server or direct PostgreSQL write access is required.

## License

This project is licensed under the [GNU General Public License v3.0 (GPL-3.0)](./LICENSE).
