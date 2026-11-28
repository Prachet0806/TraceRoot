"""Database backend configuration and PostgreSQL/SQLite migration helpers."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .core import InputError, _connect


MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


@dataclass(frozen=True)
class DatabaseConfig:
    backend: str  # "sqlite" or "postgres"
    dsn: str

    @classmethod
    def from_environment(cls, default_sqlite: str | Path = "traceroot.sqlite3") -> DatabaseConfig:
        url = os.environ.get("TRACEROOT_DATABASE_URL", "")
        if url.startswith(("postgres://", "postgresql://")):
            return cls(backend="postgres", dsn=url)
        return cls(backend="sqlite", dsn=str(default_sqlite))


def list_postgres_migrations() -> list[Path]:
    if not MIGRATIONS_DIR.exists():
        return []
    return sorted(MIGRATIONS_DIR.glob("*.sql"))


def apply_postgres_migrations(dsn: str) -> list[str]:
    """Apply SQL migrations (including RLS policies) to PostgreSQL using psycopg."""
    try:
        import psycopg  # type: ignore[import-not-found]
    except ImportError as exc:
        raise InputError("Install psycopg[binary] to apply PostgreSQL migrations") from exc
    applied: list[str] = []
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            for path in list_postgres_migrations():
                cur.execute(path.read_text(encoding="utf-8"))
                applied.append(path.name)
        conn.commit()
    return applied


def ensure_sqlite_ready(db_path: str | Path) -> None:
    conn = _connect(db_path)
    conn.close()
