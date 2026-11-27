"""The service request catalogue: subcategories, services, titles, questions.

This mirrors the approved "ISMP Service Catalogue Proposal". It is data only.
The seed command reads it to:

* group services under subcategories of their category,
* give each service its six title options,
* give each service the questions (``form_fields``) its form asks.

Service names are the names already in the database, so existing services are
updated in place instead of being duplicated. The "Other" service and the
"Other" title are added by the form, not stored here.

Questions follow ``ismp/serviceformvalidation.py``: every question is required
unless it says ``required=False``. Yes/no questions are Yes/No dropdowns,
because the validator treats an unticked checkbox as missing.
"""

import re

DATE = "date"
DATETIME = "datetime-local"


def _key(label):
    return re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")[:60]


def _field(kind, label, required, **extra):
    return {
        "key": _key(label),
        "label": label,
        "type": kind,
        "required": required,
        **extra,
    }


def text(label, required=True):
    return _field("text", label, required)


def area(label, required=True):
    return _field("textarea", label, required)


def number(label, required=True):
    return _field("number", label, required, min=1)


def day(label, required=True):
    return _field(DATE, label, required)


def moment(label, required=True):
    return _field(DATETIME, label, required)


def choice(label, options, required=True):
    return _field("select", label, required, options=list(options))


def multi(label, options, required=True):
    return _field("multiselect", label, required, options=list(options))


def yes_no(label, required=True):
    return choice(label, ["Yes", "No"], required)


def service(name, titles, fields, **extra):
    return {"name": name, "titles": titles, "fields": fields, **extra}


def sub(name, *services):
    return {"name": name, "services": list(services)}


