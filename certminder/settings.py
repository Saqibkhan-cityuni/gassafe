"""
CertMinder settings.

All secrets come from environment variables (see .env.example).
Nothing here needs editing to run the demo locally.
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv():
    """Tiny .env loader so you don't need an extra package."""
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()


def env(name, default=""):
    return os.environ.get(name, default)


SECRET_KEY = env("DJANGO_SECRET_KEY", "dev-only-change-me-in-production")
DEBUG = env("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [h for h in env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]
CSRF_TRUSTED_ORIGINS = [o for o in env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "certminder.urls"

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

WSGI_APPLICATION = "certminder.wsgi.application"

# SQLite for development. Set DATABASE_URL-style vars for Postgres in production.
if env("POSTGRES_DB"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("POSTGRES_DB"),
            "USER": env("POSTGRES_USER"),
            "PASSWORD": env("POSTGRES_PASSWORD"),
            "HOST": env("POSTGRES_HOST", "localhost"),
            "PORT": env("POSTGRES_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Europe/London"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "home"

# ---- Email: prints to the console unless SMTP settings are given ----
if env("EMAIL_HOST"):
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env("EMAIL_HOST")
    EMAIL_PORT = int(env("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = env("EMAIL_HOST_USER")
    EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD")
    EMAIL_USE_TLS = True
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", "CertMinder <hello@example.com>")

# ---- App settings ----
SITE_URL = env("SITE_URL", "http://127.0.0.1:8000")
BRAND_NAME = env("BRAND_NAME", "CertMinder")

# UK rule: a gas safety check can be done up to 2 months before expiry
# and the landlord keeps the original anniversary date.
RENEWAL_WINDOW_DAYS = int(env("RENEWAL_WINDOW_DAYS", "60"))
# Remind before the window opens, then chase if nothing is booked.
FIRST_REMINDER_DAYS = int(env("FIRST_REMINDER_DAYS", "70"))
ESCALATE_IF_UNBOOKED_DAYS = int(env("ESCALATE_IF_UNBOOKED_DAYS", "21"))

# Your fee per booked job (pence) and default engineer price (pence).
BOOKING_FEE_PENCE = int(env("BOOKING_FEE_PENCE", "1500"))
DEFAULT_JOB_PRICE_PENCE = int(env("DEFAULT_JOB_PRICE_PENCE", "7500"))

# Arthur Online (https://developer.arthuronline.co.uk/)
ARTHUR_CLIENT_ID = env("ARTHUR_CLIENT_ID")
ARTHUR_CLIENT_SECRET = env("ARTHUR_CLIENT_SECRET")
ARTHUR_AUTH_URL = env("ARTHUR_AUTH_URL", "https://auth.arthuronline.co.uk/oauth/authorize")
ARTHUR_TOKEN_URL = env("ARTHUR_TOKEN_URL", "https://auth.arthuronline.co.uk/oauth/token")
ARTHUR_API_BASE = env("ARTHUR_API_BASE", "https://api.arthuronline.co.uk/v2")
# Until Arthur approves your API access, the sync uses realistic fake data.
ARTHUR_MOCK = env("ARTHUR_MOCK", "1" if not env("ARTHUR_CLIENT_ID") else "0") == "1"

# Claude API for reading certificate PDFs and photos (optional; regex fallback otherwise)
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = env("ANTHROPIC_MODEL", "claude-haiku-5-5")

# Twilio for SMS (optional; logs to console otherwise)
TWILIO_ACCOUNT_SID = env("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = env("TWILIO_AUTH_TOKEN")
TWILIO_FROM_NUMBER = env("TWILIO_FROM_NUMBER")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "loggers": {"core": {"handlers": ["console"], "level": "INFO"}},
}
