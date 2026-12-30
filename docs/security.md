# Security and threat model

Kitward is a local command-line tool for equipment rental operations. It
opens one SQLite database file that you choose with `--db` (or
`KITWARD_DB`); it does not listen on a network port, has no user
accounts of its own, and sends nothing anywhere unless you explicitly
configure error tracking. This document states what Kitward protects,
what it deliberately does not, and how secrets and sensitive files are
handled, so operators can place it correctly inside their own controls.

## Assets worth protecting

- The database file: customers, contact details, balances, deposits
  held, rental history and the audit trail. This is the business
  record; losing or leaking it is the main incident.
- Backups and exports: a backup is the whole database, and an export is
  a whole table. Both carry the same sensitivity as the live file.
- The optional Sentry DSN: the only secret Kitward ever reads, from
  `KITWARD_SENTRY_DSN` or the mounted secret file named by
  `KITWARD_SENTRY_DSN_FILE`. Whoever holds it can submit events to
  that Sentry project.
- The audit trail's integrity: it is evidence of who did what, inside
  the same file it describes.

## Trust boundaries

| Boundary | What crosses it | Control |
| --- | --- | --- |
| Host account and filesystem | Anyone who can read or write the database file can read or rewrite the business. | Database, backups and restores are created owner-only (`0600`). Keep the file on an account and disk you control; do not loosen permissions to share it. |
| CLI invocation | `--actor` names who is acting; in strict mode the actor must be a registered operator with a suitable role. | Attribution always; opt-in enforcement with `KITWARD_REQUIRE_OPERATOR=1`. This is not authentication (see below). |
| Import and definition files | Caller-held CSV/JSON files describing customers, assets, pricing rules and similar. | Field-by-field validation, unknown fields refused, per-row errors, formula-injection neutralisation on CSV export and import. |
| Backup and restore files | A whole database moving between paths or machines. | Restore validates integrity, foreign keys, schema version and shape before writing; owner-only output; overwrite only when explicitly requested. |
| Logs and error tracking | Structured log lines on stderr; error payloads to registered hooks and, only when configured, Sentry. | Logs stay local unless you ship them. Sentry is off by default, tracing and default PII collection are disabled when on. |
| Health and metrics output | `health` and `metrics` report counts, schema version, database path and money totals. | Treat the output as operational data: it is meant for your monitoring, not for publication. There is no network endpoint; whoever runs the command sees the figures. |

## Threat model

In scope — Kitward defends against these:

- **Accidental corruption and bad input.** Typed validation refuses
  malformed money, times, codes and files before anything is written;
  multi-row writes run in one transaction, so a refused command leaves
  no partial change. `health` reports `degraded` (exit 1) instead of
  crashing on a damaged database, and restore refuses a corrupt or
  foreign-schema file before touching the destination.
- **Silent history rewriting through the CLI.** Corrections are
  explicit charges, payments, refunds or write-offs with notes; every
  mutation writes an audit row in the same transaction. There is no
  command to edit or delete audit rows.
- **Spreadsheet formula injection.** CSV exports and `--format csv`
  output neutralise cells that would execute as formulas, and import
  strips the protective prefix so values round-trip unchanged.
- **Log forging.** Log rendering escapes line breaks in values and
  stamps level, logger and timestamp after event fields, so a crafted
  record name cannot forge a second log line or spoof its origin.
- **Over-broad data extraction by a read-only operator.** In strict
  mode `viewer` operators cannot run writes, and `export`/`backup`
  count as writes because they extract the database.

Out of scope — Kitward does not defend against these; your host and
process controls must:

- **A hostile local user.** Anyone who can run the CLI against the
  file, or write the file directly with SQLite tools, can change
  anything, including the audit trail. Strict operator mode raises the
  bar for honest mistakes and casual misuse; it is attribution
  hardening, not a login system, because `--actor` is supplied by the
  caller.
- **A compromised host or stolen disk.** The database is not encrypted
  at rest by Kitward. Use full-disk or volume encryption and host
  account controls; backups need the same protection wherever they are
  stored.
- **Network attackers.** There is no listener to attack. If you wrap
  Kitward in a service, the wrapper owns authentication, transport
  security and rate limiting.
