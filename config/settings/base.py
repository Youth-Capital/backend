"""
Base settings shared by every environment.

Anything environment-specific (DEBUG, hosts, TLS, CORS origins) lives in
dev.py / prod.py / test.py. Secrets are never hardcoded — they come from the
environment via django-environ.
"""

from datetime import timedelta
from pathlib import Path

import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent
PROJECT_ROOT = BASE_DIR.parent

env = environ.Env(
    DJANGO_DEBUG=(bool, False),
    DJANGO_ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1"]),
    CORS_ALLOWED_ORIGINS=(list, ["http://localhost:5173"]),
    DATABASE_URL=(str, ""),
    ACCESS_TOKEN_LIFETIME_MINUTES=(int, 15),
    REFRESH_TOKEN_LIFETIME_DAYS=(int, 7),
    AUTH_COOKIE_SECURE=(bool, False),
    AUTH_COOKIE_SAMESITE=(str, "Lax"),
    AUTH_COOKIE_DOMAIN=(str, ""),
    AXES_FAILURE_LIMIT=(int, 5),
    AXES_COOLOFF_MINUTES=(int, 30),
    MINIMUM_AGE=(int, 14),
    AGE_OF_MAJORITY=(int, 18),
    TRUSTED_PROXY_COUNT=(int, 0),
    REDIS_URL=(str, ""),
)

# Load backend/.env when present. Missing file is fine — the environment wins.
env_file = BASE_DIR / ".env"
if env_file.exists():
    env.read_env(str(env_file))

# No usable fallback. This used to default to a placeholder string that is in
# this repository, and it signs every session: a server started without the
# variable accepted JWTs anybody could mint. Development and test settings
# supply their own throwaway key; production refuses to start without a
# strong one (config/settings/prod.py, apps/common/checks.py).
SECRET_KEY = env("DJANGO_SECRET_KEY", default="")
DEBUG = env("DJANGO_DEBUG")
ALLOWED_HOSTS = env("DJANGO_ALLOWED_HOSTS")

# --------------------------------------------------------------------------
# Applications
# --------------------------------------------------------------------------
DJANGO_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.postgres",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "django_filters",
    "drf_spectacular",
    "axes",
]

LOCAL_APPS = [
    "apps.common",
    "apps.accounts",
    "apps.audit",
    "apps.taxonomy",
    "apps.profiles",
    "apps.knowledge",
    "apps.capital",
    "apps.idp",
    "apps.learning",
    "apps.assessment",
    "apps.experience",
    "apps.cv",
    "apps.jobs",
    "apps.matching",
    "apps.ai",
    "apps.notifications",
    "apps.analytics",
    "apps.billing",
    "apps.feedback",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "apps.common.middleware.RequestIDMiddleware",
    "apps.audit.middleware.AuditContextMiddleware",
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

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

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
_database_url = env("DATABASE_URL")
if any(env(name, default="") for name in ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER")):
    # Shared-host deployment supplies explicit application connection settings.
    # Keep DATABASE_URL and POSTGRES_* compatibility for existing environments.
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("DB_NAME"),
            "USER": env("DB_USER"),
            "PASSWORD": env("POSTGRES_PASSWORD"),
            "HOST": env("DB_HOST"),
            "PORT": env.int("DB_PORT"),
            "CONN_MAX_AGE": 600,
            "CONN_HEALTH_CHECKS": True,
            "OPTIONS": {"sslmode": "require"}
            if env.bool("DATABASE_SSL_REQUIRE", default=True) else {},
        }
    }
elif _database_url:
    import dj_database_url

    DATABASES = {
        "default": dj_database_url.parse(
            _database_url,
            conn_max_age=600,
            conn_health_checks=True,
            ssl_require=env.bool("DATABASE_SSL_REQUIRE", default=True),
        )
    }
else:
    # No DATABASE_URL yet: keep `makemigrations`, `check` and imports working.
    # Any command that actually touches the database will fail loudly, which is
    # the intent — we never silently fall back to a different engine.
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env("POSTGRES_DB", default="yoshlar_kapitali"),
            "USER": env("POSTGRES_USER", default="postgres"),
            "PASSWORD": env("POSTGRES_PASSWORD", default=""),
            "HOST": env("POSTGRES_HOST", default="localhost"),
            "PORT": env("POSTGRES_PORT", default="5432"),
            "CONN_MAX_AGE": 600,
        }
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# --------------------------------------------------------------------------
# Authentication
# --------------------------------------------------------------------------
AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    # AxesStandaloneBackend must come first so lockouts are enforced before
    # the password is ever checked.
    "axes.backends.AxesStandaloneBackend",
    "apps.accounts.backends.EmailOrPhoneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

