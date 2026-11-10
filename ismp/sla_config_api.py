"""Admin API for the SLA configuration.

Endpoints (all admin only, under the same rules as the admin views in
``ismp/views.py``: an ISMP bearer token or ISMP session cookie plus the
``Administrator`` profile role):

* GET/PATCH  sla-config/                  everything in one call, time zone
* GET/PUT    sla-config/default-targets/  the four default targets
* GET/PUT    sla-config/working-hours/    the weekly hours, with breaks
* GET/POST   sla-config/holidays/         list and add holidays
* GET/PUT/PATCH/DELETE sla-config/holidays/<id>/

Changing the configuration affects tickets from that moment on. Deadlines
already stored on tickets are not recalculated.
"""

from django.db import transaction
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from rest_framework import generics, serializers
from rest_framework.authentication import SessionAuthentication
from rest_framework.response import Response
from rest_framework.views import APIView

from ismp.models import (
    SlaBreak,
    SlaConfiguration,
    SlaDefaultTarget,
    SlaHoliday,
    SlaWorkingDay,
)
from ismp.oidc_auth import (
    ConditionalGreenHillTokenAuthentication,
    ConditionalSsoSessionAuthentication,
    GreenHillTokenAuthentication,
    ISMPAdminRequired,
    ISMPBearerRequired,
)
from ismp.sla_config import day_windows

API_TAG = "SLA Targets"

PRIORITIES = ("P1", "P2", "P3", "P4")
PRIORITY_LABELS = {
    "P1": "Critical",
    "P2": "High",
    "P3": "Medium",
    "P4": "Low",
}
WEEKDAY_LABELS = dict(SlaWorkingDay.WEEKDAY_CHOICES)


# --- Reading -------------------------------------------------------------


def _hhmm(value):
    return value.strftime("%H:%M") if value is not None else None


def default_targets_payload():
    stored = dict(
        SlaDefaultTarget.objects.values_list("priority", "target_minutes")
    )
    return [
        {
            "priority": priority,
            "label": PRIORITY_LABELS[priority],
            "target_minutes": stored.get(priority),
        }
        for priority in PRIORITIES
    ]


def working_hours_payload():
    days = {
        day.weekday: day
        for day in SlaWorkingDay.objects.prefetch_related("breaks")
    }
    payload = []
    for weekday in range(7):
        day = days.get(weekday)
        working = bool(day and day.is_working_day)
        payload.append(
            {
                "weekday": weekday,
                "label": WEEKDAY_LABELS[weekday],
                "is_working_day": working,
                "start": _hhmm(day.start_time) if working else None,
                "end": _hhmm(day.end_time) if working else None,
                "breaks": [
                    {
                        "label": item.label,
                        "start": _hhmm(item.start_time),
                        "end": _hhmm(item.end_time),
                    }
                    for item in (day.breaks.all() if working else [])
                ],
            }
        )
    return payload


def holidays_payload():
    return SlaHolidaySerializer(SlaHoliday.objects.all(), many=True).data


def build_config_payload():
    return {
        "time_zone": SlaConfiguration.load().time_zone,
        "default_targets": default_targets_payload(),
        "working_hours": working_hours_payload(),
        "holidays": holidays_payload(),
    }


# --- Serializers ---------------------------------------------------------


class TimeOfDayField(serializers.TimeField):
    """A time written as HH:MM."""

    def __init__(self, **kwargs):
        kwargs.setdefault("input_formats", ["%H:%M"])
        super().__init__(**kwargs)


class SlaConfigurationSerializer(serializers.ModelSerializer):
    class Meta:
        model = SlaConfiguration
        fields = ["time_zone"]


class SlaHolidaySerializer(serializers.ModelSerializer):
    class Meta:
        model = SlaHoliday
        fields = ["id", "date", "name"]
        read_only_fields = ["id"]


class DefaultTargetsListSerializer(serializers.ListSerializer):
    def validate(self, items):
        if sorted(item["priority"] for item in items) != sorted(PRIORITIES):
            raise serializers.ValidationError(
                "Send each priority (P1, P2, P3, P4) exactly once."
            )
        return items


class DefaultTargetInputSerializer(serializers.Serializer):
    priority = serializers.ChoiceField(choices=PRIORITIES)
    target_minutes = serializers.IntegerField(
        min_value=1, max_value=525600
    )

    class Meta:
        list_serializer_class = DefaultTargetsListSerializer


class WorkingHoursListSerializer(serializers.ListSerializer):
    def validate(self, days):
        if sorted(day["weekday"] for day in days) != list(range(7)):
            raise serializers.ValidationError(
                "Send all seven weekdays, 0 (Monday) to 6 (Sunday), "
                "once each."
            )
        if not any(day["is_working_day"] for day in days):
            raise serializers.ValidationError(
                "At least one day must be a working day."
            )
        return days


class BreakInputSerializer(serializers.Serializer):
    label = serializers.CharField(
        max_length=60, required=False, allow_blank=True, default=""
    )
    start = TimeOfDayField()
    end = TimeOfDayField()

    def validate(self, attrs):
        if attrs["start"] >= attrs["end"]:
            raise serializers.ValidationError(
                {"end": ["The break must end after it starts."]}
            )
        return attrs


