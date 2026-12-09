"""Sessions kept on the server: no token ever reaches the browser."""

from datetime import timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import requests
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework import exceptions
from rest_framework.test import APIClient, APIRequestFactory, APITestCase

from ismp import bff
from ismp.models import SsoSession, UserProfile
from ismp.oidc_auth import ISMP_SYSTEM_NAME, enforce_csrf

# A throw-away key for the tests only; a real one lives in the environment.
TOKEN_KEY = Fernet.generate_key().decode()

ENV = {
    "INCIDENT_CLIENT_ID": "client-id",
    "INCIDENT_CLIENT_SECRET": "client-secret",
    "SSO_REDIRECT_URIS": "http://localhost:5173/callback",
}
COOKIE = "ismp_session"
EMAIL = "officer@greenhillacademy.ac.ug"


def _response(status_code=200, body=None):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = body or {}
    return response


def _claims(**overrides):
    claims = {
        "sub": "auth-subject-1",
        "email": EMAIL,
        "name": "Officer One",
        "authorized_systems": [ISMP_SYSTEM_NAME],
    }
    claims.update(overrides)
    return claims


def _tokens(**overrides):
    tokens = {
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "id_token": "id-1",
        "expires_in": 7200,
    }
    tokens.update(overrides)
    return tokens


def _user(email=EMAIL):
    user, _created = get_user_model().objects.get_or_create(
        username=email, defaults={"email": email}
    )
    UserProfile.objects.get_or_create(
        user=user, defaults={"full_name": "Officer One", "role": "Staff"}
    )
    return user


