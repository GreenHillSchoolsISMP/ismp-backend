"""Review, confirm, approve: what the officer sees and what the requester is told."""

from datetime import timedelta

import pytest
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from ismp.models import (
    Campus,
    Department,
    Resource,
    ResourceAllocation,
    Service,
    ServiceCategory,
    ServiceCertificate,
    ServiceRequest,
    TicketAuditEntry,
    UserProfile,
)
from ismp.resource_allocation import reserve
from ismp.service_catalogue_structure import CATALOGUE_STRUCTURE
from ismp.service_kinds import (
    BOOKING,
    BOOKING_SERVICES,
    STOCK,
    STOCK_SERVICES,
    TASK,
    kind_of,
)
from ismp.ticket_closure_info import closed_by

pytestmark = pytest.mark.django_db

START = (timezone.now() + timedelta(days=5)).replace(hour=6, minute=0, second=0, microsecond=0)
END = START + timedelta(hours=8)


def local(moment):
    return timezone.localtime(moment).strftime("%Y-%m-%dT%H:%M")


@pytest.fixture(autouse=True)
def inline_mail(monkeypatch, settings):
    monkeypatch.setattr("ismp.requester_email._dispatch", lambda job, *args: job(*args))
    settings.ISMP_PUBLIC_URL = "https://app.example.test"
    settings.ISMP_STATUS_EMAILS = True
    settings.ISMP_PROCUREMENT_URL = "https://buy.example.test/start"


@pytest.fixture
def world():
    User = get_user_model()
    ict = Department.objects.create(name="ICT")
    campus = Campus.objects.create(name="International")
    category = ServiceCategory.objects.create(name="Support")
    officer = User.objects.create_user("proscovia", email="proscovia@example.com", password="pass12345")
    UserProfile.objects.create(
        user=officer, role="Campus Action Officer", campus=campus, department=ict,
        full_name="Proscovia Nakato", phone="+256700111222",
    )
    requester = User.objects.create_user("belinda", email="belinda@example.com", password="pass12345")

    def service(name, kind):
        return Service.objects.create(
            name=name, description=name, category=category, department=ict,
            approval_person="Coordinator", fulfilment_target="3 days", fulfilment_kind=kind,
        )

    client = APIClient()
    client.force_authenticate(officer)
    return type("World", (), {
        "ict": ict, "campus": campus, "officer": officer, "requester": requester, "client": client,
        "task": service("Data backup or restore", TASK),
        "stock": service("Borrow IT equipment", STOCK),
        "booking": service("Book a computer lab", BOOKING),
    })


_count = {"n": 0}


def make_ticket(world, service, details=None, **extra):
    _count["n"] += 1
    fields = {
        "ticket_type": "SERVICE", "status": "IN_PROGRESS", "ticketNumber": f"REQ-REV-{_count['n']:04d}",
        "requester": world.requester, "department": world.ict, "campus": world.campus, "service": service,
        "category": "Support", "title": service.name, "description": "x", "reportedBy": "belinda",
        "assigned_to": world.officer, "accepted_at": timezone.now(), "service_details": details or {},
    }
    fields.update(extra)
    return ServiceRequest.objects.create(**fields)


def review(world, ticket):
    response = world.client.get(reverse("ticket-review", args=[ticket.ticketNumber]))
    assert response.status_code == 200, response.data
    return response.data


def act(world, ticket, action, **payload):
    url = reverse("ticket-lifecycle", args=[ticket.ticketNumber])
    return world.client.post(url, {"action": action, **payload}, format="json")


def laptops(world, total=20):
    return Resource.objects.create(
        name="Laptop", resource_type=Resource.TYPE_IT, department=world.ict, campus=world.campus,
        total_quantity=total,
    )


def borrow_details(quantity=10):
    return {"quantity": quantity, "needed_from": local(START), "return_by": local(END), "item": "Laptop"}


# ---- the kinds -------------------------------------------------------------


def test_every_listed_service_is_in_the_catalogue():
    names = {sv["name"] for d in CATALOGUE_STRUCTURE for sb in d["subcategories"] for sv in sb["services"]}
    assert STOCK_SERVICES <= names
    assert BOOKING_SERVICES <= names
    assert not (STOCK_SERVICES & BOOKING_SERVICES)


