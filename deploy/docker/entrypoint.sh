#!/bin/sh
set -eu

DB_PATH="${DJANGO_DB_PATH:-/app/var/db.sqlite3}"
mkdir -p "$(dirname "$DB_PATH")"

if [ -n "${DJANGO_STATIC_ROOT:-}" ]; then
    mkdir -p "$DJANGO_STATIC_ROOT"
fi

python manage.py migrate --noinput
python manage.py collectstatic --noinput

exec uvicorn config.asgi:application \
    --host "${DJANGO_HOST:-127.0.0.1}" \
    --port "${DJANGO_PORT:-8011}" \
    --workers "${DJANGO_WORKERS:-2}" \
    --proxy-headers \
    --forwarded-allow-ips="127.0.0.1" \
    --timeout-keep-alive 75
