"""Permission classes that apply the placement engine to a request.

These belong in the DRF layer, not in middleware. A Django middleware runs
before ``AuthenticationMiddleware`` has been given a chance to run DRF's own
authentication, so it would see ``AnonymousUser`` and could never tell a
"setup required" account from a signed-out one. ``has_permission`` runs after
authentication and before the view, which is exactly the ordering the context
needs.

Every class here is inert while ``ISMP_PLACEMENTS_ENABLED`` is off: it returns
``True`` and the old single-role checks keep working. That is what makes the
rollout a settings change rather than a deploy.
"""

from __future__ import annotations

from rest_framework.permissions import BasePermission

from ismp import access, context_service
from ismp.models import ADMINISTRATOR_ROLE_CODE


class HasOperationalContext(BasePermission):
    """The request may proceed only with a live, un-superseded context.

    Resolution is attempted here and cached on the request by
    :func:`ismp.context_service.resolve_for_request`, so a view can ask
    :func:`ismp.context_service.scope_for_request` afterwards without a second
    database round trip.
    """

    message = "Choose the role and place you are working as."

    def has_permission(self, request, view):
        if not access.placements_enabled():
            return True
        if not getattr(request.user, "is_authenticated", False):
            return True  # Let the authentication class produce the 401.
        # Raises ContextRequired / ContextSuperseded / ContextSuperseded, which
        # DRF renders as the 409 the frontend switches on.
        context_service.resolve_for_request(request)
        return True


class HasCapability(BasePermission):
    """The live context holds a named capability.

    ``view.required_capability`` names it, and ``view.required_capability_map``
    may name one per HTTP method when reading and writing differ. A capability
    the engine has never heard of is a programming error and raises, rather than
    defaulting to "allowed".
    """

    message = "Your role cannot do that here."

    def has_permission(self, request, view):
        if not access.placements_enabled():
            return True
        if not getattr(request.user, "is_authenticated", False):
            return True

        per_method = getattr(view, "required_capability_map", None) or {}
        capability = per_method.get(request.method) or getattr(
            view, "required_capability", None
        )
        if not capability:
            return True

        scope = context_service.scope_for_request(request)
        scope.require(capability)
        return True


class IsAdministrator(BasePermission):
    """The account holds a live Administrator placement.

    Not ``user.is_staff``: staff is a Django admin flag, and the point of this
    whole layer is that the two are different questions. With the engine off
    the answer comes from ``UserProfile.role``, which is exactly what the
    per-module copies of this check used to do -- including for a deployment
    where sign-in is not enforced, where the Django staff flag would have
    answered a different question.
    """

    message = "Administrators only."

    def has_permission(self, request, view):
        if not getattr(request.user, "is_authenticated", False):
            return False
        if access.placements_enabled():
            return bool(administrator_placements(request.user))

        from django.conf import settings

        from ismp.oidc_auth import ISMPBearerRequired

        if settings.ISMP_AUTH_ENFORCED and not ISMPBearerRequired().has_permission(
            request, view
        ):
            return False
        return profile_is_administrator(request.user)


def profile_is_administrator(user):
    """The old single-role answer, kept for the rollout window only."""

    profile = getattr(user, "profile", None)
    if profile is None:
        return False
    return getattr(profile, "role", "") == access.role_label_for_code(
        ADMINISTRATOR_ROLE_CODE
    )


def administrator_placements(user):
    """The organisation-wide Administrator placements ``user`` holds."""

    if user is None or not getattr(user, "is_authenticated", False):
        return []
    return [
        ref
        for ref in access.live_placements(user, ADMINISTRATOR_ROLE_CODE)
        if ref.is_organisation
    ]

