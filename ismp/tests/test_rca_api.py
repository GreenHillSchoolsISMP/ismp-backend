"""Tests for the RCA list, create, read and edit endpoints (DH-03)."""

import itertools
from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Category,
    Department,
    Incident,
    RootCauseAnalysis,
    Subcategory,
    UserProfile,
)

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


# Factories


def make_unit(label):
    n = next(_counter)
    department = Department.objects.create(name=f"RT {label} {n}")
    category = Category.objects.create(
        department=department, name=f"RT {label} category {n}"
    )
    subcategory = Subcategory.objects.create(
        category=category, name=f"RT {label} subcategory {n}", priority="P1"
    )
    return SimpleNamespace(
        department=department, category=category, subcategory=subcategory
    )


def make_incident(campus, unit):
    n = next(_counter)
    return Incident.objects.create(
        campus=campus,
        department=unit.department,
        category=unit.category,
        subcategory=unit.subcategory,
        title=f"Major incident {n}",
        location="Main block",
        description="Campus outage",
        priority="P1",
        sla="2-4 hours",
        ticket_number=f"RT-INC-{n}",
        status="OPEN",
    )


def make_user(role, campus=None, department=None):
    n = next(_counter)
    user = get_user_model().objects.create(username=f"rt-user-{n}")
    UserProfile.objects.update_or_create(
        user=user,
        defaults={"role": role, "campus": campus, "department": department},
    )
    return user


def make_rca(incident, status=RootCauseAnalysis.STATUS_DRAFT):
    return RootCauseAnalysis.objects.create(
        incident=incident, root_cause="Core switch failed", status=status
    )


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


def detail_url(rca):
    return reverse("rca-detail", args=[rca.pk])


def post_rca(client, incident, **extra):
    payload = {
        "ticket_number": incident.ticket_number,
        "root_cause": "Core switch failed",
        "impact": "No internet for the campus",
        "corrective_actions": "Replace the switch",
    }
    payload.update(extra)
    return client.post(reverse("rca-list"), payload, format="json")


def patch_rca(client, rca, data):
    return client.patch(detail_url(rca), data, format="json")


@pytest.fixture
def world():
    ict = make_unit("ICT")
    facilities = make_unit("Facilities")
    campus_a = Campus.objects.create(name="RT Kibuli")
    campus_b = Campus.objects.create(name="RT Entebbe")
    return SimpleNamespace(
        ict=ict,
        facilities=facilities,
        campus_a=campus_a,
        campus_b=campus_b,
        incident=make_incident(campus_a, ict),
        supervisor=make_user(
            "Department Supervisor", campus_a, ict.department
        ),
    )


# Access


def test_unauthenticated_user_cannot_use_rca_endpoints(world):
    response = client_for().get(reverse("rca-list"))

    assert response.status_code in (401, 403)


@pytest.mark.parametrize("role", ["Staff", "Teacher", "Student", "Parent"])
def test_roles_without_queue_access_are_refused(world, role):
    user = make_user(role, world.campus_a, world.ict.department)

    response = client_for(user).get(reverse("rca-list"))

    assert response.status_code == 403


def test_officer_can_read_but_not_write(world):
    officer = make_user(
        "Campus Action Officer", world.campus_a, world.ict.department
    )
    rca = make_rca(world.incident)
    client = client_for(officer)

    assert client.get(reverse("rca-list")).status_code == 200
    assert client.get(detail_url(rca)).status_code == 200
    other = make_incident(world.campus_a, world.ict)
    assert post_rca(client, other).status_code == 403
    assert patch_rca(client, rca, {"root_cause": "x"}).status_code == 403


# Create


def test_supervisor_creates_a_draft_rca(world):
    response = post_rca(client_for(world.supervisor), world.incident)

    assert response.status_code == 201
    assert response.data["status"] == RootCauseAnalysis.STATUS_DRAFT
    assert response.data["ticket_number"] == world.incident.ticket_number
    assert response.data["is_locked"] is False
    assert (
        response.data["created_by_username"] == world.supervisor.username
    )
    assert RootCauseAnalysis.objects.count() == 1


def test_client_cannot_set_the_status_on_create(world):
    response = post_rca(
        client_for(world.supervisor), world.incident, status="SIGNED_OFF"
    )

    assert response.status_code == 201
    assert response.data["status"] == RootCauseAnalysis.STATUS_DRAFT


def test_cannot_create_for_an_incident_outside_the_scope(world):
    other_campus = make_incident(world.campus_b, world.ict)
    other_department = make_incident(world.campus_a, world.facilities)
    client = client_for(world.supervisor)

    assert post_rca(client, other_campus).status_code == 400
    assert post_rca(client, other_department).status_code == 400
    assert RootCauseAnalysis.objects.count() == 0


