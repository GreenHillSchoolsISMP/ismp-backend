"""Authenticate ISMP API requests with a GreenHill SSO access token.

Put this file at ismp-backend/ismp/oidc_auth.py.

The auth service issues opaque OAuth access tokens, so ISMP cannot verify
them offline. Instead it asks the auth service's userinfo endpoint who the
token belongs to, and caches the answer briefly so each API call does not
trigger a network round trip.
"""

import hashlib
import os

import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework import authentication, exceptions

AUTH_ISSUER = os.environ.get(
    "AUTH_ISSUER",
    "https://greenhill-auth-backend2.onrender.com/o",
).rstrip("/")

CACHE_SECONDS = int(os.environ.get("AUTH_TOKEN_CACHE_SECONDS", "60"))

# The exact name auth uses for ISMP inside each user's authorized_systems list.
ISMP_SYSTEM_NAME = os.environ.get("ISMP_SYSTEM_NAME", "Incident Service Management")


class GreenHillTokenAuthentication(authentication.BaseAuthentication):
    """Authorization: Bearer <access token issued by the GreenHill auth service>."""

    def authenticate(self, request):
        parts = authentication.get_authorization_header(request).split()

        # No bearer token: let other authenticators (or AllowAny views) decide.
        if not parts or parts[0].lower() != b"bearer":
            return None
        if len(parts) != 2:
            raise exceptions.AuthenticationFailed("Malformed Authorization header.")

        token = parts[1].decode()
        cache_key = "gh-userinfo:" + hashlib.sha256(token.encode()).hexdigest()

        claims = cache.get(cache_key)
        if claims is None:
            try:
                response = requests.get(
                    f"{AUTH_ISSUER}/userinfo/",
                    headers={"Authorization": f"Bearer {token}"},
                    timeout=5,
                )
            except requests.RequestException:
                raise exceptions.AuthenticationFailed(
                    "The sign-in service could not be reached."
                )

            if response.status_code != 200:
                raise exceptions.AuthenticationFailed("Invalid or expired token.")

            claims = response.json()
            cache.set(cache_key, claims, CACHE_SECONDS)

        email = (claims.get("email") or "").strip().lower()
        if not email:
            raise exceptions.AuthenticationFailed(
                "The token does not carry an email address."
            )

        # Only people auth has granted access to ISMP may get in. Checked
        # before get_or_create so refused users never get an ISMP account.
        systems = claims.get("authorized_systems") or []
        if ISMP_SYSTEM_NAME not in systems:
            raise exceptions.PermissionDenied(
                "Your account does not have access to this system."
            )

        User = get_user_model()
        user, _created = User.objects.get_or_create(
            username=email,
            defaults={"email": email},
        )
        if not user.is_active:
            raise exceptions.AuthenticationFailed("Account is inactive.")

        return (user, token)

    def authenticate_header(self, request):
        return "Bearer"