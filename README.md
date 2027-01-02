# web3-airdrop-tracker

Track Web3 airdrop / testnet opportunities locally — **fully offline**.
This tool never makes network calls, never asks for a wallet, a seed phrase,
a private key, or an API key. Your list lives in one local JSON file.

- **One local state file** — `airdrops.json`: name, chain, category, status,
  official link, deadline, reward note, task checklist, dated checkpoint log.
- **Allowlist-first validation** — unknown keys rejected, category/status
  must be known values, dates must be real `YYYY-MM-DD`, links must be plain
  `https` with no credentials. A bad state file fails closed, never
  partially applied.
- **Due / overdue view** — tasks due soon and deadlines already passed,
  with overdue called out first.
- **Checkpoint log** — append a dated note per airdrop (`log` command), so
  progress is visible from the record itself, not from memory.
- **Snapshots & run-to-run diff** — `snapshot` freezes the whole store
  as a dated JSON file (`snapshots/snapshot-YYYY-MM-DD[-label].json`);
  `compare` diffs two snapshots (default: the two most recent) and
  reports added/removed airdrops, status and deadline changes, and
  tasks completed, reopened, added, or removed. History is append-only:
  a snapshot never overwrites an existing file.
- **Calendar export** — `calendar` renders deadlines and due tasks as a
  deterministic iCalendar (`.ics`) file you can import into any calendar
  app: same store + same `--stamp` = byte-identical output, stable event
  UIDs (re-import updates instead of duplicating), optional
  `--remind-days` alarms. Notes stay out unless `--include-notes`.
- **Hygiene audit** — `audit` runs one detector per inconsistency
  (deadline passed but still `active`, every task done but never
  closed, no checkpoint in `--stale-days`, task due after the
  deadline, duplicate URLs/titles, ...) and ranks findings
  high/medium/low. `--fail-on SEVERITY` exits 3 for CI/cron use;
  `--as-of` fixes the date for reproducible output.
- **Recurring tasks** — `--task-repeat N` makes a task repeat every N
  days (daily faucet, weekly swap). Completing it records `last_done`
  and schedules the next occurrence N days after completion — a long
  gap yields one next run, never a catch-up pile. `check --undo`
  reverses the most recent run. Recurring tasks are excluded from
  progress (they are never finished) and export to the calendar as an
  `RRULE` capped at the program deadline.
- **Safe import / merge** — `import FILE` merges another store file
  (backup, second machine, shared list) without trusting it: incoming
  records are schema-validated and secrets-scanned in isolation, then
  planned against your store (`--dry-run` shows the plan, writes
  nothing). A name that exists with different content is a conflict
  and **blocks the whole import by default** — pick `--on-conflict
  skip|replace|newer` explicitly. Identical records are always skipped.
- **Secrets gate** — `validate --gate` scans free-text fields for
  seed-phrase / private-key / API-token shapes before you commit. A finding
  is a hard failure: fix the record, do not commit it.

## Install & run

Requires Python 3.10+. Standard library only — no pip dependencies.

```bash
git clone https://github.com/myfufufafa/web3-airdrop-tracker.git
cd web3-airdrop-tracker
cp examples/airdrops-sample.json airdrops.json   # or start empty
python -m airdrop_tracker list
```

## Commands

```bash
# Add an airdrop (tasks repeatable; --task-due aligns with --task order)
python -m airdrop_tracker add --name "Example Testnet" --chain ExampleChain \
  --category testnet --url https://example.org --deadline 2026-12-31 \
  --reward "points (not guaranteed)" \
  --task "Claim faucet tokens" --task "Do one test swap" --task-due 2026-12-10

python -m airdrop_tracker list                      # all, or --status/--chain/--category
python -m airdrop_tracker list --overdue            # only overdue, most overdue first
python -m airdrop_tracker due --days 7              # overdue + due within 7 days
python -m airdrop_tracker check --name "Example Testnet" --task "Do one test swap"
python -m airdrop_tracker check --name "Example Testnet" --task-index 0 --undo
python -m airdrop_tracker add --name "Daily Faucet" --task "Claim faucet" --task-repeat 1  # repeats daily
python -m airdrop_tracker log --name "Example Testnet" --text "Faucet worked."
python -m airdrop_tracker status --name "Example Testnet" --to active   # validated transition (see below)
python -m airdrop_tracker report --out output       # report-YYYY-MM-DD.md + .json
python -m airdrop_tracker report --name "Example Testnet" --format json
python -m airdrop_tracker export --out airdrops.csv # one CSV row per airdrop
python -m airdrop_tracker export --tasks            # one CSV row per task (stdout)
python -m airdrop_tracker snapshot --label weekly   # freeze today's store
python -m airdrop_tracker snapshots                # list saved snapshots
python -m airdrop_tracker compare                  # diff the two most recent
python -m airdrop_tracker compare --from snapshot-2026-12-09.json --to snapshot-2026-12-11-weekly.json --format json
python -m airdrop_tracker calendar --out deadlines.ics --remind-days 1  # iCalendar export
python -m airdrop_tracker validate --gate           # schema + secrets rule pack
python -m airdrop_tracker audit                     # hygiene findings, ranked
python -m airdrop_tracker audit --fail-on medium    # exit 3 if medium+ found
python -m airdrop_tracker import other.json --dry-run          # preview a merge
python -m airdrop_tracker import other.json --on-conflict newer # apply it
```

