"""The campus queue can be read a page at a time; without paging it is unchanged."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db

TICKET_COUNT = 5


@pytest.fixture
def admin_client():
    department = Department.objects.create(name="Paging Dept")
    campus = Campus.objects.create(name="Paging Campus")
    category = Category.objects.create(department=department, name="Paging Cat")
    subcategory = Subcategory.objects.create(
        category=category, name="Paging Sub", priority="P3", sla="24 hours"
    )
    for number in range(1, TICKET_COUNT + 1):
        Incident.objects.create(
            department=department,
            category=category,
            subcategory=subcategory,
            campus=campus,
            title=f"Paging ticket {number}",
            location="Block A",
            description="x",
            priority="P3",
            sla="24 hours",
            status="OPEN",
            ticket_number=f"INC-PAGE-{number:04d}",
        )

    user = get_user_model().objects.create_user(
        username="paging-admin", password="test-password"
    )
    UserProfile.objects.create(user=user, role="Administrator")

    client = APIClient()
    client.force_authenticate(user)
    return client


def get_queue(client, **params):
    return client.get(reverse("campus-queue"), params)


def numbers(response):
    return [row["ticket_number"] for row in response.json()["results"]]


def test_without_paging_every_ticket_comes_back(admin_client):
    body = get_queue(admin_client).json()

    assert body["count"] == TICKET_COUNT
    assert len(body["results"]) == TICKET_COUNT
    assert "page" not in body


def test_a_page_holds_only_its_share_and_reports_the_totals(admin_client):
    body = get_queue(admin_client, page_size=2).json()

    assert body["count"] == TICKET_COUNT
    assert len(body["results"]) == 2
    assert body["page"] == 1
    assert body["page_size"] == 2
    assert body["total_pages"] == 3


def test_the_last_page_holds_the_remainder(admin_client):
    body = get_queue(admin_client, page=3, page_size=2).json()

    assert len(body["results"]) == 1
    assert body["page"] == 3


def test_asking_past_the_end_returns_the_last_page(admin_client):
    body = get_queue(admin_client, page=99, page_size=2).json()

    assert body["page"] == 3
    assert len(body["results"]) == 1


def test_pages_do_not_overlap_and_together_cover_everything(admin_client):
    everything = numbers(get_queue(admin_client))
    paged = []
    for page in (1, 2, 3):
        paged += numbers(get_queue(admin_client, page=page, page_size=2))

    assert paged == everything


@pytest.mark.parametrize(
    "params",
    [
        {"page_size": 0},
        {"page_size": 101},
        {"page_size": "many"},
        {"page": 0},
        {"page": "first"},
    ],
)
def test_a_bad_page_or_size_is_refused(admin_client, params):
    assert get_queue(admin_client, **params).status_code == 400