def test_unknown_ticket_number_is_rejected(world):
    response = client_for(world.supervisor).post(
        reverse("rca-list"),
        {"ticket_number": "NOT-A-TICKET", "root_cause": "x"},
        format="json",
    )

    assert response.status_code == 400
    assert "ticket_number" in response.data


def test_an_incident_cannot_get_a_second_rca(world):
    make_rca(world.incident)

    response = post_rca(client_for(world.supervisor), world.incident)

    assert response.status_code == 400
    assert RootCauseAnalysis.objects.count() == 1


# Read


def test_list_is_limited_to_the_users_scope(world):
    rca_a = make_rca(world.incident)
    rca_b = make_rca(make_incident(world.campus_b, world.ict))
    rca_f = make_rca(make_incident(world.campus_a, world.facilities))
    head = make_user("Department Head", department=world.ict.department)
    admin = make_user("Administrator")

    def listed(user):
        response = client_for(user).get(reverse("rca-list"))
        assert response.status_code == 200
        return {item["id"] for item in response.data}

    assert listed(world.supervisor) == {rca_a.pk}
    assert listed(head) == {rca_a.pk, rca_b.pk}
    assert listed(admin) == {rca_a.pk, rca_b.pk, rca_f.pk}


def test_detail_outside_the_scope_is_not_found(world):
    rca = make_rca(make_incident(world.campus_b, world.ict))

    response = client_for(world.supervisor).get(detail_url(rca))

    assert response.status_code == 404


# Edit


def test_editing_a_draft_updates_the_text(world):
    rca = make_rca(world.incident)

    response = patch_rca(
        client_for(world.supervisor),
        rca,
        {"root_cause": "Power supply fault", "impact": "Exams delayed"},
    )

    assert response.status_code == 200
    rca.refresh_from_db()
    assert rca.root_cause == "Power supply fault"
    assert rca.impact == "Exams delayed"


def test_editing_cannot_change_the_status(world):
    rca = make_rca(world.incident)

    response = patch_rca(
        client_for(world.supervisor), rca, {"status": "SIGNED_OFF"}
    )

    assert response.status_code == 200
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_DRAFT


def test_editing_cannot_move_the_rca_to_another_ticket(world):
    rca = make_rca(world.incident)
    other = make_incident(world.campus_a, world.ict)

    response = patch_rca(
        client_for(world.supervisor),
        rca,
        {"ticket_number": other.ticket_number},
    )

    assert response.status_code == 400
    rca.refresh_from_db()
    assert rca.incident_id == world.incident.pk


@pytest.mark.parametrize(
    "status",
    [
        RootCauseAnalysis.STATUS_SUBMITTED,
        RootCauseAnalysis.STATUS_SIGNED_OFF,
    ],
)
def test_a_submitted_or_signed_off_rca_cannot_be_edited(world, status):
    rca = make_rca(world.incident, status=status)

    response = patch_rca(
        client_for(world.supervisor), rca, {"root_cause": "Changed"}
    )

    assert response.status_code == 409
    rca.refresh_from_db()
    assert rca.root_cause == "Core switch failed"


def test_a_returned_rca_can_be_edited(world):
    rca = make_rca(world.incident, status=RootCauseAnalysis.STATUS_RETURNED)

    response = patch_rca(
        client_for(world.supervisor), rca, {"root_cause": "Revised cause"}
    )

    assert response.status_code == 200
    rca.refresh_from_db()
    assert rca.root_cause == "Revised cause"


# Submit


def submit_url(rca):
    return reverse("rca-submit", args=[rca.pk])


def submit_rca(client, rca):
    return client.post(submit_url(rca))


def make_complete_rca(incident, status=RootCauseAnalysis.STATUS_DRAFT):
    return RootCauseAnalysis.objects.create(
        incident=incident,
        root_cause="Core switch failed",
        impact="No internet for the campus",
        corrective_actions="Replace the switch",
        status=status,
    )


def test_supervisor_submits_a_complete_draft(world):
    rca = make_complete_rca(world.incident)

    response = submit_rca(client_for(world.supervisor), rca)

    assert response.status_code == 200
    assert response.data["status"] == RootCauseAnalysis.STATUS_SUBMITTED
    assert response.data["submitted_at"] is not None
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED
    assert rca.submitted_at is not None


def test_submit_requires_every_field_to_be_filled_in(world):
    rca = make_rca(world.incident)  # only the root cause is filled in

    response = submit_rca(client_for(world.supervisor), rca)

    assert response.status_code == 400
    assert "impact" in response.data
    assert "corrective_actions" in response.data
    assert "root_cause" not in response.data
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_DRAFT
    assert rca.submitted_at is None


def test_whitespace_only_text_counts_as_empty(world):
    rca = make_complete_rca(world.incident)
    rca.impact = "   "
    rca.save()

    response = submit_rca(client_for(world.supervisor), rca)

    assert response.status_code == 400
    assert "impact" in response.data
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_DRAFT


