import pytest
from django.contrib.auth.models import User

from ismp.models import (
    Campus,
    Category,
    Subcategory,
    Incident,
)


@pytest.mark.django_db
def test_logged_in_user_can_create_incident():

    user = User.objects.create_user(
        username="testuser",
        password="testpassword"
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala"
    )

    category = Category.objects.create(
        name="ICT"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Individual Hardware",
        priority="P3",
        sla="24 hours",
    )

    incident = Incident.objects.create(
        requester=user,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Laptop mouse not working",
        location="Science Block Room 4",
        description="My laptop fell down and the mouse is no longer working.",
        priority="P3",
        sla="24 hours",
        ticket_number="INC-20261006-0001",
    )

    assert incident.requester == user
    assert incident.category == category
    assert incident.subcategory == subcategory
    assert incident.campus == campus
    assert incident.title == "Laptop mouse not working"
    assert incident.priority == "P3"
    assert incident.sla == "24 hours"
    assert incident.ticket_number == "INC-20261006-0001"
    assert incident.status == "OPEN"


@pytest.mark.django_db
def test_guest_can_create_incident():

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala"
    )

    category = Category.objects.create(
        name="Facilities Management"
    )

    subcategory = Subcategory.objects.create(
        category=category,
        name="Routine Maintenance/Repair",
        priority="P3",
        sla="24–48 hours",
    )

    incident = Incident.objects.create(
        requester=None,
        reporter_name="John Doe",
        reporter_email="john@example.com",
        reporter_phone="0700000000",
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Broken classroom window",
        location="Block B Room 12",
        description="The classroom window is broken.",
        priority="P3",
        sla="24–48 hours",
        ticket_number="INC-20261006-0002",
    )

    assert incident.requester is None
    assert incident.reporter_name == "John Doe"
    assert incident.reporter_email == "john@example.com"
    assert incident.reporter_phone == "0700000000"
    assert incident.campus == campus
    assert incident.status == "OPEN"