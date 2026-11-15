from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(DEBUG=(bool, False))
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env.list("ALLOWED_HOSTS", default=["localhost", "127.0.0.1"])

INSTALLED_APPS = [
    "jobs.admin_apps.ParserAdminConfig",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "jobs",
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

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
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

DATABASES = {"default": env.db("DATABASE_URL")}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

# Parser settings
PARSER = {
    "REQUEST_DELAY_MIN": env.float("PARSER_DELAY_MIN", default=2.0),
    "REQUEST_DELAY_MAX": env.float("PARSER_DELAY_MAX", default=4.0),
    # Company pages are guarded much harder than job endpoints
    "COMPANY_DELAY_MIN": env.float("PARSER_COMPANY_DELAY_MIN", default=6.0),
    "COMPANY_DELAY_MAX": env.float("PARSER_COMPANY_DELAY_MAX", default=10.0),
    # Details workers: a rate-limited record is deferred, the worker cools down and slows down
    "DEFER_BASE_MINUTES": env.int("PARSER_DEFER_BASE_MINUTES", default=15),
    "DEFER_MAX_MINUTES": env.int("PARSER_DEFER_MAX_MINUTES", default=360),
    "FAIL_RETRY_MINUTES": env.int("PARSER_FAIL_RETRY_MINUTES", default=5),
    "SLOWDOWN_FACTOR": env.float("PARSER_SLOWDOWN_FACTOR", default=1.5),
    "MAX_DELAY": env.float("PARSER_MAX_DELAY", default=30.0),
    "RECOVER_AFTER": env.int("PARSER_RECOVER_AFTER", default=20),
    "MAX_BLOCKED_IN_ROW": env.int("PARSER_MAX_BLOCKED_IN_ROW", default=5),
    "LOOP_IDLE_SECONDS": env.int("PARSER_LOOP_IDLE_SECONDS", default=300),
    # Circuit breaker: after MAX_BLOCKED_IN_ROW the worker pauses (30m, 1h, 2h, 4h...), then sends ONE probe request.
    # After PAUSE_MAX_PROBES failed probes the --loop worker stops (state "stopped").
    "LOOP_BLOCKED_SLEEP": env.int("PARSER_LOOP_BLOCKED_SLEEP", default=1800),
    "PAUSE_MAX_SECONDS": env.int("PARSER_PAUSE_MAX_SECONDS", default=21600),
    "PAUSE_MAX_PROBES": env.int("PARSER_PAUSE_MAX_PROBES", default=4),
    "STALE_LOCK_MINUTES": env.int("PARSER_STALE_LOCK_MINUTES", default=30),
    # On 429/999/authwall: pause base * 2^n, capped by BAN_PAUSE_SECONDS, then give up
    "BAN_BASE_PAUSE": env.int("PARSER_BAN_BASE_PAUSE", default=60),
    "BAN_PAUSE_SECONDS": env.int("PARSER_BAN_PAUSE", default=900),
    "BAN_MAX_RETRIES": env.int("PARSER_BAN_MAX_RETRIES", default=5),
    "NETWORK_RETRIES": env.int("PARSER_NETWORK_RETRIES", default=3),
    "MAX_ATTEMPTS": env.int("PARSER_MAX_ATTEMPTS", default=5),
    "TIMEOUT": env.int("PARSER_TIMEOUT", default=20),
    "PROXY_URL": env("PROXY_URL", default=""),
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"simple": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "simple"}},
    "loggers": {"jobs": {"handlers": ["console"], "level": env("LOG_LEVEL", default="INFO")}},
}