def test_a_service_starts_with_the_kind_its_name_gives():
    assert kind_of("Borrow IT equipment") == STOCK
    assert kind_of("School bus booking for field trip or sport fixture") == BOOKING
    assert kind_of("Data backup or restore") == TASK
    assert kind_of("Something nobody listed") == TASK


# ---- review ----------------------------------------------------------------


def test_reviewing_a_task_shows_the_officer_and_their_calendar(world):
    busy = make_ticket(
        world, world.task, scheduled_start=START + timedelta(hours=1), scheduled_end=START + timedelta(hours=3),
        approved_at=timezone.now(),
    )
    ticket = make_ticket(world, world.task, {"start": local(START + timedelta(hours=2)), "end": local(END)})

    data = review(world, ticket)

    assert data["kind"] == "task"
    assert data["options"] is None
    assert data["provider"]["name"] == "Proscovia Nakato"
    assert data["provider"]["email"] == "proscovia@example.com"
    assert data["provider"]["phone"] == "+256700111222"
    assert data["schedule"]["open"] >= 2
    assert [slot["ticket_number"] for slot in data["schedule"]["slots"]] == [busy.ticketNumber]
    assert [slot["ticket_number"] for slot in data["schedule"]["clashes"]] == [busy.ticketNumber]


def test_a_task_far_from_other_work_has_no_clash(world):
    make_ticket(world, world.task, scheduled_start=START + timedelta(days=2), scheduled_end=START + timedelta(days=2, hours=1))
    ticket = make_ticket(world, world.task, {"start": local(START), "end": local(START + timedelta(hours=1))})

    assert review(world, ticket)["schedule"]["clashes"] == []


def test_reviewing_stock_shows_the_quantity_asked_against_the_quantity_free(world):
    laptops(world, total=20)
    ticket = make_ticket(world, world.stock, borrow_details(quantity=10))

    data = review(world, ticket)

    assert data["kind"] == "stock"
    assert data["asked"]["quantity"] == 10
    laptop = next(item for item in data["options"]["resources"] if item["name"] == "Laptop")
    assert laptop["free"] == 20
    assert data["options"]["needs_resource"] is True


def test_stock_already_out_on_loan_is_not_free(world):
    laptop = laptops(world, total=20)
    earlier = make_ticket(world, world.stock, borrow_details(quantity=15), approved_at=timezone.now())
    reserve(laptop, earlier, world.officer, 15, START, END)
    ticket = make_ticket(world, world.stock, borrow_details(quantity=10))

    data = review(world, ticket)

    assert next(item for item in data["options"]["resources"] if item["name"] == "Laptop")["free"] == 5


def test_reviewing_a_booking_shows_the_calendar_of_the_item(world):
    lab = Resource.objects.create(
        name="Computer lab 1", resource_type=Resource.TYPE_VENUE, department=world.ict, campus=world.campus,
        total_quantity=1, is_bookable=True,
    )
    held = make_ticket(world, world.booking, approved_at=timezone.now())
    reserve(lab, held, world.officer, 1, START, END)
    ticket = make_ticket(
        world, world.booking, {"which_lab": "Computer lab 1", "start": local(START), "end": local(END)}
    )

    data = review(world, ticket)

    assert data["kind"] == "booking"
    row = next(item for item in data["options"]["resources"] if item["name"] == "Computer lab 1")
    assert row["free"] == 0
    assert row["clashes"]


def test_a_service_nobody_classified_is_still_reviewed_as_stock_when_it_asks_for_a_return(world):
    laptops(world)
    ticket = make_ticket(world, world.task, borrow_details())

    assert review(world, ticket)["kind"] == "stock"


# ---- approve with an offer, and the email ------------------------------------


