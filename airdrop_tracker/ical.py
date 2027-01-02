"""Deterministic iCalendar (RFC 5545) export of deadlines and due tasks.

Design rules:

- **Same input, same bytes.** Given the same store and the same stamp,
  the output is byte-identical: events are sorted by (date, kind, name,
  title), UIDs are a stable hash of the event identity (never random,
  never time-based), and property order is fixed. Re-importing an
  updated export therefore updates the same calendar events instead of
  duplicating them. This is the deterministic-rendering discipline:
  render is a pure function of the record, like a frame rendered from a
  fixed timeline.
- **All-day events.** Deadlines and due dates are calendar dates, not
  instants, so they render as ``DTSTART;VALUE=DATE`` with ``DTEND`` the
  following day (exclusive, per RFC 5545) — no timezone guessing.
- **Scoped disclosure.** Only what a calendar needs leaves the store:
  name, status, category, chain, reward note, official URL. Free-text
  ``notes`` and the checkpoint log are excluded unless the caller
  explicitly asks (``include_notes=True``), because an .ics file is
  usually imported into a third-party calendar service.
- **Finished work stays out.** Ended/claimed/dead records and done
  tasks produce no events by default; both can be opted back in.

Escaping and line folding follow RFC 5545 §3.1/§3.3.11: backslash,
semicolon, comma and newlines are escaped in TEXT values, control
characters are dropped, lines are folded at 75 octets (UTF-8 safe, so
a multi-byte character is never split), and lines end with CRLF.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .model import Store, parse_date

# Statuses whose dates still matter on a calendar. Terminal/closed
# records (ended, claimed, dead) are history, not appointments.
LIVE_STATUSES = ("tracking", "active", "paused")

UID_DOMAIN = "web3-airdrop-tracker"
PRODID = "-//myfufufafa//web3-airdrop-tracker//EN"
CALNAME = "Airdrop deadlines"


@dataclass(frozen=True)
class CalendarEvent:
    kind: str  # "deadline" | "task"
    when: date
    airdrop: str
    title: str  # task title, or "" for a deadline event
    summary: str
    description: str
    url: str = ""
    repeat_days: int | None = None  # recurring task: RRULE interval
    repeat_until: date | None = None  # program deadline caps the rule

    @property
    def uid(self) -> str:
        identity = "\x1f".join(
            [self.kind, self.airdrop.lower(), self.title, self.when.isoformat()]
        )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32]
        return f"{digest}@{UID_DOMAIN}"


def build_events(
    store: Store,
    *,
    include_done: bool = False,
    include_closed: bool = False,
    include_notes: bool = False,
) -> list[CalendarEvent]:
    """Collect calendar events from the store, in deterministic order.

    Duplicate task titles with the same due date inside one record are
    kept as separate events; their UIDs are disambiguated by occurrence
    (see ``render_ical``), never by randomness.
    """
    events: list[CalendarEvent] = []
    for item in store.airdrops:
        if not include_closed and item.status not in LIVE_STATUSES:
            continue
        meta = [f"Status: {item.status}", f"Category: {item.category}"]
        if item.chain:
            meta.append(f"Chain: {item.chain}")
        if item.reward:
            meta.append(f"Reward note: {item.reward}")
        if include_notes and item.notes:
            meta.append(f"Notes: {item.notes}")
        description = "\n".join(meta)
        if item.deadline is not None:
            events.append(
                CalendarEvent(
                    kind="deadline",
                    when=parse_date(item.deadline, "deadline"),
                    airdrop=item.name,
                    title="",
                    summary=f"[deadline] {item.name}",
                    description=description,
                    url=item.url,
                )
            )
        for task in item.tasks:
            if task.due is None or (task.done and not include_done):
                continue
            events.append(
                CalendarEvent(
                    kind="task",
                    when=parse_date(task.due, "task.due"),
                    airdrop=item.name,
                    title=task.title,
                    summary=f"[task] {item.name}: {task.title}",
                    description=description,
                    url=item.url,
                    repeat_days=task.repeat_days,
                    repeat_until=(
                        parse_date(item.deadline, "deadline")
                        if task.recurring and item.deadline
                        else None
                    ),
                )
            )
    # Deadlines before tasks on the same day; then name, then title.
    events.sort(
        key=lambda e: (
            e.when,
            0 if e.kind == "deadline" else 1,
            e.airdrop.lower(),
            e.title.lower(),
        )
    )
    return events


def escape_text(value: str) -> str:
    """Escape a TEXT value per RFC 5545 §3.3.11; drop control chars."""
    out = []
    for ch in value:
        if ch == "\\":
            out.append("\\\\")
        elif ch == ";":
            out.append("\\;")
        elif ch == ",":
            out.append("\\,")
        elif ch in ("\r", "\n"):
            out.append("\\n")
        elif ord(ch) < 0x20 or ord(ch) == 0x7F:
            continue  # control characters have no place in a calendar
        else:
            out.append(ch)
    return "".join(out)


def fold_line(line: str, limit: int = 75) -> list[str]:
    """Fold one logical line into physical lines of at most ``limit``
    octets. Continuation lines start with one space (counted in the
    limit); a multi-byte UTF-8 character is never split."""
    physical: list[str] = []
    current = ""
    current_octets = 0
    budget = limit
    for ch in line:
        width = len(ch.encode("utf-8"))
        if current_octets + width > budget:
            physical.append(current)
            current = " " + ch
            current_octets = 1 + width
            budget = limit
        else:
            current += ch
            current_octets += width
    physical.append(current)
    return physical


def _format_stamp(stamp: date) -> str:
    """DTSTAMP for a date stamp: midnight UTC, fixed and reproducible."""
    return stamp.strftime("%Y%m%dT000000Z")


def render_ical(
    events: list[CalendarEvent],
    stamp: date,
    *,
    remind_days: int | None = None,
) -> str:
    """Render events as an iCalendar document (CRLF line endings).

    ``remind_days`` adds a display alarm that many days before each
    event (0 = at start of day). Pure function of (events, stamp,
    remind_days) — identical inputs render identical bytes.
    """
    if remind_days is not None and remind_days < 0:
        raise ValueError("remind_days must be >= 0")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        f"X-WR-CALNAME:{escape_text(CALNAME)}",
    ]
    seen_uids: dict[str, int] = {}
    for event in events:
        uid = event.uid
        occurrence = seen_uids.get(uid, 0)
        seen_uids[uid] = occurrence + 1
        if occurrence:
            # Same identity twice (duplicate task title + due date):
            # stable suffix by occurrence order, still deterministic.
            local, _, domain = uid.partition("@")
            uid = f"{local}-{occurrence + 1}@{domain}"
        lines += [
            "BEGIN:VEVENT",
            f"UID:{uid}",
            f"DTSTAMP:{_format_stamp(stamp)}",
            f"DTSTART;VALUE=DATE:{event.when.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(event.when + timedelta(days=1)).strftime('%Y%m%d')}",
            f"SUMMARY:{escape_text(event.summary)}",
            f"DESCRIPTION:{escape_text(event.description)}",
        ]
        if event.repeat_days is not None:
            rrule = f"RRULE:FREQ=DAILY;INTERVAL={event.repeat_days}"
            if event.repeat_until is not None:
                rrule += f";UNTIL={event.repeat_until.strftime('%Y%m%d')}"
            lines.append(rrule)
        if event.url:
            lines.append(f"URL:{event.url}")
        lines.append(f"CATEGORIES:{event.kind.upper()}")
        if remind_days is not None:
            lines += [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"DESCRIPTION:{escape_text(event.summary)}",
                f"TRIGGER:-P{remind_days}D" if remind_days else "TRIGGER:PT0S",
                "END:VALARM",
            ]
        lines.append("END:VEVENT")
    lines.append("END:VCALENDAR")
    physical: list[str] = []
    for line in lines:
        physical.extend(fold_line(line))
    return "\r\n".join(physical) + "\r\n"


def write_ical(text: str, path: Path) -> Path:
    """Write the calendar file atomically (temp file + rename), bytes
    exactly as rendered (no newline translation)."""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(text.encode("utf-8"))
    tmp.replace(path)
    return path
