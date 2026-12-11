"""Tests for snapshots + run-to-run comparison (offline, stdlib unittest)."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from airdrop_tracker import cli as cli_mod  # noqa: E402
from airdrop_tracker.model import Airdrop, Store, Task, ValidationError  # noqa: E402
from airdrop_tracker.snapshot import (  # noqa: E402
    Snapshot,
    diff_is_empty,
    diff_snapshots,
    list_snapshots,
    load_snapshot,
    render_diff_markdown,
    save_snapshot,
    slugify_label,
    snapshot_filename,
    take_snapshot,
)


def make_store() -> Store:
    return Store(
        airdrops=[
            Airdrop(
                name="Alpha",
                chain="AlphaChain",
                status="active",
                deadline="2026-12-20",
                tasks=[
                    Task(title="Join waitlist", done=True),
                    Task(title="Do daily task", done=False, due="2026-12-09"),
                ],
                created="2026-12-06",
                updated="2026-12-06",
            ),
            Airdrop(
                name="Beta",
                chain="BetaChain",
                status="tracking",
                tasks=[Task(title="Bridge funds", done=False)],
                created="2026-12-06",
                updated="2026-12-06",
            ),
        ]
    )


class TestSlugAndFilename(unittest.TestCase):
    def test_slugify_label(self):
        self.assertEqual(slugify_label("Weekly Review!"), "weekly-review")
        self.assertEqual(slugify_label("  before / after  "), "before-after")
        self.assertEqual(slugify_label(""), "")
        self.assertEqual(slugify_label("!!!"), "")

    def test_slug_truncated_to_40_chars(self):
        slug = slugify_label("a" * 60)
        self.assertEqual(len(slug), 40)

    def test_snapshot_filename(self):
        day = date(2026, 12, 11)
        self.assertEqual(snapshot_filename(day), "snapshot-2026-12-11.json")
        self.assertEqual(
            snapshot_filename(day, "Weekly review"),
            "snapshot-2026-12-11-weekly-review.json",
        )


class TestSnapshotRoundTrip(unittest.TestCase):
    def test_take_snapshot_freezes_store(self):
        store = make_store()
        snap = take_snapshot(store, date(2026, 12, 11), "before")
        # Mutate the live store afterwards — the snapshot must not change.
        store.airdrops[0].tasks[1].done = True
        store.airdrops[0].status = "claimed"
        self.assertFalse(snap.store.airdrops[0].tasks[1].done)
        self.assertEqual(snap.store.airdrops[0].status, "active")
        self.assertEqual(snap.when, date(2026, 12, 11))
        self.assertEqual(snap.label, "before")

    def test_save_load_round_trip(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            snap = take_snapshot(make_store(), date(2026, 12, 11), "weekly")
            path = save_snapshot(directory, snap)
            self.assertEqual(path.name, "snapshot-2026-12-11-weekly.json")
            loaded = load_snapshot(path)
            self.assertEqual(loaded.when, snap.when)
            self.assertEqual(loaded.label, "weekly")
            self.assertEqual(loaded.store.to_dict(), snap.store.to_dict())

    def test_save_refuses_overwrite(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            snap = take_snapshot(make_store(), date(2026, 12, 11))
            save_snapshot(directory, snap)
            with self.assertRaises(ValidationError):
                save_snapshot(directory, take_snapshot(make_store(), date(2026, 12, 11)))

    def test_load_invalid_json_fails(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot-2026-12-11.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_snapshot(path)

    def test_load_unknown_key_fails(self):
        raw = take_snapshot(make_store(), date(2026, 12, 11)).to_dict()
        raw["surprise"] = 1
        with self.assertRaises(ValidationError):
            Snapshot.from_dict(raw)

    def test_load_bad_date_fails(self):
        raw = take_snapshot(make_store(), date(2026, 12, 11)).to_dict()
        raw["date"] = "2026-02-30"
        with self.assertRaises(ValidationError):
            Snapshot.from_dict(raw)

    def test_load_bad_airdrop_fails(self):
        raw = take_snapshot(make_store(), date(2026, 12, 11)).to_dict()
        raw["airdrops"][0]["status"] = "bogus"
        with self.assertRaises(ValidationError):
            Snapshot.from_dict(raw)

    def test_list_empty_and_missing_dir(self):
        with TemporaryDirectory() as tmp:
            self.assertEqual(list_snapshots(Path(tmp)), [])
            self.assertEqual(list_snapshots(Path(tmp) / "nope"), [])

    def test_list_sorted_by_date(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            save_snapshot(directory, take_snapshot(make_store(), date(2026, 12, 11)))
            save_snapshot(directory, take_snapshot(make_store(), date(2026, 12, 9)))
            found = list_snapshots(directory)
            self.assertEqual(
                [snap.when for _, snap in found],
                [date(2026, 12, 9), date(2026, 12, 11)],
            )

    def test_list_corrupt_snapshot_raises(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            save_snapshot(directory, take_snapshot(make_store(), date(2026, 12, 11)))
            bad = directory / "snapshot-2026-12-12.json"
            bad.write_text(json.dumps({"date": "2026-12-12", "airdrops": "nope"}),
                           encoding="utf-8")
            with self.assertRaises(ValidationError):
                list_snapshots(directory)


class TestDiff(unittest.TestCase):
    def _diff(self, mutate):
        old = take_snapshot(make_store(), date(2026, 12, 9))
        new_store = make_store()
        mutate(new_store)
        new = take_snapshot(new_store, date(2026, 12, 11))
        return diff_snapshots(old, new)

    def test_identical_snapshots_diff_empty(self):
        diff = diff_snapshots(
            take_snapshot(make_store(), date(2026, 12, 9)),
            take_snapshot(make_store(), date(2026, 12, 11)),
        )
        self.assertTrue(diff_is_empty(diff))
        self.assertIn("No changes", render_diff_markdown(diff, "a", "b"))

    def test_added_and_removed(self):
        diff = self._diff(
            lambda s: (s.airdrops.append(Airdrop(name="Gamma")),
                       s.airdrops.pop(1))
        )
        self.assertEqual(diff["added"], ["Gamma"])
        self.assertEqual(diff["removed"], ["Beta"])
        self.assertFalse(diff_is_empty(diff))

    def test_status_and_deadline_changed(self):
        def mutate(s):
            s.airdrops[0].status = "claimed"
            s.airdrops[0].deadline = "2026-12-25"

        diff = self._diff(mutate)
        self.assertEqual(
            diff["status_changed"],
            [{"name": "Alpha", "old": "active", "new": "claimed"}],
        )
        self.assertEqual(
            diff["deadline_changed"],
            [{"name": "Alpha", "old": "2026-12-20", "new": "2026-12-25"}],
        )

    def test_tasks_done_reopened_added_removed(self):
        def mutate(s):
            s.airdrops[0].tasks[1].done = True          # done
            s.airdrops[0].tasks[0].done = False         # reopened
            s.airdrops[0].tasks.append(Task(title="New task"))
            s.airdrops[1].tasks.pop(0)                  # removed

        diff = self._diff(mutate)
        self.assertEqual(
            diff["tasks_done"], [{"airdrop": "Alpha", "task": "Do daily task"}]
        )
        self.assertEqual(
            diff["tasks_reopened"], [{"airdrop": "Alpha", "task": "Join waitlist"}]
        )
        self.assertEqual(
            diff["tasks_added"], [{"airdrop": "Alpha", "task": "New task"}]
        )
        self.assertEqual(
            diff["tasks_removed"], [{"airdrop": "Beta", "task": "Bridge funds"}]
        )

    def test_render_markdown_sections(self):
        def mutate(s):
            s.airdrops[0].tasks[1].done = True

        diff = self._diff(mutate)
        text = render_diff_markdown(diff, "snapshot-2026-12-09.json",
                                    "snapshot-2026-12-11.json")
        self.assertIn("# Snapshot diff:", text)
        self.assertIn("## Tasks completed (1)", text)
        self.assertIn("- Alpha — Do daily task", text)
        self.assertNotIn("## Added", text)


class TestSnapshotCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.data = str(Path(self.tmp.name) / "airdrops.json")
        self.snaps = str(Path(self.tmp.name) / "snapshots")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        return cli_mod.main(["--data", self.data, *argv])

    def _capture(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = self.run_cli(*argv)
        return code, buf.getvalue()

    def test_snapshot_compare_flow(self):
        self.run_cli("add", "--name", "Flow A", "--task", "T1",
                     "--task", "T2", "--deadline", "2026-12-31")
        code, out = self._capture("snapshot", "--label", "before", "--dir", self.snaps)
        self.assertEqual(code, 0)
        self.assertIn("snapshot saved", out)
        self.assertIn("1 airdrops", out)
        self.run_cli("check", "--name", "Flow A", "--task-index", "0")
        self.run_cli("status", "--name", "Flow A", "--to", "active")
        code, out = self._capture("snapshot", "--label", "after", "--dir", self.snaps)
        self.assertEqual(code, 0)
        code, out = self._capture("snapshots", "--dir", self.snaps)
        self.assertEqual(code, 0)
        self.assertIn("before", out)
        self.assertIn("after", out)
        code, out = self._capture("compare", "--dir", self.snaps)
        self.assertEqual(code, 0)
        self.assertIn("## Status changed (1)", out)
        self.assertIn("Flow A: tracking → active", out)
        self.assertIn("## Tasks completed (1)", out)
        self.assertIn("- Flow A — T1", out)

    def test_snapshot_duplicate_label_fails(self):
        self.run_cli("add", "--name", "Dup", "--task", "T1")
        self.assertEqual(self.run_cli("snapshot", "--dir", self.snaps), 0)
        code, out = self._capture("snapshot", "--dir", self.snaps)
        self.assertEqual(code, 1)

    def test_compare_needs_two_snapshots(self):
        self.run_cli("add", "--name", "Only", "--task", "T1")
        self.run_cli("snapshot", "--dir", self.snaps)
        code, out = self._capture("compare", "--dir", self.snaps)
        self.assertEqual(code, 1)
        code, out = self._capture("compare", "--dir", self.snaps,
                                  "--from", "missing.json",
                                  "--to", "also-missing.json")
        self.assertEqual(code, 1)

    def test_compare_explicit_files_json(self):
        self.run_cli("add", "--name", "Json A", "--task", "T1")
        self.run_cli("snapshot", "--label", "one", "--dir", self.snaps)
        self.run_cli("add", "--name", "Json B", "--task", "T1")
        self.run_cli("snapshot", "--label", "two", "--dir", self.snaps)
        files = sorted(Path(self.snaps).glob("snapshot-*.json"))
        self.assertEqual(len(files), 2)
        code, out = self._capture(
            "compare", "--dir", self.snaps,
            "--from", files[0].name, "--to", files[1].name, "--format", "json",
        )
        self.assertEqual(code, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed["added"], ["Json B"])
        self.assertEqual(parsed["removed"], [])

    def test_snapshots_empty(self):
        code, out = self._capture("snapshots", "--dir", self.snaps)
        self.assertEqual(code, 0)
        self.assertIn("no snapshots yet", out)


if __name__ == "__main__":
    unittest.main()
