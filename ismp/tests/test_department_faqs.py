import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    DepartmentFaq,
    RoutingRule,
)


@pytest.fixture
def admin_client(db):
    admin = User.objects.create_user(
        username="routing-sla-admin",
        is_staff=True,
    )
    client = APIClient()
    client.force_authenticate(user=admin)
    return client


@pytest.mark.django_db
def test_routing_rules_list_requires_admin():
    response = APIClient().get("/api/v1/routing-rules/")
    assert response.status_code in (401, 403)


@pytest.mark.django_db
def test_admin_can_create_and_list_routing_rule(admin_client):
    department = Department.objects.create(name="ICT")
    category = Category.objects.create(
        name="Hardware",
        department=department,
    )
    campus = Campus.objects.create(
        name="Kibuli Campus",
        location="Kampala",
    )
    destination_campus = Campus.objects.create(
        name="Entebbe Campus",
        location="Entebbe",
    )

    response = admin_client.post(
        "/api/v1/routing-rules/",
        {
            "ticket_type": "INCIDENT",
            "category": category.pk,
            "campus": campus.pk,
            "destination_campus": destination_campus.pk,
            "is_default": False,
            "is_active": True,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["category_name"] == "Hardware"
    assert response.json()["campus_name"] == "Kibuli Campus"
    assert response.json()["destination_campus_name"] == "Entebbe Campus"
    assert RoutingRule.objects.count() == 1

    response = admin_client.get("/api/v1/routing-rules/")
    assert response.status_code == 200
    assert len(response.json()) == 1


@pytest.fixture
def sickbay(db):
    return Department.objects.get_or_create(name="Sickbay (Infirmary)")[0]


def test_seed_creates_the_faqs_and_never_overwrites_edits(sickbay):
    call_command("seed_department_faqs")
    assert DepartmentFaq.objects.filter(department=sickbay).count() == 7

    faq = DepartmentFaq.objects.filter(department=sickbay).first()
    faq.answer = "Edited by an admin"
    faq.save()

    call_command("seed_department_faqs")
    faq.refresh_from_db()
    assert DepartmentFaq.objects.filter(department=sickbay).count() == 7
    assert faq.answer == "Edited by an admin"


def test_seed_matches_a_short_key_to_the_full_department_name(db):
    facilities = Department.objects.create(name="Facilities Management")

    call_command("seed_department_faqs")

    assert DepartmentFaq.objects.filter(department=facilities).count() == 3


def test_public_faqs_are_keyed_by_department_and_hide_inactive(sickbay):
    call_command("seed_department_faqs")
    hidden = DepartmentFaq.objects.filter(department=sickbay).first()
    hidden.is_active = False
    hidden.save()

    response = APIClient().get("/api/v1/faqs/")

    assert response.status_code == 200
    faqs = response.json()["Sickbay (Infirmary)"]
    assert len(faqs) == 6
    assert hidden.question not in [faq["question"] for faq in faqs]
    assert set(faqs[0]) == {"question", "answer"}


def test_faq_admin_requires_a_signed_in_admin(db):
    response = APIClient().get("/api/v1/faq-admin/")

    assert response.status_code in (401, 403)


def test_admin_can_add_a_faq(admin_client, sickbay):
    response = admin_client.post(
        "/api/v1/faq-admin/",
        {
            "department": sickbay.id,
            "question": "Where is the Sickbay?",
            "answer": "Next to the main office.",
            "position": 8,
        },
        format="json",
    )

    assert response.status_code == 201
    assert response.json()["department_name"] == "Sickbay (Infirmary)"
    assert response.json()["is_active"] is True


def test_admin_cannot_add_the_same_question_twice(admin_client, sickbay):
    payload = {
        "department": sickbay.id,
        "question": "Where is the Sickbay?",
        "answer": "Next to the main office.",
    }
    assert admin_client.post(
        "/api/v1/faq-admin/", payload, format="json"
    ).status_code == 201

    response = admin_client.post("/api/v1/faq-admin/", payload, format="json")

    assert response.status_code == 400
    assert DepartmentFaq.objects.filter(department=sickbay).count() == 1


def test_admin_can_edit_a_faq(admin_client, sickbay):
    faq = DepartmentFaq.objects.create(
        department=sickbay, question="Q?", answer="Old answer"
    )

    response = admin_client.patch(
        f"/api/v1/faq-admin/{faq.id}/",
        {"answer": "New answer"},
        format="json",
    )

    assert response.status_code == 200
    faq.refresh_from_db()
    assert faq.answer == "New answer"


def test_deleting_a_faq_only_deactivates_it(admin_client, sickbay):
    faq = DepartmentFaq.objects.create(
        department=sickbay, question="Q?", answer="A"
    )

    response = admin_client.delete(f"/api/v1/faq-admin/{faq.id}/")

    assert response.status_code == 204
    faq.refresh_from_db()
    assert faq.is_active is False
    assert "Sickbay (Infirmary)" not in APIClient().get("/api/v1/faqs/").json()


def test_admin_list_includes_inactive_and_filters_by_department(
    admin_client, sickbay
):
    other = Department.objects.create(name="Other Dept")
    DepartmentFaq.objects.create(
        department=sickbay, question="Q1?", answer="A", is_active=False
    )
    DepartmentFaq.objects.create(department=other, question="Q2?", answer="A")

    response = admin_client.get(f"/api/v1/faq-admin/?department={sickbay.id}")

    assert response.status_code == 200
    body = response.json()
    rows = body["results"] if isinstance(body, dict) else body
    assert [row["question"] for row in rows] == ["Q1?"]