# Contributing

## Setup

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
```

## Checks

Every change must pass all of these before it is merged:

```sh
python -m pytest --cov=kitward --cov-fail-under=90
ruff check .
ruff format --check .
mypy
pip-audit
```

## Rules of the codebase

- Money is integer cents. Parse text amounts with `kitward.money.parse_money`;
  never use floats for money.
- Times are aware datetimes in UTC. Naive input is refused on purpose.
- Every mutation runs in one `store.transaction()` and writes an audit row
  with a non-blank actor.
- Errors are typed (`kitward.errors`) with stable codes. Exit codes: 0
  answered, 1 negative or partial answer, 2 unusable input or environment.
- No silent correction: invalid input, unknown fields and unparseable rows
  fail loudly. Partial results are reported as partial.
- Migrations in `kitward.store` are append-only. Never edit a shipped
  migration; add the next number.
- Tests assert outcomes (exact values, error codes, exit codes), not the
  shape of the code. Seed test data through domain functions where feasible.
- Keep modules focused and under roughly 300 lines; split at real seams.
