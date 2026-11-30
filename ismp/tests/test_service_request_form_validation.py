"""Tests for service-specific request form validation."""

from types import SimpleNamespace

import pytest
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Service,
    ServiceCategory,
    ServiceRequest,
)
from ismp.serviceformvalidation import collect_service_detail_errors
from ismp.tests.signed_in import signed_in_client


def create_service(form_fields=None, service_name="New staff hardware"):
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    service = Service.objects.create(
        name=service_name,
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
        form_fields=form_fields or [],
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Kampala",
    )

    return service, campus, department


def valid_form():
    return {
        "title": "Laptop for new teacher",
        "service_location": "Block B staff room",
        "urgency": "HIGH",
        "business_justification": "The new teacher starts on Monday.",
    }


@pytest.mark.django_db
def test_service_request_requires_a_title_but_not_a_location():
    service, campus, _ = create_service()

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a laptop.",
            "reportedBy": "Test User",
        },
        format="json",
    )

    assert response.status_code == 400, response.data

    assert "title" in response.data, response.data
    assert "service_location" not in response.data

    assert "urgency" not in response.data
    assert "business_justification" not in response.data

    assert not ServiceRequest.objects.filter(ticket_type="SERVICE").exists()

@pytest.mark.django_db
def test_service_request_rejects_a_blank_title():
    service, campus, _ = create_service()

    form = valid_form()
    form["title"] = "   "
    form["service_location"] = ""

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a laptop.",
            "reportedBy": "Test User",
            **form,
        },
        format="json",
    )

    assert response.status_code == 400, response.data
    assert "title" in response.data
    assert "service_location" not in response.data


@pytest.mark.django_db
def test_service_request_rejects_unknown_urgency():
    service, campus, _ = create_service()

    form = valid_form()
    form["urgency"] = "WHENEVER"

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a laptop.",
            "reportedBy": "Test User",
            **form,
        },
        format="json",
    )

    assert response.status_code == 400, response.data
    assert "urgency" in response.data


@pytest.mark.django_db
def test_service_request_defaults_department_from_selected_service():
    service, campus, department = create_service()

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a laptop.",
            "reportedBy": "Test User",
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 201, response.data
    assert response.data["department"] == department.id

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    assert ticket.department == department
    assert ticket.title == "Laptop for new teacher"
    assert ticket.service_location == "Block B staff room"
    assert ticket.urgency == "HIGH"
    assert ticket.business_justification == (
        "The new teacher starts on Monday."
    )


@pytest.mark.django_db
def test_service_request_rejects_department_from_another_service():
    service, campus, _ = create_service()

    other_department = Department.objects.create(
        name="Facilities",
        description="Buildings and grounds",
    )

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "department": other_department.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a laptop.",
            "reportedBy": "Test User",
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 400, response.data
    assert "department" in response.data


@pytest.mark.django_db
def test_service_request_requires_declared_form_fields():
    form_fields = [
        {
            "key": "quantity",
            "label": "Quantity",
            "type": "number",
            "required": True,
        },
        {
            "key": "equipment",
            "label": "Equipment",
            "type": "select",
            "required": True,
            "options": ["Laptop", "Monitor"],
        },
    ]

    service, campus, _ = create_service(
        form_fields=form_fields,
        service_name="Equipment request",
    )

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request equipment.",
            "reportedBy": "Test User",
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 400, response.data
    assert "service_details" in response.data
    assert "quantity" in response.data["service_details"]
    assert "equipment" in response.data["service_details"]


@pytest.mark.django_db
def test_service_request_rejects_invalid_option_and_number_type():
    form_fields = [
        {
            "key": "quantity",
            "label": "Quantity",
            "type": "number",
            "required": True,
            "min": 1,
            "max": 5,
        },
        {
            "key": "equipment",
            "label": "Equipment",
            "type": "select",
            "required": True,
            "options": ["Laptop", "Monitor"],
        },
    ]

    service, campus, _ = create_service(
        form_fields=form_fields,
        service_name="Equipment request",
    )

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request equipment.",
            "reportedBy": "Test User",
            "service_details": {
                "quantity": "many",
                "equipment": "Printer",
            },
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 400, response.data

    detail_errors = response.data["service_details"]
    assert "quantity" in detail_errors
    assert "equipment" in detail_errors


