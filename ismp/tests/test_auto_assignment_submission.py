from unittest import mock

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from ismp.auto_assignment import NO_RESOLVER_REASON
from ismp.models import (
    Campus,
    Incident,
    ResolverResponsibility,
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

OFFICER = "Campus Action Officer"


def make_officer(username, campus, department):
    user = User.objects.create_user(username=username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=OFFICER, campus=campus, department=department
    )
    return user


def assign_responsibility(officer, campus, department, **extra):
    return ResolverResponsibility.objects.create(
        resolver=officer, campus=campus, department=department, **extra
    )


def post_incident(department, category, subcategory, campus):
    return APIClient().post(
        "/api/v1/incidents/",
        incident_payload(department, category, subcategory, campus),
        format="json",
    )


def post_service(service, campus):
    return APIClient().post(
        SUBMIT_URL,
        submission_payload(service, campus),
        format="json",
    )


# --- incidents ---------------------------------------------------------------


@pytest.mark.django_db
def test_submitted_incident_is_tagged_to_the_responsible_officer():
    department, category, subcategory, campus = create_incident_setup()
    officer = make_officer("ict.officer", campus, department)
    assign_responsibility(officer, campus, department)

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
def test_routed_incident_is_tagged_on_the_destination_campus():
    department, category, subcategory, source = create_incident_setup()
    destination = Campus.objects.create(name="Kibuli", location="Kampala")
    RoutingRule.objects.create(
        ticket_type="INCIDENT",
        category=category,
        destination_campus=destination,
    )
    source_officer = make_officer("source.officer", source, department)
    destination_officer = make_officer(
        "destination.officer", destination, department
    )
    assign_responsibility(source_officer, source, department)
    assign_responsibility(destination_officer, destination, department)

    response = post_incident(department, category, subcategory, source)

    assert response.status_code == 201
    incident = Incident.objects.get()
    assert incident.campus_id == destination.pk
    assert incident.assigned_to == destination_officer
    assert incident.auto_assigned is True


@pytest.mark.django_db
def test_incident_without_a_responsible_officer_stays_in_the_queue():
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
    officer = make_officer("ict.officer", campus, department)
    assign_responsibility(officer, campus, department)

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
def test_submitted_service_request_is_tagged_to_the_responsible_officer():
    service, campus, department = create_catalogue_service()
    officer = make_officer("service.officer", campus, department)
    assign_responsibility(officer, campus, department, service=service)

    response = post_service(service, campus)

    assert response.status_code in (200, 201)
    ticket = ServiceRequest.objects.get()
    # The engine needs the ticket's department; this guards that assumption.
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
    source_officer = make_officer("source.officer", source, department)
    destination_officer = make_officer(
        "destination.officer", destination, department
    )
    assign_responsibility(source_officer, source, department)
    assign_responsibility(destination_officer, destination, department)

    response = post_service(service, source)

    assert response.status_code in (200, 201)
    ticket = ServiceRequest.objects.get()
    assert ticket.campus_id == destination.id
    assert ticket.assigned_to == destination_officer


@pytest.mark.django_db
def test_service_request_without_a_responsible_officer_stays_in_the_queue():
    service, campus, department = create_catalogue_service()

    response = post_service(service, campus)

    assert response.status_code in (200, 201)
    ticket = ServiceRequest.objects.get()
    assert ticket.assigned_to is None
    assert ticket.auto_assigned is False
    assert ticket.routing_reason == NO_RESOLVER_REASON