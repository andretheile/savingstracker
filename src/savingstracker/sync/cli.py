"""CLI commands for headless FinTS bank sync (``savingstracker sync ...``)."""

from __future__ import annotations

import contextlib
import json
import signal
import sys
import threading
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Any

import psycopg
import typer

from savingstracker import db, logs
from savingstracker.cli import JsonOption, _json_default, emit, fail
from savingstracker.config import ConfigError
from savingstracker.sync import runner

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_MFA_REQUIRED = 3  # login waiting for TAN/app approval, or backfill stopped before finishing
EXIT_AUTH_REQUIRED = 4  # credentials missing/rejected or session invalid
EXIT_BUSY = 5  # another sync or backfill holds the advisory lock
EXIT_RATE_LIMITED = 75  # HTTP 429 / bank rate limit

# Backwards-compatible alias
NOT_FINISHED = EXIT_MFA_REQUIRED

app = typer.Typer(
    help="FinTS bank login, incremental sync, backfill, and status.",
    no_args_is_help=True,
)


def _emit_ndjson_line(data: Any) -> None:
    """Write a single compact JSON line to stdout and flush immediately."""
    line = json.dumps(data, default=_json_default, ensure_ascii=False, separators=(",", ":"))
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _fail_with_kind(
    message: str, *, as_json: bool, code: int, error_kind: str
) -> typer.Exit:
    redacted = logs.redact(message)
    if as_json:
        emit({"ok": False, "error": redacted, "error_kind": error_kind}, as_json=True)
    else:
        typer.echo(f"error: {redacted}", err=True)
    return typer.Exit(code)


def _exit_for_sync_error(exc: Exception, *, as_json: bool) -> typer.Exit:
    if isinstance(exc, runner.AuthRequiredError):
        return _fail_with_kind(
            str(exc), as_json=as_json, code=EXIT_AUTH_REQUIRED, error_kind="auth"
        )
    if isinstance(exc, runner.RateLimitedError):
        return _fail_with_kind(
            str(exc), as_json=as_json, code=EXIT_RATE_LIMITED, error_kind="rate_limit"
        )
    return _fail_with_kind(str(exc), as_json=as_json, code=EXIT_ERROR, error_kind="error")


@contextlib.contextmanager
def _database(json_out: bool, *, read_only: bool = False) -> Iterator[psycopg.Connection]:
    try:
        conn = db.connect_ro() if read_only else db.connect()
    except (ConfigError, psycopg.Error) as exc:
        raise fail(str(exc), as_json=json_out) from exc
    try:
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def _stop_on_sigterm() -> Iterator[threading.Event]:
    stop = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        yield stop
        return
    prev_term = signal.getsignal(signal.SIGTERM)
    prev_int = signal.getsignal(signal.SIGINT)

    def _handler(_signum: int, _frame: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, _handler)
    signal.signal(signal.SIGINT, _handler)
    try:
        yield stop
    finally:
        signal.signal(signal.SIGTERM, prev_term)
        signal.signal(signal.SIGINT, prev_int)


def _parse_date(raw: str | None, flag: str, json_out: bool) -> date | None:
    if raw is None:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise fail(f"{flag}: expected YYYY-MM-DD, got {raw!r}", as_json=json_out, code=2) from exc


def _resolve_code(raw_code: str | None) -> str | None:
    """Resolve ``--code -`` by reading one line from stdin (so TAN never appears in argv)."""
    if raw_code != "-":
        return raw_code
    line = sys.stdin.readline()
    value = line.strip()
    if value:
        logs.register_secret(value)
    return value


@app.command()
def login(
    code: Annotated[
        str | None,
        typer.Option(
            "--code",
            help="TAN code (or 'OK' after decoupled app approval). Pass '-' to read one line from stdin.",
        ),
    ] = None,
    confirm: Annotated[
        bool,
        typer.Option("--confirm", help="Confirm decoupled banking-app approval without typing a code."),
    ] = False,
    restart: Annotated[
        bool,
        typer.Option("--restart", help="Clear saved FinTS state and any pending TAN dialog first."),
    ] = False,
    json_out: JsonOption = False,
) -> None:
    """Two-step non-interactive FinTS login.

    Exit codes: 0 = signed in, 3 = mfa_required, 4 = auth_required, 75 = rate_limited, 1 = error.
    """
    resolved_code = _resolve_code(code)
    config = runner.load_sync_config()
    conn: psycopg.Connection | None = None
    try:
        conn = db.connect()
    except (ConfigError, psycopg.Error) as exc:
        typer.echo(f"note: login state is not recorded in the database ({exc})", err=True)

    try:
        outcome = runner.run_login(
            config,
            conn=conn,
            code=resolved_code,
            confirm=confirm,
            restart=restart,
        )
    except (ConfigError, runner.SyncError) as exc:
        raise _exit_for_sync_error(exc, as_json=json_out) from exc
    finally:
        if conn is not None:
            conn.close()

    payload = {
        "status": outcome.status,
        "decoupled": outcome.decoupled,
        "challenge": outcome.challenge or None,
        "message": outcome.message,
        "sync": outcome.sync_summary,
    }
    emit(payload, as_json=json_out, text=outcome.message)
    if outcome.status == "mfa_required":
        raise typer.Exit(EXIT_MFA_REQUIRED)


