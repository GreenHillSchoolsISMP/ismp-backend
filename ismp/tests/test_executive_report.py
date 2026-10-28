"""Tests for the executive report endpoint (DH-05)."""

import itertools

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework.test import APIClient

from ismp.models import UserProfile

pytestmark = pytest.mark.django_db

_counter = itertools.count(1)


def make_user(role, with_profile=True):
    n = next(_counter)
    user = get_user_model().objects.create(username=f"er-user-{n}")
    if with_profile:
        UserProfile.objects.update_or_create(
            user=user, defaults={"role": role}
        )
    return user


def client_for(user=None):
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


def get_report(client, **params):
    return client.get(reverse("executive-report"), params)


# Access


def test_administrator_can_open_the_report():
    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert response.data["report"] == (
        "Consolidated Executive Performance Report"
    )
    assert "campuses" in response.data


@pytest.mark.parametrize(
    "role",
    [
        "Staff",
        "Teacher",
        "Student",
        "Parent",
        "Campus Action Officer",
        "Department Supervisor",
    ],
)
def test_other_roles_cannot_open_the_report(role):
    response = get_report(client_for(make_user(role)))

    assert response.status_code == 403


def test_user_without_a_profile_is_refused():
    response = get_report(client_for(make_user("Staff", with_profile=False)))

    assert response.status_code == 403


def test_unauthenticated_user_is_refused():
    response = get_report(client_for())

    assert response.status_code in (401, 403)


# Date range


def period_of(response):
    return response.data["period"]


def test_no_dates_means_an_open_period():
    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert period_of(response) == {"from": None, "to": None}


def test_a_valid_period_is_echoed_back():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-01-01", "to": "2026-03-31"},
    )

    assert response.status_code == 200
    assert period_of(response) == {"from": "2026-01-01", "to": "2026-03-31"}


@pytest.mark.parametrize(
    "key, value, expected",
    [
        ("from", "2026-01-01", {"from": "2026-01-01", "to": None}),
        ("to", "2026-03-31", {"from": None, "to": "2026-03-31"}),
    ],
)
def test_open_ended_periods_are_allowed(key, value, expected):
    response = get_report(
        client_for(make_user("Administrator")), **{key: value}
    )

    assert response.status_code == 200
    assert period_of(response) == expected


def test_empty_values_count_as_not_given():
    response = get_report(
        client_for(make_user("Administrator")), **{"from": "", "to": "   "}
    )

    assert response.status_code == 200
    assert period_of(response) == {"from": None, "to": None}


INVALID_DATES = [
    "2026-1-5",
    "01-01-2026",
    "yesterday",
    "2026/01/01",
    "2026-13-01",
    "2026-02-30",
]


@pytest.mark.parametrize("key", ["from", "to"])
@pytest.mark.parametrize("value", INVALID_DATES)
def test_invalid_dates_are_rejected(key, value):
    response = get_report(
        client_for(make_user("Administrator")), **{key: value}
    )

    assert response.status_code == 400
    assert key in response.data


def test_an_end_date_before_the_start_date_is_rejected():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-01-01"},
    )

    assert response.status_code == 400
    assert "to" in response.data
    assert "from" not in response.data


def test_a_one_day_period_is_allowed():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-03-01"},
    )

    assert response.status_code == 200
    assert period_of(response) == {"from": "2026-03-01", "to": "2026-03-01"}


def test_both_invalid_dates_are_reported_together():
    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "nope", "to": "also nope"},
    )

    assert response.status_code == 400
    assert "from" in response.data
    assert "to" in response.data


def test_a_non_administrator_gets_403_before_any_date_checking():
    response = get_report(
        client_for(make_user("Staff")), **{"from": "nope"}
    )

    assert response.status_code == 403


# Campus list


def make_campus(name, location=""):
    from ismp.models import Campus

    return Campus.objects.create(name=name, location=location)


def campuses_of(response):
    return response.data["campuses"]


@pytest.mark.django_db
def test_no_campuses_gives_an_empty_list():
    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert campuses_of(response) == []


