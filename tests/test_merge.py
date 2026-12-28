"""Tests for safe import/merge (airdrop_tracker.merge + CLI import)."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from airdrop_tracker.cli import main
from airdrop_tracker.merge import apply_import, plan_import, render_import_text
from airdrop_tracker.model import Store, ValidationError


def store_of(*records):
    return Store.from_dict({"airdrops": list(records)})


def rec(name, **kw):
    base = {"name": name, "status": "active", "updated": "2026-12-20"}
    base.update(kw)
    return base


class PlanImportTests(unittest.TestCase):
    def test_new_records_are_added(self):
        plan = plan_import(store_of(rec("A")), store_of(rec("B"), rec("C")))
        self.assertEqual(plan["added"], ["B", "C"])
        self.assertFalse(plan["blocked"])
        self.assertEqual(plan["summary"]["incoming"], 2)

    def test_identical_records_skipped_under_every_policy(self):
        for policy in ("fail", "skip", "replace", "newer"):
            plan = plan_import(
                store_of(rec("A")), store_of(rec("A")), on_conflict=policy
            )
            self.assertEqual(plan["identical"], ["A"], policy)
            self.assertEqual(plan["conflicts"], [], policy)
            self.assertFalse(plan["blocked"], policy)

    def test_conflict_blocks_by_default(self):
        plan = plan_import(
            store_of(rec("A", status="active")),
            store_of(rec("A", status="claimed")),
        )
        self.assertTrue(plan["blocked"])
        self.assertEqual(plan["conflicts"][0]["action"], "blocked")
        self.assertIn("status: 'active' -> 'claimed'",
                      plan["conflicts"][0]["differences"])

    def test_skip_and_replace_policies(self):
        cur = store_of(rec("A", status="active"))
        inc = store_of(rec("A", status="claimed"))
        self.assertEqual(
            plan_import(cur, inc, "skip")["conflicts"][0]["action"], "keep-local"
        )
        self.assertEqual(
            plan_import(cur, inc, "replace")["conflicts"][0]["action"], "replace"
        )

    def test_newer_policy_both_directions_and_tie(self):
        cur = store_of(rec("A", status="active", updated="2026-12-20"))
        newer = store_of(rec("A", status="claimed", updated="2026-12-25"))
        older = store_of(rec("A", status="claimed", updated="2026-12-01"))
        tie = store_of(rec("A", status="claimed", updated="2026-12-20"))
        self.assertEqual(
            plan_import(cur, newer, "newer")["conflicts"][0]["action"], "replace"
        )
        self.assertEqual(
            plan_import(cur, older, "newer")["conflicts"][0]["action"], "keep-local"
        )
        # A tie never overwrites local work.
        self.assertEqual(
            plan_import(cur, tie, "newer")["conflicts"][0]["action"], "keep-local"
        )

    def test_newer_missing_incoming_date_keeps_local(self):
        cur = store_of(rec("A", status="active", updated="2026-12-20"))
        inc = store_of({"name": "A", "status": "claimed"})
        conflict = plan_import(cur, inc, "newer")["conflicts"][0]
        self.assertEqual(conflict["action"], "keep-local")
        self.assertIn("not newer", conflict["reason"])

    def test_name_match_is_case_insensitive(self):
        plan = plan_import(store_of(rec("Alpha")), store_of(rec("ALPHA", status="dead")))
        self.assertEqual(plan["added"], [])
        self.assertEqual(plan["conflicts"][0]["name"], "Alpha")

    def test_unknown_policy_rejected(self):
        with self.assertRaises(ValidationError):
            plan_import(store_of(), store_of(), on_conflict="yolo")

    def test_plan_is_pure(self):
        cur = store_of(rec("A"))
        inc = store_of(rec("A", status="dead"), rec("B"))
        cur_before, inc_before = copy.deepcopy(cur), copy.deepcopy(inc)
        plan_import(cur, inc, "replace")
        self.assertEqual(cur.to_dict(), cur_before.to_dict())
        self.assertEqual(inc.to_dict(), inc_before.to_dict())

    def test_differences_name_task_and_log_counts(self):
        cur = store_of(rec("A", tasks=[{"title": "t1"}]))
        inc = store_of(rec("A", tasks=[{"title": "t1"}, {"title": "t2"}],
                           log=[{"date": "2026-12-21", "text": "hi"}]))
        diffs = plan_import(cur, inc, "skip")["conflicts"][0]["differences"]
        self.assertIn("tasks: 1 -> 2", diffs)
        self.assertIn("log entries: 0 -> 1", diffs)

    def test_render_text_blocked_and_dry_run(self):
        plan = plan_import(store_of(rec("A")), store_of(rec("A", status="dead"), rec("B")))
        text = render_import_text(plan, "other.json", dry_run=True)
        self.assertIn("dry-run — nothing written", text)
        self.assertIn("+ add 'B'", text)
        self.assertIn("BLOCKED: nothing was written", text)


class ApplyImportTests(unittest.TestCase):
    def test_apply_adds_and_replaces_without_mutating_inputs(self):
        cur = store_of(rec("A", status="active"), rec("Keep"))
        inc = store_of(rec("A", status="claimed"), rec("B"))
        plan = plan_import(cur, inc, "replace")
        merged = apply_import(cur, inc, plan)
        self.assertEqual([a.name for a in merged.airdrops], ["A", "Keep", "B"])
        self.assertEqual(merged.find("A").status, "claimed")
        # Inputs untouched, and merged records are copies, not aliases.
        self.assertEqual(cur.find("A").status, "active")
        merged.find("B").status = "dead"
        self.assertEqual(inc.find("B").status, "active")

    def test_apply_blocked_plan_raises(self):
        cur = store_of(rec("A"))
        inc = store_of(rec("A", status="dead"))
        with self.assertRaises(ValidationError):
            apply_import(cur, inc, plan_import(cur, inc))  # default fail


class CliImportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.data = self.dir / "airdrops.json"
        self.other = self.dir / "other.json"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, records):
        path.write_text(json.dumps({"airdrops": records}), encoding="utf-8")

    def run_cli(self, *argv):
        return main(["--data", str(self.data), *argv])

    def test_import_adds_new_records(self):
        self.write(self.data, [rec("A")])
        self.write(self.other, [rec("B")])
        self.assertEqual(self.run_cli("import", str(self.other)), 0)
        names = [a["name"] for a in json.loads(self.data.read_text())["airdrops"]]
        self.assertEqual(names, ["A", "B"])

    def test_dry_run_writes_nothing(self):
        self.write(self.data, [rec("A")])
        self.write(self.other, [rec("B")])
        before = self.data.read_bytes()
        self.assertEqual(self.run_cli("import", str(self.other), "--dry-run"), 0)
        self.assertEqual(self.data.read_bytes(), before)

    def test_conflict_default_blocks_and_writes_nothing(self):
        self.write(self.data, [rec("A", status="active")])
        self.write(self.other, [rec("A", status="claimed"), rec("B")])
        before = self.data.read_bytes()
        self.assertEqual(self.run_cli("import", str(self.other)), 1)
        self.assertEqual(self.data.read_bytes(), before)

    def test_secret_in_incoming_blocks_with_exit_2(self):
        self.write(self.data, [rec("A")])
        self.write(self.other, [rec("B", notes="private key: hunter2")])
        before = self.data.read_bytes()
        self.assertEqual(self.run_cli("import", str(self.other)), 2)
        self.assertEqual(self.data.read_bytes(), before)

    def test_missing_file_and_self_import_rejected(self):
        self.write(self.data, [rec("A")])
        self.assertEqual(self.run_cli("import", str(self.dir / "nope.json")), 1)
        self.assertEqual(self.run_cli("import", str(self.data)), 1)

    def test_invalid_incoming_rejected(self):
        self.write(self.data, [rec("A")])
        self.other.write_text('{"airdrops": [{"name": "B", "bogus": 1}]}')
        before = self.data.read_bytes()
        self.assertEqual(self.run_cli("import", str(self.other)), 1)
        self.assertEqual(self.data.read_bytes(), before)

    def test_nothing_to_import_leaves_file_unchanged(self):
        self.write(self.data, [rec("A")])
        self.write(self.other, [rec("A")])  # identical
        before = self.data.read_bytes()
        self.assertEqual(self.run_cli("import", str(self.other)), 0)
        self.assertEqual(self.data.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