State file location: `--data PATH` (default `airdrops.json` in the current
directory). Writes are atomic (temp file + rename).

## Categories & statuses

Categories: `testnet`, `mainnet`, `points`, `quest`, `other`.
Statuses: `tracking`, `active`, `paused`, `ended`, `claimed`, `dead`.

### Validated status workflow

Status changes go through the `status` command and are only legal along
these edges — anything else is rejected before the record is touched,
and every legal move is appended to the record's checkpoint log:

| From | Can move to |
| --- | --- |
| `tracking` | `active`, `paused`, `dead` |
| `active` | `paused`, `ended`, `claimed`, `dead` |
| `paused` | `active`, `ended`, `dead` |
| `ended` | `claimed`, `dead` |
| `claimed`, `dead` | — (terminal, no outgoing moves) |

Setting the status you already have is a no-op success. `ended` and
`claimed` are outcomes of a program you were actively tracking — you
cannot claim or close something you only discovered, and a finished
record cannot be silently reopened.

Suggested workflow — discover → verify → track → claim:

1. **Discover** — add with status `tracking`, category as found.
2. **Verify** — read the project's own docs/terms yourself; record the
   official link and what the reward actually is (`points`, `token TBC`,
   `none stated`). Never copy a reward claim from a random post.
3. **Track** — set status `active`, add tasks with due dates, log
   checkpoints as you go.
4. **Claim / end** — set `claimed` when done, `ended` when the program
   closes, `dead` when it turns out to be a scam or is abandoned.

### CSV export

`export` writes the store as CSV — one row per airdrop, or one row per
task with `--tasks`. Columns are fixed and canonical (the same shape
every time, like a unified adapter's canonical record — `ccxt/ccxt`,
MIT): airdrop rows carry `name, chain, category, status, url, deadline,
reward, tasks_done, tasks_total, progress_pct, overdue, created, updated`;
task rows carry `airdrop, task, done, optional, due, overdue,
repeat_days, last_done`.

Cells that start with `=`, `+`, `-`, `@`, `|`, or `%` (even after
leading whitespace) are prefixed with a single quote, so a free-text
field can never execute as a spreadsheet formula when the CSV is
opened. That is CSV formula-injection defence, applied at the export
boundary — the stored values themselves are never changed.

### Snapshots & comparison

`snapshot` writes a dated copy of the whole store to `snapshots/`
(`--dir` to change it, `--label` for a slug in the file name). The file
is written atomically and never overwrites an existing snapshot — the
same date + label twice is an error, so history can only grow. Loading
a snapshot validates it the same way a state file is validated, so a
corrupt snapshot fails loudly instead of being silently skipped.

`compare` diffs two snapshots — by default the two most recent in the
directory (chronological order: snapshot date, then file creation time
within the same date). `--from` / `--to` take a file name in `--dir` or
a path. The diff matches airdrops by name (case-insensitive) and tasks
by exact title, and reports, in stable order: added/removed airdrops,
status changes, deadline changes, tasks completed, tasks reopened,
tasks added, tasks removed. `--format json` prints the same diff as a
machine-readable object (fixed key order, sorted lists).

### Calendar export

`calendar` exports every live deadline and open due task as an all-day
iCalendar event (RFC 5545), ready to import into Google/Apple/Outlook
calendar. `--remind-days N` adds a display reminder N days before each
event; `--include-done` / `--include-closed` opt finished work back in.

Two properties are deliberate. **Deterministic:** events are sorted,
UIDs are a stable hash of the event identity (never random), and
`--stamp YYYY-MM-DD` fixes the `DTSTAMP` — so the same store renders
byte-identical output, and re-importing an updated export updates the
same events instead of duplicating them. **Scoped:** only name, status,
category, chain, reward note, and the official URL leave the store;
free-text notes and the checkpoint log are excluded unless you pass
`--include-notes`, because an `.ics` file usually ends up in a
third-party calendar service.