@pytest.mark.django_db
def test_a_campus_without_tickets_still_appears():
    campus = make_campus("North Campus", "Kampala")

    response = get_report(client_for(make_user("Administrator")))

    assert response.status_code == 200
    assert campuses_of(response) == [
        {
            "id": campus.id,
            "name": "North Campus",
            "location": "Kampala",
            "volumes": {"incidents": 0, "tickets": 0, "total": 0},
            "resolution_times": {
                "resolved": 0,
                "average_hours": None,
                "median_hours": None,
            },
            "sla": {
                "met": 0,
                "breached": 0,
                "pending": 0,
                "not_measured": 0,
                "compliance_rate": None,
            },
        }
    ]


@pytest.mark.django_db
def test_campuses_are_ordered_by_name():
    make_campus("Zebra Campus")
    make_campus("Alpha Campus")
    make_campus("Middle Campus")

    response = get_report(client_for(make_user("Administrator")))

    names = [block["name"] for block in campuses_of(response)]
    assert names == ["Alpha Campus", "Middle Campus", "Zebra Campus"]


@pytest.mark.django_db
def test_the_date_range_does_not_hide_campuses():
    make_campus("North Campus")

    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-01-01", "to": "2026-01-31"},
    )

    assert response.status_code == 200
    assert len(campuses_of(response)) == 1


# Volumes


def at(year, month, day):
    from django.utils import timezone

    return timezone.now().replace(
        year=year, month=month, day=day, hour=12, minute=0, second=0,
        microsecond=0,
    )


def backdate(record, when):
    field = "created_at" if hasattr(record, "created_at") else "createdAt"
    type(record).objects.filter(pk=record.pk).update(**{field: when})


def make_incident(campus, when=None, **extra):
    from ismp.models import Category, Incident, Subcategory

    category, _ = Category.objects.get_or_create(name="Test category")
    subcategory, _ = Subcategory.objects.get_or_create(
        category=category,
        name="Test subcategory",
        defaults={"priority": "P3", "sla": "4 hours"},
    )
    incident = Incident.objects.create(
        category=category,
        subcategory=subcategory,
        campus=campus,
        title="Test incident",
        location="Block A",
        description="Test",
        priority="P3",
        sla="4 hours",
        ticket_number=f"INC-T{Incident.objects.count() + 1:05d}",
        **extra,
    )
    if when:
        backdate(incident, when)
    return incident


def make_ticket(campus=None, when=None, ticket_type="SERVICE", **extra):
    from ismp.models import ServiceRequest

    ticket = ServiceRequest.objects.create(
        ticket_type=ticket_type,
        campus=campus,
        category="General",
        description="Test",
        reportedBy="tester",
        **extra,
    )
    if when:
        backdate(ticket, when)
    return ticket


def volumes_of(response, name):
    for block in campuses_of(response):
        if block["name"] == name:
            return block["volumes"]
    return None


@pytest.mark.django_db
def test_volumes_count_incidents_and_tickets_per_campus():
    north = make_campus("North Campus")
    south = make_campus("South Campus")
    make_incident(north)
    make_incident(north)
    make_ticket(north)
    make_ticket(south)

    response = get_report(client_for(make_user("Administrator")))

    assert volumes_of(response, "North Campus") == {
        "incidents": 2, "tickets": 1, "total": 3,
    }
    assert volumes_of(response, "South Campus") == {
        "incidents": 0, "tickets": 1, "total": 1,
    }


@pytest.mark.django_db
def test_volumes_only_count_the_chosen_period():
    north = make_campus("North Campus")
    make_incident(north, when=at(2026, 2, 10))
    make_incident(north, when=at(2026, 3, 10))
    make_ticket(north, when=at(2026, 3, 20))
    make_ticket(north, when=at(2026, 4, 5))

    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-03-31"},
    )

    assert volumes_of(response, "North Campus") == {
        "incidents": 1, "tickets": 1, "total": 2,
    }


@pytest.mark.django_db
def test_the_end_date_includes_the_whole_day():
    north = make_campus("North Campus")
    make_ticket(north, when=at(2026, 3, 31))
    make_ticket(north, when=at(2026, 4, 1))

    response = get_report(
        client_for(make_user("Administrator")),
        **{"to": "2026-03-31"},
    )

    assert volumes_of(response, "North Campus")["tickets"] == 1


