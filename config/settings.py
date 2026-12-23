"""Django settings for TLMC AutoResolver Dashboard Server.

All sensitive values (Django_Secret_Key, allowed_hosts, csrf_trusted_origins,
pg_url, redis_url) are loaded from SK/sk.json (git-ignored) or environment
variables. Never commit secrets, tokens, or server IPs into this repository.
"""

from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from config.secrets import (
    load_sk,
    resolve_access_key_hash,
    resolve_allowed_hosts,
    resolve_control_key,
    resolve_cors_origins,
    resolve_csrf_trusted_origins,
    resolve_secret_key,
    resolve_service_url,
    resolve_sk_path,
)

BASE_DIR = Path(__file__).resolve().parent.parent
SK_FILE = resolve_sk_path(BASE_DIR)
SK = load_sk(SK_FILE)

DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"

SECRET_KEY = resolve_secret_key(SK, DEBUG)
if not SECRET_KEY:
    raise ImproperlyConfigured(
        "Missing Django SECRET_KEY: configure 'Django_Secret_Key' in SK/sk.json "
        "or set DJANGO_SECRET_KEY (or set DJANGO_DEBUG=1 for local dev only)."
    )

ALLOWED_HOSTS = resolve_allowed_hosts(SK)
CSRF_TRUSTED_ORIGINS = resolve_csrf_trusted_origins(SK)

USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "dashboard",
]

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "dashboard.middleware.TokenAuthMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DEFAULT_DB_PATH = Path(os.environ.get("DJANGO_DB_PATH", str(BASE_DIR / "var" / "db.sqlite3")))
DEFAULT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": str(DEFAULT_DB_PATH),
    }
}

# External TLMC AutoResolver backends (read-only monitoring / status probes)
TLMC_PG_URL = resolve_service_url(SK, "pg_url", "rsi_the_last_math_competition_postgres")
TLMC_REDIS_URL = resolve_service_url(SK, "redis_url", "personal_assistant_redis")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = Path(os.environ.get("DJANGO_STATIC_ROOT", str(BASE_DIR / "staticfiles")))

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SESSION_COOKIE_HTTPONLY = True

ACCESS_KEY_HASH = resolve_access_key_hash(SK)
CONTROL_HMAC_KEY = resolve_control_key(SK)
CORS_ALLOWED_ORIGINS = resolve_cors_origins(SK)
SESSION_TTL_DAYS = 30
TRUST_PROXY_HEADERS = os.environ.get("TRUST_PROXY_HEADERS", "0") == "1"
