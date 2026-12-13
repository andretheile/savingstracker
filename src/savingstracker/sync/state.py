"""Persistent state helpers for headless FinTS sync (Postgres sync_state + 0600 token dir)."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import tempfile
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

FINTS_STATE_FILENAME = "fints_state.bin"
TAN_PENDING_FILENAME = "tan_pending.json"
TAN_PENDING_TTL_SECONDS = 900  # 15 minutes (banks usually close paused FinTS dialogs sooner)
_COMPRESSED_MAGIC = b"STZ1"


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def ensure_state_dir(state_dir: Path) -> Path:
    """Create ``state_dir`` with mode 0700 if needed."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(state_dir, 0o700)
    return state_dir


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    ensure_state_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
        with contextlib.suppress(OSError):
            os.chmod(path, 0o600)
    except Exception:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise


def fints_state_path(state_dir: Path) -> Path:
    return state_dir / FINTS_STATE_FILENAME


def tan_pending_path(state_dir: Path) -> Path:
    return state_dir / TAN_PENDING_FILENAME


def load_fints_state(state_dir: Path) -> bytes | None:
    """Return saved FinTS ``deconstruct()`` datablob (decompressing if wrapped) or None."""
    path = fints_state_path(state_dir)
    if not path.is_file():
        return None
    data = path.read_bytes()
    if not data:
        return None
    if data.startswith(_COMPRESSED_MAGIC):
        try:
            return zlib.decompress(data[len(_COMPRESSED_MAGIC) :])
        except zlib.error:
            return None
    return data


def save_fints_state(state_dir: Path, blob: bytes) -> Path:
    """Persist FinTS ``deconstruct()`` datablob with mode 0600, compressed when smaller."""
    path = fints_state_path(state_dir)
    compressed = _COMPRESSED_MAGIC + zlib.compress(blob, level=9)
    payload = compressed if len(compressed) < len(blob) else blob
    _atomic_write_bytes(path, payload)
    return path


def clear_fints_state(state_dir: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        fints_state_path(state_dir).unlink()


def save_tan_pending(
    state_dir: Path,
    *,
    client_data: bytes,
    dialog_data: bytes,
    tan_response_data: bytes,
    decoupled: bool,
    challenge: str,
    kind: str = "login",
    since: str | None = None,
    until: str | None = None,
    now: datetime | None = None,
) -> Path:
    """Persist a paused FinTS TAN dialog across CLI invocations (mode 0600)."""
    ts = (now or utc_now()).isoformat()
    payload = {
        "version": 1,
        "kind": kind,
        "decoupled": decoupled,
        "challenge": challenge,
        "since": since,
        "until": until,
        "created_at": ts,
        "client_data_b64": base64.b64encode(client_data).decode("ascii"),
        "dialog_data_b64": base64.b64encode(dialog_data).decode("ascii"),
        "tan_response_data_b64": base64.b64encode(tan_response_data).decode("ascii"),
    }
    path = tan_pending_path(state_dir)
    _atomic_write_bytes(path, json.dumps(payload, indent=2).encode("utf-8"))
    return path


def load_tan_pending(
    state_dir: Path,
    *,
    now: datetime | None = None,
    ttl_seconds: int = TAN_PENDING_TTL_SECONDS,
) -> dict[str, Any] | None:
    """Load pending TAN dialog state if present and not expired; deletes stale files."""
    path = tan_pending_path(state_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        created_at = datetime.fromisoformat(raw["created_at"])
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        current = now or utc_now()
        if current - created_at > timedelta(seconds=ttl_seconds):
            clear_tan_pending(state_dir)
            return None
        return {
            "kind": raw.get("kind", "login"),
            "decoupled": bool(raw.get("decoupled", False)),
            "challenge": str(raw.get("challenge", "")),
            "since": raw.get("since"),
            "until": raw.get("until"),
            "created_at": created_at,
            "client_data": base64.b64decode(raw["client_data_b64"]),
            "dialog_data": base64.b64decode(raw["dialog_data_b64"]),
            "tan_response_data": base64.b64decode(raw["tan_response_data_b64"]),
        }
    except Exception:
        clear_tan_pending(state_dir)
        return None


def clear_tan_pending(state_dir: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        tan_pending_path(state_dir).unlink()


# ── Postgres sync_state table helpers ──────────────────────────────────────


def get_sync_state(conn: psycopg.Connection[Any], key: str) -> dict[str, Any] | None:
    """Read a JSONB entry from ``sync_state`` in ``current_schema()``."""
    row = conn.execute("SELECT value FROM sync_state WHERE key = %s", (key,)).fetchone()
    if not row:
        return None
    val = row["value"] if isinstance(row, dict) else row[0]
    return val if isinstance(val, dict) else {"value": val}


def set_sync_state(
    conn: psycopg.Connection[Any],
    key: str,
    value: dict[str, Any],
    *,
    now: datetime | None = None,
) -> None:
    """Upsert a JSONB entry in ``sync_state``."""
    ts = now or utc_now()
    conn.execute(
        """
        INSERT INTO sync_state (key, value, updated_at)
        VALUES (%s, %s, %s)
        ON CONFLICT (key) DO UPDATE
        SET value = EXCLUDED.value,
            updated_at = EXCLUDED.updated_at
        """,
        (key, Jsonb(value), ts),
    )
