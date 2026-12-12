"""The three calls a browser makes about *who it is working as*.

``GET    /api/v1/auth/context/``  what is available, and what is active
``POST   /api/v1/auth/context/``  switch to a role and placement
``DELETE /api/v1/auth/context/``  stop acting as anything (sign-out)

The handle is issued exactly once, by ``POST``. It is an opaque random string
whose hash is stored on the row; the browser presents it in the
``X-ISMP-Context`` header and the server compares hashes. Nothing else in the
payload can be used to name a placement -- a client that edits ``placement_id``
in a request body is still only *asking*, and the server checks the ask against
the placements the account actually holds.

``GET`` is a pure read. It does not auto-select, because a GET that creates a
session row is a GET that a link previewer can trigger; when there is no live
context it says so and lists the choices, and the client ``POST``s. The backend
entry points may call :func:`ismp.context_service.ensure` themselves when an
account has exactly one possible scope, so a person with a single placement
never sees a picker at all.
"""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access, context_service
from ismp.models import SELECTION_ALL, SELECTION_ONE, RoleContextSwitch, UserContext


class ContextSwitchRequest(serializers.Serializer):
    role_code = serializers.CharField()
    selection = serializers.ChoiceField(
        choices=[SELECTION_ONE, SELECTION_ALL], default=SELECTION_ONE
    )
    # Only meaningful for ONE. Omitted means "the only one there is"; asking
    # for a placement that is not yours is refused, never quietly replaced.
    placement_id = serializers.IntegerField(required=False, allow_null=True)


def _context_payload(scope):
    return context_service.describe_scope(scope)


def _bootstrap_payload(user):
    """Everything the client needs to draw the switcher, without writing."""

    options = context_service.candidate_selections(user)
    context = access.live_context_row(user)

    payload = {
        "operational": access.placements_enabled(),
        "options": options,
        "context": None,
        "setup_required": False,
        "pick_required": False,
        "superseded": False,
        # A single assignment is shown, never offered as a choice: there is
        # nothing to pick, so the switcher does not pretend otherwise.
        "switchable": sum(len(option["placements"]) for option in options) > 1,
    }

    if not payload["operational"]:
        # The old single-role world: nothing here applies, and the client keeps
        # whatever it did before.
        return payload

    if context is not None and access.context_is_live(context):
        try:
            payload["context"] = _context_payload(
                access.scope_for_context(user, context)
            )
        except (access.ContextSuperseded, access.NoPlacementError):
            # The row is live but what it points at is gone. Revoke it as
            # superseded rather than leaving a context that cannot resolve.
            context_service.revoke(context, UserContext.REASON_SUPERSEDED)
            payload["superseded"] = True
            payload["pick_required"] = bool(options)
            payload["setup_required"] = not options
        return payload

    if context is not None:
        # Past its clock but the sweeper has not reached it yet.
        context_service.revoke(context, context_service.expiry_reason(context))
        payload["superseded"] = True

    payload["pick_required"] = bool(options)
    payload["setup_required"] = not options
    return payload


@extend_schema(exclude=True)
class RoleContextView(APIView):
    """GET the picture, POST to switch, DELETE to stand down."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_bootstrap_payload(request.user))

    def post(self, request):
        if not access.placements_enabled():
            raise ValidationError(
                {"detail": "Role contexts are not in use on this deployment."}
            )

        serializer = ContextSwitchRequest(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # switch() raises NoPlacementError / ContextRequired as 409s, which is
        # what tells the client "you are signed in, but not set up" or "pick
        # one of these" rather than lying with a 403.
        context, handle = context_service.switch(
            request.user,
            data["role_code"],
            selection=data["selection"],
            placement_id=data.get("placement_id"),
            source=RoleContextSwitch.SOURCE_USER,
        )

        scope = access.scope_for_context(request.user, context)
        payload = _context_payload(scope)
        payload["header"] = context_service.context_header_name()
        # The one and only time the handle leaves the server.
        payload["handle"] = handle
        return Response(payload, status=status.HTTP_201_CREATED)

    def delete(self, request):
        if not access.placements_enabled():
            return Response(status=status.HTTP_204_NO_CONTENT)

        context_service.revoke_live(request.user, UserContext.REASON_LOGOUT)
        # Clear the cached copy so a later call in the same request cannot act
        # on a context this request just revoked.
        setattr(request, "_ismp_context", None)
        return Response(status=status.HTTP_204_NO_CONTENT)


def _refuse_unheld(user, role_code, placement_id):
    """Refuse a role or place the account does not hold, with a 403.

    ``POST /auth/context/`` answers "you are signed in but not set up" with a
    409 and no placement at all; this surface answers the narrower question a
    switcher asks -- "may I be *that*?" -- and the answer is no. Keeping the two
    apart means a client can tell a missing setup from a refused switch without
    reading a code string.

    An account holding nothing is still a setup problem rather than a refusal,
    so that case is left to the service, which returns the 409 the frontend
    shows a "not set up" screen for.
    """

    selectable = set(context_service.selectable_roles(user))
    if not selectable:
        return
    if role_code not in selectable:
        raise access.NotPermitted()
    if placement_id is not None:
        held = {
            ref.placement_id
            for ref in access.live_placements(user, role_code)
        }
        if placement_id not in held:
            raise access.NotPermitted()


@extend_schema(exclude=True)
class MeContextView(APIView):
    """The signed-in account's own working context.

    ``GET`` reads, ``PUT`` (or ``POST``) switches, ``DELETE`` stands down. It is
    the same engine as ``/auth/context/``; the difference is the answer a
    refused switch gets -- 403 here, 409 there -- and that ``PUT`` names the
    active context in the same shape ``GET`` uses, so a client can treat the
    switch as "set this, then render the answer".
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_bootstrap_payload(request.user))

    def _switch(self, request, *, status_code):
        if not access.placements_enabled():
            raise ValidationError(
                {"detail": "Role contexts are not in use on this deployment."}
            )

        serializer = ContextSwitchRequest(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        _refuse_unheld(
            request.user, data["role_code"], data.get("placement_id")
        )

        context, handle = context_service.switch(
            request.user,
            data["role_code"],
            selection=data["selection"],
            placement_id=data.get("placement_id"),
            source=RoleContextSwitch.SOURCE_USER,
        )

        scope = access.scope_for_context(request.user, context)
        payload = _context_payload(scope)
        payload["header"] = context_service.context_header_name()
        # The one and only time the handle leaves the server.
        payload["handle"] = handle
        return Response(payload, status=status_code)

    def put(self, request):
        return self._switch(request, status_code=status.HTTP_200_OK)

    def post(self, request):
        return self._switch(request, status_code=status.HTTP_201_CREATED)

    def delete(self, request):
        if not access.placements_enabled():
            return Response(status=status.HTTP_204_NO_CONTENT)

        context_service.revoke_live(request.user, UserContext.REASON_LOGOUT)
        setattr(request, "_ismp_context", None)
        return Response(status=status.HTTP_204_NO_CONTENT)

