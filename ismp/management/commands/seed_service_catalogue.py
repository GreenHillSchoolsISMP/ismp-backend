from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import ProtectedError

from ismp.management.commands.seed_initial_configuration import (
    DEPARTMENT_PRESENTATION,
)
from ismp.models import (
    Category,
    Department,
    Service,
    ServiceCategory,
    ServiceSubcategory,
    ServiceTitleOption,
)
from ismp.service_catalogue_structure import (
    CATALOGUE_STRUCTURE,
    RETIRED_SERVICES,
)
from ismp.service_kinds import kind_of

# department -> (approval, target, requirements)
# The approval and target here are the department defaults. A service can
# override them in SERVICE_DETAILS below.
_DEPARTMENT_DEFAULTS = {
    "ICT": (
        "Line Manager / Head of Department",
        "2–5 business days",
        "48 hours' notice for event setups.",
    ),
    "Facilities Management": (
        "Campus Operations Lead / Facilities Manager",
        "3–7 business days",
        "Minimum 3 days advance notice for events.",
    ),
    "Security": (
        "Campus Administrator or Head of Security",
        "24–48 hours",
        "",
    ),
    "Transport": (
        "School Principal / Transport Coordinator",
        "3–5 business days",
        "Advance notice required.",
    ),
    "Student Affairs": (
        "Dean of Students / Boarding Master",
        "2–4 business days",
        "",
    ),
    "Administration": (
        "Campus Admin / Operations Lead",
        "1–3 business days",
        "",
    ),
    "HR": (
        "HR Business Partner",
        "3–5 business days",
        "",
    ),
    "Marketing & Communication": (
        "Head of Marketing",
        "5–7 business days",
        "",
    ),
    "Boarding & Pastoral": (
        "Boarding Master / Head Matron",
        "2 business days",
        "",
    ),
    "Sickbay (Infirmary)": (
        "Nurse / Head of Health",
        "2 days",
        "",
    ),
    "Kitchen & Catering": (
        "Campus Operations Lead",
        "2 business days",
        "",
    ),
}

# The services of each department come from the structure file, so the two can
# never disagree: department -> (approval, target, requirements, [services]).
CATALOGUE = {
    _dept: (
        *_defaults,
        [
            _svc["name"]
            for _entry in CATALOGUE_STRUCTURE
            if _entry["department"] == _dept
            for _sub in _entry["subcategories"]
            for _svc in _sub["services"]
        ],
    )
    for _dept, _defaults in _DEPARTMENT_DEFAULTS.items()
}

# Requirements apply to individual services, not whole departments.
SERVICE_REQUIREMENTS = {
    "Classroom A/V setup for an upcoming event": "48 hours' notice for event setups.",
    "Event furniture arrangement (hall setup, extra chairs)": "Minimum 3 days advance notice for events.",
    "School bus booking for field trip or sport fixture": "Advance notice required.",
    "Special staff transit/ transfer": "Advance notice required.",
    "Route adjustment for temporary student pickup": "Advance notice required.",
}

