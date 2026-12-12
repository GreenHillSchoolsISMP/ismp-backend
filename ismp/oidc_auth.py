"""Authenticate ISMP API requests with a GreenHill SSO access token.

The auth service issues opaque OAuth access tokens, so ISMP cannot verify
them offline. Instead it asks the auth service's userinfo endpoint who the
token belongs to, and caches the answer briefly so each API call does not
trigger a network round trip.
"""

import hashlib
import os

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import IntegrityError, transaction
from rest_framework import authentication, exceptions
from rest_framework.authentication import CSRFCheck
from rest_framework.permissions import BasePermission, IsAdminUser

from ismp import auth_identity, bff
from ismp.auth_roles import role_from_claims, sync_grants, sync_placement, sync_role
from ismp.auth_systems import DEFAULT_ISMP_SYSTEM_NAMES, ismp_system_names
from ismp.bff import AUTH_ISSUER
from ismp.models import UserProfile

CACHE_SECONDS = int(os.environ.get("AUTH_TOKEN_CACHE_SECONDS", "60"))

# The domain check is an additional account restriction; system grants decide access.
ALLOWED_EMAIL_DOMAIN = os.environ.get(
    "ALLOWED_EMAIL_DOMAIN", "greenhillacademy.ac.ug"
).lower()
# The name Auth uses today. ISMP_AUTH_SYSTEM_NAMES lists every accepted name.
ISMP_SYSTEM_NAME = DEFAULT_ISMP_SYSTEM_NAMES[0]


class ISMPBearerRequired(BasePermission):
    message = "Sign in with GreenHill Auth to access ISMP."

    def has_permission(self, request, view):
        if not settings.ISMP_AUTH_ENFORCED:
            return True
        if request.user and request.user.is_authenticated and request.auth:
            return True
        # A demo account (only while ISMP_DEMO_LOGIN is on) is signed in by a
        # Django session, which carries no Auth token.
        from ismp.demo_login import demo_session_user

        return demo_session_user(request) is not None


class ISMPStaffWriteRequired(ISMPBearerRequired):
    def has_permission(self, request, view):
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return True
        return super().has_permission(request, view)


class ISMPAdminRequired(IsAdminUser):
    """Administrator only, decided by the ISMP role Auth syncs to the profile.

    While sign-in is enforced the Django ``is_staff`` and ``is_superuser``
    flags grant nothing: the caller reaches this endpoint through GreenHill
    Auth, and ``UserProfile.role`` — copied from the Auth roles on every
    sign-in — decides. A Django staff or superuser account is therefore not a
    way round the role, and a superuser with role ``Staff`` is refused.

    With enforcement off there is no identity provider to ask, so the old
    Django-staff check stands for local development.

    When the placement engine is switched on, "Administrator" stops being a
    word on a profile and becomes an organisation-wide placement, so the check
    is delegated to :mod:`ismp.permissions` and there is exactly one place that
    decides who an Administrator is.
    """

    def has_permission(self, request, view):
        if not settings.ISMP_AUTH_ENFORCED:
            return super().has_permission(request, view)
        if not ISMPBearerRequired().has_permission(request, view):
            return False
        from ismp import access
        from ismp.permissions import administrator_placements

        if access.placements_enabled():
            return bool(administrator_placements(request.user))
        try:
            return request.user.profile.role == "Administrator"
        except UserProfile.DoesNotExist:
            return False


class ConditionalGreenHillTokenAuthentication(authentication.BaseAuthentication):
    def authenticate(self, request):
        if not settings.ISMP_AUTH_ENFORCED:
            return None
        return GreenHillTokenAuthentication().authenticate(request)


SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def enforce_csrf(request):
    """Refuse an unsafe request that arrived without Django's CSRF token.

    The session cookie alone would let another site act as the signed-in user,
    so every POST, PUT, PATCH and DELETE has to carry the CSRF token Django
    handed the page.
    """

    if request.method in SAFE_METHODS:
        return
    check = CSRFCheck(lambda _request: None)
    check.process_request(request)
    reason = check.process_view(request, None, (), {})
    if reason:
        raise exceptions.PermissionDenied(f"CSRF check failed: {reason}")


class SsoSessionAuthentication(authentication.BaseAuthentication):
    """Authenticate a request with ISMP's own session cookie.

    The cookie carries an opaque id and nothing else; the tokens stay in the
    database, encrypted, and are renewed here when they are close to expiring.
    """

    def authenticate(self, request):
        session = bff.session_from_request(request)
        if session is None:
            return None
        enforce_csrf(request)
        return (session.user, session)

    def authenticate_header(self, request):
        return "Session"


class ConditionalSsoSessionAuthentication(authentication.BaseAuthentication):
    """Active only while sign-in is enforced and tokens are kept on the server.

    Both ``ISMP_AUTH_ENFORCED`` and ``ISMP_BFF_SESSIONS`` must be true; with
    either off the API behaves exactly as it did before sessions moved to the
    server.
    """

    def authenticate(self, request):
        if not bff.sessions_active():
            return None
        return SsoSessionAuthentication().authenticate(request)

    def authenticate_header(self, request):
        # Only answer with a 401 challenge while sessions are running; today's
        # behaviour is a 403 for anonymous requests, and existing tests rely on it.
        if not bff.sessions_active():
            return None
        return "Session"


