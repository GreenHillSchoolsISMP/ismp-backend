import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get(
    "DJANGO_SECRET_KEY",
    "django-insecure-development-key-do-not-use-in-production"
    if os.environ.get("DJANGO_DEBUG", "True").lower() == "true"
    else "",
)

DEBUG = os.environ.get("DJANGO_DEBUG", "True").lower() == "true"
ISMP_AUTH_ENFORCED = os.environ.get(
    "ISMP_AUTH_ENFORCED", "false"
).strip().lower() in {"1", "true", "yes", "on"}

# The names GreenHill Auth may use for ISMP. `authorized_systems` carries one
# of these names, and a role code starts with the same name slugged
# ("ISMP" -> "ismp.administrator"). The system was renamed from "Incident
# Service Management", so both names are accepted until every account has
# moved across. An empty value falls back to the two defaults.
ISMP_AUTH_SYSTEM_NAMES = [
    name.strip()
    for name in os.environ.get(
        "ISMP_AUTH_SYSTEM_NAMES", "ISMP,Incident Service Management"
    ).split(",")
    if name.strip()
] or ["ISMP", "Incident Service Management"]

if not SECRET_KEY:
    raise ValueError("DJANGO_SECRET_KEY must be set in production.")

AWS_STORAGE_BUCKET_NAME = os.environ.get(
    "AWS_STORAGE_BUCKET_NAME",
    "",
).strip()
AWS_S3_REGION_NAME = os.environ.get("AWS_S3_REGION_NAME", "").strip()
AWS_S3_SIGNATURE_VERSION = "s3v4"
# if not DEBUG and not AWS_STORAGE_BUCKET_NAME:
#     raise ValueError(
#         "AWS_STORAGE_BUCKET_NAME must be set when DEBUG is disabled."
#     )
# if AWS_STORAGE_BUCKET_NAME and not AWS_S3_REGION_NAME:
#     raise ValueError(
#         "AWS_S3_REGION_NAME must be set when S3 evidence storage is enabled."
#     )

# if not DEBUG and not os.environ.get("CLAMD_HOST"):
#     raise ValueError("CLAMD_HOST must be set when DEBUG is disabled.")


STATIC_URL = '/static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')

MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get(
        "DJANGO_ALLOWED_HOSTS",
        "localhost,127.0.0.1,.onrender.com",  # '.onrender.com' matches ANY Render subdomain!
    ).split(",")
    if host.strip()
]

# Automatically add Render's exact hostname if running on Render
RENDER_EXTERNAL_HOSTNAME = os.environ.get("RENDER_EXTERNAL_HOSTNAME")
if RENDER_EXTERNAL_HOSTNAME:
    ALLOWED_HOSTS.append(RENDER_EXTERNAL_HOSTNAME)


# 2. CORS: Which frontends (PCs or Render) are allowed to fetch data from this backend
CORS_ALLOWED_ORIGINS = [
    "http://localhost:5173",              # Local Vite frontend
    "http://127.0.0.1:5173",
    "http://localhost:3000",
    "https://ismp-frontend.onrender.com", # Live Render frontend (must include https://)
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "drf_spectacular",
    "ismp",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # Last in the list, so it sees every answer the API produced.
    "ismp.middleware.NoStoreApiResponses",
]

ROOT_URLCONF = "greenhill.urls"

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

WSGI_APPLICATION = "greenhill.wsgi.application"
ASGI_APPLICATION = "greenhill.asgi.application"

if os.environ.get("DB_HOST"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("DB_NAME", "ismp"),
            "USER": os.environ.get("DB_USER", "postgres"),
            "PASSWORD": os.environ.get("DB_PASSWORD", ""),
            "HOST": os.environ["DB_HOST"],
            "PORT": os.environ.get("DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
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
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"
    },
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Kampala"

USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_ROOT = BASE_DIR / "media"
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 2_500_000

CLAMD_HOST = os.environ.get("CLAMD_HOST", "127.0.0.1")
CLAMD_PORT = int(os.environ.get("CLAMD_PORT", "3310"))
CLAMD_TIMEOUT = int(os.environ.get("CLAMD_TIMEOUT", "60"))

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

if AWS_STORAGE_BUCKET_NAME:
    STORAGES["default"] = {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": AWS_STORAGE_BUCKET_NAME,
            "region_name": AWS_S3_REGION_NAME,
            "endpoint_url": os.environ.get("AWS_S3_ENDPOINT_URL") or None,
            "addressing_style": "path",
            "signature_version": "s3v4",
            "default_acl": None,
            "querystring_auth": True,
            "file_overwrite": False,
        },
    }

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

CORS_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        "CORS_ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,"
        "http://localhost:5174,http://127.0.0.1:5174,"
        "http://localhost:8080,"
        "https://ismp-frontend-1.onrender.com,"
        "https://ismp-frontend.onrender.com",
    ).split(",")
    if origin.strip()
]