# Per-service approval, target, advance notice and requirements.
# - New services are created with these values.
# - Existing services only take a value when the stored one is still the
#   department default (or blank), so edits made in the admin are never
#   overwritten by a deploy.
SERVICE_DETAILS = {
    "Access/Software Provisioning": {
        "approval_person": "Line Manager / Head of Department",
        "fulfilment_target": "48 hours",
    },
    "Computer systems and hardware upgrade": {
        "approval_person": "Line Manager / Head of Department",
        "fulfilment_target": "2–5 business days",
    },
    "Event media and digital coverage": {
        "approval_person": "Approved event brief, programme & key messages",
        "fulfilment_target": "Coverage plan agreed before the event",
        "requirements": "Access arrangements and agreed deliverables. Priority photos and short videos delivered on the event day where in scope.",
    },
    "Media releases and external publicity": {
        "approval_person": "Verified information, key messages & management clearance",
        "fulfilment_target": "3–5 business days after complete brief",
        "requirements": "Management clearance where required.",
    },
    "Marketing campaigns and enrolment promotions": {
        "approval_person": "Approved campaign brief, audience, budget & timeline",
        "fulfilment_target": "Plan agreed before execution",
        "requirements": "Objectives, target audience, budget, timeline and school inputs.",
    },
    "Routine Health Screenings & Medical Clearances": {
        "approval_person": "Nurse / Head of Health",
        "fulfilment_target": "2 days",
        "advance_notice": "3–5 days",
        "requirements": "Pre-sports fitness clearance certificates, termly boarding check-ups.",
    },
    "Chronic Medication Storage & Dispensing Plans": {
        "approval_person": "School Nurse",
        "fulfilment_target": "Same-day intake",
        "advance_notice": "24 hours",
        "requirements": "Prescribed ongoing medication with intake instructions and dispensing authorisation.",
    },
    "First Aid Kit Restocking / Event Standby": {
        "approval_person": "Campus Operations / Nurse Lead",
        "fulfilment_target": "2–3 business days",
        "advance_notice": "5 business days",
        "requirements": "Restock departmental or bus first aid kits, or book a nurse for galas and excursions.",
    },
    "Medical Exemption Letters": {
        "approval_person": "School Doctor / Nurse",
        "fulfilment_target": "24 hours",
        "advance_notice": "1 business day",
        "requirements": "Sick leave certificates, PE exemption slips and medical notes.",
    },
    "Special Event & Meeting Catering": {
        "approval_person": "Event Organizer + Campus Operations Lead",
        "fulfilment_target": "Fulfilled on event date",
        "advance_notice": "5–7 business days",
        "requirements": "Tea, snacks, buffet or packed lunches for meetings, conferences, tournaments, workshops.",
    },
    "Special Dietary & Allergy Profiling": {
        "approval_person": "School Nurse / Parent confirmation + Catering Manager",
        "fulfilment_target": "24–48 hours (profile activation)",
        "advance_notice": "3 business days",
        "requirements": "Medical, religious (Halal, Kosher) or vegetarian meal plans.",
    },
    "Packed Meals for Field Trips": {
        "approval_person": "Head of Year / Transport Coordinator",
        "fulfilment_target": "Fulfilled morning of departure",
        "advance_notice": "5 business days",
        "requirements": "Boxed lunches and bottled water for excursions or sports teams.",
    },
    "Bulk Dining Hall Requisitions": {
        "approval_person": "Campus Admin",
        "fulfilment_target": "2 business days",
        "advance_notice": "3 business days",
        "requirements": "Extra cutlery, bulk drinking water dispensers, urn refills.",
    },
    "Classroom A/V setup for an upcoming event": {
        "advance_notice": "48 hours",
    },
    "Event furniture arrangement (hall setup, extra chairs)": {
        "advance_notice": "3 days",
    },
    "School bus booking for field trip or sport fixture": {
        "advance_notice": "3–5 business days",
    },
    "Special staff transit/ transfer": {
        "advance_notice": "3–5 business days",
    },
    "Route adjustment for temporary student pickup": {
        "advance_notice": "3–5 business days",
    },
    "Graphic design for school events (posters, banners)": {
        "approval_person": "Creative brief, approved content & budget approval",
        "fulfilment_target": "5–7 business days after complete brief",
    },
    "Campus photographer / videographer booking": {
        "approval_person": "Event details, scope, budget & procurement approval",
        "fulfilment_target": "Confirmation within 3 business days of approval",
    },
    "Parent newsletter announcement blast": {
        "approval_person": "Verified information + authorised representative",
        "fulfilment_target": "1–2 business days after approved content",
    },
    "Website/social media content updates": {
        "approval_person": "Approved copy, verified information & permissions",
        "fulfilment_target": "1–2 business days for routine updates",
        "requirements": "Urgent approved notices follow incident priority.",
    },
}


DETAIL_FIELDS = (
    "approval_person",
    "fulfilment_target",
    "advance_notice",
    "requirements",
)



# service name -> its subcategory, titles and questions, from the structure file
SERVICE_SPECS = {}
for _dept in CATALOGUE_STRUCTURE:
    for _sub in _dept["subcategories"]:
        for _svc in _sub["services"]:
            SERVICE_SPECS[_svc["name"]] = {
                **_svc,
                "department": _dept["department"],
                "subcategory": _sub["name"],
            }