@pytest.mark.django_db
def test_service_request_rejects_undeclared_service_detail_keys():
    service, campus, _ = create_service(
        form_fields=[
            {
                "key": "quantity",
                "label": "Quantity",
                "type": "number",
                "required": True,
            },
        ],
        service_name="Equipment request",
    )

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request equipment.",
            "reportedBy": "Test User",
            "service_details": {
                "quantity": 2,
                "garbage_key": "anything",
            },
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 400, response.data
    assert "garbage_key" in response.data["service_details"]
    assert "quantity" not in response.data["service_details"]


@pytest.mark.django_db
def test_service_request_accepts_valid_service_details():
    form_fields = [
        {
            "key": "quantity",
            "label": "Quantity",
            "type": "number",
            "required": True,
            "min": 1,
            "max": 5,
        },
        {
            "key": "equipment",
            "label": "Equipment",
            "type": "select",
            "required": True,
            "options": ["Laptop", "Monitor"],
        },
        {
            "key": "needed_by",
            "label": "Needed by",
            "type": "date",
            "required": False,
        },
    ]

    service, campus, _ = create_service(
        form_fields=form_fields,
        service_name="Equipment request",
    )

    service_details = {
        "quantity": 2,
        "equipment": "Laptop",
        "needed_by": "2026-11-01",
    }

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request equipment.",
            "reportedBy": "Test User",
            "service_details": service_details,
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 201, response.data
    assert response.data["service_details"] == service_details


@pytest.mark.django_db
def test_service_without_form_accepts_free_form_details():
    service, campus, _ = create_service(service_name="No form service")

    service_details = {"anything": "accepted"}

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request something.",
            "reportedBy": "Test User",
            "service_details": service_details,
            **valid_form(),
        },
        format="json",
    )

    assert response.status_code == 201, response.data
    assert response.data["service_details"] == service_details


def test_collect_errors_supports_name_instead_of_key():
    service = SimpleNamespace(
        form_fields=[
            {
                "name": "staff_name",
                "label": "Staff name",
                "type": "text",
                "required": True,
            }
        ]
    )

    assert collect_service_detail_errors(
        service,
        {"staff_name": "Alex"},
    ) == {}

    errors = collect_service_detail_errors(service, {})

    assert "staff_name" in errors


def test_collect_errors_treats_missing_required_flag_as_required():
    service = SimpleNamespace(
        form_fields=[{"key": "quantity", "type": "number"}]
    )

    assert "quantity" in collect_service_detail_errors(service, {})


def test_collect_errors_rejects_non_object_details():
    service = SimpleNamespace(form_fields=[])

    errors = collect_service_detail_errors(service, ["not", "an", "object"])

    assert "detail" in errors


def test_collect_errors_rejects_unchecked_required_checkbox():
    service = SimpleNamespace(
        form_fields=[
            {
                "key": "backed_up",
                "label": "Data backed up",
                "type": "checkbox",
                "required": True,
            }
        ]
    )

    errors = collect_service_detail_errors(service, {"backed_up": False})

    assert "backed_up" in errors


# --- "Other": a person's own answer to a dropdown or tick-list question ---


def _choice_service():
    return SimpleNamespace(
        form_fields=[
            {
                "key": "kind",
                "label": "Kind",
                "type": "select",
                "required": True,
                "options": ["General", "Garden"],
            },
            {
                "key": "items",
                "label": "Items",
                "type": "multiselect",
                "required": True,
                "options": ["Paper", "Plastic"],
            },
        ]
    )


def test_a_typed_other_answer_is_accepted_for_a_dropdown_and_a_tick_list():
    errors = collect_service_detail_errors(
        _choice_service(),
        {"kind": "Other: Old chalkboards", "items": ["Paper", "Other: Cardboard"]},
    )

    assert errors == {}


def test_a_listed_answer_still_works_and_an_unlisted_one_is_still_rejected():
    service = _choice_service()

    assert collect_service_detail_errors(
        service, {"kind": "General", "items": ["Paper"]}
    ) == {}
    errors = collect_service_detail_errors(
        service, {"kind": "Metal", "items": ["Glass"]}
    )
    assert "kind" in errors
    assert "items" in errors


@pytest.mark.parametrize("value", ["Other: ", "Other:   ", "Other", "other: x"])
def test_an_empty_or_malformed_other_answer_is_rejected(value):
    errors = collect_service_detail_errors(
        _choice_service(), {"kind": value, "items": ["Paper"]}
    )

    assert "kind" in errors


def test_an_other_answer_has_a_length_limit():
    too_long = "Other: " + "x" * 201

    errors = collect_service_detail_errors(
        _choice_service(), {"kind": too_long, "items": ["Paper"]}
    )

    assert "kind" in errors
