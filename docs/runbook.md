# Runbook

Kitward keeps the business in one SQLite database file. There is no server
to restart and no account to recover: operating Kitward means protecting
that file, noticing operational problems early, and knowing how to get back
to a verified copy when something goes wrong.

Examples use `kitward.db` as the live database and `sam` as the actor.
Replace both with your own. Global options (`--db`, `--actor`, `--json`,
`--format`, `--log-level`, `--log-format`) go **before** the command:

```sh
kitward --db kitward.db --actor sam --json report balances --outstanding
```

`export` and `import` also have their own `--format` option after the
command; that one selects the file format, not the result rendering.

## Exit codes and where output goes

| Exit | Meaning | What to do |
| ---: | --- | --- |
| 0 | The command answered, or the change was made. | Nothing. |
| 1 | A negative or partial answer: not found, conflict, illegal state, a partial import, `doctor`/`health` findings, or an operator refusal. | Read the result or error code; fix the operational cause. The refused command did not make its change. |
| 2 | Unusable input or environment: bad flags, bad amounts or times, unreadable files, a database that cannot be opened, bad log or strict-mode configuration. | Fix the input, path, permissions or configuration before retrying. |

Results go to stdout. Errors and logs go to stderr, so scripts can capture
the answer without mixing in diagnostics. With `--json` (or
`--format json`), a typed error is a JSON object on stderr with a stable
`error` code; match on the code, not on the message text.

`--format csv` and `--format table` render list results only. Asking for
either on a single-record result (for example `asset show`) exits 2 with
`bad_render_input`; use text or JSON for records.

## Files Kitward reads

Several commands take a caller-held JSON definition file: discount codes
(`--codes-file`), rate cards (`--card-file`), document requirements
(`--requirements-file`), seasonal calendars (`--calendar-file`), depot
hours (`--hours-file`), customer tiers (`--tiers-file`), depot capacity
limits (`--limits-file`) and budgets (`--budgets-file`). These files must
contain **one JSON object**, not an array. Validate a definition before
the work that depends on it where a validate command exists:

```sh
kitward --db kitward.db discount-code validate --codes-file codes.json
kitward --db kitward.db rate-card validate --card-file rate-card.json
kitward --db kitward.db seasonal validate --calendar-file calendar.json
kitward --db kitward.db depot-hours validate --hours-file hours.json
kitward --db kitward.db customer-tier validate --tiers-file tiers.json
```

| Failure | Exit and code | What to do |
| --- | --- | --- |
| Definition or import file is missing or unreadable | 2, `bad_file` | Check the path and permissions, then retry. Nothing was imported or applied. |
| Definition file is not valid JSON, or its top level is an array or scalar instead of an object | 2, `bad_file` | Fix the file so it contains one JSON object. |
| Definition file is valid JSON but invalid for its command (for example overlapping seasons) | 2, with the domain code such as `seasonal_overlap`, `unknown_field` or a `bad_*` code | Fix the named definition; do not work around it by editing the database. |
| Import file is not valid JSON, or a JSON import is not an array of row objects | 2, `bad_import` | Fix the file shape. This is the opposite top-level shape from a definition file. |
| Some import rows are valid and some are not | 1, with per-row errors in the result | Valid rows were imported. Correct the reported rows and import those again; do not re-import the whole file blindly. |
| Restore source is missing or corrupt | 2, `bad_backup` | Choose another verified backup. The destination is not created or replaced. In strict mode a missing source is reported as `db_open`, because the operator check opens the source before restore validation. |
| Backup destination already exists, is a directory, or is the live database | 2, `backup_exists` or `bad_destination` | Choose a new dated destination. Use `--overwrite` only as a deliberate decision to destroy that recovery point. |

Backup and restore create missing destination directories. That is
convenient, but a mistyped path can therefore succeed in the wrong place:
check the returned `path` after either command. For `export --out`, create
the destination directory first and check the returned path and byte count.

## Day to day

- Attribute work with `--actor` so the audit trail says who did what:

  ```sh
  kitward --db kitward.db --actor sam rental checkout 12 --deposit-held 100.00
  ```

  The default actor is `local`. An actor string is attribution, not proof
  of identity; see "Strict operators" below for the registered-operator
  mode and its limits.
