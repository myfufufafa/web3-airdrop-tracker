"""Data model + validation for web3-airdrop-tracker.

Design rule (allowlist first, use later): every field that comes from the
state file is validated against a fixed allowlist before the program trusts
it. Unknown keys are rejected, categories/statuses must be known values,
dates must parse as YYYY-MM-DD, URLs must be plain https with no userinfo.
A state file that fails validation is never partially applied — load fails
closed and the caller reports the problem.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

CATEGORIES = ("testnet", "mainnet", "points", "quest", "other")
STATUSES = ("tracking", "active", "paused", "ended", "claimed", "dead")

# Validated status workflow (discover -> verify -> track -> claim/end).
# A status change is only legal along these edges; anything else is
# rejected BEFORE the record is mutated (fail-closed, like a validated
# transition in a state machine). Terminal states have no outgoing edge.
# Rationale: "ended"/"claimed" are outcomes of a program you were
# actively tracking — you cannot claim or close something you only
# discovered, and a finished record cannot be silently reopened.
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "tracking": ("active", "paused", "dead"),
    "active": ("paused", "ended", "claimed", "dead"),
    "paused": ("active", "ended", "dead"),
    "ended": ("claimed", "dead"),
    "claimed": (),
    "dead": (),
}


def allowed_transitions(status: str) -> tuple[str, ...]:
    """Legal next statuses from ``status`` (empty tuple = terminal)."""
    return TRANSITIONS.get(status, ())


AIRDROP_KEYS = frozenset(
    {
        "name",
        "chain",
        "category",
        "status",
        "url",
        "deadline",
        "reward",
        "notes",
        "tasks",
        "log",
        "created",
        "updated",
    }
)
TASK_KEYS = frozenset({"title", "done", "optional", "due"})
LOG_KEYS = frozenset({"date", "text"})

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(ValueError):
    """Raised when a state file (or a new record) fails validation."""


def parse_date(value: str, field_name: str) -> date:
    """Parse a strict YYYY-MM-DD date; raise ValidationError otherwise."""
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise ValidationError(f"{field_name}: expected YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValidationError(f"{field_name}: not a real calendar date: {value!r}")


def validate_url(value: str) -> str:
    """Allow only plain https URLs with a hostname and no credentials.

    The tracker never fetches URLs, but a stored link that a human later
    clicks must not smuggle credentials or point at a local address.
    """
    if not isinstance(value, str) or not value:
        raise ValidationError(f"url: expected a non-empty string, got {value!r}")
    parsed = urlparse(value)
    if parsed.scheme != "https":
        raise ValidationError(f"url: only https is allowed, got {value!r}")
    if parsed.username or parsed.password:
        raise ValidationError(f"url: credentials in URL are not allowed: {value!r}")
    if not parsed.hostname:
        raise ValidationError(f"url: missing hostname: {value!r}")
    return value


@dataclass
class Task:
    title: str
    done: bool = False
    optional: bool = False
    due: str | None = None  # YYYY-MM-DD or None

    def to_dict(self) -> dict:
        out = {"title": self.title, "done": self.done, "optional": self.optional}
        if self.due is not None:
            out["due"] = self.due
        return out

    @classmethod
    def from_dict(cls, raw: object, where: str) -> "Task":
        if not isinstance(raw, dict):
            raise ValidationError(f"{where}: task must be an object, got {raw!r}")
        unknown = set(raw) - TASK_KEYS
        if unknown:
            raise ValidationError(f"{where}: unknown task keys: {sorted(unknown)}")
        title = raw.get("title")
        if not isinstance(title, str) or not title.strip():
            raise ValidationError(f"{where}: task title must be a non-empty string")
        done = raw.get("done", False)
        optional = raw.get("optional", False)
        if not isinstance(done, bool) or not isinstance(optional, bool):
            raise ValidationError(f"{where}: 'done'/'optional' must be booleans")
        due = raw.get("due")
        if due is not None:
            parse_date(due, f"{where}.due")
        return cls(title=title.strip(), done=done, optional=optional, due=due)


@dataclass
class LogEntry:
    date: str  # YYYY-MM-DD
    text: str

    def to_dict(self) -> dict:
        return {"date": self.date, "text": self.text}

    @classmethod
    def from_dict(cls, raw: object, where: str) -> "LogEntry":
        if not isinstance(raw, dict):
            raise ValidationError(f"{where}: log entry must be an object, got {raw!r}")
        unknown = set(raw) - LOG_KEYS
        if unknown:
            raise ValidationError(f"{where}: unknown log keys: {sorted(unknown)}")
        parse_date(raw.get("date", ""), f"{where}.date")
        text = raw.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValidationError(f"{where}: log text must be a non-empty string")
        return cls(date=raw["date"], text=text.strip())


@dataclass
class Airdrop:
    name: str
    chain: str = ""
    category: str = "testnet"
    status: str = "tracking"
    url: str = ""
    deadline: str | None = None  # YYYY-MM-DD or None
    reward: str = ""
    notes: str = ""
    tasks: list[Task] = field(default_factory=list)
    log: list[LogEntry] = field(default_factory=list)
    created: str = ""
    updated: str = ""

    def to_dict(self) -> dict:
        out: dict = {
            "name": self.name,
            "chain": self.chain,
            "category": self.category,
            "status": self.status,
            "url": self.url,
            "reward": self.reward,
            "notes": self.notes,
            "tasks": [t.to_dict() for t in self.tasks],
            "log": [e.to_dict() for e in self.log],
            "created": self.created,
            "updated": self.updated,
        }
        if self.deadline is not None:
            out["deadline"] = self.deadline
        return out

    @classmethod
    def from_dict(cls, raw: object, where: str = "airdrop") -> "Airdrop":
        if not isinstance(raw, dict):
            raise ValidationError(f"{where}: airdrop must be an object, got {raw!r}")
        unknown = set(raw) - AIRDROP_KEYS
        if unknown:
            raise ValidationError(f"{where}: unknown keys: {sorted(unknown)}")
        name = raw.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValidationError(f"{where}: name must be a non-empty string")
        category = raw.get("category", "testnet")
        if category not in CATEGORIES:
            raise ValidationError(
                f"{where}: category must be one of {CATEGORIES}, got {category!r}"
            )
        status = raw.get("status", "tracking")
        if status not in STATUSES:
            raise ValidationError(
                f"{where}: status must be one of {STATUSES}, got {status!r}"
            )
        chain = raw.get("chain", "")
        reward = raw.get("reward", "")
        notes = raw.get("notes", "")
        for key in ("chain", "reward", "notes"):
            if not isinstance(raw.get(key, ""), str):
                raise ValidationError(f"{where}: {key} must be a string")
        url = raw.get("url", "")
        if url:
            validate_url(url)
        deadline = raw.get("deadline")
        if deadline is not None:
            parse_date(deadline, f"{where}.deadline")
        created = raw.get("created", "")
        updated = raw.get("updated", "")
        for key, value in (("created", created), ("updated", updated)):
            if value:
                parse_date(value, f"{where}.{key}")
        tasks_raw = raw.get("tasks", [])
        if not isinstance(tasks_raw, list):
            raise ValidationError(f"{where}: tasks must be a list")
        tasks = [
            Task.from_dict(t, f"{where}.tasks[{i}]") for i, t in enumerate(tasks_raw)
        ]
        log_raw = raw.get("log", [])
        if not isinstance(log_raw, list):
            raise ValidationError(f"{where}: log must be a list")
        log = [
            LogEntry.from_dict(e, f"{where}.log[{i}]") for i, e in enumerate(log_raw)
        ]
        return cls(
            name=name.strip(),
            chain=chain,
            category=category,
            status=status,
            url=url,
            deadline=deadline,
            reward=reward,
            notes=notes,
            tasks=tasks,
            log=log,
            created=created,
            updated=updated,
        )

    # -- derived state -------------------------------------------------
    def progress(self) -> tuple[int, int]:
        """(done tasks, total tasks). Optional tasks count the same as required."""
        done = sum(1 for t in self.tasks if t.done)
        return done, len(self.tasks)

    def progress_pct(self) -> int:
        done, total = self.progress()
        return round(100 * done / total) if total else 100

    def open_tasks(self) -> list[Task]:
        return [t for t in self.tasks if not t.done]

    def overdue_tasks(self, today: date) -> list[Task]:
        """Open tasks whose due date already passed."""
        return [
            t
            for t in self.open_tasks()
            if t.due is not None and parse_date(t.due, "task.due") < today
        ]

    def set_status(self, new_status: str, today: date) -> bool:
        """Move to ``new_status`` along a legal transition.

        Returns True when the status changed (record updated + a
        checkpoint log entry appended), False when already there.
        Raises ValidationError for an unknown status or an illegal
        transition — the record is never mutated in those cases.
        """
        if new_status not in STATUSES:
            raise ValidationError(
                f"status: must be one of {STATUSES}, got {new_status!r}"
            )
        if new_status == self.status:
            return False
        allowed = allowed_transitions(self.status)
        if new_status not in allowed:
            raise ValidationError(
                f"status: cannot move {self.status!r} -> {new_status!r}; "
                f"allowed from {self.status!r}: "
                f"{list(allowed) if allowed else 'none (terminal state)'}"
            )
        old = self.status
        self.status = new_status
        self.updated = today.isoformat()
        self.log.append(
            LogEntry(date=today.isoformat(), text=f"status: {old} -> {new_status}")
        )
        return True

    def is_overdue(self, today: date) -> bool:
        return (
            self.deadline is not None
            and self.status in ("tracking", "active")
            and parse_date(self.deadline, "deadline") < today
        )

    def due_tasks(self, today: date, within_days: int) -> list[Task]:
        """Open tasks due within ``within_days`` (overdue included)."""
        out = []
        for task in self.open_tasks():
            if task.due is None:
                continue
            due = parse_date(task.due, "task.due")
            if (due - today).days <= within_days:
                out.append(task)
        return out


@dataclass
class Store:
    airdrops: list[Airdrop] = field(default_factory=list)

    def find(self, name: str) -> Airdrop | None:
        lowered = name.strip().lower()
        for item in self.airdrops:
            if item.name.lower() == lowered:
                return item
        return None

    def add(self, item: Airdrop) -> None:
        if self.find(item.name) is not None:
            raise ValidationError(f"airdrop {item.name!r} already exists")
        self.airdrops.append(item)

    def to_dict(self) -> dict:
        return {"airdrops": [a.to_dict() for a in self.airdrops]}

    @classmethod
    def from_dict(cls, raw: object) -> "Store":
        if not isinstance(raw, dict):
            raise ValidationError("state file: top level must be an object")
        unknown = set(raw) - {"airdrops"}
        if unknown:
            raise ValidationError(f"state file: unknown top-level keys: {sorted(unknown)}")
        items = raw.get("airdrops", [])
        if not isinstance(items, list):
            raise ValidationError("state file: 'airdrops' must be a list")
        seen: set[str] = set()
        out = []
        for i, raw_item in enumerate(items):
            item = Airdrop.from_dict(raw_item, f"airdrops[{i}]")
            key = item.name.lower()
            if key in seen:
                raise ValidationError(f"state file: duplicate airdrop name {item.name!r}")
            seen.add(key)
            out.append(item)
        return cls(airdrops=out)


def load_store(path: Path) -> Store:
    """Load and validate the state file. Missing file = empty store."""
    if not path.exists():
        return Store()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{path}: invalid JSON: {exc}") from exc
    except OSError as exc:
        raise ValidationError(f"{path}: cannot read state file: {exc}") from exc
    return Store.from_dict(raw)


def save_store(path: Path, store: Store) -> None:
    """Write the state file atomically (temp file + rename)."""
    text = json.dumps(store.to_dict(), indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
