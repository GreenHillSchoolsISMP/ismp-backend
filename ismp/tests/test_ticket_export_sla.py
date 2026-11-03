from django.test import SimpleTestCase

from ismp.ticket_export import _safe_text, export_table


class SafeTextTests(SimpleTestCase):
    def test_negative_and_decimal_numbers_are_left_alone(self):
        self.assertEqual(_safe_text("-60"), "-60")
        self.assertEqual(_safe_text("137.5"), "137.5")

    def test_formulas_are_still_protected(self):
        for text in ("=1+1", "+cmd", "-cmd", "@SUM(A1)", "-", "-1+2"):
            self.assertEqual(_safe_text(text), "'" + text, text)


class ExportSlaColumnsTests(SimpleTestCase):
    def test_sla_columns_are_exported_as_numbers_and_words(self):
        row = {
            "ticket_number": "INC-1",
            "sla_target_minutes": 240,
            "sla_remaining_minutes": -90,
            "sla_percent_elapsed": 137.5,
            "sla_clock": "running",
        }

        header, body = export_table([row])
        cells = dict(zip(header, body[0]))

        self.assertEqual(cells["SLA target (min)"], "240")
        self.assertEqual(cells["SLA remaining (min)"], "-90")
        self.assertEqual(cells["SLA % elapsed"], "137.5")
        self.assertEqual(cells["SLA clock"], "running")

    def test_a_ticket_without_a_clock_has_empty_cells(self):
        header, body = export_table([{"ticket_number": "INC-2"}])
        cells = dict(zip(header, body[0]))

        self.assertEqual(cells["SLA remaining (min)"], "")