@override_settings(
    ISMP_AUTH_ENFORCED=True,
    ISMP_BFF_SESSIONS=True,
    TOKEN_ENCRYPTION_KEY=TOKEN_KEY,
    ISMP_SESSION_COOKIE_SECURE=True,
)
@patch.dict("os.environ", ENV)
class SessionExchangeTests(APITestCase):
    """The code-for-token swap keeps the tokens and returns a cookie."""

    def setUp(self):
        self.url = reverse("sso-token-exchange")
        self.body = {
            "code": "abc",
            "code_verifier": "verifier",
            "redirect_uri": "http://localhost:5173/callback",
        }

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_tokens_stay_on_the_server(self, mock_post, mock_get):
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(200, _claims())

        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["signed_in"])
        self.assertEqual(payload["user"]["email"], EMAIL)
        self.assertNotIn("access_token", response.content.decode())
        self.assertNotIn("refresh_token", response.content.decode())

        session = SsoSession.objects.get()
        self.assertEqual(bff.decrypt_token(session.access_token), "access-1")
        self.assertEqual(bff.decrypt_token(session.refresh_token), "refresh-1")
        self.assertEqual(bff.decrypt_token(session.id_token), "id-1")
        self.assertNotIn("access-1", session.access_token)
        self.assertNotEqual(session.session_hash, response.cookies[COOKIE].value)

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_the_exchange_takes_the_role_from_the_claims(
        self, mock_post, mock_get
    ):
        """Signing in through the browser stores the job Auth granted."""
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(
            200, _claims(roles=["ismp.staff", "ismp.department_head"])
        )

        self.client.post(self.url, self.body, format="json")

        self.assertEqual(
            UserProfile.objects.get(user__email=EMAIL).role, "Department Head"
        )

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_a_second_sign_in_drops_a_role_auth_no_longer_sends(
        self, mock_post, mock_get
    ):
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(
            200, _claims(roles=["ismp.administrator"])
        )
        self.client.post(self.url, self.body, format="json")
        self.assertEqual(
            UserProfile.objects.get(user__email=EMAIL).role, "Administrator"
        )

        mock_get.return_value = _response(200, _claims())
        self.client.post(self.url, self.body, format="json")

        self.assertEqual(UserProfile.objects.get(user__email=EMAIL).role, "Staff")

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_the_exchange_reports_the_systems_the_account_may_open(
        self, mock_post, mock_get
    ):
        """The switcher draws its tiles from the claims sign-in already reads."""
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(
            200, _claims(authorized_systems=["ISMP", "EID"])
        )

        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(
            response.json()["user"]["authorized_systems"], ["ISMP", "EID"]
        )

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_the_exchange_stores_the_systems_on_the_session(
        self, mock_post, mock_get
    ):
        """Stored with the tokens, so no later page has to ask Auth again."""
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(
            200, _claims(authorized_systems=["ISMP", "PMS", "EID"])
        )

        self.client.post(self.url, self.body, format="json")

        self.assertEqual(
            SsoSession.objects.get().authorized_systems,
            ["ISMP", "PMS", "EID"],
        )

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_only_clean_names_are_stored(self, mock_post, mock_get):
        """A malformed claim must not put a non-name in the switcher's list."""
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(
            200,
            _claims(authorized_systems=[1, None, True, "  ", " ISMP ", "PMS"]),
        )

        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(
            response.json()["user"]["authorized_systems"], ["ISMP", "PMS"]
        )
        self.assertEqual(
            SsoSession.objects.get().authorized_systems, ["ISMP", "PMS"]
        )

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_the_cookie_is_not_readable_by_scripts(self, mock_post, mock_get):
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(200, _claims())

        response = self.client.post(self.url, self.body, format="json")

        cookie = response.cookies[COOKIE]
        self.assertTrue(cookie["httponly"])
        self.assertTrue(cookie["secure"])
        self.assertEqual(cookie["samesite"], "Lax")
        self.assertEqual(cookie["path"], "/")

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_an_account_without_ismp_is_refused_and_stored_nowhere(
        self, mock_post, mock_get
    ):
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(
            200, _claims(authorized_systems=["EID"])
        )

        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(response.status_code, 403)
        self.assertNotIn(COOKIE, response.cookies)
        self.assertEqual(SsoSession.objects.count(), 0)

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_a_foreign_address_is_refused(self, mock_post, mock_get):
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(200, _claims(email="x@gmail.com"))

        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(SsoSession.objects.count(), 0)

    @patch("ismp.sso_exchange.requests.get")
    @patch("ismp.sso_exchange.requests.post")
    def test_unconfirmed_identity_stores_nothing(self, mock_post, mock_get):
        mock_post.return_value = _response(200, _tokens())
        mock_get.return_value = _response(401)

        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(response.status_code, 502)
        self.assertEqual(SsoSession.objects.count(), 0)

    @override_settings(TOKEN_ENCRYPTION_KEY="")
    @patch("ismp.sso_exchange.requests.post")
    def test_a_missing_key_stops_the_exchange(self, mock_post):
        response = self.client.post(self.url, self.body, format="json")

        self.assertEqual(response.status_code, 503)
        mock_post.assert_not_called()


@override_settings(
    ISMP_AUTH_ENFORCED=False,
    ISMP_BFF_SESSIONS=False,
    TOKEN_ENCRYPTION_KEY=TOKEN_KEY,
)
@patch.dict("os.environ", ENV)
class LegacyExchangeTests(APITestCase):
    """With the switch off, ISMP behaves exactly as it did before."""

    @patch("ismp.sso_exchange.requests.post")
    def test_the_token_is_returned_as_before(self, mock_post):
        mock_post.return_value = _response(
            200, {"access_token": "tok", "expires_in": 3600}
        )

        response = self.client.post(
            reverse("sso-token-exchange"),
            {
                "code": "abc",
                "code_verifier": "verifier",
                "redirect_uri": "http://localhost:5173/callback",
            },
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"access_token": "tok", "expires_in": 3600}
        )
        self.assertEqual(SsoSession.objects.count(), 0)

    @override_settings(ISMP_BFF_SESSIONS=True)
    @patch("ismp.sso_exchange.requests.post")
    def test_the_session_switch_alone_changes_nothing(self, mock_post):
        """ISMP_AUTH_ENFORCED is the master switch: both are needed."""
        mock_post.return_value = _response(
            200, {"access_token": "tok", "expires_in": 3600}
        )

        response = self.client.post(reverse("sso-token-exchange"), {
            "code": "abc",
            "code_verifier": "verifier",
            "redirect_uri": "http://localhost:5173/callback",
        }, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"access_token": "tok", "expires_in": 3600}
        )
        self.assertEqual(SsoSession.objects.count(), 0)


