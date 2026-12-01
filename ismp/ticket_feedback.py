"""Ratings of how a resolved ticket was handled.

Three ways in:

* ``tickets/<number>/feedback/``: the signed-in requester rates their own
  ticket in the app. Their resolver and admins can read the rating.
* ``feedback/link/<token>/``: the same rating from the link in the resolved
  email. The token is signed, expires, and names one ticket, so a public
  reporter with no account can rate without signing in.
* ``reports/feedback/``: the summary for Administrators and Department Heads.

A ticket can be rated once, and only after it has been resolved or closed.
"""

from datetime import timedelta
from urllib.parse import quote

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Avg, Count
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import ROLE_DEPARTMENT_HEAD
from ismp.executive_report import (
    CanViewExecutiveReport,
    parse_period,
    report_role,
)
from ismp.models import Incident, ServiceRequest, TicketAuditEntry, TicketFeedback
from ismp.throttles import TrackVerifyThrottle
from ismp.ticket_closure_info import closed_by, requester_reopen_count
from ismp.ticket_events import announce_rating

RATABLE_STATUSES = {"RESOLVED", "CLOSED"}
MAX_COMMENT_LENGTH = 1000
TOKEN_SALT = "ismp.ticket-feedback"
TOKEN_MAX_AGE = timedelta(days=30)
LOW_RATING = 2
# From this rating up the person was satisfied, so the ticket may only be
# closed. Enforced here as well as in the app.
REOPEN_BLOCKED_FROM_RATING = 3


# --------------------------------------------------------------------------
# Tickets and links
# --------------------------------------------------------------------------


def find_ticket(ticket_number):
    """Return ``(kind, ticket)`` for a ticket number, or None."""
    number = (ticket_number or "").strip()
    ticket = (
        Incident.objects.filter(ticket_number=number, deleted_at__isnull=True)
        .select_related("department", "assigned_to")
        .first()
    )
    if ticket is not None:
        return "incident", ticket
    ticket = (
        ServiceRequest.objects.filter(
            ticketNumber=number, ticket_type="SERVICE", deleted_at__isnull=True
        )
        .select_related("department", "assigned_to")
        .first()
    )
    if ticket is not None:
        return "service", ticket
    return None


def ticket_number_of(kind, ticket):
    return ticket.ticket_number if kind == "incident" else ticket.ticketNumber


def ticket_title_of(kind, ticket):
    if kind == "incident":
        return ticket.title
    return ticket.title or ticket.category or ""


def feedback_token(ticket_number):
    return signing.dumps(ticket_number, salt=TOKEN_SALT, compress=True)


def ticket_number_from_token(token):
    """The ticket number a link names, or None if it is forged or expired."""
    try:
        return signing.loads(
            token,
            salt=TOKEN_SALT,
            max_age=int(TOKEN_MAX_AGE.total_seconds()),
        )
    except signing.BadSignature:
        return None


def feedback_link(ticket_number):
    """The link for the "Confirm your resolution" button in the resolved email.

    It opens the rating page for this ticket. Nothing is saved until the
    person presses Submit, so a mail scanner that opens the link cannot rate
    anything.
    """
    base = (settings.ISMP_PUBLIC_URL or "").rstrip("/")
    return f"{base}/rate/{quote(feedback_token(ticket_number), safe='')}"


# --------------------------------------------------------------------------
# Serializers
# --------------------------------------------------------------------------


class FeedbackSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    comment = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=MAX_COMMENT_LENGTH,
        trim_whitespace=True,
    )

    def to_internal_value(self, data):
        unknown = set(data) - set(self.fields) if hasattr(data, "keys") else set()
        if unknown:
            raise serializers.ValidationError(
                {"non_field_errors": ["Unexpected fields are not accepted."]}
            )
        return super().to_internal_value(data)


def _feedback_payload(feedback):
    if feedback is None:
        return None
    return {
        "rating": feedback.rating,
        "comment": feedback.comment,
        "channel": feedback.channel,
        "created_at": feedback.created_at,
    }


def saved_rating(ticket_number):
    """The rating already given for a ticket number, or None."""
    return (
        TicketFeedback.objects.filter(ticket_number=ticket_number)
        .values_list("rating", flat=True)
        .first()
    )


def _can_change_rating(kind, ticket, feedback):
    """True once the ticket was reopened and resolved again.

    The first rating stays one-shot. After a reopen, the requester may update
    it, so the score describes how it ended and not only the first attempt.
    """
    return (
        feedback is not None
        and ticket.status == "RESOLVED"
        and requester_reopen_count(kind, ticket) >= 1
    )


