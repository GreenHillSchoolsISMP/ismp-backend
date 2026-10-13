
import pytest
from django.contrib.auth.models import User

from ismp.models import (
    Campus,
    Category,
    Subcategory,
    Incident,
)
from ismp.services import generate_ticket_number


@pytest.fixture
def incident_dependencies():
    user = User.objects.create_user(
        username="ticketuser",
        password="testpassword",
    )

    campus = Campus.objects.create(
        name="Ticket Test Campus",
        location="Kampala",
    )

    category = Category.objects.create(
        name="Ticket Test Category",
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Ticket Test Subcategory",
        priority="P3",
        sla="24 hours",
    )

    return {
        "user": user,
        "campus": campus,
        "category": category,
        "subcategory": subcategory,
    }


@pytest.mark.django_db
def test_ticket_number_has_correct_format():
    ticket_number = generate_ticket_number()

    assert ticket_number.startswith("INC-")
    assert len(ticket_number) == 17


@pytest.mark.django_db
def test_ticket_numbers_are_unique(incident_dependencies):
    ticket_one = generate_ticket_number()

    Incident.objects.create(
        requester=incident_dependencies["user"],
        category=incident_dependencies["category"],
        subcategory=incident_dependencies["subcategory"],
        campus=incident_dependencies["campus"],
        title="First test incident",
        location="Room 1",
        description="First test incident",
        priority="P3",
        sla="24 hours",
        ticket_number=ticket_one,
    )

    ticket_two = generate_ticket_number()

    assert ticket_one != ticket_two


@pytest.mark.django_db
def test_ticket_number_continues_from_existing_tickets():
    user = User.objects.create_user(
        username="ticketuser",
        password="testpassword",
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala",
    )

    category = Category.objects.create(
        name="ICT",
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    Incident.objects.create(
        requester=user,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="First incident",
        location="Science Block",
        description="First incident.",
        priority="P3",
        sla="24 hours",
        ticket_number=generate_ticket_number(),
    )

    Incident.objects.create(
        requester=user,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Second incident",
        location="Science Block",
        description="Second incident.",
        priority="P3",
        sla="24 hours",
        ticket_number=generate_ticket_number(),
    )

    next_ticket = generate_ticket_number()

    assert next_ticket.endswith("0003")


@pytest.mark.django_db
def test_ticket_number_continues_across_dates(
    incident_dependencies,
    monkeypatch,
):
    from datetime import date
    import ismp.services

    monkeypatch.setattr(
        ismp.services,
        "date",
        type(
            "MockDate",
            (),
            {
                "today": staticmethod(
                    lambda: date(2026, 10, 9)
                )
            },
        ),
    )

    Incident.objects.create(
        requester=incident_dependencies["user"],
        category=incident_dependencies["category"],
        subcategory=incident_dependencies["subcategory"],
        campus=incident_dependencies["campus"],
        title="Previous incident one",
        location="Room 1",
        description="Previous incident one",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-20261007-0001",
    )

    Incident.objects.create(
        requester=incident_dependencies["user"],
        category=incident_dependencies["category"],
        subcategory=incident_dependencies["subcategory"],
        campus=incident_dependencies["campus"],
        title="Previous incident two",
        location="Room 2",
        description="Previous incident two",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-20261007-0002",
    )

    assert generate_ticket_number() == "INC-20261009-0003"


@pytest.mark.django_db
def test_ticket_number_supports_sequences_above_four_digits(
    incident_dependencies,
):
    Incident.objects.create(
        requester=incident_dependencies["user"],
        category=incident_dependencies["category"],
        subcategory=incident_dependencies["subcategory"],
        campus=incident_dependencies["campus"],
        title="High sequence incident",
        location="Room 1",
        description="Testing a five-digit ticket sequence",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-20261010-9999",
    )

    next_ticket = generate_ticket_number()

    assert next_ticket.endswith("10000")
