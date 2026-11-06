"""Authenticated attachment management for Incidents and Service Requests."""

import logging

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
    UserProfile,
)
from ismp.oidc_auth import ISMPBearerRequired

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
    """Allow only the requester, current assigned officer, or an admin."""

    if user.is_staff:
        return True
    if ticket.requester_id == user.pk:
        return True
    return (
        ticket.assigned_to_id == user.pk
        and UserProfile.objects.filter(
            user=user,
            role="Campus Action Officer",
        ).exists()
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
        "form_field_key": getattr(attachment, "form_field_key", ""),
        "created_at": attachment.created_at,
        "download_link_url": request.build_absolute_uri(
            reverse(
                "ticket-attachment-download-link",
                args=[ticket_number, attachment.pk],
            )
        ),
    }


def _download_response(attachment):
    response = FileResponse(
        attachment.file.open("rb"),
        as_attachment=True,
        filename=attachment.original_name,
        content_type="application/octet-stream",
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
    permission_classes = [ISMPBearerRequired, IsAuthenticated]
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

        locked_ticket, attachments, error_response = _store_files(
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
    permission_classes = [ISMPBearerRequired, IsAuthenticated]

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
    permission_classes = [ISMPBearerRequired, IsAuthenticated]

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
        return _download_response(attachment)


def download_attachment_for_current_user(request, attachment):
    """Serve legacy admin download routes after checking current access."""

    _kind, ticket = attachment_ticket_and_kind(attachment)
    if not user_can_access_ticket(request.user, ticket):
        return Response(
            {"detail": "Ticket not found."},
            status=status.HTTP_404_NOT_FOUND,
        )
    return _download_response(attachment)