# One entry per department. "department" is the key the seed command already
# uses in its CATALOGUE table.
CATALOGUE_STRUCTURE = [
    {
        "department": "ICT",
        "subcategories": [
            sub(
                "Devices & Hardware",
                service(
                    "New staff hardware provisioning",
                    [
                        "New laptop for a new staff member",
                        "Desktop computer for a new office",
                        "Monitor, keyboard and mouse set",
                        "Headset or webcam",
                        "Replacement for an old staff device",
                        "Hardware for a temporary or contract staff member",
                    ],
                    [
                        choice("Device needed", [
                            "Laptop", "Desktop", "Monitor",
                            "Keyboard and mouse", "Headset", "Tablet", "Other",
                        ]),
                        number("Quantity"),
                        text("Staff member's name and role"),
                        day("Date the staff member starts"),
                    ],
                ),
                service(
                    "Computer systems and hardware upgrade",
                    [
                        "More memory or a new drive",
                        "Replace old lab computers",
                        "Upgrade a classroom computer",
                        "Replace a classroom projector",
                        "Extra monitor or screen",
                        "Wi-Fi upgrade for a block",
                    ],
                    [
                        choice("What needs upgrading", [
                            "Memory or storage", "Projector or display",
                            "Network or Wi-Fi", "Other",
                        ]),
                        number("Number of devices"),
                        text("Device name or asset tag", required=False),
                        area("Reason for the upgrade"),
                    ],
                ),
            ),
            sub(
                "Software & Access",
                service(
                    "Software license / installation request",
                    [
                        "Standard software install",
                        "Licensed software request",
                        "Operating system or software update",
                        "Subject-specific teaching software",
                        "Antivirus or security software install",
                        "Remove or uninstall software",
                    ],
                    [
                        choice("What is needed", [
                            "Install", "Update or upgrade",
                            "Renew licence", "Remove",
                        ]),
                        text("Software name"),
                        number("Number of computers"),
                        yes_no("Is a licence already owned"),
                        day("Licence expiry date", required=False),
                        text("Room or device name", required=False),
                    ],
                ),
                service(
                    "Shared folder / system access permission",
                    [
                        "Access to a shared folder",
                        "Access to a departmental drive",
                        "Permission to a school system",
                        "Change folder permission level",
                        "Remove access for a leaver",
                        "Access for a new staff member",
                    ],
                    [
                        text("Folder or system name"),
                        text("Person who needs the change"),
                        choice("What to do", ["Grant", "Change", "Remove"]),
                        choice("Access level", ["View only", "Edit", "Full"]),
                    ],
                ),
                service(
                    "Access/Software Provisioning",
                    [
                        "Routine password reset",
                        "Standard software install",
                        "New email account setup",
                        "Locked-out user account",
                        "Authenticator/MFA reset",
                        "Staff device Wi-Fi registration",
                    ],
                    [
                        choice("What is needed", [
                            "Password reset", "Software install",
                            "New email account", "Unlock account",
                            "Authenticator or MFA reset", "Wi-Fi registration",
                        ]),
                        text("Staff member's name"),
                        text("Username or email", required=False),
                        text("Device name", required=False),
                    ],
                ),
            ),
            sub(
                "AV & Events",
                service(
                    "Classroom A/V setup for an upcoming event",
                    [
                        "Projector and screen setup",
                        "Sound system and microphones",
                        "Live-stream or recording setup",
                        "Hall A/V setup",
                        "Video conference setup",
                        "Smartboard setup",
                    ],
                    [
                        text("Event name"),
                        moment("Event start"),
                        moment("Event end"),
                        text("Venue"),
                        multi("Equipment needed", [
                            "Projector", "Screen", "Speakers", "Microphones",
                            "Video calling", "Smartboard", "Laptop",
                        ]),
                        number("Expected attendance", required=False),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Transport",
        "subcategories": [
            sub(
                "Trips & Bookings",
                service(
                    "School bus booking for field trip or sport fixture",
                    [
                        "Class field trip",
                        "Away sports match",
                        "Debate or academic competition",
                        "Science fair or exhibition trip",
                        "Music or arts festival",
                        "Athletics meet",
                    ],
                    [
                        text("Destination"),
                        moment("Departure"),
                        number("Number of days"),
                        moment("Return"),
                        number("Number of passengers"),
                        text("Teacher or staff in charge"),
                    ],
                ),
            ),
            sub(
                "Staff & Student Transport",
                service(
                    "Special staff transit/ transfer",
                    [
                        "Ride to an off-campus training",
                        "Collect a guest speaker",
                        "Airport drop-off for school work",
                        "Trip to the bank",
                        "Ride home after a late event",
                        "Transport to a funeral or wedding",
                    ],
                    [
                        text("Pickup place"),
                        text("Drop-off place"),
                        moment("Pickup"),
                        number("Number of passengers"),
                        yes_no("Return trip needed"),
                    ],
                ),
                service(
                    "Route adjustment for temporary student pickup",
                    [
                        "Child staying with relatives",
                        "Different drop-off stop for a few days",
                        "Pickup after a clinic visit",
                        "Door-to-door pickup for an injured child",
                        "Route change for road repairs",
                        "Pickup for a visiting student",
                    ],
                    [
                        text("Student's name and class"),
                        text("New pickup or drop-off place"),
                        day("From"),
                        day("Until"),
                        choice("When", ["Morning", "Afternoon", "Both"]),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Marketing & Communication",
        "subcategories": [
            sub(
                "Design & Event Media",
                service(
                    "Graphic design for school events (posters, banners)",
                    [
                        "Event poster",
                        "Invitation cards",
                        "Banners",
                        "Social media graphic",
                        "Programme booklet",
                        "Branded stage or dinner backdrop",
                    ],
                    [
                        text("What it is for"),
                        choice("Format", ["Print", "Digital", "Both"]),
                        number("Quantity", required=False),
                        area("Text and content to include"),
                        yes_no("Budget confirmed"),
                    ],
                ),
                service(
                    "Campus photographer / videographer booking",
                    [
                        "Photographer for an event",
                        "Video of a ceremony",
                        "Highlights video of an event",
                        "Photos at Parents' Day",
                        "Record a competition",
                        "Promo video shoot",
                    ],
                    [
                        text("Event name"),
                        moment("Event start"),
                        moment("Event end"),
                        text("Venue"),
                        choice("Coverage", ["Photos", "Video", "Both"]),
                        yes_no("Budget confirmed"),
                    ],
                ),
                service(
                    "Event media and digital coverage",
                    [
                        "Live updates from an event",
                        "Same-day event photos",
                        "Live stream of an event",
                        "Short reel of an event",
                        "Share a photo album with parents",
                        "Press access for a guest",
                    ],
                    [
                        text("Event name"),
                        day("Event date"),
                        multi("Coverage wanted", [
                            "Live posts", "Same-day photos", "Live stream",
                            "Reel", "Photo album", "Press access",
                        ]),
                        area("Key messages"),
                        text("Access arrangements", required=False),
                    ],
                ),
            ),
            sub(
                "Communications & Promotion",
                service(
                    "Parent newsletter announcement blast",
                    [
                        "Term opening date",
                        "Fee deadline reminder",
                        "Early closure notice",
                        "Meeting invitation",
                        "Termly newsletter",
                        "New rules notice",
                    ],
                    [
                        area("Message to send"),
                        choice("Who receives it", [
                            "All parents", "One class", "One level", "Other",
                        ]),
                        choice("How to send", ["SMS", "Email", "Both"]),
                        moment("Send on"),
                        text("Person who approved the message"),
                    ],
                ),
                service(
                    "Website/social media content updates",
                    [
                        "Update the term calendar",
                        "New staff on the staff page",
                        "Update fees on the admissions page",
                        "Post a job vacancy",
                        "Share news or results on social media",
                        "Correct contact details",
                    ],
                    [
                        choice("Where", ["Website", "Social media", "Both"]),
                        text("Page or account"),
                        area("What to change"),
                        text("Person who approved it"),
                    ],
                ),
                service(
                    "Media releases and external publicity",
                    [
                        "Press release on exam results",
                        "Announce a new building",
                        "Invite journalists to an event",
                        "Publicise an award",
                        "Newspaper advert",
                        "Announce a partnership",
                    ],
                    [
                        text("Topic"),
                        area("Key messages"),
                        day("Publish by"),
                        yes_no("Management clearance obtained"),
                        text("Media outlets", required=False),
                    ],
                ),
                service(
                    "Marketing campaigns and enrolment promotions",
                    [
                        "Yearly admissions campaign",
                        "Open Day promotion",
                        "Early registration offer",
                        "Sibling discount advert",
                        "Radio or billboard advert",
                        "Scholarship intake promotion",
                    ],
                    [
                        text("Campaign goal"),
                        text("Target audience"),
                        day("Start date"),
                        day("End date"),
                        multi("Channels", [
                            "Social media", "Radio", "Billboard",
                            "Newspaper", "Email", "SMS",
                        ]),
                        yes_no("Budget confirmed"),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Facilities Management",
        "subcategories": [
            sub(
                "Venues & Event Setup",
                service(
                    "Event furniture arrangement (hall setup, extra chairs)",
                    [
                        "Hall setup for an event",
                        "Extra chairs",
                        "Stage and podium",
                        "Tables for a fair",
                        "Tents for an outdoor event",
                        "Put the hall back in order",
                    ],
                    [
                        text("Event name"),
                        text("Venue"),
                        moment("Event start"),
                        moment("Setup needed by"),
                        area("Items and quantities"),
                    ],
                ),
                service(
                    "Meeting room / venue booking",
                    [
                        "Staff meeting room",
                        "Training or workshop room",
                        "Parents' meeting venue",
                        "Hall for an event",
                        "Interview room",
                        "Classroom for a session",
                    ],
                    [
                        text("Venue wanted"),
                        moment("Start"),
                        moment("End"),
                        number("Number of attendees"),
                        choice("Room layout", [
                            "Boardroom", "Classroom", "Theatre", "Other",
                        ]),
                    ],
                    description=(
                        "Book a meeting room, training room, hall or other "
                        "venue. The executive boardroom is requested through "
                        "Administration."
                    ),
                ),
            ),
            sub(
                "Furniture & Refurbishment",
                service(
                    "Additional office furniture allocation",
                    [
                        "Desk and chair for a new teacher",
                        "Filing cabinet",
                        "Bookshelf",
                        "Extra meeting room chairs",
                        "Better chair for health reasons",
                        "Whiteboard",
                    ],
                    [
                        text("Item needed"),
                        number("Quantity"),
                        text("Office or room"),
                        choice("Reason", [
                            "New staff member", "Health", "Replacement", "Other",
                        ]),
                    ],
                ),
                service(
                    "Office or classroom painting / refurbishment",
                    [
                        "Repaint classrooms",
                        "Repaint an office",
                        "Refurbish lab benches",
                        "Replace a floor",
                        "Freshen up reception",
                        "Repaint a dormitory room",
                    ],
                    [
                        text("Room or building"),
                        choice("Work needed", [
                            "Painting", "Flooring", "Benches", "Other",
                        ]),
                        day("Preferred start date"),
                        yes_no("Can the room be empty during the work"),
                    ],
                ),
                service(
                    "Room signage / notice board installation",
                    [
                        "Nameplates for new offices",
                        "Signs to guide visitors",
                        "Notice board in the staff room",
                        "Room numbers for classrooms",
                        "Fire exit signs",
                        "Notice board in the dining hall",
                    ],
                    [
                        choice("What is needed", [
                            "Nameplate", "Sign", "Notice board",
                            "Room number", "Fire exit sign",
                        ]),
                        number("Quantity"),
                        text("Where it goes"),
                        text("Wording on the sign", required=False),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Security",
        "subcategories": [
            sub(
                "Passes & Access",
                service(
                    "Access management: visitor clearance pass, contractor badge provisioning, parking decal issuance",
                    [
                        "Visitor pass for a guest",
                        "Contractor badges",
                        "Parking sticker",
                        "Visitor list for an event",
                        "Replace a lost badge",
                        "Temporary pass for a volunteer",
                    ],
                    [
                        choice("What is needed", [
                            "Visitor pass", "Contractor badge", "Parking decal",
                        ]),
                        area("Names of the people"),
                        number("Number of passes"),
                        day("Valid from"),
                        day("Valid until"),
                        text("Company or reason for the visit", required=False),
                    ],
                ),
                service(
                    "Extended campus access outside normal hours",
                    [
                        "Staff staying late to mark exams",
                        "Weekend sports training",
                        "Contractors working in the holidays",
                        "Evening club rehearsal",
                        "Early access to set up an event",
                        "Maintenance access in the holidays",
                    ],
                    [
                        text("Area or building"),
                        moment("Access from"),
                        moment("Access until"),
                        area("Names of the people"),
                        number("Number of people"),
                    ],
                ),
            ),
            sub(
                "Events & Communication",
                service(
                    "Event security detail reservation (date, location, amount of security)",
                    [
                        "Security for Open Day",
                        "Guards for prize-giving",
                        "Crowd control at a match",
                        "Security at a dinner",
                        "Night security for a boarding event",
                        "Marshals for gate and parking",
                    ],
                    [
                        text("Event name"),
                        text("Event location"),
                        moment("Event start"),
                        moment("Event end"),
                        number("Number of guards needed"),
                        number("Expected attendance"),
                    ],
                ),
                service(
                    "Public relation and customer care communication",
                    [
                        "Gate and parking rules before an event",
                        "Guide visitors at the main gate",
                        "Reply to a parent about gate procedures",
                        "Lost property enquiry at the gate",
                        "Announce a gate or road closure",
                        "Visitor feedback on the gate service",
                    ],
                    [
                        choice("Who it is for", [
                            "Parents", "Visitors", "Staff", "Other",
                        ]),
                        area("The message or question"),
                        day("Applies from", required=False),
                    ],
                ),
            ),
            sub(
                "Investigations",
                service(
                    "Camera previews",
                    [
                        "Check footage for lost property",
                        "Gate camera after a vehicle incident",
                        "Footage of an injury",
                        "Dormitory corridor camera",
                        "Parking lot scrape",
                        "Exam hall camera",
                    ],
                    [
                        text("Camera or area"),
                        moment("Footage from"),
                        moment("Footage until"),
                        choice("Reason", [
                            "Lost property", "Vehicle incident", "Injury",
                            "Exam review", "Other",
                        ]),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Administration",
        "subcategories": [
            sub(
                "Printing & Supplies",
                service(
                    "Business card / ID printing",
                    [
                        "Business cards for new staff",
                        "Replace a lost staff ID",
                        "ID for a contractor",
                        "Lanyards for staff IDs",
                        "Correct a name on an ID",
                        "Reprint a damaged ID",
                    ],
                    [
                        choice("What to print", [
                            "Business cards", "Staff ID",
                            "Contractor ID", "Lanyards",
                        ]),
                        text("Name as it should appear"),
                        text("Job title or company"),
                        number("Quantity"),
                    ],
                ),
                service(
                    "Stationery and printer paper bulk order",
                    [
                        "Paper for term exams",
                        "Exam answer booklets",
                        "Markers",
                        "Files and folders",
                        "Pens and staplers",
                        "Printer paper for an office",
                    ],
                    [
                        area("Items needed"),
                        text("Quantity of each"),
                        text("Department"),
                        yes_no("Is it for an exam"),
                    ],
                ),
            ),
            sub(
                "Meetings & Documents",
                service(
                    "Executive boardroom reservation & catering setup",
                    [
                        "Board of Governors meeting",
                        "Parents' Association meeting",
                        "Visiting delegation",
                        "Management retreat",
                        "Staff interviews",
                        "Donor visit with refreshments",
                    ],
                    [
                        text("Meeting name"),
                        moment("Start"),
                        moment("End"),
                        number("Number of attendees"),
                        yes_no("Catering needed"),
                        text("Catering details", required=False),
                    ],
                ),
                service(
                    "Official school stamp / document notarization",
                    [
                        "Stamp a transfer letter",
                        "Certified copies of certificates",
                        "Stamp a recommendation letter",
                        "Stamp fee clearance forms",
                        "Notarise a contract",
                        "Stamp a visa support letter",
                    ],
                    [
                        text("Type of document"),
                        text("Whose document it is"),
                        number("Number of documents or copies"),
                        text("What it is needed for", required=False),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Student Affairs",
        "subcategories": [
            sub(
                "Student Items",
                service(
                    "New student locker allocation",
                    [
                        "Locker for a new student",
                        "Locker for a transfer student",
                        "Second locker for sports gear",
                        "Accessible locker near class",
                        "Replace a lost locker key",
                        "Release a locker when leaving",
                    ],
                    [
                        text("Student's name and class"),
                        choice("What is needed", [
                            "New locker", "Extra locker",
                            "Replace key", "Release locker",
                        ]),
                        text("Access need", required=False),
                    ],
                ),
                service(
                    "Student ID card replacement",
                    [
                        "Lost ID card",
                        "Damaged ID card",
                        "Update the photo on an ID",
                        "Correct a name or class",
                        "ID for a transfer student",
                        "New lanyard",
                    ],
                    [
                        text("Student's name and class"),
                        text("Admission number"),
                        choice("What is needed", [
                            "Replacement", "Correction",
                            "New student ID", "Lanyard",
                        ]),
                    ],
                ),
            ),
            sub(
                "Clubs & Activities",
                service(
                    "Student club event space booking",
                    [
                        "Classroom for a club meeting",
                        "Hall for a rehearsal",
                        "Lab for the science club",
                        "Practice room for music",
                        "Space for Cultural Day",
                        "Venue for a charity fundraiser",
                    ],
                    [
                        text("Club or group"),
                        text("Space wanted"),
                        moment("Start"),
                        moment("End"),
                        number("Number of students"),
                        text("Teacher in charge"),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Boarding & Pastoral",
        "subcategories": [
            sub(
                "Accommodation",
                service(
                    "Boarding room swap request",
                    [
                        "Swap beds with another boarder",
                        "Move after a dormitory dispute",
                        "Lower bunk for health reasons",
                        "Move to another dormitory block",
                        "Move after a roommate leaves",
                        "Move closer to the matron",
                    ],
                    [
                        text("Boarder's name and class"),
                        text("Current dormitory and bed"),
                        choice("Reason", [
                            "Friend swap", "Dispute", "Health",
                            "Room damaged", "Other",
                        ]),
                        text("Name of the swap partner", required=False),
                    ],
                ),
                service(
                    "Boarding storage locker assignment",
                    [
                        "Locker for a new boarder",
                        "Space to store a trunk",
                        "Extra locker for sports kit",
                        "Replace a broken locker lock",
                        "Safe place for valuables or medicine",
                        "Store belongings over the holiday",
                    ],
                    [
                        text("Boarder's name and class"),
                        choice("What is needed", [
                            "New locker", "Extra locker",
                            "Replace lock", "Holiday storage",
                        ]),
                        text("What will be stored"),
                        day("Holiday storage from", required=False),
                        day("Holiday storage until", required=False),
                    ],
                ),
            ),
            sub(
                "Leave",
                service(
                    "Boarder weekend leave / exeat pass authorisation",
                    [
                        "Weekend out with parents",
                        "Day pass for a family event",
                        "Medical appointment off campus",
                        "Family emergency",
                        "Visa or passport appointment",
                        "Relative's wedding or funeral",
                    ],
                    [
                        text("Boarder's name and class"),
                        moment("Leaving on"),
                        moment("Returning by"),
                        text("Who is collecting the boarder"),
                        text("Contact phone number"),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "HR",
        "subcategories": [
            sub(
                "Letters & Documents",
                service(
                    "Employment / salary confirmation letter",
                    [
                        "Letter for a bank loan",
                        "Letter for a visa application",
                        "Letter for renting a house",
                        "Letter for an embassy",
                        "Confirmation of employment dates",
                        "Letter for a credit application",
                    ],
                    [
                        text("What the letter is for"),
                        text("Who it is addressed to"),
                        yes_no("Include salary"),
                    ],
                ),
                service(
                    "Letters of undertaking",
                    [
                        "Serve after sponsored training",
                        "Return a laptop and keys",
                        "Study bond",
                        "Repay an advance",
                        "Confidentiality letter",
                        "Accept conditions of a new role or allowance",
                    ],
                    [
                        text("Type of undertaking"),
                        text("What it relates to"),
                        text("Amount or item", required=False),
                    ],
                ),
            ),
            sub(
                "Leave & Benefits",
                service(
                    "Leave application adjustments",
                    [
                        "Extend maternity or paternity leave",
                        "Change leave dates",
                        "Change annual leave to sick leave",
                        "Cancel approved leave",
                        "Compassionate leave",
                        "Study leave",
                    ],
                    [
                        choice("Change needed", [
                            "Extend", "Change dates", "Change type",
                            "Cancel", "New leave",
                        ]),
                        text("Original dates", required=False),
                        day("New start date", required=False),
                        day("New end date", required=False),
                    ],
                ),
                service(
                    "Medical insurance dependant addition",
                    [
                        "Add a newborn",
                        "Add a spouse",
                        "Add a school-age child",
                        "Correct a dependant's details",
                        "Remove a dependant",
                        "Ask about a better plan",
                    ],
                    [
                        choice("Change needed", [
                            "Add", "Correct", "Remove", "Plan enquiry",
                        ]),
                        text("Dependant's name"),
                        text("Relationship"),
                        day("Date of birth", required=False),
                    ],
                ),
            ),
            sub(
                "Pay & Performance",
                service(
                    "Staff loan / salary advance documentation",
                    [
                        "Emergency salary advance",
                        "Advance for school fees",
                        "Staff loan application",
                        "Loan repayment schedule",
                        "Settle a loan early",
                        "Change the monthly loan deduction",
                    ],
                    [
                        choice("What is needed", [
                            "Advance", "Loan", "Repayment schedule",
                            "Early settlement", "Change deduction",
                        ]),
                        number("Amount", required=False),
                        text("Purpose", required=False),
                        number("Preferred repayment months", required=False),
                    ],
                ),
                service(
                    "Reviews",
                    [
                        "Probation review",
                        "Yearly appraisal",
                        "Contract renewal review",
                        "Mid-year review",
                        "Promotion consideration",
                        "Salary review",
                    ],
                    [
                        text("Type of review"),
                        text("Current role"),
                        day("Contract end date", required=False),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Sickbay (Infirmary)",
        "subcategories": [
            sub(
                "Health Checks & Letters",
                service(
                    "Routine Health Screenings & Medical Clearances",
                    [
                        "Fitness certificate for a tournament",
                        "Termly check-up for boarders",
                        "Medical check for a new student",
                        "Eyesight and hearing test",
                        "Clearance to return to sport",
                        "Health check before a trip",
                    ],
                    [
                        choice("Who it is for", [
                            "One student", "A group", "Staff",
                        ]),
                        text("Name and class, or group name and number"),
                        choice("Reason", [
                            "Certificate", "Termly check", "New student",
                            "Eyesight and hearing", "Return to sport", "Trip",
                        ]),
                    ],
                ),
                service(
                    "Medical Exemption Letters",
                    [
                        "Sick leave certificate",
                        "PE exemption slip",
                        "Extra time in exams",
                        "Excuse from an activity",
                        "Medical note to return to school",
                        "Medical note for a missed exam",
                    ],
                    [
                        text("Name and class"),
                        text("What the letter is for"),
                        day("Covers from"),
                        day("Covers until"),
                        yes_no("Doctor's note attached"),
                    ],
                ),
            ),
            sub(
                "Medication & First Aid",
                service(
                    "Chronic Medication Storage & Dispensing Plans",
                    [
                        "Store an asthma inhaler",
                        "Store and give insulin",
                        "Epilepsy medication on schedule",
                        "Medication for the term",
                        "Own medication kept at the sickbay",
                        "Update instructions after a dose change",
                    ],
                    [
                        text("Student's name and class"),
                        text("Medication name"),
                        text("Dose and times"),
                        day("Start date"),
                        day("End date", required=False),
                    ],
                ),
                service(
                    "First Aid Kit Restocking / Event Standby",
                    [
                        "Classroom kit running low",
                        "Restock the bus kits",
                        "Nurse at Sports Day",
                        "Nurse for a school trip",
                        "Nurse at a sports gala",
                        "First aid kit for a new department",
                    ],
                    [
                        choice("What is needed", [
                            "Restock", "New kit", "Nurse on standby",
                        ]),
                        text("Location or bus"),
                        text("Event name", required=False),
                        moment("Event start", required=False),
                        moment("Event end", required=False),
                    ],
                ),
            ),
        ],
    },
    {
        "department": "Kitchen & Catering",  # confirm: the key the seed uses
        "subcategories": [
            sub(
                "Events & Trips",
                service(
                    "Special Event & Meeting Catering",
                    [
                        "Tea and snacks for a meeting",
                        "Buffet for a parent-teacher conference",
                        "Refreshments for a staff workshop",
                        "Lunch for visitors",
                        "Catering for prize-giving",
                        "Catering for a donor or delegation visit",
                    ],
                    [
                        text("Event or meeting name"),
                        moment("Event start"),
                        moment("Event end"),
                        text("Venue"),
                        number("Number of people"),
                        choice("Type of catering", [
                            "Tea and snacks", "Lunch", "Buffet", "Other",
                        ]),
                        text("Dietary needs", required=False),
                    ],
                ),
                service(
                    "Packed Meals for Field Trips",
                    [
                        "Packed lunches for a trip or tournament",
                        "Meals for an away match",
                        "Bottled water for a team",
                        "Breakfast packs for an early departure",
                        "Packed meals for an overnight trip",
                        "Safe meals for students with allergies",
                    ],
                    [
                        text("Trip or event name"),
                        moment("Departure"),
                        number("Number of meals"),
                        choice("Meal type", [
                            "Breakfast pack", "Lunch", "Dinner", "Water only",
                        ]),
                        text("Allergies or dietary needs", required=False),
                    ],
                ),
            ),
            sub(
                "Diets & Supplies",
                service(
                    "Special Dietary & Allergy Profiling",
                    [
                        "Food allergy",
                        "Halal meals",
                        "Vegetarian meals",
                        "Diabetic meals",
                        "Medical or fasting adjustment",
                        "Staff dietary need",
                    ],
                    [
                        text("Name and class, or staff name"),
                        choice("Type of need", [
                            "Allergy", "Religious", "Vegetarian",
                            "Medical", "Other",
                        ]),
                        area("Details"),
                        yes_no("Doctor's letter attached"),
                        day("Start date"),
                    ],
                ),
                service(
                    "Bulk Dining Hall Requisitions",
                    [
                        "Extra cutlery for an event",
                        "Drinking water dispensers",
                        "Refill urns in a boarding house",
                        "Extra trays",
                        "Serving dishes for a function",
                        "More jugs or flasks",
                    ],
                    [
                        area("Items needed"),
                        text("Quantity"),
                        text("Delivery location"),
                        day("Event date", required=False),
                    ],
                ),
            ),
        ],
    },
]

# Services that stay in the database for old requests but can no longer be
# chosen. Each one is covered by another service in the catalogue above.
RETIRED_SERVICES = [
    "Hostel / room swap request",  # room swaps are owned by Boarding
    "Special dietary notice to boarding kitchen",  # owned by Kitchen
]