def test_resubmitting_a_returned_rca_clears_the_review_note(world):
    from django.utils import timezone

    reviewer = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_RETURNED
    )
    rca.reviewed_by = reviewer
    rca.reviewed_at = timezone.now()
    rca.review_comment = "Add more detail on impact"
    rca.save()

    response = submit_rca(client_for(world.supervisor), rca)

    assert response.status_code == 200
    assert response.data["status"] == RootCauseAnalysis.STATUS_SUBMITTED
    assert response.data["review_comment"] == ""
    assert response.data["reviewed_by_username"] is None
    rca.refresh_from_db()
    assert rca.reviewed_by is None
    assert rca.reviewed_at is None
    assert rca.review_comment == ""


@pytest.mark.parametrize(
    "status",
    [
        RootCauseAnalysis.STATUS_SUBMITTED,
        RootCauseAnalysis.STATUS_SIGNED_OFF,
    ],
)
def test_submitted_or_signed_off_rca_cannot_be_submitted(world, status):
    rca = make_complete_rca(world.incident, status=status)

    response = submit_rca(client_for(world.supervisor), rca)

    assert response.status_code == 409
    rca.refresh_from_db()
    assert rca.status == status
    assert rca.submitted_at is None


def test_officer_cannot_submit(world):
    officer = make_user(
        "Campus Action Officer", world.campus_a, world.ict.department
    )
    rca = make_complete_rca(world.incident)

    response = submit_rca(client_for(officer), rca)

    assert response.status_code == 403
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_DRAFT


def test_cannot_submit_an_rca_outside_the_scope(world):
    rca = make_complete_rca(make_incident(world.campus_b, world.ict))

    response = submit_rca(client_for(world.supervisor), rca)

    assert response.status_code == 404
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_DRAFT


def test_unauthenticated_user_cannot_submit(world):
    rca = make_complete_rca(world.incident)

    response = submit_rca(client_for(), rca)

    assert response.status_code in (401, 403)
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_DRAFT


# Sign-off


def sign_off_url(rca):
    return reverse("rca-sign-off", args=[rca.pk])


def sign_off_rca(client, rca, **data):
    return client.post(sign_off_url(rca), data, format="json")


