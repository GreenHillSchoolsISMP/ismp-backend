from django.test import TestCase, override_settings
from rest_framework.test import APIClient

URL = "/api/v1/operations/executive-report/"


@override_settings(EID_API_TOKENS=["test-token"])
class EidExecutiveReportTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_needs_token(self):
        self.assertEqual(self.client.get(URL).status_code, 401)

    def test_wrong_token_refused(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer wrong")
        self.assertEqual(self.client.get(URL).status_code, 401)

    def test_returns_whole_school_report(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer test-token")
        response = self.client.get(URL)
        self.assertEqual(response.status_code, 200)
        for key in ("report", "period", "campuses", "totals", "comparison"):
            self.assertIn(key, response.json())

    def test_bad_date_is_400(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer test-token")
        self.assertEqual(self.client.get(URL, {"from": "not-a-date"}).status_code, 400)

    def test_read_only(self):
        self.client.credentials(HTTP_AUTHORIZATION="Bearer test-token")
        self.assertEqual(self.client.post(URL, {}).status_code, 405)
