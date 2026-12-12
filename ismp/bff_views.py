"""Views that keep the browser signed in without ever handing it a token.

``/api/v1/auth/session/`` answers who the browser is signed in as, and
``/api/v1/auth/logout/`` ends the session, revokes its tokens at Auth and says
where to go for the global sign-out.
"""

from django.contrib.auth import logout as django_logout
from django.middleware.csrf import get_token
from drf_spectacular.utils import extend_schema
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import bff, context_service
from ismp.demo_login import demo_session_user
from ismp.oidc_auth import SsoSessionAuthentication


def session_payload(user, systems=()):
    """Who is signed in, and which systems they may open. Never a token."""

    profile = getattr(user, "profile", None)
    full_name = (getattr(profile, "full_name", "") or "").strip()
    payload = {
        "signed_in": True,
        "user": {
            "id": user.pk,
            "email": user.email,
            "name": full_name
            or user.get_full_name()
            or user.get_username(),
            "role": getattr(profile, "role", "") or "",
            "is_staff": bool(user.is_staff or user.is_superuser),
            # The switcher's tiles. An empty list means Auth reported none (or
            # this sign-in has no Auth token behind it), and the header then
            # offers the workspace alone.
            "authorized_systems": list(systems),
        },
    }
    # What the account is working as right now, in the same shape GET
    # /me/context/ answers with. Absent while the placement engine is off, so
    # the old single-role header keeps drawing exactly what it drew before.
    context = context_service.describe_active(user)
    if context is not None:
        payload["user"]["context"] = context
    avatar = (getattr(profile, "avatar", "") or "").strip()
    if avatar:
        # Left out rather than sent empty, so a reader can tell "no photo" from
        # "a photo whose address is blank" and draw initials in the first case.
        payload["user"]["picture"] = avatar
    return payload


@extend_schema(exclude=True)
class SsoSessionView(APIView):
    """GET -> {signed_in, user} for the session cookie, renewed if due."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request):
        # Plant the CSRF cookie the frontend echoes on every write.
        get_token(request)
        # A demo account signed in through the demo login (off unless
        # ISMP_DEMO_LOGIN is on) has a plain Django session, not an Auth one.
        demo_user = demo_session_user(request)
        if demo_user is not None:
            return Response(session_payload(demo_user))
        if not bff.sessions_active():
            response = Response({"signed_in": False})
            bff.clear_session_cookie(response)
            return response
        session = bff.session_from_request(request)
        if session is None:
            response = Response({"signed_in": False})
            bff.clear_session_cookie(response)
            return response
        # Every page that draws the header asks this, so it is also the cheapest
        # place to notice a name or photo that changed in Auth: sync_identity
        # asks Auth at most once every five minutes per session.
        bff.sync_identity(session)
        payload = session_payload(session.user, bff.session_systems(session))
        payload["expires_at"] = session.expires_at
        return Response(payload)


@extend_schema(exclude=True)
class SsoLogoutView(APIView):
    """POST -> end the session, revoke its tokens, point at Auth's sign-out.

    A person who signed in with a plain Django login (local development, or the
    admin site) has no Auth session, so that login is ended here too: after
    this call nobody is signed in by any route.
    """

    authentication_classes = [SsoSessionAuthentication]
    permission_classes = [AllowAny]

    def post(self, request):
        session = bff.load_session(request.COOKIES.get(bff.cookie_name(), ""))
        # Build the sign-out address first: it needs the stored ID token, and
        # end_session is what forgets it.
        redirect_to = bff.logout_url(session)
        bff.end_session(session, reason="logout", revoke=True)
        # Ends a Django login as well, and forgets its session cookie.
        django_logout(request._request)
        response = Response(
            {"signed_in": False, "logout_url": redirect_to}
        )
        bff.clear_session_cookie(response)
        return response
