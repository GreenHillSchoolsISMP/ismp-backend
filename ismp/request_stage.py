"""Where a service request is in its delivery: the stage an officer sees.

A request moves Pending -> Approved -> Provided -> Completed, or it is
Declined. The stage is worked out from what has been recorded on the request,
so the ticket's own status (Open, In Progress, Resolved, Closed) and every
dashboard and clock that reads it stay exactly as they were.
"""

PENDING = "pending"
APPROVED = "approved"
PROVIDED = "provided"
COMPLETED = "completed"
DECLINED = "declined"

STAGES = (PENDING, APPROVED, PROVIDED, COMPLETED, DECLINED)

STAGE_LABELS = {
    PENDING: "Pending",
    APPROVED: "Approved",
    PROVIDED: "Provided",
    COMPLETED: "Completed",
    DECLINED: "Declined",
}

# A resolved request waits for the requester and a closed one is done: both
# count as completed, unless it was declined.
_DONE_STATUSES = {"RESOLVED", "CLOSED"}


def lifecycle_stage(ticket):
    """The delivery stage of a service request."""
    if ticket.declined_at is not None:
        return DECLINED
    if ticket.status in _DONE_STATUSES:
        return COMPLETED
    if ticket.provided_at is not None:
        return PROVIDED
    if ticket.approved_at is not None:
        return APPROVED
    return PENDING
