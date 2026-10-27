from django.utils import timezone

SLA_MET = "met"
SLA_BREACHED = "breached"
SLA_PENDING = "pending"
SLA_NOT_MEASURED = "not_measured"

TERMINAL_STATUSES = ("RESOLVED", "CLOSED")


def classify_sla(sla_due_at, resolved_at, status, now=None):
    """Return the SLA outcome of one incident.

    Same rules as the executive report:
    - no due date: not measured
    - resolved: met if resolved on or before the due date, else breached
    - closed without a resolved time: not measured
    - still open: breached once the due date has passed, else pending
    """
    if sla_due_at is None:
        return SLA_NOT_MEASURED
    if resolved_at is not None:
        return SLA_MET if resolved_at <= sla_due_at else SLA_BREACHED
    if status in TERMINAL_STATUSES:
        return SLA_NOT_MEASURED
    now = now or timezone.now()
    return SLA_BREACHED if now > sla_due_at else SLA_PENDING
