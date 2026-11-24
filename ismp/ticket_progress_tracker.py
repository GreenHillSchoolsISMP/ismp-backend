"""Four-stage progress history derived from ticket status audit entries."""

from ismp.models import TicketAuditEntry

STAGES = ("Reported", "In Progress", "On Hold", "Resolved", "Closed")

STATUS_STAGE = {
    "incident": {
        "OPEN": "Reported",
        "REOPENED": "Reported",
        "IN_PROGRESS": "In Progress",
        "PENDING": "On Hold",
        "PENDING_PARTS": "On Hold",
        "RESOLVED": "Resolved",
        "CLOSED": "Closed",
    },
    "service": {
        "SUBMITTED": "Reported",
        "PENDING_APPROVAL": "Reported",
        "OPEN": "Reported",
        "REOPENED": "Reported",
        "IN_PROGRESS": "In Progress",
        "PENDING_PARTS": "On Hold",
        "RESOLVED": "Resolved",
        "CLOSED": "Closed",
    },
}


def get_tracker_progress(kind, ticket):
    """Return reached stages and known stage-entry events without guessing."""

    if kind == "incident":
        owner_filter = {"incident": ticket}
        created_at = ticket.created_at
    elif kind == "service":
        owner_filter = {"service_request": ticket}
        created_at = ticket.createdAt
    else:
        raise ValueError(f"Unsupported ticket kind: {kind!r}")

    entries = list(
        TicketAuditEntry.objects.filter(**owner_filter)
        .filter(
            action__in=(
                TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED,
                TicketAuditEntry.ACTION_STATUS_CHANGED,
            ),
            field="status",
        )
        .order_by("created_at", "pk")
    )
    markers = [
        entry
        for entry in entries
        if entry.action == TicketAuditEntry.ACTION_STATUS_HISTORY_STARTED
    ]
    marker = markers[0] if markers else None
    history_complete = marker is not None and len(markers) == 1
    if marker is not None and marker.created_at != created_at:
        history_complete = False
    stage_map = STATUS_STAGE[kind]
    current_stage = stage_map.get(ticket.status)
    if current_stage is None:
        history_complete = False

    timeline = []

    def add_event(stage, status_value, timestamp):
        timeline.append(
            {
                "stage": stage,
                "status": status_value,
                "timestamp": timestamp,
            }
        )

    if created_at is not None:
        initial_status = marker.new_value if marker is not None else None
        add_event("Reported", initial_status, created_at)
        if marker is not None:
            initial_stage = stage_map.get(marker.new_value)
            if initial_stage is None:
                history_complete = False
            elif initial_stage != "Reported":
                add_event(initial_stage, marker.new_value, marker.created_at)

    expected_status = marker.new_value if marker is not None else None
    for entry in entries:
        if entry.action != TicketAuditEntry.ACTION_STATUS_CHANGED:
            continue
        if marker is not None and entry.pk <= marker.pk:
            continue

        old_stage = stage_map.get(entry.old_value)
        new_stage = stage_map.get(entry.new_value)
        if old_stage is None or new_stage is None:
            history_complete = False
        if marker is not None and entry.old_value != expected_status:
            history_complete = False
        if old_stage is not None and new_stage is not None:
            if old_stage != new_stage:
                add_event(new_stage, entry.new_value, entry.created_at)
        else:
            history_complete = False
        expected_status = entry.new_value

    if marker is not None and expected_status != ticket.status:
        history_complete = False

    if marker is not None and marker.new_value not in stage_map:
        history_complete = False

    reached = {stage: False for stage in STAGES}
    for event in timeline:
        reached[event["stage"]] = True
    if current_stage is not None:
        reached[current_stage] = True

    current_stage_timestamp = next(
        (
            event["timestamp"]
            for event in reversed(timeline)
            if event["stage"] == current_stage
        ),
        None,
    )
    return {
        "current_stage": current_stage,
        "stages": [
            {"stage": stage, "reached": reached[stage]} for stage in STAGES
        ],
        "timeline": timeline,
        "current_stage_timestamp": current_stage_timestamp,
        "history_complete": history_complete,
    }
