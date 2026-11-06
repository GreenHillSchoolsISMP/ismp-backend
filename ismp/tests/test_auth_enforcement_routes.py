import pytest
from django.test import override_settings
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Department, Subcategory


PUBLIC_GETS = [
    "/api/v1/departments/",
    "/api/v1/departments/999999/",
    "/api/v1/service-categories/",
    "/api/v1/categories/",
    "/api/v1/categories/1/subcategories/",
    "/api/v1/campuses/",
    "/api/v1/incident-title-options/?subcategory=1",
    "/api/v1/attachments/rules/",
    "/api/v1/tickets/track/INC-20260101-0001/",
    "/api/v1/services/",
    "/api/v1/services/999999/",
    "/api/v1/help/",
    "/api/v1/help/not-a-content-key/",
    "/api/v1/faqs/",
    "/api/v1/faqs/popular/",
    "/api/v1/departments/popular/",
    "/api/v1/departments/999999/subcategories/",
    "/api/v1/app-info/",
]

PROTECTED_REQUESTS = [
    ("POST", "/api/v1/departments/"),
    ("PATCH", "/api/v1/departments/999999/"),
    ("POST", "/api/v1/service-categories/"),
    ("PATCH", "/api/v1/service-categories/999999/"),
    ("POST", "/api/v1/categories/"),
    ("PATCH", "/api/v1/categories/999999/"),
    ("POST", "/api/v1/categories/1/subcategories/"),
    ("PATCH", "/api/v1/subcategories/999999/"),
    ("GET", "/api/v1/incidents/"),
    ("GET", "/api/v1/incidents/history/"),
    ("GET", "/api/v1/incidents/INC-20260101-0001/"),
    ("GET", "/api/v1/incident-attachments/999999/download/"),
    ("GET", "/api/v1/service-request-attachments/999999/download/"),
    ("POST", "/api/v1/services/"),
    ("PUT", "/api/v1/services/999999/"),
    ("GET", "/api/v1/services/REQ-20260101-0001/"),
    ("GET", "/api/v1/service-requests/"),
    ("GET", "/api/v1/service-requests/REQ-20260101-0001/"),
    ("GET", "/api/v1/tickets/INC-20260101-0001/progress/"),
    ("GET", "/api/v1/tickets/INC-20260101-0001/updates/"),
    ("GET", "/api/v1/tickets/INC-20260101-0001/attachments/"),
    (
        "GET",
        "/api/v1/tickets/INC-20260101-0001/attachments/1/download-link/",
    ),
    ("GET", "/api/v1/ticket-attachments/download/invalid-token/"),
    ("GET", "/api/v1/profile/"),
    ("GET", "/api/v1/profile/roles/"),
    ("GET", "/api/v1/profile/settings/"),
    ("GET", "/api/v1/profile/password/"),
    ("GET", "/api/v1/profile/sessions/"),
    ("DELETE", "/api/v1/profile/sessions/999999/"),
    ("GET", "/api/v1/notifications/"),
    ("POST", "/api/v1/notifications/read-all/"),
    ("POST", "/api/v1/notifications/clear/"),
    ("POST", "/api/v1/notifications/999999/read/"),
    ("GET", "/api/v1/tickets/"),
    ("GET", "/api/v1/tickets/bin/"),
    ("POST", "/api/v1/tickets/INC-20260101-0001/delete/"),
    ("GET", "/api/v1/routing-rules/"),
    ("GET", "/api/v1/routing-rules/999999/"),
    ("GET", "/api/v1/sla-targets/"),
    ("GET", "/api/v1/sla-targets/999999/"),
    ("GET", "/api/v1/sla-config/"),
    ("GET", "/api/v1/sla-config/default-targets/"),
    ("GET", "/api/v1/sla-config/working-hours/"),
    ("GET", "/api/v1/sla-config/holidays/"),
    ("GET", "/api/v1/sla-config/holidays/999999/"),
    ("GET", "/api/v1/technician/queue/"),
    ("GET", "/api/v1/technician/queue/summary/"),
    ("GET", "/api/v1/technician/tickets/search/"),
    ("GET", "/api/v1/technician/tickets/export/"),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/status/"),
    (
        "GET",
        "/api/v1/technician/tickets/INC-20260101-0001/assign-to-me/",
    ),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/accept/"),
    (
        "GET",
        "/api/v1/technician/tickets/INC-20260101-0001/eligible-technicians/",
    ),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/reassign/"),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/priority/"),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/transfer/"),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/notes/"),
    ("GET", "/api/v1/technician/tickets/INC-20260101-0001/requisitions/"),
    ("GET", "/api/v1/technician/requisitions/pending/"),
    ("GET", "/api/v1/technician/requisitions/999999/decision/"),
    ("GET", "/api/v1/technician/sla-escalations/"),
    ("GET", "/api/v1/technician/availability/"),
    ("GET", "/api/v1/technician/sla-escalations/999999/acknowledge/"),
    ("GET", "/api/v1/procurement/capital/"),
    ("GET", "/api/v1/rcas/"),
    ("GET", "/api/v1/rcas/999999/"),
    ("GET", "/api/v1/rcas/999999/submit/"),
    ("GET", "/api/v1/rcas/999999/sign-off/"),
    ("GET", "/api/v1/rcas/999999/return/"),
    ("GET", "/api/v1/reports/executive/"),
    ("GET", "/api/v1/reports/department/"),
    ("POST", "/api/v1/departments/999999/services/"),
    ("POST", "/api/v1/departments/popular/"),
]


