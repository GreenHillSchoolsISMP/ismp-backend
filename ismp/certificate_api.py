"""Endpoints for Service Completion Certificates.

Two groups:

* The staff endpoints under ``/api/v1/certificates/``: list, read, edit the
  work-done rows, sign as the officer, review and sign or return as the
  supervisor, switch the public link off, and read a stored signature image.
  Who may do what is decided in ismp/certificates.py.
* The two public endpoints under ``/api/v1/public/certificates/<token>/``.
  They need no sign-in and no session, and answer exactly the same 404 for an
  unknown, disabled or unapproved token, so a stranger learns nothing from
  trying.
"""

import logging

from django.http import FileResponse, HttpResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import certificates as rules
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_OFFICER,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.certificates import CertificateRefused
from ismp.models import CertificateSignature, ServiceCertificate
from ismp.oidc_auth import ISMPBearerRequired
from ismp.throttles import PublicCertificateThrottle

logger = logging.getLogger(__name__)

LINK_NOT_AVAILABLE = "This certificate link is not available."
NO_STORE = "no-store, no-cache, must-revalidate, private, max-age=0"


def _stamp(value):
    if value is None:
        return None
    return timezone.localtime(value).isoformat()


def _refusal(error):
    return Response({"detail": error.message}, status=error.status_code)


def _not_found(detail="No such certificate."):
    return Response({"detail": detail}, status=status.HTTP_404_NOT_FOUND)


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------


SIGNATURE_ORDER = (
    CertificateSignature.ROLE_OFFICER,
    CertificateSignature.ROLE_SUPERVISOR,
    CertificateSignature.ROLE_HEAD,
)


def _signatures_in_order(certificate):
    """The signatures as they were added: officer, then supervisor, then head."""

    rank = {role: index for index, role in enumerate(SIGNATURE_ORDER)}
    return sorted(
        certificate.signatures.all(),
        key=lambda signature: rank.get(signature.role, len(rank)),
    )


def _signature_payload(signature, certificate):
    return {
        "role": signature.role,
        "label": signature.get_role_display(),
        "signer_name": signature.signed_name,
        "signed_as": signature.signer_role,
        "method": signature.method,
        "signed_at": _stamp(signature.signed_at),
        "typed_text": signature.typed_name,
        "comment": signature.comment,
        "on_behalf_of": signature.on_behalf_of,
        "has_image": bool(signature.image),
        "image_url": (
            f"/api/v1/certificates/{certificate.certificate_no}"
            f"/signatures/{signature.role}/image/"
            if signature.image
            else None
        ),
    }


def _photos(certificate):
    return list(rules.evidence_photos(certificate))


def _staff_payload(certificate, user):
    photos = _photos(certificate)
    altered = rules.is_altered(certificate)
    return {
        "certificate_no": certificate.certificate_no,
        "status": certificate.status,
        "status_display": certificate.get_status_display(),
        "is_approved": certificate.is_approved,
        "request_number": certificate.request_number,
        "service_request_id": certificate.service_request_id,
        "is_altered": altered,
        "altered_notice": (
            "This certificate has been altered." if altered else ""
        ),
        "reopened_after_approval": certificate.reopened_after_approval,
        "reopened_at": _stamp(certificate.reopened_at),
        "service_details": {
            "department": certificate.department_name,
            "campus": certificate.campus_name,
            "location": certificate.location,
            "nature_of_work": certificate.nature_of_work,
            "requested_by": certificate.requested_by,
            "requested_on": _stamp(certificate.requested_on),
            "work_started_at": _stamp(certificate.work_started_at),
            "work_completed_at": _stamp(certificate.work_completed_at),
        },
        "work_done": [
            {
                "description": str(row.get("description", "")),
                "quantity": str(row.get("quantity", "")),
            }
            for row in (certificate.work_done or [])
            if isinstance(row, dict)
        ],
        "evidence_photo_count": len(photos),
        "supervisor_review": {
            "result": certificate.review_result,
            "comment": certificate.review_comment,
        },
        "signatures": [
            _signature_payload(signature, certificate)
            for signature in _signatures_in_order(certificate)
        ],
        "awaiting_step": rules.review_step(certificate),
        "officer": {
            "id": certificate.officer_id,
            "name": rules.person_name(certificate.officer),
        },
        "approved_at": _stamp(certificate.approved_at),
        "created_at": _stamp(certificate.created_at),
        "updated_at": _stamp(certificate.updated_at),
        "content_hash": certificate.content_hash,
        "public_enabled": certificate.public_enabled,
        "public_url": rules.public_link(certificate),
        "photos_url": rules.photos_link(certificate),
        "can": {
            "edit_work_done": rules.can_edit_work_done(user, certificate),
            "sign_as_officer": rules.can_sign_as_officer(user, certificate),
            "sign_as_supervisor": rules.can_sign_as_supervisor(user, certificate),
            "sign_as_head": rules.can_sign_as_head(user, certificate),
            "return_for_changes": rules.can_return_for_changes(user, certificate),
            "change_public_enabled": rules.can_change_public_enabled(user),
        },
    }


