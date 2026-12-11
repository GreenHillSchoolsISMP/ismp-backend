"""Gastroenteritis cross-domain rule.

3 or more Sickbay cases with the dedicated title, on the same campus,
within 2 hours, automatically open a P1 Kitchen ticket (Food Safety &
Hazards) and a P1 Facilities ticket (Water Quality Testing).
"""

import logging
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ismp.tiers import notify_new_ticket
from ismp.audit import record_status_history_started, record_ticket_created
from ismp.auto_assignment import auto_assign
from ismp.models import Campus, Incident, OutbreakAlert, Subcategory

# Adjust this import to the module that defines generate_ticket_number.
from ismp.services import generate_ticket_number
from ismp.sla_clock import start_clock
from ismp.ticket_status import KIND_INCIDENT

logger = logging.getLogger(__name__)

OUTBREAK_TITLE = "Vomiting, diarrhoea or suspected food poisoning"
SICKBAY = "Sickbay (Infirmary)"
THRESHOLD = 3
WINDOW = timedelta(hours=2)
COOLDOWN = timedelta(hours=24)
KEYWORDS = ("vomit", "diarrh", "food poisoning", "gastro", "stomach bug")
KITCHEN_TARGET = ("Kitchen & Catering", "Food Safety & Hazards")
FACILITIES_TARGET = ("Facilities Management", "Water Quality Testing")

def is_gastro_title(title):
    lowered = (title or "").lower()
    return title == OUTBREAK_TITLE or any(k in lowered for k in KEYWORDS)


def _gastro_filter():
    query = Q(title=OUTBREAK_TITLE)
    for keyword in KEYWORDS:
        query |= Q(title__icontains=keyword)
    return query

def _create_system_ticket(target, campus, title, description, cases):
    department_name, subcategory_name = target
    subcategory = (
        Subcategory.objects.select_related("category__department")
        .filter(
            category__department__name=department_name,
            name=subcategory_name,
            is_active=True,
        )
        .first()
    )
    if subcategory is None:
        logger.warning("Outbreak rule: %s not found", subcategory_name)
        return None

    category = subcategory.category
    now = timezone.now()
    incident = Incident.objects.create(
        requester=None,
        reporter_name="ISMP outbreak rule",
        department=category.department,
        category=category,
        subcategory=subcategory,
        campus=campus,
        title=title,
        location=campus.name,
        description=description,
        priority="P1",
        sla=subcategory.sla,
        **start_clock(category.pk, "P1", now),
        unpicked_since=now,
        ticket_number=generate_ticket_number(),
        source="portal",
    )
    record_status_history_started("incident", incident)
    record_ticket_created(
        "incident",
        incident,
        reason="Created automatically by the gastroenteritis rule",
    )
    auto_assign(KIND_INCIDENT, incident)
    notify_new_ticket(KIND_INCIDENT, incident)
    return incident


def check_outbreak(incident):
    """Create the alert and both tickets when the rule is met."""

    if (
        not is_gastro_title(incident.title)
        or incident.department is None
        or incident.department.name != SICKBAY
    ):
        return None

    with transaction.atomic():
        # Serialise concurrent reports for the same campus.
        campus = Campus.objects.select_for_update().get(pk=incident.campus_id)

        cases = list(
            Incident.objects.filter(
                department=incident.department,
                campus=campus,
                created_at__gte=incident.created_at - WINDOW,
                created_at__lte=incident.created_at,
                ).filter(_gastro_filter())
            )
        
        if len(cases) < THRESHOLD:
            return None

        recent_alert = OutbreakAlert.objects.filter(
            campus=campus,
            created_at__gte=timezone.now() - COOLDOWN,
        ).exists()
        if recent_alert:
            return None

        summary = (
            f"{len(cases)} Sickbay cases of vomiting/diarrhoea were reported "
            f"on {campus.name} within 2 hours "
            f"(latest: {incident.ticket_number}). "
        )
        kitchen = _create_system_ticket(
            KITCHEN_TARGET,
            campus,
            "Suspected food poisoning cluster: check food safety",
            summary + "Inspect recent meals, storage and food handling.",
            cases,
        )
        facilities = _create_system_ticket(
            FACILITIES_TARGET,
            campus,
            "Water testing after a suspected food-poisoning cluster",
            summary + "Test the drinking and kitchen water supply.",
            cases,
        )

        alert = OutbreakAlert.objects.create(
            campus=campus,
            case_count=len(cases),
            kitchen_incident=kitchen,
            facilities_incident=facilities,
        )
        alert.sickbay_incidents.set(cases)
        return alert