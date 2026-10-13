from datetime import date
import re

from ismp.models import Incident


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


def determine_priority_and_sla(subcategory):
    return subcategory.priority, subcategory.sla


def validate_category_subcategory(category, subcategory):
    return subcategory.category_id == category.id

