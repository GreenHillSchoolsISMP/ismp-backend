from django.core.management.base import BaseCommand
from django.db import transaction

from ismp.models import (
    Campus,
    Category,
    Department,
    Subcategory,
)


INITIAL_CONFIGURATION = {
    "ICT": {
        "Network & Connectivity": [
            ("Internet or network down across campus", "P1", "2–4 hours"),
        ],
        "Classroom Technology": [
            (
                "Projector, screen or classroom device not working",
                "P2",
                "4–8 hours",
            ),
        ],
        "Hardware & Devices": [
            ("My laptop, computer or printer has a problem", "P3", "24 hours"),
        ],
        "Accounts & Software": [
            ("I need an account, access or software", "P4", "48 hours"),
        ],
    },

    "Facilities Management": {
        "Utilities": [
            ("No power, water or other essential service", "P1", "2–4 hours"),
        ],
        "Health & Safety": [
            ("Unsafe building or health hazard", "P2", "6–8 hours"),
        ],
        "Maintenance & Repairs": [
            ("Something needs fixing", "P3", "24–48 hours"),
        ],
        "Appearance & Improvements": [
            ("Painting, decor or small improvements", "P4", "3–5 days"),
        ],
    },

    "Security": {
        "Safety & Emergencies": [
            (
                "Emergency: someone is in danger or has broken in",
                "P1",
                "Immediate (< 1 hour)",
            ),
            ("Theft or crime to report", "P3", "24 hours"),
        ],
        "Access Control": [
            ("Door, gate or access card not working", "P2", "2–4 hours"),
        ],
        "Parking & Traffic": [
            ("Parking problem", "P2", "2–4 hours"),
        ],
    },

    "Transport": {
        "Transport Operations": [
            ("Bus has broken down on the road", "P1", "Immediate (< 1 hour)"),
            ("Bus did not turn up for a planned trip", "P2", "2–4 hours"),
        ],
        "Fleet Maintenance": [
            ("Bus needs repair or servicing", "P3", "2–3 days"),
        ],
        "Routes & Scheduling": [
            ("Request to change a route or timetable", "P4", "3–5 days"),
        ],
    },

    "Student Affairs": {
        "Health & Emergencies": [
            (
                "Student is sick, hurt or in crisis",
                "P1",
                "Immediate (< 1 hour)",
            ),
        ],
        "Discipline & Conduct": [
            ("Student behaviour or discipline concern", "P3", "24–48 hours"),
        ],
        "Student Support": [
            ("Student support question or request", "P4", "3–5 days"),
        ],
    },

    "Administration": {
        "Academic Operations": [
            ("Problem stopping exams or lessons", "P1", "2–4 hours"),
        ],
        "Meetings & Events": [
            ("Set up a leadership meeting", "P2", "4 hours"),
        ],
        "Records & Documentation": [
            ("Documents, letters or records request", "P3", "24–48 hours"),
        ],
        "Office Supplies": [
            ("Request for office supplies", "P4", "3–5 days"),
        ],
    },

    "HR": {
        "Payroll & Contracts": [
            ("Salary or contract problem", "P1", "2–4 hours"),
        ],
        "Workplace Safety": [
            ("Fight or physical conflict between staff", "P1", "2–4 hours"),
            ("Accident or injury (at school or away)", "P1", "2–4 hours"),
        ],
        "Recruitment & Onboarding": [
            ("New staff setup or cover for absent staff", "P4", "8 hours"),
        ],
        "Employee Relations": [
            ("Staff complaint or rule-breaking", "P3", "3–5 days"),
        ],
        "HR Records & Support": [
            ("General HR question or record request", "P4", "5 days"),
        ],
    },

    "Marketing & Communication": {
        "Brand & Public Relations": [
            ("Serious issue harming the school's image", "P1", "1–2 hours"),
        ],
        "Parent Communications": [
            ("Upset parent needs urgent attention", "P2", "4–8 hours"),
        ],
        "Digital Platforms": [
            ("Website or social media not working", "P2", "4 hours"),
        ],
    },

    "Boarding & Pastoral": {
        "Residential Safety & Facilities": [
            ("Emergency in the dormitory", "P1", "Immediate (< 30 min)"),
            (
                "Dormitory not livable (water, power, beds)",
                "P1",
                "2–4 hours",
            ),
        ],
        "Pastoral Care": [
            ("Matron or care concern", "P2", "8–12 hours"),
        ],
        "Boarder Welfare": [
            ("Boarder wellbeing or conflict", "P3", "24–48 hours"),
        ],
    },
}


