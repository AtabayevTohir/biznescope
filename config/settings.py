"""BIZNESCOPE settings.

Local development works with no environment variables (SQLite, DEBUG on).
Production (Vercel) is detected from the VERCEL env var or DJANGO_ENV=production and then REQUIRES:
  DJANGO_SECRET_KEY   long random string
  DATABASE_URL        e.g. Neon: postgresql://user:pass@host/db?sslmode=require
Optional: DJANGO_ALLOWED_HOSTS, DJANGO_CSRF_ORIGINS, DJANGO_ADMIN_PATH, DEMO_MODE.
"""
import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

PRODUCTION = bool(os.environ.get("VERCEL")) or os.environ.get("DJANGO_ENV") == "production"


def env_list(name, default=""):
    return [x.strip() for x in os.environ.get(name, default).split(",") if x.strip()]


# --- secrets -------------------------------------------------------------------------------
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if PRODUCTION:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set in production")
    SECRET_KEY = "dev-only-insecure-key-never-use-in-production"

DEBUG = os.environ.get("DJANGO_DEBUG", "0" if PRODUCTION else "1") == "1"

# --- hosts ---------------------------------------------------------------------------------
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]")
if os.environ.get("VERCEL"):
    ALLOWED_HOSTS += [".vercel.app"]
    for var in ("VERCEL_URL", "VERCEL_BRANCH_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
        if os.environ.get(var):
            ALLOWED_HOSTS.append(os.environ[var])
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_ORIGINS") + [
    f"https://{h.lstrip('.')}" if not h.startswith(".") else f"https://*{h}"
    for h in ALLOWED_HOSTS if h not in ("localhost", "127.0.0.1", "[::1]")
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "rest_framework",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "core.middleware.SecurityHeadersMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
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
                "core.context.business",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# --- database ------------------------------------------------------------------------------
DATABASE_URL = os.environ.get("DATABASE_URL")
if DATABASE_URL:
    import dj_database_url

    # Keep the connection for 60 s: a warm function reuses it instead of a new TLS handshake to Neon on every
    # request. Health checks drop it if Neon closed it meanwhile (pooled endpoint, so this is safe).
    DATABASES = {"default": dj_database_url.parse(DATABASE_URL, conn_max_age=60, ssl_require=PRODUCTION)}
    DATABASES["default"]["CONN_HEALTH_CHECKS"] = True
    # Neon's pooled endpoint runs PgBouncer in transaction mode: server-side cursors are not supported.
    DATABASES["default"]["DISABLE_SERVER_SIDE_CURSORS"] = True
elif PRODUCTION:
    raise ImproperlyConfigured("DATABASE_URL must be set in production (SQLite does not persist on Vercel)")
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "uz"
TIME_ZONE = "Asia/Tashkent"
USE_I18N = True
USE_TZ = True
USE_THOUSAND_SEPARATOR = False

# --- static (served by WhiteNoise straight from app folders; no collectstatic needed) ---------
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = True
# Version for static URLs (?v=...): files can be cached for a year and still update on every deploy
STATIC_VERSION = (os.environ.get("VERCEL_GIT_COMMIT_SHA") or "dev")[:8]
WHITENOISE_AUTOREFRESH = DEBUG
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "landing"

# Vercel caps request bodies at ~4.5 MB; keep uploads well inside memory limits everywhere.
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "4" if PRODUCTION else "60"))
MAX_IMPORT_ROWS = int(os.environ.get("MAX_IMPORT_ROWS", "200000"))
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_MB * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_MB * 1024 * 1024
DATA_UPLOAD_MAX_NUMBER_FIELDS = 2000

# --- security ------------------------------------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 7
CSRF_COOKIE_HTTPONLY = True
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_CROSS_ORIGIN_OPENER_POLICY = "same-origin"
if PRODUCTION:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False

ADMIN_PATH = os.environ.get("DJANGO_ADMIN_PATH", "admin/")

# Login throttling (stored in the database so it works across serverless instances)
LOGIN_MAX_FAILURES = 5
LOGIN_LOCKOUT_MINUTES = 15

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"]
    + ([] if PRODUCTION else ["rest_framework.renderers.BrowsableAPIRenderer"]),
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"user": "600/min"},
}

# Demo accounts (stylehouse / oilamarket) are shown on the login page only when DEMO_MODE is on.
DEMO_MODE = os.environ.get("DEMO_MODE", "1") == "1"
DEMO_USERNAMES = {"stylehouse", "oilamarket"}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"django.security": {"handlers": ["console"], "level": "WARNING"},
                "core": {"handlers": ["console"], "level": "INFO"}},
}

# Pricing shown on the landing page and in settings. Change before the pitch.
PLANS = [
    {"code": "free", "name": "Start", "price": 21000,
     "features": ["Savdo yozish, barkod skaner, import", "Zaxira necha kunga yetishi", "Kunlik vazifalar", "Bozorda sotish va sotib olish"]},
    {"code": "pro", "name": "Pro", "price": 79000,
     "features": ["Cheksiz mahsulot", "AI prognoz va buyurtma tavsiyalari", "AI yordamchi va reyting", "1C · BILLZ · MoySklad ulanishi"]},
]