- The database file is created owner-only (`0600`), as are backups and
  restores. Keep it on a disk you back up, and do not loosen the
  permissions to share it: anyone who can write the file can rewrite the
  business.
- Kitward uses SQLite write-ahead logging, so `kitward.db-wal` and
  `kitward.db-shm` may sit beside the database while it is in use. Never
  copy, move or delete the main file on its own as a backup method, and
  never delete the `-wal` file to "fix" a problem. Use `kitward backup`.

### Morning checks

```sh
kitward --db kitward.db --actor sam health
kitward --db kitward.db --actor sam doctor
kitward --db kitward.db --actor sam report overdue
kitward --db kitward.db --actor sam maintenance due
kitward --db kitward.db --actor sam service-plan due
kitward --db kitward.db --actor sam report balances --outstanding
```

`health` answers "can this database be trusted, and what is in it?":
integrity, foreign-key violations, schema version, record counts, overdue
rentals and maintenance due. It exits 1 when its status is `degraded`.
`doctor` answers "what needs attention next?" and is read-only: it never
promotes a waitlist entry, expires a reservation or writes an audit row, so
it is safe to run at any time and safe to run twice. It exits 0 when every
check is `ok`, and 1 when the overall status is `warnings` or `critical`.
Use `doctor --at TIME` to evaluate the checks at a specific instant.

### Health and metrics checks

`kitward health` is the health check endpoint for schedulers and
container healthchecks: there is no HTTP server, so monitoring runs
the command and reads the exit code.

```sh
kitward --db kitward.db health          # exit 0 = ok, exit 1 = degraded
kitward --db kitward.db --json health   # machine-readable result
kitward --db kitward.db metrics --prometheus
```

The result's `status` is `ok` only when every hard check passes:
database integrity, foreign keys enforced on the connection with no
violations, schema version (the full migration set, not just the
maximum), and the database file existing, owner-only, writable and
in WAL journal mode. The `-wal`/`-shm` sidecars hold the same data,
so a group/world-accessible sidecar degrades health too; fix it with
`chmod 600` on the file and its sidecars rather than loosening
anything else. Overdue rentals and maintenance due are warnings:
they appear in `checks` and the counts but do not degrade the status.
When degraded, `reasons` names each failed hard check; treat any
degraded result as "stop writes, preserve the files" until the cause
is known (see "Corrupt or unreadable database"). A hand-edited or
hand-made `schema_migrations` table also reads as degraded, never as
a crash: health answers about broken databases, it does not join
them.

`metrics --prometheus` emits Prometheus text exposition for a scrape
job that runs the command: `kitward_up` mirrors health (1 ok, 0
degraded, and it still answers `kitward_up 0` on a broken database so
the alert fires instead of the scrape failing), plus schema version,
database and write-ahead-log size, foreign-key violations, overdue
rentals, maintenance due, records per entity table, entity counts by
status and money totals in cents. Each named health check is also a
gauge, `kitward_health_check_status{check="..."}` with 0 ok, 1
warning and 2 degraded, so an alert can name the failing check
instead of only reporting the database down:

```promql
kitward_up == 0
kitward_health_check_status == 2
kitward_health_check_status{check="overdue_rentals"} == 1
```

Alert on `kitward_up == 0` first; the counts and totals are for
dashboards. Sustained growth in `kitward_database_wal_size_bytes`
means checkpoints are not keeping up with writers. Both outputs name
operational data (database path, money totals), so keep them inside
your monitoring boundary — see `docs/security.md` for the full threat
model and secret-handling rules. The only secret Kitward reads is the
optional Sentry DSN, from `KITWARD_SENTRY_DSN` in the process
environment or from the owner-only file named by
`KITWARD_SENTRY_DSN_FILE` when a secret manager mounts secrets as
files (the file must be a regular file, owned by the running user,
mode `0600` or stricter, and a trailing newline is fine). It never
belongs in the repository, a `.env` you share, or a command line, and
it is never logged or included in an error payload.

### Doctor triage

Each check reports an exact `count` and up to five `sample_ids` to start
from. Work the checks in this order:

