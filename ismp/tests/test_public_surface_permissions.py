"""Everything the public report page and its shared form read.

With `ISMP_AUTH_ENFORCED` on, `ISMPBearerRequired` is the default permission
class, so a content view that forgets `AllowAny` answers 401 to a visitor who
is not signed in and the public page breaks. These tests pin the whole public
surface rather than only the endpoints reported from production.
"""

import pytest
from rest_framework.test import APIClient

from ismp.models import Campus, Category, Department, Subcategory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def enforcement_on(settings):
    settings.ISMP_AUTH_ENFORCED = True


@pytest.fixture
def catalogue():
    department = Department.objects.create(name="ICT Department")
    Campus.objects.create(name="Main Campus")
    category = Category.objects.create(name="Hardware", department=department)
    subcategory = Subcategory.objects.create(
        category=category, name="Laptop", priority="P3", sla="24 hours"
    )
    return {"department": department, "subcategory": subcategory}


def test_department_cards_load_for_a_visitor(catalogue):
    response = APIClient().get("/api/v1/departments/")

    assert response.status_code == 200


def test_department_faqs_load_for_a_visitor(catalogue):
    """The "About the system" panel's Questions section reads this."""
    response = APIClient().get("/api/v1/faqs/")

    assert response.status_code == 200
    assert response.json()["ICT"]


def test_campuses_load_for_a_visitor(catalogue):
    response = APIClient().get("/api/v1/campuses/")

    assert response.status_code == 200


def test_department_subcategories_load_for_a_visitor(catalogue):
    department = catalogue["department"]

    response = APIClient().get(
        f"/api/v1/departments/{department.pk}/subcategories/"
    )

    assert response.status_code == 200
    assert [row["name"] for row in response.json()] == ["Laptop"]


def test_incident_title_options_load_for_a_visitor(catalogue):
    subcategory = catalogue["subcategory"]

    response = APIClient().get(
        f"/api/v1/incident-title-options/?subcategory={subcategory.pk}"
    )

    assert response.status_code == 200


def test_attachment_rules_load_for_a_visitor():
    response = APIClient().get("/api/v1/attachments/rules/")

    assert response.status_code == 200


def test_app_info_loads_for_a_visitor():
    """The public page reads the feature switches before anyone signs in."""
    response = APIClient().get("/api/v1/app-info/")

    assert response.status_code == 200
    assert response.json()["features"]["public_identity_check"] is True


def test_ticket_tracking_is_reachable_for_a_visitor():
    response = APIClient().get("/api/v1/tickets/track/INC-19700101-0001/")

    # Reaching the lookup at all proves the permission check passed.
    assert response.status_code == 404


def test_ticket_tracking_verification_is_reachable_for_a_visitor():
    response = APIClient().post(
        "/api/v1/tickets/track/verify/", {}, format="json"
    )

    assert response.status_code == 400


def test_catalogue_writes_stay_closed_to_a_visitor(catalogue):
    department = catalogue["department"]

    assert (
        APIClient().post(
            "/api/v1/departments/", {"name": "New Team"}, format="json"
        ).status_code
        in (401, 403)
    )
    assert (
        APIClient().delete(
            f"/api/v1/departments/{department.pk}/"
        ).status_code
        in (401, 403)
    )


def test_staff_endpoints_stay_closed_to_a_visitor():
    assert APIClient().get("/api/v1/profile/").status_code in (401, 403)
