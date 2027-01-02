"""CLI for web3-airdrop-tracker.

Commands (all offline, state in one local JSON file):

    add      --name NAME [--chain X] [--category C] [--url URL]
             [--deadline YYYY-MM-DD] [--reward TEXT] [--notes TEXT]
             [--task "title"]... [--task-due YYYY-MM-DD]...
    list     [--status S] [--chain X] [--category C] [--overdue]
    due      [--days N]            (default 7; overdue included)
    check    --name NAME --task "exact title" | --task-index N [--undo]
    log      --name NAME --text "..."     (append a dated checkpoint entry)
    status   --name NAME --to STATUS      (validated status transition;
                                    illegal moves are rejected, legal ones
                                    are logged as a checkpoint entry)
    report   [--name NAME] [--format markdown|json] [--out DIR] [--days N]
                                    (whole store, or one record with --name)
    export   [--tasks] [--out FILE]      (CSV: one row per airdrop, or
                                    one row per task with --tasks)
    snapshot [--label TEXT] [--dir DIR]  (freeze today's store as a dated
                                    snapshot; history is append-only)
    snapshots [--dir DIR]         (list saved snapshots, oldest first)
    compare  [--dir DIR] [--from FILE] [--to FILE] [--format markdown|json]
                                    (diff two snapshots; default: the two
                                    most recent in --dir)
    calendar [--out FILE] [--remind-days N] [--include-done]
             [--include-closed] [--include-notes] [--stamp YYYY-MM-DD]
                                    (iCalendar export of deadlines + due
                                    tasks; deterministic for a fixed stamp)
    validate [--gate]              (schema validation; --gate also runs the
                                    secrets rule pack)
    audit    [--stale-days N] [--as-of YYYY-MM-DD] [--format text|json]
             [--fail-on high|medium|low]
                                    (record-hygiene detectors: passed
                                    deadlines still live, stale records,
                                    finished checklists never closed, ...)
    import   FILE [--on-conflict fail|skip|replace|newer] [--dry-run]
             [--format text|json]
                                    (merge another store file safely:
                                    incoming records are validated and
                                    secrets-scanned in isolation, planned
                                    against the current store, and only
                                    then applied; conflicts block by
                                    default)

Exit codes: 0 ok, 1 usage/validation error, 2 gate failure (secrets found),
3 audit findings at or above --fail-on.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from . import __version__
from .export import (
    AIRDROP_COLUMNS,
    TASK_COLUMNS,
    build_airdrop_rows,
    build_task_rows,
    render_csv,
    write_csv,
)
from .audit import DEFAULT_STALE_DAYS, SEVERITIES, audit_store, meets_fail_on, render_audit_text
from .gate import scan_store
from .merge import CONFLICT_POLICIES, apply_import, plan_import, render_import_text
from .ical import build_events, render_ical, write_ical
from .model import (
    STATUSES,
    Airdrop,
    LogEntry,
    Store,
    Task,
    ValidationError,
    load_store,
    parse_date,
    save_store,
)
from .report import (
    build_record,
    build_summary,
    render_markdown,
    render_record_markdown,
    write_record_reports,
    write_reports,
)
from .snapshot import (
    diff_snapshots,
    list_snapshots,
    load_snapshot,
    render_diff_markdown,
    save_snapshot,
    take_snapshot,
)

DEFAULT_DATA = "airdrops.json"
DEFAULT_SNAPSHOTS = "snapshots"


def _today() -> date:
    return date.today()


def _load(path: Path) -> Store:
    try:
        return load_store(path)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise SystemExit(1)


def _save(path: Path, store: Store) -> None:
    save_store(path, store)


def _get(store: Store, name: str) -> Airdrop:
    item = store.find(name)
    if item is None:
        print(f"error: no airdrop named {name!r}", file=sys.stderr)
        raise SystemExit(1)
    return item


def cmd_add(args: argparse.Namespace) -> int:
    path = Path(args.data)
    store = _load(path)
    today = _today().isoformat()
    tasks = []
    try:
        for i, title in enumerate(args.task or []):
            due = None
            if args.task_due and i < len(args.task_due):
                due = args.task_due[i]
                parse_date(due, "task-due")
            repeat_days = None
            if args.task_repeat and i < len(args.task_repeat):
                repeat_days = args.task_repeat[i]
                if due is None:
                    due = today  # first occurrence is due now
            tasks.append(Task(title=title, due=due, repeat_days=repeat_days))
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.task_due and len(args.task_due) > len(args.task or []):
        print("error: more --task-due values than --task values", file=sys.stderr)
        return 1
    if args.task_repeat and len(args.task_repeat) > len(args.task or []):
        print("error: more --task-repeat values than --task values", file=sys.stderr)
        return 1
    item = Airdrop(
        name=args.name,
        chain=args.chain or "",
        category=args.category,
        status="tracking",
        url=args.url or "",
        deadline=args.deadline,
        reward=args.reward or "",
        notes=args.notes or "",
        tasks=tasks,
        created=today,
        updated=today,
    )
    try:
        # Full validation (URL, deadline, category) before anything is saved.
        Airdrop.from_dict(item.to_dict())
        store.add(item)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _save(path, store)
    print(f"added {item.name!r} ({item.category}, {len(tasks)} tasks)")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    today = _today()
    items = store.airdrops
    if args.status:
        items = [a for a in items if a.status == args.status]
    if args.chain:
        items = [a for a in items if a.chain.lower() == args.chain.lower()]
    if args.category:
        items = [a for a in items if a.category == args.category]
    if args.overdue:
        # Compact overdue view: deadline passed, or open tasks past due.
        # Most overdue first (by worst overdue age), then by name.
        def _worst_overdue_days(a: Airdrop) -> int:
            days = 0
            if a.is_overdue(today):
                days = max(days, (today - date.fromisoformat(a.deadline)).days)
            for task in a.overdue_tasks(today):
                days = max(days, (today - date.fromisoformat(task.due)).days)
            return days

        items = [
            a
            for a in items
            if a.is_overdue(today) or a.overdue_tasks(today)
        ]
        items = sorted(items, key=lambda a: (-_worst_overdue_days(a), a.name.lower()))
        if not items:
            print("nothing overdue")
            return 0
        for a in items:
            reasons = []
            if a.is_overdue(today):
                days = (today - date.fromisoformat(a.deadline)).days
                reasons.append(f"deadline overdue by {days}d")
            late = a.overdue_tasks(today)
            if late:
                reasons.append(f"{len(late)} overdue task(s)")
            print(f"{a.name} [{a.status}] — " + "; ".join(reasons))
        return 0
    if not items:
        print("no airdrops match")
        return 0
    for a in sorted(items, key=lambda x: x.name.lower()):
        done, total = a.progress()
        print(
            f"{a.name} [{a.status}] {a.category}"
            + (f" ({a.chain})" if a.chain else "")
            + f" — {done}/{total} tasks"
            + (f" — deadline {a.deadline}" if a.deadline else "")
        )
    return 0


def cmd_due(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    today = _today()
    found = False
    for a in sorted(store.airdrops, key=lambda x: x.name.lower()):
        if a.status not in ("tracking", "active"):
            continue
        if a.is_overdue(today):
            print(f"OVERDUE: {a.name} — deadline {a.deadline}")
            found = True
        for task in a.due_tasks(today, args.days):
            due = date.fromisoformat(task.due)
            days = (due - today).days
            when = f"overdue by {-days}d" if days < 0 else f"due in {days}d"
            repeat = (
                f", repeats every {task.repeat_days}d" if task.recurring else ""
            )
            print(f"{a.name} — {task.title} ({when}{repeat})")
            found = True
    if not found:
        print(f"nothing due within {args.days} days")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    path = Path(args.data)
    store = _load(path)
    item = _get(store, args.name)
    task = None
    if args.task_index is not None:
        if not 0 <= args.task_index < len(item.tasks):
            print(
                f"error: task index {args.task_index} out of range "
                f"(0..{len(item.tasks) - 1})",
                file=sys.stderr,
            )
            return 1
        task = item.tasks[args.task_index]
    else:
        for candidate in item.tasks:
            if candidate.title == args.task:
                task = candidate
                break
        if task is None:
            print(f"error: no task titled {args.task!r} in {item.name!r}", file=sys.stderr)
            return 1
    today = _today()
    if args.undo:
        if not item.undo_task(task, today):
            print(
                f"error: task {task.title!r} has no completion to undo",
                file=sys.stderr,
            )
            return 1
        _save(path, store)
        if task.recurring:
            print(
                f"{item.name}: task {task.title!r} repeat undone, due {task.due}"
            )
        else:
            print(f"{item.name}: task {task.title!r} marked reopened")
        return 0
    next_due = item.complete_task(task, today)
    _save(path, store)
    if next_due is not None:
        print(
            f"{item.name}: task {task.title!r} done, "
            f"next due {next_due} (repeats every {task.repeat_days}d)"
        )
    else:
        print(f"{item.name}: task {task.title!r} marked done")
    return 0


def cmd_log(args: argparse.Namespace) -> int:
    path = Path(args.data)
    store = _load(path)
    item = _get(store, args.name)
    entry = LogEntry(date=_today().isoformat(), text=args.text)
    item.log.append(entry)
    item.updated = _today().isoformat()
    _save(path, store)
    print(f"{item.name}: logged checkpoint for {entry.date}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    path = Path(args.data)
    store = _load(path)
    item = _get(store, args.name)
    old = item.status
    try:
        changed = item.set_status(args.to, _today())
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not changed:
        print(f"{item.name}: already {old}")
        return 0
    _save(path, store)
    print(f"{item.name}: status {old} -> {args.to}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    today = _today()
    if args.name:
        item = _get(store, args.name)
        if args.out:
            paths = write_record_reports(item, today, Path(args.out), args.days)
            print(f"wrote {paths['markdown']}")
            print(f"wrote {paths['json']}")
        elif args.format == "json":
            import json

            print(json.dumps(build_record(item, today, args.days), indent=2))
        else:
            print(render_record_markdown(item, today, args.days))
        return 0
    if args.out:
        paths = write_reports(store, today, Path(args.out), args.days)
        print(f"wrote {paths['markdown']}")
        print(f"wrote {paths['json']}")
    elif args.format == "json":
        import json

        print(json.dumps(build_summary(store, today, args.days), indent=2))
    else:
        print(render_markdown(store, today, args.days))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    today = _today()
    if args.tasks:
        rows = build_task_rows(store, today)
        columns = TASK_COLUMNS
    else:
        rows = build_airdrop_rows(store, today)
        columns = AIRDROP_COLUMNS
    if args.out:
        try:
            path = write_csv(rows, columns, Path(args.out))
        except OSError as exc:
            print(f"error: cannot write {args.out}: {exc}", file=sys.stderr)
            return 1
        print(f"wrote {path} ({len(rows)} rows)")
        return 0
    sys.stdout.write(render_csv(rows, columns))
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    today = _today()
    snapshot = take_snapshot(store, today, args.label or "")
    try:
        path = save_snapshot(Path(args.dir), snapshot)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    label = f" ({snapshot.label})" if snapshot.label else ""
    print(
        f"snapshot saved: {path}{label} — "
        f"{len(store.airdrops)} airdrops, "
        f"{sum(len(a.tasks) for a in store.airdrops)} tasks"
    )
    return 0


def cmd_snapshots(args: argparse.Namespace) -> int:
    try:
        found = list_snapshots(Path(args.dir))
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not found:
        print("no snapshots yet")
        return 0
    for path, snap in found:
        label = f" ({snap.label})" if snap.label else ""
        print(
            f"{snap.when.isoformat()}{label} — {path.name}: "
            f"{len(snap.store.airdrops)} airdrops, "
            f"{sum(len(a.tasks) for a in snap.store.airdrops)} tasks"
        )
    return 0


def _resolve_snapshot_file(directory: Path, value: str) -> Path:
    """A snapshot reference: an existing path, or a file name inside --dir."""
    candidate = Path(value)
    if candidate.exists():
        return candidate
    in_dir = directory / candidate.name
    if in_dir.exists():
        return in_dir
    raise ValidationError(f"no snapshot {value!r} (looked in {directory})")


def cmd_compare(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    if args.from_file and args.to_file:
        try:
            old_path = _resolve_snapshot_file(directory, args.from_file)
            new_path = _resolve_snapshot_file(directory, args.to_file)
            old = load_snapshot(old_path)
            new = load_snapshot(new_path)
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        old_ref, new_ref = old_path.name, new_path.name
    else:
        try:
            found = list_snapshots(directory)
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        if len(found) < 2:
            print(
                f"error: need at least 2 snapshots in {directory} "
                f"(found {len(found)})",
                file=sys.stderr,
            )
            return 1
        (old_path, old), (new_path, new) = found[-2], found[-1]
        old_ref, new_ref = old_path.name, new_path.name
    diff = diff_snapshots(old, new)
    if args.format == "json":
        import json

        print(json.dumps(diff, indent=2))
    else:
        print(render_diff_markdown(diff, old_ref, new_ref), end="")
    return 0


def cmd_calendar(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    try:
        stamp = parse_date(args.stamp, "stamp") if args.stamp else _today()
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.remind_days is not None and args.remind_days < 0:
        print("error: --remind-days must be >= 0", file=sys.stderr)
        return 1
    events = build_events(
        store,
        include_done=args.include_done,
        include_closed=args.include_closed,
        include_notes=args.include_notes,
    )
    text = render_ical(events, stamp, remind_days=args.remind_days)
    if args.out:
        try:
            path = write_ical(text, Path(args.out))
        except OSError as exc:
            print(f"error: cannot write {args.out}: {exc}", file=sys.stderr)
            return 1
        print(f"wrote {path} ({len(events)} events)")
        return 0
    # Bytes, not print: the .ics CRLF endings must survive stdout.
    sys.stdout.buffer.write(text.encode("utf-8"))
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        store = load_store(Path(args.data))
    except ValidationError as exc:
        print(f"invalid: {exc}", file=sys.stderr)
        return 1
    print(
        f"valid: {len(store.airdrops)} airdrops, "
        f"{sum(len(a.tasks) for a in store.airdrops)} tasks"
    )
    if args.gate:
        findings = scan_store(store)
        if findings:
            print(f"gate FAILED: {len(findings)} secret-like finding(s):", file=sys.stderr)
            for f in findings:
                print(
                    f"  {f['airdrop']} / {f['field']}: {f['rule']} — {f['detail']}",
                    file=sys.stderr,
                )
            return 2
        print("gate passed: no secret-like values found")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    store = _load(Path(args.data))
    try:
        as_of = parse_date(args.as_of, "as-of") if args.as_of else _today()
        result = audit_store(store, as_of, stale_days=args.stale_days)
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.format == "json":
        import json

        print(json.dumps(result, indent=2))
    else:
        print(render_audit_text(result), end="")
    if args.fail_on and meets_fail_on(result, args.fail_on):
        print(
            f"audit FAILED: finding(s) at or above {args.fail_on!r}",
            file=sys.stderr,
        )
        return 3
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    import json

    data_path = Path(args.data)
    source = Path(args.file)
    if not source.exists():
        print(f"error: import file not found: {source}", file=sys.stderr)
        return 1
    if source.resolve() == data_path.resolve():
        print("error: import file is the state file itself", file=sys.stderr)
        return 1
    store = _load(data_path)
    # Isolation: the incoming file is validated and secrets-scanned on
    # its own before it can touch the current store. A finding blocks
    # the import entirely (exit 2, like the validate gate).
    try:
        incoming = load_store(source)
    except ValidationError as exc:
        print(f"error: import file invalid: {exc}", file=sys.stderr)
        return 1
    findings = scan_store(incoming)
    if findings:
        print(
            f"gate FAILED: {len(findings)} secret-like finding(s) in "
            f"{source}; nothing imported:",
            file=sys.stderr,
        )
        for f in findings:
            print(
                f"  {f['airdrop']} / {f['field']}: {f['rule']} — {f['detail']}",
                file=sys.stderr,
            )
        return 2
    plan = plan_import(store, incoming, on_conflict=args.on_conflict)
    if args.format == "json":
        print(json.dumps({**plan, "dry_run": args.dry_run}, indent=2))
    else:
        print(render_import_text(plan, str(source), dry_run=args.dry_run), end="")
    if plan["blocked"]:
        return 1
    if args.dry_run:
        return 0
    if not plan["added"] and plan["summary"]["replaced"] == 0:
        print("nothing to import; state file unchanged")
        return 0
    merged = apply_import(store, incoming, plan)
    _save(data_path, merged)
    s = plan["summary"]
    print(
        f"imported from {source}: {s['added']} added, "
        f"{s['replaced']} replaced, {s['kept_local']} kept local, "
        f"{s['identical']} identical skipped"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="airdrop-tracker",
        description="Track Web3 airdrop / testnet opportunities locally (offline).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--data",
        default=DEFAULT_DATA,
        help="state file (default: %(default)s)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="add a new airdrop to track")
    p_add.add_argument("--name", required=True)
    p_add.add_argument("--chain")
    p_add.add_argument("--category", default="testnet",
                       choices=["testnet", "mainnet", "points", "quest", "other"])
    p_add.add_argument("--url")
    p_add.add_argument("--deadline", help="YYYY-MM-DD")
    p_add.add_argument("--reward", help="e.g. 'points', 'token TBC', 'none stated'")
    p_add.add_argument("--notes")
    p_add.add_argument("--task", action="append", help="task title (repeatable)")
    p_add.add_argument("--task-due", action="append",
                       help="YYYY-MM-DD, aligned with --task order")
    p_add.add_argument("--task-repeat", action="append", type=int,
                       help="repeat every N days (1..365), aligned with --task order")
    p_add.set_defaults(func=cmd_add)

    p_list = sub.add_parser("list", help="list tracked airdrops")
    p_list.add_argument("--status",
                        choices=["tracking", "active", "paused", "ended", "claimed", "dead"])
    p_list.add_argument("--chain")
    p_list.add_argument("--category",
                        choices=["testnet", "mainnet", "points", "quest", "other"])
    p_list.add_argument("--overdue", action="store_true",
                        help="only airdrops with a passed deadline or overdue tasks, most overdue first")
    p_list.set_defaults(func=cmd_list)

    p_due = sub.add_parser("due", help="show overdue and soon-due tasks")
    p_due.add_argument("--days", type=int, default=7)
    p_due.set_defaults(func=cmd_due)

    p_check = sub.add_parser("check", help="mark a task done (or reopen it)")
    p_check.add_argument("--name", required=True)
    p_check.add_argument("--task", help="exact task title")
    p_check.add_argument("--task-index", type=int, help="task index (0-based)")
    p_check.add_argument("--undo", action="store_true", help="reopen the task")
    p_check.set_defaults(func=cmd_check)

    p_log = sub.add_parser("log", help="append a dated checkpoint entry")
    p_log.add_argument("--name", required=True)
    p_log.add_argument("--text", required=True)
    p_log.set_defaults(func=cmd_log)

    p_status = sub.add_parser(
        "status", help="move an airdrop to a new status (validated transition)"
    )
    p_status.add_argument("--name", required=True)
    p_status.add_argument("--to", required=True, choices=list(STATUSES))
    p_status.set_defaults(func=cmd_status)

    p_report = sub.add_parser("report", help="render Markdown + JSON report")
    p_report.add_argument("--name", help="single airdrop (default: whole store)")
    p_report.add_argument(
        "--format", default="markdown", choices=["markdown", "json"],
        help="output format when printing to stdout (default: %(default)s)",
    )
    p_report.add_argument("--out", help="output directory (default: print to stdout)")
    p_report.add_argument("--days", type=int, default=7)
    p_report.set_defaults(func=cmd_report)

    p_calendar = sub.add_parser(
        "calendar", help="export deadlines + due tasks as iCalendar (.ics)"
    )
    p_calendar.add_argument("--out", help="output file (default: print to stdout)")
    p_calendar.add_argument("--remind-days", type=int,
                            help="add a display reminder this many days before each event")
    p_calendar.add_argument("--include-done", action="store_true",
                            help="include tasks already marked done")
    p_calendar.add_argument("--include-closed", action="store_true",
                            help="include ended/claimed/dead records")
    p_calendar.add_argument("--include-notes", action="store_true",
                            help="include free-text notes in event descriptions "
                                 "(off by default: .ics files usually leave this machine)")
    p_calendar.add_argument("--stamp", help="YYYY-MM-DD used as DTSTAMP "
                            "(default: today; fix it for byte-identical re-exports)")
    p_calendar.set_defaults(func=cmd_calendar)

    p_validate = sub.add_parser("validate", help="validate the state file")
    p_validate.add_argument("--gate", action="store_true",
                            help="also run the secrets rule pack")
    p_validate.set_defaults(func=cmd_validate)

    p_audit = sub.add_parser(
        "audit", help="record-hygiene audit (stale/passed/inconsistent records)"
    )
    p_audit.add_argument("--stale-days", type=int, default=DEFAULT_STALE_DAYS,
                         help="days without a checkpoint before a live record "
                              "counts as stale (default: %(default)s)")
    p_audit.add_argument("--as-of", help="YYYY-MM-DD to audit as of "
                                         "(default: today; fix it for "
                                         "reproducible output)")
    p_audit.add_argument("--format", default="text", choices=["text", "json"],
                         help="output format (default: %(default)s)")
    p_audit.add_argument("--fail-on", choices=list(SEVERITIES),
                         help="exit 3 when a finding is at or above this severity")
    p_audit.set_defaults(func=cmd_audit)

    p_export = sub.add_parser("export", help="export the store as CSV")
    p_export.add_argument("--tasks", action="store_true",
                          help="one row per task instead of one row per airdrop")
    p_export.add_argument("--out", help="output file (default: print to stdout)")
    p_export.set_defaults(func=cmd_export)

    p_snapshot = sub.add_parser(
        "snapshot", help="freeze today's store as a dated snapshot"
    )
    p_snapshot.add_argument("--label", help="optional label (becomes part of the file name)")
    p_snapshot.add_argument("--dir", default=DEFAULT_SNAPSHOTS,
                            help="snapshot directory (default: %(default)s)")
    p_snapshot.set_defaults(func=cmd_snapshot)

    p_snapshots = sub.add_parser("snapshots", help="list saved snapshots")
    p_snapshots.add_argument("--dir", default=DEFAULT_SNAPSHOTS,
                             help="snapshot directory (default: %(default)s)")
    p_snapshots.set_defaults(func=cmd_snapshots)

    p_compare = sub.add_parser(
        "compare", help="diff two snapshots (default: the two most recent)"
    )
    p_compare.add_argument("--dir", default=DEFAULT_SNAPSHOTS,
                           help="snapshot directory (default: %(default)s)")
    p_compare.add_argument("--from", dest="from_file",
                           help="older snapshot: file name in --dir, or a path")
    p_compare.add_argument("--to", dest="to_file",
                           help="newer snapshot: file name in --dir, or a path")
    p_compare.add_argument(
        "--format", default="markdown", choices=["markdown", "json"],
        help="output format (default: %(default)s)",
    )
    p_compare.set_defaults(func=cmd_compare)

    p_import = sub.add_parser(
        "import", help="merge another store file (planned, conflict-safe)"
    )
    p_import.add_argument("file", help="store JSON file to import from")
    p_import.add_argument(
        "--on-conflict", default="fail", choices=list(CONFLICT_POLICIES),
        help="what to do when a name exists with different content "
             "(default: fail — block the whole import, write nothing)",
    )
    p_import.add_argument(
        "--dry-run", action="store_true",
        help="print the import plan and write nothing",
    )
    p_import.add_argument(
        "--format", default="text", choices=["text", "json"],
        help="plan output format (default: %(default)s)",
    )
    p_import.set_defaults(func=cmd_import)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    # `check` needs exactly one of --task / --task-index.
    if args.command == "check":
        if (args.task is None) == (args.task_index is None):
            parser.error("check needs exactly one of --task or --task-index")
    if args.command == "add" and args.deadline:
        try:
            parse_date(args.deadline, "deadline")
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
