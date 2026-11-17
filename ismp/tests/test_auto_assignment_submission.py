from unittest import mock

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.auto_assignment import NO_RESOLVER_REASON
from ismp.models import (
    Campus,
    Incident,
    RoutingRule,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.tests.test_incident_submission import (
    create_incident_setup,
    incident_payload,
)
from ismp.tests.test_service_request_submission import (
    SUBMIT_URL,
    create_catalogue_service,
    submission_payload,
)
from ismp.tests.signed_in import signed_in_client

OFFICER = "Campus Action Officer"


def make_officer(username, campus, department):
    user = User.objects.create_user(username=username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=OFFICER, campus=campus, department=department
    )
    return user


def post_incident(department, category, subcategory, campus):
    return signed_in_client().post(
        "/api/v1/incidents/",
        incident_payload(department, category, subcategory, campus),
        format="json",
    )


def post_service(service, campus):
    return signed_in_client().post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )


# --- incidents ---------------------------------------------------------------


@pytest.mark.django_db
def test_submitted_incident_is_tagged_to_an_officer_of_its_campus():
    department, category, subcategory, campus = create_incident_setup()
    officer = make_officer("ict.officer", campus, department)

    response = post_incident(department, category, subcategory, campus)

    assert response.status_code == 201
    incident = Incident.objects.get()
    assert incident.assigned_to == officer
    assert incident.auto_assigned is True
    assert incident.accepted_at is None
    assert incident.status == "OPEN"
    assert incident.routing_reason
    assert TicketAuditEntry.objects.filter(
        incident=incident, action=TicketAuditEntry.ACTION_AUTO_ASSIGNED
    ).exists()


@pytest.mark.django_db
def test_two_incidents_are_spread_between_two_officers():
    department, category, subcategory, campus = create_incident_setup()
    first = make_officer("first.officer", campus, department)
    second = make_officer("second.officer", campus, department)

    post_incident(department, category, subcategory, campus)
    post_incident(department, category, subcategory, campus)

    assigned = set(Incident.objects.values_list("assigned_to", flat=True))
    assert assigned == {first.pk, second.pk}


@pytest.mark.django_db
def test_routed_incident_is_tagged_on_the_destination_campus():
    department, category, subcategory, source = create_incident_setup()
    destination = Campus.objects.create(name="Kibuli", location="Kampala")
    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        category=category,
        destination_campus=destination,
    )
    make_officer("source.officer", source, department)
    destination_officer = make_officer(
        "destination.officer", destination, department
    )

    response = post_incident(department, category, subcategory, source)

    assert response.status_code == 201
    incident = Incident.objects.get()
    assert incident.campus_id == destination.pk
    assert incident.assigned_to == destination_officer
    assert incident.auto_assigned is True


@pytest.mark.django_db
def test_incident_without_an_officer_stays_in_the_queue():
    department, category, subcategory, campus = create_incident_setup()

    response = post_incident(department, category, subcategory, campus)

    assert response.status_code == 201
    incident = Incident.objects.get()
    assert incident.assigned_to is None
    assert incident.auto_assigned is False
    assert incident.routing_reason == NO_RESOLVER_REASON


@pytest.mark.django_db
def test_incident_is_still_created_when_auto_assignment_fails():
    department, category, subcategory, campus = create_incident_setup()
    make_officer("ict.officer", campus, department)

    with mock.patch(
        "ismp.auto_assignment._auto_assign",
        side_effect=RuntimeError("boom"),
    ):
        response = post_incident(department, category, subcategory, campus)

    assert response.status_code == 201
    incident = Incident.objects.get()
    assert incident.assigned_to is None
    assert incident.auto_assigned is False


# --- service requests --------------------------------------------------------


@pytest.mark.django_db
def test_submitted_service_request_is_tagged_to_an_officer():
    service, campus, department = create_catalogue_service()
    officer = make_officer("service.officer", campus, department)

    response = post_service(service, campus)

    assert response.status_code in (200, 201)
    ticket = ServiceRequest.objects.get()
    assert ticket.department_id == department.id
    assert ticket.assigned_to == officer
    assert ticket.auto_assigned is True
    assert ticket.accepted_at is None


@pytest.mark.django_db
def test_routed_service_request_is_tagged_on_the_destination_campus():
    service, source, department = create_catalogue_service()
    destination = Campus.objects.create(name="Kibuli", location="Kampala")
    RoutingRule.objects.create(
        ticket_type="SERVICE",
        campus=source,
        destination_campus=destination,
    )
    make_officer("source.officer", source, department)
    destination_officer = make_officer(
        "destination.officer", destination, department
    )

    response = post_service(service, source)

    assert response.status_code in (200, 201)
    ticket = ServiceRequest.objects.get()
    assert ticket.campus_id == destination.id
    assert ticket.assigned_to == destination_officer


@pytest.mark.django_db
def test_service_request_without_an_officer_stays_in_the_queue():
    service, campus, _department = create_catalogue_service()

    response = post_service(service, campus)

    assert response.status_code in (200, 201)
    ticket = ServiceRequest.objects.get()
    assert ticket.assigned_to is None
    assert ticket.auto_assigned is False
    assert ticket.routing_reason == NO_RESOLVER_REASON