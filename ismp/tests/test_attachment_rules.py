import pytest
from rest_framework.test import APIClient

from ismp.filevalidation import (
    ALLOWED_FILE_TYPES,
    MAX_ATTACHMENTS,
    MAX_ATTACHMENT_SIZE,
    MAX_TOTAL_ATTACHMENT_SIZE,
)

RULES_URL = "/api/v1/attachments/rules/"


@pytest.mark.django_db
def test_attachment_rules_are_public():
    response = APIClient().get(RULES_URL)

    assert response.status_code == 200, response.data


@pytest.mark.django_db
def test_attachment_rules_describe_what_the_validator_accepts():
    data = APIClient().get(RULES_URL).json()

    assert set(data["extensions"]) == set(ALLOWED_FILE_TYPES)
    assert ".pdf" in data["extensions"]
    assert ".exe" not in data["extensions"]
    assert "application/pdf" in data["mime_types"]
    assert data["max_attachments"] == MAX_ATTACHMENTS
    assert data["max_file_size_bytes"] == MAX_ATTACHMENT_SIZE
    assert data["max_total_size_bytes"] == MAX_TOTAL_ATTACHMENT_SIZE


@pytest.mark.django_db
def test_attachment_rules_accept_string_is_ready_for_a_file_input():
    data = APIClient().get(RULES_URL).json()
    accept = data["accept"].split(",")

    for extension in data["extensions"]:
        assert extension in accept
    for mime_type in data["mime_types"]:
        assert mime_type in accept


@pytest.mark.django_db
def test_attachment_rules_are_read_only():
    response = APIClient().post(RULES_URL, {}, format="json")

    assert response.status_code == 405