@override_settings(
    ISMP_AUTH_ENFORCED=True,
    ISMP_BFF_SESSIONS=True,
    TOKEN_ENCRYPTION_KEY=TOKEN_KEY,
    ISMP_SESSION_COOKIE_SECURE=True,
)
class SessionEndpointTests(APITestCase):
    def setUp(self):
        self.url = reverse("sso-session")
        self.user = _user()

    def _sign_in(self, systems=(), **token_overrides):
        raw_id, session = bff.start_session(
            self.user, _tokens(**token_overrides), systems
        )
        self.client.cookies[COOKIE] = raw_id
        return session

    def _older_sign_in(self):
        """A row from before the list was stored: the column is empty."""
        session = self._sign_in()
        SsoSession.objects.filter(pk=session.pk).update(
            authorized_systems=None
        )
        return session

    def test_it_says_who_is_signed_in(self):
        self._sign_in()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["signed_in"])
        self.assertEqual(payload["user"]["email"], EMAIL)
        self.assertEqual(payload["user"]["name"], "Officer One")
        self.assertEqual(payload["user"]["role"], "Staff")
        self.assertNotIn("access-1", response.content.decode())
        self.assertNotIn("refresh-1", response.content.decode())

    def test_without_a_cookie_nobody_is_signed_in(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["signed_in"])

    def test_it_reports_the_systems_the_account_may_open(self):
        self._sign_in(["ISMP", "PMS", "EID"])

        payload = self.client.get(self.url).json()

        self.assertEqual(
            payload["user"]["authorized_systems"], ["ISMP", "PMS", "EID"]
        )

    @patch("ismp.bff.requests.get")
    def test_an_older_session_is_filled_from_userinfo_once(self, mock_get):
        """A session made before the list was stored asks Auth once, then keeps
        the answer instead of asking on every page."""
        self._older_sign_in()
        mock_get.return_value = _response(
            200, _claims(authorized_systems=["ISMP", "PMS"])
        )

        first = self.client.get(self.url).json()
        second = self.client.get(self.url).json()

        self.assertEqual(first["user"]["authorized_systems"], ["ISMP", "PMS"])
        self.assertEqual(second["user"]["authorized_systems"], ["ISMP", "PMS"])
        mock_get.assert_called_once()
        self.assertEqual(
            mock_get.call_args.kwargs["headers"],
            {"Authorization": "Bearer access-1"},
        )
        self.assertEqual(
            SsoSession.objects.get().authorized_systems, ["ISMP", "PMS"]
        )

    @patch("ismp.bff.requests.get")
    def test_a_userinfo_refusal_reports_no_systems_without_an_error(
        self, mock_get
    ):
        self._older_sign_in()
        mock_get.return_value = _response(403)

        with self.assertLogs("ismp.bff", level="WARNING") as logs:
            first = self.client.get(self.url)
            second = self.client.get(self.url)

        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["signed_in"])
        self.assertEqual(first.json()["user"]["authorized_systems"], [])
        self.assertEqual(second.json()["user"]["authorized_systems"], [])
        self.assertEqual(len(logs.records), 1)
        self.assertNotIn("access-1", "\n".join(logs.output))
        mock_get.assert_called_once()

    @patch("ismp.bff.requests.get")
    def test_a_userinfo_that_cannot_be_reached_reports_no_systems(
        self, mock_get
    ):
        self._older_sign_in()
        mock_get.side_effect = requests.Timeout("unreachable")

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["authorized_systems"], [])

    def test_a_session_cookie_authenticates_staff_requests(self):
        self._sign_in()

        response = self.client.get("/api/v1/incidents/history/")

        self.assertNotIn(response.status_code, {401, 403})

    def test_anonymous_staff_requests_are_still_refused(self):
        response = APIClient().get("/api/v1/incidents/history/")

        self.assertIn(response.status_code, {401, 403})

    def test_a_forged_cookie_signs_nobody_in(self):
        self._sign_in()
        self.client.cookies[COOKIE] = "not-a-real-session"

        response = self.client.get(self.url)

        self.assertFalse(response.json()["signed_in"])

    @override_settings(ISMP_AUTH_ENFORCED=False)
    def test_the_session_is_inert_while_enforcement_is_off(self):
        """ISMP_AUTH_ENFORCED is the master switch, so a rolled-back server
        ignores any session row left over from before the rollback."""
        self._sign_in()

        self.assertFalse(self.client.get(self.url).json()["signed_in"])
        self.assertIn(
            self.client.get("/api/v1/incidents/history/").status_code,
            {401, 403},
        )


