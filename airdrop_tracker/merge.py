"""Safe import/merge of another store file into the current store.

The incoming file is untrusted input (a backup from another machine, a
list someone shared, an old export). It is therefore handled in
isolation first: schema-validated and secrets-scanned by the caller,
then *planned* against the current store before anything is written.

Planning is a pure function — it never mutates either store. The plan
names every record exactly once:

- ``added``      — name not present locally, will be imported.
- ``identical``  — name present and record byte-for-byte equal as a
  dict; importing it would change nothing, so it is skipped under
  every policy.
- ``conflicts``  — name present but the record differs. What happens
  is decided by an explicit policy chosen by the operator, never by
  arrival order:

  - ``fail`` (default) — block the whole import; nothing is written
    until the operator picks a policy. A half-applied merge is worse
    than no merge.
  - ``skip`` — keep the local record.
  - ``replace`` — take the incoming record.
  - ``newer`` — take whichever record has the later ``updated`` date;
    a tie (or a missing date on the incoming side) keeps the local
    record, and the plan says so.

``apply_import`` builds a brand-new store from the plan; the inputs
are not mutated, so a failed save cannot leave a half-merged store
in memory either.
"""

from __future__ import annotations

import copy

from .model import Airdrop, Store, ValidationError

CONFLICT_POLICIES = ("fail", "skip", "replace", "newer")


def _differences(local: Airdrop, incoming: Airdrop) -> list[str]:
    """Human-readable field differences between two same-name records."""
    diffs: list[str] = []
    for field_name in ("chain", "category", "status", "url", "deadline", "reward"):
        old = getattr(local, field_name) or "—"
        new = getattr(incoming, field_name) or "—"
        if old != new:
            diffs.append(f"{field_name}: {old!r} -> {new!r}")
    if len(local.tasks) != len(incoming.tasks):
        diffs.append(f"tasks: {len(local.tasks)} -> {len(incoming.tasks)}")
    elif [t.to_dict() for t in local.tasks] != [t.to_dict() for t in incoming.tasks]:
        diffs.append("tasks: same count, different content")
    if len(local.log) != len(incoming.log):
        diffs.append(f"log entries: {len(local.log)} -> {len(incoming.log)}")
    if local.notes != incoming.notes:
        diffs.append("notes differ")
    if (local.updated or "") != (incoming.updated or ""):
        diffs.append(
            f"updated: {local.updated or '—'} -> {incoming.updated or '—'}"
        )
    return diffs


def plan_import(current: Store, incoming: Store, on_conflict: str = "fail") -> dict:
    """Plan merging ``incoming`` into ``current``. Pure: mutates nothing."""
    if on_conflict not in CONFLICT_POLICIES:
        raise ValidationError(
            f"on-conflict: must be one of {CONFLICT_POLICIES}, got {on_conflict!r}"
        )
    added: list[str] = []
    identical: list[str] = []
    conflicts: list[dict] = []
    for item in incoming.airdrops:
        local = current.find(item.name)
        if local is None:
            added.append(item.name)
            continue
        if local.to_dict() == item.to_dict():
            identical.append(item.name)
            continue
        if on_conflict == "fail":
            action, reason = "blocked", "conflict policy is fail"
        elif on_conflict == "skip":
            action, reason = "keep-local", "conflict policy is skip"
        elif on_conflict == "replace":
            action, reason = "replace", "conflict policy is replace"
        else:  # newer
            if (item.updated or "") > (local.updated or ""):
                action = "replace"
                reason = (
                    f"incoming updated {item.updated} is newer than "
                    f"local {local.updated or '—'}"
                )
            else:
                action = "keep-local"
                reason = (
                    f"incoming updated {item.updated or '—'} is not newer "
                    f"than local {local.updated or '—'}"
                )
        conflicts.append(
            {
                "name": local.name,
                "action": action,
                "reason": reason,
                "differences": _differences(local, item),
            }
        )
    return {
        "on_conflict": on_conflict,
        "added": added,
        "identical": identical,
        "conflicts": conflicts,
        "blocked": any(c["action"] == "blocked" for c in conflicts),
        "summary": {
            "incoming": len(incoming.airdrops),
            "added": len(added),
            "identical": len(identical),
            "conflicts": len(conflicts),
            "replaced": sum(1 for c in conflicts if c["action"] == "replace"),
            "kept_local": sum(1 for c in conflicts if c["action"] == "keep-local"),
        },
    }


def apply_import(current: Store, incoming: Store, plan: dict) -> Store:
    """Return a new store with ``plan`` applied. Inputs are not mutated.

    Raises ValidationError when the plan is blocked (fail policy with
    conflicts) — applying a blocked plan is a programming error, and
    it must never silently become a partial merge.
    """
    if plan.get("blocked"):
        names = [c["name"] for c in plan["conflicts"] if c["action"] == "blocked"]
        raise ValidationError(
            "import blocked by conflicting record(s): "
            + ", ".join(repr(n) for n in names)
            + " — re-run with --on-conflict skip|replace|newer"
        )
    replace_names = {
        c["name"].lower() for c in plan["conflicts"] if c["action"] == "replace"
    }
    added_names = {n.lower() for n in plan["added"]}
    merged: list[Airdrop] = []
    for local in current.airdrops:
        if local.name.lower() in replace_names:
            merged.append(copy.deepcopy(incoming.find(local.name)))
        else:
            merged.append(copy.deepcopy(local))
    for item in incoming.airdrops:
        if item.name.lower() in added_names:
            merged.append(copy.deepcopy(item))
    # Re-validate the merged store as a whole (duplicate names etc.)
    # before it can reach disk.
    return Store.from_dict({"airdrops": [a.to_dict() for a in merged]})


def render_import_text(plan: dict, source: str, dry_run: bool = False) -> str:
    """Render an import plan as plain text (fixed order, stable names)."""
    s = plan["summary"]
    lines = [
        f"import plan from {source} (on-conflict: {plan['on_conflict']}"
        + (", dry-run — nothing written" if dry_run else "")
        + "):",
        f"  incoming {s['incoming']}: {s['added']} added, "
        f"{s['identical']} identical, {s['conflicts']} conflict(s) "
        f"({s['replaced']} replaced, {s['kept_local']} kept local)",
    ]
    for name in plan["added"]:
        lines.append(f"  + add {name!r}")
    for name in plan["identical"]:
        lines.append(f"  = identical {name!r} (skipped)")
    for conflict in plan["conflicts"]:
        marker = {"blocked": "!", "replace": "~", "keep-local": "="}[conflict["action"]]
        lines.append(
            f"  {marker} conflict {conflict['name']!r}: "
            f"{conflict['action']} ({conflict['reason']})"
        )
        for diff in conflict["differences"]:
            lines.append(f"      {diff}")
    if plan["blocked"]:
        lines.append(
            "  BLOCKED: nothing was written. Re-run with "
            "--on-conflict skip|replace|newer to decide each conflict."
        )
    return "\n".join(lines) + "\n"
