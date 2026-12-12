"""Root cause analysis (RCA) API (DH-03).

An RCA records the root cause, impact and corrective actions for a major
incident. This module holds the list, create, read and edit endpoints.
Submit, sign-off and return-for-revision are added in later steps.

Who can do what:
* Anyone with campus queue access can read RCAs for incidents inside their
  queue scope (own campus and department, own department, or everything).
* Department Supervisors, Department Heads and Administrators can create
  and edit RCAs.
* An RCA can only be edited while it is a DRAFT or has been RETURNED. Once
  it is submitted or signed off it is locked against edits.
"""

from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp import access
from ismp.oidc_auth import ISMPBearerRequired
from ismp.campus_queue import (
    ROLE_ADMINISTRATOR,
    ROLE_DEPARTMENT_HEAD,
    ROLE_SUPERVISOR,
    get_queue_scope,
    role_for,
)
from ismp.models import Incident, RootCauseAnalysis

RCA_AUTHOR_ROLES = {ROLE_SUPERVISOR, ROLE_DEPARTMENT_HEAD, ROLE_ADMINISTRATOR}
EDITABLE_STATUSES = {
    RootCauseAnalysis.STATUS_DRAFT,
    RootCauseAnalysis.STATUS_RETURNED,
}


class CanViewRcas(BasePermission):
    message = "You do not have access to root cause analyses."

    def has_permission(self, request, view):
        return get_queue_scope(request.user) is not None


def _require_author(profile):
    if role_for(profile.user) not in RCA_AUTHOR_ROLES:
        raise PermissionDenied("Your role cannot write root cause analyses.")


def _scoped_incidents(scope):
    return Incident.objects.filter(deleted_at__isnull=True, **scope)


def _scoped_rcas(scope):
    return RootCauseAnalysis.objects.select_related(
        "incident", "created_by", "reviewed_by"
    ).filter(
        incident__deleted_at__isnull=True,
        **{f"incident__{key}": value for key, value in scope.items()},
    )


def _locked_response(rca):
    if rca.is_locked:
        detail = "This RCA has been signed off and is locked."
    else:
        detail = "This RCA is awaiting review and cannot be edited."
    return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)


class RootCauseAnalysisSerializer(serializers.ModelSerializer):
    ticket_number = serializers.SlugRelatedField(
        source="incident",
        slug_field="ticket_number",
        queryset=Incident.objects.filter(deleted_at__isnull=True),
    )
    incident_title = serializers.CharField(
        source="incident.title", read_only=True
    )
    is_locked = serializers.BooleanField(read_only=True)
    created_by_username = serializers.CharField(
        source="created_by.username", read_only=True, allow_null=True
    )
    reviewed_by_username = serializers.CharField(
        source="reviewed_by.username", read_only=True, allow_null=True
    )

    class Meta:
        model = RootCauseAnalysis
        fields = [
            "id",
            "ticket_number",
            "incident_title",
            "root_cause",
            "impact",
            "corrective_actions",
            "status",
            "is_locked",
            "created_by_username",
            "submitted_at",
            "reviewed_by_username",
            "reviewed_at",
            "review_comment",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "id",
            "status",
            "submitted_at",
            "reviewed_at",
            "review_comment",
            "created_at",
            "updated_at",
        ]

    def validate(self, attrs):
        incident = attrs.get("incident")

        if self.instance is None:
            if RootCauseAnalysis.objects.filter(incident=incident).exists():
                raise serializers.ValidationError(
                    {
                        "ticket_number": (
                            "This ticket already has a root cause analysis."
                        )
                    }
                )
        elif incident is not None and incident != self.instance.incident:
            raise serializers.ValidationError(
                {"ticket_number": "The ticket of an RCA cannot be changed."}
            )

        return attrs