@override_settings(
    ISMP_AUTH_ENFORCED=True,
    ISMP_BFF_SESSIONS=True,
    TOKEN_ENCRYPTION_KEY=TOKEN_KEY,
    ISMP_SESSION_COOKIE_SECURE=True,
)
@patch.dict("os.environ", ENV)
class IdentityFromAuthTests(APITestCase):
    """The name and photo are Auth's, and are copied on every sign-in and read."""

    def setUp(self):
        self.url = reverse("sso-session")
        self.profile_url = "/api/v1/profile/"
        self.user = _user()

    def _sign_in(self, systems=("ISMP",), access_expires_in=7200, **overrides):
        raw_id, session = bff.start_session(
            self.user,
            _tokens(expires_in=access_expires_in, **overrides),
            systems,
        )
        self.client.cookies[COOKIE] = raw_id
        return session

    def _make_sync_due(self, session):
        """Age the last copy past the five-minute window."""
        SsoSession.objects.filter(pk=session.pk).update(
            profile_synced_at=timezone.now()
            - timedelta(seconds=bff.IDENTITY_SYNC_SECONDS + 1)
        )
        session.refresh_from_db()

    def _profile(self):
        return UserProfile.objects.get(user=self.user)

    @patch("ismp.bff.requests.get")
    def test_a_renewed_name_and_photo_replace_the_copied_ones(self, mock_get):
        session = self._sign_in()
        self._make_sync_due(session)
        mock_get.return_value = _response(
            200,
            _claims(
                name="Grace Nakato",
                given_name="Grace",
                family_name="Nakato",
                picture="https://auth.example.test/media/avatars/2.png?v=2",
                profile_version="2",
            ),
        )

        payload = self.client.get(self.url).json()

        self.assertEqual(payload["user"]["name"], "Grace Nakato")
        self.assertEqual(
            payload["user"]["picture"],
            "https://auth.example.test/media/avatars/2.png?v=2",
        )
        profile = self._profile()
        self.assertEqual(profile.full_name, "Grace Nakato")
        self.assertEqual(
            profile.avatar, "https://auth.example.test/media/avatars/2.png?v=2"
        )
        account = get_user_model().objects.get(pk=self.user.pk)
        self.assertEqual(account.first_name, "Grace")
        self.assertEqual(account.last_name, "Nakato")

    @patch("ismp.bff.requests.get")
    def test_a_removed_photo_leaves_no_stale_picture(self, mock_get):
        self._sign_in()
        UserProfile.objects.filter(user=self.user).update(
            avatar="https://auth.example.test/media/avatars/1.png?v=1"
        )
        session = SsoSession.objects.get()
        self._make_sync_due(session)
        mock_get.return_value = _response(
            200, _claims(profile_version="3")
        )

        payload = self.client.get(self.url).json()

        self.assertNotIn("picture", payload["user"])
        self.assertEqual(self._profile().avatar, "")

    @patch("ismp.bff.requests.get")
    def test_auth_is_asked_once_per_window_not_once_per_request(self, mock_get):
        self._sign_in()
        mock_get.return_value = _response(200, _claims())

        self.client.get(self.url)
        self.client.get(self.url)
        self.client.get(self.profile_url)

        mock_get.assert_not_called()

    @patch("ismp.bff.requests.get")
    def test_the_profile_read_asks_auth_after_the_window(self, mock_get):
        session = self._sign_in()
        self._make_sync_due(session)
        mock_get.return_value = _response(
            200, _claims(name="Grace Nakato", profile_version="2")
        )

        response = self.client.get(self.profile_url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["full_name"], "Grace Nakato")
        self.assertEqual(
            mock_get.call_args.kwargs["headers"],
            {"Authorization": "Bearer access-1"},
        )

    @patch("ismp.bff.requests.get")
    def test_a_failed_call_is_not_retried_on_every_request(self, mock_get):
        """A broken Auth must not make every page wait on it."""
        session = self._sign_in()
        self._make_sync_due(session)
        mock_get.side_effect = requests.Timeout("unreachable")

        first = self.client.get(self.url)
        self.client.get(self.url)

        self.assertTrue(first.json()["signed_in"])
        mock_get.assert_called_once()
        self.assertEqual(self._profile().full_name, "Officer One")

    @patch("ismp.bff.requests.get")
    def test_a_photo_link_that_is_not_http_is_ignored(self, mock_get):
        session = self._sign_in()
        self._make_sync_due(session)
        mock_get.return_value = _response(
            200, _claims(picture="javascript:alert(1)", profile_version="2")
        )

        self.client.get(self.url)

        self.assertEqual(self._profile().avatar, "")

    @patch("ismp.bff.requests.get")
    @patch("ismp.bff.requests.post")
    def test_renewal_copies_the_current_name_and_photo(
        self, mock_post, mock_get
    ):
        """The refresh grant is one of the moments the copy is refreshed."""
        session = self._sign_in(access_expires_in=10)
        # No ageing: a renewal looks even inside the five-minute window.
        mock_post.return_value = _response(
            200, {"access_token": "access-2", "expires_in": 7200}
        )
        mock_get.return_value = _response(
            200,
            _claims(
                name="Grace Nakato",
                picture="https://auth.example.test/media/avatars/2.png?v=2",
                profile_version="2",
            ),
        )

        self.assertTrue(bff.renew_session(session))

        profile = self._profile()
        self.assertEqual(profile.full_name, "Grace Nakato")
        self.assertEqual(
            profile.avatar, "https://auth.example.test/media/avatars/2.png?v=2"
        )
        self.assertIsNotNone(SsoSession.objects.get().profile_synced_at)

    @patch("ismp.bff.requests.get")
    @patch("ismp.bff.requests.post")
    def test_renewal_copies_the_role_and_a_removed_role_drops_to_staff(
        self, mock_post, mock_get
    ):
        """A renewal looks at the role too, not only at the name and photo."""
        session = self._sign_in(access_expires_in=10)
        mock_post.return_value = _response(
            200, {"access_token": "access-2", "expires_in": 7200}
        )
        mock_get.side_effect = [
            _response(200, _claims(roles=["ismp.staff", "ismp.administrator"])),
            _response(200, _claims(roles=[])),
        ]

        self.assertTrue(bff.renew_session(session))
        self.assertEqual(self._profile().role, "Administrator")

        # The next renewal finds the role gone from Auth.
        SsoSession.objects.filter(pk=session.pk).update(
            access_expires_at=timezone.now() + timedelta(seconds=10)
        )
        session.refresh_from_db()
        self.assertTrue(bff.renew_session(session))

        self.assertEqual(self._profile().role, "Staff")