class WorkingDayInputSerializer(serializers.Serializer):
    weekday = serializers.IntegerField(min_value=0, max_value=6)
    is_working_day = serializers.BooleanField()
    start = TimeOfDayField(required=False, allow_null=True)
    end = TimeOfDayField(required=False, allow_null=True)
    breaks = BreakInputSerializer(many=True, required=False)

    class Meta:
        list_serializer_class = WorkingHoursListSerializer

    def validate(self, attrs):
        breaks = attrs.get("breaks", [])

        if not attrs["is_working_day"]:
            if breaks:
                raise serializers.ValidationError(
                    {"breaks": ["A day off cannot have breaks."]}
                )
            attrs.update(start=None, end=None, breaks=[])
            return attrs

        start, end = attrs.get("start"), attrs.get("end")
        if start is None or end is None:
            raise serializers.ValidationError(
                {
                    "start": [
                        "A working day needs a start time and an end time."
                    ]
                }
            )
        if start >= end:
            raise serializers.ValidationError(
                {"end": ["The end time must be after the start time."]}
            )

        breaks = sorted(breaks, key=lambda item: item["start"])
        previous_end = None
        for item in breaks:
            if item["start"] < start or item["end"] > end:
                raise serializers.ValidationError(
                    {
                        "breaks": [
                            "A break must be inside the day's working hours."
                        ]
                    }
                )
            if previous_end is not None and item["start"] < previous_end:
                raise serializers.ValidationError(
                    {"breaks": ["Breaks on the same day cannot overlap."]}
                )
            previous_end = item["end"]

        pairs = [(item["start"], item["end"]) for item in breaks]
        if not day_windows(start, end, pairs):
            raise serializers.ValidationError(
                {"breaks": ["Breaks cannot cover the whole working day."]}
            )

        attrs["breaks"] = breaks
        return attrs


# --- Saving --------------------------------------------------------------


def save_default_targets(items):
    with transaction.atomic():
        for item in items:
            SlaDefaultTarget.objects.update_or_create(
                priority=item["priority"],
                defaults={"target_minutes": item["target_minutes"]},
            )


def save_working_hours(days):
    with transaction.atomic():
        for item in days:
            day, _ = SlaWorkingDay.objects.update_or_create(
                weekday=item["weekday"],
                defaults={
                    "is_working_day": item["is_working_day"],
                    "start_time": item["start"],
                    "end_time": item["end"],
                },
            )
            day.breaks.all().delete()
            SlaBreak.objects.bulk_create(
                [
                    SlaBreak(
                        working_day=day,
                        label=entry["label"],
                        start_time=entry["start"],
                        end_time=entry["end"],
                    )
                    for entry in item.get("breaks", [])
                ]
            )


# --- Views -----------------

class AdminOnlyRules:
    """Auth and role rules shared by every SLA config endpoint.

    Same rules as the admin views in ismp/views.py: the caller has to arrive
    through GreenHill Auth (bearer token or ISMP session cookie) and hold the
    Administrator role. Django's ``is_staff`` flag alone is not enough while
    ``ISMP_AUTH_ENFORCED`` is on.

    The bearer authenticator leads so that a request with no identity at all
    gets a 401 challenge instead of a bare 403.
    """

    authentication_classes = [
        GreenHillTokenAuthentication,
        ConditionalSsoSessionAuthentication,
        ConditionalGreenHillTokenAuthentication,
        SessionAuthentication,
    ]
    permission_classes = [ISMPBearerRequired, ISMPAdminRequired]


class AdminOnlyView(AdminOnlyRules, APIView):
    pass


class SlaConfigView(AdminOnlyView):
    """The whole SLA configuration, and the time zone."""

    @extend_schema(tags=[API_TAG], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        return Response(build_config_payload())

    @extend_schema(
        tags=[API_TAG],
        request=SlaConfigurationSerializer,
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT},
    )
    def patch(self, request):
        serializer = SlaConfigurationSerializer(
            SlaConfiguration.load(), data=request.data, partial=True
        )
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(build_config_payload())


class SlaDefaultTargetsView(AdminOnlyView):
    """The four default targets, in working minutes."""

    @extend_schema(tags=[API_TAG], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        return Response(default_targets_payload())

    @extend_schema(
        tags=[API_TAG],
        request=DefaultTargetInputSerializer(many=True),
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT},
    )
    def put(self, request):
        serializer = DefaultTargetInputSerializer(
            data=request.data, many=True
        )
        serializer.is_valid(raise_exception=True)
        save_default_targets(serializer.validated_data)
        return Response(default_targets_payload())


class SlaWorkingHoursView(AdminOnlyView):
    """The weekly hours and breaks. PUT replaces all seven days."""

    @extend_schema(tags=[API_TAG], responses={200: OpenApiTypes.OBJECT})
    def get(self, request):
        return Response(working_hours_payload())

    @extend_schema(
        tags=[API_TAG],
        request=WorkingDayInputSerializer(many=True),
        responses={200: OpenApiTypes.OBJECT, 400: OpenApiTypes.OBJECT},
    )
    def put(self, request):
        serializer = WorkingDayInputSerializer(data=request.data, many=True)
        serializer.is_valid(raise_exception=True)
        save_working_hours(serializer.validated_data)
        return Response(working_hours_payload())


@extend_schema(tags=[API_TAG])
class SlaHolidayListView(AdminOnlyRules, generics.ListCreateAPIView):
    pagination_class = None
    queryset = SlaHoliday.objects.all()
    serializer_class = SlaHolidaySerializer


@extend_schema(tags=[API_TAG])
class SlaHolidayDetailView(AdminOnlyRules, generics.RetrieveUpdateDestroyAPIView):
    queryset = SlaHoliday.objects.all()
    serializer_class = SlaHolidaySerializer