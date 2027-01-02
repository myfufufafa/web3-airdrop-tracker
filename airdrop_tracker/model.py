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
from datetime import date, timedelta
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
TASK_KEYS = frozenset({"title", "done", "optional", "due", "repeat_days", "last_done"})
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
    # Recurring task (daily faucet, weekly swap): completing it does not
    # close it — it records ``last_done`` and schedules the next
    # occurrence ``repeat_days`` after the completion date. Scheduling
    # from completion (not from the missed due date) means a long gap
    # never produces a catch-up pile of overdue occurrences: one
    # completion, one next run. A recurring task is therefore never
    # ``done``; that combination is a contradiction and rejected.
    repeat_days: int | None = None
    last_done: str | None = None  # YYYY-MM-DD of last completion

    @property
    def recurring(self) -> bool:
        return self.repeat_days is not None

    def to_dict(self) -> dict:
        out = {"title": self.title, "done": self.done, "optional": self.optional}
        if self.due is not None:
            out["due"] = self.due
        if self.repeat_days is not None:
            out["repeat_days"] = self.repeat_days
        if self.last_done is not None:
            out["last_done"] = self.last_done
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
        repeat_days = raw.get("repeat_days")
        if repeat_days is not None:
            if (
                isinstance(repeat_days, bool)
                or not isinstance(repeat_days, int)
                or not 1 <= repeat_days <= 365
            ):
                raise ValidationError(
                    f"{where}: 'repeat_days' must be an integer 1..365, "
                    f"got {repeat_days!r}"
                )
            if done:
                raise ValidationError(
                    f"{where}: a recurring task (repeat_days set) cannot be "
                    f"'done' — completing it schedules the next occurrence"
                )
        last_done = raw.get("last_done")
        if last_done is not None:
            parse_date(last_done, f"{where}.last_done")
            if repeat_days is None:
                raise ValidationError(
                    f"{where}: 'last_done' only applies to a recurring "
                    f"task (set 'repeat_days')"
                )
        return cls(
            title=title.strip(),
            done=done,
            optional=optional,
            due=due,
            repeat_days=repeat_days,
            last_done=last_done,
        )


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
        """(done, total) over one-shot tasks only.

        Optional tasks count the same as required. Recurring tasks are
        excluded from both numbers: they are never finished, so counting
        them would cap progress below 100% forever and hide whether the
        one-shot checklist is actually complete.
        """
        one_shot = [t for t in self.tasks if not t.recurring]
        done = sum(1 for t in one_shot if t.done)
        return done, len(one_shot)

    def complete_task(self, task: Task, today: date) -> str | None:
        """Mark ``task`` done; return the next due date if it recurs.

        One-shot: ``done`` becomes True, returns None. Recurring:
        ``last_done`` is today, ``due`` moves to today + repeat_days
        (from completion, so missed occurrences never pile up), the
        task stays open, and a checkpoint log entry records the run.
        """
        self.updated = today.isoformat()
        if not task.recurring:
            task.done = True
            return None
        task.last_done = today.isoformat()
        task.due = (today + timedelta(days=task.repeat_days)).isoformat()
        self.log.append(
            LogEntry(
                date=today.isoformat(),
                text=f"task repeated: {task.title!r} done, next due {task.due}",
            )
        )
        return task.due

    def undo_task(self, task: Task, today: date) -> bool:
        """Reverse the last completion. False when there is none to undo.

        One-shot: reopens a done task. Recurring: restores the
        occurrence that was completed (due = last_done, last_done
        cleared) and logs the reversal — only the most recent run can
        be undone, earlier runs are history.
        """
        if task.recurring:
            if task.last_done is None:
                return False
            task.due = task.last_done
            task.last_done = None
            self.updated = today.isoformat()
            self.log.append(
                LogEntry(
                    date=today.isoformat(),
                    text=f"task repeat undone: {task.title!r}, due {task.due}",
                )
            )
            return True
        if not task.done:
            return False
        task.done = False
        self.updated = today.isoformat()
        return True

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