def _authorized_for_ismp(claims):
    """Whether ``authorized_systems`` names ISMP under any accepted name.

    Auth sends the system's display name, and that name changed from
    "Incident Service Management" to "ISMP". Both spellings — or any others in
    ``ISMP_AUTH_SYSTEM_NAMES`` — are compared trimmed and case-insensitively.
    """
    authorized_systems = claims.get("authorized_systems")
    if not isinstance(authorized_systems, list):
        return False
    granted = {
        name.strip().lower()
        for name in authorized_systems
        if isinstance(name, str)
    }
    return any(name.lower() in granted for name in ismp_system_names())


def _linked_ismp_user(claims, email):
    if not _authorized_for_ismp(claims):
        raise exceptions.PermissionDenied("You don't have access to ISMP.")

    raw_subject = claims.get("sub")
    subject = raw_subject.strip() if isinstance(raw_subject, str) else ""
    if not subject or len(subject) > 255:
        raise exceptions.AuthenticationFailed(
            "The sign-in token does not carry an account identifier."
        )

    try:
        with transaction.atomic():
            return _link_auth_subject(claims, email, subject)
    except IntegrityError:
        profile = (
            UserProfile.objects.select_related("user")
            .filter(auth_subject=subject)
            .first()
        )
        if profile is None or profile.user.email.lower() != email:
            raise exceptions.PermissionDenied(
                "The Auth account cannot be linked to one ISMP profile."
            )
        if not profile.user.is_active:
            raise exceptions.AuthenticationFailed("Account is inactive.")
        return profile.user


def _link_auth_subject(claims, email, subject):
    User = get_user_model()
    # Auth decides the role; this is where a sign-in copies it across, and
    # every sign-in path funnels through here.
    role = role_from_claims(claims)
    matches = list(
        User.objects.select_for_update().filter(email__iexact=email)[:2]
    )
    if len(matches) > 1:
        raise exceptions.PermissionDenied(
            "The Auth account cannot be linked to one ISMP profile."
        )

    profile = (
        UserProfile.objects.select_for_update()
        .select_related("user")
        .filter(auth_subject=subject)
        .first()
    )
    if profile is not None:
        user = profile.user
        if matches and matches[0].pk != user.pk:
            raise exceptions.PermissionDenied(
                "The Auth account cannot be linked to one ISMP profile."
            )
        if user.email != email:
            user.email = email
            user.save(update_fields=["email"])
        sync_role(profile, claims)
        # Auth may have changed the name or the photo since the last sign-in,
        # so those are copied on every one, not only when the profile is new.
        auth_identity.apply_identity(user, profile, claims)
    else:
        user = matches[0] if matches else None
        if user is None:
            user, created = User.objects.get_or_create(
                username=email,
                defaults={"email": email},
            )
            user = User.objects.select_for_update().get(pk=user.pk)
            if not created and user.email.lower() != email:
                raise exceptions.PermissionDenied(
                    "The Auth account cannot be linked to one ISMP profile."
                )

        profile = (
            UserProfile.objects.select_for_update()
            .filter(user=user)
            .first()
        )
        if profile is None:
            profile = UserProfile(user=user)
        if profile.auth_subject and profile.auth_subject != subject:
            raise exceptions.PermissionDenied(
                "The ISMP profile is already linked to another Auth account."
            )
        profile.auth_subject = subject
        profile.role = role
        if profile.pk is None:
            profile.save()
        else:
            profile.save(update_fields=["auth_subject", "role"])
        # A first sign-in, or a first sign-in from Auth for an account that
        # already existed here: either way the name and photo come from Auth.
        auth_identity.apply_identity(user, profile, claims)

    if not user.is_active:
        raise exceptions.AuthenticationFailed("Account is inactive.")
    # A sign-in is a real claims fetch, so this is one of the two places
    # allowed to withdraw a grant: everything else leaves the table alone.
    sync_grants(profile, claims)
    sync_placement(profile, claims)
    return user


def email_from_claims(claims):
    """The address in Auth's claims, trimmed and checked against the domain."""

    raw_email = claims.get("email")
    email = raw_email.strip().lower() if isinstance(raw_email, str) else ""
    if not email:
        raise exceptions.AuthenticationFailed(
            "The token does not carry an email address."
        )

    # Only GreenHill email addresses may use ISMP. The "@" is part of the
    # check so look-alikes such as x@evilgreenhillacademy.ac.ug are refused.
    # Checked before get_or_create so refused people get no ISMP account.
    if not email.endswith("@" + ALLOWED_EMAIL_DOMAIN):
        raise exceptions.PermissionDenied(
            "Only GreenHill email addresses may use this system."
        )
    return email


def user_from_claims(claims):
    """The linked ISMP user behind a set of Auth claims.

    Signing in uses this too, so a session always belongs to the same person
    the bearer-token flow would have authenticated.
    """

    return _linked_ismp_user(claims, email_from_claims(claims))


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

        email = email_from_claims(claims)

        if settings.ISMP_AUTH_ENFORCED:
            user = _linked_ismp_user(claims, email)
        else:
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