@pytest.mark.django_db
def test_soft_deleted_records_are_not_counted():
    from django.utils import timezone

    north = make_campus("North Campus")
    make_incident(north, deleted_at=timezone.now())
    make_ticket(north, deleted_at=timezone.now())
    make_ticket(north)

    response = get_report(client_for(make_user("Administrator")))

    assert volumes_of(response, "North Campus") == {
        "incidents": 0, "tickets": 1, "total": 1,
    }


@pytest.mark.django_db
def test_legacy_incident_type_service_rows_are_not_counted():
    north = make_campus("North Campus")
    make_ticket(north, ticket_type="INCIDENT")
    make_ticket(north)

    response = get_report(client_for(make_user("Administrator")))

    assert volumes_of(response, "North Campus")["tickets"] == 1


@pytest.mark.django_db
def test_tickets_without_a_campus_appear_as_unassigned():
    make_campus("North Campus")
    make_ticket(campus=None)

    response = get_report(client_for(make_user("Administrator")))

    names = [block["name"] for block in campuses_of(response)]
    assert names == ["North Campus", "Unassigned"]
    assert volumes_of(response, "Unassigned") == {
        "incidents": 0, "tickets": 1, "total": 1,
    }


@pytest.mark.django_db
def test_no_unassigned_block_when_every_ticket_has_a_campus():
    north = make_campus("North Campus")
    make_ticket(north)

    response = get_report(client_for(make_user("Administrator")))

    names = [block["name"] for block in campuses_of(response)]
    assert names == ["North Campus"]


# Department Head


def make_department(name):
    from ismp.models import Department

    return Department.objects.create(name=name)


def make_head(department):
    user = make_user("Department Head")
    profile = user.profile
    profile.department = department
    profile.save()
    return user


def test_a_department_head_can_open_the_report():
    ict = make_department("ICT")

    response = get_report(client_for(make_head(ict)))

    assert response.status_code == 200
    assert response.data["scope"] == {"department": "ICT"}


def test_an_administrator_has_no_department_scope():
    response = get_report(client_for(make_user("Administrator")))

    assert response.data["scope"] == {"department": None}


def test_a_department_head_without_a_department_is_refused():
    response = get_report(client_for(make_user("Department Head")))

    assert response.status_code == 403


def test_a_department_head_sees_only_their_own_department():
    ict = make_department("ICT")
    facilities = make_department("Facilities")
    north = make_campus("North Campus")
    make_incident(north, department=ict)
    make_incident(north, department=facilities)
    make_ticket(north, department=ict)
    make_ticket(north, department=facilities)
    make_ticket(north)

    head = get_report(client_for(make_head(ict)))
    admin = get_report(client_for(make_user("Administrator")))

    assert volumes_of(head, "North Campus") == {
        "incidents": 1, "tickets": 1, "total": 2,
    }
    assert volumes_of(admin, "North Campus") == {
        "incidents": 2, "tickets": 3, "total": 5,
    }


# Resolution times


def hours_later(when, hours):
    from datetime import timedelta

    return when + timedelta(hours=hours)


def resolution_of(response, name):
    for block in campuses_of(response):
        if block["name"] == name:
            return block["resolution_times"]
    return None


def test_resolution_times_give_average_and_median_hours():
    north = make_campus("North Campus")
    created = at(2026, 3, 1)
    make_incident(north, when=created, resolved_at=hours_later(created, 2))
    make_incident(north, when=created, resolved_at=hours_later(created, 4))
    make_ticket(north, when=created, resolved_at=hours_later(created, 12))

    response = get_report(client_for(make_user("Administrator")))

    assert resolution_of(response, "North Campus") == {
        "resolved": 3,
        "average_hours": 6.0,
        "median_hours": 4.0,
    }


def test_unresolved_records_are_left_out_of_resolution_times():
    north = make_campus("North Campus")
    make_incident(north)
    make_ticket(north)

    response = get_report(client_for(make_user("Administrator")))

    assert resolution_of(response, "North Campus") == {
        "resolved": 0,
        "average_hours": None,
        "median_hours": None,
    }


