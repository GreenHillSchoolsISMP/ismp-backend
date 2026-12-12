"""Guards on the rollout itself, not on the engine.

Three things have to stay true for the rollout to remain reversible and for the
switch to stay a decision rather than an accident:

* nothing this repository ships turns ``ISMP_PLACEMENTS_ENABLED`` on;
* the backfill writes only what the existing data actually says, and reversing
  it removes exactly what it wrote;
* the to-do list of accounts it could not place can be asked for again at any
  time, without writing anything.

These are tests because each of them is a promise that is easy to break by
accident -- an env var added to a compose file, a backfill that guesses, a
report that quietly fixes what it was meant to report.
"""

import importlib
import io
import os
import re
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase

from ismp.models import (
    Campus,
    CampusDepartmentOffering,
    Department,
    RoleGrant,
    RolePlacement,
    UserProfile,
)

BASE_DIR = Path(settings.BASE_DIR)

backfill = importlib.import_module("ismp.migrations.0103_backfill_placements")

TRUTHY_ASSIGNMENT = re.compile(
    r"ISMP_PLACEMENTS_ENABLED\s*[:=]\s*[\"']?(1|true|yes|on)\b",
    re.IGNORECASE,
)

# The files a deployment is configured by. Deliberately not the docs: an
# operator's runbook has to be able to show the command that turns it on.
CONFIGURATION_GLOBS = ("*.yml", "*.yaml", "Dockerfile*", "*.sh", "*.env")


def configuration_files():
    found = []
    for pattern in CONFIGURATION_GLOBS:
        found.extend(sorted(BASE_DIR.glob(pattern)))
    found.extend(sorted((BASE_DIR / "greenhill").glob("*.py")))
    return [path for path in found if path.is_file()]


class RolloutSwitchTests(TestCase):
    def test_the_engine_is_off_when_nothing_says_otherwise(self):
        """The suite runs against the legacy answer, so every test that wants
        the engine has to ask for it by name."""

        self.assertFalse(settings.ISMP_PLACEMENTS_ENABLED)

    def test_no_shipped_configuration_turns_the_engine_on(self):
        """Turning it on is an operator's act at deploy time, not a committed
        setting: a committed setting would be reviewed once and forgotten."""

        offenders = [
            path.name
            for path in configuration_files()
            if TRUTHY_ASSIGNMENT.search(path.read_text(encoding="utf-8", errors="replace"))
        ]
        self.assertEqual(
            offenders,
            [],
            "these files switch the placement engine on: " + ", ".join(offenders),
        )

    def test_the_flag_is_read_as_a_switch_from_the_environment(self):
        from greenhill.settings import _env_flag

        with patch.dict(os.environ, {"ISMP_FLAG_UNDER_TEST": "1"}):
            self.assertTrue(_env_flag("ISMP_FLAG_UNDER_TEST", False))
        with patch.dict(os.environ, {"ISMP_FLAG_UNDER_TEST": "false"}):
            self.assertFalse(_env_flag("ISMP_FLAG_UNDER_TEST", True))
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ISMP_FLAG_NOBODY_SET", None)
            self.assertFalse(_env_flag("ISMP_FLAG_NOBODY_SET", False))


class BackfillFixture(TestCase):
    def setUp(self):
        User = get_user_model()
        self.campus = Campus.objects.create(name="Main Campus")
        self.other_campus = Campus.objects.create(name="Annex Campus")
        self.department = Department.objects.create(name="ICT")
        CampusDepartmentOffering.objects.create(
            campus=self.campus, department=self.department
        )
        self.User = User

    def person(self, username, role, *, campus=None, department=None, active=True):
        user = self.User.objects.create_user(
            username=username, email=f"{username}@example.com", is_active=active
        )
        UserProfile.objects.create(
            user=user, role=role, campus=campus, department=department
        )
        return user

    def run_backfill(self):
        out = io.StringIO()
        with redirect_stdout(out):
            backfill.forwards(apps, None)
        return out.getvalue()

    def placements_of(self, user):
        return list(
            RolePlacement.objects.filter(user=user, revoked_at__isnull=True).values_list(
                "role_code", "scope_kind"
            )
        )


