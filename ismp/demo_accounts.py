"""Which accounts may use the demo login.

An account may use it only when it belongs to the "Demo login" group. The
``seed_demo_users`` command is what puts people in that group, so a real
person who is not on the roster can never sign in this way, whatever their
password.
"""

DEMO_GROUP = "Demo login"

# The throwaway accounts made when no roster is given: short name, full name,
# role, and whether the role needs a campus and department.
FALLBACK_DOMAIN = "demo.greenhill.invalid"
FALLBACK_USERS = (
    ("demo.admin", "Demo Administrator", "Administrator", False),
    ("demo.head", "Demo Department Head", "Department Head", True),
    ("demo.supervisor", "Demo Department Supervisor", "Department Supervisor", True),
    ("demo.officer", "Demo Campus Action Officer", "Campus Action Officer", True),
    ("demo.staff", "Demo Staff Member", "Staff", True),
)

# Roles that work inside one campus and department.
PLACED_ROLES = {
    "Department Head",
    "Department Supervisor",
    "Campus Action Officer",
    "Staff",
    "Teacher",
    "Student",
    "Parent",
}


def is_demo_user(user):
    """True for an active, signed-in account that is in the demo group."""
    return bool(
        user is not None
        and getattr(user, "is_authenticated", False)
        and getattr(user, "is_active", False)
        and user.groups.filter(name=DEMO_GROUP).exists()
    )