class RcaListCreateView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewRcas]

    @extend_schema(
        tags=["RCAs"],
        summary="List root cause analyses",
        description=(
            "RCAs for incidents inside the signed-in user's queue scope, "
            "newest first."
        ),
        responses={
            200: RootCauseAnalysisSerializer(many=True),
            403: OpenApiResponse(description="No access to RCAs."),
        },
    )
    def get(self, request):
        _, scope = get_queue_scope(request.user)
        rcas = _scoped_rcas(scope).order_by("-created_at")
        return Response(RootCauseAnalysisSerializer(rcas, many=True).data)

    @extend_schema(
        tags=["RCAs"],
        summary="Create a root cause analysis for an incident",
        request=RootCauseAnalysisSerializer,
        responses={
            201: RootCauseAnalysisSerializer,
            400: OpenApiResponse(
                description=(
                    "Unknown ticket, or the ticket already has an RCA."
                )
            ),
            403: OpenApiResponse(description="Role cannot write RCAs."),
        },
    )
    def post(self, request):
        profile, scope = get_queue_scope(request.user)
        _require_author(profile)

        serializer = RootCauseAnalysisSerializer(data=request.data)
        # Only incidents inside the user's scope can be linked.
        serializer.fields["ticket_number"].queryset = _scoped_incidents(scope)
        serializer.is_valid(raise_exception=True)

        try:
            with transaction.atomic():
                serializer.save(created_by=request.user)
        except IntegrityError:
            return Response(
                {
                    "ticket_number": [
                        "This ticket already has a root cause analysis."
                    ]
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(serializer.data, status=status.HTTP_201_CREATED)


class RcaDetailView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewRcas]

    @extend_schema(
        tags=["RCAs"],
        summary="Read a root cause analysis",
        responses={
            200: RootCauseAnalysisSerializer,
            404: OpenApiResponse(description="Not found, or out of scope."),
        },
    )
    def get(self, request, pk):
        _, scope = get_queue_scope(request.user)
        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)
        return Response(RootCauseAnalysisSerializer(rca).data)

    @extend_schema(
        tags=["RCAs"],
        summary="Edit a draft or returned root cause analysis",
        request=RootCauseAnalysisSerializer,
        responses={
            200: RootCauseAnalysisSerializer,
            403: OpenApiResponse(description="Role cannot write RCAs."),
            404: OpenApiResponse(description="Not found, or out of scope."),
            409: OpenApiResponse(
                description="The RCA is submitted or signed off (locked)."
            ),
        },
    )
    def patch(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)
        _require_author(profile)

        if rca.status not in EDITABLE_STATUSES:
            return _locked_response(rca)

        serializer = RootCauseAnalysisSerializer(
            rca, data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


SUBMIT_REQUIRED_FIELDS = ("root_cause", "impact", "corrective_actions")


def _already_response(rca):
    if rca.is_locked:
        detail = "This RCA has been signed off."
    else:
        detail = "This RCA has already been submitted for review."
    return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)


class RcaSubmitView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewRcas]

    @extend_schema(
        tags=["RCAs"],
        summary="Submit a root cause analysis for review",
        description=(
            "Moves a draft or returned RCA to SUBMITTED so an Administrator "
            "can review it. Root cause, impact and corrective actions must "
            "all be filled in. Any earlier review decision is cleared."
        ),
        request=None,
        responses={
            200: RootCauseAnalysisSerializer,
            400: OpenApiResponse(description="A required field is empty."),
            403: OpenApiResponse(description="Role cannot write RCAs."),
            404: OpenApiResponse(description="Not found, or out of scope."),
            409: OpenApiResponse(
                description="Already submitted or signed off."
            ),
        },
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)
        _require_author(profile)

        with transaction.atomic():
            locked = RootCauseAnalysis.objects.select_for_update().get(
                pk=rca.pk
            )

            if locked.status not in EDITABLE_STATUSES:
                return _already_response(locked)

            missing = {
                field: ["This field is required before submitting."]
                for field in SUBMIT_REQUIRED_FIELDS
                if not getattr(locked, field).strip()
            }
            if missing:
                return Response(missing, status=status.HTTP_400_BAD_REQUEST)

            locked.status = RootCauseAnalysis.STATUS_SUBMITTED
            locked.submitted_at = timezone.now()
            locked.reviewed_by = None
            locked.reviewed_at = None
            locked.review_comment = ""
            locked.save()

        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)
        return Response(RootCauseAnalysisSerializer(rca).data)


