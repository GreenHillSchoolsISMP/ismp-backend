"""The questions a service asks: what an administrator may save, and that a
request for the service is then checked against exactly those questions."""

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import Campus, Department, Service, ServiceCategory, ServiceSubcategory
from ismp.serializers import TicketSerializer
from ismp.serviceformvalidation import (
    MAX_FORM_FIELDS,
    collect_form_definition_errors,
)

pytestmark = pytest.mark.django_db


class JsonClient(APIClient):
    default_format = "json"


@pytest.fixture
def admin():
    client = JsonClient()
    client.force_authenticate(User.objects.create_user("questions-admin", is_staff=True))
    return client


@pytest.fixture
def member():
    client = JsonClient()
    client.force_authenticate(User.objects.create_user("questions-member"))
    return client


@pytest.fixture
def setup(admin):
    department = Department.objects.create(name="Library", short_name="Lib")
    category = ServiceCategory.objects.create(name="Library", department=department)
    subcategory = ServiceSubcategory.objects.create(service_category=category, name="Borrowing")
    campus = Campus.objects.create(name="Test Campus", location="Kampala")
    return department, subcategory, campus


QUESTIONS = [
    {"key": "book_title", "label": "Book title", "type": "text", "required": True,
     "placeholder": "e.g. Things Fall Apart"},
    {"key": "copies", "label": "Copies", "type": "number", "required": True, "min": 1},
    {"key": "needed_by", "label": "Needed by", "type": "date", "required": False},
    {"key": "format", "label": "Format", "type": "select", "required": True,
     "options": ["Hardcover", "Paperback"]},
    {"key": "urgent", "label": "Urgent", "type": "select", "required": True,
     "options": ["Yes", "No"]},
    {"key": "notes", "label": "Notes", "type": "textarea", "required": False},
]


def create_service(admin, department, subcategory, form_fields):
    return admin.post(
        reverse("department-service-create", args=[department.pk]),
        {
            "name": "Order a book",
            "description": "Ask the library to order a book.",
            "approval_person": "Librarian",
            "fulfilment_target": "5 days",
            "service_subcategory": subcategory.pk,
            "form_fields": form_fields,
        },
    )


def request_errors(service, campus, details):
    serializer = TicketSerializer(
        data={
            "service": service.pk,
            "campus": campus.pk,
            "title": "Order a book",
            "description": "We need it for the class.",
            "category": "Library",
            "service_details": details,
        },
        context={"ticket_type": "SERVICE", "acting_user": None},
    )
    serializer.is_valid()
    return serializer.errors


GOOD_ANSWERS = {"book_title": "Sozaboy", "copies": 3, "format": "Paperback", "urgent": "No"}


# ------------------------------------------------------------ definitions


def test_every_question_the_seed_defines_is_still_accepted():
    """The new check must not reject what is already in the catalogue."""
    call_command("seed_initial_configuration")
    call_command("seed_service_catalogue")

    checked = 0
    for service in Service.objects.all():
        assert collect_form_definition_errors(service.form_fields) == [], service.name
        checked += len(service.form_fields or [])

    assert checked > 100


def test_a_good_definition_has_no_errors():
    assert collect_form_definition_errors(QUESTIONS) == []
    assert collect_form_definition_errors([]) == []
    assert collect_form_definition_errors(None) == []


@pytest.mark.parametrize(
    "fields, expected",
    [
        ("not a list", "list of questions"),
        ([ "text" ], "must be an object"),
        ([{"label": "No key", "type": "text"}], "needs a key"),
        ([{"key": "has space", "label": "X", "type": "text"}], "needs a key"),
        ([{"key": "a", "label": "A"}, {"key": "a", "label": "B"}], "repeats the key"),
        ([{"key": "a", "label": "  "}], "needs a label"),
        ([{"key": "a", "label": "A", "type": "banana"}], "unknown type"),
        ([{"key": "a", "label": "A", "type": "text", "required": "yes"}], "true or false"),
        ([{"key": "a", "label": "A", "type": "select"}], "at least one choice"),
        ([{"key": "a", "label": "A", "type": "select", "options": []}], "at least one choice"),
        ([{"key": "a", "label": "A", "type": "select", "options": ["x", "x"]}], "twice"),
        ([{"key": "a", "label": "A", "type": "select", "options": ["x", " "]}], "empty choice"),
        ([{"key": "a", "label": "A", "type": "number", "min": 5, "max": 1}], "minimum above"),
        ([{"key": "a", "label": "A", "type": "number", "min": "lots"}], "not a number"),
        ([{"key": "a", "label": "A", "type": "text", "placeholder": "x" * 201}], "hint"),
    ],
)
def test_a_bad_definition_is_described(fields, expected):
    errors = collect_form_definition_errors(fields)
    assert errors and any(expected in message for message in errors), errors


