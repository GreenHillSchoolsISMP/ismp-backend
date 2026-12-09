from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory

from ismp.models import Campus, Department, UserProfile
from ismp.oidc_auth import (
    GreenHillTokenAuthentication,
    ISMPAdminRequired,
    ISMPBearerRequired,
)


def _fake_userinfo(claims, status_code=200):
    """A stand-in for auth's /userinfo/ response."""
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = claims
    return response


class EmailDomainTests(TestCase):
    def setUp(self):
        cache.clear()
        self.auth = GreenHillTokenAuthentication()
        self.factory = APIRequestFactory()

    def _request(self, token="abc123"):
        raw = self.factory.get(
            "/api/v1/anything/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )
        return Request(raw)

    @patch("ismp.oidc_auth.requests.get")
    def test_greenhill_email_without_any_system_is_let_in(self, mock_get):
        mock_get.return_value = _fake_userinfo({
            "email": "allowed@greenhillacademy.ac.ug",
            "authorized_systems": [],
        })
        user, _token = self.auth.authenticate(self._request())
        self.assertEqual(user.email, "allowed@greenhillacademy.ac.ug")

    @patch("ismp.oidc_auth.requests.get")
    def test_other_domain_is_refused_and_not_created(self, mock_get):
        mock_get.return_value = _fake_userinfo({
            "email": "outsider@gmail.com",
        })
        with self.assertRaises(exceptions.PermissionDenied):
            self.auth.authenticate(self._request(token="def456"))
        self.assertFalse(
            get_user_model().objects.filter(username="outsider@gmail.com").exists()
        )

    @patch("ismp.oidc_auth.requests.get")
    def test_lookalike_domain_is_refused(self, mock_get):
        mock_get.return_value = _fake_userinfo({
            "email": "x@evilgreenhillacademy.ac.ug",
        })
        with self.assertRaises(exceptions.PermissionDenied):
            self.auth.authenticate(self._request(token="ghi789"))


@override_settings(ISMP_AUTH_ENFORCED=True)
class EnforcedIdentityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.auth = GreenHillTokenAuthentication()
        self.factory = APIRequestFactory()

    def _request(self, token="enforced-token"):
        raw = self.factory.get(
            "/api/v1/anything/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )
        return Request(raw)

    def _claims(self, **overrides):
        return {
            "sub": "auth-subject-1",
            "email": "allowed@greenhillacademy.ac.ug",
            "name": "Auth Staff Member",
            "authorized_systems": ["Incident Service Management"],
            **overrides,
        }

    @patch("ismp.oidc_auth.requests.get")
    def test_requires_the_ismp_authorized_system(self, mock_get):
        mock_get.return_value = _fake_userinfo(
            self._claims(authorized_systems=[])
        )

        with self.assertRaisesMessage(
            exceptions.PermissionDenied, "You don't have access to ISMP."
        ):
            self.auth.authenticate(self._request())

        self.assertFalse(
            get_user_model()
            .objects.filter(email="allowed@greenhillacademy.ac.ug")
            .exists()
        )

    @patch("ismp.oidc_auth.requests.get")
    def test_the_current_system_name_grants_access(self, mock_get):
        mock_get.return_value = _fake_userinfo(
            self._claims(authorized_systems=["EID", "PMS", "ISMP"])
        )

        user, _token = self.auth.authenticate(self._request())

        self.assertEqual(user.email, "allowed@greenhillacademy.ac.ug")

    @patch("ismp.oidc_auth.requests.get")
    def test_the_old_system_name_still_grants_access(self, mock_get):
        mock_get.return_value = _fake_userinfo(
            self._claims(authorized_systems=["Incident Service Management"])
        )

        user, _token = self.auth.authenticate(self._request())

        self.assertEqual(user.email, "allowed@greenhillacademy.ac.ug")

    @patch("ismp.oidc_auth.requests.get")
    def test_the_system_name_is_compared_trimmed_and_case_insensitively(
        self, mock_get
    ):
        mock_get.return_value = _fake_userinfo(
            self._claims(authorized_systems=["EID", " ismp "])
        )

        user, _token = self.auth.authenticate(self._request())

        self.assertEqual(user.email, "allowed@greenhillacademy.ac.ug")

    @patch("ismp.oidc_auth.requests.get")
    def test_another_system_alone_is_refused(self, mock_get):
        mock_get.return_value = _fake_userinfo(
            self._claims(authorized_systems=["EID"])
        )

        with self.assertRaisesMessage(
            exceptions.PermissionDenied, "You don't have access to ISMP."
        ):
            self.auth.authenticate(self._request())

        self.assertFalse(
            get_user_model()
            .objects.filter(email="allowed@greenhillacademy.ac.ug")
            .exists()
        )

    @override_settings(ISMP_AUTH_SYSTEM_NAMES=["ISMP"])
    @patch("ismp.oidc_auth.requests.get")
    def test_a_name_left_out_of_the_setting_is_refused(self, mock_get):
        mock_get.return_value = _fake_userinfo(
            self._claims(authorized_systems=["Incident Service Management"])
        )

        with self.assertRaisesMessage(
            exceptions.PermissionDenied, "You don't have access to ISMP."
        ):
            self.auth.authenticate(self._request())

    @patch("ismp.oidc_auth.requests.get")
    def test_requires_an_auth_subject(self, mock_get):
        mock_get.return_value = _fake_userinfo(self._claims(sub=""))

        with self.assertRaises(exceptions.AuthenticationFailed):
            self.auth.authenticate(self._request())

    @patch("ismp.oidc_auth.requests.get")
    def test_links_an_existing_profile_and_takes_the_role_from_auth(
        self, mock_get
    ):
        User = get_user_model()
        user = User.objects.create_user(
            username="existing-staff",
            email="allowed@greenhillacademy.ac.ug",
        )
        campus = Campus.objects.create(name="Existing Campus")
        department = Department.objects.create(name="Existing Department")
        profile = UserProfile.objects.create(
            user=user,
            full_name="ISMP Name",
            role="Campus Action Officer",
            campus=campus,
            department=department,
        )
        mock_get.return_value = _fake_userinfo(
            self._claims(roles=["ismp.department_head"])
        )

        authenticated_user, _token = self.auth.authenticate(self._request())

        profile.refresh_from_db()
        self.assertEqual(authenticated_user, user)
        self.assertEqual(profile.auth_subject, "auth-subject-1")
        # The name is Auth's, so a sign-in corrects a copy that drifted.
        self.assertEqual(profile.full_name, "Auth Staff Member")
        # Auth is the source of truth for the role; ISMP keeps the placement.
        self.assertEqual(profile.role, "Department Head")
        self.assertEqual(profile.campus, campus)
        self.assertEqual(profile.department, department)

    @patch("ismp.oidc_auth.requests.get")
    def test_an_existing_users_new_name_and_photo_are_saved(self, mock_get):
        """A rename and a new photo in Auth must both reach the ISMP copy."""
        User = get_user_model()
        user = User.objects.create_user(
            username="existing-staff",
            email="allowed@greenhillacademy.ac.ug",
        )
        profile = UserProfile.objects.create(
            user=user,
            full_name="Old Name",
            role="Staff",
        )
        mock_get.return_value = _fake_userinfo(
            self._claims(
                name="New Name",
                given_name="New",
                family_name="Name",
                picture="https://auth.example.test/media/avatars/9.png?v=2",
            )
        )

        authenticated_user, _token = self.auth.authenticate(self._request())

        self.assertEqual(authenticated_user, user)
        profile.refresh_from_db()
        user.refresh_from_db()
        self.assertEqual(profile.full_name, "New Name")
        self.assertEqual(
            profile.avatar, "https://auth.example.test/media/avatars/9.png?v=2"
        )
        self.assertEqual(user.first_name, "New")
        self.assertEqual(user.last_name, "Name")

    @patch("ismp.oidc_auth.requests.get")
    def test_new_profile_has_no_demo_scope_or_contact_data(self, mock_get):
        mock_get.return_value = _fake_userinfo(self._claims())

        user, _token = self.auth.authenticate(self._request())
        profile = UserProfile.objects.get(user=user)

        self.assertEqual(profile.auth_subject, "auth-subject-1")
        self.assertEqual(profile.full_name, "Auth Staff Member")
        self.assertEqual(profile.role, "Staff")
        self.assertIsNone(profile.campus_id)
        self.assertIsNone(profile.department_id)
        self.assertEqual(profile.phone, "")
        self.assertEqual(profile.bio, "")

    @patch("ismp.oidc_auth.requests.get")
    def test_profile_linked_to_another_subject_is_refused(self, mock_get):
        User = get_user_model()
        user = User.objects.create_user(
            username="existing-staff",
            email="allowed@greenhillacademy.ac.ug",
        )
        UserProfile.objects.create(user=user, auth_subject="another-subject")
        mock_get.return_value = _fake_userinfo(self._claims())

        with self.assertRaises(exceptions.PermissionDenied):
            self.auth.authenticate(self._request())

    @patch("ismp.oidc_auth.requests.get")
    def test_allowed_bearer_can_reach_staff_history(self, mock_get):
        mock_get.return_value = _fake_userinfo(self._claims())
        response = APIClient().get(
            "/api/v1/incidents/history/",
            HTTP_AUTHORIZATION="Bearer staff-history-token",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            UserProfile.objects.filter(auth_subject="auth-subject-1").exists()
        )


class AuthenticationSwitchTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.permission = ISMPBearerRequired()

    def _request(self, auth=None):
        request = Request(self.factory.get("/api/v1/incidents/history/"))
        request.user = AnonymousUser()
        request.auth = auth
        return request

    @override_settings(ISMP_AUTH_ENFORCED=False)
    def test_authentication_requirement_is_disabled_by_default(self):
        self.assertTrue(self.permission.has_permission(self._request(), None))

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_enforced_mode_rejects_anonymous_and_session_identity(self):
        self.assertFalse(self.permission.has_permission(self._request(), None))

        request = self._request()
        request.user = get_user_model()(is_active=True)
        self.assertFalse(self.permission.has_permission(request, None))

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_enforced_mode_accepts_bearer_identity(self):
        request = self._request(auth="opaque-access-token")
        request.user = get_user_model()(is_active=True)

        self.assertTrue(self.permission.has_permission(request, None))

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_enforced_mode_blocks_unauthenticated_staff_endpoint(self):
        response = APIClient().get("/api/v1/incidents/history/")

        self.assertIn(response.status_code, {401, 403})

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_admin_permission_uses_the_ismp_profile_role(self):
        user = get_user_model().objects.create_user(
            username="ismp-admin",
            email="admin@greenhillacademy.ac.ug",
        )
        UserProfile.objects.create(user=user, role="Administrator")
        request = self._request(auth="admin-token")
        request.user = user

        self.assertTrue(ISMPAdminRequired().has_permission(request, None))

        user.profile.role = "Staff"
        user.profile.save(update_fields=["role"])
        self.assertFalse(ISMPAdminRequired().has_permission(request, None))

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_django_staff_flags_do_not_unlock_the_admin_permission(self):
        User = get_user_model()
        for number, flags in enumerate(
            (
                {"is_staff": True},
                {"is_superuser": True},
                {"is_staff": True, "is_superuser": True},
            )
        ):
            user = User.objects.create_user(
                username=f"flag-only-{number}",
                email=f"flag-only-{number}@greenhillacademy.ac.ug",
                **flags,
            )
            UserProfile.objects.create(user=user, role="Staff")
            request = self._request(auth="flag-token")
            request.user = user

            self.assertFalse(
                ISMPAdminRequired().has_permission(request, None), flags
            )

            # Holding the role as well is the only thing that lets them in.
            user.profile.role = "Administrator"
            user.profile.save(update_fields=["role"])
            self.assertTrue(
                ISMPAdminRequired().has_permission(request, None), flags
            )

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_admin_endpoint_refuses_staff_and_superusers_without_the_role(self):
        User = get_user_model()
        url = reverse("department-list")
        staffer = User.objects.create_user(
            username="flag-staff",
            email="flag-staff@greenhillacademy.ac.ug",
            is_staff=True,
            is_superuser=True,
        )
        UserProfile.objects.create(user=staffer, role="Staff")

        client = APIClient()
        client.force_authenticate(user=staffer, token="flag-token")
        response = client.post(url, {"name": "Flag Department"}, format="json")

        self.assertEqual(response.status_code, 403)

        staffer.profile.role = "Administrator"
        staffer.profile.save(update_fields=["role"])
        response = client.post(url, {"name": "Flag Department"}, format="json")
        self.assertEqual(response.status_code, 201)

    @override_settings(ISMP_AUTH_ENFORCED=False)
    def test_without_enforcement_the_django_staff_check_still_stands(self):
        User = get_user_model()
        staffer = User.objects.create_user(
            username="local-staff",
            email="local-staff@greenhillacademy.ac.ug",
            is_staff=True,
        )
        UserProfile.objects.create(user=staffer, role="Staff")
        request = self._request()
        request.user = staffer

        self.assertTrue(ISMPAdminRequired().has_permission(request, None))

        staffer.is_staff = False
        staffer.save(update_fields=["is_staff"])
        self.assertFalse(ISMPAdminRequired().has_permission(request, None))