# Services that were already in the database and now sit in a different
# subcategory. --restructure moves one only while it is still in the old one,
# so a subcategory an admin chose is never overwritten.
SUBCATEGORY_MOVES = {
    "Software license / installation request": ("Software & Access", "Software & Licences"),
    "Shared folder / system access permission": ("Software & Access", "Accounts & Access"),
    "Access/Software Provisioning": ("Software & Access", "Accounts & Access"),
    "Classroom A/V setup for an upcoming event": ("AV & Events", "Classrooms, Labs & Events"),
    "Access management: visitor clearance pass, contractor badge provisioning, parking decal issuance": ("Passes & Access", "Visitor & Contractor Passes"),
    "Extended campus access outside normal hours": ("Passes & Access", "After-Hours & Special Access"),
    "Event security detail reservation (date, location, amount of security)": ("Events & Communication", "Events & Crowd Control"),
    "Camera previews": ("Investigations", "Cameras & Footage"),
    "Public relation and customer care communication": ("Events & Communication", "Investigations & Records"),
    "Route adjustment for temporary student pickup": ("Staff & Student Transport", "Daily Student Transport"),
    "School bus booking for field trip or sport fixture": ("Trips & Bookings", "Trips, Fixtures & Tours"),
    "Special staff transit/ transfer": ("Staff & Student Transport", "Staff Transport"),
    "Student ID card replacement": ("Student Items", "Student Documents & Letters"),
    "New student locker allocation": ("Student Items", "Student Items & Uniform"),
    "Student club event space booking": ("Clubs & Activities", "Clubs, Sports & Activities"),
    "Business card / ID printing": ("Printing & Supplies", "Printing, Copying & Binding"),
    "Stationery and printer paper bulk order": ("Printing & Supplies", "Stationery & Office Supplies"),
    "Official school stamp / document notarization": ("Meetings & Documents", "Documents, Letters & Records"),
    "Executive boardroom reservation & catering setup": ("Meetings & Documents", "Meetings, Boardroom & Calendar"),
    "Leave application adjustments": ("Leave & Benefits", "Leave & Absence"),
    "Medical insurance dependant addition": ("Leave & Benefits", "Pay, Benefits & Insurance"),
    "Staff loan / salary advance documentation": ("Pay & Performance", "Pay, Benefits & Insurance"),
    "Reviews": ("Pay & Performance", "Performance & Appraisal"),
    "Graphic design for school events (posters, banners)": ("Design & Event Media", "Design & Print Materials"),
    "Campus photographer / videographer booking": ("Design & Event Media", "Photography & Video"),
    "Event media and digital coverage": ("Design & Event Media", "Photography & Video"),
    "Website/social media content updates": ("Communications & Promotion", "Digital & Social Media"),
    "Parent newsletter announcement blast": ("Communications & Promotion", "Parent & Community Communication"),
    "Media releases and external publicity": ("Communications & Promotion", "Media, PR & Publicity"),
    "Marketing campaigns and enrolment promotions": ("Communications & Promotion", "Events, Open Days & Admissions"),
    "Boarder weekend leave / exeat pass authorisation": ("Leave", "Leave, Exeat & Travel"),
    "Boarding storage locker assignment": ("Accommodation", "Boarding Items & Storage"),
    "Routine Health Screenings & Medical Clearances": ("Health Checks & Letters", "Health Checks & Screenings"),
    "Chronic Medication Storage & Dispensing Plans": ("Medication & First Aid", "Medication & Treatment Plans"),
    "First Aid Kit Restocking / Event Standby": ("Medication & First Aid", "First Aid & Event Cover"),
    "Medical Exemption Letters": ("Health Checks & Letters", "Health Records & Letters"),
    "Special Event & Meeting Catering": ("Events & Trips", "Event & Meeting Catering"),
    "Packed Meals for Field Trips": ("Events & Trips", "Student Meals"),
    "Special Dietary & Allergy Profiling": ("Diets & Supplies", "Diets, Allergies & Cultural Needs"),
    "Bulk Dining Hall Requisitions": ("Diets & Supplies", "Bulk Orders & Kitchen Supplies"),
    "Additional office furniture allocation": ("Furniture & Refurbishment", "Furniture & Fittings"),
    "Meeting room / venue booking": ("Venues & Event Setup", "Venue & Space Setup"),
    "Event furniture arrangement (hall setup, extra chairs)": ("Venues & Event Setup", "Venue & Space Setup"),
    "Office or classroom painting / refurbishment": ("Furniture & Refurbishment", "Building & Structural Maintenance (planned work only)"),
    "Room signage / notice board installation": ("Furniture & Refurbishment", "Signage & General Facility Support"),
}

