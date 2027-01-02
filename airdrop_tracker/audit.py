"""Record-hygiene audit for web3-airdrop-tracker.

The state file can be perfectly valid JSON and still be lying by
omission: a deadline that passed while the status still says
``active``, every task done but the record never closed, a checkpoint
log that has not moved in two months. ``validate`` checks the schema;
``audit`` checks whether the records still describe reality.

Design: one small detector function per check, registered in
``DETECTORS`` with a fixed severity, and a separate evaluator that
only counts and ranks what the detectors found. A detector never
mutates a record and never decides the exit code; the evaluator
never invents findings. Adding a check means adding one function
and one registry row — nothing else changes.

Findings are advice, not verdicts: a passed deadline might mean the
program extended, not that it ended. The audit names the
inconsistency; the operator decides what is true.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

from .model import Airdrop, Store, ValidationError

SEVERITIES = ("high", "medium", "low")
_SEVERITY_RANK = {name: rank for rank, name in enumerate(SEVERITIES)}

# Statuses that claim the program is still in play. ``paused`` is
# deliberately excluded from deadline/task checks (a paused record
# is allowed to sit past a date) but included in staleness.
LIVE = ("tracking", "active")
OPEN = ("tracking", "active", "paused")

DEFAULT_STALE_DAYS = 30


def _finding(item: Airdrop, check: str, severity: str, detail: str) -> dict:
    return {
        "airdrop": item.name,
        "check": check,
        "severity": severity,
        "detail": detail,
    }


def _d(value: str) -> date:
    return date.fromisoformat(value)


# -- detectors: one check each, pure, no mutation -----------------------


def check_deadline_passed(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    if item.status in LIVE and item.deadline and _d(item.deadline) < today:
        days = (today - _d(item.deadline)).days
        return [
            _finding(
                item,
                "deadline-passed",
                "high",
                f"deadline {item.deadline} passed {days}d ago but status "
                f"is still {item.status!r} — close it, claim it, or "
                f"record the extension",
            )
        ]
    return []


def check_overdue_tasks(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    if item.status not in LIVE:
        return []
    late = item.overdue_tasks(today)
    if not late:
        return []
    worst = max((today - _d(t.due)).days for t in late if t.due)
    return [
        _finding(
            item,
            "overdue-tasks",
            "medium",
            f"{len(late)} open task(s) past due (worst {worst}d): "
            + ", ".join(repr(t.title) for t in late),
        )
    ]


def check_task_due_after_deadline(
    item: Airdrop, today: date, stale_days: int
) -> list[dict]:
    if item.status not in OPEN or not item.deadline:
        return []
    # Recurring tasks are exempt: their next occurrence legitimately
    # lands past the deadline when the program is about to end — that
    # occurrence simply never happens (the calendar export caps the
    # recurrence at the deadline).
    bad = [
        t
        for t in item.open_tasks()
        if not t.recurring and t.due is not None and _d(t.due) > _d(item.deadline)
    ]
    if not bad:
        return []
    return [
        _finding(
            item,
            "task-due-after-deadline",
            "medium",
            f"open task(s) due after the {item.deadline} deadline: "
            + ", ".join(f"{t.title!r} due {t.due}" for t in bad),
        )
    ]


def check_all_tasks_done_live(
    item: Airdrop, today: date, stale_days: int
) -> list[dict]:
    if item.status in LIVE and item.tasks and all(t.done for t in item.tasks):
        return [
            _finding(
                item,
                "all-tasks-done-live",
                "medium",
                f"all {len(item.tasks)} task(s) done but status is still "
                f"{item.status!r} — review for claim/close, or add the "
                f"next task",
            )
        ]
    return []


def _last_activity(item: Airdrop) -> date | None:
    stamps = [item.created, item.updated] + [e.date for e in item.log]
    parsed = [_d(s) for s in stamps if s]
    return max(parsed) if parsed else None


def check_stale(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    if item.status not in OPEN:
        return []
    last = _last_activity(item)
    if last is None:
        return [
            _finding(
                item,
                "no-activity-dates",
                "low",
                "no created/updated/log date — staleness cannot be judged",
            )
        ]
    if last > today:
        return [
            _finding(
                item,
                "future-activity",
                "medium",
                f"last activity {last.isoformat()} is after {today.isoformat()} "
                f"— a date in this record is wrong",
            )
        ]
    age = (today - last).days
    if age > stale_days:
        return [
            _finding(
                item,
                "stale",
                "medium",
                f"no checkpoint in {age}d (last {last.isoformat()}, "
                f"threshold {stale_days}d) — re-verify the program or "
                f"pause/close the record",
            )
        ]
    return []


def check_no_tasks(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    if item.status in LIVE and not item.tasks:
        return [
            _finding(
                item,
                "no-tasks",
                "low",
                f"status is {item.status!r} but there is no task checklist",
            )
        ]
    return []


def check_missing_url(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    if item.status in OPEN and not item.url:
        return [
            _finding(
                item,
                "missing-url",
                "low",
                "no official URL recorded — the record cannot be "
                "re-verified from its own contents",
            )
        ]
    return []


def check_missing_deadline(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    # Only ``active``: a merely-tracked program may honestly have no
    # published deadline yet; an active one should know when it ends.
    if item.status == "active" and not item.deadline:
        return [
            _finding(
                item,
                "missing-deadline",
                "low",
                "active but no deadline recorded — if the program "
                "published one, it belongs here",
            )
        ]
    return []


def check_deadline_before_created(
    item: Airdrop, today: date, stale_days: int
) -> list[dict]:
    if item.deadline and item.created and _d(item.deadline) < _d(item.created):
        return [
            _finding(
                item,
                "deadline-before-created",
                "medium",
                f"deadline {item.deadline} is before the record was "
                f"created ({item.created}) — one of the dates is wrong",
            )
        ]
    return []


def check_duplicate_task_titles(
    item: Airdrop, today: date, stale_days: int
) -> list[dict]:
    counts = Counter(t.title.strip().lower() for t in item.tasks)
    dupes = sorted(title for title, n in counts.items() if n > 1)
    if not dupes:
        return []
    return [
        _finding(
            item,
            "duplicate-task-titles",
            "low",
            "task title(s) appear more than once (title-based check/"
            "compare matching is ambiguous): "
            + ", ".join(repr(d) for d in dupes),
        )
    ]


def check_recurring_schedule(
    item: Airdrop, today: date, stale_days: int
) -> list[dict]:
    """A recurring task whose next occurrence is not after its last run.

    Completing a recurring task schedules due = last_done + repeat_days,
    so due <= last_done (or a last_done in the future) means the dates
    were edited into an impossible schedule.
    """
    findings = []
    for task in item.tasks:
        if not task.recurring or task.last_done is None:
            continue
        if _d(task.last_done) > today:
            findings.append(
                _finding(
                    item,
                    "recurring-schedule",
                    "medium",
                    f"recurring task {task.title!r} last_done "
                    f"{task.last_done} is in the future",
                )
            )
        elif task.due is not None and _d(task.due) <= _d(task.last_done):
            findings.append(
                _finding(
                    item,
                    "recurring-schedule",
                    "medium",
                    f"recurring task {task.title!r} next due {task.due} "
                    f"is not after last_done {task.last_done} — the "
                    f"schedule is impossible",
                )
            )
    return findings


def check_log_out_of_order(item: Airdrop, today: date, stale_days: int) -> list[dict]:
    dates = [e.date for e in item.log]
    if dates != sorted(dates):
        return [
            _finding(
                item,
                "log-out-of-order",
                "low",
                "checkpoint log dates are not in chronological order",
            )
        ]
    return []


# Registry: (check id, detector). Severity lives with the finding so a
# detector may emit different severities for different shapes (stale
# vs future-activity) without a second registry.
DETECTORS = (
    ("deadline-passed", check_deadline_passed),
    ("overdue-tasks", check_overdue_tasks),
    ("task-due-after-deadline", check_task_due_after_deadline),
    ("all-tasks-done-live", check_all_tasks_done_live),
    ("stale", check_stale),
    ("no-tasks", check_no_tasks),
    ("missing-url", check_missing_url),
    ("missing-deadline", check_missing_deadline),
    ("deadline-before-created", check_deadline_before_created),
    ("duplicate-task-titles", check_duplicate_task_titles),
    ("recurring-schedule", check_recurring_schedule),
    ("log-out-of-order", check_log_out_of_order),
)


def _check_duplicate_urls(store: Store) -> list[dict]:
    """Store-level detector: same official URL on two records.

    Names are already unique (enforced by the model); URLs are not,
    so the same program can be tracked twice under two names and
    neither record looks wrong on its own.
    """
    by_url: dict[str, list[Airdrop]] = {}
    for item in store.airdrops:
        if item.url:
            by_url.setdefault(item.url.rstrip("/").lower(), []).append(item)
    findings = []
    for url, items in sorted(by_url.items()):
        if len(items) < 2:
            continue
        names = ", ".join(repr(i.name) for i in items)
        for item in items:
            findings.append(
                _finding(
                    item,
                    "duplicate-url",
                    "low",
                    f"official URL {url} is shared by {len(items)} records "
                    f"({names}) — possible duplicate tracking",
                )
            )
    return findings


# -- evaluator: counts and ranks, invents nothing -----------------------


def audit_store(
    store: Store, today: date, stale_days: int = DEFAULT_STALE_DAYS
) -> dict:
    """Run every detector over the store; return findings + summary."""
    if not isinstance(stale_days, int) or isinstance(stale_days, bool) or stale_days < 0:
        raise ValidationError(
            f"stale-days: expected an integer >= 0, got {stale_days!r}"
        )
    findings: list[dict] = []
    for item in store.airdrops:
        for _check_id, detector in DETECTORS:
            findings.extend(detector(item, today, stale_days))
    findings.extend(_check_duplicate_urls(store))
    findings.sort(
        key=lambda f: (
            _SEVERITY_RANK[f["severity"]],
            f["airdrop"].lower(),
            f["check"],
        )
    )
    by_severity = {name: 0 for name in SEVERITIES}
    for finding in findings:
        by_severity[finding["severity"]] += 1
    by_check = dict(sorted(Counter(f["check"] for f in findings).items()))
    return {
        "as_of": today.isoformat(),
        "stale_days": stale_days,
        "records": len(store.airdrops),
        "verdict": "clean" if not findings else "findings",
        "summary": {
            "total": len(findings),
            "by_severity": by_severity,
            "by_check": by_check,
        },
        "findings": findings,
    }


def meets_fail_on(result: dict, fail_on: str) -> bool:
    """True when any finding is at or above the ``fail_on`` severity."""
    if fail_on not in SEVERITIES:
        raise ValidationError(
            f"fail-on: must be one of {SEVERITIES}, got {fail_on!r}"
        )
    threshold = _SEVERITY_RANK[fail_on]
    return any(
        _SEVERITY_RANK[f["severity"]] <= threshold for f in result["findings"]
    )


def render_audit_text(result: dict) -> str:
    lines = [
        f"audit as of {result['as_of']} "
        f"(stale threshold {result['stale_days']}d): "
        f"{result['records']} record(s), "
        f"{result['summary']['total']} finding(s) — {result['verdict']}"
    ]
    if not result["findings"]:
        lines.append("no hygiene findings; records match their statuses")
        return "\n".join(lines) + "\n"
    counts = result["summary"]["by_severity"]
    lines.append(
        "  " + ", ".join(f"{name} {counts[name]}" for name in SEVERITIES)
    )
    for finding in result["findings"]:
        lines.append(
            f"[{finding['severity'].upper()}] {finding['airdrop']} "
            f"({finding['check']}): {finding['detail']}"
        )
    return "\n".join(lines) + "\n"
