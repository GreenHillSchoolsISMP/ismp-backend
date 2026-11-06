
import json

import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Service,
    ServiceCategory,
    ServiceRequestAttachment,
    ServiceRequest,
)

SCANNER_DISABLED = pytest.mark.skip(
    reason="Malware scanning temporarily disabled; re-enable with the scanner."
)


@pytest.fixture(autouse=True)
def temporary_media_root(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)


VALID_REQUEST_FORM = {
    "title": "New staff hardware request",
    "service_location": "ICT Office, Main Campus",
    "urgency": "MEDIUM",
    "business_justification": "Required for a newly appointed staff member.",
}


def make_pdf(name="evidence.pdf", content=b"%PDF-1.7\nTest document"):
    return SimpleUploadedFile(
        name,
        content,
        content_type="application/pdf",
    )

def create_service_and_campus(form_fields=None):
    """Create the service and campus required for a service request."""
    department = Department.objects.create(
        name="ICT Services",
        description="Technology support",
    )

    category = ServiceCategory.objects.create(
        name="Hardware Support",
        description="Hardware-related services",
    )

    service = Service.objects.create(
        name="New staff hardware provisioning",
        description="Request hardware for a new staff member.",
        category=category,
        department=department,
        approval_person="Line Manager",
        fulfilment_target="2-5 business days",
        form_fields=form_fields or [],
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Test location",
    )

    return service, campus

@pytest.mark.django_db
def test_service_request_upload_stores_attachment():
    service, campus = create_service_and_campus()
    client = APIClient()

    response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement laptop",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
            "attachments": [make_pdf()],
        },
        format="multipart",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )
    attachment = ServiceRequestAttachment.objects.get(ticket=ticket)

    assert attachment.original_name == "evidence.pdf"
    assert attachment.content_type == "application/pdf"
    assert attachment.size > 0
    assert attachment.file.name.startswith("service-request-evidence/")
    assert attachment.file.storage.exists(attachment.file.name)
    assert attachment.form_field_key == ""
    assert response.data["attachment_details"][0]["form_field_key"] == ""


@pytest.mark.django_db
def test_service_request_upload_links_file_to_form_field_and_returns_it():
    service, campus = create_service_and_campus(
        form_fields=[
            {
                "key": "proof",
                "label": "Proof document",
                "type": "file",
                "required": True,
            }
        ]
    )
    requester = get_user_model().objects.create_user(
        username="field_attachment_requester",
    )
    client = APIClient()
    client.force_authenticate(user=requester)

    response = client.post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request with a file-field answer",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
            "service_details": json.dumps({}),
            "field_attachments[proof]": [make_pdf("proof.pdf")],
        },
        format="multipart",
    )

    assert response.status_code == 201, response.data
    ticket = ServiceRequest.objects.get(ticketNumber=response.data["ticketNumber"])
    attachment = ServiceRequestAttachment.objects.get(ticket=ticket)
    assert attachment.form_field_key == "proof"
    assert response.data["service_details"]["proof"] == "proof.pdf"
    assert response.data["attachment_details"][0]["form_field_key"] == "proof"

    listed = client.get(
        f"/api/v1/tickets/{ticket.ticketNumber}/attachments/"
    )
    assert listed.status_code == 200
    assert listed.data["attachments"][0]["form_field_key"] == "proof"


@pytest.mark.django_db
def test_service_request_accepts_multiple_files_for_one_form_field():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "proof", "type": "file", "required": True}
        ]
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Multiple file-field uploads",
            **VALID_REQUEST_FORM,
            "field_attachments[proof]": [
                make_pdf("proof-a.pdf"),
                make_pdf("proof-b.pdf"),
            ],
        },
        format="multipart",
    )

    assert response.status_code == 201, response.data
    attachments = ServiceRequestAttachment.objects.all()
    assert attachments.count() == 2
    assert set(attachments.values_list("form_field_key", flat=True)) == {
        "proof"
    }
    assert response.data["service_details"]["proof"] == [
        "proof-a.pdf",
        "proof-b.pdf",
    ]


@pytest.mark.django_db
def test_service_request_rejects_unknown_file_field_key():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "proof", "type": "file", "required": False}
        ]
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Unknown file field",
            **VALID_REQUEST_FORM,
            "field_attachments[unknown]": [make_pdf()],
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert "field_attachments" in response.data
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_service_request_rejects_files_for_non_file_fields():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "requester_name", "type": "text", "required": False}
        ]
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Non-file field upload",
            **VALID_REQUEST_FORM,
            "field_attachments[requester_name]": [make_pdf()],
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert "field_attachments" in response.data
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_service_request_requires_a_file_for_required_file_field():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "proof", "label": "Proof document", "type": "file"}
        ]
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Missing required file",
            **VALID_REQUEST_FORM,
            "service_details": json.dumps({"proof": "proof.pdf"}),
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert response.data["service_details"]["proof"] == [
        "Upload a file for Proof document."
    ]
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_service_request_applies_file_validation_to_field_uploads():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "proof", "type": "file", "required": False}
        ]
    )
    invalid_pdf = SimpleUploadedFile(
        "proof.pdf",
        b"Not a PDF",
        content_type="application/pdf",
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Invalid file",
            **VALID_REQUEST_FORM,
            "field_attachments[proof]": [invalid_pdf],
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert "field_attachments" in response.data
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_service_request_enforces_attachment_count_across_generic_and_fields():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "proof", "type": "file", "required": False}
        ]
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Too many files",
            **VALID_REQUEST_FORM,
            "attachments": [make_pdf(f"generic-{index}.pdf") for index in range(3)],
            "field_attachments[proof]": [
                make_pdf(f"proof-{index}.pdf") for index in range(3)
            ],
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert "field_attachments" in response.data
    assert ServiceRequest.objects.count() == 0


