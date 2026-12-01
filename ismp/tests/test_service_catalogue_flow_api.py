"""The category > subcategory > service > title chain, in the API."""

import pytest
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import Campus, Service, ServiceCategory
from ismp.serializers import TicketSerializer


@pytest.fixture
def catalogue(db):
    call_command("seed_service_catalogue")


@pytest.fixture
def campus(db):
    return Campus.objects.create(name="Test Campus", location="Kampala")


def _data(campus, **extra):
    data = {
        "campus": campus.pk,
        "title": "A request",
        "service_location": "Room 1",
        "description": "Needed please",
        "category": "HR",
    }
    data.update(extra)
    return data


def _errors(data):
    serializer = TicketSerializer(
        data=data, context={"ticket_type": "SERVICE", "acting_user": None}
    )
    serializer.is_valid()
    return serializer, serializer.errors


REVIEW_ANSWERS = {"type_of_review": "Yearly", "current_role": "Teacher"}


def test_subcategories_by_category(catalogue):
    hr = ServiceCategory.objects.get(name="HR")
    response = APIClient().get(
        reverse("service-subcategory-list", args=[hr.pk])
    )
    assert response.status_code == 200
    assert [row["name"] for row in response.json()] == [
        "Letters & Documents",
        "Leave & Absence",
        "Pay, Benefits & Insurance",
        "Recruitment & Onboarding",
        "Contracts & Employment Records",
        "Training & Development",
        "Performance & Appraisal",
        "Staff Welfare & Wellbeing",
        "Exit & Separation",
        "HR Policies & Advice",
    ]


def test_services_filter_by_subcategory(catalogue):
    # Needs the same client set-up as ismp/tests/test_service_api.py; copy
    # its authenticated client here if this gets a 401 or 403.
    hr = ServiceCategory.objects.get(name="HR")
    sub = Service.objects.get(name="Reviews").service_subcategory
    response = APIClient().get(
        reverse("create-service"),
        {"category": hr.pk, "subcategory": sub.pk},
    )
    assert response.status_code == 200
    assert sorted(row["name"] for row in response.json()) == [
        "Appraisal form or meeting",
        "Recognition or award nomination",
        "Reviews",
    ]


def test_subcategory_is_filled_in_from_the_service(catalogue, campus):
    service = Service.objects.get(name="Reviews")
    serializer, errors = _errors(
        _data(campus, service=service.pk, service_details=REVIEW_ANSWERS)
    )
    assert not errors, errors
    assert (
        serializer.validated_data["service_subcategory"]
        == service.service_subcategory
    )


def test_service_must_belong_to_the_chosen_subcategory(catalogue, campus):
    service = Service.objects.get(name="Reviews")
    other = Service.objects.get(name="Employment / salary confirmation letter")
    _, errors = _errors(
        _data(
            campus,
            service=service.pk,
            service_subcategory=other.service_subcategory_id,
            service_details=REVIEW_ANSWERS,
        )
    )
    assert "service_subcategory" in errors


def test_other_service_needs_a_department(catalogue, campus):
    _, errors = _errors(_data(campus, service_other="Fix the staffroom clock"))
    assert "department" in errors


def test_other_service_is_routed_to_the_category_department(catalogue, campus):
    hr = ServiceCategory.objects.get(name="HR")
    serializer, errors = _errors(
        _data(
            campus,
            service_other="Staff photo for the notice board",
            department=hr.department_id,
        )
    )
    assert not errors, errors
    assert serializer.validated_data["department"] == hr.department
    assert serializer.validated_data["service_other"] == (
        "Staff photo for the notice board"
    )


def test_a_service_and_an_other_service_cannot_be_combined(catalogue, campus):
    service = Service.objects.get(name="Reviews")
    _, errors = _errors(
        _data(
            campus,
            service=service.pk,
            service_other="Something else",
            service_details=REVIEW_ANSWERS,
        )
    )
    assert "service_other" in errors

def _answer_for(field):
    kind = field["type"]
    if kind == "number":
        return "2"
    if kind == "date":
        return "2030-06-14"
    if kind == "datetime-local":
        return "2030-06-14T10:30"
    if kind == "select":
        return field["options"][0]
    if kind == "multiselect":
        return [field["options"][0]]
    return "Some answer"


def test_every_service_accepts_a_complete_set_of_answers(catalogue, campus):
    """Each service's own questions pass the request validator once answered."""
    from ismp.management.commands.seed_service_catalogue import SERVICE_SPECS

    failures = []
    for name, spec in SERVICE_SPECS.items():
        service = Service.objects.get(name=name)
        answers = {f["key"]: _answer_for(f) for f in spec["fields"]}
        _, errors = _errors(
            _data(
                campus,
                category=service.department.name,
                service=service.pk,
                service_details=answers,
            )
        )
        if errors:
            failures.append((name, dict(errors)))
    assert not failures, failures[:3]


def test_required_questions_are_enforced_on_new_services(catalogue, campus):
    service = Service.objects.get(name="Borrow IT equipment")
    _, errors = _errors(
        _data(campus, category="ICT", service=service.pk, service_details={})
    )
    assert errors