# Argon2id first — resistant to GPU cracking, unlike PBKDF2.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
    "django.contrib.auth.hashers.ScryptPasswordHasher",
]

# The shared secret that arms first-admin setup, and nothing else.
#
# A platform with no administrator cannot make one through its own interface:
# every route that grants the role already requires the role. The usual way
# out is a shell on the server, which the people who need the account do not
# always have. This is the other way out — a secret set in the server's
# environment, which turns on one page, once, while there is still no admin
# to protect.
#
# Empty by default, which is off. It is read from the environment and never
# written to the repository, a log or an audit entry.
ADMIN_SETUP_TOKEN = env("ADMIN_SETUP_TOKEN", default="")

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --------------------------------------------------------------------------
# django-axes — brute force protection
# --------------------------------------------------------------------------
AXES_FAILURE_LIMIT = env("AXES_FAILURE_LIMIT")
AXES_COOLOFF_TIME = timedelta(minutes=env("AXES_COOLOFF_MINUTES"))
AXES_LOCKOUT_PARAMETERS = [["ip_address", "username"]]
AXES_RESET_ON_SUCCESS = True
AXES_ENABLE_ADMIN = True
AXES_LOCKOUT_CALLABLE = "apps.accounts.lockout.lockout_response"

# Axes asks the same function as everything else who the client is.
#
# Left to itself it reads REMOTE_ADDR, which behind a reverse proxy is the
# proxy. Every visitor then shared one address, and since a lockout is keyed on
# the address *and* the username together, it became a lockout on the username
# alone: five wrong passwords from anywhere locked that person out for half an
# hour, which is a way to take someone's account away from them rather than a
# defence against guessing.
#
# This setting takes precedence over the django-ipware options above it in
# Axes' own resolution order, so those are deliberately left unset: two
# configurable ways of deciding the same thing is how they drift apart.
AXES_CLIENT_IP_CALLABLE = "apps.common.context.get_client_ip"

# --------------------------------------------------------------------------
# REST framework
# --------------------------------------------------------------------------
# --------------------------------------------------------------------------
# The proxy chain
# --------------------------------------------------------------------------
# How many reverse proxies of ours stand in front of the application.
#
# Zero is the honest default: on a developer's machine and in the test suite
# nothing does, so `X-Forwarded-For` can only have been written by the caller
# and is ignored. Production sets 1 for nginx (config/settings/prod.py); an
# external proxy in front of nginx — Cloudflare, a load balancer — makes it 2.
#
# Everything that decides "who is this request from" reads this one number:
# DRF's rate limits through NUM_PROXIES below, the lockout after failed
# sign-ins and the audit log through apps/common/context.get_client_ip. That
# is the point of having it: a visitor cannot be one address to the rate
# limiter and another to the log.
#
# Raising it is only safe alongside the proxy configuration in deploy/nginx,
# which overwrites the header rather than appending to it. See deploy/README.md.
TRUSTED_PROXY_COUNT = env("TRUSTED_PROXY_COUNT")

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "apps.accounts.authentication.CookieJWTAuthentication",
    ),
    # Unset, DRF hashes the whole `X-Forwarded-For` header into the rate-limit
    # key. A caller who put anything at all in that header therefore chose its
    # own bucket, and by changing one character per request had a fresh one
    # every time: the sign-in limit counted to one and started again.
    "NUM_PROXIES": TRUSTED_PROXY_COUNT,
    "DEFAULT_PERMISSION_CLASSES": ("rest_framework.permissions.IsAuthenticated",),
    "DEFAULT_PAGINATION_CLASS": "apps.common.pagination.DefaultPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_FILTER_BACKENDS": (
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ),
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "apps.common.exceptions.api_exception_handler",
    "DEFAULT_THROTTLE_CLASSES": (
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ),
    "DEFAULT_THROTTLE_RATES": {
        "anon": "30/min",
        "user": "300/min",
        # Sign-in and password change: tight, because guessing is the attack.
        "auth": "5/min",
        # Refreshing is not guessing. Every full page load spends one, so six
        # reloads in a minute used to trip the sign-in limit and end the
        # session. Replay is already handled by rotation plus blacklisting,
        # so this rate is a flood stop, not the defence.
        "refresh": "60/min",
        "register": "10/hour",
        "email_verify": "30/min",
        "email_resend": "10/hour",
        "candidate_search": "60/min",
        "ai": "30/hour",
        # Questions put to the assistant. Its own budget: it used to share the
        # one above with the recommendation lists and with reading the
        # conversation back, so a dozen questions locked a learner out.
        "ai_chat": "60/hour",
        # Building a PDF costs real CPU, so the file export gets its own,
        # tighter budget than the 300/min a read endpoint may have.
        "cv_export": "20/min",
    },
    "DEFAULT_RENDERER_CLASSES": ("rest_framework.renderers.JSONRenderer",),
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=env("ACCESS_TOKEN_LIFETIME_MINUTES")),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=env("REFRESH_TOKEN_LIFETIME_DAYS")),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "ALGORITHM": "HS256",
    # SIGNING_KEY is deliberately not set: simplejwt then reads
    # settings.SECRET_KEY once all settings are loaded. Copying it here froze
    # whatever this module saw, so a key set later by dev or test settings
    # would not have been the one signing tokens.
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
    "TOKEN_TYPE_CLAIM": "token_type",
}

