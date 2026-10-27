from ismp.models import Incident, ServiceRequest
from ismp.ticket_state import (
    CLOSED,
    IN_PROGRESS,
    OPEN,
    RESOLVED,
    STATE_LABELS,
    get_state,
    get_state_label,
    statuses_for_states,
)


def test_every_incident_and_service_status_has_a_state():
    for model in (Incident, ServiceRequest):
        for value, _label in model.STATUS_CHOICES:
            assert get_state(value) in STATE_LABELS, value


def test_waiting_statuses_count_as_in_progress():
    assert get_state("PENDING_PARTS") == IN_PROGRESS
    assert get_state("PENDING") == IN_PROGRESS


def test_new_statuses_count_as_open():
    assert get_state("SUBMITTED") == OPEN
    assert get_state("PENDING_APPROVAL") == OPEN


def test_resolved_and_closed_are_their_own_states():
    assert get_state("RESOLVED") == RESOLVED
    assert get_state("CLOSED") == CLOSED


def test_unknown_status_has_no_state():
    assert get_state("SOMETHING_ELSE") is None
    assert get_state_label("SOMETHING_ELSE") == ""


def test_statuses_for_states():
    assert statuses_for_states({IN_PROGRESS}) == {
        "IN_PROGRESS",
        "PENDING",
        "PENDING_PARTS",
    }