def _public_payload(certificate):
    photos = _photos(certificate)
    return {
        "certificate_no": certificate.certificate_no,
        "request_number": certificate.request_number,
        "status": certificate.status,
        "service_details": {
            "department": certificate.department_name,
            "campus": certificate.campus_name,
            "location": certificate.location,
            "nature_of_work": certificate.nature_of_work,
            "requested_by": certificate.requested_by,
            "requested_on": _stamp(certificate.requested_on),
            "work_started_at": _stamp(certificate.work_started_at),
            "work_completed_at": _stamp(certificate.work_completed_at),
        },
        "work_done": [
            {
                "description": str(row.get("description", "")),
                "quantity": str(row.get("quantity", "")),
            }
            for row in (certificate.work_done or [])
            if isinstance(row, dict)
        ],
        "supervisor_review": {
            "result": certificate.review_result,
            "comment": certificate.review_comment,
        },
        "signatures": [
            {
                "role": signature.role,
                "label": signature.get_role_display(),
                "signer_name": signature.signed_name,
                "signed_as": signature.signer_role,
                "method": signature.method,
                "signed_at": _stamp(signature.signed_at),
                "typed_text": signature.typed_name,
                "comment": signature.comment,
                "on_behalf_of": signature.on_behalf_of,
                "has_image": bool(signature.image),
                "image_url": (
                    f"/api/v1/public/certificates/{certificate.public_token}"
                    f"/signatures/{signature.role}/image/"
                    if signature.image
                    else None
                ),
            }
            for signature in _signatures_in_order(certificate)
        ],
        "approved_at": _stamp(certificate.approved_at),
        "photo_count": len(photos),
        "photos_url": (
            f"/api/v1/public/certificates/{certificate.public_token}/photos/"
            if photos
            else None
        ),
        "is_altered": rules.is_altered(certificate),
    }


# ---------------------------------------------------------------------------
# Staff: which certificates a person sees
# ---------------------------------------------------------------------------


def _visible_certificates(user):
    """The certificates this person keeps a copy of.

    An Action Officer sees the ones they did; a Supervisor or Head sees those
    of their department; an Administrator sees everything.
    """

    role = role_for(user)
    queryset = ServiceCertificate.objects.select_related(
        "service_request", "officer"
    ).prefetch_related("signatures")

    if role == ROLE_ADMINISTRATOR:
        return queryset
    if role in {ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD}:
        scope = get_queue_scope(user)
        if scope is None:
            return queryset.none()
        _profile, filters = scope
        return queryset.filter(
            **{f"service_request__{key}": value for key, value in filters.items()}
        )
    if role == ROLE_OFFICER:
        return queryset.filter(officer=user)
    return None


def _my_waiting_statuses(user):
    """The statuses that mean "the certificate is waiting for me"."""

    role = role_for(user)
    if role == ROLE_SUPERVISOR:
        return [ServiceCertificate.STATUS_AWAITING_SUPERVISOR]
    if role == ROLE_DEPARTMENT_HEAD:
        return [ServiceCertificate.STATUS_AWAITING_HEAD]
    if role == ROLE_ADMINISTRATOR:
        return [
            ServiceCertificate.STATUS_AWAITING_SUPERVISOR,
            ServiceCertificate.STATUS_AWAITING_HEAD,
        ]
    return [
        ServiceCertificate.STATUS_AWAITING_OFFICER,
        ServiceCertificate.STATUS_RETURNED_FOR_CHANGES,
    ]


def _awaiting_count(user, queryset):
    return queryset.filter(status__in=_my_waiting_statuses(user)).count()


