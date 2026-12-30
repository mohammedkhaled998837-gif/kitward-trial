# Security

Kitward is a local command-line tool. It opens one SQLite database file that
you choose with `--db`; it does not listen on a network port and it does not
send data anywhere.

## What the audit actor is

Every mutation records an actor name (`--actor`, default `local`) in the
audit log. This is **attribution, not authentication**: anyone who can run
the command can pass any actor name. Treat the database file itself as the
security boundary. Kitward creates it with owner-only permissions (`0600`),
and backups and restores keep the same permissions.

## Data handling

- Amounts are integer cents; no payment credentials are stored. Payment rows
  record only kind, amount, a free-text method label and a note.
- Import files are validated field by field; unknown fields are refused
  rather than silently dropped, and each row either imports completely or is
  reported as an error.
- Exports contain exactly the table you ask for. Review an export before
  sharing it: customer names, contact details and balances are in there.

## Reporting a problem

Open an issue in the repository where you obtained Kitward, or contact the
maintainer named in `pyproject.toml`. Please do not include a live database
or customer data in a report.