| Check | Severity | First action |
| --- | --- | --- |
| `database_integrity` | critical | Stop making changes. Every other figure is suspect. Preserve the database files and follow "Corrupt or unreadable database" below. |
| `overdue_rentals` | warning | Chase the returns: `report overdue`, then contact the customers. Late days bill at return. |
| `maintenance_due` | warning | Book service with `maintenance schedule`; check `service-plan due` for planned work as well. |
| `balances_over_credit_limit` | warning | Collect payment or agree a payment plan before further checkouts; `report aging` shows how old the debt is. |
| `blocked_customers_booked` | warning | A blocked customer still holds a confirmed future booking. Cancel it, or unblock the customer deliberately; checkout will refuse while blocked. |
| `waitlist_promotable` | warning | Run the waitlist promotion sweep so the customer gets the offer; the doctor only reports it. |
| `maintenance_assets_booked` | warning | An asset in maintenance holds confirmed bookings. Move the bookings to other assets or reschedule the maintenance before the start date. |
| `deposits_held_after_return` | warning | Refund the remaining deposit with `rental refund-deposit`, or record why it is being kept. |
| `stale_deliveries` | warning | The delivery or collection job is past its scheduled time and still open. Complete, fail or cancel it so fees and the manifest agree with reality. |

Warnings are operational, not corruption: the database is consistent, but
the business needs a decision. A warning that stays for days is a process
problem, not a Kitward problem.

## Backup

```sh
kitward --db kitward.db --actor sam backup /backups/kitward-2026-01-05.db
```

Backup copies through the SQLite backup API into a temporary owner-only
file, verifies the copy's integrity, and only then publishes it. It
refuses to overwrite an existing file unless you pass `--overwrite`, and
refuses to back up onto the live database file itself. A failed backup
never leaves a half-written file where a good one was expected.

Operating rules:

- Back up on a schedule that matches how much work you can afford to
  redo, and keep copies somewhere other than the disk holding the live
  database. Kitward makes the copy; retention, rotation and off-site
  storage are yours.
- Give each backup a new name (a date is enough) instead of routinely
  passing `--overwrite`. Overwriting destroys the previous recovery
  point before the new one has been proven.
- An export is not a backup. `export` writes one table as CSV or JSON for
  spreadsheets and imports; it cannot recreate the database.
- In strict operator mode, `backup` and `export` count as writes because
  they extract the whole database. A viewer cannot run them.

### Restore drill

Test a restore after every backup schedule change, and regularly
thereafter. An untested backup is a hope, not a backup. Restore to a
scratch file, never over the live database:

```sh
kitward restore /backups/kitward-2026-01-05.db /tmp/kitward-drill.db
kitward --db /tmp/kitward-drill.db health
kitward --db /tmp/kitward-drill.db doctor
kitward --db /tmp/kitward-drill.db report balances --outstanding
```

The drill passes when restore reports the expected `schema_version`,
`health` is `ok` with plausible counts, and spot checks (balances, a known
rental, recent audit rows) match what the business expects from that date.
Only then delete the scratch file. If the drill fails, the backup schedule
is broken even if every backup command exited 0: fix it before you need it.

## Restore

Restore validates the source before writing anything: the file must pass
SQLite's integrity and foreign-key checks, carry a contiguous
`schema_migrations` sequence at a version this Kitward knows, and contain
the tables those migrations create. A missing or corrupt source exits 2
with `bad_backup` and leaves the destination untouched. The restored file
is owner-only, and an existing destination is only replaced with
`--overwrite`.

To recover the live database:

1. Stop other Kitward commands against the live file. There is no server,
   but a second CLI process writing during the swap can lose work.
2. Preserve the current live files (`kitward.db`, and `-wal`/`-shm` if
   present) under a new name. Do not delete them; they are evidence and
   may hold work newer than the backup.
3. Restore the chosen backup to a **new** file and validate it:

   ```sh
   kitward --actor sam restore /backups/kitward-2026-01-05.db kitward-recovered.db
   kitward --db kitward-recovered.db health
   kitward --db kitward-recovered.db doctor
   ```

