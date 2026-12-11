"""Tests for the Auth role codes ISMP translates and the placement command.

The rules these pin down are the ones that decide who can do what in ISMP:

* every code Auth can send maps to a real ``UserProfile`` label,
* anything unknown, missing or malformed means "Staff" -- never
  "Administrator",
* the most privileged code wins when more than one arrives,
* the mapping is applied on every sign-in and renewal, and campus/department
  survive it.
"""

import re
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from ismp.auth_roles import (
    DEFAULT_ROLE,
    ROLE_BY_CODE,
    ROLE_ORDER,
    codes_from_claims,
    role_from_claims,
)
from ismp.models import Campus, Department, UserProfile
from ismp.oidc_auth import GreenHillTokenAuthentication, ISMPAdminRequired

EMAIL = "allowed@greenhillacademy.ac.ug"
ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*m")


def plain(output):
    return ANSI_PATTERN.sub("", output)


class RoleMappingTests(SimpleTestCase):
    def test_every_code_maps_to_a_real_role_choice(self):
        labels = {value for value, _label in UserProfile.ROLE_CHOICES}
        self.assertEqual(set(ROLE_BY_CODE), set(ROLE_ORDER))
        self.assertEqual(len(ROLE_ORDER), 7)
        for code, label in ROLE_BY_CODE.items():
            self.assertIn(label, labels, code)

    def test_every_code_maps_to_its_label(self):
        for code, label in ROLE_BY_CODE.items():
            self.assertEqual(role_from_claims({"roles": [code]}), label, code)

    def test_new_role_codes(self):
        self.assertEqual(
            role_from_claims({"roles": ["ismp.action_officer"]}), "Action Officer"
        )
        self.assertEqual(
            role_from_claims({"roles": ["ismp.public_reporter"]}), "Public Reporter"
        )

    def test_retired_officer_names_still_work(self):
        for value in (
            "ismp.campus_action_officer",
            "Campus Action Officer",
            "campus action officer",
        ):
            self.assertEqual(
                role_from_claims({"roles": [value]}), "Action Officer", value
            )

    def test_retired_student_and_parent_names_become_public_reporter(self):
        for value in ("ismp.student", "ismp.parent", "Student", "Parent"):
            self.assertEqual(
                role_from_claims({"roles": [value]}), "Public Reporter", value
            )

    def test_nothing_usable_means_staff(self):
        for claims in (
            {},
            {"roles": []},
            {"roles": None},
            {"roles": "not a code"},
            {"roles": [None, 5, {}, []]},
        ):
            self.assertEqual(role_from_claims(claims), DEFAULT_ROLE, claims)

    def test_an_unknown_code_is_staff_and_never_administrator(self):
        for raw in ("ismp.principal", "ismp.", "eid.administrator", "pms.staff"):
            self.assertEqual(role_from_claims({"roles": [raw]}), "Staff", raw)

    def test_the_role_claim_is_read_whichever_way_it_names_a_role(self):
        self.assertEqual(role_from_claims({"role": "ismp.teacher"}), "Teacher")
        self.assertEqual(role_from_claims({"role": "Teacher"}), "Teacher")

    def test_a_role_name_is_read_like_a_code(self):
        self.assertEqual(
            role_from_claims({"roles": ["Administrator"]}), "Administrator"
        )
        self.assertEqual(role_from_claims({"roles": ["Staff"]}), "Staff")
        self.assertEqual(
            role_from_claims({"roles": ["campus action officer"]}),
            "Action Officer",
        )

    def test_the_old_system_name_prefix_is_still_understood(self):
        self.assertEqual(
            role_from_claims(
                {"roles": ["incident_service_management.administrator"]}
            ),
            "Administrator",
        )
        self.assertEqual(
            role_from_claims({"roles": ["INCIDENT_SERVICE_MANAGEMENT.STAFF"]}),
            "Staff",
        )

    @override_settings(ISMP_AUTH_SYSTEM_NAMES=["ISMP"])
    def test_the_accepted_system_names_come_from_the_setting(self):
        self.assertEqual(
            role_from_claims({"roles": ["ismp.administrator"]}), "Administrator"
        )
        self.assertEqual(
            role_from_claims(
                {"roles": ["incident_service_management.administrator"]}
            ),
            "Staff",
        )

    def test_case_and_spacing_are_forgiven(self):
        self.assertEqual(role_from_claims({"roles": [" ISMP.Teacher "]}), "Teacher")

    def test_the_most_privileged_code_wins(self):
        # Auth can send a baseline code alongside the real job; the higher one
        # is the job the person does.
        self.assertEqual(
            role_from_claims({"roles": ["ismp.staff", "ismp.administrator"]}),
            "Administrator",
        )
        self.assertEqual(
            role_from_claims(
                {"roles": ["ismp.campus_action_officer", "ismp.department_supervisor"]}
            ),
            "Department Supervisor",
        )
        self.assertEqual(
            role_from_claims(
                {"roles": ["ismp.department_head", "ismp.administrator"]}
            ),
            "Administrator",
        )
        # An unknown code is not a promotion: it is ignored, not ranked.
        self.assertEqual(
            role_from_claims({"roles": ["ismp.principal", "ismp.staff"]}),
            "Staff",
        )
        self.assertEqual(
            role_from_claims({"roles": ["ismp.principal"], "role": "ismp.teacher"}),
            "Teacher",
        )

    def test_codes_are_deduplicated_and_read_from_a_bare_string(self):
        self.assertEqual(
            codes_from_claims({"roles": ["ismp.teacher", "ismp.teacher"]}),
            ["ismp.teacher"],
        )
        self.assertEqual(codes_from_claims({"roles": "ismp.teacher"}), ["ismp.teacher"])

    def test_the_role_and_roles_claims_together_do_not_repeat(self):
        self.assertEqual(
            codes_from_claims({"roles": ["ismp.teacher"], "role": "ismp.teacher"}),
            ["ismp.teacher"],
        )