### Hygiene audit

`validate` proves the file is well-formed; it cannot prove the
records still describe reality. `audit` checks that second thing.
Each check is an independent detector with a fixed severity —
`deadline-passed` (high), `overdue-tasks`, `task-due-after-deadline`,
`all-tasks-done-live`, `stale` (no checkpoint within `--stale-days`,
default 30), `future-activity`, `deadline-before-created` (medium),
and low-severity gaps (`no-tasks`, `missing-url`, `missing-deadline`
on active records, `duplicate-task-titles`, `duplicate-url`, `recurring-schedule`
(next occurrence not after the last completed run),
`log-out-of-order`, `no-activity-dates`) — and a separate evaluator
only counts and ranks what the detectors found. Paused/closed
records are exempt from the live checks: a paused record is allowed
to sit past a date.

Findings are advice, not verdicts: a passed deadline may mean the
program extended. The audit names the inconsistency and never
mutates a record; you decide what is true. `--format json` prints
the same result machine-readably (fixed key order, severity-sorted
findings, counts by severity and by check).

### Recurring tasks

Many programs are not checklists but schedules: claim the faucet daily,
swap weekly, check in every few days. `--task-repeat N` (1–365, aligned
with `--task` order like `--task-due`) marks a task recurring. Checking
it off does not close it — `last_done` is recorded, the next occurrence
is due N days after the *completion* date, and a checkpoint log entry
records the run. Scheduling from completion is deliberate: miss a week
and you owe one run, not seven. `check --undo` reverses only the most
recent run (restoring its due date); undoing with no run recorded is an
error, not a silent no-op.

Invariants are enforced at load: a recurring task cannot be `done`,
`last_done` requires `repeat_days`, and the audit flags an impossible
schedule (next due not after `last_done`). Progress counts one-shot
tasks only, so a daily faucet cannot cap a finished checklist below
100%. In the calendar export a recurring task becomes one event with
`RRULE:FREQ=DAILY;INTERVAL=N`, capped `UNTIL` the program deadline when
one is recorded.

### Safe import / merge

`import FILE` merges another store file into yours — restoring a
backup, combining two machines, or adopting a list someone shared.
The incoming file is treated as untrusted input and handled in
isolation first: it must pass the same allowlist schema validation
as your own state file, and the secrets gate scans it before anything
is planned (a secret-like finding blocks the import with exit 2).
Planning is pure — neither store is mutated — and the plan names
every incoming record exactly once: `added`, `identical` (skipped
under every policy), or `conflict` (same name, different content,
with the differing fields listed).

Conflicts are decided by an explicit policy, never by arrival order.
The default, `--on-conflict fail`, blocks the **whole** import and
writes nothing — a half-applied merge is worse than no merge.
`skip` keeps your record, `replace` takes the incoming one, and
`newer` takes whichever has the later `updated` date (a tie keeps
yours). `--dry-run` prints the plan and writes nothing;
`--format json` prints it machine-readably. Importing your own state
file, a missing file, or a file that fails validation is rejected
before anything is written.

### Per-record report

`report --name NAME` renders one airdrop in full — status, tasks, due
tasks, checkpoint log (including status moves), and which statuses it
can move to next. `--format json` prints the same record as JSON;
`--out DIR` writes `record-<slug>-YYYY-MM-DD.md` + `.json`.

## Design notes

- **Status lives on disk, not in memory.** The report is a generated index
  of the state file — the same idea as the record-library pattern in
  `RinDig/icm-architect` (MIT): one record per item, a dated checkpoint log
  per record, derived indexes regenerated by a stdlib script.
- **Deterministic gate before judgement.** The secrets rule pack
  (`airdrop_tracker/gate.py`) is a small, auditable set of patterns —
  mnemonic shapes, 64-hex keys, common token formats, secret markers —
  in the spirit of deterministic rule packs (`awarexone/AXguard`, MIT).
  It catches common accidents; it cannot prove a value is safe.
- **Never trust a claim from the record itself.** A reward note is text you
  typed; it is not proof a token exists. Points are not a token and not a
  promise of payment. This tool stores your notes — it does not verify the
  programs you track. Verification is your job, per program, from primary
  sources.
