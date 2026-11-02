from unittest.mock import MagicMock, patch

from django.urls import reverse
from rest_framework.test import APITestCase

GOOD = {
    "code": "abc",
    "code_verifier": "verifier",
    "redirect_uri": "http://localhost:5174/callback",
}
ENV = {
    "INCIDENT_CLIENT_ID": "client-id",
    "INCIDENT_CLIENT_SECRET": "client-secret",
    "SSO_REDIRECT_URIS": "http://localhost:5174/callback",
}


def _upstream(status_code=200, body=None):
    response = MagicMock()
    response.status_code = status_code
    response.json.return_value = body or {}
    return response


@patch.dict("os.environ", ENV)
class SsoTokenExchangeTests(APITestCase):
    def setUp(self):
        self.url = reverse("sso-token-exchange")

    @patch("ismp.sso_exchange.requests.post")
    def test_valid_code_returns_only_the_token(self, mock_post):
        mock_post.return_value = _upstream(
            200, {"access_token": "tok", "expires_in": 3600, "id_token": "x"}
        )
        response = self.client.post(self.url, GOOD, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(), {"access_token": "tok", "expires_in": 3600}
        )
        sent = mock_post.call_args.kwargs["data"]
        self.assertEqual(sent["client_secret"], "client-secret")
        self.assertEqual(sent["code_verifier"], "verifier")

    def test_missing_fields_are_rejected(self):
        response = self.client.post(self.url, {"code": "abc"}, format="json")
        self.assertEqual(response.status_code, 400)

    @patch("ismp.sso_exchange.requests.post")
    def test_unknown_redirect_uri_is_rejected(self, mock_post):
        bad = {**GOOD, "redirect_uri": "https://evil.example/callback"}
        response = self.client.post(self.url, bad, format="json")
        self.assertEqual(response.status_code, 400)
        mock_post.assert_not_called()

    @patch("ismp.sso_exchange.requests.post")
    def test_refused_code_gives_400(self, mock_post):
        mock_post.return_value = _upstream(400, {"error": "invalid_grant"})
        response = self.client.post(self.url, GOOD, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("client-secret", response.content.decode())

    @patch.dict("os.environ", {"INCIDENT_CLIENT_SECRET": ""})
    @patch("ismp.sso_exchange.requests.post")
    def test_missing_secret_gives_503(self, mock_post):
        response = self.client.post(self.url, GOOD, format="json")
        self.assertEqual(response.status_code, 503)
        mock_post.assert_not_called()
