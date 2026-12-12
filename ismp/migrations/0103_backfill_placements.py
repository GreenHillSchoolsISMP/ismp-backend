"""Turn the old single-role profile columns into grants and placements.

This migration is deliberately conservative. It only writes what the existing
data actually says, and it says so in the same words the new engine uses:

* An account with no operational role (Staff, Teacher, Public Reporter) is left
  alone. Those people raise tickets; they do not work a queue.
* An **Administrator** becomes an organisation-wide placement. That is the only
  shape the database allows for the role, so there is no decision to make.
* A **Department Head** becomes a *department-wide* placement. That is what the
  role already meant -- ``tiers.py`` has always reached a head across every
  campus -- and inventing a campus for one would quietly narrow it.
* An **Action Officer** or **Department Supervisor** becomes a campus placement,
  and only where a ``CampusDepartmentOffering`` already records that the
  department runs on that campus. A campus/department pair read off two profile
  columns is two independent claims, not a fact, and the engine refuses to
  treat it as one.
* An officer or supervisor with a department but no campus is **not** given a
  department-wide placement. That would be wider than what they had: it would
  hand them every campus in one step. They are reported instead.

Anything skipped is printed at the end of the migration under "needs a person's
decision", so the rollout has a to-do list rather than a silent gap. Nothing
here is derived from a provider login; grants written by a claims sync carry
``AUTH`` and are left untouched.

Reversing deletes exactly the rows this migration created, matched on
``source="MIGRATION"``.
"""

from django.db import migrations

SOURCE_MIGRATION = "MIGRATION"

# The labels in ``UserProfile.role`` and the codes the engine stores. Written
# out rather than imported: a migration must keep working after the constants
# move, and this mapping is the historical record of what the label meant.
LABEL_TO_CODE = {
    "Action Officer": "ismp.action_officer",
    "Department Supervisor": "ismp.department_supervisor",
    "Department Head": "ismp.department_head",
    "Administrator": "ismp.administrator",
}

CODE_ADMINISTRATOR = "ismp.administrator"
CODE_DEPARTMENT_HEAD = "ismp.department_head"

SCOPE_ORGANISATION = "ORGANISATION"
SCOPE_CAMPUS = "CAMPUS"
SCOPE_DEPARTMENT = "DEPARTMENT"


def _grant(RoleGrant, user_id, role_code):
    """The live grant for this role, creating it if missing. True if created."""

    live = RoleGrant.objects.filter(
        user_id=user_id, role_code=role_code, revoked_at__isnull=True
    ).first()
    if live is not None:
        return False
    RoleGrant.objects.create(
        user_id=user_id, role_code=role_code, source=SOURCE_MIGRATION
    )
    return True


def _placement(RolePlacement, user_id, role_code, scope_kind, **fields):
    """The live placement at this place, creating it if missing."""

    existing = RolePlacement.objects.filter(
        user_id=user_id,
        role_code=role_code,
        scope_kind=scope_kind,
        revoked_at__isnull=True,
        **fields,
    ).first()
    if existing is not None:
        return False
    RolePlacement.objects.create(
        user_id=user_id,
        role_code=role_code,
        scope_kind=scope_kind,
        source=SOURCE_MIGRATION,
        is_active=True,
        **fields,
    )
    return True


def forwards(apps, schema_editor):
    UserProfile = apps.get_model("ismp", "UserProfile")
    RoleGrant = apps.get_model("ismp", "RoleGrant")
    RolePlacement = apps.get_model("ismp", "RolePlacement")
    CampusDepartmentOffering = apps.get_model("ismp", "CampusDepartmentOffering")

    granted = 0
    placed = 0
    undecided = []

    profiles = UserProfile.objects.select_related("user", "campus", "department")
    for profile in profiles.iterator():
        role_code = LABEL_TO_CODE.get((profile.role or "").strip())
        if role_code is None:
            continue
        if profile.user is None or not profile.user.is_active:
            continue

        if _grant(RoleGrant, profile.user_id, role_code):
            granted += 1

        if role_code == CODE_ADMINISTRATOR:
            if _placement(
                RolePlacement,
                profile.user_id,
                role_code,
                SCOPE_ORGANISATION,
            ):
                placed += 1
            continue

        if profile.department_id is None:
            undecided.append(
                f"{profile.user.username}: {profile.role} with no department"
            )
            continue

        if role_code == CODE_DEPARTMENT_HEAD:
            if _placement(
                RolePlacement,
                profile.user_id,
                role_code,
                SCOPE_DEPARTMENT,
                department_id=profile.department_id,
            ):
                placed += 1
            continue

        if profile.campus_id is None:
            undecided.append(
                f"{profile.user.username}: {profile.role} of "
                f"{profile.department.name} with no campus"
            )
            continue

        offering = CampusDepartmentOffering.objects.filter(
            campus_id=profile.campus_id,
            department_id=profile.department_id,
            is_active=True,
        ).first()
        if offering is None:
            undecided.append(
                f"{profile.user.username}: {profile.role} of "
                f"{profile.department.name} at {profile.campus.name} -- "
                "that department is not recorded as running on that campus"
            )
            continue

        if _placement(
            RolePlacement,
            profile.user_id,
            role_code,
            SCOPE_CAMPUS,
            campus_offering_id=offering.pk,
        ):
            placed += 1

    print(
        f"\n  placements: {granted} grant(s) and {placed} placement(s) written "
        f"from existing profiles."
    )
    if undecided:
        print(
            "  needs a person's decision before the switch is thrown "
            f"({len(undecided)}):"
        )
        for line in undecided:
            print(f"    - {line}")


def backwards(apps, schema_editor):
    RoleGrant = apps.get_model("ismp", "RoleGrant")
    RolePlacement = apps.get_model("ismp", "RolePlacement")

    RolePlacement.objects.filter(source=SOURCE_MIGRATION).delete()
    RoleGrant.objects.filter(source=SOURCE_MIGRATION).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("ismp", "0102_placement_authorization"),
    ]

    operations = [migrations.RunPython(forwards, backwards)]