- **One canonical interface, validated before use.** The status workflow
  borrows the shape of a unified adapter (`ccxt/ccxt`, MIT): one small
  canonical set of states, one entry point that validates the move
  before mutating anything, and typed errors that tell you *which* rule
  failed instead of a generic failure. The tracker never fetches from
  the network, so there is no exchange to adapt — the same discipline
  is applied to the state machine instead. The CSV export follows the
  same idea in the other direction: one fixed canonical row schema per
  mode, so every consumer sees the same columns in the same order.
  Deeper `ccxt` lessons kept for later work: load the catalogue once
  and validate input against it before any request, typed errors with
  retry only for transient failures, and one contract test suite run
  against every adapter.
- **Memory that learns, at tracker scale.** Snapshots are retained
  observations and `compare` is the reflection over two of them — the
  retain/recall/reflect shape of `hindsightai/hindsight` (MIT), rewritten
  from scratch for this tool: no server, no embeddings, no LLM — just a
  dated JSON file per observation and a deterministic diff. The tracker
  remembers what it looked like yesterday, so "what changed since last
  week" is a command, not a memory exercise.
- **Render is a pure function of the record.** The calendar export
  treats rendering as deterministic: fixed property order, sorted
  events, hash-stable UIDs, a caller-fixed stamp — identical input,
  identical bytes, so an export can be diffed, cached, and re-imported
  safely. Disclosure is scoped the same way access is scoped in
  authorized-testing tools: the export carries only the fields its
  consumer needs, and anything sensitive (notes, log) requires an
  explicit opt-in flag.
- **Detectors find, the evaluator ranks.** The audit borrows the
  probe/detector/evaluator separation of `NVIDIA/garak`
  (Apache-2.0), rewritten from scratch at tracker scale: one small
  detector per inconsistency, registered in one table, and an
  evaluator that only aggregates. A detector never mutates a record
  and never decides the exit code; the evaluator never invents a
  finding. Adding a check is one function plus one registry row.
- **Untrusted input stays isolated until approved.** The import path
  borrows the isolation shape of `NVIDIA/NOCA` (Apache-2.0), rewritten
  from scratch at tracker scale: work from an untrusted source runs
  apart from the thing it could damage, its actions are recorded for
  inspection (the import plan), and a human-chosen policy — not the
  incoming data — decides what is allowed to take effect. Credentials
  never cross the boundary either: the secrets gate scans the
  incoming file in isolation, so a shared list cannot smuggle a
  seed-phrase-shaped string into your store.
- **Durable schedule, not a pile of missed runs.** Recurring tasks
  borrow the durable-workflow shape of `hatchet-dev/hatchet` (MIT),
  rewritten at tracker scale: the schedule state (`last_done`, next
  due) lives in the record itself, each run is checkpointed in the log,
  and the next run is scheduled from completion — the same reason a
  durable workflow resumes from stored state instead of replaying every
  missed tick. No server, no queue: one JSON file is the durability
  layer.
- **No secrets, ever.** The state file must never contain a seed phrase,
  private key, or API token. Run `validate --gate` before every commit, and
  keep `airdrops.json` out of any shared repo if it contains personal notes.

## Honest limits

- This tracker does not check whether a program is legitimate, still open,
  or paying out — it only organises what you already verified.
- Deadlines and due dates are only as good as the dates you entered.
- A program can change its terms after you record them; re-check the
  official source before acting.

## Examples

- `examples/airdrops-sample.json` — two fictional entries (clearly labelled)
  showing the full schema.
- `examples/report-sample.md` — the report generated from that sample file.
- `examples/record-sample.md` / `examples/record-sample.json` — the
  per-record report for one sample entry (`report --name ...`).
- `examples/export-sample.csv` / `examples/export-tasks-sample.csv` —
  the CSV export of the sample file, one row per airdrop / per task
  (`export` / `export --tasks`).
- `examples/snapshot-sample.json` — a snapshot of the sample file
  (`snapshot --label after`), showing the snapshot schema.
- `examples/calendar-sample.ics` — the calendar export of the sample
  file (`calendar --stamp 2026-12-18 --remind-days 1`): one due task,
  one deadline, each with a 1-day reminder.
- `examples/audit-sample.txt` — the hygiene audit of the sample
  file as of 2027-01-15 (`audit --as-of 2027-01-15`): one passed
  deadline still `active`, two stale records, one overdue task.
- `examples/diff-sample.md` — the diff between two snapshots of the
  sample file (`compare`), showing every change class in action.
- `examples/recurring-sample.txt` — a fictional daily-faucet record:
  completing a recurring task schedules the next run.
- `examples/import-sample.txt` — merging another store file into the
  sample file: a conflict blocks the import by default, then
  `--on-conflict newer` applies it.

## License

MIT — see `LICENSE`.
