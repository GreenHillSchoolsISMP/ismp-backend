"""The API's answers must not be replayed from a cache after a sign-out.

The back arrow restores a page from memory, not from the server. If the last
staff answer is still cached, a signed-out browser can still paint the old
screen, so every API answer that is not explicitly public is marked ``no-store``
by ``ismp.middleware.NoStoreApiResponses``. These tests hold that line, and hold
the exceptions: an answer that sets its own cache header keeps it, and nothing
outside ``/api/`` is touched.
"""

from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from ismp.middleware import NoStoreApiResponses
from ismp.tests.signed_in import signed_in_client

NO_STORE = "no-store"


def _run(path, response):
    """Send one request through the middleware, returning what it answered."""

    request = RequestFactory().get(path)
    return NoStoreApiResponses(lambda _request: response)(request)


class NoStoreMiddlewareTests(TestCase):
    def test_an_api_answer_without_a_header_becomes_uncacheable(self):
        response = _run("/api/v1/departments/", HttpResponse("[]"))

        self.assertIn(NO_STORE, response["Cache-Control"])
        self.assertEqual(response["Pragma"], "no-cache")
        self.assertEqual(response["Expires"], "0")
        self.assertIn("Cookie", response["Vary"])

    def test_an_answer_that_already_says_what_it_wants_keeps_it(self):
        """The public catalogue stays cacheable for a day."""
        response = HttpResponse("[]")
        response["Cache-Control"] = "public, max-age=86400"

        response = _run("/api/v1/departments/", response)

        self.assertEqual(response["Cache-Control"], "public, max-age=86400")
        self.assertFalse(response.has_header("Pragma"))

    def test_a_page_outside_the_api_is_left_alone(self):
        response = _run("/admin/", HttpResponse("ok"))

        self.assertFalse(response.has_header("Cache-Control"))


class StaffAnswerCacheHeaderTests(TestCase):
    """The same guarantee, through the real request stack."""

    def setUp(self):
        self.client = signed_in_client()

    def test_a_staff_answer_is_uncacheable(self):
        response = self.client.get(reverse("incident-history"))

        self.assertEqual(response.status_code, 200)
        self.assertIn(NO_STORE, response["Cache-Control"])
        self.assertIn("Cookie", response["Vary"])

    def test_the_session_answer_is_uncacheable(self):
        response = self.client.get(reverse("sso-session"))

        self.assertEqual(response.status_code, 200)
        self.assertIn(NO_STORE, response["Cache-Control"])
