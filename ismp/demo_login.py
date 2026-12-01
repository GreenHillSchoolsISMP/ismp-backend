"""A demo-only sign-in for the accounts on the demo roster.

Use it when single sign-on is not available (a demo, a broken link to Auth).
It sits beside the GreenHill Auth code and changes none of it: with
``ISMP_DEMO_LOGIN`` off, which is the default, none of these endpoints exist
and nothing here has any effect.

What it will and will not do, on purpose:

* Only accounts in the "Demo login" group can use it (see ``demo_accounts``
  and the ``seed_demo_users`` command). Anyone else's password never works
  here, so this is not a second password login for the whole school.
* It starts an ordinary Django session. The role comes from the account's
  profile, so every role check, queue and home page behaves as it does for a
  person who signed in through Auth.
* The login form is protected against cross-site requests and slowed down
  against password guessing.
* There is no list of accounts to browse: you have to know the email.
"""

import logging

from django.conf import settings
from django.contrib.auth import authenticate, get_user
from django.contrib.auth import login as django_login
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from ismp.demo_accounts import is_demo_user
from ismp.oidc_auth import enforce_csrf

logger = logging.getLogger(__name__)


def demo_login_enabled():
    return bool(getattr(settings, "ISMP_DEMO_LOGIN", False))


def demo_session_user(request):
    """The demo account signed in on this request's Django session, else None.

    Always None while the demo login is off, so turning the switch off signs
    every demo session out of the API at once.
    """
    if not demo_login_enabled():
        return None
    # Read the session itself: with no authenticators DRF replaces
    # ``request.user`` with an anonymous user.
    user = get_user(getattr(request, "_request", request))
    return user if is_demo_user(user) else None


class DemoLoginThrottle(AnonRateThrottle):
    scope = "demo_login"


class DemoLoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(max_length=128, trim_whitespace=False)


@extend_schema(exclude=True)
class DemoLoginView(APIView):
    """POST {username, password} -> a Django session for a demo account."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [DemoLoginThrottle]

    def post(self, request):
        if not demo_login_enabled():
            raise Http404
        enforce_csrf(request._request)

        serializer = DemoLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        username = serializer.validated_data["username"].strip().lower()
        password = serializer.validated_data["password"]

        user = authenticate(request._request, username=username, password=password)
        # The same answer for a wrong password and for an account that is not a
        # demo account, so the form cannot be used to find out who exists.
        if user is None or not is_demo_user(user):
            return Response(
                {"detail": "That email and password did not match."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        django_login(
            request._request,
            user,
            backend="django.contrib.auth.backends.ModelBackend",
        )
        from ismp.bff_views import session_payload

        logger.info("Demo sign-in for user %s.", user.pk)
        return Response(session_payload(user))