# Old technical name -> new plain-language name.
# Used to rename EXISTING rows in place, so their IDs, tickets, priorities
# and SLAs stay exactly as they are. Safe to leave here permanently:
# once the old names are gone, these entries simply do nothing.
SUBCATEGORY_RENAMES = {
    # ICT
    "Campus Outage": "Internet or network down across campus",
    "Classroom Tech Failure": (
        "Projector, screen or classroom device not working"
    ),
    "Individual Hardware": "My laptop, computer or printer has a problem",
    "Access/Software Provisioning": "I need an account, access or software",
    # Facilities Management
    "Critical Utility Breakdown": "No power, water or other essential service",
    "Health & Structural Hazard": "Unsafe building or health hazard",
    "Routine Maintenance/Repair": "Something needs fixing",
    "Minor Aesthetic Requests": "Painting, decor or small improvements",
    # Security
    "Active Safety Breach": (
        "Emergency: someone is in danger or has broken in"
    ),
    "Crime Scene Management": "Theft or crime to report",
    "Electronic Access Failure": "Door, gate or access card not working",
    "Parking Management": "Parking problem",
    # Transport
    "Active Transit Breakdown": "Bus has broken down on the road",
    "Scheduled Run Unavailability": "Bus did not turn up for a planned trip",
    "Fleet Maintenance/Repair": "Bus needs repair or servicing",
    "Route & Schedule Changes": "Request to change a route or timetable",
    # Student Affairs
    "Student Health/Crisis": "Student is sick, hurt or in crisis",
    "Disciplinary & Behaviour Case": "Student behaviour or discipline concern",
    "Welfare Inquiries & Requests": "Student support question or request",
    # Administration
    "Core Exam/Academic Blocker": "Problem stopping exams or lessons",
    "Executive Meeting Logistics": "Set up a leadership meeting",
    "Document Processing & Records": "Documents, letters or records request",
    "General Office Supplies": "Request for office supplies",
    # HR
    "Payroll/Contract Blocker": "Salary or contract problem",
    "Physical altercation": "Fight or physical conflict between staff",
    "Accidents (on/off campus)": "Accident or injury (at school or away)",
    "Onboarding/Covering": "New staff setup or cover for absent staff",
    "Staff Disciplinary/Grievance/Lack of compliance": (
        "Staff complaint or rule-breaking"
    ),
    "Routine Inquiries & Records": "General HR question or record request",
    # Marketing & Communication
    "Severe Brand/PR Emergency": "Serious issue harming the school's image",
    "Escalated Parent Relations": "Upset parent needs urgent attention",
    "Digital Platform Outage": "Website or social media not working",
    # Boarding & Pastoral
    "Residential Emergency": "Emergency in the dormitory",
    "Living Condition Failure": "Dormitory not livable (water, power, beds)",
    "Pastoral & Matron Care Issue": "Matron or care concern",
    "Boarder Welfare/Conflict": "Boarder wellbeing or conflict",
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
        "subcategories, and campuses. Existing subcategories with the old "
        "technical names are renamed in place to plain-language names."
    )

    def rename_existing_subcategories(self, department):
        """
        Rename old-named subcategories of this department in place.

        Only the name changes: the row keeps its ID, tickets, priority and
        SLA. If a row with the new name already exists in the same category,
        the old row is left untouched (and a warning is shown) so that no
        duplicate or unique-constraint clash can happen.
        """
        renamed = 0

        for old_name, new_name in SUBCATEGORY_RENAMES.items():
            old_rows = Subcategory.objects.filter(
                category__department=department,
                name=old_name,
            )

            for row in old_rows:
                clash = Subcategory.objects.filter(
                    category=row.category,
                    name=new_name,
                ).exists()

                if clash:
                    self.stderr.write(
                        self.style.WARNING(
                            f"Skipped renaming '{old_name}' (id={row.pk}): "
                            f"'{new_name}' already exists in the same "
                            "category. Please review manually."
                        )
                    )
                    continue

                row.name = new_name
                row.save(update_fields=["name"])
                renamed += 1

        return renamed

    def handle(self, *args, **options):
        total_renamed = 0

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

                # Step 1: rename existing rows BEFORE creating anything, so
                # the create step below finds them under their new names
                # and does not insert duplicates.
                total_renamed += self.rename_existing_subcategories(
                    department
                )

                # Step 2: create any subcategory that is still missing.
                # The old grouping labels are only configuration
                # organization. Each detail is a direct Subcategory.
                # The lookup covers the whole department so a row that sits
                # in another category of the same department is never
                # duplicated.
                for details in groups.values():
                    for name, priority, sla in details:
                        exists = Subcategory.objects.filter(
                            category__department=department,
                            name=name,
                        ).exists()

                        if not exists:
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
                "and campuses are configured. "
                f"Subcategories renamed: {total_renamed}."
            )
        )