def _ticket_payload(kind, ticket, feedback):
    ticket_number = ticket_number_of(kind, ticket)
    return {
        "ticket_number": ticket_number,
        "title": ticket_title_of(kind, ticket),
        "kind": kind,
        "status": ticket.status,
        "closed_by": closed_by(kind, ticket),
        "department": ticket.department.name if ticket.department_id else "",
        "can_rate": feedback is None and ticket.status in RATABLE_STATUSES,
        "can_change_rating": _can_change_rating(kind, ticket, feedback),
        "feedback": _feedback_payload(feedback),
    }


def _change_feedback(kind, ticket, feedback, data):
    """The requester changes their rating after a reopen. Returns ``(feedback, error)``."""
    from ismp.audit import record_audit
    if not _can_change_rating(kind, ticket, feedback):
        return None, Response(
            {"detail": "This ticket has already been rated."},
            status=status.HTTP_409_CONFLICT,
        )
    old_rating = feedback.rating
    new_rating = data["rating"]
    new_comment = data.get("comment", "")
    if new_rating == old_rating and new_comment == feedback.comment:
        return feedback, None
    with transaction.atomic():
        feedback.rating = new_rating
        feedback.comment = new_comment
        # The rating now describes the fix that worked, so it moves to
        # whoever holds the ticket.
        feedback.resolver = ticket.assigned_to
        feedback.save(update_fields=["rating", "comment", "resolver"])
        if ticket.requester is not None:
            record_audit(
                kind,
                ticket,
                ticket.requester,
                TicketAuditEntry.ACTION_FIELD_EDITED,
                field="rating",
                old_value=str(old_rating),
                new_value=str(new_rating),
                reason="The requester changed their rating after the reopen",
            )
    announce_rating(kind, ticket, feedback.rating, feedback.comment)
    return feedback, None


def _save_feedback(kind, ticket, data, channel, requester):
    """Store the rating once, or update it after a reopen. Returns ``(feedback, error_response)``."""
    if ticket.status not in RATABLE_STATUSES:
        return None, Response(
            {"detail": "This ticket has not been resolved yet."},
            status=status.HTTP_409_CONFLICT,
        )
    number = ticket_number_of(kind, ticket)
    existing = TicketFeedback.objects.filter(ticket_number=number).first()
    if existing is not None:
        return _change_feedback(kind, ticket, existing, data)
    try:
        with transaction.atomic():
            feedback = TicketFeedback.objects.create(
                ticket_number=number,
                kind=kind,
                rating=data["rating"],
                comment=data.get("comment", ""),
                channel=channel,
                requester=ticket.requester,
                resolver=ticket.assigned_to,
                department=ticket.department,
            )
    except IntegrityError:
        return None, Response(
            {"detail": "This ticket has already been rated."},
            status=status.HTTP_409_CONFLICT,
        )
    announce_rating(kind, ticket, feedback.rating, feedback.comment)
    return feedback, None

def _may_read(user, ticket):
    return (
        ticket.requester_id == user.pk
        or ticket.assigned_to_id == user.pk
        or report_role(user) is not None
    )


# --------------------------------------------------------------------------
# Views
# --------------------------------------------------------------------------


class TicketFeedbackView(APIView):
    """Read or give the rating for one ticket, signed in."""

    permission_classes = [IsAuthenticated]
    serializer_class = FeedbackSerializer

    @extend_schema(
        tags=["Tickets"],
        operation_id="get_ticket_feedback",
        responses={200: OpenApiTypes.OBJECT, 404: OpenApiResponse(description="Ticket not found.")},
    )
    def get(self, request, ticket_number):
        found = find_ticket(ticket_number)
        if found is None or not _may_read(request.user, found[1]):
            return Response(
                {"detail": "Ticket not found."}, status=status.HTTP_404_NOT_FOUND
            )
        kind, ticket = found
        feedback = TicketFeedback.objects.filter(
            ticket_number=ticket_number_of(kind, ticket)
        ).first()
        payload = _ticket_payload(kind, ticket, feedback)
        # Only the requester may rate; everyone else just reads.
        payload["can_rate"] = (
            payload["can_rate"] and ticket.requester_id == request.user.pk
        )

        payload["can_change_rating"] = (
            payload["can_change_rating"]
            and ticket.requester_id == request.user.pk
        )
        return Response(payload)

    @extend_schema(
        tags=["Tickets"],
        operation_id="rate_ticket",
        request=FeedbackSerializer,
        responses={
            201: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="The rating is not valid."),
            404: OpenApiResponse(description="Ticket not found."),
            409: OpenApiResponse(description="Not resolved yet, or already rated."),
        },
    )
    def post(self, request, ticket_number):
        found = find_ticket(ticket_number)
        # Only the person who raised the ticket may rate it.
        if found is None or found[1].requester_id != request.user.pk:
            return Response(
                {"detail": "Ticket not found."}, status=status.HTTP_404_NOT_FOUND
            )
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        kind, ticket = found
        feedback, error = _save_feedback(
            kind, ticket, serializer.validated_data, TicketFeedback.CHANNEL_APP, request.user
        )
        if error is not None:
            return error
        return Response(
            _ticket_payload(kind, ticket, feedback), status=status.HTTP_201_CREATED
        )