- **Malicious definition files from a trusted operator.** Pricing
  rules, rate cards and similar caller-held JSON are validated for
  shape and consistency, not for business wisdom. A wrong discount
  file is an operational error, not a breach.

## Secret management

Kitward needs no secret to run. The complete environment surface is:

| Variable | Secret? | Purpose |
| --- | --- | --- |
| `KITWARD_DB` | No | Default database path when `--db` is omitted. |
| `KITWARD_LOG_LEVEL` | No | `DEBUG`/`INFO`/`WARNING`/`ERROR`/`CRITICAL`. |
| `KITWARD_LOG_FORMAT` | No | `text` (default) or `json`. |
| `KITWARD_REQUIRE_OPERATOR` | No | `1` enables strict operator enforcement. |
| `KITWARD_SENTRY_DSN` | **Yes** | Enables Sentry error tracking when set. Unset means nothing leaves the machine. |
| `KITWARD_SENTRY_DSN_FILE` | No (path) | Path to a secret-manager mounted file holding the DSN, instead of the variable above. |
| `KITWARD_SECRET_BACKEND` | No | Secret resolution chain, comma-separated in order: `keyring`, `file`, `env`. Unset means `file,env` when `KITWARD_SECRETS_DIR` is set, else `env`. |
| `KITWARD_SECRETS_DIR` | No (path) | Directory of mounted secret files, one per secret, named after the secret (or lowercase). |
| `KITWARD_KEYRING_SERVICE` | No | OS keyring service name for the `keyring` backend (default `kitward`). |

Rules that follow from that:

- Keep the DSN in your process environment or secret manager, never in
  the repository, a definition file, a command line (visible in process
  listings) or a log. Kitward never logs the DSN: error payloads carry
  the stable error code, exit status and message, and configuration
  errors name the variable, never its value or the file's content.
- Prefer a secret manager over the plain environment. Kitward
  resolves secrets through an ordered backend chain
  (`KITWARD_SECRET_BACKEND`, for example `keyring,env`): the
  operating-system keyring via the optional `secrets` extra
  (`pip install .[secrets]`, provision with
  `python -m keyring set kitward KITWARD_SENTRY_DSN`), a directory of
  mounted secret files named by `KITWARD_SECRETS_DIR` (Docker
  secrets, Kubernetes secret volumes and systemd credentials all
  present this shape), then the environment (`<NAME>_FILE` or the
  plain variable; both set is refused). A backend that is configured
  but unusable — the `keyring` package missing, no OS keyring
  answering, the secrets directory absent — is a typed error, never
  a silent fallback, so a broken secret manager cannot quietly
  resurrect a stale environment value. Resolved secrets are held in
  a redacted value type whose every rendering is `[redacted]`; the
  plaintext is revealed only at the call site that uses it, and
  nothing is cached, so a rotated secret is picked up by the next
  lookup. Kitward never writes secrets.