@override_settings(
    ISMP_AUTH_ENFORCED=True,
    ISMP_BFF_SESSIONS=True,
    TOKEN_ENCRYPTION_KEY=TOKEN_KEY,
    ISMP_SESSION_COOKIE_SECURE=True,
)
@patch.dict("os.environ", ENV)
class RenewalTests(APITestCase):
    def setUp(self):
        self.url = reverse("sso-session")
        self.user = _user()

    def _sign_in(self, access_expires_in=7200):
        raw_id, session = bff.start_session(
            self.user, _tokens(expires_in=access_expires_in)
        )
        self.client.cookies[COOKIE] = raw_id
        return session

    def _expire_access_token(self, session, seconds=10):
        SsoSession.objects.filter(pk=session.pk).update(
            access_expires_at=timezone.now() + timedelta(seconds=seconds)
        )

    @patch("ismp.bff.requests.post")
    def test_the_access_token_is_renewed_quietly_before_it_expires(
        self, mock_post
    ):
        session = self._sign_in()
        self._expire_access_token(session)
        mock_post.return_value = _response(
            200,
            {
                "access_token": "access-2",
                "refresh_token": "refresh-2",
                "expires_in": 7200,
            },
        )

        response = self.client.get(self.url)

        self.assertTrue(response.json()["signed_in"])
        sent = mock_post.call_args.kwargs["data"]
        self.assertEqual(sent["grant_type"], "refresh_token")
        self.assertEqual(sent["refresh_token"], "refresh-1")
        self.assertEqual(sent["client_secret"], "client-secret")

        session.refresh_from_db()
        self.assertEqual(bff.decrypt_token(session.access_token), "access-2")
        # Auth rotates the refresh token, so the newest one is kept.
        self.assertEqual(bff.decrypt_token(session.refresh_token), "refresh-2")
        self.assertGreater(session.access_expires_at, timezone.now())

    @patch("ismp.bff.requests.post")
    def test_a_fresh_token_is_not_renewed(self, mock_post):
        self._sign_in()

        response = self.client.get(self.url)

        self.assertTrue(response.json()["signed_in"])
        mock_post.assert_not_called()

    @patch("ismp.bff.requests.post")
    def test_a_refused_renewal_ends_the_session(self, mock_post):
        session = self._sign_in()
        self._expire_access_token(session)
        mock_post.return_value = _response(400, {"error": "invalid_grant"})

        response = self.client.get(self.url)

        self.assertFalse(response.json()["signed_in"])
        session.refresh_from_db()
        self.assertIsNotNone(session.revoked_at)
        self.assertEqual(session.revocation_reason, "renewal-refused")
        self.assertEqual(session.access_token, "")
        self.assertEqual(session.refresh_token, "")

    @patch("ismp.bff.requests.post")
    def test_a_network_failure_keeps_the_session(self, mock_post):
        session = self._sign_in()
        self._expire_access_token(session)
        mock_post.side_effect = requests.RequestException("offline")

        response = self.client.get(self.url)

        self.assertTrue(response.json()["signed_in"])
        session.refresh_from_db()
        self.assertIsNone(session.revoked_at)

    @patch("ismp.bff.requests.post")
    def test_an_unopenable_token_ends_the_session(self, mock_post):
        session = self._sign_in()
        self._expire_access_token(session)
        SsoSession.objects.filter(pk=session.pk).update(
            refresh_token=Fernet(Fernet.generate_key()).encrypt(b"x").decode()
        )

        response = self.client.get(self.url)

        self.assertFalse(response.json()["signed_in"])
        session.refresh_from_db()
        self.assertEqual(session.revocation_reason, "undecryptable")
        mock_post.assert_not_called()

    def test_an_idle_session_ends(self):
        session = self._sign_in()
        SsoSession.objects.filter(pk=session.pk).update(
            last_seen_at=timezone.now() - timedelta(hours=3)
        )

        response = self.client.get(self.url)

        self.assertFalse(response.json()["signed_in"])
        session.refresh_from_db()
        self.assertEqual(session.revocation_reason, "idle")

    def test_a_session_ends_at_its_maximum_age(self):
        session = self._sign_in()
        SsoSession.objects.filter(pk=session.pk).update(
            expires_at=timezone.now() - timedelta(seconds=1)
        )

        response = self.client.get(self.url)

        self.assertFalse(response.json()["signed_in"])
        self.assertEqual(response.cookies[COOKIE].value, "")

    def test_an_inactive_account_ends_the_session(self):
        session = self._sign_in()
        get_user_model().objects.filter(pk=self.user.pk).update(is_active=False)

        response = self.client.get(self.url)

        self.assertFalse(response.json()["signed_in"])
        session.refresh_from_db()
        self.assertEqual(session.revocation_reason, "inactive")


