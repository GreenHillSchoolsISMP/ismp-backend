"""Exchange an OAuth authorisation code for a signed-in ISMP session.

The auth service registers ISMP as a confidential client, so the client secret
must stay on the server. The browser sends the one-time code and the PKCE
verifier here; this view adds the secret and calls auth's token endpoint.

With both ``ISMP_AUTH_ENFORCED`` and ``ISMP_BFF_SESSIONS`` on, the tokens are
stored on the server and the browser is given one HttpOnly session cookie.
Otherwise the access token is returned to the browser, which is how ISMP worked
before sessions moved to the server.
"""

import logging

import requests
from django.conf import settings
from django.middleware.csrf import get_token
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import bff
from ismp.auth_systems import authorized_systems_from_claims
from ismp.bff_views import session_payload
from ismp.oidc_auth import user_from_claims

logger = logging.getLogger(__name__)

AUTH_ISSUER = bff.AUTH_ISSUER


def _claims_for(access_token):
    """Ask Auth who the token belongs to, or None when it will not say."""

    try:
        response = requests.get(
            f"{AUTH_ISSUER}/userinfo/",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=bff.AUTH_TIMEOUT_SECONDS,
        )
    except requests.RequestException:
        logger.warning("Auth could not be reached to confirm a sign-in.")
        return None
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


@extend_schema(exclude=True)
class SsoTokenExchangeView(APIView):
    """POST {code, code_verifier, redirect_uri} -> session cookie or token."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        code = str(request.data.get("code") or "").strip()
        verifier = str(request.data.get("code_verifier") or "").strip()
        redirect_uri = str(request.data.get("redirect_uri") or "").strip()

        if not code or not verifier or not redirect_uri:
            return Response(
                {"detail": "code, code_verifier and redirect_uri are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if redirect_uri not in bff.allowed_redirect_uris():
            return Response(
                {"detail": "This redirect address is not allowed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        client_id, client_secret = bff.client_credentials()
        if not client_id or not client_secret:
            return Response(
                {"detail": "Sign-in is not configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        if bff.sessions_active() and not settings.TOKEN_ENCRYPTION_KEY:
            return Response(
                {"detail": "Sign-in is not configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            upstream = requests.post(
                f"{AUTH_ISSUER}/token/",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "code_verifier": verifier,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                timeout=bff.AUTH_TIMEOUT_SECONDS,
            )
        except requests.RequestException:
            return Response(
                {"detail": "The sign-in service could not be reached."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if upstream.status_code != 200:
            return Response(
                {"detail": "The sign-in code was refused. Please sign in again."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            payload = upstream.json()
        except ValueError:
            payload = {}

        token = payload.get("access_token")
        if not token:
            return Response(
                {"detail": "The sign-in service sent no token."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if not bff.sessions_active():
            return Response(
                {
                    "access_token": token,
                    "expires_in": payload.get("expires_in"),
                }
            )

        return self._start_session(request, token, payload)

    def _start_session(self, request, access_token, tokens):
        """Keep the tokens server-side and hand the browser a cookie."""

        claims = _claims_for(access_token)
        if claims is None:
            return Response(
                {
                    "detail": (
                        "The sign-in service could not confirm this account. "
                        "Please sign in again."
                    )
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )

        # Raises 401/403 for an address outside the domain, or for an account
        # with no ISMP access, before anything is stored.
        user = user_from_claims(claims)

        # The same claim that just allowed ISMP in, stored with the session:
        # Auth's access tokens are opaque and carry no claims to read later.
        systems = authorized_systems_from_claims(claims)
        raw_id, _session = bff.start_session(user, tokens, systems)
        response = Response(session_payload(user, systems))
        bff.set_session_cookie(response, raw_id)
        get_token(request)
        return response