# Dev only: open CORS locally, closed when DJANGO_DEBUG=false (e.g. on Render)
CORS_ALLOW_ALL_ORIGINS = DEBUG

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]


def _env_flag(name, default):
    raw = os.environ.get(name)
    if raw is None:
        raw = "true" if default else "false"
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# --- GreenHill Auth sessions kept on the server (backend-for-frontend) ------
# While this is false the API behaves exactly as it does today: the code-for-
# token swap hands the access token to the browser. Sessions only become active
# when this and ISMP_AUTH_ENFORCED are both true, so one forgotten switch
# cannot change how ISMP behaves.
ISMP_BFF_SESSIONS = _env_flag("ISMP_BFF_SESSIONS", False)

# Multi-role, multi-placement authorization. Off by default: with it off every
# protected path keeps reading the single role, campus and department on the
# profile exactly as it does today, which is what makes the rollout reversible.
# While it is on, authority comes from RoleGrant / RolePlacement / UserContext
# through ismp.access, and the profile columns are display only.
ISMP_PLACEMENTS_ENABLED = _env_flag("ISMP_PLACEMENTS_ENABLED", False)

# How a context handle travels. A header, never a URL and never the cookie: a
# handle in a URL ends up in logs and Referer headers.
ISMP_CONTEXT_HEADER = (
    os.environ.get("ISMP_CONTEXT_HEADER", "X-ISMP-Context").strip()
    or "X-ISMP-Context"
)

# A demo-only sign-in for the accounts made by `manage.py seed_demo_users`,
# for when single sign-on is unavailable. Off by default: with it off, its
# endpoints do not exist. Never leave it on where real people's data lives.
ISMP_DEMO_LOGIN = _env_flag("ISMP_DEMO_LOGIN", False)

ISMP_SESSION_COOKIE_NAME = (
    os.environ.get("ISMP_SESSION_COOKIE_NAME", "ismp_session").strip()
    or "ismp_session"
)
# A session ends after this many seconds without a request, and never lasts
# longer than ISMP_SESSION_MAX_SECONDS from sign-in.
ISMP_SESSION_IDLE_SECONDS = int(
    os.environ.get("ISMP_SESSION_IDLE_SECONDS", str(2 * 60 * 60))
)
ISMP_SESSION_MAX_SECONDS = int(
    os.environ.get("ISMP_SESSION_MAX_SECONDS", str(8 * 60 * 60))
)
# The access token is renewed this long before it expires, quietly, so a
# request never fails because the token ran out mid-session.
ISMP_SESSION_RENEW_MARGIN_SECONDS = int(
    os.environ.get("ISMP_SESSION_RENEW_MARGIN_SECONDS", str(5 * 60))
)
ISMP_SESSION_COOKIE_SAMESITE = (
    os.environ.get("ISMP_SESSION_COOKIE_SAMESITE", "Lax").strip() or "Lax"
)
ISMP_SESSION_COOKIE_SECURE = _env_flag(
    "ISMP_SESSION_COOKIE_SECURE", not DEBUG
)

# Where Auth sends the browser back after signing the user out.
SSO_POST_LOGOUT_REDIRECT_URI = os.environ.get(
    "SSO_POST_LOGOUT_REDIRECT_URI", "http://localhost:5173/"
).strip()

# Fernet key that encrypts the stored Auth tokens. Generate one with:
#   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
# Changing it signs everybody out.
TOKEN_ENCRYPTION_KEY = os.environ.get("TOKEN_ENCRYPTION_KEY", "").strip()

# Cookie SameSite stays settable; "Lax" is Django's own default and today's
# behaviour.
SESSION_COOKIE_SAMESITE = (
    os.environ.get("SESSION_COOKIE_SAMESITE", "Lax").strip() or "Lax"
)
CSRF_COOKIE_SAMESITE = (
    os.environ.get("CSRF_COOKIE_SAMESITE", "Lax").strip() or "Lax"
)

# Caddy terminates HTTPS and tells Django the original scheme.
# Safe here because the backend is only reachable through Caddy.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "ismp.oidc_auth.ConditionalSsoSessionAuthentication",
        "ismp.oidc_auth.ConditionalGreenHillTokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
        "ismp.oidc_auth.GreenHillTokenAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "ismp.oidc_auth.ISMPBearerRequired",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "NUM_PROXIES": int(os.environ.get("THROTTLE_NUM_PROXIES", "1")),
    "DEFAULT_THROTTLE_RATES": {
        "public_incident": os.environ.get("PUBLIC_INCIDENT_RATE", "20/hour"),
        "track_verify": os.environ.get("TRACK_VERIFY_RATE", "30/hour"),
        "demo_login": os.environ.get("DEMO_LOGIN_RATE", "30/hour"),
        "geocode": os.environ.get("GEOCODE_RATE", "120/hour"),
        "public_certificate": os.environ.get(
            "PUBLIC_CERTIFICATE_RATE", "60/hour"
        ),
    },
}

