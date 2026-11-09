from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

MODULE = "ismp.management.commands.run_closure_evaluator"


class RunClosureEvaluatorTests(SimpleTestCase):
    def run_loop(self, *args):
        out, err = StringIO(), StringIO()
        with (
            mock.patch(f"{MODULE}.close_old_connections"),
            mock.patch(f"{MODULE}.time.sleep") as sleep,
            mock.patch(f"{MODULE}.call_command") as check,
        ):
            call_command(
                "run_closure_evaluator", *args, stdout=out, stderr=err
            )
        return out.getvalue(), err.getvalue(), check, sleep

    def test_runs_the_closure_job_the_requested_number_of_times(self):
        _, _, check, sleep = self.run_loop("--max-runs", "3")
        self.assertEqual(check.call_count, 3)
        check.assert_called_with("close_resolved_tickets")
        self.assertEqual(sleep.call_count, 2)

    def test_waits_for_the_interval_between_runs(self):
        _, _, _, sleep = self.run_loop("--max-runs", "2", "--interval", "60")
        sleep.assert_called_once_with(60)

    def test_a_failed_run_does_not_stop_the_loop(self):
        out, err = StringIO(), StringIO()
        with (
            mock.patch(f"{MODULE}.close_old_connections"),
            mock.patch(f"{MODULE}.time.sleep"),
            mock.patch(
                f"{MODULE}.call_command",
                side_effect=[RuntimeError("boom"), None],
            ) as check,
        ):
            call_command(
                "run_closure_evaluator", "--max-runs", "2",
                stdout=out, stderr=err,
            )
        self.assertEqual(check.call_count, 2)
        self.assertIn("will retry", err.getvalue())

    def test_rejects_a_non_positive_interval_or_run_count(self):
        for args in (("--interval", "0"), ("--max-runs", "0")):
            with self.subTest(args=args), self.assertRaises(CommandError):
                call_command("run_closure_evaluator", *args)