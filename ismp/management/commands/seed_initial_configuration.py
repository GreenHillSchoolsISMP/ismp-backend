from django.core.management.base import BaseCommand

from ismp.models import Category, Subcategory, Campus


INITIAL_CONFIGURATION = {
    "ICT": [
        ("Campus Outage", "P1", "2–4 hours"),
        ("Classroom Tech Failure", "P2", "4–8 hours"),
        ("Individual Hardware", "P3", "24 hours"),
        ("Access/Software Provisioning", "P4", "48 hours"),
    ],

    "Facilities Management": [
        ("Critical Utility Breakdown", "P1", "2–4 hours"),
        ("Health & Structural Hazard", "P2", "6–8 hours"),
        ("Routine Maintenance/Repair", "P3", "24–48 hours"),
        ("Minor Aesthetic Requests", "P4", "3–5 days"),
    ],

    "Security": [
        ("Active Safety Breach", "P1", "Immediate (< 1 hour)"),
        ("Electronic Access Failure", "P2", "2–4 hours"),
        ("Parking Management", "P2", "2–4 hours"),
        ("Crime Scene Management", "P3", "24 hours"),
    ],

    "Transport": [
        ("Active Transit Breakdown", "P1", "Immediate (< 1 hour)"),
        ("Scheduled Run Unavailability", "P2", "2–4 hours"),
        ("Fleet Maintenance/Repair", "P3", "2–3 days"),
        ("Route & Schedule Changes", "P4", "3–5 days"),
    ],

    "Student Affairs": [
        ("Student Health/Crisis", "P1", "Immediate (< 1 hour)"),
        ("Disciplinary & Behaviour Case", "P3", "24–48 hours"),
        ("Welfare Inquiries & Requests", "P4", "3–5 days"),
    ],

    "Administration": [
        ("Core Exam/Academic Blocker", "P1", "2–4 hours"),
        ("Executive Meeting Logistics", "P2", "4 hours"),
        ("Document Processing & Records", "P3", "24–48 hours"),
        ("General Office Supplies", "P4", "3–5 days"),
    ],

    "HR": [
        ("Payroll/Contract Blocker", "P1", "2–4 hours"),
        ("Physical altercation", "P1", "2–4 hours"),
        ("Accidents (on/off campus)", "P1", "2–4 hours"),
        ("Onboarding/Covering", "P4", "8 hours"),
        (
            "Staff Disciplinary/Grievance/Lack of compliance",
            "P3",
            "3–5 days",
        ),
        ("Routine Inquiries & Records", "P4", "5 days"),
    ],

    "Marketing & Communication": [
        ("Severe Brand/PR Emergency", "P1", "1–2 hours"),
        ("Escalated Parent Relations", "P2", "4–8 hours"),
        ("Digital Platform Outage", "P2", "4 hours"),
    ],

    "Boarding & Pastoral": [
        ("Residential Emergency", "P1", "Immediate (< 30 min)"),
        ("Living Condition Failure", "P1", "2–4 hours"),
        ("Pastoral & Matron Care Issue", "P2", "8–12 hours"),
        ("Boarder Welfare/Conflict", "P3", "24–48 hours"),
    ],
}


INITIAL_CAMPUSES = [
    {
        "name": "Greenhill Kibuli",
        "location": "Kibuli",
    },
    {
        "name": "Greenhill International",
        "location": "Kansanga",
    },
    {
        "name": "Greenhill Buwaate",
        "location": "Buwaate",
    },
]


class Command(BaseCommand):
    help = (
        "Seed initial Greenhill incident categories, "
        "subcategories, and campuses."
    )

    def handle(self, *args, **options):

        for category_name, subcategories in INITIAL_CONFIGURATION.items():

            category, _ = Category.objects.update_or_create(
                name=category_name,
                defaults={
                    "description": "",
                },
            )

            for name, priority, sla in subcategories:

                Subcategory.objects.update_or_create(
                    category=category,
                    name=name,
                    defaults={
                        "priority": priority,
                        "sla": sla,
                        "description": "",
                    },
                )

        for campus_data in INITIAL_CAMPUSES:

            Campus.objects.update_or_create(
                name=campus_data["name"],
                defaults={
                    "location": campus_data["location"],
                },
            )

        self.stdout.write(
            self.style.SUCCESS(
                "Initial incident configuration seeded successfully."
            )
        )