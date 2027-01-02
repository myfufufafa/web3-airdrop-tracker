"""Tests for web3-airdrop-tracker (offline, stdlib unittest)."""

import json
import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from airdrop_tracker import cli as cli_mod  # noqa: E402
from airdrop_tracker.gate import scan_store, scan_text  # noqa: E402
from airdrop_tracker.model import (  # noqa: E402
    Airdrop,
    LogEntry,
    Store,
    Task,
    ValidationError,
    allowed_transitions,
    load_store,
    parse_date,
    save_store,
    validate_url,
)
from airdrop_tracker.export import (  # noqa: E402
    AIRDROP_COLUMNS,
    TASK_COLUMNS,
    build_airdrop_rows,
    build_task_rows,
    render_csv,
    sanitize_csv_cell,
    write_csv,
)
from airdrop_tracker.report import (  # noqa: E402
    build_record,
    build_summary,
    render_markdown,
    render_record_markdown,
    write_record_reports,
)

TODAY = date(2026, 12, 7)


def make_airdrop(**overrides):
    data = {
        "name": "Example Airdrop",
        "chain": "ExampleChain",
        "category": "testnet",
        "status": "active",
        "url": "https://example.org/airdrop",
        "deadline": "2026-12-20",
        "reward": "points",
        "notes": "Fictional example.",
        "tasks": [
            {"title": "Join waitlist", "done": True},
            {"title": "Do daily task", "done": False, "due": "2026-12-09"},
            {"title": "Optional survey", "done": False, "optional": True},
        ],
        "log": [{"date": "2026-12-06", "text": "Signed up."}],
        "created": "2026-12-06",
        "updated": "2026-12-06",
    }
    data.update(overrides)
    return Airdrop.from_dict(data)


class TestDatesAndUrls(unittest.TestCase):
    def test_parse_date_ok(self):
        self.assertEqual(parse_date("2026-12-07", "d"), date(2026, 12, 7))

    def test_parse_date_bad_format(self):
        for bad in ("07/12/2026", "2026-13-01", "2026-02-30", "tomorrow", 20261207):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                parse_date(bad, "d")

    def test_validate_url_ok(self):
        self.assertEqual(
            validate_url("https://example.org/path?q=1"),
            "https://example.org/path?q=1",
        )

    def test_validate_url_rejects(self):
        for bad in (
            "http://example.org",
            "https://user:pass@example.org",
            "https://",
            "ftp://example.org",
            "",
            "example.org",
        ):
            with self.assertRaises(ValidationError, msg=repr(bad)):
                validate_url(bad)


class TestModelValidation(unittest.TestCase):
    def test_valid_round_trip(self):
        item = make_airdrop()
        again = Airdrop.from_dict(item.to_dict())
        self.assertEqual(again, item)

    def test_unknown_keys_rejected(self):
        with self.assertRaises(ValidationError):
            make_airdrop(surprise="x")
        with self.assertRaises(ValidationError):
            Airdrop.from_dict({"name": "X", "tasks": [{"title": "t", "zzz": 1}]})

    def test_bad_category_status_rejected(self):
        with self.assertRaises(ValidationError):
            make_airdrop(category="free-money")
        with self.assertRaises(ValidationError):
            make_airdrop(status="moon")

    def test_empty_name_rejected(self):
        with self.assertRaises(ValidationError):
            make_airdrop(name="   ")
        with self.assertRaises(ValidationError):
            make_airdrop(name=42)

    def test_task_done_must_be_bool(self):
        with self.assertRaises(ValidationError):
            Airdrop.from_dict({"name": "X", "tasks": [{"title": "t", "done": "yes"}]})

    def test_task_due_must_parse(self):
        with self.assertRaises(ValidationError):
            Airdrop.from_dict({"name": "X", "tasks": [{"title": "t", "due": "soon"}]})

    def test_log_entry_validated(self):
        with self.assertRaises(ValidationError):
            Airdrop.from_dict({"name": "X", "log": [{"date": "yesterday", "text": "t"}]})
        with self.assertRaises(ValidationError):
            Airdrop.from_dict({"name": "X", "log": [{"date": "2026-12-06", "text": ""}]})

    def test_store_rejects_duplicate_names(self):
        with self.assertRaises(ValidationError):
            Store.from_dict({"airdrops": [make_airdrop().to_dict(),
                                          make_airdrop().to_dict()]})
        with self.assertRaises(ValidationError):
            Store.from_dict({"airdrops": [make_airdrop().to_dict()],
                             "extra": 1})

    def test_store_add_rejects_duplicate(self):
        store = Store()
        store.add(make_airdrop())
        with self.assertRaises(ValidationError):
            store.add(make_airdrop(name="example airdrop"))  # case-insensitive

    def test_find_case_insensitive(self):
        store = Store([make_airdrop()])
        self.assertIsNotNone(store.find("EXAMPLE AIRDROP"))
        self.assertIsNone(store.find("Nope"))


