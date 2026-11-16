"""Both ticket flows must tell users exactly which files are accepted."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from ismp.filevalidation import ALLOWED_FILE_TYPES
from ismp.tests.signed_in import signed_in_client
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Service,
    ServiceCategory,
    ServiceRequest,
    Subcategory,
)


def exe_upload():
    return SimpleUploadedFile(
        "setup.exe",
        b"MZ\x90\x00",
        content_type="application/octet-stream",
    )


def assert_lists_accepted_files(response):
    assert response.status_code == 400, response.data

    messages = " ".join(response.json()["attachments"])
    assert "Invalid file type" in messages

    for extension in ALLOWED_FILE_TYPES:
        assert extension.lstrip(".").upper() in messages


@pytest.mark.django_db
def test_incident_upload_of_unaccepted_file_lists_accepted_files():
    department = Department.objects.create(name="Information Technology")
    campus = Campus.objects.create(name="Main Campus", location="Kampala")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category,
        name="Hardware",
        priority="P3",
        sla="24 hours",
    )

    response = APIClient().post(
        "/api/v1/incidents/",
        {
            "department": department.pk,
            "category": category.pk,
            "subcategory": subcategory.pk,
            "campus": campus.pk,
            "title": "Damaged laptop",
            "location": "Science Block",
            "description": "The laptop screen is cracked.",
            "attachments": [exe_upload()],
        },
        format="multipart",
    )

    assert_lists_accepted_files(response)
    assert Incident.objects.count() == 0


@pytest.mark.django_db
def test_service_request_upload_of_unaccepted_file_lists_accepted_files():
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )
    service_category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )
    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=service_category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
    )
    campus = Campus.objects.create(name="Main Campus", location="Kampala")

    response = signed_in_client().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement laptop",
            "reportedBy": "Test User",
            "title": "New staff hardware request",
            "service_location": "ICT Office, Main Campus",
            "urgency": "MEDIUM",
            "business_justification": "Required for a new staff member.",
            "attachments": [exe_upload()],
        },
        format="multipart",
    )

    assert_lists_accepted_files(response)
    assert not ServiceRequest.objects.filter(ticket_type="SERVICE").exists()