@pytest.mark.django_db
def test_legacy_filename_and_generic_file_are_linked_when_unambiguous():
    service, campus = create_service_and_campus(
        form_fields=[
            {"key": "proof", "type": "file", "required": True}
        ]
    )

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Legacy file upload",
            **VALID_REQUEST_FORM,
            "service_details": json.dumps({"proof": "proof.pdf"}),
            "attachments": [make_pdf("proof.pdf")],
        },
        format="multipart",
    )

    assert response.status_code == 201, response.data
    attachment = ServiceRequestAttachment.objects.get()
    assert attachment.form_field_key == "proof"
    assert response.data["attachment_details"][0]["form_field_key"] == "proof"


@pytest.mark.django_db
def test_service_request_rejects_spoofed_attachment():
    client = APIClient()

    fake_pdf = SimpleUploadedFile(
        "evidence.pdf",
        b"This is not a real PDF",
        content_type="application/pdf",
    )

    response = client.post(
        "/api/v1/services/",
        {
            "category": "ICT",
            "description": "Request a replacement laptop",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
            "attachments": [fake_pdf],
        },
        format="multipart",
    )

    assert response.status_code == 400, response.data

    assert not ServiceRequest.objects.filter(
        description="Request a replacement laptop",
        ticket_type="SERVICE",
    ).exists()

    assert ServiceRequestAttachment.objects.count() == 0

@SCANNER_DISABLED
@pytest.mark.django_db
def test_service_request_rejects_upload_when_scanner_unavailable(monkeypatch):
    from ismp.malware_scanning import MalwareScannerUnavailable

    def unavailable_scanner(uploaded_file):
        raise MalwareScannerUnavailable()

    monkeypatch.setattr(
        "ismp.serializers.scan_uploaded_file",
        unavailable_scanner,
    )

    service, campus = create_service_and_campus()

    response = APIClient().post(
        "/api/v1/services/",
        {   
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement laptop",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
            "attachments": [make_pdf()],
        },
        format="multipart",
    )

    assert response.status_code == 503, response.data

    assert not ServiceRequest.objects.filter(
        description="Request a replacement laptop",
        ticket_type="SERVICE",
    ).exists()

    assert ServiceRequestAttachment.objects.count() == 0


def create_service_attachment():
    """Create a service request with one safe test attachment."""
    # Create the service and campus before using their IDs.
    service, campus = create_service_and_campus()

    response = APIClient().post(
        "/api/v1/services/",
        {
            "service": service.id,
            "campus": campus.id,
            "category": "ICT",
            "description": "Request a replacement laptop",
            "reportedBy": "Test User",
            **VALID_REQUEST_FORM,
            "attachments": [make_pdf()],
        },
        format="multipart",
    )

    assert response.status_code == 201, response.data

    ticket = ServiceRequest.objects.get(
        ticketNumber=response.data["ticketNumber"],
    )

    return ServiceRequestAttachment.objects.get(ticket=ticket)


@pytest.mark.django_db
def test_anonymous_user_cannot_download_service_attachment():
    attachment = create_service_attachment()

    response = APIClient().get(
        f"/api/v1/service-request-attachments/{attachment.pk}/download/"
    )

    assert response.status_code in (401, 403)

@pytest.mark.django_db
def test_regular_user_cannot_download_service_attachment():
    attachment = create_service_attachment()

    user_model = get_user_model()

    user = user_model.objects.create_user(
        username="regular_test_user",
        password="Test-password-123!",
    )

    client = APIClient()
    client.force_authenticate(user=user)

    response = client.get(
        f"/api/v1/service-request-attachments/{attachment.pk}/download/"
    )

    assert response.status_code == 404

@pytest.mark.django_db
def test_admin_can_download_service_attachment():
    attachment = create_service_attachment()

    user_model = get_user_model()

    admin = user_model.objects.create_superuser(
        username="admin_test_user",
        email="admin@example.com",
        password="Test-password-123!",
    )

    client = APIClient()
    client.force_authenticate(user=admin)

    response = client.get(
        f"/api/v1/service-request-attachments/{attachment.pk}/download/"
    )

    assert response.status_code == 200
    assert response["Content-Type"] == "application/octet-stream"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "attachment" in response["Content-Disposition"]

    downloaded_content = b"".join(response.streaming_content)

    assert downloaded_content.startswith(b"%PDF-")
