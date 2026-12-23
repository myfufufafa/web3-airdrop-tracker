"""Tests for the record-hygiene audit (detectors + evaluator)."""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from airdrop_tracker.audit import audit_store, meets_fail_on, render_audit_text
from airdrop_tracker.model import Airdrop, LogEntry, Store, Task, ValidationError

TODAY = date(2026, 12, 23)


def item(**kw) -> Airdrop:
    base = dict(
        name="Alpha",
        chain="ExampleChain",
        category="testnet",
        status="active",
        url="https://example.org/alpha",
        deadline="2027-01-31",
        reward="points",
        tasks=[Task(title="Do the thing", due="2027-01-10")],
        log=[LogEntry(date="2026-12-20", text="checked")],
        created="2026-12-01",
        updated="2026-12-20",
    )
    base.update(kw)
    return Airdrop(**base)


def checks(result) -> list[str]:
    return [f["check"] for f in result["findings"]]


class TestAudit(unittest.TestCase):
    def test_clean_record_no_findings(self):
        result = audit_store(Store([item()]), TODAY)
        self.assertEqual(result["verdict"], "clean")
        self.assertEqual(result["summary"]["total"], 0)
        self.assertIn("no hygiene findings", render_audit_text(result))

    def test_deadline_passed_live_is_high(self):
        result = audit_store(Store([item(deadline="2026-12-01")]), TODAY)
        self.assertIn("deadline-passed", checks(result))
        finding = next(f for f in result["findings"] if f["check"] == "deadline-passed")
        self.assertEqual(finding["severity"], "high")
        self.assertIn("22d ago", finding["detail"])

    def test_deadline_passed_paused_or_closed_not_flagged(self):
        for status in ("paused", "ended", "claimed", "dead"):
            result = audit_store(
                Store([item(status=status, deadline="2026-12-01")]), TODAY
            )
            self.assertNotIn("deadline-passed", checks(result), status)

    def test_overdue_tasks_counted_with_worst_age(self):
        result = audit_store(
            Store(
                [
                    item(
                        tasks=[
                            Task(title="late one", due="2026-12-20"),
                            Task(title="later one", due="2026-12-10"),
                            Task(title="done late", done=True, due="2026-12-01"),
                        ]
                    )
                ]
            ),
            TODAY,
        )
        finding = next(f for f in result["findings"] if f["check"] == "overdue-tasks")
        self.assertIn("2 open task(s)", finding["detail"])
        self.assertIn("worst 13d", finding["detail"])

    def test_task_due_after_deadline(self):
        result = audit_store(
            Store([item(tasks=[Task(title="too late", due="2027-02-15")])]), TODAY
        )
        self.assertIn("task-due-after-deadline", checks(result))

    def test_all_tasks_done_live(self):
        result = audit_store(
            Store([item(tasks=[Task(title="x", done=True)])]), TODAY
        )
        self.assertIn("all-tasks-done-live", checks(result))
        # Closed record with everything done is consistent, not a finding.
        closed = audit_store(
            Store([item(status="claimed", tasks=[Task(title="x", done=True)])]),
            TODAY,
        )
        self.assertNotIn("all-tasks-done-live", checks(closed))

    def test_stale_threshold_boundary(self):
        old = item(created="2026-11-01", updated="2026-11-23", log=[LogEntry("2026-11-23", "hi")])
        # Exactly 30 days: not stale yet (age > threshold).
        self.assertNotIn("stale", checks(audit_store(Store([old]), TODAY, 30)))
        self.assertIn("stale", checks(audit_store(Store([old]), TODAY, 29)))

    def test_stale_uses_latest_of_created_updated_log(self):
        rec = item(
            created="2026-01-01",
            updated="2026-01-02",
            log=[LogEntry("2026-12-22", "fresh checkpoint")],
        )
        self.assertNotIn("stale", checks(audit_store(Store([rec]), TODAY)))

    def test_future_activity_and_no_dates(self):
        future = item(updated="2027-01-01")
        self.assertIn("future-activity", checks(audit_store(Store([future]), TODAY)))
        undated = item(created="", updated="", log=[])
        self.assertIn(
            "no-activity-dates", checks(audit_store(Store([undated]), TODAY))
        )

    def test_low_hygiene_checks(self):
        result = audit_store(
            Store([item(url="", deadline=None, tasks=[])]), TODAY
        )
        for check in ("missing-url", "missing-deadline", "no-tasks"):
            self.assertIn(check, checks(result))
        # Tracking without a deadline is honest, not flagged.
        tracking = audit_store(Store([item(status="tracking", deadline=None)]), TODAY)
        self.assertNotIn("missing-deadline", checks(tracking))

    def test_deadline_before_created(self):
        result = audit_store(
            Store([item(created="2026-12-10", deadline="2026-12-05")]), TODAY
        )
        self.assertIn("deadline-before-created", checks(result))

    def test_duplicate_task_titles_case_insensitive(self):
        result = audit_store(
            Store([item(tasks=[Task(title="Swap"), Task(title=" swap ")])]), TODAY
        )
        self.assertIn("duplicate-task-titles", checks(result))

    def test_log_out_of_order(self):
        result = audit_store(
            Store(
                [
                    item(
                        log=[
                            LogEntry("2026-12-20", "b"),
                            LogEntry("2026-12-19", "a"),
                        ]
                    )
                ]
            ),
            TODAY,
        )
        self.assertIn("log-out-of-order", checks(result))

    def test_duplicate_url_flags_both_records(self):
        a = item(name="Alpha", url="https://example.org/same/")
        b = item(name="Beta", url="https://example.org/same")
        result = audit_store(Store([a, b]), TODAY)
        dupes = [f for f in result["findings"] if f["check"] == "duplicate-url"]
        self.assertEqual({f["airdrop"] for f in dupes}, {"Alpha", "Beta"})

    def test_findings_sorted_high_first_then_name(self):
        low = item(name="Zeta", url="")
        high = item(name="Alpha", deadline="2026-12-01")
        result = audit_store(Store([low, high]), TODAY)
        severities = [f["severity"] for f in result["findings"]]
        self.assertEqual(severities[0], "high")
        self.assertEqual(result["summary"]["by_severity"]["high"], 1)
        self.assertEqual(
            result["summary"]["total"], len(result["findings"])
        )

    def test_invalid_stale_days_rejected(self):
        for bad in (-1, True, "30"):
            with self.assertRaises(ValidationError):
                audit_store(Store([item()]), TODAY, bad)  # type: ignore[arg-type]

    def test_meets_fail_on(self):
        result = audit_store(Store([item(url="")]), TODAY)  # low only
        self.assertFalse(meets_fail_on(result, "high"))
        self.assertFalse(meets_fail_on(result, "medium"))
        self.assertTrue(meets_fail_on(result, "low"))
        with self.assertRaises(ValidationError):
            meets_fail_on(result, "critical")

    def test_audit_does_not_mutate_records(self):
        rec = item(deadline="2026-12-01")
        before = rec.to_dict()
        audit_store(Store([rec]), TODAY)
        self.assertEqual(rec.to_dict(), before)


class TestAuditCli(unittest.TestCase):
    def run_cli(self, data: dict, *args: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "airdrops.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            return subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "airdrop_tracker",
                    "--data",
                    str(path),
                    "audit",
                    *args,
                ],
                capture_output=True,
                text=True,
                cwd=str(Path(__file__).resolve().parent.parent),
            )

    def test_cli_json_and_fail_on_exit_codes(self):
        data = {"airdrops": [item(deadline="2026-12-01").to_dict()]}
        ok = self.run_cli(data, "--as-of", "2026-12-23", "--format", "json")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        parsed = json.loads(ok.stdout)
        self.assertEqual(parsed["verdict"], "findings")
        self.assertEqual(parsed["as_of"], "2026-12-23")

        failed = self.run_cli(data, "--as-of", "2026-12-23", "--fail-on", "high")
        self.assertEqual(failed.returncode, 3)
        self.assertIn("deadline-passed", failed.stdout)

    def test_cli_bad_as_of_is_clean_error(self):
        proc = self.run_cli({"airdrops": []}, "--as-of", "23-12-2026")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error:", proc.stderr)


if __name__ == "__main__":
    unittest.main()
