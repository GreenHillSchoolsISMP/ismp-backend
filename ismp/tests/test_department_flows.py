"""Where a department appears: the incident flow, the service flow, or neither.

A department can be kept only for its FAQs. It then gets no categories and the
two request flows do not offer it.
"""

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import Category, Department, DepartmentFaq, ServiceCategory

pytestmark = pytest.mark.django_db

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class JsonClient(APIClient):
    default_format = "json"


@pytest.fixture
def admin():
    client = JsonClient()
    client.force_authenticate(User.objects.create_user("flows-admin", is_staff=True))
    return client


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def add(admin, name, **flags):
    response = admin.post(reverse("department-list"), {"name": name, "short_name": name[:4], **flags})
    assert response.status_code == 201, response.content
    return Department.objects.get(pk=response.json()["id"])


def test_a_department_is_in_both_flows_unless_told_otherwise(admin):
    department = add(admin, "Library")

    assert department.offers_incidents and department.offers_services
    assert Category.objects.filter(department=department).count() == 1
    assert ServiceCategory.objects.filter(department=department).count() == 1


def test_a_department_kept_only_for_faqs_gets_no_categories(admin):
    department = add(admin, "Handbook", offers_incidents=False, offers_services=False)

    assert not department.offers_incidents
    assert not department.offers_services
    assert not Category.objects.filter(department=department).exists()
    assert not ServiceCategory.objects.filter(department=department).exists()

    # It still exists for everything else: it is listed, and can hold FAQs.
    listed = {row["name"]: row for row in admin.get(reverse("department-list")).json()}
    assert listed["Handbook"]["offers_incidents"] is False
    assert listed["Handbook"]["offers_services"] is False
    DepartmentFaq.objects.create(department=department, question="Where is it?", answer="Here.")
    assert department.department_faqs.count() == 1


def test_a_department_can_be_in_one_flow_only(admin):
    incidents_only = add(admin, "Gate", offers_services=False)
    services_only = add(admin, "Print Shop", offers_incidents=False)

    assert Category.objects.filter(department=incidents_only).exists()
    assert not ServiceCategory.objects.filter(department=incidents_only).exists()
    assert ServiceCategory.objects.filter(department=services_only).exists()
    assert not Category.objects.filter(department=services_only).exists()


def test_a_form_upload_that_leaves_the_boxes_out_keeps_both_on(admin):
    """A missing form box must not read as "off"."""
    response = admin.post(
        reverse("department-list"),
        {
            "name": "Chapel",
            "short_name": "Chap",
            "image": SimpleUploadedFile("c.png", PNG, content_type="image/png"),
        },
        format="multipart",
    )

    assert response.status_code == 201
    assert response.json()["offers_incidents"] is True
    assert response.json()["offers_services"] is True


def test_the_boxes_sent_in_a_form_are_honoured(admin):
    response = admin.post(
        reverse("department-list"),
        {"name": "Archive", "short_name": "Arch", "offers_incidents": "false", "offers_services": "true"},
        format="multipart",
    )

    assert response.status_code == 201
    assert response.json()["offers_incidents"] is False
    assert response.json()["offers_services"] is True


def test_turning_a_flow_on_later_gives_it_a_starting_category(admin):
    department = add(admin, "Handbook", offers_incidents=False, offers_services=False)

    response = admin.patch(
        reverse("department-detail", args=[department.pk]), {"offers_services": True}
    )

    assert response.status_code == 200
    assert ServiceCategory.objects.filter(department=department).count() == 1
    assert not Category.objects.filter(department=department).exists()


def test_editing_details_never_adds_categories_to_an_existing_department(admin):
    """Seeded departments have categories of their own names; leave them be."""
    department = Department.objects.create(name="Transport", short_name="Trans")
    Category.objects.create(department=department, name="Bus Breakdown")
    ServiceCategory.objects.create(department=department, name="Trips")

    admin.patch(reverse("department-detail", args=[department.pk]), {"tagline": "Buses"})

    assert [c.name for c in Category.objects.filter(department=department)] == ["Bus Breakdown"]
    assert [c.name for c in ServiceCategory.objects.filter(department=department)] == ["Trips"]


def test_switching_a_flow_off_keeps_what_is_already_there(admin):
    department = add(admin, "Gym")

    admin.patch(reverse("department-detail", args=[department.pk]), {"offers_incidents": False})

    department.refresh_from_db()
    assert not department.offers_incidents
    assert Category.objects.filter(department=department).exists()