# The refresh token never touches JavaScript: it lives in an httpOnly cookie.
AUTH_COOKIE_NAME = "yk_refresh"
AUTH_COOKIE_SECURE = env("AUTH_COOKIE_SECURE")
AUTH_COOKIE_SAMESITE = env("AUTH_COOKIE_SAMESITE")
AUTH_COOKIE_DOMAIN = env("AUTH_COOKIE_DOMAIN") or None
AUTH_COOKIE_PATH = "/api/v1/auth/"

#: What the product is called, wherever the backend has to say it out loud:
#: the admin, the API docs, an email subject, and the provider shown against
#: content the platform published itself.
#:
#: One place because it has already been renamed once, and the name had been
#: copied into half a dozen files — one of which compared against it to decide
#: whether a test belonged to the platform. Anything that needs to *test* for
#: platform ownership uses `is_platform`, never this string.
PLATFORM_NAME = "Youth Capital"
EMAIL_TIMEOUT = 10

SPECTACULAR_SETTINGS = {
    "TITLE": f"{PLATFORM_NAME} API",
    "DESCRIPTION": (
        "Youth Capital — human capital platform. "
        "Education, diagnostics, individual development plans, Edu-Job matching."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # The schema, Swagger and Redoc are for the people who run the platform.
    # drf-spectacular serves all three with AllowAny unless told otherwise, so
    # the full map of the API — admin routes included — was readable by
    # anybody, signed in or not.
    "SERVE_PERMISSIONS": ["apps.common.permissions.IsAdmin"],
    "COMPONENT_SPLIT_REQUEST": True,
    "SCHEMA_PATH_PREFIX": "/api/v1",
    "ENUM_NAME_OVERRIDES": {
        "ModerationStatusEnum": "apps.common.enums.ModerationStatus.choices",
    },
}

# --------------------------------------------------------------------------
# CORS
# --------------------------------------------------------------------------
CORS_ALLOWED_ORIGINS = env("CORS_ALLOWED_ORIGINS")
CORS_ALLOW_CREDENTIALS = True  # required for the refresh cookie
CSRF_TRUSTED_ORIGINS = CORS_ALLOWED_ORIGINS

# --------------------------------------------------------------------------
# Internationalization — UZ (latin) is the default per TZ §12
# --------------------------------------------------------------------------
LANGUAGE_CODE = "uz"
LANGUAGES = [("uz", "O'zbekcha"), ("ru", "Русский"), ("en", "English")]
LANGUAGE_FALLBACK_ORDER = ["uz", "ru", "en"]
LOCALE_PATHS = [BASE_DIR / "locale"]
TIME_ZONE = "Asia/Tashkent"
USE_I18N = True
USE_TZ = True

# --------------------------------------------------------------------------
# Static & media
# --------------------------------------------------------------------------
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# A second root, deliberately not served by anything.
#
# MEDIA_ROOT is a directory the web server publishes, which is right for a logo
# and wrong for a CV: a file there is readable by anyone who knows the path, and
# the platform's permission checks never run because the request never reaches
# the platform. Private uploads live here instead and are only reachable through
# the download view in apps/common/api/files.py, which asks who is asking.
PRIVATE_MEDIA_ROOT = BASE_DIR / "private-media"

FILE_UPLOAD_MAX_MEMORY_SIZE = 5 * 1024 * 1024
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
ALLOWED_UPLOAD_IMAGE_TYPES = ["image/jpeg", "image/png", "image/webp"]
ALLOWED_UPLOAD_DOC_TYPES = ["application/pdf"]
MAX_UPLOAD_SIZE_MB = 5

# Books get their own two settings, because they are not worksheets.
#
# EPUB is here because half of what an author will have on disk is an EPUB,
# and refusing it would send them off to convert a file before they could
# attach it. The size cap is separate for the blunt reason that 5 MB is not a
# book: a scanned textbook clears that before its table of contents. 40 MB
# covers a typical text-and-diagrams PDF without turning the endpoint into
# somewhere to park a video.
ALLOWED_UPLOAD_BOOK_TYPES = ["application/pdf", "application/epub+zip"]
MAX_BOOK_SIZE_MB = 40

# Lesson videos an author uploads from their own computer.
#
# MP4 and WebM only: those are the two every browser plays in a <video> tag.
# A .mov or .avi would upload fine and then show a learner a black box. 500 MB
# is a 20-30 minute lesson at 1080p; anything longer is two lessons. Behind a
# reverse proxy, its own body-size limit (nginx client_max_body_size) must be
# raised to match, or large uploads die there before reaching Django.
ALLOWED_UPLOAD_VIDEO_TYPES = ["video/mp4", "video/webm"]
MAX_VIDEO_SIZE_MB = 500

# Where an employer may point a course that is taken off the platform, and the
# name learners see for it. A closed list on purpose: the learner is sent to
# this address from a page with the platform's name on it, so an open field
# would let any employer route students to any site at all. Add a platform
# here (bare domain, no "www.") when it is wanted.
EXTERNAL_COURSE_PLATFORMS = {
    "coursera.org": "Coursera",
    # The pilot list, apps/learning/catalogues/pilot.json. Hosts are the exact
    # ones its links use; a site anybody can post to does not belong here.
    "campus.epam.com": "EPAM Campus",
    "21-school.uz": "School 21",
    "theforage.com": "Forage",
    "freecodecamp.org": "freeCodeCamp",
    "theodinproject.com": "The Odin Project",
    "cs50.harvard.edu": "Harvard CS50",
    "stepik.org": "Stepik",
    "java-programming.mooc.fi": "MOOC.fi",
    "learn.github.com": "GitHub Learn",
    "learn.microsoft.com": "Microsoft Learn",
    "testautomationu.applitools.com": "Test Automation University",
    "kaggle.com": "Kaggle",
    "khanacademy.org": "Khan Academy",
    "netacad.com": "Cisco Networking Academy",
    "odoo.com": "Odoo",
    "canva.com": "Canva",
    "skillshop.withgoogle.com": "Google Skillshop",
    "academy.hubspot.com": "HubSpot Academy",
    "semrush.com": "Semrush Academy",
    "learnenglish.britishcouncil.org": "British Council",
    "duolingo.com": "Duolingo",
    "course.elementsofai.com": "Elements of AI",
    "scratchfoundation.org": "Scratch",
    "ibratfarzandlari.uz": "Ibrat Farzandlari",
    "ielts.org": "IELTS",
    "bbc.co.uk": "BBC Learning English",
    "learngerman.dw.com": "Deutsche Welle",
    "howtostudykorean.com": "How to Study Korean",
    "turkce.yee.org.tr": "Yunus Emre Enstitüsü",
    "loecsen.com": "Loecsen",
    "learnfree.org": "LearnFree",
}

# The job boards an external vacancy may point at, and the source it counts as.
#
# An allowlist rather than "any https URL" for the same reason the course one
# is: these links are handed to students from a page carrying the platform's
# name, and that is an endorsement whether or not it is meant as one. Adding a
# board here is a decision somebody makes on purpose.
#
# t.me is on the list because several internships in Uzbekistan are posted
# only as Telegram messages — the channel post is the vacancy, and refusing it
# would mean dropping real openings rather than protecting anybody.
EXTERNAL_VACANCY_PLATFORMS = {
    "olx.uz": "OLX",
    "cloz.uz": "CLOZ",
    "career.habr.com": "HABR",
    "t.me": "TELEGRAM",
    "hh.uz": "HH",
    "tashkent.hh.uz": "HH",
}

# The ceiling on decoded image size, in megapixels.
#
# File size is not the limit that matters here: a single-colour PNG of 20000 x
# 20000 compresses to about a megabyte and decodes to 1.2 GB of memory. Pillow
# carries its own default, but it is a library default that can change under
# us — this is the product's own rule, and it is enforced in the validator so
# an oversized picture is a rejected upload rather than a dead worker.
#
# 40 MP is generous for what this platform stores: avatars, course covers and
# portfolio shots. A 24-megapixel camera photo passes with room to spare.
MAX_IMAGE_MEGAPIXELS = 40

# --------------------------------------------------------------------------
# Domain configuration
# --------------------------------------------------------------------------
MINIMUM_AGE = env("MINIMUM_AGE")
AGE_OF_MAJORITY = env("AGE_OF_MAJORITY")

# AI provider: RULE_BASED needs no network access and no API key.
AI_DEFAULT_PROVIDER = env("AI_DEFAULT_PROVIDER", default="RULE_BASED")
AI_LOG_PROMPT_CONTENT = env.bool("AI_LOG_PROMPT_CONTENT", default=False)
# With ANTHROPIC_API_KEY set and no provider configured in the admin, the
# assistant answers through the model. False keeps the key unused.
AI_USE_KEY_FROM_ENV = env.bool("AI_USE_KEY_FROM_ENV", default=True)

# Recompute knowledge/capital/match synchronously when no broker is configured.
CELERY_BROKER_URL = env("CELERY_BROKER_URL", default="")
RECOMPUTE_SYNCHRONOUS = not CELERY_BROKER_URL

# --------------------------------------------------------------------------
# Cache — and therefore where rate limits are counted
# --------------------------------------------------------------------------
# DRF keeps every throttle counter in the default cache, and nothing else in
# this project uses it. So the choice of backend is not a performance setting:
# it decides whether "5 sign-in attempts per minute" is one limit or one limit
# per process.
#
# With the in-memory backend and gunicorn's four workers it was four separate
# counts of five, reset whenever the service restarted. Redis makes it one
# count that survives a restart. Production insists on it
# (config/settings/prod.py); a developer's machine and the test suite keep the
# in-memory cache and need nothing installed or running.
REDIS_URL = env("REDIS_URL")

if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
            # A prefix, in case this Redis ever serves something else too:
            # without it two applications share a keyspace and each one's
            # `clear()` empties the other's rate limits.
            "KEY_PREFIX": "yc",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "youth-capital-local",
        }
    }

