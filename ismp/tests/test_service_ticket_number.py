import pytest

from ismp.models import ServiceRequest


@pytest.mark.django_db
def test_service_tickets_receive_unique_ticket_numbers():
    first_ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE",
        category="ICT",
        description="First service request",
        reportedBy="Test User",
    )

    second_ticket = ServiceRequest.objects.create(
        ticket_type="SERVICE",
        category="ICT",
        description="Second service request",
        reportedBy="Test User",
    )

    assert first_ticket.ticketNumber.startswith("REQ-")
    assert second_ticket.ticketNumber.startswith("REQ-")

    assert first_ticket.ticketNumber != second_ticket.ticketNumber

    assert ServiceRequest.objects.filter(
        ticketNumber=first_ticket.ticketNumber
    ).count() == 1

    assert ServiceRequest.objects.filter(
        ticketNumber=second_ticket.ticketNumber
    ).count() == 1
