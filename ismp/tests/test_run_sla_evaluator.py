from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

MODULE = "ismp.management.commands.run_sla_evaluator"


@patch(f"{MODULE}.close_old_connections")
@patch(f"{MODULE}.time.sleep")
@patch(f"{MODULE}.call_command")
class RunSlaEvaluatorTests(SimpleTestCase):
    def run_evaluator(self, *args):
        call_command(
            "run_sla_evaluator", *args, stdout=StringIO(), stderr=StringIO()
        )

    def test_runs_the_check_max_runs_times(self, check, sleep, _close):
        self.run_evaluator("--interval", "30", "--max-runs", "3")

        self.assertEqual(check.call_count, 3)
        check.assert_called_with("check_sla_escalations")
        self.assertEqual(sleep.call_count, 2)
        sleep.assert_called_with(30)

    def test_does_not_sleep_after_the_last_run(self, check, sleep, _close):
        self.run_evaluator("--max-runs", "1")

        check.assert_called_once_with("check_sla_escalations")
        sleep.assert_not_called()

    def test_keeps_running_after_a_failed_check(self, check, sleep, _close):
        check.side_effect = [RuntimeError("boom"), None]

        with self.assertLogs(MODULE, level="ERROR"):
            self.run_evaluator("--max-runs", "2")

        self.assertEqual(check.call_count, 2)

    def test_rejects_a_non_positive_interval(self, check, sleep, _close):
        with self.assertRaises(CommandError):
            self.run_evaluator("--interval", "0", "--max-runs", "1")

        check.assert_not_called()

    def test_rejects_a_non_positive_max_runs(self, check, sleep, _close):
        with self.assertRaises(CommandError):
            self.run_evaluator("--max-runs", "0")

        check.assert_not_called()