def test_the_period_filters_on_the_resolved_date():
    north = make_campus("North Campus")
    created = at(2026, 2, 20)
    make_incident(north, when=created, resolved_at=hours_later(created, 312))

    in_march = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-03-31"},
    )
    in_february = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-02-01", "to": "2026-02-28"},
    )

    assert resolution_of(in_march, "North Campus")["resolved"] == 1
    assert resolution_of(in_march, "North Campus")["average_hours"] == 312.0
    assert resolution_of(in_february, "North Campus")["resolved"] == 0


def test_soft_deleted_records_are_left_out_of_resolution_times():
    from django.utils import timezone

    north = make_campus("North Campus")
    created = at(2026, 3, 1)
    make_incident(
        north,
        when=created,
        resolved_at=hours_later(created, 2),
        deleted_at=timezone.now(),
    )

    response = get_report(client_for(make_user("Administrator")))

    assert resolution_of(response, "North Campus")["resolved"] == 0


def test_a_department_head_sees_resolution_times_for_their_department():
    ict = make_department("ICT")
    facilities = make_department("Facilities")
    north = make_campus("North Campus")
    created = at(2026, 3, 1)
    make_incident(
        north, when=created, department=ict,
        resolved_at=hours_later(created, 2),
    )
    make_incident(
        north, when=created, department=facilities,
        resolved_at=hours_later(created, 10),
    )

    head = get_report(client_for(make_head(ict)))
    admin = get_report(client_for(make_user("Administrator")))

    assert resolution_of(head, "North Campus")["resolved"] == 1
    assert resolution_of(head, "North Campus")["average_hours"] == 2.0
    assert resolution_of(admin, "North Campus")["resolved"] == 2


# SLA compliance


def sla_of(response, name):
    for block in campuses_of(response):
        if block["name"] == name:
            return block["sla"]
    return None


def test_sla_counts_met_and_breached_and_gives_a_rate():
    north = make_campus("North Campus")
    created = at(2026, 3, 1)
    due = hours_later(created, 4)
    make_incident(north, when=created, sla_due_at=due, resolved_at=due)
    make_incident(
        north, when=created, sla_due_at=due,
        resolved_at=hours_later(created, 3),
    )
    make_incident(
        north, when=created, sla_due_at=due,
        resolved_at=hours_later(created, 6),
    )

    response = get_report(client_for(make_user("Administrator")))

    assert sla_of(response, "North Campus") == {
        "met": 2,
        "breached": 1,
        "pending": 0,
        "not_measured": 0,
        "compliance_rate": 66.7,
    }


def test_open_incidents_are_late_only_after_their_due_time():
    from datetime import timedelta
    from django.utils import timezone

    north = make_campus("North Campus")
    now = timezone.now()
    make_incident(north, sla_due_at=now - timedelta(hours=1))
    make_incident(north, sla_due_at=now + timedelta(hours=5))

    response = get_report(client_for(make_user("Administrator")))

    assert sla_of(response, "North Campus") == {
        "met": 0,
        "breached": 1,
        "pending": 1,
        "not_measured": 0,
        "compliance_rate": 0.0,
    }


def test_incidents_without_an_sla_are_not_measured():
    from datetime import timedelta
    from django.utils import timezone

    north = make_campus("North Campus")
    make_incident(north)
    make_incident(
        north,
        sla_due_at=timezone.now() + timedelta(hours=1),
        status="CLOSED",
    )

    response = get_report(client_for(make_user("Administrator")))

    assert sla_of(response, "North Campus") == {
        "met": 0,
        "breached": 0,
        "pending": 0,
        "not_measured": 2,
        "compliance_rate": None,
    }


def test_sla_only_counts_incidents_created_in_the_period():
    north = make_campus("North Campus")
    feb = at(2026, 2, 10)
    mar = at(2026, 3, 10)
    make_incident(
        north, when=feb, sla_due_at=hours_later(feb, 4),
        resolved_at=hours_later(feb, 2),
    )
    make_incident(
        north, when=mar, sla_due_at=hours_later(mar, 4),
        resolved_at=hours_later(mar, 9),
    )

    response = get_report(
        client_for(make_user("Administrator")),
        **{"from": "2026-03-01", "to": "2026-03-31"},
    )

    sla = sla_of(response, "North Campus")
    assert sla["met"] == 0
    assert sla["breached"] == 1


