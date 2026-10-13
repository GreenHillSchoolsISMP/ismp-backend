
from django.core.management.base import BaseCommand

from ismp.models import Department, Category, Subcategory, Campus


# Structure: Department -> Category -> Subcategory details.
# Existing subcategory names, priorities, and SLAs are preserved.
INITIAL_CONFIGURATION = {
    "ICT": {
        "Network & Connectivity": [
            ("Campus Outage", "P1", "2–4 hours"),
        ],
        "Classroom Technology": [
            ("Classroom Tech Failure", "P2", "4–8 hours"),
        ],
        "Hardware & Devices": [
            ("Individual Hardware", "P3", "24 hours"),
        ],
        "Accounts & Software": [
            ("Access/Software Provisioning", "P4", "48 hours"),
        ],
    },

    "Facilities Management": {
        "Utilities": [
            ("Critical Utility Breakdown", "P1", "2–4 hours"),
        ],
        "Health & Safety": [
            ("Health & Structural Hazard", "P2", "6–8 hours"),
        ],
        "Maintenance & Repairs": [
            ("Routine Maintenance/Repair", "P3", "24–48 hours"),
        ],
        "Appearance & Improvements": [
            ("Minor Aesthetic Requests", "P4", "3–5 days"),
        ],
    },

    "Security": {
        "Safety & Emergencies": [
            ("Active Safety Breach", "P1", "Immediate (< 1 hour)"),
            ("Crime Scene Management", "P3", "24 hours"),
        ],
        "Access Control": [
            ("Electronic Access Failure", "P2", "2–4 hours"),
        ],
        "Parking & Traffic": [
            ("Parking Management", "P2", "2–4 hours"),
        ],
    },

    "Transport": {
        "Transport Operations": [
            ("Active Transit Breakdown", "P1", "Immediate (< 1 hour)"),
            ("Scheduled Run Unavailability", "P2", "2–4 hours"),
        ],
        "Fleet Maintenance": [
            ("Fleet Maintenance/Repair", "P3", "2–3 days"),
        ],
        "Routes & Scheduling": [
            ("Route & Schedule Changes", "P4", "3–5 days"),
        ],
    },

    "Student Affairs": {
        "Health & Emergencies": [
            ("Student Health/Crisis", "P1", "Immediate (< 1 hour)"),
        ],
        "Discipline & Conduct": [
            ("Disciplinary & Behaviour Case", "P3", "24–48 hours"),
        ],
        "Student Support": [
            ("Welfare Inquiries & Requests", "P4", "3–5 days"),
        ],
    },

    "Administration": {
        "Academic Operations": [
            ("Core Exam/Academic Blocker", "P1", "2–4 hours"),
        ],
        "Meetings & Events": [
            ("Executive Meeting Logistics", "P2", "4 hours"),
        ],
        "Records & Documentation": [
            ("Document Processing & Records", "P3", "24–48 hours"),
        ],
        "Office Supplies": [
            ("General Office Supplies", "P4", "3–5 days"),
        ],
    },

    "HR": {
        "Payroll & Contracts": [
            ("Payroll/Contract Blocker", "P1", "2–4 hours"),
        ],
        "Workplace Safety": [
            ("Physical altercation", "P1", "2–4 hours"),
            ("Accidents (on/off campus)", "P1", "2–4 hours"),
        ],
        "Recruitment & Onboarding": [
            ("Onboarding/Covering", "P4", "8 hours"),
        ],
        "Employee Relations": [
            (
                "Staff Disciplinary/Grievance/Lack of compliance",
                "P3",
                "3–5 days",
            ),
        ],
        "HR Records & Support": [
            ("Routine Inquiries & Records", "P4", "5 days"),
        ],
    },

    "Marketing & Communication": {
        "Brand & Public Relations": [
            ("Severe Brand/PR Emergency", "P1", "1–2 hours"),
        ],
        "Parent Communications": [
            ("Escalated Parent Relations", "P2", "4–8 hours"),
        ],
        "Digital Platforms": [
            ("Digital Platform Outage", "P2", "4 hours"),
        ],
    },

    "Boarding & Pastoral": {
        "Residential Safety & Facilities": [
            ("Residential Emergency", "P1", "Immediate (< 30 min)"),
            ("Living Condition Failure", "P1", "2–4 hours"),
        ],
        "Pastoral Care": [
            ("Pastoral & Matron Care Issue", "P2", "8–12 hours"),
        ],
        "Boarder Welfare": [
            ("Boarder Welfare/Conflict", "P3", "24–48 hours"),
        ],
    },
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
        "Seed initial Greenhill departments, categories, "
        "subcategories, and campuses."
    )

    def handle(self, *args, **options):
        for department_name, categories in INITIAL_CONFIGURATION.items():
            department, _ = Department.objects.update_or_create(
                name=department_name,
                defaults={
                    "description": "",
                },
            )

            for category_name, subcategories in categories.items():
                category, _ = Category.objects.update_or_create(
                    department=department,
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
