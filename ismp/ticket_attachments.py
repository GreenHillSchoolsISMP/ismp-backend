"""Authenticated attachment management for Incidents and Service Requests."""

import logging

from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_OFFICER,
    get_queue_scope,
    role_for,
)
from ismp.filevalidation import (
    validate_attachment_count,
    validate_file,
    validate_total_attachment_size,
)
from ismp.models import (
    Incident,
    IncidentAttachment,
    ServiceRequest,
    ServiceRequestAttachment,
)

logger = logging.getLogger(__name__)

DOWNLOAD_LINK_MAX_AGE = 300
DOWNLOAD_LINK_SALT = "ismp.ticket-attachment-download"
KIND_INCIDENT = "incident"
KIND_SERVICE = "service"


def find_ticket(ticket_number):
    """Return a live ticket and its attachment-model details."""

    if ticket_number.upper().startswith("INC-"):
        ticket = Incident.objects.filter(
            ticket_number=ticket_number,
            deleted_at__isnull=True,
        ).first()
        if ticket is not None:
            return KIND_INCIDENT, ticket, IncidentAttachment, "incident"
    elif ticket_number.upper().startswith("REQ-"):
        ticket = ServiceRequest.objects.filter(
            ticketNumber=ticket_number,
            ticket_type="SERVICE",
            deleted_at__isnull=True,
        ).first()
        if ticket is not None:
            return KIND_SERVICE, ticket, ServiceRequestAttachment, "ticket"
    return None


def user_can_access_ticket(user, ticket):
    """Allow the people who own the ticket, and nobody else.

    ``UserProfile.role`` — synced from GreenHill Auth — decides: the requester,
    the officer the ticket is assigned to, anyone who can see the ticket's
    campus and department queue (the Campus Action Officers there, its
    Department Supervisor and its Department Head), and any Administrator.

    Django's ``is_staff`` flag is not a role, so while sign-in is enforced it
    grants nothing. With enforcement off there is no identity provider to ask,
    so the old Django-staff shortcut stands for local development.
    """

    if user is None or not user.is_authenticated:
        return False
    if ticket.requester_id == user.pk:
        return True

    if not settings.ISMP_AUTH_ENFORCED and user.is_staff:
        return True

    role = role_for(user)
    if role == ROLE_ADMINISTRATOR:
        return True
    if role == ROLE_OFFICER and ticket.assigned_to_id == user.pk:
        return True

    scope = get_queue_scope(user)
    if scope is None:
        return False
    _profile, filters = scope
    return all(
        getattr(ticket, field, None) == value
        for field, value in filters.items()
    )


def attachment_ticket_and_kind(attachment):
    if isinstance(attachment, IncidentAttachment):
        return KIND_INCIDENT, attachment.incident
    return KIND_SERVICE, attachment.ticket


def _attachment_data(request, attachment):
    kind, ticket = attachment_ticket_and_kind(attachment)
    ticket_number = (
        ticket.ticket_number if kind == KIND_INCIDENT else ticket.ticketNumber
    )
    return {
        "id": attachment.pk,
        "original_name": attachment.original_name,
        "content_type": attachment.content_type,
        "size": attachment.size,
        "created_at": attachment.created_at,
        "download_link_url": request.build_absolute_uri(
            reverse(
                "ticket-attachment-download-link",
                args=[ticket_number, attachment.pk],
            )
        ),
    }


