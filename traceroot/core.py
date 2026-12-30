"""Compatibility facade for the split core modules.

The implementation now lives in ``errors``, ``redaction``, ``storage``, ``claims``,
``report`` and ``ingestion``. Existing imports from ``traceroot.core`` keep working.
"""

from __future__ import annotations

from .errors import (  # noqa: F401
    ConflictError,
    InputError,
    QuarantineError,
)
from .redaction import (  # noqa: F401
    MAX_LOG_BYTES,
    REDACTION_VERSION,
    _SECRET_PATTERNS,
    _digest,
    _require_int,
    _require_text,
    redact,
    redact_structure,
)
from .storage import (  # noqa: F401
    SCHEMA_VERSION,
    _connect,
    _ensure_column,
    grant_user_role,
    record_audit_event,
    register_repository,
    set_repository_policy,
)
from .claims import (  # noqa: F401
    _failure_claim,
    _failure_claims,
    _record_diagnosis_evidence,
    _store_claim,
    _timed_mechanism,
)
from .report import (  # noqa: F401
    _build_report,
    delete_evidence,
    expire_evidence,
    get_cited_lines,
    get_report,
    markdown_report,
)
from .ingestion import (  # noqa: F401
    _store_step_timeline,
    ingest_fixture,
)
