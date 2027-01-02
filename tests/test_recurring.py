"""Tests for recurring tasks (offline, stdlib unittest)."""

import io
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from airdrop_tracker import cli as cli_mod  # noqa: E402
from airdrop_tracker.audit import audit_store  # noqa: E402
from airdrop_tracker.export import build_task_rows  # noqa: E402
from airdrop_tracker.ical import build_events, render_ical  # noqa: E402
from airdrop_tracker.model import (  # noqa: E402
    Airdrop,
    Store,
    Task,
    ValidationError,
)

TODAY = date(2027, 1, 2)


def make_item(**task_kwargs) -> Airdrop:
    return Airdrop(
        name="Example Testnet",
        status="active",
        deadline="2027-02-01",
        tasks=[Task(title="Claim faucet", due="2027-01-02", **task_kwargs)],
        created="2027-01-01",
        updated="2027-01-01",
    )


class TestRecurringValidation(unittest.TestCase):
    def test_round_trip(self):
        task = Task.from_dict(
            {"title": "Faucet", "due": "2027-01-09", "repeat_days": 7,
             "last_done": "2027-01-02"},
            "t",
        )
        self.assertTrue(task.recurring)
        self.assertEqual(task.to_dict()["repeat_days"], 7)
        self.assertEqual(task.to_dict()["last_done"], "2027-01-02")

    def test_repeat_days_range_and_type(self):
        for bad in (0, 366, -1, True, "7", 1.5):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                Task.from_dict({"title": "x", "repeat_days": bad}, "t")

    def test_recurring_cannot_be_done(self):
        with self.assertRaises(ValidationError):
            Task.from_dict({"title": "x", "done": True, "repeat_days": 1}, "t")

    def test_last_done_needs_repeat(self):
        with self.assertRaises(ValidationError):
            Task.from_dict({"title": "x", "last_done": "2027-01-01"}, "t")

    def test_last_done_must_be_real_date(self):
        with self.assertRaises(ValidationError):
            Task.from_dict(
                {"title": "x", "repeat_days": 1, "last_done": "2027-02-30"}, "t"
            )


class TestCompleteUndo(unittest.TestCase):
    def test_complete_schedules_from_completion_not_missed_due(self):
        item = make_item(repeat_days=7)
        item.tasks[0].due = "2026-12-01"  # long missed: no catch-up pile
        next_due = item.complete_task(item.tasks[0], TODAY)
        self.assertEqual(next_due, "2027-01-09")
        self.assertFalse(item.tasks[0].done)
        self.assertEqual(item.tasks[0].last_done, "2027-01-02")
        self.assertEqual(item.updated, "2027-01-02")
        self.assertIn("next due 2027-01-09", item.log[-1].text)

    def test_complete_one_shot(self):
        item = make_item()
        self.assertIsNone(item.complete_task(item.tasks[0], TODAY))
        self.assertTrue(item.tasks[0].done)

    def test_undo_recurring_restores_occurrence(self):
        item = make_item(repeat_days=7)
        item.complete_task(item.tasks[0], TODAY)
        self.assertTrue(item.undo_task(item.tasks[0], TODAY))
        self.assertEqual(item.tasks[0].due, "2027-01-02")
        self.assertIsNone(item.tasks[0].last_done)

    def test_undo_without_completion_is_false(self):
        item = make_item(repeat_days=7)
        self.assertFalse(item.undo_task(item.tasks[0], TODAY))
        one_shot = make_item()
        self.assertFalse(one_shot.undo_task(one_shot.tasks[0], TODAY))

    def test_progress_excludes_recurring(self):
        item = make_item(repeat_days=1)
        item.tasks.append(Task(title="One-shot", done=True))
        self.assertEqual(item.progress(), (1, 1))
        self.assertEqual(item.progress_pct(), 100)


class TestRecurringSurfaces(unittest.TestCase):
    def test_export_rows_carry_repeat(self):
        item = make_item(repeat_days=7, last_done="2026-12-26")
        rows = build_task_rows(Store(airdrops=[item]), TODAY)
        self.assertEqual(rows[0]["repeat_days"], 7)
        self.assertEqual(rows[0]["last_done"], "2026-12-26")

    def test_ical_rrule_capped_at_deadline(self):
        item = make_item(repeat_days=7)
        text = render_ical(build_events(Store(airdrops=[item])), TODAY)
        self.assertIn("RRULE:FREQ=DAILY;INTERVAL=7;UNTIL=20270201", text)

    def test_ical_no_rrule_for_one_shot(self):
        text = render_ical(build_events(Store(airdrops=[make_item()])), TODAY)
        self.assertNotIn("RRULE", text)

    def test_audit_flags_impossible_schedule(self):
        item = make_item(repeat_days=7, last_done="2027-01-05")
        item.tasks[0].due = "2027-01-05"  # not after last_done
        checks = [f["check"] for f in audit_store(Store(airdrops=[item]), TODAY)["findings"]]
        self.assertIn("recurring-schedule", checks)

    def test_audit_flags_future_last_done(self):
        item = make_item(repeat_days=7, last_done="2027-01-20")
        item.tasks[0].due = "2027-01-27"
        checks = [f["check"] for f in audit_store(Store(airdrops=[item]), TODAY)["findings"]]
        self.assertIn("recurring-schedule", checks)

    def test_audit_exempts_recurring_from_due_after_deadline(self):
        item = make_item(repeat_days=7, last_done="2027-01-30")
        item.tasks[0].due = "2027-02-06"  # past 2027-02-01 deadline: fine
        checks = [
            f["check"]
            for f in audit_store(Store(airdrops=[item]), date(2027, 1, 30))["findings"]
        ]
        self.assertNotIn("task-due-after-deadline", checks)
        self.assertNotIn("recurring-schedule", checks)


class TestRecurringCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.data = str(Path(self.tmp.name) / "airdrops.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli_mod.main(["--data", self.data, *argv])
        return code, out.getvalue(), err.getvalue()

    def test_add_check_undo_cycle(self):
        code, _, _ = self.run_cli(
            "add", "--name", "Daily", "--task", "Faucet", "--task-repeat", "1",
            "--task", "Setup",
        )
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("check", "--name", "Daily", "--task", "Faucet")
        self.assertEqual(code, 0)
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertIn(f"next due {tomorrow}", out)
        store = json.loads(Path(self.data).read_text())
        task = store["airdrops"][0]["tasks"][0]
        self.assertFalse(task["done"])
        self.assertEqual(task["last_done"], date.today().isoformat())
        code, out, _ = self.run_cli(
            "check", "--name", "Daily", "--task", "Faucet", "--undo"
        )
        self.assertEqual(code, 0)
        self.assertIn("repeat undone", out)
        code, _, err = self.run_cli(
            "check", "--name", "Daily", "--task", "Faucet", "--undo"
        )
        self.assertEqual(code, 1)
        self.assertIn("no completion to undo", err)

    def test_add_repeat_validation(self):
        code, _, _ = self.run_cli(
            "add", "--name", "Bad", "--task", "X", "--task-repeat", "0"
        )
        self.assertEqual(code, 1)
        code, _, err = self.run_cli(
            "add", "--name", "Bad2", "--task-repeat", "1"
        )
        self.assertEqual(code, 1)
        self.assertIn("more --task-repeat", err)


if __name__ == "__main__":
    unittest.main()
