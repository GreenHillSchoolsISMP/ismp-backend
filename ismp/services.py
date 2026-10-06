from datetime import date

from ismp.models import Incident


def generate_ticket_number():
    today = date.today().strftime("%Y%m%d")

    prefix = f"INC-{today}-"

    existing_tickets = Incident.objects.filter(
        ticket_number__startswith=prefix
    ).count()

    next_number = existing_tickets + 1

    return f"{prefix}{next_number:04d}"


def determine_priority_and_sla(subcategory):
    return subcategory.priority, subcategory.sla

def validate_category_subcategory(category, subcategory):
    return subcategory.category_id == category.id