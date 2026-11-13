import pytest
from django.core.management import call_command
from rest_framework.test import APIClient

from ismp.help_content import (
    DEPARTMENT_FAQS,
    get_department_faqs,
    get_info_content,
)
from ismp.models import Department

EXPECTED_DEPARTMENTS = [
    "ICT",
    "Facilities",
    "Security",
    "Transport",
    "Student Affairs",
    "Administration",
    "HR",
    "Marketing & Communication",
    "Boarding & Pastoral",
]


def test_info_content_returns_a_dictionary():
    assert isinstance(get_info_content(), dict)


def test_department_faqs_returns_a_dictionary():
    assert isinstance(get_department_faqs(), dict)


def test_all_nine_departments_have_faqs():
    assert set(DEPARTMENT_FAQS.keys()) == set(EXPECTED_DEPARTMENTS)

    for department in EXPECTED_DEPARTMENTS:
        assert len(get_department_faqs(department)) > 0


def test_each_department_faq_has_a_question_and_answer():
    for faqs in get_department_faqs().values():
        for faq in faqs:
            assert faq["question"].strip()
            assert faq["answer"].strip()


def test_unknown_info_key_returns_none():
    assert get_info_content("unknown") is None


def test_unknown_department_returns_none():
    assert get_department_faqs("Unknown Department") is None


def test_request_service_help_content_exists():
    content = get_info_content("request-service")

    assert content is not None
    assert content["title"] == "Request a Service"
    assert "text" in content
    assert "sections" in content


@pytest.mark.django_db
def test_report_incident_help_endpoint_returns_content():
    client = APIClient()

    response = client.get("/api/v1/help/report-incident/")

    assert response.status_code == 200

    data = response.json()
    assert data["title"] == "Report an Incident"
    assert "text" in data
    assert "sections" in data


@pytest.mark.django_db
def test_request_service_help_endpoint_returns_content():
    client = APIClient()

    response = client.get("/api/v1/help/request-service/")

    assert response.status_code == 200

    data = response.json()
    assert data["title"] == "Request a Service"
    assert "text" in data
    assert "sections" in data


@pytest.mark.django_db
def test_unknown_help_key_returns_404():
    client = APIClient()

    response = client.get("/api/v1/help/unknown/")

    assert response.status_code == 404
    assert response.json()["detail"] == "Help content not found."


@pytest.mark.django_db
def test_help_index_lists_every_entry():
    client = APIClient()

    response = client.get("/api/v1/help/")

    assert response.status_code == 200

    data = response.json()
    assert "report-incident" in data
    assert "request-service" in data


@pytest.mark.django_db
def test_department_faqs_endpoint_returns_all_departments():
    for name in EXPECTED_DEPARTMENTS:
        Department.objects.create(name=name)
    call_command("seed_department_faqs")
    client = APIClient()

    response = client.get("/api/v1/faqs/")

    assert response.status_code == 200

    data = response.json()
    assert set(data.keys()) == set(EXPECTED_DEPARTMENTS)