class TestDerivedState(unittest.TestCase):
    def test_progress(self):
        item = make_airdrop()
        self.assertEqual(item.progress(), (1, 3))
        self.assertEqual(item.progress_pct(), 33)
        self.assertEqual(Airdrop(name="Empty").progress_pct(), 100)

    def test_overdue(self):
        self.assertTrue(make_airdrop(deadline="2026-12-06").is_overdue(TODAY))
        self.assertFalse(make_airdrop(deadline="2026-12-07").is_overdue(TODAY))
        self.assertFalse(make_airdrop(deadline="2026-12-06", status="ended").is_overdue(TODAY))
        self.assertFalse(make_airdrop(deadline=None).is_overdue(TODAY))

    def test_due_tasks_window(self):
        item = make_airdrop()
        due = item.due_tasks(TODAY, 7)
        self.assertEqual([t.title for t in due], ["Do daily task"])
        self.assertEqual(item.due_tasks(TODAY, 1), [])
        # Overdue task is included (negative delta <= window).
        item.tasks.append(Task(title="Late", due="2026-12-01"))
        self.assertEqual(len(item.due_tasks(TODAY, 7)), 2)


class TestStoreIO(unittest.TestCase):
    def test_missing_file_is_empty_store(self):
        with TemporaryDirectory() as tmp:
            self.assertEqual(load_store(Path(tmp) / "nope.json").airdrops, [])

    def test_save_load_round_trip(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "airdrops.json"
            store = Store([make_airdrop()])
            save_store(path, store)
            loaded = load_store(path)
            self.assertEqual(loaded, store)
            # Atomic write leaves no temp file behind.
            self.assertFalse(list(Path(tmp).glob("*.tmp")))

    def test_invalid_json_fails_closed(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValidationError):
                load_store(path)


class TestGate(unittest.TestCase):
    def test_clean_text_passes(self):
        self.assertEqual(scan_text("Do the daily quest and claim points."), [])

    def test_mnemonic_12_detected(self):
        words = "abandon ability able about above absent absorb abstract absurd abuse access accident"
        self.assertIn("mnemonic-12", scan_text(f"my words are {words} keep safe"))

    def test_mnemonic_24_detected(self):
        words = " ".join(["abandon"] * 24)
        self.assertIn("mnemonic-24", scan_text(words))

    def test_hex_key_detected(self):
        key = "0x" + "ab" * 32
        self.assertIn("hex-private-key", scan_text(f"key {key}"))
        self.assertIn("hex-private-key", scan_text("ab" * 32))

    def test_token_detected(self):
        self.assertIn("api-token", scan_text("token sk-abcdefgh12345678 here"))
        self.assertIn("api-token", scan_text("ghp_" + "A" * 30))

    def test_marker_detected(self):
        self.assertIn("secret-marker", scan_text("my seed phrase is written down"))
        self.assertIn("secret-marker", scan_text("api_key: abc"))

    def test_scan_store_finds_field(self):
        store = Store([make_airdrop(notes="seed phrase: abandon ability able")])
        findings = scan_store(store)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["field"], "notes")
        self.assertEqual(findings[0]["airdrop"], "Example Airdrop")

    def test_scan_store_clean(self):
        self.assertEqual(scan_store(Store([make_airdrop()])), [])


class TestReport(unittest.TestCase):
    def setUp(self):
        self.store = Store(
            [
                make_airdrop(),
                make_airdrop(
                    name="Old One",
                    status="ended",
                    deadline="2026-11-01",
                    tasks=[{"title": "Done thing", "done": True}],
                ),
            ]
        )

    def test_summary_counts(self):
        summary = build_summary(self.store, TODAY)
        self.assertEqual(summary["total_airdrops"], 2)
        self.assertEqual(summary["by_status"], {"active": 1, "ended": 1})
        self.assertEqual(summary["total_tasks"], 4)
        self.assertEqual(summary["done_tasks"], 2)
        self.assertEqual(summary["overdue"], [])
        self.assertTrue(any(e["name"] == "Example Airdrop" for e in summary["due_soon"]))

    def test_summary_overdue_listed(self):
        store = Store([make_airdrop(deadline="2026-12-01")])
        summary = build_summary(store, TODAY)
        self.assertEqual(summary["overdue"], ["Example Airdrop"])

    def test_markdown_sections(self):
        text = render_markdown(self.store, TODAY)
        self.assertIn("# Airdrop tracker — 2026-12-07", text)
        self.assertIn("## Due within 7 days", text)
        self.assertIn("## Active (1)", text)
        self.assertIn("## Ended (1)", text)
        self.assertIn("[x] Join waitlist", text)
        self.assertIn("[ ] Do daily task (due 2026-12-09)", text)
        self.assertIn("link: https://example.org/airdrop", text)


