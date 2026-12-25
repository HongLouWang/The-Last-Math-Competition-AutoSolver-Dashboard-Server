FROM python:3.15-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings \
    DJANGO_HOST=127.0.0.1 \
    DJANGO_PORT=8011

WORKDIR /app

RUN groupadd --gid 1000 appuser \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin appuser

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY manage.py /app/manage.py
COPY config /app/config
COPY dashboard /app/dashboard
COPY SK/sk.json.example /app/SK/sk.json.example
COPY deploy/docker/entrypoint.sh /app/deploy/docker/entrypoint.sh

RUN mkdir -p /app/var /var/www/tlmc-dashboard-static \
    && chmod 0755 /app/deploy/docker/entrypoint.sh \
    && chown -R appuser:appuser /app /var/www/tlmc-dashboard-static

USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('DJANGO_PORT', '8011'); urllib.request.urlopen(f'http://127.0.0.1:{port}/healthz', timeout=4)"

ENTRYPOINT ["/app/deploy/docker/entrypoint.sh"]