def test_approving_less_than_was_asked_tells_the_requester_what_they_are_getting(
    world, django_capture_on_commit_callbacks
):
    laptop = laptops(world, total=20)
    ticket = make_ticket(world, world.stock, borrow_details(quantity=10))

    with django_capture_on_commit_callbacks(execute=True):
        response = act(
            world, ticket, "approve", resource=laptop.pk, quantity=6,
            message="Only six are charged. The rest come on Monday.",
        )

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.offer["asked"]["quantity"] == 10
    assert ticket.offer["offered"]["quantity"] == 6
    assert ticket.offer["offered"]["item"] == "Laptop"
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: Approved"
    page = mail.outbox[0].alternatives[0][0]
    assert "Your request has been approved." in page
    assert "Proscovia Nakato" in page
    assert "proscovia@example.com" in page
    assert "+256700111222" in page
    assert "You asked for" in page and "Being provided" in page
    assert "(changed)" in page
    assert "Only six are charged." in page
    assert "Proscovia Nakato" in mail.outbox[0].body


def test_approving_exactly_what_was_asked_does_not_say_changed(world, django_capture_on_commit_callbacks):
    laptop = laptops(world, total=20)
    ticket = make_ticket(world, world.stock, borrow_details(quantity=10))

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "approve", resource=laptop.pk, quantity=10)

    page = mail.outbox[0].alternatives[0][0]
    assert "(changed)" not in page


def test_approving_a_booking_can_offer_different_times(world, django_capture_on_commit_callbacks):
    lab = Resource.objects.create(
        name="Computer lab 1", resource_type=Resource.TYPE_VENUE, department=world.ict, campus=world.campus,
        total_quantity=1, is_bookable=True,
    )
    ticket = make_ticket(
        world, world.booking, {"which_lab": "Computer lab 1", "start": local(START), "end": local(END)}
    )
    later = START + timedelta(hours=2)

    with django_capture_on_commit_callbacks(execute=True):
        response = act(world, ticket, "approve", resource=lab.pk, starts_at=later.isoformat(), ends_at=END.isoformat())

    assert response.status_code == 200, response.data
    held = ResourceAllocation.objects.get(service_request=ticket)
    assert held.starts_at == later
    assert ticket.__class__.objects.get(pk=ticket.pk).offer["offered"]["starts_at"] == later.isoformat()
    assert "(changed)" in mail.outbox[0].alternatives[0][0]


def test_approving_a_task_puts_it_on_the_officers_calendar(world, django_capture_on_commit_callbacks):
    ticket = make_ticket(world, world.task, {"start": local(START), "end": local(END)})
    when = START + timedelta(hours=3)

    with django_capture_on_commit_callbacks(execute=True):
        response = act(
            world, ticket, "approve", scheduled_start=when.isoformat(),
            scheduled_end=(when + timedelta(hours=1)).isoformat(),
        )

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.scheduled_start == when
    other = make_ticket(world, world.task)
    assert [slot["ticket_number"] for slot in review(world, other)["schedule"]["slots"]] == [ticket.ticketNumber]
    assert "When" in mail.outbox[0].alternatives[0][0]


def test_a_task_can_still_be_approved_with_no_time(world):
    ticket = make_ticket(world, world.task)

    response = act(world, ticket, "approve")

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.approved_at is not None and ticket.scheduled_start is None


def test_an_end_before_the_start_is_refused(world):
    ticket = make_ticket(world, world.task)

    response = act(
        world, ticket, "approve", scheduled_start=END.isoformat(), scheduled_end=START.isoformat()
    )

    assert response.status_code == 400
    assert "scheduled_end" in response.data


# ---- forward to procurement --------------------------------------------------


def test_forwarding_to_procurement_closes_the_request_and_sends_the_link(
    world, django_capture_on_commit_callbacks
):
    ticket = make_ticket(world, world.task)

    with django_capture_on_commit_callbacks(execute=True):
        response = act(world, ticket, "forward_procurement", reason="Needs purchasing.")

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ticket.closed_at is not None
    assert closed_by("service", ticket) == "procurement"
    assert TicketAuditEntry.objects.filter(
        service_request=ticket, action=TicketAuditEntry.ACTION_FORWARDED_TO_PROCUREMENT
    ).exists()
    assert len(mail.outbox) == 1
    assert mail.outbox[0].subject == f"{ticket.ticketNumber}: Forwarded"
    page = mail.outbox[0].alternatives[0][0]
    assert "Please use the procurement system." in page
    assert "https://buy.example.test/start" in page
    assert "Open the procurement system" in page
    # Procurement is not ISMP doing the work: no certificate, no certificate email.
    assert ServiceCertificate.objects.filter(service_request=ticket).count() == 0


