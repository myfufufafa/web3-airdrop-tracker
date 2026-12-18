"""Offline tests for the deterministic iCalendar export (v0.5.0)."""

import tempfile
import unittest
from datetime import date
from pathlib import Path

from airdrop_tracker import cli
from airdrop_tracker.ical import (
    build_events,
    escape_text,
    fold_line,
    render_ical,
    write_ical,
)
from airdrop_tracker.model import Airdrop, Store, Task

STAMP = date(2026, 12, 18)


def sample_store() -> Store:
    return Store(
        airdrops=[
            Airdrop(
                name="Alpha (fictional)",
                chain="ExampleChain",
                category="testnet",
                status="active",
                url="https://example.org/alpha",
                deadline="2026-12-31",
                reward="points",
                notes="private note that must not leak by default",
                tasks=[
                    Task(title="Do one test swap", due="2026-12-10"),
                    Task(title="Already done", done=True, due="2026-12-09"),
                    Task(title="No due date"),
                ],
            ),
            Airdrop(
                name="Closed One",
                status="claimed",
                deadline="2026-12-20",
                tasks=[Task(title="Old task", due="2026-12-19")],
            ),
            Airdrop(name="Paused One", status="paused", deadline="2027-01-05"),
        ]
    )


class BuildEventsTests(unittest.TestCase):
    def test_deadline_and_open_task_only_by_default(self):
        events = build_events(sample_store())
        self.assertEqual(
            [(e.kind, e.airdrop) for e in events],
            [("task", "Alpha (fictional)"), ("deadline", "Alpha (fictional)"),
             ("deadline", "Paused One")],
        )

    def test_include_done_and_closed_opt_in(self):
        events = build_events(sample_store(), include_done=True, include_closed=True)
        kinds = [(e.kind, e.title or e.airdrop) for e in events]
        self.assertIn(("task", "Already done"), kinds)
        self.assertIn(("deadline", "Closed One"), kinds)
        self.assertIn(("task", "Old task"), kinds)

    def test_notes_excluded_by_default_included_on_request(self):
        default = build_events(sample_store())[0].description
        self.assertNotIn("private note", default)
        with_notes = build_events(sample_store(), include_notes=True)[0].description
        self.assertIn("private note", with_notes)

    def test_same_day_deadline_before_task_then_name(self):
        store = Store(airdrops=[
            Airdrop(name="Beta", status="active", deadline="2026-12-31",
                    tasks=[Task(title="B task", due="2026-12-31")]),
            Airdrop(name="alpha", status="active", deadline="2026-12-31"),
        ])
        events = build_events(store)
        self.assertEqual(
            [(e.kind, e.airdrop) for e in events],
            [("deadline", "alpha"), ("deadline", "Beta"), ("task", "Beta")],
        )

    def test_empty_store_no_events(self):
        self.assertEqual(build_events(Store()), [])


class EscapeAndFoldTests(unittest.TestCase):
    def test_escape_text_rfc5545(self):
        self.assertEqual(
            escape_text("a;b,c\\d\ne\rf\x01g\x7fh"),
            "a\\;b\\,c\\\\d\\ne\\nfgh",
        )

    def test_fold_line_limit_and_continuation(self):
        folded = fold_line("SUMMARY:" + "x" * 200)
        self.assertTrue(all(len(line.encode()) <= 75 for line in folded))
        self.assertTrue(all(line.startswith(" ") for line in folded[1:]))
        # Unfolding restores the logical line.
        self.assertEqual(
            folded[0] + "".join(line[1:] for line in folded[1:]),
            "SUMMARY:" + "x" * 200,
        )

    def test_fold_never_splits_multibyte(self):
        line = "SUMMARY:" + "é" * 80  # 2 octets each
        folded = fold_line(line)
        for physical in folded:
            self.assertLessEqual(len(physical.encode("utf-8")), 75)
            physical.encode("utf-8").decode("utf-8")  # no split char
        self.assertEqual(
            folded[0] + "".join(p[1:] for p in folded[1:]), line
        )

    def test_short_line_unfolded(self):
        self.assertEqual(fold_line("BEGIN:VEVENT"), ["BEGIN:VEVENT"])


