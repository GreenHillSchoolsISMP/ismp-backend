from django.utils import timezone

from ismp.models import Incident

SLA_MET = "met"
SLA_BREACHED = "breached"
SLA_PENDING = "pending"
SLA_NOT_MEASURED = "not_measured"

TERMINAL_STATUSES = ("RESOLVED", "CLOSED")


def classify_sla(sla_due_at, resolved_at, status, now=None, paused_at=None):
    """Return the SLA outcome of one incident.

    - no due date: not measured
    - resolved: met if resolved on or before the due date, else breached
    - closed without a resolved time: not measured
    - paused: pending, never breached while the clock is paused
    - still open: breached once the due date has passed, else pending
    """
    if sla_due_at is None:
        return SLA_NOT_MEASURED
    if resolved_at is not None:
        return SLA_MET if resolved_at <= sla_due_at else SLA_BREACHED
    if status in TERMINAL_STATUSES:
        return SLA_NOT_MEASURED
    if paused_at is not None:
        return SLA_PENDING
    now = now or timezone.now()
    return SLA_BREACHED if now > sla_due_at else SLA_PENDING

GROUP_FIELDS = {
    "priority": "priority",
    "category": "category_id",
    "campus": "campus_id",
}


def empty_counts():
    return {
        SLA_MET: 0,
        SLA_BREACHED: 0,
        SLA_PENDING: 0,
        SLA_NOT_MEASURED: 0,
    }


def compliance_rate(counts):
    """Percentage of measured incidents that met their SLA, or None."""
    measured = counts[SLA_MET] + counts[SLA_BREACHED]
    if not measured:
        return None
    return round(counts[SLA_MET] * 100 / measured, 1)


def with_rate(counts):
    result = dict(counts)
    result["compliance_rate"] = compliance_rate(counts)
    return result


def sla_compliance(group_by=None, start=None, end=None, now=None):
    """Return SLA compliance counts for incidents created in a period.

    ``start`` is inclusive and ``end`` is exclusive; either may be omitted.
    ``group_by`` may be "priority", "category" or "campus". Without it only
    the overall total is returned.
    """
    if group_by is not None and group_by not in GROUP_FIELDS:
        raise ValueError(
            f"group_by must be one of: {', '.join(sorted(GROUP_FIELDS))}."
        )

    incidents = Incident.objects.filter(deleted_at__isnull=True)
    if start is not None:
        incidents = incidents.filter(created_at__gte=start)
    if end is not None:
        incidents = incidents.filter(created_at__lt=end)

    group_field = GROUP_FIELDS.get(group_by)
    fields = ["sla_due_at", "resolved_at", "status", "sla_paused_at"]
    if group_field:
        fields.insert(0, group_field)

    now = now or timezone.now()
    total = empty_counts()
    groups = {}
    for row in incidents.values_list(*fields):
        if group_field:
            key, due, resolved, state, paused = row
        else:
            key = None
            due, resolved, state, paused = row
        outcome = classify_sla(
            due, resolved, state, now=now, paused_at=paused
        )
        total[outcome] += 1
        if group_field:
            groups.setdefault(key, empty_counts())[outcome] += 1

    result = {"total": with_rate(total)}
    if group_field:
        result["groups"] = [
            {"group": key, **with_rate(groups[key])}
            for key in sorted(groups, key=lambda k: (k is None, k))
        ]
    return result