def test_declining_a_request_makes_no_certificate(world, django_capture_on_commit_callbacks):
    ticket = make_ticket(world, world.task)

    with django_capture_on_commit_callbacks(execute=True):
        response = act(world, ticket, "decline", reason="Not something we do.")

    assert response.status_code == 200, response.data
    ticket.refresh_from_db()
    assert ticket.status == "CLOSED"
    assert ServiceCertificate.objects.filter(service_request=ticket).count() == 0
    assert not any("certificate" in m.subject.lower() for m in mail.outbox)


def test_forwarding_an_approved_request_lets_go_of_what_was_set_aside(world):
    laptop = laptops(world, total=20)
    ticket = make_ticket(world, world.stock, borrow_details(quantity=10))
    act(world, ticket, "approve", resource=laptop.pk, quantity=10)
    assert ResourceAllocation.objects.get(service_request=ticket).status == ResourceAllocation.STATUS_RESERVED

    response = act(world, ticket, "forward_procurement", reason="Needs purchasing.")

    assert response.status_code == 200, response.data
    assert ResourceAllocation.objects.get(service_request=ticket).status == ResourceAllocation.STATUS_RELEASED


def test_a_request_that_is_already_done_cannot_be_forwarded(world):
    ticket = make_ticket(world, world.task)
    act(world, ticket, "approve")
    act(world, ticket, "complete", summary="Backed up and checked.")

    assert act(world, ticket, "forward_procurement", reason="Needs purchasing.").status_code == 409


def test_forwarding_needs_the_ticket_to_be_accepted_first(world):
    ticket = make_ticket(world, world.task, accepted_at=None, assigned_to=None)

    assert act(world, ticket, "forward_procurement", reason="Needs purchasing.").status_code == 409


def test_forwarding_does_not_ask_the_requester_to_confirm_anything(world, django_capture_on_commit_callbacks):
    ticket = make_ticket(world, world.task)

    with django_capture_on_commit_callbacks(execute=True):
        act(world, ticket, "forward_procurement", reason="Needs a quotation first.")

    assert all("Confirm your" not in m.alternatives[0][0] for m in mail.outbox)
    ticket.refresh_from_db()
    assert "Needs a quotation first." in ticket.resolution_summary


def test_forwarding_needs_a_note(world):
    ticket = make_ticket(world, world.task)

    for payload in ({}, {"reason": ""}, {"reason": "   "}):
        response = act(world, ticket, "forward_procurement", **payload)
        assert response.status_code == 400
        assert "reason" in response.data

    ticket.refresh_from_db()
    assert ticket.status != "CLOSED"


def test_the_forwarding_note_reaches_the_requester(world, django_capture_on_commit_callbacks):
    ticket = make_ticket(world, world.task)

    with django_capture_on_commit_callbacks(execute=True):
        response = act(world, ticket, "forward_procurement", reason="Needs a quotation first.")

    assert response.status_code == 200, response.data
    page = mail.outbox[0].alternatives[0][0]
    assert "A note from the team." in page
    assert "Needs a quotation first." in page


def test_the_approval_email_shows_when_the_work_starts_and_ends(world, django_capture_on_commit_callbacks):
    from ismp.requester_email import _moment_text

    ticket = make_ticket(world, world.task)

    with django_capture_on_commit_callbacks(execute=True):
        response = act(
            world, ticket, "approve", scheduled_start=START.isoformat(), scheduled_end=END.isoformat()
        )

    assert response.status_code == 200, response.data
    expected = f"{_moment_text(START.isoformat())} to {_moment_text(END.isoformat())}"
    pages = [m.alternatives[0][0] for m in mail.outbox if m.alternatives]
    assert any(expected in page for page in pages)
