from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework.test import APIClient, APIRequestFactory

from ismp.accounts import DEMO_USERNAME, current_user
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
    def test_requires_an_auth_subject(self, mock_get):
        mock_get.return_value = _fake_userinfo(self._claims(sub=""))

        with self.assertRaises(exceptions.AuthenticationFailed):
            self.auth.authenticate(self._request())

    @patch("ismp.oidc_auth.requests.get")
    def test_links_an_existing_profile_without_changing_ismp_scope(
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
        mock_get.return_value = _fake_userinfo(self._claims())

        authenticated_user, _token = self.auth.authenticate(self._request())

        profile.refresh_from_db()
        self.assertEqual(authenticated_user, user)
        self.assertEqual(profile.auth_subject, "auth-subject-1")
        self.assertEqual(profile.full_name, "ISMP Name")
        self.assertEqual(profile.role, "Campus Action Officer")
        self.assertEqual(profile.campus, campus)
        self.assertEqual(profile.department, department)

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
    def test_current_user_uses_demo_account_when_auth_is_not_enforced(self):
        user = current_user(self._request())

        self.assertEqual(user.username, DEMO_USERNAME)

    @override_settings(ISMP_AUTH_ENFORCED=True)
    def test_current_user_rejects_anonymous_user_without_demo_fallback(self):
        with self.assertRaises(exceptions.NotAuthenticated):
            current_user(self._request())

        self.assertFalse(
            get_user_model().objects.filter(username=DEMO_USERNAME).exists()
        )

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

        self.assertEqual(response.status_code, 401)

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