"""Report generation for web3-airdrop-tracker.

Two outputs, one source of truth (the validated store):
- Markdown report for humans: overdue first, then due-soon, then a section
  per status with a progress bar per airdrop.
- JSON report for machines: same facts, no prose.

Reports are *derived* — they are regenerated from the store, never edited
by hand. That is the icm-architect lesson applied here: status lives in the
state file; the report is a generated index of it.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from .model import Airdrop, Store

BAR_WIDTH = 10


def progress_bar(pct: int) -> str:
    filled = round(pct / 100 * BAR_WIDTH)
    return "[" + "#" * filled + "-" * (BAR_WIDTH - filled) + f"] {pct}%"


def _status_order(status: str) -> int:
    return {
        "active": 0,
        "tracking": 1,
        "paused": 2,
        "ended": 3,
        "claimed": 4,
        "dead": 5,
    }.get(status, 9)


def build_summary(store: Store, today: date, due_within_days: int = 7) -> dict:
    """Machine-readable summary dict (also the JSON report body)."""
    overdue = [a for a in store.airdrops if a.is_overdue(today)]
    due_soon = []
    for a in store.airdrops:
        if a.status not in ("tracking", "active"):
            continue
        tasks = a.due_tasks(today, due_within_days)
        if tasks:
            due_soon.append(
                {"name": a.name, "tasks": [t.title for t in tasks]}
            )
        if a.deadline is not None and not a.is_overdue(today):
            deadline = date.fromisoformat(a.deadline)
            if 0 <= (deadline - today).days <= due_within_days:
                due_soon.append({"name": a.name, "deadline": a.deadline})
    by_status: dict[str, int] = {}
    for a in store.airdrops:
        by_status[a.status] = by_status.get(a.status, 0) + 1
    total_tasks = sum(len(a.tasks) for a in store.airdrops)
    done_tasks = sum(1 for a in store.airdrops for t in a.tasks if t.done)
    return {
        "date": today.isoformat(),
        "total_airdrops": len(store.airdrops),
        "by_status": by_status,
        "total_tasks": total_tasks,
        "done_tasks": done_tasks,
        "overdue": [a.name for a in overdue],
        "due_soon": due_soon,
        "airdrops": [
            {
                "name": a.name,
                "chain": a.chain,
                "category": a.category,
                "status": a.status,
                "url": a.url,
                "deadline": a.deadline,
                "reward": a.reward,
                "progress_pct": a.progress_pct(),
                "open_tasks": [t.title for t in a.open_tasks()],
            }
            for a in sorted(store.airdrops, key=lambda x: (_status_order(x.status), x.name.lower()))
        ],
    }


def render_markdown(store: Store, today: date, due_within_days: int = 7) -> str:
    summary = build_summary(store, today, due_within_days)
    lines = [
        f"# Airdrop tracker — {today.isoformat()}",
        "",
        f"{summary['total_airdrops']} airdrops tracked, "
        f"{summary['done_tasks']}/{summary['total_tasks']} tasks done.",
        "",
    ]
    if summary["overdue"]:
        lines.append("## Overdue")
        lines.append("")
        for name in summary["overdue"]:
            lines.append(f"- **{name}** — deadline passed")
        lines.append("")
    if summary["due_soon"]:
        lines.append(f"## Due within {due_within_days} days")
        lines.append("")
        for entry in summary["due_soon"]:
            if "deadline" in entry:
                lines.append(f"- **{entry['name']}** — deadline {entry['deadline']}")
            else:
                for title in entry["tasks"]:
                    lines.append(f"- **{entry['name']}** — task: {title}")
        lines.append("")
    grouped: dict[str, list[Airdrop]] = {}
    for a in store.airdrops:
        grouped.setdefault(a.status, []).append(a)
    for status in sorted(grouped, key=_status_order):
        lines.append(f"## {status.capitalize()} ({len(grouped[status])})")
        lines.append("")
        for a in sorted(grouped[status], key=lambda x: x.name.lower()):
            done, total = a.progress()
            line = f"- **{a.name}**"
            if a.chain:
                line += f" ({a.chain})"
            line += f" — {progress_bar(a.progress_pct())} {done}/{total} tasks"
            if a.deadline:
                line += f" — deadline {a.deadline}"
            if a.reward:
                line += f" — reward: {a.reward}"
            lines.append(line)
            for task in a.tasks:
                mark = "x" if task.done else " "
                extra = f" (due {task.due})" if task.due else ""
                opt = " [optional]" if task.optional else ""
                lines.append(f"  - [{mark}] {task.title}{extra}{opt}")
            if a.url:
                lines.append(f"  - link: {a.url}")
        lines.append("")
    lines.append("_Generated from the tracker state file — do not edit by hand._")
    lines.append("")
    return "\n".join(lines)


def write_reports(store: Store, today: date, out_dir: Path, due_within_days: int = 7) -> dict[str, Path]:
    """Write ``report-YYYY-MM-DD.md`` and ``report-YYYY-MM-DD.json``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    md_path = out_dir / f"report-{today.isoformat()}.md"
    json_path = out_dir / f"report-{today.isoformat()}.json"
    md_path.write_text(
        render_markdown(store, today, due_within_days), encoding="utf-8"
    )
    json_path.write_text(
        json.dumps(build_summary(store, today, due_within_days), indent=2)
        + "\n",
        encoding="utf-8",
    )
    return {"markdown": md_path, "json": json_path}