@override_settings(
    ISMP_AUTH_ENFORCED=True,
    ISMP_BFF_SESSIONS=True,
    TOKEN_ENCRYPTION_KEY=TOKEN_KEY,
    ISMP_SESSION_COOKIE_SECURE=True,
    SSO_POST_LOGOUT_REDIRECT_URI="https://ismp.test/login",
)
@patch.dict("os.environ", ENV)
class LogoutTests(APITestCase):
    def setUp(self):
        self.url = reverse("sso-logout")
        self.user = _user()
        self.client = APIClient(enforce_csrf_checks=True)

    def _sign_in(self, **token_overrides):
        raw_id, session = bff.start_session(
            self.user, _tokens(**token_overrides)
        )
        self.client.cookies[COOKIE] = raw_id
        return raw_id, session

    def _csrf(self):
        # The session endpoint plants the CSRF cookie the page echoes back.
        self.client.get(reverse("sso-session"))
        return self.client.cookies["csrftoken"].value

    def _logout_query(self, response):
        parsed = urlparse(response.json()["logout_url"])
        self.assertEqual(parsed.path, "/o/logout/")
        return {key: values[0] for key, values in parse_qs(parsed.query).items()}

    @patch("ismp.bff.requests.post")
    def test_logout_revokes_both_tokens_at_auth(self, mock_post):
        _raw_id, session = self._sign_in()
        token = self._csrf()

        response = self.client.post(self.url, HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["signed_in"])
        self.assertIn("/o/logout/", body["logout_url"])
        self.assertIn("client_id=client-id", body["logout_url"])
        self.assertNotIn("access-1", body["logout_url"])
        self.assertNotIn("refresh-1", body["logout_url"])

        sent = [call.kwargs["data"] for call in mock_post.call_args_list]
        self.assertEqual(len(sent), 2)
        self.assertEqual(
            {(item["token"], item["token_type_hint"]) for item in sent},
            {("refresh-1", "refresh_token"), ("access-1", "access_token")},
        )
        self.assertEqual(
            {item["client_secret"] for item in sent}, {"client-secret"}
        )

        session.refresh_from_db()
        self.assertEqual(session.revocation_reason, "logout")
        self.assertEqual(session.refresh_token, "")
        self.assertEqual(session.access_token, "")
        self.assertEqual(session.id_token, "")

    @patch("ismp.bff.requests.post")
    def test_the_sign_out_address_is_rp_initiated_logout(self, mock_post):
        self._sign_in()
        token = self._csrf()

        response = self.client.post(self.url, HTTP_X_CSRFTOKEN=token)

        query = self._logout_query(response)
        self.assertEqual(query["id_token_hint"], "id-1")
        self.assertEqual(query["client_id"], "client-id")
        self.assertEqual(
            query["post_logout_redirect_uri"], "https://ismp.test/login"
        )
        self.assertTrue(query["state"])
        # Nothing but the ID token may name a credential.
        self.assertNotIn("access-1", response.json()["logout_url"])
        self.assertNotIn("refresh-1", response.json()["logout_url"])

    @patch("ismp.bff.requests.post")
    def test_the_address_works_without_an_id_token(self, mock_post):
        # An older session, or one Auth answered without an ID token.
        _raw_id, session = self._sign_in(id_token="")
        token = self._csrf()

        response = self.client.post(self.url, HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 200)
        query = self._logout_query(response)
        self.assertNotIn("id_token_hint", query)
        self.assertEqual(query["client_id"], "client-id")
        self.assertEqual(
            query["post_logout_redirect_uri"], "https://ismp.test/login"
        )
        self.assertTrue(query["state"])

        session.refresh_from_db()
        self.assertEqual(session.revocation_reason, "logout")
        self.assertIsNotNone(session.revoked_at)

    @patch("ismp.bff.requests.post")
    def test_the_address_works_when_the_hint_cannot_be_opened(self, mock_post):
        # A key change leaves the stored ID token undecryptable.
        _raw_id, session = self._sign_in()
        SsoSession.objects.filter(pk=session.pk).update(
            id_token=Fernet(Fernet.generate_key()).encrypt(b"id-1").decode()
        )
        token = self._csrf()

        with self.assertLogs("ismp.bff", level="WARNING") as logs:
            response = self.client.post(self.url, HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("id_token_hint", self._logout_query(response))
        self.assertEqual(
            self._logout_query(response)["client_id"], "client-id"
        )
        self.assertIn("id_token_hint", " ".join(logs.output))
        session.refresh_from_db()
        self.assertEqual(session.revocation_reason, "logout")

    @patch("ismp.bff.logger")
    @patch("ismp.bff.requests.post")
    def test_the_id_token_is_never_logged(self, mock_post, mock_logger):
        _raw_id, session = self._sign_in()
        token = self._csrf()

        self.client.post(self.url, HTTP_X_CSRFTOKEN=token)

        logged = repr(mock_logger.mock_calls) + repr(session.id_token)
        self.assertNotIn("id-1", logged)
        self.assertEqual(mock_logger.mock_calls, [])


    def test_logout_clears_the_cookie(self):
        self._sign_in()
        token = self._csrf()

        response = self.client.post(self.url, HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.cookies[COOKIE].value, "")
        self.assertEqual(response.cookies[COOKIE]["max-age"], 0)

    def test_logout_without_the_csrf_token_is_refused(self):
        _raw_id, session = self._sign_in()

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 403)
        session.refresh_from_db()
        self.assertIsNone(session.revoked_at)

    def test_logout_without_a_session_is_harmless(self):
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["signed_in"])