- Prefer a secret manager (HashiCorp Vault, AWS Secrets Manager, GCP
  Secret Manager, a Kubernetes `Secret`, or your platform's
  equivalent) that delivers the DSN as a mounted file, and point
  `KITWARD_SENTRY_DSN_FILE` at it. Kitward reads the file when error
  tracking initialises, follows the symlink a Kubernetes secret volume
  presents, and refuses a file that is not a regular file owned by the
  effective user with owner-only permissions (`0600` or stricter), is
  empty, or holds anything but one DSN. Configure the mount so the
  file meets that bar (for example a Kubernetes secret volume with
  `defaultMode: 0o600` running as the file's owner); a world- or
  group-readable mount is refused, not silently accepted. Set only
  one of `KITWARD_SENTRY_DSN` and `KITWARD_SENTRY_DSN_FILE` — both
  set is an error rather than a guess about which secret is current.
- With Docker Compose, deliver the DSN as a Compose secret rather
  than an environment value. The shipped `docker-compose.yml`
  already wires this: the `kitward_sentry_dsn` secret is mounted at
  `/run/secrets/kitward_sentry_dsn` owned by uid/gid 10001 (the
  image's user) with mode `0600`, which is exactly the bar Kitward
  enforces on the file. It is optional (`required: false`) and the
  `KITWARD_SENTRY_DSN_FILE` pointer defaults to blank, so the stack
  runs with error tracking off until you enable it. To enable it:
  have your secret manager write the DSN, owner-only, to a file
  outside the checkout, then set in `.env`:

  ```dotenv
  KITWARD_EXTRAS=[sentry]
  KITWARD_SENTRY_DSN_FILE=/run/secrets/kitward_sentry_dsn
  KITWARD_SENTRY_DSN_SECRET_FILE=/absolute/path/from/secret/manager
  ```

  `KITWARD_EXTRAS` rebuilds the image with the Sentry extra (without
  it, a configured DSN is a typed error); it is a package name, not
  a secret. `KITWARD_SENTRY_DSN_SECRET_FILE` names the host file
  Compose reads the secret from; it defaults to
  `./secrets/kitward_sentry_dsn` for local use, but that path is
  inside the checkout, so prefer the absolute secret-manager path
  and never commit a real DSN file. If the pointer is set but the
  secret file is missing, nothing is mounted and Kitward refuses
  with a typed error naming the variable — configured-but-broken
  error tracking fails closed instead of silently turning off. Do
  not bake the DSN into the image with a build argument or `ENV` —
  image history is not a secret store.
- `.env` files are git-ignored (`.env`, `.env.*`); only
  `.env.example` is tracked, and it contains defaults with no secrets.
  If you keep a local `.env`, treat it as a secret file: owner-only
  permissions, never copied into backups or exports.
- Rotate the DSN in Sentry if it leaks, update it in the secret
  manager, then restart whatever runs Kitward so the next
  initialisation reads the new value; a mounted file that changes
  under a running process is not re-read until then. Revoke the old
  DSN in Sentry once the new one is live. There is no other
  credential to rotate: no passwords, API keys or payment credentials
  are stored. Payment rows record only kind, amount, a free-text
  method label and a note — never card numbers; do not put them in
  the note.
- Error tracking is an optional extra (`pip install .[sentry]`). With
  no DSN configured the SDK is never imported. With one configured,
  tracing is off and PII collection is restricted; only captured
  error payloads are sent.

### Delivering the DSN from a secret manager

Kitward's contract with any secret manager is the same small one: a
regular file, owned by the user Kitward runs as, mode `0600` or
stricter, containing exactly one DSN, named by
`KITWARD_SENTRY_DSN_FILE`. Everything else — authentication to the
manager, caching, refresh — belongs to the delivery agent, never to
Kitward, which holds no manager credentials of its own. Recipes that
meet the contract:

- **HashiCorp Vault.** Run Vault Agent (or the Vault Secrets Operator
  on Kubernetes) with a template that writes only the DSN value to the
  target path, with file permissions `0600` and the runtime user as
  owner. Point `KITWARD_SENTRY_DSN_FILE` at that path. Do not use a
  template that renders `KEY=value` lines: the file must hold the DSN
  alone, and a rendered assignment is refused as not-one-DSN.
- **AWS Secrets Manager.** Fetch the secret in your deployment step
  (instance role, ECS task role or CI OIDC role — not a long-lived
  access key on the host), write it to a tmpfs path such as
  `/run/secrets/kitward_sentry_dsn` with mode `0600`, and start
  Kitward with the pointer set. On ECS, the task definition's
  `secrets` block injects environment values; prefer mounting the
  fetched file over injecting `KITWARD_SENTRY_DSN`, which is visible
  in the task definition and process environment.
- **GCP Secret Manager.** Same shape: the workload identity fetches
  the latest version at deploy time and writes the owner-only file,
  or a CSI secrets-store volume mounts it. Pin a version if you need
  reproducible rollouts; otherwise `latest` plus the rotation steps
  below is enough for a single DSN.
- **Kubernetes.** Mount a `Secret` (sourced from your manager by the
  External Secrets Operator or the Secrets Store CSI driver) as a
  volume with `defaultMode: 0o600`, run the pod as the file's owner,
  and set `KITWARD_SENTRY_DSN_FILE` to the mount path. Kitward
  follows the symlink Kubernetes presents, so kubelet's atomic secret
  updates are picked up on the next process start. Never pass the
  DSN through `env.valueFrom.secretKeyRef` when the file mount is
  available: environment values leak into crash dumps and
  `kubectl describe` output more readily than mounted files.
- **Docker Compose.** Use the shipped secret wiring above; the host
  file named by `KITWARD_SENTRY_DSN_SECRET_FILE` is where your
  manager's agent writes, outside the checkout.

Whichever route you use, verify the delivery the way Kitward will:
the file exists, is owned by the runtime user, has no group/other
permission bits, and contains one line. A delivery that lands
group-readable is refused at startup with a typed error naming
`KITWARD_SENTRY_DSN_FILE` — that refusal is the control working, not
a reason to loosen the file.

### Rotating the DSN

1. Create the new DSN (a new client key) in Sentry; leave the old one
   enabled for now.
2. Update the secret in the manager, and let the delivery agent
   rewrite the mounted file. The new file must still be owner-only;
   some agents reset permissions on rewrite, so check the mode after
   the first rotation, not just at setup.
3. Restart whatever runs Kitward (new container, new invocation):
   the file is read when error tracking initialises, not watched.
4. Confirm events arrive under the new key, then revoke the old DSN
   in Sentry. Revoking first would silently drop error reports from
   any process still holding the old value.
5. If the rotation is because of a leak, also search where the old
   DSN may have been copied — shell history, CI logs, image layers,
   `.env` files in backups — and treat any host that held it in an
   environment variable as exposed until restarted.

## Strict operators

Registering operators gives actor codes an identity and a role
(`admin`, `operator`, `viewer`). Enforcement is opt-in with
`KITWARD_REQUIRE_OPERATOR=1` and happens in CLI dispatch:

- The actor must exactly match an active operator's code, including
  for reads; there is no anonymous access.
- Viewers are read-only; export and backup count as writes.
- Operator management and restore are admin-only. Restore checks the
  actor against the operators inside the backup being restored.
- The bootstrap opening (creating the first admin unauthenticated)
  lasts only while no active admin exists, and the last active admin
  cannot be deactivated, so it cannot reopen.
- An unrecognised `KITWARD_REQUIRE_OPERATOR` value is an error
  (exit 2), never a silent disable.

Break-glass: whoever controls the host can unset the variable. That is
deliberate — the file and host are the real boundary — but record any
break-glass use outside Kitward, because the audit trail shows the
actor string, not the reason. The runbook's "Strict operators" section
has the bootstrap and recovery procedure.

## Backups, exports and imports

- Backups are made through the SQLite backup API into a temporary
  owner-only file, integrity-verified, then published. A backup is
  exactly as sensitive as the live database: encrypt and access-control
  wherever it is stored, and keep copies off the live disk.
- Restore validates before writing and never replaces an existing
  destination without `--overwrite`. Validate a restored file with
  `health` and `doctor` before trusting it.
- Exports contain exactly the table requested, including customer
  names, contact details and balances. Review before sharing; prefer
  the narrowest table and delete exports when done.
- Imports validate every row, refuse unknown fields, cap row counts,
  and report per-row errors while committing the valid rows. Import
  files from outside should be treated as untrusted input and checked
  against the reported errors, not re-imported blindly.
- Never copy the live database file (or its `-wal`/`-shm` companions)
  by hand as a backup method; use `kitward backup` so the copy is
  consistent and verified.

## Health, metrics and monitoring

`kitward health` is the health check: it verifies database integrity,
foreign keys, schema version, and that the file exists and is writable
(the hard checks), and reports overdue rentals and maintenance due as
warnings beside entity counts; those warnings never degrade the
status on their own, so an overdue rental does not mark a container
unhealthy. Exit 0 means `ok`; exit 1 means `degraded`, with `reasons`
and a per-check list in the result. A scheduler or container
healthcheck can rely on the exit code alone — the shipped image's
`HEALTHCHECK` runs exactly `kitward --db /data/kitward.db health`
(opening the store creates or migrates the database first, so a
fresh volume passes). Do not healthcheck with `init`: it succeeds on
a degraded database and writes on every probe.

`kitward metrics --prometheus` emits Prometheus text exposition,
including `kitward_up` (1 when health is `ok`, 0 when degraded — it
still answers `kitward_up 0` on a broken database so alerts fire),
schema version, database size, entity counts by status and money
totals in cents. Scrape it by running the command from your monitoring
host; there is no HTTP endpoint to expose. Because the exposition
includes money totals and the health result includes the database
path, keep both inside your operational boundary.

## Dependencies and supply chain

The runtime dependency surface is deliberately small: `structlog`
(structured logging) is the only required dependency, pinned exactly
in `pyproject.toml`, and `sentry-sdk` is an optional extra
(`pip install .[sentry]`) that is imported only when a DSN is
configured. Everything else is the Python standard library,
including SQLite. Development tools (pytest, ruff, mypy, pip-audit)
are a separate `dev` extra and are not installed for end users.

Controls around that surface:

- **Locked resolution.** `uv.lock` records the exact resolved
  versions. CI installs with `uv sync --locked` (and the `uv`
  installer itself is version-pinned), so a dependency change that
  is not reflected in the lockfile fails the build instead of
  silently resolving to something unreviewed.
- **Vulnerability audit in CI.** Every push and pull request runs
  `pip-audit` against the locked environment, alongside lint,
  format, type checking and the test matrix. A known-vulnerable
  locked version is a red build, not a warning.
- **Weekly update proposals.** Dependabot
  (`.github/dependabot.yml`) checks the Python dependencies, the
  Dockerfile base image and the GitHub Actions versions weekly and
  opens grouped pull requests. Merging one still requires the full
  CI gate, including the audit, and regenerating `uv.lock` with
  `uv lock` when a Python version changes.
- **No vendored code.** Dependencies are installed from the package
  index at build/install time; no third-party code is copied into
  this repository, so the audit above covers the whole shipped
  dependency set.
- **Pinned workflow actions.** Every action in
  `.github/workflows/ci.yml` is pinned by full commit SHA, with the
  release version kept as a comment, so a moved or compromised tag
  cannot change what CI executes; Dependabot's github-actions
  ecosystem proposes SHA bumps as reviewable pull requests. CI also
  holds no secrets: there is no deploy or publish step to protect,
  and no step needs a credential beyond the default workflow token.
- **Least-privilege CI.** The workflow runs with
  `permissions: contents: read`, checkout does not persist
  credentials into the workspace, jobs carry timeouts, and it
  publishes nothing. A separate package job builds the sdist and
  wheel and smoke-tests the installed console script, so the
  artefact an operator installs is verified without CI ever
  distributing it.

If `pip-audit` or Dependabot flags a vulnerability in the locked
set: update the pin in `pyproject.toml`, regenerate `uv.lock`,
re-run the full test suite and the audit, and treat the fix as a
release-worthy change rather than batching it with feature work. If
the vulnerable package is the optional `sentry-sdk` and you do not
use error tracking, removing the extra removes the exposure entirely
— nothing imports it without a configured DSN.

## If you suspect a compromise

Because the database file is the boundary, treat these as incidents
and act in this order:

1. Stop running Kitward against the live file and copy it (plus any
   backups and exports you hold) somewhere read-only for evidence;
   do not "clean up" rows in place.
2. Rotate the Sentry DSN if one was configured and the host or a
   `.env` file may have been exposed; it is the only credential
   Kitward reads.
3. Restore service from the newest backup you can verify
   (`kitward restore`, then `health` and `doctor` on the restored
   file), on a host account you trust, rather than trusting the
   possibly modified live file or its audit trail.
4. Reconcile money from outside Kitward — bank records, payment
   receipts, signed handover sheets — because a hostile local user
   could have rewritten balances and the audit trail together.
5. Review who had filesystem access to the database, backups and
   exports, and tighten that before resuming normal operation;
   enable strict operator mode if casual misuse, rather than a
   hostile host, is the realistic risk.

## Reporting a problem

Open an issue in the repository where you obtained Kitward, or contact
the maintainer named in `pyproject.toml`. Please do not include a live
database, a backup, an export or customer data in a report; the error
code, Kitward version (`kitward --version`), schema version from
`health`, and a minimal reproduction against a scratch database are
enough.