@app.command()
def once(
    since_days: Annotated[
        int | None,
        typer.Option("--since-days", help="Fetch transactions from the last N days."),
    ] = None,
    budget_s: Annotated[
        float | None,
        typer.Option(
            "--budget-s",
            help="Soft time budget in seconds; no new account fetch starts once reserve is hit.",
        ),
    ] = None,
    json_out: JsonOption = False,
) -> None:
    """Run one incremental FinTS bank sync pass (handles SIGTERM and ``--budget-s`` cooperatively)."""
    if budget_s is not None and budget_s <= 0:
        raise fail("--budget-s must be positive", as_json=json_out, code=2)

    config = runner.load_sync_config()
    with _database(json_out) as conn, runner.holding_lock(conn, runner.SYNC_LOCK_ID) as locked:
        if not locked:
            raise _fail_with_kind(
                "another sync is already running",
                as_json=json_out,
                code=EXIT_BUSY,
                error_kind="busy",
            )
        try:
            with _stop_on_sigterm() as stop:
                summary = runner.run_sync_once(
                    conn,
                    config,
                    since_days=since_days,
                    budget_s=budget_s,
                    should_stop=stop.is_set,
                )
        except runner.TanRequiredError as exc:
            emit(
                {
                    "ok": False,
                    "status": "mfa_required",
                    "error_kind": "mfa_required",
                    "decoupled": exc.decoupled,
                    "challenge": exc.challenge,
                    "message": str(exc),
                },
                as_json=json_out,
                text=str(exc),
            )
            raise typer.Exit(EXIT_MFA_REQUIRED) from exc
        except (ConfigError, runner.SyncError) as exc:
            raise _exit_for_sync_error(exc, as_json=json_out) from exc

    text = (
        f"sync completed: {summary.new_transactions} new transactions "
        f"across {summary.accounts} accounts (since {summary.since})"
    )
    emit(
        {
            "ok": True,
            "status": "synced",
            "finished": summary.finished,
            "result": summary,
            "summary": text,
            "warnings": summary.warnings,
        },
        as_json=json_out,
        text=text,
    )


@app.command()
def backfill(
    since: Annotated[str, typer.Option("--since", help="First day (YYYY-MM-DD).")],
    until: Annotated[
        str | None,
        typer.Option("--until", help="Last day (YYYY-MM-DD; default: today)."),
    ] = None,
    restart: Annotated[
        bool,
        typer.Option("--restart", help="Start over instead of resuming saved backfill progress."),
    ] = False,
    json_out: JsonOption = False,
) -> None:
    """Import historical bank transactions resumably across accounts.

    With ``--json``, streams NDJSON progress lines ``{"progress": 0.5, "note": "..."}`` followed
    by a final single-line summary containing ``"finished": true|false``. Exits 3 if stopped
    before finishing (progress is saved; re-run to continue).
    """
    first = _parse_date(since, "--since", json_out)
    last = _parse_date(until, "--until", json_out)
    assert first is not None
    config = runner.load_sync_config()

    def _progress(fraction: float, note: str) -> None:
        if json_out:
            _emit_ndjson_line({"progress": fraction, "note": note})

    with _database(json_out) as conn, runner.holding_lock(conn, runner.BACKFILL_LOCK_ID) as locked:
        if not locked:
            raise _fail_with_kind(
                "another backfill is already running",
                as_json=json_out,
                code=EXIT_BUSY,
                error_kind="busy",
            )
        try:
            with _stop_on_sigterm() as stop:
                summary = runner.run_backfill(
                    conn,
                    config,
                    since=first,
                    until=last,
                    restart=restart,
                    should_stop=stop.is_set,
                    on_progress=_progress if json_out else None,
                )
        except runner.TanRequiredError as exc:
            payload = {
                "ok": False,
                "finished": False,
                "status": "mfa_required",
                "error_kind": "mfa_required",
                "decoupled": exc.decoupled,
                "challenge": exc.challenge,
                "message": str(exc),
            }
            if json_out:
                _emit_ndjson_line(payload)
            else:
                typer.echo(str(exc))
            raise typer.Exit(EXIT_MFA_REQUIRED) from exc
        except (ConfigError, runner.SyncError) as exc:
            raise _exit_for_sync_error(exc, as_json=json_out) from exc

    if json_out:
        _emit_ndjson_line(summary)
    else:
        state_label = "finished" if summary.finished else "stopped (re-run to continue)"
        typer.echo(
            f"backfill {first.isoformat()}..{(last or date.today()).isoformat()} {state_label}: "
            f"{summary.new_transactions} new transactions across {summary.accounts} accounts"
        )
    if not summary.finished:
        raise typer.Exit(EXIT_MFA_REQUIRED)


@app.command()
def status(json_out: JsonOption = False) -> None:
    """Read-only status from Postgres and token directory (makes no bank network calls)."""
    config = runner.load_sync_config()
    with _database(json_out, read_only=True) as conn:
        report = runner.status_report(conn, config)
    emit(report, as_json=json_out, text=runner.status_text(report))