def _require_administrator(profile):
    if access.placements_enabled():
        from ismp.permissions import administrator_placements

        if administrator_placements(profile.user):
            return
        raise PermissionDenied("Only an Administrator can do this.")
    if profile.role != ROLE_ADMINISTRATOR:
        raise PermissionDenied("Only an Administrator can do this.")


class RcaSignOffSerializer(serializers.Serializer):
    comment = serializers.CharField(
        required=False, allow_blank=True, max_length=2000
    )


def _not_reviewable_response(rca):
    if rca.is_locked:
        detail = "This RCA has already been signed off."
    else:
        detail = "Only a submitted RCA can be reviewed."
    return Response({"detail": detail}, status=status.HTTP_409_CONFLICT)


class RcaSignOffView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewRcas]

    @extend_schema(
        tags=["RCAs"],
        summary="Sign off a submitted root cause analysis",
        description=(
            "Administrator only. Marks a SUBMITTED RCA as SIGNED_OFF and "
            "locks it: a signed-off RCA can no longer be edited, "
            "resubmitted or returned. An optional comment is stored with "
            "the decision."
        ),
        request=RcaSignOffSerializer,
        responses={
            200: RootCauseAnalysisSerializer,
            400: OpenApiResponse(description="Invalid comment."),
            403: OpenApiResponse(
                description="Only an Administrator can sign off."
            ),
            404: OpenApiResponse(description="Not found."),
            409: OpenApiResponse(
                description="Not submitted, or already signed off."
            ),
        },
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        _require_administrator(profile)
        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)

        body = RcaSignOffSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        with transaction.atomic():
            locked = RootCauseAnalysis.objects.select_for_update().get(
                pk=rca.pk
            )

            if locked.status != RootCauseAnalysis.STATUS_SUBMITTED:
                return _not_reviewable_response(locked)

            locked.status = RootCauseAnalysis.STATUS_SIGNED_OFF
            locked.reviewed_by = request.user
            locked.reviewed_at = timezone.now()
            locked.review_comment = body.validated_data.get("comment", "")
            locked.save()

        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)
        return Response(RootCauseAnalysisSerializer(rca).data)


class RcaReturnSerializer(serializers.Serializer):
    comment = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        max_length=2000,
        error_messages={
            "blank": "Say what needs to be revised.",
            "required": "Say what needs to be revised.",
        },
    )


class RcaReturnView(APIView):
    permission_classes = [ISMPBearerRequired, CanViewRcas]

    @extend_schema(
        tags=["RCAs"],
        summary="Return a submitted root cause analysis for revision",
        description=(
            "Administrator only. Sends a SUBMITTED RCA back to its author "
            "as RETURNED, with a required comment saying what to revise. "
            "The RCA becomes editable again and can be resubmitted. A "
            "signed-off RCA is locked and cannot be returned."
        ),
        request=RcaReturnSerializer,
        responses={
            200: RootCauseAnalysisSerializer,
            400: OpenApiResponse(description="A comment is required."),
            403: OpenApiResponse(
                description="Only an Administrator can return an RCA."
            ),
            404: OpenApiResponse(description="Not found."),
            409: OpenApiResponse(
                description="Not submitted, or already signed off."
            ),
        },
    )
    def post(self, request, pk):
        profile, scope = get_queue_scope(request.user)
        _require_administrator(profile)
        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)

        body = RcaReturnSerializer(data=request.data)
        body.is_valid(raise_exception=True)

        with transaction.atomic():
            locked = RootCauseAnalysis.objects.select_for_update().get(
                pk=rca.pk
            )

            if locked.status != RootCauseAnalysis.STATUS_SUBMITTED:
                return _not_reviewable_response(locked)

            locked.status = RootCauseAnalysis.STATUS_RETURNED
            locked.reviewed_by = request.user
            locked.reviewed_at = timezone.now()
            locked.review_comment = body.validated_data["comment"]
            locked.save()

        rca = get_object_or_404(_scoped_rcas(scope), pk=pk)
        return Response(RootCauseAnalysisSerializer(rca).data)