class RenderTests(unittest.TestCase):
    def test_deterministic_same_input_same_bytes(self):
        events = build_events(sample_store())
        first = render_ical(events, STAMP, remind_days=1)
        second = render_ical(build_events(sample_store()), STAMP, remind_days=1)
        self.assertEqual(first, second)

    def test_crlf_and_all_day_dates(self):
        text = render_ical(build_events(sample_store()), STAMP)
        self.assertIn("\r\n", text)
        self.assertNotIn("\n", text.replace("\r\n", ""))
        self.assertIn("DTSTART;VALUE=DATE:20261231\r\n", text)
        self.assertIn("DTEND;VALUE=DATE:20270101\r\n", text)  # exclusive next day
        self.assertIn("DTSTAMP:20261218T000000Z\r\n", text)
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))

    def test_uid_stable_and_unique_for_duplicates(self):
        store = Store(airdrops=[
            Airdrop(name="Dup", status="active", tasks=[
                Task(title="Same", due="2026-12-10"),
                Task(title="Same", due="2026-12-10"),
            ]),
        ])
        text = render_ical(build_events(store), STAMP)
        uids = [l[4:] for l in text.split("\r\n") if l.startswith("UID:")]
        self.assertEqual(len(uids), 2)
        self.assertNotEqual(uids[0], uids[1])
        self.assertTrue(uids[1].split("@")[0].endswith("-2"))
        # Re-render: identical UIDs (re-import updates, not duplicates).
        again = render_ical(build_events(store), STAMP)
        self.assertEqual(text, again)

    def test_reminder_alarm(self):
        events = build_events(sample_store())
        self.assertIn("TRIGGER:-P3D", render_ical(events, STAMP, remind_days=3))
        self.assertIn("TRIGGER:PT0S", render_ical(events, STAMP, remind_days=0))
        self.assertNotIn("VALARM", render_ical(events, STAMP))
        with self.assertRaises(ValueError):
            render_ical(events, STAMP, remind_days=-1)

    def test_summary_escaped_and_url_present(self):
        store = Store(airdrops=[
            Airdrop(name="Weird; Name, Inc.", status="active",
                    url="https://example.org/x", deadline="2026-12-31"),
        ])
        text = render_ical(build_events(store), STAMP)
        self.assertIn("SUMMARY:[deadline] Weird\\; Name\\, Inc.", text)
        self.assertIn("URL:https://example.org/x", text)

    def test_write_ical_exact_bytes(self):
        text = render_ical(build_events(sample_store()), STAMP)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_ical(text, Path(tmp) / "cal.ics")
            self.assertEqual(path.read_bytes(), text.encode("utf-8"))


class CliCalendarTests(unittest.TestCase):
    def test_cli_calendar_out_and_bad_args(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "airdrops.json"
            out = Path(tmp) / "cal.ics"
            from airdrop_tracker.model import save_store
            save_store(data, sample_store())
            rc = cli.main(["--data", str(data), "calendar", "--out", str(out),
                           "--stamp", "2026-12-18", "--remind-days", "1"])
            self.assertEqual(rc, 0)
            text = out.read_bytes().decode("utf-8")
            self.assertEqual(text.count("BEGIN:VEVENT"), 3)
            self.assertNotIn("private note", text)
            # Bad stamp / negative reminder are usage errors, not tracebacks.
            self.assertEqual(
                cli.main(["--data", str(data), "calendar", "--stamp", "18-12-2026"]), 1)
            self.assertEqual(
                cli.main(["--data", str(data), "calendar", "--remind-days", "-2"]), 1)


if __name__ == "__main__":
    unittest.main()
