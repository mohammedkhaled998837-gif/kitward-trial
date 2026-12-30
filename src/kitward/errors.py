"""Typed errors with stable codes and a documented exit-status contract.

Exit statuses, applied consistently by every command handler:

- 0: the command answered the question or completed the operation.
- 1: a negative or partial answer (not found, conflict, illegal state,
  insufficient balance, a booking that cannot be honoured).
- 2: unusable input or environment (bad values, unknown fields, a database
  that cannot be opened, a file that cannot be parsed).
"""

from __future__ import annotations


class KitwardError(Exception):
    """Base class for every error Kitward raises on purpose."""

    code = "error"
    exit_status = 1

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code

    def as_dict(self) -> dict[str, object]:
        return {"error": self.code, "message": self.message, "exit_status": self.exit_status}


class ValidationError(KitwardError):
    """Input that can never be accepted as given."""

    code = "validation"
    exit_status = 2


class NotFoundError(KitwardError):
    """A referenced record does not exist."""

    code = "not_found"
    exit_status = 1


class ConflictError(KitwardError):
    """The request clashes with existing state, such as a double booking."""

    code = "conflict"
    exit_status = 1


class StateError(KitwardError):
    """The record exists but its current state forbids the transition."""

    code = "state"
    exit_status = 1


class EnvironmentError_(KitwardError):
    """The database or a file could not be used at all."""

    code = "environment"
    exit_status = 2