def _fake_userinfo(claims, status_code=200):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = claims
    return response


@override_settings(ISMP_AUTH_ENFORCED=True)
class SignInRoleSyncTests(TestCase):
    def setUp(self):
        cache.clear()
        self.auth = GreenHillTokenAuthentication()
        self.factory = APIRequestFactory()

    def _request(self, token="role-token"):
        raw = self.factory.get(
            "/api/v1/anything/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )
        return Request(raw)

    def _claims(self, **overrides):
        return {
            "sub": "auth-subject-1",
            "email": EMAIL,
            "name": "Auth Staff Member",
            "authorized_systems": ["Incident Service Management"],
            **overrides,
        }

    def _sign_in(self, **overrides):
        # userinfo is cached per token for 60s; a fresh sign-in must see new claims.
        cache.clear()
        with patch("ismp.oidc_auth.requests.get") as mock_get:
            mock_get.return_value = _fake_userinfo(self._claims(**overrides))
            user, _token = self.auth.authenticate(self._request())
        return user

    def test_a_new_profile_takes_the_label_from_the_claim(self):
        user = self._sign_in(roles=["ismp.campus_action_officer"])

        self.assertEqual(user.profile.role, "Action Officer")

    def test_the_role_follows_the_claim_on_a_later_sign_in(self):
        user = self._sign_in(roles=["ismp.teacher"])
        self.assertEqual(user.profile.role, "Teacher")

        user = self._sign_in(roles=["ismp.department_supervisor"])

        user.refresh_from_db()
        self.assertEqual(user.profile.role, "Department Supervisor")

    def test_a_missing_code_puts_the_person_back_on_staff(self):
        user = self._sign_in(roles=["ismp.administrator"])
        self.assertEqual(user.profile.role, "Administrator")

        user = self._sign_in()

        user.refresh_from_db()
        self.assertEqual(user.profile.role, "Staff")

    def test_two_codes_at_sign_in_take_the_most_privileged(self):
        # Auth sends the baseline code with the real job; the job must win.
        user = self._sign_in(roles=["ismp.staff", "ismp.administrator"])

        self.assertEqual(user.profile.role, "Administrator")

    def test_a_role_taken_away_in_auth_drops_the_person_to_staff(self):
        user = self._sign_in(roles=["ismp.staff", "ismp.administrator"])
        self.assertEqual(user.profile.role, "Administrator")

        user = self._sign_in(roles=["ismp.staff"])

        user.refresh_from_db()
        self.assertEqual(user.profile.role, "Staff")

    def test_the_placement_and_notes_survive_the_sync(self):
        campus = Campus.objects.create(name="Main Campus")
        department = Department.objects.create(name="ICT")
        User = get_user_model()
        user = User.objects.create_user(username="keeper", email=EMAIL)
        UserProfile.objects.create(
            user=user,
            full_name="Kept Name",
            role="Staff",
            campus=campus,
            department=department,
            bio="Kept bio",
        )

        user = self._sign_in(roles=["ismp.teacher"])

        profile = user.profile
        profile.refresh_from_db()
        self.assertEqual(profile.role, "Teacher")
        # Auth owns the name, so it is corrected; placement and notes are ISMP's
        # own and must be left alone by a sign-in.
        self.assertEqual(profile.full_name, "Auth Staff Member")
        self.assertEqual(profile.campus_id, campus.pk)
        self.assertEqual(profile.department_id, department.pk)
        self.assertEqual(profile.bio, "Kept bio")

    def test_an_administrator_role_name_from_auth_becomes_administrator(self):
        user = self._sign_in(
            roles=["Administrator"], authorized_systems=["EID", "PMS", "ISMP"]
        )

        self.assertEqual(user.profile.role, "Administrator")

    def test_a_staff_role_name_from_auth_becomes_staff(self):
        user = self._sign_in(
            roles=["Staff"], authorized_systems=["EID", "PMS", "ISMP"]
        )

        self.assertEqual(user.profile.role, "Staff")

    def test_the_administrator_code_unlocks_the_admin_permission(self):
        user = self._sign_in(roles=["ismp.administrator"])
        request = self._request()
        request.user = user
        request.auth = "opaque-access-token"

        self.assertTrue(ISMPAdminRequired().has_permission(request, None))

    def test_a_teacher_does_not_unlock_the_admin_permission(self):
        user = self._sign_in(roles=["ismp.teacher"])
        request = self._request()
        request.user = user
        request.auth = "opaque-access-token"

        self.assertFalse(ISMPAdminRequired().has_permission(request, None))


class SetProfilePlacementTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username=EMAIL, email=EMAIL)
        self.profile = UserProfile.objects.create(user=self.user, role="Teacher")
        self.campus = Campus.objects.create(name="Main Campus")
        self.other_campus = Campus.objects.create(name="Annex Campus")
        self.department = Department.objects.create(name="ICT")
        self.other_department = Department.objects.create(name="Facilities")

    def run_command(self, *args, email=EMAIL):
        out = StringIO()
        call_command("set_profile_placement", email, *args, stdout=out)
        return plain(out.getvalue())

    def test_sets_campus_and_department(self):
        self.run_command("--campus", "main campus", "--department", "facilities")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.campus_id, self.campus.pk)
        self.assertEqual(self.profile.department_id, self.other_department.pk)

    def test_clearing_one_field_leaves_the_other_alone(self):
        self.profile.campus = self.campus
        self.profile.department = self.department
        self.profile.save(update_fields=["campus", "department"])

        self.run_command("--clear-department")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.campus_id, self.campus.pk)
        self.assertIsNone(self.profile.department_id)

    def test_an_unknown_campus_lists_the_known_names(self):
        with self.assertRaises(CommandError) as caught:
            self.run_command("--campus", "Moon Base")

        message = str(caught.exception)
        self.assertIn("No campus called 'Moon Base'", message)
        self.assertIn("Main Campus", message)

    def test_an_unknown_email_is_refused(self):
        with self.assertRaises(CommandError) as caught:
            self.run_command("--clear-campus", email="nobody@greenhillacademy.ac.ug")
        self.assertIn("No ISMP profile", str(caught.exception))

    def test_dry_run_writes_nothing(self):
        output = self.run_command("--campus", "Main Campus", "--dry-run")

        self.profile.refresh_from_db()
        self.assertIsNone(self.profile.campus_id)
        self.assertIn("[dry run]", output)

    def test_an_unchanged_placement_says_so(self):
        self.profile.campus = self.campus
        self.profile.save(update_fields=["campus"])

        self.assertIn("already correct", self.run_command("--campus", "Main Campus"))

    def test_no_field_is_an_error(self):
        with self.assertRaises(CommandError):
            self.run_command()

    def test_setting_and_clearing_the_same_field_is_an_error(self):
        with self.assertRaises(CommandError):
            self.run_command("--campus", "Main Campus", "--clear-campus")

    def test_the_role_is_never_touched(self):
        self.run_command("--campus", "Annex Campus")

        self.profile.refresh_from_db()
        self.assertEqual(self.profile.role, "Teacher")
