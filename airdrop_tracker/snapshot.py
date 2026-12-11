"""Dated snapshots of the tracker store + run-to-run comparison.

Pattern (written from scratch, own words): a snapshot is a *retained*
observation — the whole store frozen at one date — and ``compare`` is the
*reflection* over two observations: what was added, removed, changed, or
completed between them. The shape is inspired by the retain/recall/reflect
operations of ``hindsightai/hindsight`` (MIT): retain the state, recall it
later by date/label, reflect on the difference. Nothing here is copied
from that project — snapshots are plain validated JSON files, diffing is a
deterministic name/title match, and the whole module stays offline and
stdlib-only like the rest of the tracker.

Rules:
- Snapshot files live in a directory (default ``snapshots/``), one file per
  snapshot: ``snapshot-YYYY-MM-DD.json`` or
  ``snapshot-YYYY-MM-DD-<label-slug>.json``.
- A snapshot never overwrites an existing file — history is append-only.
- Loading a snapshot validates it the same way a state file is validated
  (unknown keys rejected, dates must be real, airdrops must pass the
  normal model validation). A bad snapshot fails closed.
- Diff matches airdrops by name (case-insensitive, like ``Store.find``)
  and tasks by exact title. Duplicate task titles inside one airdrop are
  treated as one title (first occurrence wins).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .model import Store, ValidationError, parse_date

SNAPSHOT_KEYS = frozenset({"date", "label", "airdrops"})

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_LABEL_MAX = 40


def slugify_label(label: str) -> str:
    """Turn a free-text label into a safe filename slug (max 40 chars)."""
    slug = _SLUG_RE.sub("-", label.strip().lower()).strip("-")
    while "--" in slug:
        slug = slug.replace("--", "-")
    return slug[:_LABEL_MAX].strip("-")


def snapshot_filename(when: date, label: str = "") -> str:
    """File name for a snapshot: ``snapshot-YYYY-MM-DD[-<slug>].json``."""
    base = f"snapshot-{when.isoformat()}"
    slug = slugify_label(label)
    if slug:
        base += f"-{slug}"
    return base + ".json"


@dataclass
class Snapshot:
    when: date
    label: str
    store: Store

    def to_dict(self) -> dict:
        out: dict = {"date": self.when.isoformat(), "airdrops": self.store.to_dict()["airdrops"]}
        if self.label:
            out["label"] = self.label
        return out

    @classmethod
    def from_dict(cls, raw: object, where: str = "snapshot") -> "Snapshot":
        if not isinstance(raw, dict):
            raise ValidationError(f"{where}: snapshot must be an object, got {raw!r}")
        unknown = set(raw) - SNAPSHOT_KEYS
        if unknown:
            raise ValidationError(f"{where}: unknown keys: {sorted(unknown)}")
        when = parse_date(raw.get("date", ""), f"{where}.date")
        label = raw.get("label", "")
        if not isinstance(label, str):
            raise ValidationError(f"{where}: label must be a string")
        store = Store.from_dict({"airdrops": raw.get("airdrops", [])})
        return cls(when=when, label=label, store=store)


def take_snapshot(store: Store, when: date, label: str = "") -> Snapshot:
    """Freeze a copy of ``store`` as it is at ``when``.

    The store is round-tripped through its validated dict form, so the
    snapshot holds an independent copy — later edits to the live store
    never rewrite history.
    """
    frozen = Store.from_dict(store.to_dict())
    return Snapshot(when=when, label=label.strip(), store=frozen)


def save_snapshot(directory: Path, snapshot: Snapshot) -> Path:
    """Write a snapshot atomically; refuse to overwrite an existing one."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / snapshot_filename(snapshot.when, snapshot.label)
    if path.exists():
        raise ValidationError(
            f"snapshot already exists: {path} "
            "(history is append-only — use a different --label)"
        )
    text = json.dumps(snapshot.to_dict(), indent=2, ensure_ascii=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
    return path


def load_snapshot(path: Path) -> Snapshot:
    """Load and validate a snapshot file (fail-closed like a state file)."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValidationError(f"{path}: invalid JSON: {exc}") from exc
    except OSError as exc:
        raise ValidationError(f"{path}: cannot read snapshot: {exc}") from exc
    return Snapshot.from_dict(raw, where=str(path))


def list_snapshots(directory: Path) -> list[tuple[Path, Snapshot]]:
    """All snapshots in ``directory``, oldest first (by date, then by
    file creation time within the same date, then by name).

    Missing directory = no snapshots. A file that fails validation is
    reported, not silently skipped — a corrupt snapshot is a finding,
    not an absence.
    """
    if not directory.exists():
        return []
    out: list[tuple[Path, Snapshot]] = []
    for path in sorted(directory.glob("snapshot-*.json")):
        out.append((path, load_snapshot(path)))
    # Chronological order: by snapshot date, then by file creation time
    # (same-day snapshots: the file written first is the older one), then
    # by name as a final deterministic tiebreaker.
    out.sort(key=lambda item: (item[1].when, item[0].stat().st_mtime_ns, item[0].name))
    return out


def _tasks_by_title(airdrop) -> dict[str, object]:
    seen: dict[str, object] = {}
    for task in airdrop.tasks:
        seen.setdefault(task.title, task)
    return seen


def diff_snapshots(old: Snapshot, new: Snapshot) -> dict:
    """Deterministic diff between two snapshots (old -> new).

    Every list is sorted by name/title so the output is stable across
    runs. Key order inside each entry is fixed.
    """
    old_by_name = {a.name.lower(): a for a in old.store.airdrops}
    new_by_name = {a.name.lower(): a for a in new.store.airdrops}

    added = sorted(
        (a.name for key, a in new_by_name.items() if key not in old_by_name),
        key=str.lower,
    )
    removed = sorted(
        (a.name for key, a in old_by_name.items() if key not in new_by_name),
        key=str.lower,
    )

    status_changed = []
    tasks_done = []
    tasks_reopened = []
    tasks_added = []
    tasks_removed = []
    deadline_changed = []

    for key in sorted(set(old_by_name) & set(new_by_name), key=str.lower):
        old_a, new_a = old_by_name[key], new_by_name[key]
        if old_a.status != new_a.status:
            status_changed.append(
                {"name": new_a.name, "old": old_a.status, "new": new_a.status}
            )
        if old_a.deadline != new_a.deadline:
            deadline_changed.append(
                {"name": new_a.name, "old": old_a.deadline, "new": new_a.deadline}
            )
        old_tasks = _tasks_by_title(old_a)
        new_tasks = _tasks_by_title(new_a)
        for title in sorted(set(new_tasks) - set(old_tasks)):
            tasks_added.append({"airdrop": new_a.name, "task": title})
        for title in sorted(set(old_tasks) - set(new_tasks)):
            tasks_removed.append({"airdrop": new_a.name, "task": title})
        for title in sorted(set(old_tasks) & set(new_tasks)):
            was_done = old_tasks[title].done  # type: ignore[attr-defined]
            is_done = new_tasks[title].done  # type: ignore[attr-defined]
            if not was_done and is_done:
                tasks_done.append({"airdrop": new_a.name, "task": title})
            elif was_done and not is_done:
                tasks_reopened.append({"airdrop": new_a.name, "task": title})

    return {
        "old": old.when.isoformat(),
        "new": new.when.isoformat(),
        "added": added,
        "removed": removed,
        "status_changed": status_changed,
        "deadline_changed": deadline_changed,
        "tasks_done": tasks_done,
        "tasks_reopened": tasks_reopened,
        "tasks_added": tasks_added,
        "tasks_removed": tasks_removed,
    }


def diff_is_empty(diff: dict) -> bool:
    """True when two snapshots describe the same tracked state."""
    return not any(
        diff[key]
        for key in (
            "added",
            "removed",
            "status_changed",
            "deadline_changed",
            "tasks_done",
            "tasks_reopened",
            "tasks_added",
            "tasks_removed",
        )
    )


def render_diff_markdown(diff: dict, old_ref: str, new_ref: str) -> str:
    """Human-readable diff: one section per change class, stable order."""
    lines = [f"# Snapshot diff: {old_ref} → {new_ref}", ""]
    if diff_is_empty(diff):
        lines.append("No changes — the tracked state is identical.")
        return "\n".join(lines) + "\n"

    def _section(title: str, entries: list, fmt) -> None:
        if not entries:
            return
        lines.append(f"## {title} ({len(entries)})")
        lines.extend(f"- {fmt(e)}" for e in entries)
        lines.append("")

    _section("Added", diff["added"], lambda name: name)
    _section("Removed", diff["removed"], lambda name: name)
    _section(
        "Status changed",
        diff["status_changed"],
        lambda e: f"{e['name']}: {e['old']} → {e['new']}",
    )
    _section(
        "Deadline changed",
        diff["deadline_changed"],
        lambda e: f"{e['name']}: {e['old']} → {e['new']}",
    )
    _section(
        "Tasks completed",
        diff["tasks_done"],
        lambda e: f"{e['airdrop']} — {e['task']}",
    )
    _section(
        "Tasks reopened",
        diff["tasks_reopened"],
        lambda e: f"{e['airdrop']} — {e['task']}",
    )
    _section(
        "Tasks added",
        diff["tasks_added"],
        lambda e: f"{e['airdrop']} — {e['task']}",
    )
    _section(
        "Tasks removed",
        diff["tasks_removed"],
        lambda e: f"{e['airdrop']} — {e['task']}",
    )
    return "\n".join(lines).rstrip() + "\n"
