"""Tests for the ticket export (Sprint 4, step 3)."""

import csv
import io
from unittest import mock, skipUnless

from django.urls import reverse

from ismp import ticket_export
from ismp.tests.test_ticket_search import SearchTestBase, search

try:
    import openpyxl
except ImportError:  # pragma: no cover
    openpyxl = None


def export():
    return reverse("ticket-export")


def read_csv(response):
    text = response.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


class ExportTests(SearchTestBase):
    def setUp(self):
        self.mine = self.incident(title="Projector flickers")
        self.mine_req = self.service(title="Projector loan")
        self.north = self.incident(campus=self.north, title="North projector")
        self.estates_inc = self.incident(department=self.estates, title="Door")

    def numbers_in(self, response):
        rows = read_csv(response)
        return [row[0] for row in rows[1:]]

    def test_anonymous_and_non_queue_roles_are_refused(self):
        for user in (None, self.student):
            self.assertEqual(self.login(user).get(export()).status_code, 403)

    def test_csv_download_headers(self):
        response = self.login(self.officer).get(export())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/csv"))
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn(".csv", response["Content-Disposition"])
        header = read_csv(response)[0]
        self.assertEqual(header, [title for title, _ in ticket_export.COLUMNS])

    def test_export_is_confined_to_the_users_scope(self):
        found = self.numbers_in(self.login(self.officer).get(export()))
        self.assertCountEqual(
            found, [self.mine.ticket_number, self.mine_req.ticketNumber]
        )

    def test_filters_cannot_widen_the_scope(self):
        client = self.login(self.officer)
        response = client.get(export() + f"?campus={self.north.pk}")
        self.assertEqual(self.numbers_in(response), [])

    def test_export_matches_the_search_screen_for_the_same_query(self):
        client = self.login(self.head)
        for query in ("", "?q=projector", "?kind=service", "?ordering=-created_at"):
            screen = [
                row["ticket_number"]
                for row in client.get(search() + query + ("&" if query else "?") + "page_size=100").json()["results"]
            ]
            self.assertEqual(self.numbers_in(client.get(export() + query)), screen, query)

    def test_paging_parameters_are_ignored(self):
        response = self.login(self.admin).get(export() + "?page=9&page_size=1")
        self.assertEqual(len(self.numbers_in(response)), 4)

    def test_every_column_maps_to_a_search_row_key(self):
        rows = self.login(self.admin).get(search()).json()["results"]
        keys = set().union(*(row.keys() for row in rows))
        missing = [
            title for title, candidates in ticket_export.COLUMNS
            if not keys.intersection(candidates)
        ]
        self.assertEqual(missing, [], f"fix COLUMNS keys; row keys are {sorted(keys)}")

    def test_formula_text_is_exported_as_text(self):
        self.incident(title='=HYPERLINK("http://evil.test","click")')
        response = self.login(self.officer).get(export() + "?q=HYPERLINK")
        cells = [cell for row in read_csv(response)[1:] for cell in row]
        self.assertFalse(any(cell.startswith("=") for cell in cells))

    def test_unknown_format_is_rejected(self):
        response = self.login(self.officer).get(export() + "?export_format=pdf")
        self.assertEqual(response.status_code, 400)
        self.assertIn("export_format", response.json())

    def test_invalid_filters_are_rejected_like_search(self):
        response = self.login(self.officer).get(export() + "?sla_state=late")
        self.assertEqual(response.status_code, 400)

    def test_too_many_tickets_is_refused_not_truncated(self):
        with mock.patch.object(ticket_export, "MAX_EXPORT_ROWS", 1):
            response = self.login(self.admin).get(export())
        self.assertEqual(response.status_code, 400)

    @skipUnless(openpyxl, "openpyxl is not installed")
    def test_xlsx_download_has_the_same_rows(self):
        client = self.login(self.officer)
        response = client.get(export() + "?export_format=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertIn(".xlsx", response["Content-Disposition"])
        sheet = openpyxl.load_workbook(io.BytesIO(response.content)).active
        rows = list(sheet.iter_rows(values_only=True))
        self.assertEqual(
            [r[0] for r in rows[1:]],
            self.numbers_in(client.get(export())),
        )