4. Reconcile work done after the backup was taken. The audit trail in the
   recovered file ends at backup time; anything later must be re-entered
   from external records.
5. With writers still stopped, put the recovered file in place as the
   live database, run `health` once more against the live path, then
   resume work and take a fresh backup.

Passing `--overwrite` to restore directly over the live file skips the
preserve-and-validate steps. Reserve it for a deliberate decision, not for
convenience.

## Corrupt or unreadable database

Symptoms: commands exit 2 with `db_open` (the file cannot be opened or is
not a database), `db_schema` (migration problem or a schema newer than
this Kitward), or `health`/`doctor` report integrity or foreign-key
damage. A file that is not a database at all fails before `health` can
produce a degraded report: expect the typed `db_open` error, not a
traceback. The failed command does not repair or rewrite the file.

1. Stop making changes. Do not keep retrying write commands against a
   damaged file.
2. Check the boring causes first: wrong `--db` path, a directory where a
   file was expected, permissions, a full disk, or a database copied
   without its `-wal` file. `db_open` covers all of these.
3. Preserve the database and any `-wal`/`-shm` files exactly as they are.
   Do not delete the `-wal` file, do not run repair tools against the
   only copy, and do not edit `schema_migrations` by hand.
4. Restore the latest verified backup to a new file and validate it as in
   "Restore" above. Reconcile newer work from external records.
5. If there is no usable backup, work on a copy, never the original, and
   treat recovery as a SQLite salvage job: whatever is recovered must
   pass `health` and `doctor` before it becomes the live database, and
   figures from a salvaged file should be reconciled against paper or
   bank records before they are trusted.

Running `init` is not a repair. It creates a missing database and applies
pending migrations to an existing one; it will refuse a corrupt file or a
newer schema rather than guess.

## Upgrades and migrations

Migrations are append-only and applied in order, each in its own
transaction, the first time any command opens the database. There is no
separate migrate command, and no downgrade path.

Before upgrading:

1. Note the current build and schema: `kitward --version` and
   `kitward --db kitward.db health` (see `schema_version`).
2. Take a backup and run the restore drill on it. This backup is your
   only way back.
3. Install the new Kitward, then run `init` deliberately so the migration
   happens at a chosen moment, not inside someone's first booking:

   ```sh
   kitward --db kitward.db --actor sam init
   kitward --db kitward.db health
   kitward --db kitward.db doctor
   ```

4. Confirm `health` is `ok`, `schema_version` moved as expected, and the
   morning checks look sane before resuming normal work.

If a migration fails, the command exits 2 with `db_schema` and that
migration is rolled back. Preserve the file, keep the error message, and
restore the pre-upgrade backup rather than retrying blindly.

Rolling back means running the old Kitward against the pre-upgrade
backup, restored to a new file. The old build refuses a database whose
schema is newer than it knows (`db_schema`), by design: silently opening
it could corrupt data the old code does not understand. Work recorded
after the upgrade must be reconciled by hand.

## Strict operators

By default `--actor` is free text recorded in the audit trail. Registering
operators gives actor codes an identity and a role:

- `admin` — everything, including managing operators and restore.
- `operator` — day-to-day write commands.
- `viewer` — read commands only. Export and backup count as writes.

Registration alone changes nothing. Enforcement is opt-in with
`KITWARD_REQUIRE_OPERATOR=1` and happens in CLI dispatch. In strict mode
the actor must exactly match an active operator's code (case-sensitive),
including for reads: there is no anonymous access. This is attribution
hardening, not authentication — anyone who can run the CLI can pass
`--actor` — so the database file and the host account remain the security
boundary. Do not present strict mode as a login system.

### Bootstrap

Create the first admin before turning enforcement on:

```sh
kitward --db kitward.db init
kitward --db kitward.db --actor sam operator create --code sam --name "Sam" --role admin
kitward --db kitward.db --actor sam operator create --code lee --name "Lee" --role operator
kitward --db kitward.db --actor sam operator create --code pat --name "Pat" --role viewer
kitward --db kitward.db operator list
export KITWARD_REQUIRE_OPERATOR=1
kitward --db kitward.db --actor sam doctor
```