class FeedbackLinkView(APIView):
    """Read or give the rating from the link in the resolved email."""

    permission_classes = [AllowAny]
    throttle_classes = [TrackVerifyThrottle]
    serializer_class = FeedbackSerializer

    NOT_FOUND = {"detail": "This feedback link is not valid or has expired."}

    def _ticket(self, token):
        number = ticket_number_from_token(token)
        return find_ticket(number) if number else None

    @extend_schema(
        tags=["Tickets"],
        operation_id="get_feedback_by_link",
        responses={200: OpenApiTypes.OBJECT, 404: OpenApiResponse(description="Bad link.")},
    )
    def get(self, request, token):
        found = self._ticket(token)
        if found is None:
            return Response(self.NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        kind, ticket = found
        feedback = TicketFeedback.objects.filter(
            ticket_number=ticket_number_of(kind, ticket)
        ).first()
        return Response(_ticket_payload(kind, ticket, feedback))

    @extend_schema(
        tags=["Tickets"],
        operation_id="rate_ticket_by_link",
        request=FeedbackSerializer,
        responses={
            201: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="The rating is not valid."),
            404: OpenApiResponse(description="Bad link."),
            409: OpenApiResponse(description="Not resolved yet, or already rated."),
        },
    )
    def post(self, request, token):
        found = self._ticket(token)
        if found is None:
            return Response(self.NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        serializer = self.serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        kind, ticket = found
        feedback, error = _save_feedback(
            kind, ticket, serializer.validated_data, TicketFeedback.CHANNEL_EMAIL, None
        )
        if error is not None:
            return error
        return Response(
            _ticket_payload(kind, ticket, feedback), status=status.HTTP_201_CREATED
        )


def _summary(queryset):
    totals = queryset.aggregate(count=Count("id"), average=Avg("rating"))
    counts = {row["rating"]: row["n"] for row in queryset.values("rating").annotate(n=Count("id"))}
    average = totals["average"]
    return {
        "count": totals["count"],
        "average": round(average, 2) if average is not None else None,
        "distribution": {str(star): counts.get(star, 0) for star in range(1, 6)},
    }


class FeedbackSummaryView(APIView):
    """Average rating, spread and recent low ratings for the chosen period."""

    permission_classes = [CanViewExecutiveReport]

    @extend_schema(
        tags=["Executive Reports"],
        operation_id="feedback_summary",
        responses={200: OpenApiTypes.OBJECT, 403: OpenApiResponse(description="Not allowed.")},
    )
    def get(self, request):
        start, end, errors = parse_period(request.query_params)
        if errors:
            return Response(errors, status=status.HTTP_400_BAD_REQUEST)

        queryset = TicketFeedback.objects.all()
        if start:
            queryset = queryset.filter(created_at__date__gte=start)
        if end:
            queryset = queryset.filter(created_at__date__lte=end)
        if report_role(request.user) == ROLE_DEPARTMENT_HEAD:
            department = request.user.profile.department
            if department is None:
                return Response(
                    {"detail": "Your profile has no department."},
                    status=status.HTTP_403_FORBIDDEN,
                )
            queryset = queryset.filter(department=department)

        by_department = [
            {
                "department": row["department__name"] or "Unassigned",
                "count": row["count"],
                "average": round(row["average"], 2),
            }
            for row in queryset.values("department__name")
            .annotate(count=Count("id"), average=Avg("rating"))
            .order_by("-average", "department__name")
        ]
        needs_attention = [
            {
                "ticket_number": row.ticket_number,
                "rating": row.rating,
                "comment": row.comment,
                "department": row.department.name if row.department_id else "",
                "created_at": row.created_at,
            }
            for row in queryset.filter(rating__lte=LOW_RATING)
            .select_related("department")
            .order_by("-created_at")[:10]
        ]
        return Response(
            {
                "from": start,
                "to": end,
                **_summary(queryset),
                "by_department": by_department,
                "needs_attention": needs_attention,
            }
        )


__all__ = [
    "FeedbackLinkView",
    "FeedbackSummaryView",
    "TicketFeedbackView",
    "feedback_link",
    "feedback_token",
    "saved_rating",
]