INLINE_PREVIEW_TYPES = {
    "image/jpeg", "image/png", "image/gif", "image/webp", "application/pdf",
}
def _download_response(attachment, inline=False):
    can_inline = inline and attachment.content_type in INLINE_PREVIEW_TYPES
    response = FileResponse(
        attachment.file.open("rb"),
        as_attachment=not can_inline,
        filename=attachment.original_name,
        content_type=(
            attachment.content_type if can_inline else "application/octet-stream"
        ),
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response

def _store_files(kind, ticket, attachment_model, foreign_key, user, files):
    stored_files = []
    created_attachments = []
    try:
        with transaction.atomic():
            locked_ticket = (
                type(ticket).objects.select_for_update()
                .filter(pk=ticket.pk, deleted_at__isnull=True)
                .first()
            )
            if locked_ticket is None:
                return None, [], Response(
                    {"detail": "Ticket not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if not user_can_access_ticket(user, locked_ticket):
                return None, [], Response(
                    {"detail": "Ticket not found."},
                    status=status.HTTP_404_NOT_FOUND,
                )

            existing_count = attachment_model.objects.filter(
                **{f"{foreign_key}_id": locked_ticket.pk}
            ).count()
            try:
                validate_attachment_count(files, existing_count=existing_count)
            except ValidationError as error:
                return None, [], Response(
                    {"attachments": error.messages},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            for uploaded_file in files:
                original_name = (
                    uploaded_file.name.replace("\\", "/").rsplit("/", 1)[-1]
                )[:255]
                attachment = attachment_model(
                    **{foreign_key: locked_ticket},
                    original_name=original_name,
                    content_type=uploaded_file.content_type or "",
                    size=uploaded_file.size,
                )
                attachment.file.save(
                    uploaded_file.name,
                    uploaded_file,
                    save=False,
                )
                stored_files.append(
                    (attachment.file.storage, attachment.file.name)
                )
                attachment.save()
                created_attachments.append(attachment)
            return locked_ticket, created_attachments, None
    except Exception:
        for storage, name in stored_files:
            try:
                storage.delete(name)
            except Exception:
                logger.exception(
                    "Failed to remove orphaned %s attachment %s",
                    kind,
                    name,
                )
        raise


class TicketAttachmentListUploadView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        tags=["Tickets"],
        summary="List attachments on a ticket",
        responses={200: OpenApiTypes.OBJECT, 404: OpenApiResponse()},
    )
    def get(self, request, ticket_number):
        found = find_ticket(ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        _kind, ticket, attachment_model, foreign_key = found
        if not user_can_access_ticket(request.user, ticket):
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        attachments = attachment_model.objects.filter(
            **{f"{foreign_key}_id": ticket.pk}
        ).order_by("created_at", "pk")
        return Response(
            {
                "ticket_number": ticket_number,
                "attachments": [
                    _attachment_data(request, item) for item in attachments
                ],
            }
        )

    @extend_schema(
        tags=["Tickets"],
        summary="Upload attachments to an existing ticket",
        request={"multipart/form-data": {"type": "object"}},
        responses={
            201: OpenApiTypes.OBJECT,
            400: OpenApiTypes.OBJECT,
            404: OpenApiResponse(),
        },
    )
    def post(self, request, ticket_number):
        found = find_ticket(ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket, attachment_model, foreign_key = found
        if not user_can_access_ticket(request.user, ticket):
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        files = request.FILES.getlist("attachments")
        if not files:
            return Response(
                {"attachments": ["Upload at least one file."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            validate_total_attachment_size(files)
            for uploaded_file in files:
                validate_file(uploaded_file)
        except ValidationError as error:
            return Response(
                {"attachments": error.messages},
                status=status.HTTP_400_BAD_REQUEST,
            )

        _locked_ticket, attachments, error_response = _store_files(
            kind,
            ticket,
            attachment_model,
            foreign_key,
            request.user,
            files,
        )
        if error_response is not None:
            return error_response
        return Response(
            {
                "ticket_number": ticket_number,
                "attachments": [
                    _attachment_data(request, item)
                    for item in attachments
                ],
            },
            status=status.HTTP_201_CREATED,
        )


class TicketAttachmentDownloadLinkView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Tickets"],
        summary="Create a short-lived attachment download link",
        responses={200: OpenApiTypes.OBJECT, 404: OpenApiResponse()},
    )
    def get(self, request, ticket_number, attachment_id):
        found = find_ticket(ticket_number)
        if found is None:
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        kind, ticket, attachment_model, foreign_key = found
        if not user_can_access_ticket(request.user, ticket):
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        attachment = get_object_or_404(
            attachment_model,
            pk=attachment_id,
            **{f"{foreign_key}_id": ticket.pk},
        )
        token = signing.dumps(
            {
                "kind": kind,
                "ticket_id": ticket.pk,
                "attachment_id": attachment.pk,
                "user_id": request.user.pk,
            },
            salt=DOWNLOAD_LINK_SALT,
            compress=True,
        )
        download_url = request.build_absolute_uri(
            reverse("ticket-attachment-download", args=[token])
        )
        response = Response(
            {
                "url": download_url,
                "expires_in_seconds": DOWNLOAD_LINK_MAX_AGE,
            }
        )
        response["Cache-Control"] = "private, no-store"
        return response


class TicketAttachmentDownloadView(APIView):
    permission_classes = [IsAuthenticated]

    @extend_schema(
        tags=["Tickets"],
        summary="Download an attachment with a short-lived link",
        responses={200: OpenApiTypes.BINARY, 403: OpenApiResponse()},
    )
    def get(self, request, token):
        try:
            payload = signing.loads(
                token,
                salt=DOWNLOAD_LINK_SALT,
                max_age=DOWNLOAD_LINK_MAX_AGE,
            )
        except signing.SignatureExpired:
            return Response(
                {"detail": "The download link has expired."},
                status=status.HTTP_410_GONE,
            )
        except signing.BadSignature:
            return Response(
                {"detail": "Invalid download link."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if payload.get("user_id") != request.user.pk:
            return Response(
                {"detail": "Invalid download link."},
                status=status.HTTP_404_NOT_FOUND,
            )
        if payload.get("kind") == KIND_INCIDENT:
            attachment = get_object_or_404(
                IncidentAttachment,
                pk=payload.get("attachment_id"),
                incident_id=payload.get("ticket_id"),
                incident__deleted_at__isnull=True,
            )
        elif payload.get("kind") == KIND_SERVICE:
            attachment = get_object_or_404(
                ServiceRequestAttachment,
                pk=payload.get("attachment_id"),
                ticket_id=payload.get("ticket_id"),
                ticket__ticket_type="SERVICE",
                ticket__deleted_at__isnull=True,
            )
        else:
            return Response(
                {"detail": "Invalid download link."},
                status=status.HTTP_404_NOT_FOUND,
            )

        _kind, ticket = attachment_ticket_and_kind(attachment)
        if not user_can_access_ticket(request.user, ticket):
            return Response(
                {"detail": "Ticket not found."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return _download_response(
            attachment, inline=request.query_params.get("inline") == "1"
        )

def download_attachment_for_current_user(request, attachment):
    """Serve legacy admin download routes after checking current access."""

    _kind, ticket = attachment_ticket_and_kind(attachment)
    if not user_can_access_ticket(request.user, ticket):
        return Response(
            {"detail": "Ticket not found."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return _download_response(attachment)
