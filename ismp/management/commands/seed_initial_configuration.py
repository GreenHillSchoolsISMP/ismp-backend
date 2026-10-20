
from django.core.management.base import BaseCommand
from django.db import transaction
from ismp.models import (
    Department,
    Category,
    Subcategory,
    Campus,
)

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


# Presentation content shown in the UI for each department: the short label,
# the tagline and the "about" paragraph. Kept here so the frontend reads this
# text from the API instead of hardcoding it.
DEPARTMENT_PRESENTATION = {
    "ICT": {
        "short_name": "ICT",
        "tagline": "Devices, network and classroom technology",
        "about": (
            "The ICT team keeps the school running: laptops, projectors, "
            "Wi-Fi, printers and every account you use."
        ),
    },
    "Facilities Management": {
        "short_name": "Facilities",
        "tagline": "Buildings, furniture and repairs",
        "about": (
            "Facilities looks after the buildings, furniture, plumbing, "
            "electrical fittings and general repairs."
        ),
    },
    "Security": {
        "short_name": "Security",
        "tagline": "Safety, access control and campus patrols",
        "about": (
            "Security handles access badges, visitor control, lockers, "
            "patrols and any safety concern on campus."
        ),
    },
    "Transport": {
        "short_name": "Transport",
        "tagline": "Bus schedules, routes and trips",
        "about": (
            "Transport manages school buses, routes, pick-up and drop-off, "
            "and transport for school trips."
        ),
    },
    "Student Affairs": {
        "short_name": "Student Life",
        "tagline": "Student welfare and discipline",
        "about": (
            "Student Affairs supports student wellbeing, behaviour, clubs, "
            "dormitory life and general student enquiries."
        ),
    },
    "Administration": {
        "short_name": "Administration",
        "tagline": "Front office, records and general enquiries",
        "about": (
            "Administration runs the front office, school records, "
            "admissions paperwork and general enquiries."
        ),
    },
    "HR": {
        "short_name": "HR",
        "tagline": "Staff records, leave and payroll",
        "about": (
            "HR looks after staff records, leave, payroll queries, "
            "contracts and professional development."
        ),
    },
    "Marketing & Communication": {
        "short_name": "Marketing",
        "tagline": "Brand, events and public information",
        "about": (
            "Marketing manages the school brand, publications, social media, "
            "events and internal communications."
        ),
    },
    "Boarding & Pastoral": {
        "short_name": "Pastoral",
        "tagline": "Wellbeing, guidance and support",
        "about": (
            "Pastoral Care offers guidance, counselling and support for "
            "students, families and staff."
        ),
    },
}


class Command(BaseCommand):
    help = (
        "Seed initial Greenhill departments, categories, "
        "subcategories, and campuses."
    )

    def handle(self, *args, **options):
        with transaction.atomic():
            for department_name, groups in INITIAL_CONFIGURATION.items():
                presentation = DEPARTMENT_PRESENTATION.get(
                    department_name, {}
                )

                department, _ = Department.objects.get_or_create(
                    name=department_name,
                    defaults={
                        "description": "",
                        **presentation,
                    },
                )

                # Keep one parent Category for each department.
                parent, _ = Category.objects.get_or_create(
                    department=department,
                    name=department_name,
                    defaults={"description": ""},
                )

                # The old grouping labels are only configuration
                # organization. Each detail is a direct Subcategory.
                for details in groups.values():
                    for name, priority, sla in details:
                        detail = Subcategory.objects.filter(
                            category=parent,
                            name=name,
                        ).first()

                        if detail is None:
                            Subcategory.objects.create(
                                category=parent,
                                name=name,
                                priority=priority,
                                sla=sla,
                                description="",
                            )

                # Preserve existing department presentation details
                # while filling in any missing values.
                updates = {}
                for field, value in presentation.items():
                    if not getattr(department, field):
                        updates[field] = value

                if updates:
                    for field, value in updates.items():
                        setattr(department, field, value)
                    department.save(update_fields=list(updates))

            for campus_data in INITIAL_CAMPUSES:
                Campus.objects.get_or_create(
                    name=campus_data["name"],
                    defaults={
                        "location": campus_data["location"],
                    },
                )

        self.stdout.write(
            self.style.SUCCESS(
                "Initial departments, categories, subcategories, "
                "and campuses are configured."
            )
        )