# Names the place behind a report's GPS reading using OpenStreetMap (free, no
# key). Both services ask apps to identify themselves.
ISMP_GEOCODE_USER_AGENT = os.environ.get(
    "ISMP_GEOCODE_USER_AGENT", "GreenHill-ISMP/1.0"
)

# Confirmation emails for public reports.
ISMP_PUBLIC_URL = os.environ.get("ISMP_PUBLIC_URL", "http://localhost:5173")
# Where a requester goes to buy something. An officer who forwards a request
# to procurement sends the requester this link. A placeholder until the
# real address is set in the environment.
ISMP_PROCUREMENT_URL = os.environ.get("ISMP_PROCUREMENT_URL", "https://procurement.example.com")
# Set to false to stop status-update emails without redeploying.
ISMP_STATUS_EMAILS = _env_flag("ISMP_STATUS_EMAILS", True)
ISMP_ESCALATION_EMAILS = _env_flag("ISMP_ESCALATION_EMAILS", True)
ISMP_CERTIFICATE_EMAILS = _env_flag("ISMP_CERTIFICATE_EMAILS", True)
# Where staff manage escalations in the frontend, appended to ISMP_PUBLIC_URL.
ISMP_STAFF_ESCALATIONS_PATH = os.environ.get(
    "ISMP_STAFF_ESCALATIONS_PATH", "/sla-escalations"
)
# Where staff open completion certificates, and where the public reads one.
ISMP_STAFF_CERTIFICATES_PATH = os.environ.get(
    "ISMP_STAFF_CERTIFICATES_PATH", "/certificates"
)
ISMP_PUBLIC_CERTIFICATE_PATH = os.environ.get(
    "ISMP_PUBLIC_CERTIFICATE_PATH", "/verify"
)

EMAIL_HOST = os.environ.get("EMAIL_HOST", "")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_USE_TLS = os.environ.get("EMAIL_USE_TLS", "true").strip().lower() in {
    "1", "true", "yes", "on",
}
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL", "GreenHill ISMP <no-reply@example.com>"
)
# Without EMAIL_HOST, emails print to the console instead of being sent, so
# local work can never email a real person by accident.
EMAIL_BACKEND = (
    "django.core.mail.backends.smtp.EmailBackend"
    if EMAIL_HOST
    else "django.core.mail.backends.console.EmailBackend"
)
# A slow mail server must not hang the report request.
EMAIL_TIMEOUT = 10

# How long an identical service-request submission counts as a retry rather
# than a new request, when the client sends no Idempotency-Key header.
SERVICE_REQUEST_IDEMPOTENCY_WINDOW = int(
    os.environ.get("SERVICE_REQUEST_IDEMPOTENCY_WINDOW", "600")
)

SPECTACULAR_SETTINGS = {
    "TITLE": "Greenhill ISMP API",
    "DESCRIPTION": "A platform to report incidents and request services for Greenhill Schools.",
    "VERSION": "1.0.0",
    "TAGS": [
        {"name": "Categories"},
        {"name": "Incident Subcategories"},
        {"name": "Departments"},
        {"name": "Incidents"},
        {"name": "Notifications"},
        {"name": "Profile"},
        {"name": "Services"},
        {"name": "Campuses"},
        {"name": "FAQs"},
        {"name": "Settings"},
        {"name": "Tickets"},
        {"name": "Requisitions"},
        {"name": "SLA Escalations"},
        {"name": "RCAs"},
        {"name": "Routing Rules"},
        {"name": "SLA Targets"},
        {"name": "Executive Reports"},
        {"name": "Department Reports"},
        {"name": "Audit Log"},
        {"name": "Resources"},
        {"name": "Overview"},
        {"name": "Certificates"},
    ],
}

# DH-04: a purchase requisition costing at least this much is capital
# spend and needs Level 4 (Administrator) sign-off. Leave it unset until
# the amount is agreed; while unset, nothing counts as capital.
CAPITAL_PROCUREMENT_THRESHOLD = os.environ.get("CAPITAL_PROCUREMENT_THRESHOLD")

# Tokens that let the EID team read the /operations/ endpoints.
EID_API_TOKENS = [
    token.strip()
    for token in os.environ.get("EID_API_TOKENS", "").split(",")
    if token.strip()
]

# Service requests nobody picks up within this many minutes are escalated
# to the supervisors of their campus and department.
SERVICE_UNPICKED_WAIT_MINUTES = int(
    os.environ.get("SERVICE_UNPICKED_WAIT_MINUTES", "1440")
)
