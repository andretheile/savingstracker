"""PostgreSQL connections with PGOPTIONS / search_path preservation.

Used by ``savingstracker db`` migrations, read-only status queries, and URL/option helpers
shared with the SQLAlchemy async engine so that a Tilee-provisioned plain role owning a single
schema works identically across ``psycopg`` and ``asyncpg``.
"""

from __future__ import annotations

import os
import shlex
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import RowFactory, dict_row

from savingstracker.config import ConfigError, get_settings

DEFAULT_CONNECT_TIMEOUT_S = 10


def normalize_psycopg_url(url: str) -> str:
    """Convert SQLAlchemy or legacy Postgres URLs to a libpq/psycopg connection string."""
    raw = url.strip()
    if raw.startswith("postgresql+asyncpg://"):
        return "postgresql://" + raw[len("postgresql+asyncpg://") :]
    if raw.startswith("postgresql+psycopg://"):
        return "postgresql://" + raw[len("postgresql+psycopg://") :]
    if raw.startswith("postgresql+psycopg2://"):
        return "postgresql://" + raw[len("postgresql+psycopg2://") :]
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://") :]
    return raw


def normalize_asyncpg_url(url: str) -> tuple[str, str | None]:
    """Return ``(sqlalchemy_asyncpg_url, url_options)`` stripping libpq ``options=`` query param.

    ``asyncpg`` does not accept libpq's ``options`` query parameter; extracting it here lets us
    forward ``-c key=value`` settings via ``connect_args={"server_settings": ...}``.
    """
    raw = url.strip()
    if raw.startswith("sqlite"):
        return raw, None
    if raw.startswith("postgres://"):
        raw = "postgresql+asyncpg://" + raw[len("postgres://") :]
    elif raw.startswith("postgresql://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql://") :]
    elif raw.startswith("postgresql+psycopg://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql+psycopg://") :]
    elif raw.startswith("postgresql+psycopg2://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql+psycopg2://") :]

    parts = urlsplit(raw)
    if not parts.query:
        return raw, None

    kept: list[tuple[str, str]] = []
    extracted_options: str | None = None
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "options":
            extracted_options = value
        else:
            kept.append((key, value))
    cleaned = urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment)
    )
    return cleaned, extracted_options


def parse_pgoptions(options_str: str) -> dict[str, str]:
    """Parse libpq options like ``-c search_path=s1 -c TimeZone=UTC`` into server_settings."""
    if not options_str or not options_str.strip():
        return {}
    try:
        tokens = shlex.split(options_str)
    except ValueError:
        tokens = options_str.split()

    settings_map: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        assignment: str | None = None
        if tok == "-c" and i + 1 < len(tokens):
            assignment = tokens[i + 1]
            i += 2
        elif tok.startswith("-c") and len(tok) > 2:
            assignment = tok[2:]
            i += 1
        elif tok.startswith("--") and "=" in tok:
            assignment = tok[2:]
            i += 1
        else:
            i += 1

        if assignment and "=" in assignment:
            key, value = assignment.split("=", 1)
            key = key.strip()
            if key:
                settings_map[key] = value.strip()
    return settings_map


def database_url() -> str:
    """Resolve the Postgres URL from ``SAVINGSTRACKER_DATABASE_URL`` or ``DATABASE_URL``."""
    env_primary = os.environ.get("SAVINGSTRACKER_DATABASE_URL", "").strip()
    env_fallback = os.environ.get("DATABASE_URL", "").strip()
    configured = get_settings().effective_database_url
    raw = env_primary or env_fallback or configured
    if not raw:
        raise ConfigError(
            "SAVINGSTRACKER_DATABASE_URL (or DATABASE_URL) is not set"
        )
    if raw.startswith("sqlite"):
        raise ConfigError(
            "PostgreSQL URL required for psycopg connection (got SQLite URL)"
        )
    return normalize_psycopg_url(raw)


def _inherited_options(conninfo: str | None) -> str:
    """Options from ``conninfo`` when present, else ``PGOPTIONS`` (matching libpq precedence)."""
    if conninfo:
        try:
            raw = conninfo_to_dict(normalize_psycopg_url(conninfo)).get("options")
        except psycopg.ProgrammingError:
            raw = None
        if raw:
            return str(raw).strip()
    return os.environ.get("PGOPTIONS", "").strip()


def connection_options(
    conninfo: str | None = None,
    *,
    read_only: bool = False,
    statement_timeout_s: float | None = None,
    schema: str | None = None,
) -> str:
    """Build libpq ``options`` preserving ``PGOPTIONS`` / URL options (such as ``search_path``)."""
    opts: list[str] = []
    inherited = _inherited_options(conninfo)
    if inherited:
        opts.append(inherited)
    resolved_schema = (
        schema
        if schema is not None
        else (
            os.environ.get("SAVINGSTRACKER_DATABASE_SCHEMA", "").strip()
            or get_settings().savingstracker_database_schema.strip()
        )
    )
    if resolved_schema:
        opts.append(f"-c search_path={resolved_schema}")
    opts.append("-c TimeZone=UTC")
    if read_only:
        opts.append("-c default_transaction_read_only=on")
    if statement_timeout_s is not None:
        opts.append(f"-c statement_timeout={int(statement_timeout_s * 1000)}")
    return " ".join(opts)


def asyncpg_server_settings(
    url: str | None = None,
    *,
    schema: str | None = None,
) -> dict[str, str]:
    """Compute ``asyncpg`` ``server_settings`` preserving URL ``options=`` / ``PGOPTIONS``."""
    url_opts: str | None = None
    if url:
        _, url_opts = normalize_asyncpg_url(url)
    inherited = (url_opts or "").strip() or os.environ.get("PGOPTIONS", "").strip()
    server_settings = parse_pgoptions(inherited)

    resolved_schema = (
        schema
        if schema is not None
        else (
            os.environ.get("SAVINGSTRACKER_DATABASE_SCHEMA", "").strip()
            or get_settings().savingstracker_database_schema.strip()
        )
    )
    if resolved_schema:
        server_settings["search_path"] = resolved_schema
    server_settings.setdefault("TimeZone", "UTC")
    return server_settings


def connect(
    url: str | None = None,
    *,
    autocommit: bool = True,
    row_factory: RowFactory[Any] = dict_row,
    statement_timeout_s: float | None = None,
    read_only: bool = False,
) -> psycopg.Connection[Any]:
    """Open a ``psycopg`` connection preserving ``PGOPTIONS`` / schema settings."""
    target = normalize_psycopg_url(url) if url else database_url()
    return psycopg.connect(
        target,
        autocommit=autocommit,
        row_factory=row_factory,
        connect_timeout=DEFAULT_CONNECT_TIMEOUT_S,
        options=connection_options(
            target, read_only=read_only, statement_timeout_s=statement_timeout_s
        ),
    )


def connect_ro(
    url: str | None = None,
    *,
    row_factory: RowFactory[Any] = dict_row,
    statement_timeout_s: float | None = 30.0,
) -> psycopg.Connection[Any]:
    """Open a read-only ``psycopg`` connection with statement timeout."""
    return connect(
        url,
        autocommit=True,
        row_factory=row_factory,
        statement_timeout_s=statement_timeout_s,
        read_only=True,
    )
