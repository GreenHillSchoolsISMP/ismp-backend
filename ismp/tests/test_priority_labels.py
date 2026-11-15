from django.test import SimpleTestCase

from ismp.priority_labels import priority_display


class PriorityLabelTests(SimpleTestCase):
    def test_each_priority_is_shown_with_its_name(self):
        self.assertEqual(priority_display("P1"), "P1 · Critical")
        self.assertEqual(priority_display("P2"), "P2 · High")
        self.assertEqual(priority_display("P3"), "P3 · Medium")
        self.assertEqual(priority_display("P4"), "P4 · Low")

    def test_an_unknown_code_is_shown_as_it_is(self):
        self.assertEqual(priority_display("P9"), "P9")

    def test_a_missing_priority_says_so(self):
        self.assertEqual(priority_display(""), "No priority")
        self.assertEqual(priority_display(None), "No priority")