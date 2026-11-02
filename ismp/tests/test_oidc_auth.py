from unittest.mock import MagicMock, patch

from django.core.cache import cache
from django.test import TestCase
from rest_framework import exceptions
from rest_framework.test import APIRequestFactory

from ismp.oidc_auth import GreenHillTokenAuthentication


def _fake_userinfo(claims, status_code=200):
    """A stand-in for auth's /userinfo/ response."""
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = claims
    return response


class SystemAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.auth = GreenHillTokenAuthentication()
        self.factory = APIRequestFactory()

    def _request(self, token="abc123"):
        return self.factory.get(
            "/api/v1/anything/", HTTP_AUTHORIZATION=f"Bearer {token}"
        )

    @patch("ismp.oidc_auth.requests.get")
    def test_user_with_ismp_access_is_let_in(self, mock_get):
        mock_get.return_value = _fake_userinfo({
            "email": "allowed@greenhillacademy.ac.ug",
            "authorized_systems": ["Incident Service Management"],
        })
        user, _token = self.auth.authenticate(self._request())
        self.assertEqual(user.email, "allowed@greenhillacademy.ac.ug")

    @patch("ismp.oidc_auth.requests.get")
    def test_user_without_ismp_access_is_refused_and_not_created(self, mock_get):
        from django.contrib.auth import get_user_model

        mock_get.return_value = _fake_userinfo({
            "email": "blocked@greenhillacademy.ac.ug",
            "authorized_systems": ["EID"],
        })
        with self.assertRaises(exceptions.PermissionDenied):
            self.auth.authenticate(self._request(token="def456"))
        self.assertFalse(
            get_user_model()
            .objects.filter(username="blocked@greenhillacademy.ac.ug")
            .exists()
        )

    @patch("ismp.oidc_auth.requests.get")
    def test_missing_systems_claim_is_refused(self, mock_get):
        mock_get.return_value = _fake_userinfo(
            {"email": "nosystems@greenhillacademy.ac.ug"}
        )
        with self.assertRaises(exceptions.PermissionDenied):
            self.auth.authenticate(self._request(token="ghi789"))