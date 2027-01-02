"""CSV export for web3-airdrop-tracker.

One row per airdrop (default) or one row per task (``--tasks``), so the
tracker state can be opened in a spreadsheet or fed to another tool
without hand-copying values.

Defensive note — CSV formula injection: a cell that starts with ``=``,
``+``, ``-``, ``@``, ``|`` or ``%`` is treated as a formula by most
spreadsheets when the file is opened. Tracker fields are free text you
typed (names, notes, reward text), so a value that *looks* like a formula
must not execute when the CSV is opened. ``sanitize_csv_cell`` prefixes
such cells with a single quote, which spreadsheets display as literal
text. The same guard applies after leading whitespace, because some
parsers strip it before deciding a cell is a formula.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path

from .model import Airdrop, Store

AIRDROP_COLUMNS = (
    "name",
    "chain",
    "category",
    "status",
    "url",
    "deadline",
    "reward",
    "tasks_done",
    "tasks_total",
    "progress_pct",
    "overdue",
    "created",
    "updated",
)

TASK_COLUMNS = (
    "airdrop",
    "task",
    "done",
    "optional",
    "due",
    "overdue",
    "repeat_days",
    "last_done",
)

# First characters that make a spreadsheet treat a cell as a formula.
_FORMULA_LEADERS = ("=", "+", "-", "@", "|", "%")


def sanitize_csv_cell(value: object) -> object:
    """Neutralise CSV formula injection; pass non-strings through unchanged."""
    if not isinstance(value, str):
        return value
    stripped = value.lstrip(" \t")
    if stripped and stripped[0] in _FORMULA_LEADERS:
        return "'" + value
    return value


def build_airdrop_rows(store: Store, today: date) -> list[dict]:
    """One dict per airdrop, keys in AIRDROP_COLUMNS order."""
    rows = []
    for item in sorted(store.airdrops, key=lambda x: x.name.lower()):
        done, total = item.progress()
        rows.append(
            {
                "name": item.name,
                "chain": item.chain,
                "category": item.category,
                "status": item.status,
                "url": item.url,
                "deadline": item.deadline or "",
                "reward": item.reward,
                "tasks_done": done,
                "tasks_total": total,
                "progress_pct": item.progress_pct(),
                "overdue": "yes" if item.is_overdue(today) else "no",
                "created": item.created,
                "updated": item.updated,
            }
        )
    return rows


def build_task_rows(store: Store, today: date) -> list[dict]:
    """One dict per task, keys in TASK_COLUMNS order."""
    rows = []
    for item in sorted(store.airdrops, key=lambda x: x.name.lower()):
        for task in item.tasks:
            overdue = (
                not task.done
                and task.due is not None
                and date.fromisoformat(task.due) < today
            )
            rows.append(
                {
                    "airdrop": item.name,
                    "task": task.title,
                    "done": "yes" if task.done else "no",
                    "optional": "yes" if task.optional else "no",
                    "due": task.due or "",
                    "overdue": "yes" if overdue else "no",
                    "repeat_days": task.repeat_days or "",
                    "last_done": task.last_done or "",
                }
            )
    return rows


def render_csv(rows: list[dict], columns: tuple[str, ...]) -> str:
    """Render rows as CSV text (CRLF line endings, formula cells guarded)."""
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(
        buf, fieldnames=list(columns), extrasaction="ignore", lineterminator="\r\n"
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({key: sanitize_csv_cell(row.get(key, "")) for key in columns})
    return buf.getvalue()


def write_csv(rows: list[dict], columns: tuple[str, ...], path: Path) -> Path:
    """Write rows to ``path`` as CSV (atomic-ish: write then keep)."""
    path.write_text(render_csv(rows, columns), encoding="utf-8", newline="")
    return path