# Subcategories the structure no longer has. --restructure deletes one only
# when nothing is in it any more.
OLD_SUBCATEGORIES = {
    (SERVICE_SPECS[_name]["department"], _old)
    for _name, (_old, _new) in SUBCATEGORY_MOVES.items()
    if _old
    not in {
        _sub["name"]
        for _entry in CATALOGUE_STRUCTURE
        if _entry["department"] == SERVICE_SPECS[_name]["department"]
        for _sub in _entry["subcategories"]
    }
}

# Text that the approved catalogue made untrue. Applied by --restructure only,
# and only where the stored value is still the old one.
REQUIREMENT_FIXES = {
    "Medical Exemption Letters": (
        "Sick leave certificates, PE exemption slips, kitchen dietary restriction notices.",
        "Sick leave certificates, PE exemption slips and medical notes.",
    ),
}

# Camera previews used to sit under ICT with these defaults.
OLD_CAMERA_APPROVER = "Line Manager / Head of Department"
OLD_CAMERA_TARGET = "2–5 business days"


class Command(BaseCommand):
    help = (
        "Create departments, link incident categories, seed services, their "
        "subcategories, title options and form questions. Only adds by "
        "default. Run with --restructure once per environment to also move "
        "Camera previews to Security, retire the three replaced services and "
        "hide title options that are not in the approved six."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--restructure",
            action="store_true",
            help=(
                "Apply the catalogue restructure to existing rows. Safe to "
                "run again."
            ),
        )

    @staticmethod
    def apply_details(service, details, approver, target):
        """Fill defaults on an existing service without clobbering edits."""
        defaults = {
            "approval_person": approver,
            "fulfilment_target": target,
            "advance_notice": "",
            "requirements": SERVICE_REQUIREMENTS.get(service.name, ""),
        }
        changed = []
        for field in DETAIL_FIELDS:
            wanted = details.get(field)
            if not wanted:
                continue
            current = getattr(service, field)
            if current in ("", defaults[field]) and current != wanted:
                setattr(service, field, wanted)
                changed.append(field)
        if changed:
            service.save(update_fields=changed)
        return bool(changed)

    @staticmethod
    def move_service(service, department, svc_cat, approver, target):
        """Hand a service to another department (Camera previews)."""
        service.department = department
        service.category = svc_cat
        service.service_subcategory = None
        changed = ["department", "category", "service_subcategory"]
        if service.approval_person == OLD_CAMERA_APPROVER:
            service.approval_person = approver
            changed.append("approval_person")
        if service.fulfilment_target == OLD_CAMERA_TARGET:
            service.fulfilment_target = target
            changed.append("fulfilment_target")
        service.save(update_fields=changed)
        return service

    @staticmethod
    def fix_requirements(service):
        fix = REQUIREMENT_FIXES.get(service.name)
        if fix and service.requirements == fix[0]:
            service.requirements = fix[1]
            service.save(update_fields=["requirements"])

    def apply_spec(self, service, spec, svc_cat, subcategories, restructure, counts):
        """Subcategory link, questions and titles for one service."""
        sub_name = spec["subcategory"]
        if sub_name not in subcategories:
            subcategories[sub_name], made = (
                ServiceSubcategory.objects.get_or_create(
                    service_category=svc_cat, name=sub_name
                )
            )
            counts["new_subcategories"] += made

        # Never overwrite what an admin has already set.
        changed = []
        if service.service_subcategory_id is None:
            service.service_subcategory = subcategories[sub_name]
            changed.append("service_subcategory")
        # An existing service moves to its new subcategory, but only while it
        # is still in the old seeded one.
        move = SUBCATEGORY_MOVES.get(service.name)
        if (
            restructure
            and move
            and service.service_subcategory_id
            and service.service_subcategory.name == move[0]
        ):
            service.service_subcategory = subcategories[sub_name]
            changed.append("service_subcategory")
            counts["moved_subcategory"] += 1
        if not service.form_fields:
            service.form_fields = spec["fields"]
            changed.append("form_fields")
        if changed:
            service.save(update_fields=changed)

        titles = spec["titles"]
        for order, title in enumerate(titles, start=1):
            _, made = ServiceTitleOption.objects.get_or_create(
                service=service,
                title=title,
                defaults={"sort_order": order},
            )
            counts["new_titles"] += made

        if restructure:
            ServiceTitleOption.objects.filter(
                service=service, title__in=titles, is_active=False
            ).update(is_active=True)
            counts["hidden_titles"] += (
                ServiceTitleOption.objects.filter(
                    service=service, is_active=True
                )
                .exclude(title__in=titles)
                .update(is_active=False)
            )

    @transaction.atomic
    def handle(self, *args, **options):
        restructure = options["restructure"]
        counts = {
            "new_services": 0,
            "updated_services": 0,
            "new_subcategories": 0,
            "new_titles": 0,
            "moved": 0,
            "retired": 0,
            "hidden_titles": 0,
            "waiting_for_move": 0,
            "moved_subcategory": 0,
            "removed_subcategories": 0,
        }

        for dept_name, (approver, target, reqs, services) in CATALOGUE.items():
            department, _ = Department.objects.get_or_create(
                name=dept_name,
                defaults={
                    "description": "",
                    **DEPARTMENT_PRESENTATION.get(dept_name, {}),
                },
            )

            # Link the global incident category with the same name.
            Category.objects.filter(
                name=dept_name, department__isnull=True
            ).update(department=department)

            svc_cat, _ = ServiceCategory.objects.get_or_create(name=dept_name)
            # Lets an "Other" request still reach this department.
            if svc_cat.department_id is None:
                svc_cat.department = department
                svc_cat.save(update_fields=["department"])

            subcategories = {}

            for name in services:
                details = SERVICE_DETAILS.get(name, {})
                spec = SERVICE_SPECS.get(name)
                service = Service.objects.filter(
                    department=department, name=name
                ).first()

                if service is None:
                    # Same service still under its old department? Never
                    # create a second copy of it.
                    elsewhere = (
                        Service.objects.filter(name=name)
                        .exclude(department=department)
                        .first()
                    )
                    if elsewhere is not None:
                        if not restructure:
                            counts["waiting_for_move"] += 1
                            self.stdout.write(
                                f"Waiting for --restructure to move: {name}"
                            )
                            continue
                        service = self.move_service(
                            elsewhere, department, svc_cat, approver, target
                        )
                        counts["moved"] += 1

                if service is None:
                    service = Service.objects.create(
                        department=department,
                        name=name,
                        description=(spec or {}).get("description") or name,
                        category=svc_cat,
                        approval_person=details.get(
                            "approval_person", approver
                        ),
                        fulfilment_target=details.get(
                            "fulfilment_target", target
                        ),
                        advance_notice=details.get("advance_notice", ""),
                        requirements=details.get(
                            "requirements",
                            SERVICE_REQUIREMENTS.get(name, ""),
                        ),
                        fulfilment_kind=kind_of(name),
                        is_active=True,
                    )
                    counts["new_services"] += 1
                elif self.apply_details(service, details, approver, target):
                    counts["updated_services"] += 1

                if restructure:
                    self.fix_requirements(service)
                if spec:
                    self.apply_spec(
                        service, spec, svc_cat, subcategories, restructure, counts
                    )

        if restructure:
            for dept_name, sub_name in OLD_SUBCATEGORIES:
                for old_sub in ServiceSubcategory.objects.filter(
                    service_category__name=dept_name, name=sub_name
                ):
                    # Keep it when a service or an old request still uses it.
                    try:
                        with transaction.atomic():
                            old_sub.delete()
                        counts["removed_subcategories"] += 1
                    except ProtectedError:
                        pass

        if restructure:
            counts["retired"] = Service.objects.filter(
                name__in=RETIRED_SERVICES, is_active=True
            ).update(is_active=False)

        self.stdout.write(
            self.style.SUCCESS(
                "Done. "
                + ", ".join(f"{key.replace('_', ' ')} {value}" for key, value in counts.items())
                + f". {Service.objects.count()} services total."
            )
        )