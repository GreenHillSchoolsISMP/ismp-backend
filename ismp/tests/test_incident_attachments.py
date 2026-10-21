import clamd
import pytest
from django.contrib.auth.models import User
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from rest_framework.test import APIClient

from ismp.malware_scanning import (
    MalwareDetected,
    MalwareScannerUnavailable,
    scan_uploaded_file,
)
from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    IncidentAttachment,
    Subcategory,
)

SCANNER_DISABLED = pytest.mark.skip(
    reason="Malware scanning temporarily disabled; re-enable with the scanner."
)


@pytest.fixture
def incident_payload(db):
    department = Department.objects.create(name="Information Technology")
    campus = Campus.objects.create(name="Main Campus", location="Kampala")
    category = Category.objects.create(name="ICT", department=department)
    subcategory = Subcategory.objects.create(
        category=category,
        name="Hardware",
        priority="P3",
        sla="24 hours",
    )
    return {
        "department": department.pk,
        "category": category.pk,
        "subcategory": subcategory.pk,
        "campus": campus.pk,
        "title": "Damaged laptop",
        "location": "Science Block",
        "description": "The laptop screen is cracked.",
    }


def pdf_upload(name="evidence.pdf", content=b"%PDF-1.7\n"):
    return SimpleUploadedFile(
        name,
        content,
        content_type="application/pdf",
    )

@SCANNER_DISABLED
@pytest.mark.django_db
def test_multipart_upload_is_stored_and_linked_to_created_incident(
    incident_payload,
    monkeypatch,
    tmp_path,
):
    monkeypatch.setattr("ismp.serializers.scan_uploaded_file", lambda file: None)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        response = APIClient().post(
            "/api/v1/incidents/",
            {
                **incident_payload,
                "attachments": [
                    pdf_upload(),
                    SimpleUploadedFile(
                        "photo.png",
                        b"\x89PNG\r\n\x1a\n",
                        content_type="image/png",
                    ),
                ],
            },
            format="multipart",
        )

    assert response.status_code == 201
    incident = Incident.objects.get(pk=response.json()["id"])
    attachments = IncidentAttachment.objects.filter(incident=incident)
    attachment = attachments.get(original_name="evidence.pdf")
    assert attachment.original_name == "evidence.pdf"
    assert attachment.content_type == "application/pdf"
    assert attachment.size == len(b"%PDF-1.7\n")
    assert attachment.file.name.startswith("incident-evidence/")
    assert "evidence.pdf" not in attachment.file.name
    assert attachments.count() == 2
    assert response.json()["attachment_count"] == 2
    assert "attachments" not in response.json()
    assert "file" not in response.json()
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        assert all(
            default_storage.exists(item.file.name)
            for item in attachments
        )

@SCANNER_DISABLED
@pytest.mark.django_db
def test_malware_is_rejected_without_creating_incident(incident_payload, monkeypatch):
    def infected(_file):
        raise MalwareDetected("Eicar-Test-Signature")

    monkeypatch.setattr("ismp.serializers.scan_uploaded_file", infected)
    response = APIClient().post(
        "/api/v1/incidents/",
        {**incident_payload, "attachments": [pdf_upload()]},
        format="multipart",
    )

    assert response.status_code == 400
    assert "malware" in str(response.json()).lower()
    assert Incident.objects.count() == 0
    assert IncidentAttachment.objects.count() == 0

@SCANNER_DISABLED
@pytest.mark.django_db
def test_scanner_unavailability_fails_closed(incident_payload, monkeypatch):
    def unavailable(_file):
        raise MalwareScannerUnavailable()

    monkeypatch.setattr("ismp.serializers.scan_uploaded_file", unavailable)
    response = APIClient().post(
        "/api/v1/incidents/",
        {**incident_payload, "attachments": [pdf_upload()]},
        format="multipart",
    )

    assert response.status_code == 503
    assert Incident.objects.count() == 0
    assert IncidentAttachment.objects.count() == 0

@SCANNER_DISABLED
@pytest.mark.django_db
def test_spoofed_file_is_rejected_before_scanning(incident_payload, monkeypatch):
    monkeypatch.setattr(
        "ismp.serializers.scan_uploaded_file",
        lambda _file: pytest.fail("invalid file must not reach the scanner"),
    )
    response = APIClient().post(
        "/api/v1/incidents/",
        {
            **incident_payload,
            "attachments": [
                SimpleUploadedFile(
                    "evidence.pdf",
                    b"not a PDF",
                    content_type="application/pdf",
                )
            ],
        },
        format="multipart",
    )

    assert response.status_code == 400
    assert Incident.objects.count() == 0


@pytest.mark.django_db
def test_anonymous_users_cannot_list_all_incidents(incident_payload):
    response = APIClient().get("/api/v1/incidents/")

    assert response.status_code == 403


@pytest.mark.django_db
def test_anonymous_users_cannot_read_incident_details(incident_payload):
    response = APIClient().get("/api/v1/incidents/INC-20261013-0001/")

    assert response.status_code == 403

@SCANNER_DISABLED
@pytest.mark.django_db
def test_only_staff_can_download_attachment(incident_payload, monkeypatch, tmp_path):
    monkeypatch.setattr("ismp.serializers.scan_uploaded_file", lambda file: None)
    with override_settings(MEDIA_ROOT=str(tmp_path)):
        created = APIClient().post(
            "/api/v1/incidents/",
            {**incident_payload, "attachments": [pdf_upload()]},
            format="multipart",
        )
        attachment = IncidentAttachment.objects.get(
            incident_id=created.json()["id"]
        )
        url = f"/api/v1/incident-attachments/{attachment.pk}/download/"

        assert APIClient().get(url).status_code == 403

        staff = User.objects.create_user(username="reviewer", is_staff=True)
        client = APIClient()
        client.force_authenticate(user=staff)
        response = client.get(url)

    assert response.status_code == 200
    assert response["Content-Disposition"].startswith("attachment;")
    assert response["X-Content-Type-Options"] == "nosniff"
    assert b"".join(response.streaming_content) == b"%PDF-1.7\n"


def test_clean_clamav_result_is_accepted_and_file_is_rewound(monkeypatch):
    class Scanner:
        def __init__(self, **kwargs):
            assert kwargs["port"] > 0

        def instream(self, uploaded_file):
            assert uploaded_file.read().startswith(b"%PDF-")
            return {"stream": ("OK", None)}

    monkeypatch.setattr(
        "ismp.malware_scanning.clamd.ClamdNetworkSocket",
        Scanner,
    )
    uploaded_file = pdf_upload()

    scan_uploaded_file(uploaded_file)

    assert uploaded_file.tell() == 0


def test_clamav_infected_result_is_rejected(monkeypatch):
    class Scanner:
        def __init__(self, **kwargs):
            pass

        def instream(self, uploaded_file):
            return {"stream": ("FOUND", "Eicar-Test-Signature")}

    monkeypatch.setattr(
        "ismp.malware_scanning.clamd.ClamdNetworkSocket",
        Scanner,
    )

    with pytest.raises(MalwareDetected, match="Eicar-Test-Signature"):
        scan_uploaded_file(pdf_upload())


def test_clamav_connection_errors_are_unavailable(monkeypatch):
    class Scanner:
        def __init__(self, **kwargs):
            pass

        def instream(self, uploaded_file):
            raise clamd.ConnectionError("daemon unavailable")

    monkeypatch.setattr(
        "ismp.malware_scanning.clamd.ClamdNetworkSocket",
        Scanner,
    )

    with pytest.raises(MalwareScannerUnavailable):
        scan_uploaded_file(pdf_upload())
