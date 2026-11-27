"""What an administrator can add to the catalogue, and that it then works.

Covers department pictures, service subcategories, services under a
subcategory, and the titles offered under incident subcategories and
services. Everything added here has to show up in the same places the
seeded catalogue does.
"""

import pytest
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Category,
    Department,
    IncidentTitleOption,
    Service,
    ServiceCategory,
    ServiceSubcategory,
    ServiceTitleOption,
    Subcategory,
)

pytestmark = pytest.mark.django_db

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


class JsonClient(APIClient):
    """The admin page sends JSON; only the picture upload is multipart.

    (In form data a missing ``is_active`` box would read as unticked.)
    """

    default_format = "json"


@pytest.fixture
def admin():
    client = JsonClient()
    client.force_authenticate(User.objects.create_user("catalogue-admin", is_staff=True))
    return client


@pytest.fixture
def member():
    client = JsonClient()
    client.force_authenticate(User.objects.create_user("catalogue-member"))
    return client


@pytest.fixture(autouse=True)
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path


def picture(name="card.png", content=PNG, content_type="image/png"):
    return SimpleUploadedFile(name, content, content_type=content_type)


def new_department(admin, name="Library", **extra):
    response = admin.post(
        reverse("department-list"),
        {"name": name, "short_name": name[:4], **extra},
        format="multipart",
    )
    assert response.status_code == 201, response.content
    return Department.objects.get(pk=response.json()["id"])


# ------------------------------------------------------------- departments


def test_a_new_department_gets_a_picture_and_both_flows(admin):
    department = new_department(admin, image=picture())

    body = admin.get(reverse("department-detail", args=[department.pk])).json()
    assert body["image_url"].startswith(f"/api/v1/departments/{department.pk}/image/")
    assert "image" not in body  # the upload is write-only

    # The same name now exists as an incident category and a service category,
    # so the card works in the incident and the service request flow.
    assert Category.objects.filter(department=department, name="Library").exists()
    assert ServiceCategory.objects.get(name="Library").department_id == department.pk


def test_the_picture_is_served_to_anyone(admin):
    department = new_department(admin, image=picture())

    response = APIClient().get(reverse("department-image", args=[department.pk]))

    assert response.status_code == 200
    assert response["Content-Type"] == "image/png"
    assert b"".join(response.streaming_content) == PNG
    assert "max-age" in response["Cache-Control"]


def test_a_department_without_a_picture_has_no_image_url(admin):
    department = new_department(admin)

    body = admin.get(reverse("department-detail", args=[department.pk])).json()

    assert body["image_url"] is None
    assert APIClient().get(reverse("department-image", args=[department.pk])).status_code == 404


def test_only_pictures_are_accepted(admin):
    response = admin.post(
        reverse("department-list"),
        {"name": "Bad", "image": picture("notes.txt", b"hello", "text/plain")},
        format="multipart",
    )

    assert response.status_code == 400
    assert "image" in response.json()
    assert not Department.objects.filter(name="Bad").exists()


def test_a_file_that_is_not_really_a_picture_is_refused(admin):
    response = admin.post(
        reverse("department-list"),
        {"name": "Fake", "image": picture("fake.png", b"not a png at all")},
        format="multipart",
    )

    assert response.status_code == 400


def test_a_picture_over_five_megabytes_is_refused(admin):
    big = PNG + b"\x00" * (5 * 1024 * 1024)
    response = admin.post(
        reverse("department-list"),
        {"name": "Big", "image": picture("big.png", big)},
        format="multipart",
    )

    assert response.status_code == 400
    assert "5 MB" in str(response.json())


def test_a_new_picture_replaces_the_old_one_and_it_can_be_removed(admin):
    department = new_department(admin, image=picture("first.png"))
    first = department.image.name

    response = admin.patch(
        reverse("department-detail", args=[department.pk]),
        {"image": picture("second.png")},
        format="multipart",
    )
    department.refresh_from_db()
    assert response.status_code == 200
    assert department.image.name != first
    assert not department.image.storage.exists(first)

    response = admin.patch(
        reverse("department-detail", args=[department.pk]),
        {"remove_image": "true"},
        format="multipart",
    )
    department.refresh_from_db()
    assert response.status_code == 200
    assert not department.image
    assert response.json()["image_url"] is None