@pytest.fixture
def incident_payload(db):
    department = Department.objects.create(name="Public API department")
    campus = Campus.objects.create(name="Public API campus")
    category = Category.objects.create(
        name="Public API category",
        department=department,
    )
    subcategory = Subcategory.objects.create(
        category=category,
        name="Public API subcategory",
        priority="P3",
        sla="24 hours",
    )
    return {
        "department": department.pk,
        "category": category.pk,
        "subcategory": subcategory.pk,
        "campus": campus.pk,
        "title": "Public API test incident",
        "location": "Library",
        "description": "A test incident submitted without signing in.",
    }


@pytest.mark.django_db
@pytest.mark.parametrize("auth_enforced", [False, True])
@pytest.mark.parametrize("path", PUBLIC_GETS)
def test_public_get_endpoints_remain_open(path, auth_enforced):
    with override_settings(ISMP_AUTH_ENFORCED=auth_enforced):
        response = APIClient().get(path)

    assert response.status_code not in {401, 403}, (
        f"{path} returned {response.status_code} with "
        f"ISMP_AUTH_ENFORCED={auth_enforced}"
    )


@pytest.mark.django_db
@pytest.mark.parametrize("auth_enforced", [False, True])
@pytest.mark.parametrize(
    "path",
    ["/api/v1/incidents/", "/api/v1/public/incidents/"],
)
def test_public_incident_submission_remains_open(
    path, auth_enforced, incident_payload
):
    with override_settings(ISMP_AUTH_ENFORCED=auth_enforced):
        response = APIClient().post(path, incident_payload, format="json")

    assert response.status_code == 201


@pytest.mark.django_db
@pytest.mark.parametrize("auth_enforced", [False, True])
def test_public_tracking_verification_is_open(auth_enforced):
    with override_settings(ISMP_AUTH_ENFORCED=auth_enforced):
        response = APIClient().post(
            "/api/v1/tickets/track/verify/",
            {},
            format="json",
        )

    assert response.status_code == 400


@pytest.mark.django_db
@pytest.mark.parametrize("auth_enforced", [False, True])
def test_sso_token_exchange_is_open(auth_enforced):
    with override_settings(ISMP_AUTH_ENFORCED=auth_enforced):
        response = APIClient().post("/api/v1/auth/token/", {}, format="json")

    assert response.status_code not in {401, 403}


@pytest.mark.django_db
@pytest.mark.parametrize("method,path", PROTECTED_REQUESTS)
def test_protected_endpoints_require_authentication_when_enforced(method, path):
    with override_settings(ISMP_AUTH_ENFORCED=True):
        response = APIClient().generic(
            method,
            path,
            data={},
            content_type="application/json",
        )

    assert response.status_code == 401, (
        f"{method} {path} returned {response.status_code} without a token"
    )


@pytest.mark.django_db
@pytest.mark.parametrize("auth_enforced,expected_status", [(False, 400), (True, 401)])
def test_service_submission_switch_preserves_unenforced_behavior(
    auth_enforced, expected_status
):
    with override_settings(ISMP_AUTH_ENFORCED=auth_enforced):
        response = APIClient().post("/api/v1/services/", {}, format="json")

    assert response.status_code == expected_status