def test_too_many_questions_are_refused():
    fields = [{"key": f"q{i}", "label": f"Q{i}", "type": "text"} for i in range(MAX_FORM_FIELDS + 1)]
    assert collect_form_definition_errors(fields)


# ------------------------------------------------------------------ the API


def test_an_admin_saves_questions_with_a_new_service(admin, setup):
    department, subcategory, _campus = setup

    response = create_service(admin, department, subcategory, QUESTIONS)

    assert response.status_code == 201, response.content
    service = Service.objects.get(pk=response.json()["id"])
    assert service.form_fields == QUESTIONS
    assert response.json()["form_fields"][0]["placeholder"] == "e.g. Things Fall Apart"


def test_a_bad_form_is_refused_with_the_reason(admin, setup):
    department, subcategory, _campus = setup

    response = create_service(
        admin, department, subcategory,
        [{"key": "size", "label": "Size", "type": "select", "options": []}],
    )

    assert response.status_code == 400
    assert "at least one choice" in str(response.json()["form_fields"])
    assert not Service.objects.filter(name="Order a book").exists()


def test_questions_can_be_changed_later(admin, setup):
    department, subcategory, _campus = setup
    service = Service.objects.get(pk=create_service(admin, department, subcategory, QUESTIONS).json()["id"])

    changed = QUESTIONS[:2] + [{"key": "shelf", "label": "Shelf", "type": "text", "required": False}]
    response = admin.patch(reverse("service-details", args=[service.pk]), {"form_fields": changed})

    assert response.status_code == 200
    service.refresh_from_db()
    assert [q["key"] for q in service.form_fields] == ["book_title", "copies", "shelf"]


def test_changing_something_else_leaves_the_questions_alone(admin, setup):
    department, subcategory, _campus = setup
    service = Service.objects.get(pk=create_service(admin, department, subcategory, QUESTIONS).json()["id"])

    admin.patch(reverse("service-details", args=[service.pk]), {"approval_person": "Head librarian"})

    service.refresh_from_db()
    assert service.form_fields == QUESTIONS
    assert service.approval_person == "Head librarian"


def test_a_member_cannot_set_questions(member, setup):
    department, subcategory, _campus = setup

    response = create_service(member, department, subcategory, QUESTIONS)

    assert response.status_code in (401, 403)


# ----------------------------------- a request is checked against them


def test_a_request_with_good_answers_is_accepted(admin, setup):
    department, subcategory, campus = setup
    service = Service.objects.get(pk=create_service(admin, department, subcategory, QUESTIONS).json()["id"])

    assert request_errors(service, campus, GOOD_ANSWERS) == {}
    # An optional question may be left out, or answered.
    assert request_errors(service, campus, {**GOOD_ANSWERS, "needed_by": "2026-12-20", "notes": "Soon"}) == {}


def test_required_and_unknown_answers_are_refused(admin, setup):
    department, subcategory, campus = setup
    service = Service.objects.get(pk=create_service(admin, department, subcategory, QUESTIONS).json()["id"])

    missing = request_errors(service, campus, {"book_title": "Sozaboy"})
    assert set(missing["service_details"]) == {"copies", "format", "urgent"}

    extra = request_errors(service, campus, {**GOOD_ANSWERS, "colour": "red"})
    assert "colour" in extra["service_details"]


def test_choices_and_numbers_are_enforced(admin, setup):
    department, subcategory, campus = setup
    service = Service.objects.get(pk=create_service(admin, department, subcategory, QUESTIONS).json()["id"])

    wrong_choice = request_errors(service, campus, {**GOOD_ANSWERS, "format": "Leather"})
    assert "format" in wrong_choice["service_details"]

    too_few = request_errors(service, campus, {**GOOD_ANSWERS, "copies": 0})
    assert "copies" in too_few["service_details"]

    bad_date = request_errors(service, campus, {**GOOD_ANSWERS, "needed_by": "someday"})
    assert "needed_by" in bad_date["service_details"]


def test_a_service_without_questions_takes_the_common_details_only(admin, setup):
    department, subcategory, campus = setup
    service = Service.objects.get(pk=create_service(admin, department, subcategory, []).json()["id"])

    assert request_errors(service, campus, {}) == {}