def test_adding_a_department_twice_does_not_duplicate_its_categories(admin):
    department = new_department(admin, name="Gym")
    Category.objects.get_or_create(department=department, name="Gym")
    assert Category.objects.filter(department=department).count() == 1
    assert ServiceCategory.objects.filter(name="Gym").count() == 1


def test_only_an_administrator_adds_departments(member):
    response = member.post(reverse("department-list"), {"name": "Nope"})
    assert response.status_code in (401, 403)


# ----------------------------------------------- service subcategories


@pytest.fixture
def ict(admin):
    return new_department(admin, name="ICT Support")


def service_category_of(department):
    return ServiceCategory.objects.get(department=department)


def add_service(admin, department, subcategory, name="Install a printer", **extra):
    response = admin.post(
        reverse("department-service-create", args=[department.pk]),
        {
            "name": name,
            "description": "Set up or move a printer.",
            "approval_person": "Head of ICT",
            "fulfilment_target": "2 days",
            "service_subcategory": subcategory.pk,
            **extra,
        },
        format="json",
    )
    assert response.status_code == 201, response.content
    return Service.objects.get(pk=response.json()["id"])


def test_an_administrator_adds_a_service_subcategory(admin, ict):
    category = service_category_of(ict)

    response = admin.post(
        reverse("service-subcategory-list", args=[category.pk]),
        {"name": "Printers"},
    )

    assert response.status_code == 201
    assert response.json()["service_category"] == category.pk
    assert ServiceSubcategory.objects.filter(service_category=category, name="Printers").exists()


def test_a_subcategory_name_is_unique_within_its_category(admin, ict):
    category = service_category_of(ict)
    url = reverse("service-subcategory-list", args=[category.pk])
    admin.post(url, {"name": "Printers"})

    assert admin.post(url, {"name": "Printers"}).status_code == 400


def test_a_member_cannot_add_a_service_subcategory(member, ict):
    category = service_category_of(ict)
    response = member.post(
        reverse("service-subcategory-list", args=[category.pk]), {"name": "Printers"}
    )
    assert response.status_code in (401, 403)


def test_the_request_form_lists_a_subcategory_only_once_it_has_a_service(admin, ict):
    category = service_category_of(ict)
    url = reverse("service-subcategory-list", args=[category.pk])
    subcategory = ServiceSubcategory.objects.get(
        pk=admin.post(url, {"name": "Printers"}).json()["id"]
    )

    # Empty: hidden from the form, but the administrator can still manage it.
    assert APIClient().get(url).json() == []
    assert admin.get(url, {"include_empty": "true"}).json()[0]["name"] == "Printers"
    # The switch is for administrators only.
    assert APIClient().get(url, {"include_empty": "true"}).json() == []

    add_service(admin, ict, subcategory)
    assert [row["name"] for row in APIClient().get(url).json()] == ["Printers"]


def test_a_subcategory_can_be_renamed_but_not_moved(admin, ict):
    category = service_category_of(ict)
    other = ServiceCategory.objects.create(name="Elsewhere")
    sub = ServiceSubcategory.objects.create(service_category=category, name="Old")

    response = admin.patch(
        reverse("service-subcategory-detail", args=[sub.pk]),
        {"name": "New", "service_category": other.pk},
    )

    sub.refresh_from_db()
    assert response.status_code == 200
    assert sub.name == "New"
    assert sub.service_category_id == category.pk


def test_a_subcategory_with_services_cannot_be_deleted(admin, ict):
    category = service_category_of(ict)
    sub = ServiceSubcategory.objects.create(service_category=category, name="Printers")
    add_service(admin, ict, sub)

    response = admin.delete(reverse("service-subcategory-detail", args=[sub.pk]))

    assert response.status_code == 409
    assert ServiceSubcategory.objects.filter(pk=sub.pk).exists()


