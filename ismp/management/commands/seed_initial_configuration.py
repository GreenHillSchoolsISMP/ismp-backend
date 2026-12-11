from django.core.management.base import BaseCommand
from django.db import transaction

from ismp.incident_title_defaults import INCIDENT_TITLE_DEFAULTS
from ismp.models import (
    School,
    Campus,
    Category,
    Department,
    IncidentTitleOption,
    Subcategory,
)

# Subcategory names follow the Incident Types & Priority Matrix document.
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
        "Systems & Cameras": [
            ("Access to school systems", "P1", "2–4 hours"),
            ("Camera system", "P3", "24 hours"),
            ("Executive Meeting Logistics", "P2", "4 hours"),
        ],
    },

    "Facilities Management": {
        "Utilities": [
            ("Critical Utility Breakdown", "P1", "2–4 hours"),
            ("Water Quality Testing", "P1", "2–4 hours"),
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
         "Venues & Bookings": [
            ("Venue bookings", "P3", "24–48 hours"),
        ],
    },

    "Security": {
        "Safety & Emergencies": [
            ("Active Safety Breach", "P1", "Immediate (< 1 hour)"),
            ("Crime Scene Management", "P2", "8 working hours"),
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
           "Routine Communications": [
            ("Routine Communications Incident", "P3", "1 business day"),
            ("Low-Risk Content or Information Issue", "P4", "3 business days"),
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

    "Sickbay (Infirmary)": {
        "Medical Emergencies": [
            ("Acute Medical Crisis", "P1", "Immediate (< 30 min)"),
            ("Infectious Outbreak", "P1", "Immediate (< 30 min)"),
            ("Emergency Coordination", "P1", "Immediate (< 30 min)"),
        ],
        "Supplies & Referrals": [
            ("Emergency Supply/Equipment Failure", "P2", "1–2 hours"),
            ("Referrals & Isolation", "P2", "1–2 hours"),
        ],
        "Routine Care": [
            ("Routine Minor Injuries & Ailments", "P3", "4–8 hours"),
            ("Medical Records & Equipment Checks", "P4", "24 hours"),
        ],
    },
 
    "Kitchen & Catering": {
        "Food Safety & Emergencies": [
            ("Food Safety & Hazards", "P1", "Immediate (< 1 hour)"),
            ("Storage & Infrastructure Failure", "P1", "Immediate (< 1 hour)"),
            ("Safety Emergencies", "P1", "Immediate (< 1 hour)"),
        ],
        "Equipment & Hygiene": [
            ("Prep Equipment Failure", "P2", "2–4 hours"),
            ("Utilities & Hygiene", "P2", "2–4 hours"),
            ("Sanitation", "P2", "2–4 hours"),
        ],
        "Service & Dining Hall": [
            ("Meal Service Disruption", "P3", "4–8 hours"),
            ("Dining Hall Upkeep", "P4", "24–48 hours"),
        ],
    },
}


# Plain-language name -> original technical name.
# Used to rename EXISTING rows in place, so their IDs, tickets, priorities
# and SLAs stay exactly as they are. Safe to leave here permanently:
# once the plain-language names are gone, these entries simply do nothing.
SUBCATEGORY_RENAMES = {
    # ICT
    "Internet or network down across campus": "Campus Outage",
    "Projector, screen or classroom device not working": (
        "Classroom Tech Failure"
    ),
    "My laptop, computer or printer has a problem": "Individual Hardware",
    "I need an account, access or software": "Access/Software Provisioning",
    # Facilities Management
    "No power, water or other essential service": (
        "Critical Utility Breakdown"
    ),
    "Unsafe building or health hazard": "Health & Structural Hazard",
    "Something needs fixing": "Routine Maintenance/Repair",
    "Painting, decor or small improvements": "Minor Aesthetic Requests",
    # Security
    "Emergency: someone is in danger or has broken in": (
        "Active Safety Breach"
    ),
    "Theft or crime to report": "Crime Scene Management",
    "Door, gate or access card not working": "Electronic Access Failure",
    "Parking problem": "Parking Management",
    # Transport
    "Bus has broken down on the road": "Active Transit Breakdown",
    "Bus did not turn up for a planned trip": "Scheduled Run Unavailability",
    "Bus needs repair or servicing": "Fleet Maintenance/Repair",
    "Request to change a route or timetable": "Route & Schedule Changes",
    # Student Affairs
    "Student is sick, hurt or in crisis": "Student Health/Crisis",
    "Student behaviour or discipline concern": "Disciplinary & Behaviour Case",
    "Student support question or request": "Welfare Inquiries & Requests",
    # Administration
    "Problem stopping exams or lessons": "Core Exam/Academic Blocker",
    "Set up a leadership meeting": "Executive Meeting Logistics",
    "Documents, letters or records request": "Document Processing & Records",
    "Request for office supplies": "General Office Supplies",
    # HR
    "Salary or contract problem": "Payroll/Contract Blocker",
    "Fight or physical conflict between staff": "Physical altercation",
    "Accident or injury (at school or away)": "Accidents (on/off campus)",
    "New staff setup or cover for absent staff": "Onboarding/Covering",
    "Staff complaint or rule-breaking": (
        "Staff Disciplinary/Grievance/Lack of compliance"
    ),
    "General HR question or record request": "Routine Inquiries & Records",
    # Marketing & Communication
    "Serious issue harming the school's image": "Severe Brand/PR Emergency",
    "Upset parent needs urgent attention": "Escalated Parent Relations",
    "Website or social media not working": "Digital Platform Outage",
    # Boarding & Pastoral
    "Emergency in the dormitory": "Residential Emergency",
    "Dormitory not livable (water, power, beds)": "Living Condition Failure",
    "Matron or care concern": "Pastoral & Matron Care Issue",
    "Boarder wellbeing or conflict": "Boarder Welfare/Conflict",
}


INITIAL_SCHOOLS = {
    "Greenhill Kibuli": (
        "Greenhill Academy Nursery - Kibuli",
        "Greenhill Academy Primary - Kibuli",
        "Greenhill Academy Secondary - Kibuli",
    ),
    "Greenhill Buwaate": (
        "Greenhill Academy Nursery - Buwaate",
        "Greenhill Academy Primary - Buwaate",
    ),
    "Greenhill International": ("Greenhill International School",),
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
    "Sickbay (Infirmary)": {
        "short_name": "Sickbay",
        "tagline": "Health, first aid and medical care",
        "about": (
            "The Sickbay looks after student and staff health: emergencies, "
            "first aid, medication, health screenings and medical letters."
        ),
    },
    "Kitchen & Catering": {
        "short_name": "Kitchen",
        "tagline": "Meals, catering and dining hall",
        "about": (
            "Kitchen & Catering prepares school meals and looks after food "
            "safety, event catering, special diets and the dining hall."
        ),
    },
}

RETIRED_SUBCATEGORIES = {
    "ICT": ["Access/Software Provisioning"],
}
PRIORITY_CHANGES = [
    # (department, subcategory, old priority, new priority, new sla text)
    ("Security", "Crime Scene Management", "P3", "P2", "8 working hours"),
]
class Command(BaseCommand):
    help = (
        "Seed initial Greenhill departments, categories, "
        "subcategories, and campuses. Existing subcategories with the "
        "plain-language names are renamed in place back to the original "
        "technical names."
    )

    def rename_existing_subcategories(self, department):
        """
        Rename plain-language subcategories of this department in place.

        Only the name changes: the row keeps its ID, tickets, priority and
        SLA. If a row with the target name already exists in the same
        category, the row is left untouched (and a warning is shown) so that
        no duplicate or unique-constraint clash can happen.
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
    
    def seed_title_options(self):
        created = 0
        for name, titles in INCIDENT_TITLE_DEFAULTS.items():
            for subcategory in Subcategory.objects.filter(name=name):
                for order, title in enumerate(titles, start=1):
                    _, was_created = (
                        IncidentTitleOption.objects.get_or_create(
                            subcategory=subcategory,
                            title=title,
                            defaults={"sort_order": order},
                        )
                    )
                    created += was_created
        return created

    def retire_subcategories(self):
        retired = 0
        for department_name, names in RETIRED_SUBCATEGORIES.items():
            retired += Subcategory.objects.filter(
                category__department__name=department_name,
                name__in=names,
                is_active=True,
            ).update(is_active=False)
        return retired

    def apply_priority_changes(self):
        changed = 0
        for department_name, name, old, new, sla in PRIORITY_CHANGES:
            changed += Subcategory.objects.filter(
                category__department__name=department_name,
                name=name,
                priority=old,
            ).update(priority=new, sla=sla)
        return changed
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
                total_retired = self.retire_subcategories()
                # Step 1: rename existing rows BEFORE creating anything, so
                # the create step below finds them under their new names
                # and does not insert duplicates.
                total_renamed += self.rename_existing_subcategories(
                    department
                )

                # Step 2: create any subcategory that is still missing.
                # The grouping labels are only configuration organization.
                # Each detail is a direct Subcategory.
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
            for campus_name, school_names in INITIAL_SCHOOLS.items():
                campus = Campus.objects.filter(name=campus_name).first()
                if campus is None:
                    continue
                for school_name in school_names:
                    School.objects.get_or_create(campus=campus, name=school_name)
            self.apply_priority_changes()
            titles_created = self.seed_title_options()

        self.stdout.write(
            self.style.SUCCESS(
                "Initial departments, categories, subcategories, "
                "and campuses are configured. "
                f"Subcategories renamed: {total_renamed}. "
                f"Title options created: {titles_created}. "
                f"Subcategories retired: {total_retired}."
            )
        )