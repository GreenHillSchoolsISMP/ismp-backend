from django.core.management.base import BaseCommand
from django.db import transaction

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

# department -> (approval, target, requirements, [services])
# The approval and target here are the department defaults. A service can
# override them in SERVICE_DETAILS below.
CATALOGUE = {
    "ICT": (
        "Line Manager / Head of Department",
        "2–5 business days",
        "48 hours' notice for event setups.",
        [
            "New staff hardware provisioning",
            "Software license / installation request",
            "Shared folder / system access permission",
            "Access/Software Provisioning",
            "Classroom A/V setup for an upcoming event",
            "Computer systems and hardware upgrade",
        ],
    ),
    "Facilities Management": (
        "Campus Operations Lead / Facilities Manager",
        "3–7 business days",
        "Minimum 3 days advance notice for events.",
        [
            "Event furniture arrangement (hall setup, extra chairs)",
            "Meeting room / venue booking",
            "Office or classroom painting / refurbishment",
            "Room signage / notice board installation",
            "Additional office furniture allocation",
        ],
    ),
    "Security": (
        "Campus Administrator or Head of Security",
        "24–48 hours",
        "",
        [
            "Access management: visitor clearance pass, contractor badge provisioning, parking decal issuance",
            "Event security detail reservation (date, location, amount of security)",
            "Extended campus access outside normal hours",
            "Public relation and customer care communication",
            "Camera previews",
        ],
    ),
    "Transport": (
        "School Principal / Transport Coordinator",
        "3–5 business days",
        "Advance notice required.",
        [
            "School bus booking for field trip or sport fixture",
            "Special staff transit/ transfer",
            "Route adjustment for temporary student pickup",
        ],
    ),
    "Student Affairs": (
        "Dean of Students / Boarding Master",
        "2–4 business days",
        "",
        [
            "New student locker allocation",
            "Student ID card replacement",
            "Student club event space booking",
        ],
    ),
    "Administration": (
        "Campus Admin / Operations Lead",
        "1–3 business days",
        "",
        [
            "Business card / ID printing",
            "Stationery and printer paper bulk order",
            "Executive boardroom reservation & catering setup",
            "Official school stamp / document notarization",
        ],
    ),
    "HR": (
        "HR Business Partner",
        "3–5 business days",
        "",
        [
            "Employment / salary confirmation letter",
            "Leave application adjustments",
            "Medical insurance dependant addition",
            "Staff loan / salary advance documentation",
            "Letters of undertaking",
            "Reviews",
        ],
    ),
    "Marketing & Communication": (
        "Head of Marketing",
        "5–7 business days",
        "",
        [
            "Graphic design for school events (posters, banners)",
            "Campus photographer / videographer booking",
            "Parent newsletter announcement blast",
            "Website/social media content updates",
            "Event media and digital coverage",
            "Media releases and external publicity",
            "Marketing campaigns and enrolment promotions",
        ],
    ),
    "Boarding & Pastoral": (
        "Boarding Master / Head Matron",
        "2 business days",
        "",
        [
            "Boarding room swap request",
            "Boarder weekend leave / exeat pass authorisation",
            "Boarding storage locker assignment",
        ],
    ),
    "Sickbay (Infirmary)": (
        "Nurse / Head of Health",
        "2 days",
        "",
        [
            "Routine Health Screenings & Medical Clearances",
            "Chronic Medication Storage & Dispensing Plans",
            "First Aid Kit Restocking / Event Standby",
            "Medical Exemption Letters",
        ],
    ),
    "Kitchen & Catering": (
        "Campus Operations Lead",
        "2 business days",
        "",
        [
            "Special Event & Meeting Catering",
            "Special Dietary & Allergy Profiling",
            "Packed Meals for Field Trips",
            "Bulk Dining Hall Requisitions",
        ],
    ),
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