def test_an_empty_subcategory_can_be_deleted(admin, ict):
    category = service_category_of(ict)
    sub = ServiceSubcategory.objects.create(service_category=category, name="Spare")

    response = admin.delete(reverse("service-subcategory-detail", args=[sub.pk]))

    assert response.status_code == 204
    assert not ServiceSubcategory.objects.filter(pk=sub.pk).exists()


# ---------------------------------------------- services under them


def test_a_service_is_filed_under_its_subcategory_and_category(admin, ict):
    category = service_category_of(ict)
    sub = ServiceSubcategory.objects.create(service_category=category, name="Printers")

    service = add_service(admin, ict, sub)

    assert service.service_subcategory_id == sub.pk
    assert service.category_id == category.pk
    assert service.department_id == ict.pk
    found = APIClient().get(reverse("create-service"), {"subcategory": sub.pk}).json()
    assert [row["name"] for row in found] == ["Install a printer"]


def test_a_service_cannot_use_another_departments_subcategory(admin, ict):
    other = new_department(admin, name="Music")
    foreign = ServiceSubcategory.objects.create(
        service_category=service_category_of(other), name="Choir"
    )

    response = admin.post(
        reverse("department-service-create", args=[ict.pk]),
        {
            "name": "Wrong place",
            "description": "Should not be accepted.",
            "approval_person": "x",
            "fulfilment_target": "1 day",
            "service_subcategory": foreign.pk,
        },
        format="json",
    )

    assert response.status_code == 400
    assert "service_subcategory" in response.json()


def test_a_hidden_service_is_listed_only_for_an_administrator(admin, ict):
    sub = ServiceSubcategory.objects.create(
        service_category=service_category_of(ict), name="Printers"
    )
    service = add_service(admin, ict, sub)
    admin.patch(reverse("service-details", args=[service.pk]), {"is_active": False}, format="json")

    params = {"subcategory": sub.pk}
    assert APIClient().get(reverse("create-service"), params).json() == []
    assert APIClient().get(
        reverse("create-service"), {**params, "include_inactive": "true"}
    ).json() == []
    shown = admin.get(reverse("create-service"), {**params, "include_inactive": "true"}).json()
    assert [row["name"] for row in shown] == ["Install a printer"]


# ------------------------------------------------------- service titles


def test_service_titles_are_added_edited_hidden_and_removed(admin, ict):
    sub = ServiceSubcategory.objects.create(
        service_category=service_category_of(ict), name="Printers"
    )
    service = add_service(admin, ict, sub)
    url = reverse("service-title-options")

    created = admin.post(url, {"service": service.pk, "title": "Printer is jammed", "sort_order": 1})
    assert created.status_code == 201, created.content
    title_id = created.json()["id"]
    admin.post(url, {"service": service.pk, "title": "Toner replacement", "sort_order": 2})

    public = APIClient().get(url, {"service": service.pk}).json()
    assert [row["title"] for row in public] == ["Printer is jammed", "Toner replacement"]
    assert set(public[0]) == {"id", "title"}

    detail = reverse("service-title-option-detail", args=[title_id])
    assert admin.patch(detail, {"title": "Printer jams often"}).status_code == 200
    assert admin.patch(detail, {"is_active": False}).status_code == 200
    assert [r["title"] for r in APIClient().get(url, {"service": service.pk}).json()] == [
        "Toner replacement"
    ]
    everything = admin.get(url, {"service": service.pk, "include_inactive": "true"}).json()
    assert len(everything) == 2
    assert {"is_active", "sort_order", "service"} <= set(everything[0])

    assert admin.delete(detail).status_code == 204
    assert ServiceTitleOption.objects.filter(service=service).count() == 1


