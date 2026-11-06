from django.conf import settings


EXPECTED_ORIGINS = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    "https://ismp-frontend-1.onrender.com",
]


def test_cors_origins_use_the_explicit_default_allowlist():
    assert settings.CORS_ALLOWED_ORIGINS == EXPECTED_ORIGINS
    assert settings.CORS_ALLOW_ALL_ORIGINS is False


def test_csrf_trusted_origins_use_the_explicit_default_allowlist():
    assert settings.CSRF_TRUSTED_ORIGINS == EXPECTED_ORIGINS