def test_a_department_head_sees_sla_for_their_department():
    ict = make_department("ICT")
    facilities = make_department("Facilities")
    north = make_campus("North Campus")
    created = at(2026, 3, 1)
    due = hours_later(created, 4)
    make_incident(
        north, when=created, department=ict, sla_due_at=due,
        resolved_at=hours_later(created, 2),
    )
    make_incident(
        north, when=created, department=facilities, sla_due_at=due,
        resolved_at=hours_later(created, 8),
    )

    head = get_report(client_for(make_head(ict)))
    admin = get_report(client_for(make_user("Administrator")))

    assert sla_of(head, "North Campus")["compliance_rate"] == 100.0
    assert sla_of(admin, "North Campus")["compliance_rate"] == 50.0


# Totals and comparison


def names_of(ranking):
    return [row["name"] for row in ranking]


def test_totals_add_up_every_campus_and_unassigned():
    north = make_campus("North Campus")
    south = make_campus("South Campus")
    make_incident(north)
    make_incident(north)
    make_ticket(north)
    make_ticket(south)
    make_ticket(campus=None)

    response = get_report(client_for(make_user("Administrator")))

    assert response.data["totals"]["volumes"] == {
        "incidents": 2, "tickets": 3, "total": 5,
    }


def test_totals_work_out_resolution_times_from_the_records():
    north = make_campus("North Campus")
    south = make_campus("South Campus")
    created = at(2026, 3, 1)
    make_incident(north, when=created, resolved_at=hours_later(created, 2))
    make_incident(south, when=created, resolved_at=hours_later(created, 4))
    make_ticket(south, when=created, resolved_at=hours_later(created, 12))

    response = get_report(client_for(make_user("Administrator")))

    assert response.data["totals"]["resolution_times"] == {
        "resolved": 3,
        "average_hours": 6.0,
        "median_hours": 4.0,
    }


def test_totals_add_up_sla_counts():
    north = make_campus("North Campus")
    south = make_campus("South Campus")
    created = at(2026, 3, 1)
    due = hours_later(created, 4)
    make_incident(
        north, when=created, sla_due_at=due,
        resolved_at=hours_later(created, 2),
    )
    make_incident(
        south, when=created, sla_due_at=due,
        resolved_at=hours_later(created, 9),
    )

    response = get_report(client_for(make_user("Administrator")))

    assert response.data["totals"]["sla"] == {
        "met": 1,
        "breached": 1,
        "pending": 0,
        "not_measured": 0,
        "compliance_rate": 50.0,
    }


def test_empty_report_has_zero_totals_and_empty_rankings():
    response = get_report(client_for(make_user("Administrator")))

    assert response.data["totals"] == {
        "volumes": {"incidents": 0, "tickets": 0, "total": 0},
        "resolution_times": {
            "resolved": 0, "average_hours": None, "median_hours": None,
        },
        "sla": {
            "met": 0,
            "breached": 0,
            "pending": 0,
            "not_measured": 0,
            "compliance_rate": None,
        },
    }
    assert response.data["comparison"] == {
        "most_tickets": [],
        "fastest_resolution": [],
        "best_sla": [],
    }


def test_comparison_ranks_campuses_and_skips_missing_values():
    north = make_campus("North Campus")
    south = make_campus("South Campus")
    make_campus("East Campus")
    created = at(2026, 3, 1)
    due = hours_later(created, 10)
    make_incident(
        north, when=created, sla_due_at=due,
        resolved_at=hours_later(created, 8),
    )
    make_incident(
        north, when=created, sla_due_at=due,
        resolved_at=hours_later(created, 12),
    )
    make_ticket(north)
    make_incident(
        south, when=created, sla_due_at=hours_later(created, 4),
        resolved_at=hours_later(created, 2),
    )

    comparison = get_report(
        client_for(make_user("Administrator"))
    ).data["comparison"]

    assert names_of(comparison["most_tickets"]) == [
        "North Campus", "South Campus", "East Campus",
    ]
    assert [r["value"] for r in comparison["most_tickets"]] == [3, 1, 0]
    assert names_of(comparison["fastest_resolution"]) == [
        "South Campus", "North Campus",
    ]
    assert [r["value"] for r in comparison["fastest_resolution"]] == [
        2.0, 10.0,
    ]
    assert names_of(comparison["best_sla"]) == [
        "South Campus", "North Campus",
    ]
    assert [r["value"] for r in comparison["best_sla"]] == [100.0, 50.0]