FRONTEND_URL = env("FRONTEND_URL", default="http://localhost:5173")

# --------------------------------------------------------------------------
# Logging — structured, with a request id on every line
# --------------------------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {
        "request_id": {"()": "apps.common.logging.RequestIDFilter"},
    },
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {request_id} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "filters": ["request_id"],
        },
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django.db.backends": {"level": "WARNING", "propagate": True},
        "apps": {"level": "INFO", "propagate": True},
    },
}


# ---------------------------------------------------------------- billing
# The one switch for paid plans. Off for launch: the platform is free while it
# gathers its first users, so there are no limits, no pricing on the landing
# and no "Plan" page anywhere. Everything below — plans, quotas, gateways —
# stays built and tested, and setting BILLING_ENABLED=True in the environment
# brings all of it back at once.
BILLING_ENABLED = env.bool("BILLING_ENABLED", default=False)

# Which gateway settles money. "manual" needs no credentials and is what the
# demo runs on; swap to "stripe" (or a dotted path to a local gateway) once
# keys exist. Never hardcode a key here — these read from the environment.
BILLING_PROVIDER = env("BILLING_PROVIDER", default="manual")

# Lets the manual provider settle *paid* plans in-process. Intended for demo
# and offline bank-transfer flows; defaults to DEBUG so production does not
# silently hand out paid tiers for free.
BILLING_MANUAL_AUTO_CONFIRM = env.bool("BILLING_MANUAL_AUTO_CONFIRM", default=DEBUG)

STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", default="")
STRIPE_WEBHOOK_SECRET = env("STRIPE_WEBHOOK_SECRET", default="")
