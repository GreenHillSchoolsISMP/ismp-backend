"""Exchange an OAuth authorisation code for an access token.

The auth service registers ISMP as a confidential client, so the client
secret must stay on the server. The browser sends the one-time code and the
PKCE verifier here; this view adds the secret and calls auth's token endpoint.
Only the access token is returned to the browser.
"""

import os

import requests
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

AUTH_ISSUER = os.environ.get(
    "AUTH_ISSUER",
    "https://greenhill-auth-backend2.onrender.com/o",
).rstrip("/")


def _allowed_redirect_uris():
    raw = os.environ.get("SSO_REDIRECT_URIS", "http://localhost:5174/callback")
    return {item for item in raw.replace(",", " ").split() if item}


@extend_schema(exclude=True)
class SsoTokenExchangeView(APIView):
    """POST {code, code_verifier, redirect_uri} -> {access_token, expires_in}."""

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

        if redirect_uri not in _allowed_redirect_uris():
            return Response(
                {"detail": "This redirect address is not allowed."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        client_id = os.environ.get("INCIDENT_CLIENT_ID", "")
        client_secret = os.environ.get("INCIDENT_CLIENT_SECRET", "")
        if not client_id or not client_secret:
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
                timeout=10,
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

        payload = upstream.json()
        token = payload.get("access_token")
        if not token:
            return Response(
                {"detail": "The sign-in service sent no token."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response(
            {
                "access_token": token,
                "expires_in": payload.get("expires_in"),
            }
        )