class BackfillTests(BackfillFixture):
    def test_an_administrator_becomes_an_organisation_placement(self):
        user = self.person("admin", "Administrator")

        self.run_backfill()

        self.assertEqual(
            self.placements_of(user),
            [("ismp.administrator", "ORGANISATION")],
        )
        self.assertTrue(
            RoleGrant.objects.filter(user=user, source="MIGRATION").exists()
        )

    def test_a_department_head_is_placed_on_the_department_not_a_campus(self):
        user = self.person(
            "head", "Department Head", campus=self.other_campus, department=self.department
        )

        self.run_backfill()

        self.assertEqual(
            self.placements_of(user),
            [("ismp.department_head", "DEPARTMENT")],
        )
        placement = RolePlacement.objects.get(user=user)
        self.assertIsNone(placement.campus_id)
        self.assertEqual(placement.department_id, self.department.pk)

    def test_an_officer_is_placed_where_the_offering_records_the_department(self):
        user = self.person(
            "officer", "Action Officer", campus=self.campus, department=self.department
        )

        self.run_backfill()

        self.assertEqual(
            self.placements_of(user), [("ismp.action_officer", "CAMPUS")]
        )
        placement = RolePlacement.objects.get(user=user)
        self.assertEqual(placement.campus_offering.campus_id, self.campus.pk)

    def test_an_officer_at_a_campus_that_does_not_run_the_department_is_reported(self):
        user = self.person(
            "officer",
            "Action Officer",
            campus=self.other_campus,
            department=self.department,
        )

        report = self.run_backfill()

        self.assertEqual(self.placements_of(user), [])
        self.assertIn("officer", report)
        self.assertIn("not recorded as running on that campus", report)

    def test_an_officer_with_no_campus_is_not_widened_to_every_campus(self):
        user = self.person("officer", "Action Officer", department=self.department)

        report = self.run_backfill()

        self.assertEqual(self.placements_of(user), [])
        self.assertEqual(
            RolePlacement.objects.filter(user=user, scope_kind="DEPARTMENT").count(), 0
        )
        self.assertIn("with no campus", report)

    def test_a_teacher_is_left_alone(self):
        self.person("teacher", "Teacher", campus=self.campus, department=self.department)

        self.run_backfill()

        self.assertEqual(RoleGrant.objects.count(), 0)
        self.assertEqual(RolePlacement.objects.count(), 0)

    def test_an_inactive_account_is_left_alone(self):
        self.person("gone", "Administrator", active=False)

        self.run_backfill()

        self.assertEqual(RoleGrant.objects.count(), 0)

    def test_running_it_twice_writes_nothing_the_second_time(self):
        self.person("officer", "Action Officer", campus=self.campus, department=self.department)

        first = self.run_backfill()
        second = self.run_backfill()

        self.assertIn("1 grant(s) and 1 placement(s)", first)
        self.assertIn("0 grant(s) and 0 placement(s)", second)
        self.assertEqual(RolePlacement.objects.count(), 1)

    def test_reversing_removes_only_what_the_migration_wrote(self):
        migrated = self.person("officer", "Action Officer", campus=self.campus, department=self.department)
        granted = self.person("officer2", "Action Officer", campus=self.campus, department=self.department)
        RoleGrant.objects.create(user=granted, role_code="ismp.action_officer", source="AUTH")
        RolePlacement.objects.create(
            user=granted,
            role_code="ismp.action_officer",
            scope_kind="CAMPUS",
            source="AUTH",
            campus_offering=CampusDepartmentOffering.objects.get(),
        )

        self.run_backfill()
        backfill.backwards(apps, None)

        self.assertFalse(RolePlacement.objects.filter(user=migrated).exists())
        self.assertFalse(RoleGrant.objects.filter(user=migrated).exists())
        self.assertTrue(RolePlacement.objects.filter(user=granted, source="AUTH").exists())
        self.assertTrue(RoleGrant.objects.filter(user=granted, source="AUTH").exists())


class PlacementReportTests(BackfillFixture):
    def report(self, *args):
        out = io.StringIO()
        call_command("placement_report", *args, stdout=out)
        return out.getvalue()

    def test_a_placed_account_is_not_on_the_to_do_list(self):
        user = self.person(
            "officer", "Action Officer", campus=self.campus, department=self.department
        )
        RoleGrant.objects.create(user=user, role_code="ismp.action_officer")
        RolePlacement.objects.create(
            user=user,
            role_code="ismp.action_officer",
            scope_kind="CAMPUS",
            campus_offering=CampusDepartmentOffering.objects.get(),
        )

        report = self.report()

        self.assertIn("placed and ready:                  1", report)
        self.assertNotIn("needs a person's decision", report)

    def test_an_account_with_no_grant_is_reported_as_such(self):
        self.person("officer", "Action Officer", campus=self.campus, department=self.department)

        report = self.report()

        self.assertIn("no role grant: 1", report)
        self.assertIn("officer", report)

    def test_an_account_whose_campus_does_not_run_the_department_is_reported(self):
        user = self.person(
            "officer",
            "Action Officer",
            campus=self.other_campus,
            department=self.department,
        )
        RoleGrant.objects.create(user=user, role_code="ismp.action_officer")

        report = self.report()

        self.assertIn("no recorded offering: 1", report)

    def test_people_who_raise_tickets_are_not_a_gap(self):
        self.person("teacher", "Teacher", campus=self.campus, department=self.department)

        report = self.report()

        self.assertIn("accounts with an operational role: 0", report)

    def test_strict_exits_non_zero_when_anything_is_missing(self):
        self.person("officer", "Action Officer", campus=self.campus, department=self.department)

        with self.assertRaises(SystemExit):
            self.report("--strict")

    def test_it_reports_without_repairing(self):
        self.person("officer", "Action Officer", campus=self.campus, department=self.department)

        self.report()

        self.assertEqual(RoleGrant.objects.count(), 0)
        self.assertEqual(RolePlacement.objects.count(), 0)
