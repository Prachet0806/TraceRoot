"""Shared TraceRoot exception types."""

from __future__ import annotations


class InputError(ValueError):
    pass


class ConflictError(ValueError):
    pass


class QuarantineError(InputError):
    pass
