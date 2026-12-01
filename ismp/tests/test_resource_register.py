"""The resource register: who sees what, and how a count changes."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import Campus, Department, Resource, ResourceAdjustment, UserProfile
from ismp.resources import utilisation_label

pytestmark = pytest.mark.django_db

User = get_user_model()


def make_user(username, role, campus=None, department=None, full_name=""):
    user = User.objects.create_user(username, password="pass12345")
    UserProfile.objects.create(
        user=user, role=role, campus=campus, department=department, full_name=full_name
    )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user)
    return client


@pytest.fixture
def world():
    facilities = Department.objects.create(name="Facilities Management")
    ict = Department.objects.create(name="ICT")
    kibuli = Campus.objects.create(name="Kibuli")
    buwaate = Campus.objects.create(name="Buwaate")
    return type(
        "World",
        (),
        {
            "facilities": facilities,
            "ict": ict,
            "kibuli": kibuli,
            "buwaate": buwaate,
            "admin": make_user("admin", "Administrator", full_name="Ada Admin"),
            "head": make_user("head", "Department Head", None, facilities, "Hana Head"),
            "supervisor": make_user(
                "sup", "Department Supervisor", kibuli, facilities, "Sam Sup"
            ),
            "officer": make_user(
                "off", "Campus Action Officer", kibuli, facilities, "Olive Officer"
            ),
            "ict_officer": make_user("ictoff", "Campus Action Officer", kibuli, ict),
            "staff": make_user("staff", "Staff"),
        },
    )


def make_resource(world, name="Classroom chairs", total=420, repair=0, **extra):
    fields = {
        "name": name,
        "resource_type": Resource.TYPE_FURNITURE,
        "department": world.facilities,
        "campus": world.kibuli,
        "total_quantity": total,
        "under_repair_quantity": repair,
    }
    fields.update(extra)
    return Resource.objects.create(**fields)


def payload(world, **overrides):
    data = {
        "name": "Projectors",
        "resource_type": "AV_EQUIPMENT",
        "department": world.facilities.pk,
        "campus": world.kibuli.pk,
        "total_quantity": 14,
        "storage_location": "AV store",
    }
    data.update(overrides)
    return data


def adjust(user, resource, **body):
    return client_for(user).post(
        reverse("resource-adjust", args=[resource.pk]), body, format="json"
    )


def names(response):
    return [row["name"] for row in response.data["results"]]


# ------------------------------------------------------------------ access


@pytest.mark.parametrize("who", ["admin", "head", "supervisor", "officer"])
def test_the_roles_that_run_a_department_can_open_the_register(world, who):
    assert client_for(getattr(world, who)).get(reverse("resource-list")).status_code == 200


@pytest.mark.parametrize("who", ["staff", "ict_officer"])
def test_the_register_shows_nothing_to_people_it_is_not_for(world, who):
    make_resource(world)
    response = client_for(getattr(world, who)).get(reverse("resource-list"))

    # Ordinary staff have no access; an officer of another department sees none of it.
    assert response.status_code in (200, 403)
    if response.status_code == 200:
        assert response.data["results"] == []


def test_a_signed_out_visitor_is_refused(world):
    assert client_for().get(reverse("resource-list")).status_code in (401, 403)


# ----------------------------------------------------------------- scoping


def test_each_role_sees_only_what_it_may(world):
    kibuli = make_resource(world, "Classroom chairs")
    buwaate = make_resource(world, "Training tables", campus=world.buwaate)
    laptops = make_resource(
        world, "Laptops", department=world.ict, resource_type=Resource.TYPE_IT
    )

    def seen(user):
        return {
            row["name"]
            for row in client_for(user).get(reverse("resource-list")).data["results"]
        }

    assert seen(world.admin) == {kibuli.name, buwaate.name, laptops.name}
    assert seen(world.head) == {kibuli.name, buwaate.name}
    assert seen(world.supervisor) == {kibuli.name}
    assert seen(world.officer) == {kibuli.name}


def test_a_filter_cannot_widen_what_a_head_may_see(world):
    make_resource(world, "Laptops", department=world.ict)

    response = client_for(world.head).get(
        reverse("resource-list"), {"department": world.ict.pk}
    )

    assert response.status_code == 200
    assert response.data["results"] == []


def test_the_filters_narrow_the_list(world):
    make_resource(world, "Classroom chairs")
    make_resource(world, "Projectors", resource_type=Resource.TYPE_AV, campus=world.buwaate)

    client = client_for(world.admin)
    url = reverse("resource-list")

    assert names(client.get(url, {"type": "AV_EQUIPMENT"})) == ["Projectors"]
    assert names(client.get(url, {"campus": world.buwaate.pk})) == ["Projectors"]
    assert names(client.get(url, {"search": "chairs"})) == ["Classroom chairs"]
    assert client.get(url, {"type": "nonsense"}).status_code == 400
    assert client.get(url, {"campus": "kibuli"}).status_code == 400


def test_a_resource_is_found_by_its_code(world):
    chairs = make_resource(world)

    response = client_for(world.admin).get(reverse("resource-list"), {"search": chairs.code})

    assert names(response) == ["Classroom chairs"]
    assert chairs.code == f"AST-{chairs.pk:03d}"


def test_a_resource_out_of_scope_is_not_found(world):
    laptops = make_resource(world, "Laptops", department=world.ict)

    assert (
        client_for(world.head).get(reverse("resource-detail", args=[laptops.pk])).status_code
        == 404
    )


# ----------------------------------------------------------------- summary


def test_the_summary_adds_up_what_is_on_the_page(world):
    make_resource(world, "Classroom chairs", total=420, repair=20)
    make_resource(world, "Projectors", total=14, resource_type=Resource.TYPE_AV)

    summary = client_for(world.admin).get(reverse("resource-list")).data["summary"]

    assert summary["resources"] == 2
    assert summary["total"] == 434
    assert summary["available"] == 400 + 14
    assert summary["allocated"] == 0


def test_a_row_reports_the_four_numbers_and_the_bar(world):
    make_resource(world, "Classroom chairs", total=420, repair=20)

    row = client_for(world.admin).get(reverse("resource-list")).data["results"][0]

    assert (row["total"], row["under_repair"], row["allocated"], row["pending"]) == (420, 20, 0, 0)
    assert row["available"] == 400
    assert row["utilisation_percent"] == 0
    assert row["utilisation_label"] == "Good"


@pytest.mark.parametrize(
    "allocated, usable, label",
    [(0, 0, "No stock"), (10, 100, "Good"), (84, 100, "Good"), (85, 100, "Busy"),
     (100, 100, "Full"), (101, 100, "Over-allocated")],
)
def test_how_full_a_resource_is(allocated, usable, label):
    assert utilisation_label(allocated, usable) == label


# ------------------------------------------------------------------ create


def test_an_administrator_registers_a_resource_anywhere(world):
    response = client_for(world.admin).post(
        reverse("resource-list"), payload(world, department=world.ict.pk), format="json"
    )

    assert response.status_code == 201, response.data
    assert response.data["code"].startswith("AST-")
    assert response.data["total"] == 14
    entry = ResourceAdjustment.objects.get(resource_id=response.data["id"])
    assert entry.kind == ResourceAdjustment.KIND_REGISTERED
    assert entry.actor_name == "Ada Admin"


def test_a_head_registers_for_their_own_department_on_any_campus(world):
    ok = client_for(world.head).post(
        reverse("resource-list"), payload(world, campus=world.buwaate.pk), format="json"
    )
    other = client_for(world.head).post(
        reverse("resource-list"), payload(world, name="Laptops", department=world.ict.pk), format="json"
    )

    assert ok.status_code == 201
    assert other.status_code == 403


def test_a_supervisor_registers_only_on_their_own_campus_and_department(world):
    client = client_for(world.supervisor)

    assert client.post(reverse("resource-list"), payload(world), format="json").status_code == 201
    assert (
        client.post(
            reverse("resource-list"),
            payload(world, name="Tents", campus=world.buwaate.pk),
            format="json",
        ).status_code
        == 403
    )
    assert (
        client.post(
            reverse("resource-list"),
            payload(world, name="Laptops", department=world.ict.pk),
            format="json",
        ).status_code
        == 403
    )


def test_an_officer_cannot_register_a_resource(world):
    response = client_for(world.officer).post(reverse("resource-list"), payload(world), format="json")

    assert response.status_code == 403


def test_a_name_is_not_used_twice_on_one_campus(world):
    make_resource(world, "Projectors")

    response = client_for(world.admin).post(
        reverse("resource-list"), payload(world, name="projectors"), format="json"
    )

    assert response.status_code == 400
    assert "name" in response.data
    # The same name on another campus is a different resource.
    again = client_for(world.admin).post(
        reverse("resource-list"),
        payload(world, name="Projectors", campus=world.buwaate.pk),
        format="json",
    )
    assert again.status_code == 201


def test_a_new_resource_needs_a_name_and_a_real_type(world):
    client = client_for(world.admin)

    assert client.post(reverse("resource-list"), payload(world, name="  "), format="json").status_code == 400
    assert (
        client.post(reverse("resource-list"), payload(world, resource_type="WIDGET"), format="json").status_code
        == 400
    )
    assert (
        client.post(reverse("resource-list"), payload(world, total_quantity=-1), format="json").status_code
        == 400
    )


# --------------------------------------------------------------- edit/detail


def test_the_detail_lists_the_history_newest_first(world):
    chairs = make_resource(world)
    adjust(world.head, chairs, kind="add", quantity=10, reason="Bought")
    adjust(world.head, chairs, kind="repair_started", quantity=2)

    data = client_for(world.head).get(reverse("resource-detail", args=[chairs.pk])).data

    assert [entry["label"] for entry in data["history"]] == ["Sent for repair", "Stock added"]
    assert data["history"][1]["reason"] == "Bought"
    assert data["history"][0]["actor"] == "Hana Head"


def test_a_manager_changes_details_and_the_change_is_recorded(world):
    chairs = make_resource(world)

    response = client_for(world.supervisor).patch(
        reverse("resource-detail", args=[chairs.pk]),
        {"name": "Classroom chairs (blue)", "storage_location": "Store 2"},
        format="json",
    )

    assert response.status_code == 200, response.data
    assert response.data["name"] == "Classroom chairs (blue)"
    assert response.data["storage_location"] == "Store 2"
    entry = chairs.adjustments.get(kind=ResourceAdjustment.KIND_EDITED)
    assert "name" in entry.reason and "storage location" in entry.reason


def test_the_counts_cannot_be_changed_by_an_edit(world):
    chairs = make_resource(world, total=10)

    client_for(world.head).patch(
        reverse("resource-detail", args=[chairs.pk]), {"total_quantity": 999}, format="json"
    )

    chairs.refresh_from_db()
    assert chairs.total_quantity == 10


def test_an_officer_cannot_edit_details(world):
    chairs = make_resource(world)

    response = client_for(world.officer).patch(
        reverse("resource-detail", args=[chairs.pk]), {"name": "Renamed"}, format="json"
    )

    assert response.status_code == 403


def test_a_supervisor_cannot_edit_another_campus(world):
    tables = make_resource(world, "Tables", campus=world.buwaate)

    # Out of the supervisor's scope entirely, so it is not found.
    response = client_for(world.supervisor).patch(
        reverse("resource-detail", args=[tables.pk]), {"name": "X"}, format="json"
    )

    assert response.status_code == 404


# ------------------------------------------------------------------ adjust


def test_adding_and_removing_stock_changes_the_total_and_says_why(world):
    chairs = make_resource(world, total=100)

    assert adjust(world.head, chairs, kind="add", quantity=20, reason="Purchased 20").status_code == 200
    response = adjust(world.head, chairs, kind="remove", quantity=5, reason="Moved to Buwaate")

    assert response.data["total"] == 115
    kinds = list(chairs.adjustments.values_list("kind", flat=True))
    assert ResourceAdjustment.KIND_ADDED in kinds and ResourceAdjustment.KIND_REMOVED in kinds
    last = chairs.adjustments.first()
    assert (last.quantity, last.total_after, last.reason) == (5, 115, "Moved to Buwaate")


@pytest.mark.parametrize("kind", ["add", "remove", "lost", "disposed", "correct"])
def test_a_change_to_a_total_always_needs_a_reason(world, kind):
    chairs = make_resource(world, total=100, repair=5)

    response = adjust(world.head, chairs, kind=kind, quantity=1)

    assert response.status_code == 400
    assert "reason" in response.data


def test_a_repair_does_not_need_a_reason(world):
    chairs = make_resource(world, total=100)

    response = adjust(world.officer, chairs, kind="repair_started", quantity=3)

    assert response.status_code == 200
    assert response.data["under_repair"] == 3
    assert response.data["available"] == 97


def test_units_come_back_from_repair(world):
    chairs = make_resource(world, total=100, repair=10)

    response = adjust(world.officer, chairs, kind="repair_done", quantity=4)

    assert response.data["under_repair"] == 6
    assert response.data["available"] == 94
    assert adjust(world.officer, chairs, kind="repair_done", quantity=7).status_code == 400


def test_you_cannot_remove_or_lose_more_than_the_working_units(world):
    chairs = make_resource(world, total=10, repair=4)

    for kind in ("remove", "lost", "repair_started"):
        response = adjust(world.head, chairs, kind=kind, quantity=7, reason="x")
        assert response.status_code == 400, kind
        assert "6" in response.data["quantity"][0]

    assert adjust(world.head, chairs, kind="lost", quantity=6, reason="Stolen").status_code == 200


def test_writing_off_takes_broken_units_out_of_the_total(world):
    chairs = make_resource(world, total=10, repair=4)

    response = adjust(world.head, chairs, kind="disposed", quantity=3, reason="Beyond repair")

    assert (response.data["total"], response.data["under_repair"]) == (7, 1)
    assert adjust(world.head, chairs, kind="disposed", quantity=2, reason="x").status_code == 400


def test_a_correction_sets_the_count_but_never_below_what_is_out_of_use(world):
    chairs = make_resource(world, total=10, repair=4)

    assert adjust(world.head, chairs, kind="correct", quantity=3, reason="Recount").status_code == 400
    response = adjust(world.head, chairs, kind="correct", quantity=12, reason="Recount found 12")

    assert response.status_code == 200
    assert response.data["total"] == 12


def test_a_quantity_must_be_at_least_one_except_for_a_correction(world):
    chairs = make_resource(world, total=10)

    assert adjust(world.head, chairs, kind="add", quantity=0, reason="x").status_code == 400
    assert adjust(world.head, chairs, kind="correct", quantity=0, reason="Gone").status_code == 200


def test_an_officer_may_only_flag_a_repair(world):
    chairs = make_resource(world, total=10)

    for kind in ("add", "remove", "lost", "disposed", "correct"):
        response = adjust(world.officer, chairs, kind=kind, quantity=1, reason="x")
        assert response.status_code == 403, kind
    chairs.refresh_from_db()
    assert chairs.total_quantity == 10


def test_a_supervisor_changes_counts_on_their_own_campus_only(world):
    own = make_resource(world, total=10)
    other = make_resource(world, "Tables", total=10, campus=world.buwaate)

    assert adjust(world.supervisor, own, kind="add", quantity=1, reason="x").status_code == 200
    assert adjust(world.supervisor, other, kind="add", quantity=1, reason="x").status_code == 404


def test_an_unknown_change_is_refused(world):
    chairs = make_resource(world)

    assert adjust(world.head, chairs, kind="vanish", quantity=1, reason="x").status_code == 400


# ------------------------------------------------------------------ retire


def test_a_head_retires_and_restores_a_resource(world):
    chairs = make_resource(world)
    url = reverse("resource-retire", args=[chairs.pk])

    assert client_for(world.head).post(url, {"action": "retire"}, format="json").status_code == 400
    response = client_for(world.head).post(
        url, {"action": "retire", "reason": "Sold with the old block"}, format="json"
    )

    assert response.status_code == 200
    assert response.data["is_active"] is False
    listed = client_for(world.head).get(reverse("resource-list"))
    assert listed.data["results"] == []
    assert names(client_for(world.head).get(reverse("resource-list"), {"include_retired": "true"})) == [
        "Classroom chairs"
    ]
    assert adjust(world.head, chairs, kind="add", quantity=1, reason="x").status_code == 400

    restored = client_for(world.head).post(url, {"action": "restore"}, format="json")
    assert restored.data["is_active"] is True


def test_a_supervisor_cannot_retire(world):
    chairs = make_resource(world)

    response = client_for(world.supervisor).post(
        reverse("resource-retire", args=[chairs.pk]),
        {"action": "retire", "reason": "Not needed"},
        format="json",
    )

    assert response.status_code == 403


def test_a_retired_resource_does_not_count_in_the_totals(world):
    make_resource(world, "Old projectors", total=5, is_active=False)
    make_resource(world, "Chairs", total=10)

    summary = client_for(world.admin).get(reverse("resource-list")).data["summary"]

    assert (summary["resources"], summary["total"]) == (1, 10)


def test_a_manager_flag_tells_the_page_what_it_may_show(world):
    chairs = make_resource(world)

    as_head = client_for(world.head).get(reverse("resource-list")).data["results"][0]
    as_supervisor = client_for(world.supervisor).get(reverse("resource-list")).data["results"][0]
    as_officer = client_for(world.officer).get(reverse("resource-list")).data["results"][0]

    assert (as_head["can_edit"], as_head["can_retire"]) == (True, True)
    assert (as_supervisor["can_edit"], as_supervisor["can_retire"]) == (True, False)
    assert (as_officer["can_edit"], as_officer["can_retire"]) == (False, False)
    assert as_officer["adjust_kinds"] == ["repair_done", "repair_started"]
    assert "add" in as_head["adjust_kinds"]
    assert chairs.pk == as_head["id"]


# ---------------------------------------------------------------- custodian


def test_a_resource_can_be_registered_with_a_custodian(world):
    response = client_for(world.head).post(
        reverse("resource-list"), payload(world, custodian=world.officer.pk), format="json"
    )

    assert response.status_code == 201, response.data
    assert response.data["custodian_id"] == world.officer.pk
    assert response.data["custodian"] == "Olive Officer"


def test_a_custodian_must_work_in_the_resources_department_and_campus(world):
    create = lambda user: client_for(world.head).post(  # noqa: E731
        reverse("resource-list"), payload(world, custodian=user.pk), format="json"
    )

    assert create(world.ict_officer).status_code == 400
    assert create(world.staff).status_code == 400
    assert create(world.admin).status_code == 400
    far = make_user("far", "Campus Action Officer", world.buwaate, world.facilities)
    assert create(far).status_code == 400
    # A head works on every campus of the department.
    assert create(world.head).status_code == 201


def test_the_custodian_can_be_changed_and_cleared(world):
    chairs = make_resource(world)
    url = reverse("resource-detail", args=[chairs.pk])

    set_it = client_for(world.head).patch(url, {"custodian": world.officer.pk}, format="json")
    clear = client_for(world.head).patch(url, {"custodian": None}, format="json")
    bad = client_for(world.head).patch(url, {"custodian": world.ict_officer.pk}, format="json")

    assert set_it.data["custodian"] == "Olive Officer"
    assert clear.data["custodian_id"] is None and clear.data["custodian"] == ""
    assert bad.status_code == 400
    assert chairs.adjustments.filter(kind=ResourceAdjustment.KIND_EDITED).count() == 2
