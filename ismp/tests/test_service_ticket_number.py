import pytest

from ismp.models import Ticket


@pytest.mark.django_db
def test_service_tickets_receive_unique_ticket_numbers():
    first_ticket = Ticket.objects.create(
        ticket_type="SERVICE",
        category="ICT",
        description="First service request",
        reportedBy="Test User",
    )

    second_ticket = Ticket.objects.create(
        ticket_type="SERVICE",
        category="ICT",
        description="Second service request",
        reportedBy="Test User",
    )

    assert first_ticket.ticketNumber.startswith("REQ-")
    assert second_ticket.ticketNumber.startswith("REQ-")

    assert first_ticket.ticketNumber != second_ticket.ticketNumber

    assert Ticket.objects.filter(
        ticketNumber=first_ticket.ticketNumber
    ).count() == 1

    assert Ticket.objects.filter(
        ticketNumber=second_ticket.ticketNumber
    ).count() == 1