def test_administrator_signs_off_a_submitted_rca(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = sign_off_rca(
        client_for(admin), rca, comment="Well investigated"
    )

    assert response.status_code == 200
    assert response.data["status"] == RootCauseAnalysis.STATUS_SIGNED_OFF
    assert response.data["is_locked"] is True
    assert response.data["reviewed_by_username"] == admin.username
    assert response.data["reviewed_at"] is not None
    assert response.data["review_comment"] == "Well investigated"
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SIGNED_OFF
    assert rca.reviewed_by == admin


def test_sign_off_comment_is_optional(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = sign_off_rca(client_for(admin), rca)

    assert response.status_code == 200
    assert response.data["status"] == RootCauseAnalysis.STATUS_SIGNED_OFF
    assert response.data["review_comment"] == ""


@pytest.mark.parametrize(
    "role",
    ["Campus Action Officer", "Department Supervisor", "Department Head"],
)
def test_only_an_administrator_can_sign_off(world, role):
    user = make_user(role, world.campus_a, world.ict.department)
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = sign_off_rca(client_for(user), rca)

    assert response.status_code == 403
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED
    assert rca.reviewed_by is None


@pytest.mark.parametrize(
    "status",
    [
        RootCauseAnalysis.STATUS_DRAFT,
        RootCauseAnalysis.STATUS_RETURNED,
    ],
)
def test_only_a_submitted_rca_can_be_signed_off(world, status):
    admin = make_user("Administrator")
    rca = make_complete_rca(world.incident, status=status)

    response = sign_off_rca(client_for(admin), rca)

    assert response.status_code == 409
    rca.refresh_from_db()
    assert rca.status == status
    assert rca.reviewed_by is None


def test_a_signed_off_rca_cannot_be_signed_off_again(world):
    first_admin = make_user("Administrator")
    second_admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SIGNED_OFF
    )
    rca.reviewed_by = first_admin
    rca.save()

    response = sign_off_rca(client_for(second_admin), rca)

    assert response.status_code == 409
    rca.refresh_from_db()
    assert rca.reviewed_by == first_admin


def test_signing_off_locks_the_rca(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )
    assert sign_off_rca(client_for(admin), rca).status_code == 200
    supervisor_client = client_for(world.supervisor)

    edit = patch_rca(supervisor_client, rca, {"root_cause": "Changed"})
    resubmit = submit_rca(supervisor_client, rca)

    assert edit.status_code == 409
    assert resubmit.status_code == 409
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SIGNED_OFF
    assert rca.root_cause == "Core switch failed"


def test_signing_off_an_unknown_rca_is_not_found(world):
    admin = make_user("Administrator")

    response = client_for(admin).post(
        reverse("rca-sign-off", args=[999999]), {}, format="json"
    )

    assert response.status_code == 404


def test_unauthenticated_user_cannot_sign_off(world):
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = sign_off_rca(client_for(), rca)

    assert response.status_code in (401, 403)
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED


def test_an_overlong_sign_off_comment_is_rejected(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = sign_off_rca(client_for(admin), rca, comment="x" * 2001)

    assert response.status_code == 400
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED


# Return for revision


def return_url(rca):
    return reverse("rca-return", args=[rca.pk])


def return_rca(client, rca, **data):
    return client.post(return_url(rca), data, format="json")


def test_administrator_returns_a_submitted_rca(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = return_rca(
        client_for(admin), rca, comment="Add more detail on impact"
    )

    assert response.status_code == 200
    assert response.data["status"] == RootCauseAnalysis.STATUS_RETURNED
    assert response.data["is_locked"] is False
    assert response.data["reviewed_by_username"] == admin.username
    assert response.data["reviewed_at"] is not None
    assert response.data["review_comment"] == "Add more detail on impact"
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_RETURNED
    assert rca.reviewed_by == admin


@pytest.mark.parametrize(
    "role",
    ["Campus Action Officer", "Department Supervisor", "Department Head"],
)
def test_only_an_administrator_can_return(world, role):
    user = make_user(role, world.campus_a, world.ict.department)
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = return_rca(client_for(user), rca, comment="Needs work")

    assert response.status_code == 403
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED
    assert rca.reviewed_by is None


@pytest.mark.parametrize("data", [{}, {"comment": ""}, {"comment": "   "}])
def test_returning_requires_a_comment(world, data):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = return_rca(client_for(admin), rca, **data)

    assert response.status_code == 400
    assert "comment" in response.data
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED


def test_an_overlong_return_comment_is_rejected(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = return_rca(client_for(admin), rca, comment="x" * 2001)

    assert response.status_code == 400
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED


@pytest.mark.parametrize(
    "status",
    [
        RootCauseAnalysis.STATUS_DRAFT,
        RootCauseAnalysis.STATUS_RETURNED,
        RootCauseAnalysis.STATUS_SIGNED_OFF,
    ],
)
def test_only_a_submitted_rca_can_be_returned(world, status):
    admin = make_user("Administrator")
    rca = make_complete_rca(world.incident, status=status)

    response = return_rca(client_for(admin), rca, comment="Needs work")

    assert response.status_code == 409
    rca.refresh_from_db()
    assert rca.status == status
    assert rca.review_comment == ""


def test_a_signed_off_rca_stays_locked_when_a_return_is_attempted(world):
    admin = make_user("Administrator")
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )
    assert sign_off_rca(client_for(admin), rca).status_code == 200

    response = return_rca(client_for(admin), rca, comment="Changed my mind")

    assert response.status_code == 409
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SIGNED_OFF
    assert rca.is_locked is True


def test_full_review_cycle_return_edit_resubmit_sign_off(world):
    admin_client = client_for(make_user("Administrator"))
    author = client_for(world.supervisor)
    rca = make_complete_rca(world.incident)

    assert submit_rca(author, rca).status_code == 200

    returned = return_rca(admin_client, rca, comment="Impact is too vague")
    assert returned.status_code == 200
    assert returned.data["status"] == RootCauseAnalysis.STATUS_RETURNED

    edited = patch_rca(
        author, rca, {"impact": "Exams delayed for 300 students"}
    )
    assert edited.status_code == 200

    resubmitted = submit_rca(author, rca)
    assert resubmitted.status_code == 200
    assert resubmitted.data["review_comment"] == ""

    signed = sign_off_rca(admin_client, rca, comment="Approved")
    assert signed.status_code == 200
    assert signed.data["status"] == RootCauseAnalysis.STATUS_SIGNED_OFF
    assert signed.data["is_locked"] is True

    assert patch_rca(author, rca, {"impact": "Changed"}).status_code == 409
    rca.refresh_from_db()
    assert rca.impact == "Exams delayed for 300 students"


def test_returning_an_unknown_rca_is_not_found(world):
    admin = make_user("Administrator")

    response = client_for(admin).post(
        reverse("rca-return", args=[999999]),
        {"comment": "Needs work"},
        format="json",
    )

    assert response.status_code == 404


def test_unauthenticated_user_cannot_return(world):
    rca = make_complete_rca(
        world.incident, status=RootCauseAnalysis.STATUS_SUBMITTED
    )

    response = return_rca(client_for(), rca, comment="Needs work")

    assert response.status_code in (401, 403)
    rca.refresh_from_db()
    assert rca.status == RootCauseAnalysis.STATUS_SUBMITTED