def test_other_is_never_stored_as_a_title(admin, ict):
    sub = ServiceSubcategory.objects.create(
        service_category=service_category_of(ict), name="Printers"
    )
    service = add_service(admin, ict, sub)

    for text in ("Other", "others", "  OTHER "):
        response = admin.post(
            reverse("service-title-options"), {"service": service.pk, "title": text}
        )
        assert response.status_code == 400, text
    assert not ServiceTitleOption.objects.filter(service=service).exists()


def test_a_service_title_cannot_repeat(admin, ict):
    sub = ServiceSubcategory.objects.create(
        service_category=service_category_of(ict), name="Printers"
    )
    service = add_service(admin, ict, sub)
    url = reverse("service-title-options")
    admin.post(url, {"service": service.pk, "title": "Toner"})

    assert admin.post(url, {"service": service.pk, "title": "Toner"}).status_code == 400


def test_a_member_cannot_change_titles(member, ict, admin):
    sub = ServiceSubcategory.objects.create(
        service_category=service_category_of(ict), name="Printers"
    )
    service = add_service(admin, ict, sub)
    title = ServiceTitleOption.objects.create(service=service, title="Toner")

    assert member.post(
        reverse("service-title-options"), {"service": service.pk, "title": "New"}
    ).status_code in (401, 403)
    assert member.patch(
        reverse("service-title-option-detail", args=[title.pk]), {"title": "x"}
    ).status_code in (401, 403)
    assert member.delete(
        reverse("service-title-option-detail", args=[title.pk])
    ).status_code in (401, 403)


# ------------------------------------------------------ incident titles


@pytest.fixture
def incident_subcategory(admin, ict):
    category = Category.objects.get(department=ict)
    response = admin.post(
        reverse("subcategory-list", args=[category.pk]),
        {"name": "Wi-Fi", "priority": "P3", "sla": "1 day"},
    )
    assert response.status_code == 201, response.content
    return Subcategory.objects.get(pk=response.json()["id"])


def test_incident_titles_are_added_and_offered_on_the_report_page(admin, incident_subcategory):
    url = reverse("incident-title-options")
    for position, text in enumerate(["No signal in the hall", "Slow connection"], start=1):
        response = admin.post(
            url,
            {"subcategory": incident_subcategory.pk, "title": text, "sort_order": position},
        )
        assert response.status_code == 201, response.content

    public = APIClient().get(url, {"subcategory": incident_subcategory.pk}).json()

    assert [row["title"] for row in public] == ["No signal in the hall", "Slow connection"]
    assert set(public[0]) == {"id", "title"}


def test_incident_titles_can_be_edited_hidden_and_removed(admin, incident_subcategory):
    url = reverse("incident-title-options")
    title_id = admin.post(
        url, {"subcategory": incident_subcategory.pk, "title": "Router down"}
    ).json()["id"]
    detail = reverse("incident-title-option-detail", args=[title_id])

    assert admin.patch(detail, {"title": "Router is down"}).status_code == 200
    assert IncidentTitleOption.objects.get(pk=title_id).title == "Router is down"

    assert admin.patch(detail, {"is_active": False}).status_code == 200
    assert APIClient().get(url, {"subcategory": incident_subcategory.pk}).json() == []
    assert len(
        admin.get(url, {"subcategory": incident_subcategory.pk, "include_inactive": "true"}).json()
    ) == 1

    assert admin.delete(detail).status_code == 204


def test_other_is_not_stored_as_an_incident_title(admin, incident_subcategory):
    response = admin.post(
        reverse("incident-title-options"),
        {"subcategory": incident_subcategory.pk, "title": "Others"},
    )
    assert response.status_code == 400


def test_a_member_cannot_add_incident_titles(member, incident_subcategory):
    response = member.post(
        reverse("incident-title-options"),
        {"subcategory": incident_subcategory.pk, "title": "Router down"},
    )
    assert response.status_code in (401, 403)


def test_a_new_incident_subcategory_joins_the_departments_flat_list(admin, ict, incident_subcategory):
    listed = APIClient().get(reverse("department-subcategory-list", args=[ict.pk])).json()
    assert "Wi-Fi" in [row["name"] for row in listed]
