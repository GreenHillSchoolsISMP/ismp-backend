from datetime import date
import re

from ismp.models import Incident

# Generate a unique ticket number for a new incident.
def generate_ticket_number():
    today = date.today().strftime("%Y%m%d")

    # Get all existing incident ticket numbers.
    ticket_numbers = Incident.objects.values_list(
        "ticket_number",
        flat=True,
    )

    # Find the highest sequence number across all dates.
    highest_number = 0

    for ticket_number in ticket_numbers:
        match = re.search(r"-(\d{4,})$", ticket_number or "")

        if match:
            sequence_number = int(match.group(1))
            highest_number = max(
                highest_number,
                sequence_number,
            )

    next_number = highest_number + 1

    return f"INC-{today}-{next_number:04d}"

# Determine the priority and SLA based on the subcategory of the incident.
def determine_priority_and_sla(subcategory):
    return subcategory.priority, subcategory.sla

# Validate that the given subcategory belongs to the specified category.
def validate_category_subcategory(category, subcategory):
    return subcategory.category_id == category.id
def get_routing_destination(
    ticket_type,
    campus=None,
    category=None,
):
    """Return the destination campus from the best active routing rule."""
    from ismp.models import RoutingRule

    rules = RoutingRule.objects.filter(
        ticket_type=ticket_type,
        is_active=True,
    ).select_related("campus", "destination_campus")

    candidates = []

    # Highest priority: exact category and source campus.
    if category is not None and campus is not None:
        candidates.append(
            rules.filter(category=category, campus=campus)
        )

    # Next: category-only rule.
    if category is not None:
        candidates.append(
            rules.filter(category=category, campus__isnull=True)
        )

    # Next: source-campus-only rule.
    if campus is not None:
        candidates.append(
            rules.filter(category__isnull=True, campus=campus)
        )

    # Lowest priority: default rule.
    candidates.append(
        rules.filter(
            category__isnull=True,
            campus__isnull=True,
            is_default=True,
        )
    )

    for matching_rules in candidates:
        rule = matching_rules.order_by("id").first()
        if rule is not None:
            return rule.destination_campus

    return None
