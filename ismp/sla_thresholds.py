"""At-Risk warning windows for the DS-04 SLA escalation check.

The window used to raise an AT_RISK escalation before an incident breaches
its SLA is configured per SLA target, that is per category and priority. A
target without a configured window falls back to the platform default of 60
minutes, which is the historical behaviour of ``check_sla_escalations``.

Nothing here stores a countdown: the time left is always derived from the
incident's ``sla_due_at`` and the current server time.
"""

from datetime import timedelta

from ismp.models import SLATarget

DEFAULT_AT_RISK_MINUTES = 60
DEFAULT_AT_RISK_WINDOW = timedelta(minutes=DEFAULT_AT_RISK_MINUTES)


def at_risk_windows():
    """Map ``(category_id, priority)`` to its configured warning window.

    Built once per job run so the escalation check never queries the SLA
    configuration per incident. Inactive targets and targets without a
    configured window are omitted, which makes them fall back to the
    default.
    """

    return {
        (category_id, priority): timedelta(minutes=minutes)
        for category_id, priority, minutes in SLATarget.objects.filter(
            is_active=True,
            at_risk_minutes__isnull=False,
        ).values_list("category_id", "priority", "at_risk_minutes")
    }


def at_risk_window(incident, windows=None):
    """Warning window for an incident, honouring its category and priority."""

    if windows is None:
        windows = at_risk_windows()
    return windows.get(
        (incident.category_id, incident.priority),
        DEFAULT_AT_RISK_WINDOW,
    )


def remaining_time(incident, now):
    """Time left before the SLA deadline, or ``None`` without a deadline."""

    if incident.sla_due_at is None:
        return None
    return incident.sla_due_at - now


def escalation_waits():
    """Map each active target to its optional tier and unpicked waits."""

    return {
        (category_id, priority): (
            tier2_minutes,
            tier3_minutes,
            unpicked_minutes,
        )
        for (
            category_id,
            priority,
            tier2_minutes,
            tier3_minutes,
            unpicked_minutes,
        ) in SLATarget.objects.filter(is_active=True).values_list(
            "category_id",
            "priority",
            "tier2_wait_minutes",
            "tier3_wait_minutes",
            "unpicked_wait_minutes",
        )
    }

def elapsed_waits():
    """Map each active target to its matrix tier 2 and tier 3 elapsed minutes."""

    return {
        (category_id, priority): (tier2_minutes, tier3_minutes)
        for (
            category_id,
            priority,
            tier2_minutes,
            tier3_minutes,
        ) in SLATarget.objects.filter(is_active=True)
        .exclude(
            tier2_elapsed_minutes__isnull=True,
            tier3_elapsed_minutes__isnull=True,
        )
        .values_list(
            "category_id",
            "priority",
            "tier2_elapsed_minutes",
            "tier3_elapsed_minutes",
        )
    }


def elapsed_since(incident):
    """The moment the matrix elapsed times count from, minus paused time."""

    started = incident.sla_clock_started_at or incident.created_at
    return started + timedelta(seconds=incident.sla_paused_seconds or 0)
