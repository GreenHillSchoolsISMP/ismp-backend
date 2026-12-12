"""Internal work notes on tickets (CA-04).

GET  technician/tickets/<ticket_number>/notes/  lists a ticket's notes.
POST technician/tickets/<ticket_number>/notes/  adds a note.

Notes are for the team only. Like the queue (CA-01) and status updates
(CA-03), this uses ``request.user`` and the role, campus and department on the
officer's UserProfile, so a team member can only reach notes on tickets they
could see in their queue.

Nothing here (and no requester-facing serializer or view) may expose work
notes to requesters. ``WorkNote`` is deliberately not part of IncidentSerializer
or TicketSerializer.
"""

from drf_spectacular.utils import (
    OpenApiResponse,
    extend_schema,
    extend_schema_field,
)
from rest_framework import serializers, status
from rest_framework.permissions import SAFE_METHODS, BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import (
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import WorkNote
from ismp.oidc_auth import ISMPBearerRequired
from ismp.ticket_events import announce_note
from ismp.ticket_status import KIND_INCIDENT, find_ticket

# Widen this set if supervisors or administrators should add notes too.
NOTE_WRITE_ROLES = {ROLE_OFFICER, ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD}

MAX_NOTE_LENGTH = 5000


class CanUseWorkNotes(BasePermission):
    """Any queue role can read notes; only officers can add them."""

    message = "You do not have access to internal work notes."

    def has_permission(self, request, view):
        scope = get_queue_scope(request.user)
        if scope is None:
            return False
        if request.method in SAFE_METHODS:
            return True
        return role_for(request.user) in NOTE_WRITE_ROLES


class WorkNoteSerializer(serializers.ModelSerializer):
    body = serializers.CharField(
        max_length=MAX_NOTE_LENGTH,
        error_messages={
            "blank": "Enter a note.",
            "required": "Enter a note.",
        },
    )
    author_id = serializers.IntegerField(read_only=True, allow_null=True)
    author_name = serializers.SerializerMethodField()

    class Meta:
        model = WorkNote
        fields = ["id", "body", "author_id", "author_name", "created_at"]
        read_only_fields = ["id", "created_at"]

    @extend_schema_field(serializers.CharField())
    def get_author_name(self, obj):
        user = obj.author
        if user is None:
            # Written by the system to record who was told about something.
            return "System"
        # A user without a profile has no ``profile`` attribute at all.
        profile = getattr(user, "profile", None)
        full_name = profile.full_name if profile is not None else ""
        return full_name or user.get_username()


class TicketWorkNoteView(APIView):
    permission_classes = [ISMPBearerRequired, CanUseWorkNotes]

    def _find_ticket(self, request, ticket_number):
        _, scope = get_queue_scope(request.user)
        return find_ticket(ticket_number.strip(), scope)

    @extend_schema(
        tags=["Tickets"],
        summary="List a ticket's internal work notes",
        responses={
            200: WorkNoteSerializer(many=True),
            403: OpenApiResponse(
                description="Not a member of the campus department team."
            ),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the user's campus and department."
                )
            ),
        },
    )
    def get(self, request, ticket_number):
        found = self._find_ticket(request, ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        _, ticket = found

        notes = ticket.work_notes.select_related("author__profile")
        return Response(WorkNoteSerializer(notes, many=True).data)

    @extend_schema(
        tags=["Tickets"],
        summary="Add an internal work note (Action Officer)",
        request=WorkNoteSerializer,
        responses={
            201: WorkNoteSerializer,
            400: OpenApiResponse(description="The note is blank or too long."),
            403: OpenApiResponse(description="Not an Action Officer."),
            404: OpenApiResponse(
                description=(
                    "No such ticket in the officer's campus and department."
                )
            ),
        },
    )
    def post(self, request, ticket_number):
        found = self._find_ticket(request, ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket = found

        serializer = WorkNoteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        owner = (
            {"incident": ticket}
            if kind == KIND_INCIDENT
            else {"service_request": ticket}
        )
        note = serializer.save(author=request.user, **owner)
        announce_note(kind, ticket, request.user, note.body)

        return Response(
            WorkNoteSerializer(note).data,
            status=status.HTTP_201_CREATED,
        )