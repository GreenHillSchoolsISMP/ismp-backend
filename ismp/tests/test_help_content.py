import pytest
from rest_framework.test import APIClient

from ismp.help_content import (
    get_department_faqs,
    get_info_content,
)


def test_info_content_returns_a_dictionary():
    assert isinstance(get_info_content(), dict)


def test_department_faqs_returns_a_dictionary():
    assert isinstance(get_department_faqs(), dict)


def test_unknown_info_key_returns_none():
    assert get_info_content("unknown") is None


def test_unknown_department_returns_none():
    assert get_department_faqs("Unknown Department") is None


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
def test_unknown_help_key_returns_404():
    client = APIClient()

    response = client.get("/api/v1/help/unknown/")

    assert response.status_code == 404
    assert response.json()["detail"] == "Help content not found."