class CertificateListView(APIView):
    permission_classes = [ISMPBearerRequired]

    @extend_schema(
        tags=["Certificates"],
        summary="List the completion certificates you keep a copy of",
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not an officer, supervisor or administrator."),
        },
    )
    def get(self, request):
        queryset = _visible_certificates(request.user)
        if queryset is None:
            return Response(
                {"detail": "You do not keep completion certificates."},
                status=status.HTTP_403_FORBIDDEN,
            )

        status_param = (request.query_params.get("status") or "").strip()
        if status_param:
            allowed = {value for value, _ in ServiceCertificate.STATUS_CHOICES}
            if status_param not in allowed:
                return Response(
                    {"detail": "Unknown certificate status."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(status=status_param)

        ticket = (request.query_params.get("ticket") or "").strip()
        if ticket:
            queryset = queryset.filter(request_number=ticket)

        campus = (request.query_params.get("campus") or "").strip()
        if campus:
            if campus.isdigit():
                queryset = queryset.filter(service_request__campus_id=int(campus))
            else:
                queryset = queryset.filter(campus_name__iexact=campus)

        for param, lookup in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
            raw = (request.query_params.get(param) or "").strip()
            if not raw:
                continue
            value = parse_date(raw)
            if value is None:
                return Response(
                    {"detail": f"'{param}' must be a date (YYYY-MM-DD)."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            queryset = queryset.filter(**{lookup: value})

        if (request.query_params.get("awaiting") or "").lower() in {"1", "true", "yes"}:
            queryset = queryset.filter(status__in=_my_waiting_statuses(request.user))

        return Response(
            {
                "count": queryset.count(),
                "awaiting_my_signature": _awaiting_count(
                    request.user, _visible_certificates(request.user)
                ),
                "results": [
                    {
                        "certificate_no": certificate.certificate_no,
                        "status": certificate.status,
                        "status_display": certificate.get_status_display(),
                        "request_number": certificate.request_number,
                        "nature_of_work": certificate.nature_of_work,
                        "department": certificate.department_name,
                        "campus": certificate.campus_name,
                        "officer_name": rules.person_name(certificate.officer),
                        "work_completed_at": _stamp(certificate.work_completed_at),
                        "approved_at": _stamp(certificate.approved_at),
                        "created_at": _stamp(certificate.created_at),
                        "is_approved": certificate.is_approved,
                        "reopened_after_approval": certificate.reopened_after_approval,
                        "is_altered": rules.is_altered(certificate),
                    }
                    for certificate in queryset
                ],
            }
        )


def _certificate_or_404(certificate_no, user):
    certificate = (
        ServiceCertificate.objects.select_related("service_request", "officer")
        .prefetch_related("signatures")
        .filter(certificate_no=certificate_no)
        .first()
    )
    if certificate is None or not rules.can_view(user, certificate):
        return None
    return certificate


class CertificateDetailView(APIView):
    permission_classes = [ISMPBearerRequired]

    @extend_schema(
        tags=["Certificates"],
        summary="Read one completion certificate",
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="No copy of this certificate."),
            404: OpenApiResponse(description="No such certificate."),
        },
    )
    def get(self, request, certificate_no):
        certificate = _certificate_or_404(certificate_no, request.user)
        if certificate is None:
            return _not_found()
        rules.check_not_altered(certificate, request)
        return Response(_staff_payload(certificate, request.user))


class CertificateWorkDoneView(APIView):
    permission_classes = [ISMPBearerRequired]
    parser_classes = [JSONParser]

    @extend_schema(
        tags=["Certificates"],
        summary="Edit the work-done rows, before signing",
        request=OpenApiTypes.OBJECT,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="No usable rows."),
            403: OpenApiResponse(description="Not yours, or already signed."),
            404: OpenApiResponse(description="No such certificate."),
        },
    )
    def patch(self, request, certificate_no):
        certificate = _certificate_or_404(certificate_no, request.user)
        if certificate is None:
            return _not_found()
        try:
            rules.edit_work_done(
                certificate, request.user, request.data.get("work_done")
            )
        except CertificateRefused as error:
            return _refusal(error)
        certificate.refresh_from_db()
        return Response(_staff_payload(certificate, request.user))