If strict mode is already on and no active admin exists yet, `init` still
runs and `operator create` is allowed unauthenticated so the first admin
can be created. Create an **admin first**: the opening lasts only while no
active admin exists, and once one does, operator creation and
deactivation are admin-only. The last active admin cannot be deactivated
(`last_admin`); create a replacement admin before deactivating the old
one, so the bootstrap opening can never reopen.

Refusals to expect, all exit 1: `operator_unknown` (actor not
registered), `operator_inactive`, `operator_readonly` (viewer attempting
a write, export or backup), and `operator_forbidden` (non-admin
attempting operator management or restore). An unrecognised
`KITWARD_REQUIRE_OPERATOR` value exits 2 with `bad_require_operator`
rather than silently disabling enforcement. Use `1` for on and `0` (or
unset) for off; `true`/`yes`/`on` and `false`/`no`/`off` are also
accepted, but the numeric forms leave the least room for doubt in a
service definition.

Restore in strict mode checks the actor against the operators **inside
the backup being restored**, and requires an active admin there. A backup
from before operators existed has nobody registered, so strict restore
refuses every actor. Restoring one is a deliberate break-glass act: unset
`KITWARD_REQUIRE_OPERATOR`, restore, bootstrap an admin, then turn strict
mode back on. The same break-glass applies if every admin is locked out:
whoever controls the host and the database file can always turn
enforcement off, which is exactly why file and host permissions matter
more than the setting. Record break-glass use outside Kitward; the audit
trail will show the actor string, not the reason.

## Logging

Logs go to stderr; command results stay on stdout. Configure with flags
(before the command) or environment variables:

```sh
kitward --db kitward.db --log-level WARNING --log-format json doctor
KITWARD_LOG_LEVEL=DEBUG KITWARD_LOG_FORMAT=text kitward --db kitward.db health
```

- Levels: `DEBUG`, `INFO` (default), `WARNING`, `ERROR`, `CRITICAL`.
- Formats: `text` (default) or `json`, one object per line for log
  collectors. `plain` is accepted as an alias for `text`.
- Flags override the environment. Blank values mean "use the default".
- An unknown level or format exits 2 (`bad_log_level` / `bad_log_format`)
  before any command runs, so a typo cannot silently change logging.

Kitward does not write or rotate log files. If a scheduler captures
stderr to a file, rotation and retention belong to the scheduler. Treat
captured logs as operational data: they can name records and actors.

`KITWARD_DB` sets the default database path when `--db` is omitted.
Setting it in a shell profile is convenient and dangerous in equal
measure: confirm which database a command will open before running a
write, especially during recovery work.

## Investigating with the audit trail

Every mutation records actor, action, entity and detail in the same
transaction as the change:

```sh
kitward --db kitward.db audit list --entity rental --id 12
kitward --db kitward.db audit list --limit 50
```

Use it to answer "who changed this, and when?" and to see how far a
recovered database's history goes. Read commands, `health`, `metrics` and
`doctor` write no audit rows.

## When something looks wrong

- Exit 2: fix the input or environment first. Nothing was written.
- Exit 1 with a conflict: the error names the asset and the clashing
  record. Check `reservation list`, `maintenance list` and
  `transfer list` for that asset, and `report calendar` for the window.
- `doctor` warnings: work the triage table above; they are business
  decisions, not faults.
- `health` degraded or `doctor` critical: stop writes, preserve the
  files, and follow the corruption procedure.
- Figures that do not reconcile: check `report statement` for the
  customer and the audit trail for the rental before adjusting anything.
  Corrections are explicit charges, payments, refunds or write-offs with
  notes, never edits to history.

## Routine schedule

| When | Do |
| --- | --- |
| Each morning | `health`, `doctor`, overdue, maintenance and service-plan due, outstanding balances. |
| Daily (or per shift) | Backup to a new dated file; copy it off the live disk. |
| Weekly | Restore drill to a scratch file; review operator list and audit trail. |
| Before any upgrade | Backup, restore drill, note version and schema, then `init`, `health`, `doctor`. |
| After any incident | Fresh backup of the recovered database; record what was lost and reconciled. |
