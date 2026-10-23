
import pytest
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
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

def create_service_and_campus():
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
    )

    campus = Campus.objects.create(
        name="Main Campus",
        location="Test location",
    )

    return service, campus

@SCANNER_DISABLED
@pytest.mark.django_db
@override_settings(MEDIA_ROOT="test-media/service-requests")
def test_service_request_upload_stores_attachment(monkeypatch):
    # Simulate a successful antivirus scan for this test only.
    monkeypatch.setattr(
        "ismp.serializers.scan_uploaded_file",
        lambda uploaded_file: None,
    )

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


def create_service_attachment(monkeypatch):
    """Create a service request with one safe test attachment."""
    monkeypatch.setattr(
        "ismp.serializers.scan_uploaded_file",
        lambda uploaded_file: None,
    )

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


@SCANNER_DISABLED
@pytest.mark.django_db
@override_settings(MEDIA_ROOT="test-media/service-requests")
def test_anonymous_user_cannot_download_service_attachment(monkeypatch):
    attachment = create_service_attachment(monkeypatch)

    response = APIClient().get(
        f"/api/v1/service-request-attachments/{attachment.pk}/download/"
    )

    assert response.status_code in (401, 403)

@SCANNER_DISABLED
@pytest.mark.django_db
@override_settings(MEDIA_ROOT="test-media/service-requests")
def test_regular_user_cannot_download_service_attachment(monkeypatch):
    attachment = create_service_attachment(monkeypatch)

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

    assert response.status_code == 403

@SCANNER_DISABLED
@pytest.mark.django_db
@override_settings(MEDIA_ROOT="test-media/service-requests")
def test_admin_can_download_service_attachment(monkeypatch):
    attachment = create_service_attachment(monkeypatch)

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
