# TLMC AutoSolver Dashboard Server

[English](./README.md)

面向 **The Last Math Competition AutoSolver** 的 Django + Uvicorn (ASGI) 控制台后端服务。

## 安全与密钥配置（`SK/sk.json`）

所有敏感配置均从 `SK/sk.json` 加载（已被 git 忽略，切勿提交）。请复制 `SK/sk.json.example` 为 `SK/sk.json` 并填写真实值：

- `Django_Secret_Key`：密码学随机 Django 签名密钥（环境变量覆盖：`DJANGO_SECRET_KEY`）。
- `allowed_hosts`：允许的 `Host` 请求头列表，例如 `<YOUR_SERVER_HOST>` 或域名（环境变量覆盖：`DJANGO_ALLOWED_HOSTS`）。默认始终保留 `127.0.0.1` 与 `localhost`。
- `csrf_trusted_origins`：访问 POST 接口时的受信任来源列表，例如 `http://<YOUR_SERVER_HOST>:8080`（环境变量覆盖：`DJANGO_CSRF_TRUSTED_ORIGINS`）。
- `pg_url` / `redis_url`：指向 TLMC PostgreSQL（`tlmc` schema）与 Redis 实例的只读探测目标（环境变量覆盖：`TLMC_PG_URL`、`TLMC_REDIS_URL`）。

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
   mkdir -p /opt/the-last-math-competition-autosolver-dashboard-server/var /var/www/tlmc-dashboard-static
   chown -R 1000:1000 /opt/the-last-math-competition-autosolver-dashboard-server/var
   chown -R 1000:www-data /var/www/tlmc-dashboard-static
   chmod 0755 /var/www/tlmc-dashboard-static
   cp deploy/docker/compose.host.yaml /opt/the-last-math-competition-autosolver-dashboard-server/docker-compose.yml
   ```
3. 构建并启动容器（Uvicorn 仅绑定 `127.0.0.1:8011`）：
   ```bash
   cd /opt/the-last-math-competition-autosolver-dashboard-server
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
3. 所有 `/api/v1/*` 请求均经由 `dashboard/facade.py` 的白名单映射为签名 Redis RPC 动作，由 `tlmc run control` 处理，无需求解器暴露 HTTP 端口或直接写 PostgreSQL。