class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.data = str(Path(self.tmp.name) / "airdrops.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        return cli_mod.main(["--data", self.data, *argv])

    def test_add_list_check_log_flow(self):
        self.assertEqual(
            self.run_cli(
                "add", "--name", "Flow Test", "--chain", "Testnet",
                "--category", "testnet", "--deadline", "2026-12-31",
                "--task", "First task", "--task", "Second task",
                "--task-due", "2026-12-10",
            ),
            0,
        )
        self.assertEqual(self.run_cli("list"), 0)
        self.assertEqual(self.run_cli("check", "--name", "Flow Test", "--task-index", "0"), 0)
        store = load_store(Path(self.data))
        self.assertTrue(store.find("Flow Test").tasks[0].done)
        self.assertEqual(self.run_cli("log", "--name", "Flow Test", "--text", "Started."), 0)
        self.assertEqual(len(store.find("Flow Test").log), 0)  # stale object
        self.assertEqual(len(load_store(Path(self.data)).find("Flow Test").log), 1)
        self.assertEqual(self.run_cli("validate", "--gate"), 0)

    def test_add_rejects_bad_url_and_duplicate(self):
        self.assertEqual(self.run_cli("add", "--name", "Bad", "--url", "http://x.org"), 1)
        self.assertEqual(self.run_cli("add", "--name", "Dup"), 0)
        self.assertEqual(self.run_cli("add", "--name", "dup"), 1)

    def test_add_rejects_bad_deadline(self):
        self.assertEqual(
            self.run_cli("add", "--name", "BadDate", "--deadline", "31-12-2026"), 1
        )

    def test_check_unknown_task_fails(self):
        self.run_cli("add", "--name", "Only", "--task", "Real task")
        self.assertEqual(
            self.run_cli("check", "--name", "Only", "--task", "Nope"), 1
        )
        self.assertEqual(
            self.run_cli("check", "--name", "Only", "--task-index", "5"), 1
        )

    def test_due_lists_overdue(self):
        self.run_cli("add", "--name", "Late One", "--deadline", "2026-12-01",
                     "--task", "T1", "--task-due", "2026-12-02")
        self.assertEqual(self.run_cli("due", "--days", "7"), 0)

    def test_report_writes_files(self):
        self.run_cli("add", "--name", "Rep", "--task", "T1")
        out = Path(self.tmp.name) / "out"
        self.assertEqual(self.run_cli("report", "--out", str(out)), 0)
        files = sorted(p.name for p in out.iterdir())
        self.assertEqual(len(files), 2)
        self.assertTrue(files[0].endswith(".json"))
        self.assertTrue(files[1].endswith(".md"))
        data = json.loads((out / files[0]).read_text(encoding="utf-8"))
        self.assertEqual(data["total_airdrops"], 1)

    def test_validate_gate_fails_on_secret(self):
        self.run_cli("add", "--name", "Leaky",
                     "--notes", "my seed phrase is abandon ability able")
        # add succeeded (gate is a pre-commit check, not an add blocker)...
        self.assertEqual(self.run_cli("validate"), 0)
        # ...but validate --gate must fail.
        self.assertEqual(self.run_cli("validate", "--gate"), 2)


class TestStatusWorkflow(unittest.TestCase):
    def test_legal_transitions(self):
        legal = [
            ("tracking", "active"), ("tracking", "paused"), ("tracking", "dead"),
            ("active", "paused"), ("active", "ended"), ("active", "claimed"),
            ("active", "dead"),
            ("paused", "active"), ("paused", "ended"), ("paused", "dead"),
            ("ended", "claimed"), ("ended", "dead"),
        ]
        for start, target in legal:
            item = make_airdrop(status=start)
            self.assertTrue(item.set_status(target, TODAY), msg=f"{start}->{target}")
            self.assertEqual(item.status, target)

    def test_illegal_transitions_rejected(self):
        illegal = [
            ("tracking", "claimed"), ("tracking", "ended"),
            ("active", "tracking"),
            ("paused", "claimed"), ("paused", "tracking"),
            ("ended", "active"), ("ended", "tracking"), ("ended", "paused"),
            ("claimed", "active"), ("claimed", "dead"), ("claimed", "tracking"),
            ("dead", "active"), ("dead", "claimed"), ("dead", "tracking"),
        ]
        for start, target in illegal:
            item = make_airdrop(status=start)
            with self.assertRaises(ValidationError, msg=f"{start}->{target}"):
                item.set_status(target, TODAY)

    def test_terminal_states_have_no_next(self):
        self.assertEqual(allowed_transitions("claimed"), ())
        self.assertEqual(allowed_transitions("dead"), ())
        self.assertEqual(
            allowed_transitions("tracking"), ("active", "paused", "dead")
        )

    def test_unknown_status_rejected(self):
        with self.assertRaises(ValidationError):
            make_airdrop(status="tracking").set_status("moon", TODAY)

    def test_same_status_is_noop(self):
        item = make_airdrop(status="tracking")
        log_before = len(item.log)
        self.assertFalse(item.set_status("tracking", TODAY))
        self.assertEqual(item.status, "tracking")
        self.assertEqual(len(item.log), log_before)
        self.assertEqual(item.updated, "2026-12-06")

    def test_change_logs_checkpoint(self):
        item = make_airdrop(status="tracking")
        self.assertTrue(item.set_status("active", TODAY))
        self.assertEqual(item.updated, "2026-12-07")
        self.assertEqual(item.log[-1].date, "2026-12-07")
        self.assertEqual(item.log[-1].text, "status: tracking -> active")

    def test_illegal_move_does_not_mutate(self):
        item = make_airdrop(status="tracking")
        log_before = list(item.log)
        with self.assertRaises(ValidationError):
            item.set_status("claimed", TODAY)
        self.assertEqual(item.status, "tracking")
        self.assertEqual(item.updated, "2026-12-06")
        self.assertEqual(item.log, log_before)


class TestRecordReport(unittest.TestCase):
    def test_build_record_fields(self):
        item = make_airdrop(status="active")
        record = build_record(item, TODAY)
        self.assertEqual(record["name"], "Example Airdrop")
        self.assertEqual(record["status"], "active")
        self.assertEqual(
            record["allowed_next_statuses"],
            ["paused", "ended", "claimed", "dead"],
        )
        self.assertEqual(record["tasks_done"], 1)
        self.assertEqual(record["tasks_total"], 3)
        self.assertEqual(record["progress_pct"], 33)
        self.assertEqual(record["due_tasks"], ["Do daily task"])
        self.assertEqual(len(record["log"]), 1)
        self.assertFalse(record["overdue"])

    def test_render_record_markdown(self):
        item = make_airdrop(status="active")
        text = render_record_markdown(item, TODAY)
        self.assertIn("# Example Airdrop", text)
        self.assertIn("Status: **active**", text)
        self.assertIn("[x] Join waitlist", text)
        self.assertIn("[ ] Do daily task (due 2026-12-09)", text)
        self.assertIn("2026-12-06: Signed up.", text)
        self.assertIn("Next statuses: paused, ended, claimed, dead", text)

    def test_write_record_reports(self):
        with TemporaryDirectory() as tmp:
            item = make_airdrop(status="active")
            paths = write_record_reports(item, TODAY, Path(tmp))
            self.assertEqual(paths["markdown"].name, "record-example-airdrop-2026-12-07.md")
            self.assertEqual(paths["json"].name, "record-example-airdrop-2026-12-07.json")
            data = json.loads(paths["json"].read_text(encoding="utf-8"))
            self.assertEqual(data["name"], "Example Airdrop")
            self.assertEqual(data["status"], "active")


class TestStatusCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.data = str(Path(self.tmp.name) / "airdrops.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        return cli_mod.main(["--data", self.data, *argv])

    def test_status_command_flow(self):
        self.assertEqual(self.run_cli("add", "--name", "Flow2"), 0)
        self.assertEqual(self.run_cli("status", "--name", "Flow2", "--to", "active"), 0)
        item = load_store(Path(self.data)).find("Flow2")
        self.assertEqual(item.status, "active")
        self.assertEqual(item.log[-1].text, "status: tracking -> active")
        # Terminal move, then an illegal move back must fail and not mutate.
        self.assertEqual(self.run_cli("status", "--name", "Flow2", "--to", "claimed"), 0)
        self.assertEqual(self.run_cli("status", "--name", "Flow2", "--to", "active"), 1)
        self.assertEqual(load_store(Path(self.data)).find("Flow2").status, "claimed")
        # Same status is a no-op success.
        self.assertEqual(self.run_cli("status", "--name", "Flow2", "--to", "claimed"), 0)

    def test_status_unknown_name_fails(self):
        # _get raises SystemExit(1) for an unknown name — same as check/log.
        with self.assertRaises(SystemExit) as ctx:
            self.run_cli("status", "--name", "Nope", "--to", "active")
        self.assertEqual(ctx.exception.code, 1)

    def test_report_name_and_format(self):
        self.run_cli("add", "--name", "Solo", "--task", "T1")
        out = Path(self.tmp.name) / "out"
        self.assertEqual(self.run_cli("report", "--name", "Solo", "--out", str(out)), 0)
        files = sorted(p.name for p in out.iterdir())
        self.assertEqual(len(files), 2)
        self.assertTrue(files[0].startswith("record-solo-"))
        data = json.loads((out / files[0]).read_text(encoding="utf-8"))
        self.assertEqual(data["name"], "Solo")
        self.assertEqual(data["status"], "tracking")


class TestOverdueTasks(unittest.TestCase):
    def test_overdue_tasks_only_open_and_past(self):
        item = make_airdrop()
        # "Do daily task" due 2026-12-09 (future), "Join waitlist" done.
        self.assertEqual(item.overdue_tasks(TODAY), [])
        item.tasks.append(Task(title="Late one", due="2026-12-01"))
        item.tasks.append(Task(title="Done late", done=True, due="2026-12-01"))
        self.assertEqual(
            [t.title for t in item.overdue_tasks(TODAY)], ["Late one"]
        )

    def test_overdue_tasks_due_today_not_overdue(self):
        item = make_airdrop()
        item.tasks.append(Task(title="Today", due="2026-12-07"))
        self.assertEqual(item.overdue_tasks(TODAY), [])


class TestExport(unittest.TestCase):
    def setUp(self):
        self.store = Store(
            [
                make_airdrop(),
                make_airdrop(
                    name="Old One",
                    status="ended",
                    deadline="2026-11-01",
                    tasks=[{"title": "Done thing", "done": True}],
                ),
            ]
        )

    def test_sanitize_formula_leaders(self):
        for dangerous in ("=2+2", "+cmd", "-2+3", "@SUM(A1:A2)", "|cmd", "%cmd"):
            self.assertTrue(
                sanitize_csv_cell(dangerous).startswith("'"),
                msg=repr(dangerous),
            )
        # Leading whitespace does not hide a formula.
        self.assertTrue(sanitize_csv_cell("  =2+2").startswith("'"))
        # Ordinary text and non-strings pass through unchanged.
        self.assertEqual(sanitize_csv_cell("points (not guaranteed)"), "points (not guaranteed)")
        self.assertEqual(sanitize_csv_cell("plain"), "plain")
        self.assertEqual(sanitize_csv_cell(""), "")
        self.assertEqual(sanitize_csv_cell(42), 42)
        self.assertEqual(sanitize_csv_cell(None), None)

    def test_airdrop_rows(self):
        rows = build_airdrop_rows(self.store, TODAY)
        self.assertEqual(len(rows), 2)
        self.assertEqual(list(rows[0].keys()), list(AIRDROP_COLUMNS))
        example = rows[0]  # sorted by name: "Example Airdrop" first
        self.assertEqual(example["name"], "Example Airdrop")
        self.assertEqual(example["tasks_done"], 1)
        self.assertEqual(example["tasks_total"], 3)
        self.assertEqual(example["progress_pct"], 33)
        self.assertEqual(example["overdue"], "no")
        old = rows[1]
        self.assertEqual(old["status"], "ended")
        self.assertEqual(old["progress_pct"], 100)
        self.assertEqual(old["overdue"], "no")  # ended: deadline passed, not overdue

    def test_airdrop_rows_overdue_flag(self):
        store = Store([make_airdrop(deadline="2026-12-01")])
        self.assertEqual(build_airdrop_rows(store, TODAY)[0]["overdue"], "yes")

    def test_task_rows(self):
        rows = build_task_rows(self.store, TODAY)
        self.assertEqual(len(rows), 4)
        self.assertEqual(list(rows[0].keys()), list(TASK_COLUMNS))
        self.assertEqual(rows[0]["airdrop"], "Example Airdrop")
        self.assertEqual(rows[0]["task"], "Join waitlist")
        self.assertEqual(rows[0]["done"], "yes")
        self.assertEqual(rows[1]["done"], "no")
        self.assertEqual(rows[1]["due"], "2026-12-09")
        self.assertEqual(rows[1]["overdue"], "no")
        self.assertEqual(rows[3]["airdrop"], "Old One")

    def test_task_rows_overdue_flag(self):
        store = Store([make_airdrop()])
        store.airdrops[0].tasks.append(Task(title="Late", due="2026-12-01"))
        rows = build_task_rows(store, TODAY)
        late = [r for r in rows if r["task"] == "Late"][0]
        self.assertEqual(late["overdue"], "yes")
        self.assertEqual(late["done"], "no")

    def test_render_csv_round_trip(self):
        import csv as csv_mod

        text = render_csv(build_airdrop_rows(self.store, TODAY), AIRDROP_COLUMNS)
        parsed = list(csv_mod.DictReader(text.splitlines()))
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["name"], "Example Airdrop")
        self.assertEqual(parsed[0]["tasks_done"], "1")
        self.assertEqual(parsed[0]["progress_pct"], "33")

    def test_render_csv_escapes_formula(self):
        store = Store([make_airdrop(reward="=2+2")])
        text = render_csv(build_airdrop_rows(store, TODAY), AIRDROP_COLUMNS)
        self.assertIn("'=2+2", text)
        self.assertNotIn("\n=2+2", text)

    def test_write_csv_file(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.csv"
            out = write_csv(build_task_rows(self.store, TODAY), TASK_COLUMNS, path)
            self.assertEqual(out, path)
            self.assertTrue(path.read_text(encoding="utf-8").startswith("airdrop,task,done"))


class TestOverdueListCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.data = str(Path(self.tmp.name) / "airdrops.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        return cli_mod.main(["--data", self.data, *argv])

    def _capture(self, *argv):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = self.run_cli(*argv)
        return code, buf.getvalue()

    def test_list_overdue_only_overdue(self):
        self.run_cli("add", "--name", "Late One", "--deadline", "2026-12-01",
                     "--task", "T1", "--task-due", "2026-12-02")
        future = (date.today() + timedelta(days=30)).isoformat()
        self.run_cli("add", "--name", "Fine One", "--deadline", future)
        self.run_cli("add", "--name", "Task Late", "--task", "T2",
                     "--task-due", "2026-12-03")
        code, out = self._capture("list", "--overdue")
        self.assertEqual(code, 0)
        self.assertIn("Late One", out)
        self.assertIn("deadline overdue by", out)
        self.assertIn("Task Late", out)
        self.assertIn("1 overdue task(s)", out)
        self.assertNotIn("Fine One", out)
        # Most overdue first: Late One (deadline 2026-12-01) before Task Late.
        self.assertLess(out.index("Late One"), out.index("Task Late"))

    def test_list_overdue_empty(self):
        future = (date.today() + timedelta(days=30)).isoformat()
        self.run_cli("add", "--name", "Fine", "--deadline", future)
        code, out = self._capture("list", "--overdue")
        self.assertEqual(code, 0)
        self.assertIn("nothing overdue", out)


class TestExportCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.data = str(Path(self.tmp.name) / "airdrops.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *argv):
        return cli_mod.main(["--data", self.data, *argv])

    def _capture(self, *argv):
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = self.run_cli(*argv)
        return code, buf.getvalue()

    def test_export_stdout_airdrops(self):
        self.run_cli("add", "--name", "Exp", "--task", "T1")
        code, out = self._capture("export")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("name,chain,category,status,url,deadline"))
        self.assertIn("Exp", out)

    def test_export_tasks_and_out_file(self):
        self.run_cli("add", "--name", "Exp2", "--task", "T1", "--task", "T2")
        out_path = Path(self.tmp.name) / "tasks.csv"
        code, out = self._capture("export", "--tasks", "--out", str(out_path))
        self.assertEqual(code, 0)
        self.assertIn("wrote", out)
        self.assertIn("(2 rows)", out)
        text = out_path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("airdrop,task,done,optional,due,overdue"))
        self.assertIn("Exp2,T1,no,no,,no", text)

    def test_export_empty_store(self):
        code, out = self._capture("export")
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), ",".join(AIRDROP_COLUMNS))


if __name__ == "__main__":
    unittest.main()