def test_comparison_breaks_ties_by_campus_name():
    beta = make_campus("Beta Campus")
    alpha = make_campus("Alpha Campus")
    make_ticket(beta)
    make_ticket(alpha)

    comparison = get_report(
        client_for(make_user("Administrator"))
    ).data["comparison"]

    assert names_of(comparison["most_tickets"]) == [
        "Alpha Campus", "Beta Campus",
    ]


def test_comparison_leaves_out_the_unassigned_block():
    make_campus("North Campus")
    make_ticket(campus=None)

    comparison = get_report(
        client_for(make_user("Administrator"))
    ).data["comparison"]

    assert names_of(comparison["most_tickets"]) == ["North Campus"]


def test_a_department_head_gets_totals_for_their_department():
    ict = make_department("ICT")
    facilities = make_department("Facilities")
    north = make_campus("North Campus")
    make_incident(north, department=ict)
    make_incident(north, department=facilities)

    head = get_report(client_for(make_head(ict)))
    admin = get_report(client_for(make_user("Administrator")))

    assert head.data["totals"]["volumes"]["incidents"] == 1
    assert admin.data["totals"]["volumes"]["incidents"] == 2


# CSV export


def csv_rows(response):
    import csv
    import io

    text = response.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_csv_export_is_a_download_with_a_header_row():
    response = get_report(
        client_for(make_user("Administrator")), export="csv"
    )

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert response["Content-Disposition"] == (
        'attachment; filename="executive-report.csv"'
    )
    rows = csv_rows(response)
    assert rows[0][0] == "Campus"
    assert rows[-1][0] == "All campuses"
    assert len(rows) == 2


def test_csv_has_one_row_per_campus_and_a_totals_row():
    north = make_campus("North Campus")
    make_incident(north)
    make_ticket(north)

    rows = csv_rows(
        get_report(client_for(make_user("Administrator")), export="csv")
    )

    assert rows[1] == [
        "North Campus", "", "1", "1", "2", "0", "", "", "0", "0", "0", "1", "",
    ]
    assert rows[2] == [
        "All campuses", "", "1", "1", "2", "0", "", "", "0", "0", "0", "1", "",
    ]


def test_csv_file_name_shows_the_period():
    response = get_report(
        client_for(make_user("Administrator")),
        export="csv",
        **{"from": "2026-01-01", "to": "2026-03-31"},
    )

    assert response["Content-Disposition"] == (
        'attachment; filename="executive-report-from-2026-01-01'
        '-to-2026-03-31.csv"'
    )


def test_an_unsupported_export_is_rejected():
    response = get_report(
        client_for(make_user("Administrator")), export="xml"
    )

    assert response.status_code == 400
    assert "export" in response.data


def test_an_empty_export_value_gives_the_normal_report():
    response = get_report(
        client_for(make_user("Administrator")), export=""
    )

    assert response.status_code == 200
    assert "campuses" in response.data


def test_csv_export_is_refused_for_other_roles():
    response = get_report(client_for(make_user("Staff")), export="csv")

    assert response.status_code == 403


def test_csv_neutralises_text_that_looks_like_a_formula():
    make_campus('=HYPERLINK("x")')

    rows = csv_rows(
        get_report(client_for(make_user("Administrator")), export="csv")
    )

    assert rows[1][0] == "'=HYPERLINK(\"x\")"


def test_a_department_head_csv_covers_only_their_department():
    ict = make_department("ICT")
    facilities = make_department("Facilities")
    north = make_campus("North Campus")
    make_incident(north, department=ict)
    make_incident(north, department=facilities)

    rows = csv_rows(get_report(client_for(make_head(ict)), export="csv"))

    assert rows[1][2] == "1"
    assert rows[2][2] == "1"