class CertificateSignView(APIView):
    permission_classes = [ISMPBearerRequired]
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    @extend_schema(
        tags=["Certificates"],
        summary="Sign: as the Action Officer, or as the Supervisor/Head",
        request=OpenApiTypes.OBJECT,
        responses={
            200: OpenApiTypes.OBJECT,
            400: OpenApiResponse(description="Signature details are missing or wrong."),
            403: OpenApiResponse(description="This certificate is not yours to sign."),
            404: OpenApiResponse(description="No such certificate."),
            409: OpenApiResponse(description="The certificate is at another stage."),
        },
    )
    def post(self, request, certificate_no):
        certificate = _certificate_or_404(certificate_no, request.user)
        if certificate is None:
            return _not_found()

        if str(request.data.get("confirm", "")).lower() not in {"1", "true", "yes"}:
            return Response(
                {"detail": "Tick the box to confirm the work above before signing."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        method = (request.data.get("method") or "").strip()
        if method not in dict(CertificateSignature.METHOD_CHOICES):
            return Response(
                {"detail": "Choose how you want to sign: drawn, typed or uploaded."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        typed_name = (request.data.get("typed_name") or "").strip()[:150]
        upload = request.FILES.get("image")

        if method == CertificateSignature.METHOD_TYPED and not typed_name:
            return Response(
                {"detail": "Type the name to sign with."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if method != CertificateSignature.METHOD_TYPED and upload is None:
            return Response(
                {"detail": "A signature image is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        image = None
        if upload is not None:
            try:
                rules.scan_signature(upload)
                image = rules.prepare_signature_image(upload)
            except CertificateRefused as error:
                return _refusal(error)

        comment = (request.data.get("comment") or "").strip()
        satisfactory = str(
            request.data.get("satisfactory", "true")
        ).lower() not in {"0", "false", "no"}
        action = (request.data.get("action") or "").strip().lower()
        if action == "return":
            satisfactory = False

        try:
            if rules.can_sign_as_officer(request.user, certificate):
                rules.sign_as_officer(
                    certificate,
                    request.user,
                    method,
                    typed_name=typed_name,
                    image=image,
                    comment=comment,
                    request=request,
                )
            elif rules.can_sign_as_supervisor(request.user, certificate):
                rules.sign_as_supervisor(
                    certificate,
                    request.user,
                    method,
                    typed_name=typed_name,
                    image=image,
                    comment=comment,
                    satisfactory=satisfactory,
                    request=request,
                )
            elif rules.can_sign_as_head(request.user, certificate):
                rules.sign_as_head(
                    certificate,
                    request.user,
                    method,
                    typed_name=typed_name,
                    image=image,
                    comment=comment,
                    satisfactory=satisfactory,
                    request=request,
                )
            else:
                raise CertificateRefused(
                    "You cannot sign this certificate at this stage.",
                    status_code=403,
                )
        except CertificateRefused as error:
            return _refusal(error)

        certificate.refresh_from_db()
        return Response(_staff_payload(certificate, request.user))


class CertificatePdfView(APIView):
    permission_classes = [ISMPBearerRequired]

    @extend_schema(
        tags=["Certificates"],
        summary="Download an issued certificate as a PDF",
        responses={
            200: OpenApiTypes.BINARY,
            403: OpenApiResponse(description="No copy of this certificate."),
            404: OpenApiResponse(description="No such certificate."),
            409: OpenApiResponse(description="The certificate is not issued yet."),
        },
    )
    def get(self, request, certificate_no):
        certificate = _certificate_or_404(certificate_no, request.user)
        if certificate is None:
            return _not_found()
        if not certificate.is_approved:
            return Response(
                {
                    "detail": (
                        "The certificate can be downloaded once the Head of "
                        "Department has signed it."
                    )
                },
                status=status.HTTP_409_CONFLICT,
            )

        from ismp.certificate_pdf import build_certificate_pdf

        response = HttpResponse(
            build_certificate_pdf(certificate),
            content_type="application/pdf",
        )
        response["Content-Disposition"] = (
            f'attachment; filename="{certificate.certificate_no}.pdf"'
        )
        response["Cache-Control"] = NO_STORE
        return response


class CertificatePublicToggleView(APIView):
    permission_classes = [ISMPBearerRequired]
    parser_classes = [JSONParser]

    @extend_schema(
        tags=["Certificates"],
        summary="Switch a certificate's public link on or off (Administrator)",
        request=OpenApiTypes.OBJECT,
        responses={
            200: OpenApiTypes.OBJECT,
            403: OpenApiResponse(description="Not an Administrator."),
            404: OpenApiResponse(description="No such certificate."),
        },
    )
    def patch(self, request, certificate_no):
        certificate = _certificate_or_404(certificate_no, request.user)
        if certificate is None:
            return _not_found()
        if "public_enabled" not in request.data:
            return Response(
                {"detail": "Send public_enabled as true or false."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            rules.set_public_enabled(
                certificate,
                request.user,
                str(request.data.get("public_enabled")).lower()
                in {"1", "true", "yes"},
            )
        except CertificateRefused as error:
            return _refusal(error)
        certificate.refresh_from_db()
        return Response(_staff_payload(certificate, request.user))


def _signature_image_response(signature, inline_name):
    response = FileResponse(
        signature.image.open("rb"),
        as_attachment=False,
        filename=inline_name,
        content_type="image/png",
    )
    response["X-Content-Type-Options"] = "nosniff"
    response["Cache-Control"] = "private, no-store"
    return response


def _signature_for(certificate, role):
    return certificate.signatures.filter(role=role).first()


class CertificateSignatureImageView(APIView):
    permission_classes = [ISMPBearerRequired]

    @extend_schema(
        tags=["Certificates"],
        summary="Read a stored signature image (staff only)",
        responses={
            200: OpenApiTypes.BINARY,
            403: OpenApiResponse(description="No copy of this certificate."),
            404: OpenApiResponse(description="No such signature."),
        },
    )
    def get(self, request, certificate_no, role):
        certificate = _certificate_or_404(certificate_no, request.user)
        if certificate is None:
            return _not_found()
        signature = _signature_for(certificate, role)
        if signature is None or not signature.image:
            return _not_found("No such signature.")
        return _signature_image_response(
            signature, f"{certificate.certificate_no}-{role}.png"
        )


# ---------------------------------------------------------------------------
# Public
# ---------------------------------------------------------------------------


class PublicCertificateViewMixin:
    """The four rules every public certificate answer follows.

    No sign-in, no session, no CSRF, and one identical answer for every token
    we will not show: unknown, switched off, or not approved.
    """

    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [PublicCertificateThrottle]

    def finalize_response(self, request, response, *args, **kwargs):
        response = super().finalize_response(request, response, *args, **kwargs)
        response["Cache-Control"] = NO_STORE
        response["Pragma"] = "no-cache"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response

    def not_available(self):
        return Response(
            {"detail": LINK_NOT_AVAILABLE},
            status=status.HTTP_404_NOT_FOUND,
        )

    def visible_certificate(self, token):
        certificate = rules.certificate_by_token((token or "").strip())
        if certificate is None:
            return None
        if not certificate.public_enabled:
            return None
        if certificate.status != ServiceCertificate.STATUS_APPROVED:
            return None
        return certificate


class PublicCertificateView(PublicCertificateViewMixin, APIView):
    @extend_schema(
        tags=["Certificates"],
        summary="Read an approved certificate from its public link",
        auth=[],
        responses={
            200: OpenApiTypes.OBJECT,
            404: OpenApiResponse(description="Unknown, disabled or unapproved link."),
        },
    )
    def get(self, request, token):
        certificate = self.visible_certificate(token)
        if certificate is None:
            return self.not_available()
        rules.check_not_altered(certificate, request)
        return Response(_public_payload(certificate))


class PublicCertificatePhotosView(PublicCertificateViewMixin, APIView):
    @extend_schema(
        tags=["Certificates"],
        summary="List the evidence photos of an approved certificate",
        auth=[],
        responses={
            200: OpenApiTypes.OBJECT,
            404: OpenApiResponse(description="Unknown, disabled or unapproved link."),
        },
    )
    def get(self, request, token):
        certificate = self.visible_certificate(token)
        if certificate is None:
            return self.not_available()
        photos = _photos(certificate)
        return Response(
            {
                "count": len(photos),
                "photos": [
                    {
                        "index": index,
                        "name": photo.original_name,
                        "content_type": photo.content_type,
                        "url": (
                            f"/api/v1/public/certificates/{certificate.public_token}"
                            f"/photos/{index}/"
                        ),
                    }
                    for index, photo in enumerate(photos)
                ],
            }
        )


class PublicCertificatePhotoView(PublicCertificateViewMixin, APIView):
    @extend_schema(
        tags=["Certificates"],
        summary="Stream one evidence photo of an approved certificate",
        auth=[],
        responses={
            200: OpenApiTypes.BINARY,
            404: OpenApiResponse(description="Unknown, disabled or unapproved link."),
        },
    )
    def get(self, request, token, index):
        certificate = self.visible_certificate(token)
        if certificate is None:
            return self.not_available()
        photos = _photos(certificate)
        if index < 0 or index >= len(photos):
            return self.not_available()
        photo = photos[index]
        response = FileResponse(
            photo.file.open("rb"),
            as_attachment=False,
            filename=photo.original_name,
            content_type=photo.content_type,
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response


class PublicCertificateSignatureImageView(PublicCertificateViewMixin, APIView):
    @extend_schema(
        tags=["Certificates"],
        summary="Read a signature image from a certificate's public link",
        auth=[],
        responses={
            200: OpenApiTypes.BINARY,
            404: OpenApiResponse(description="Unknown, disabled or unapproved link."),
        },
    )
    def get(self, request, token, role):
        certificate = self.visible_certificate(token)
        if certificate is None:
            return self.not_available()
        signature = _signature_for(certificate, role)
        if signature is None or not signature.image:
            return self.not_available()
        return _signature_image_response(signature, f"{certificate.certificate_no}-{role}.png")