@override_settings(TOKEN_ENCRYPTION_KEY=TOKEN_KEY)
class CsrfTests(APITestCase):
    def test_a_write_without_the_csrf_token_is_refused(self):
        # RequestFactory, not APIRequestFactory: the latter turns CSRF off.
        with self.assertRaises(exceptions.PermissionDenied):
            enforce_csrf(RequestFactory().post("/api/v1/incidents/submit/"))

    def test_a_put_without_the_csrf_token_is_refused(self):
        with self.assertRaises(exceptions.PermissionDenied):
            enforce_csrf(RequestFactory().put("/api/v1/incidents/history/1/"))

    def test_a_delete_without_the_csrf_token_is_refused(self):
        with self.assertRaises(exceptions.PermissionDenied):
            enforce_csrf(RequestFactory().delete("/api/v1/incidents/history/1/"))

    def test_a_read_needs_no_csrf_token(self):
        # No exception: reads never need the token.
        enforce_csrf(RequestFactory().get("/api/v1/incidents/history/"))


@override_settings(TOKEN_ENCRYPTION_KEY=TOKEN_KEY)
class CookieHelpersTests(APITestCase):
    def test_an_unknown_cookie_loads_no_session(self):
        self.assertIsNone(bff.load_session(""))

    def test_a_missing_key_never_leaks_tokens(self):
        with override_settings(TOKEN_ENCRYPTION_KEY=""):
            with self.assertRaises(bff.TokenStoreUnavailable):
                bff.encrypt_token("secret-value")
            self.assertIsNone(bff.load_session("anything"))

    def test_the_logout_address_without_a_session_carries_no_hint(self):
        with patch.dict("os.environ", ENV):
            url = bff.logout_url()

        self.assertTrue(url.startswith(bff.AUTH_ISSUER + "/logout/?"))
        self.assertIn("client_id=client-id", url)
        self.assertNotIn("id_token_hint", url)
        self.assertNotIn("token=", url)
        self.assertIn("state=", url)


class DjangoLoginLogoutTests(APITestCase):
    """Signing out also ends a plain Django login (local development)."""

    def setUp(self):
        self.user = _user()
        self.url = reverse("sso-logout")

    def test_logout_ends_a_django_login(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get("/api/v1/profile/").status_code, 200)

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["signed_in"])
        # Nobody is signed in any more, so the profile is refused again.
        self.assertIn(
            self.client.get("/api/v1/profile/").status_code, (401, 403)
        )

    def test_logout_works_when_nobody_was_signed_in(self):
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["signed_in"])
