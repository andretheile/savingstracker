"""CLI commands for headless FinTS bank sync (``savingstracker sync ...``)."""

from __future__ import annotations

import contextlib
import signal
import threading
from collections.abc import Iterator
from datetime import date
from typing import Annotated

import psycopg
import typer

from savingstracker import db
from savingstracker.cli import JsonOption, emit, fail
from savingstracker.config import ConfigError
from savingstracker.sync import runner

NOT_FINISHED = 3  # mfa_required / TAN or decoupled bank app approval pending

app = typer.Typer(help="FinTS bank login, incremental sync, backfill, and status.", no_args_is_help=True)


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
        raise fail(f"{flag}: expected YYYY-MM-DD, got {raw!r}", as_json=json_out) from exc


@app.command()
def login(
    code: Annotated[
        str | None,
        typer.Option("--code", help="TAN code (or 'OK'/empty string after decoupled app approval)."),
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
    """Two-step non-interactive FinTS login (exit 0 = signed in, 3 = mfa_required, 1 = error)."""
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
            code=code,
            confirm=confirm,
            restart=restart,
        )
    except (ConfigError, runner.SyncError) as exc:
        raise fail(str(exc), as_json=json_out) from exc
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
        raise typer.Exit(NOT_FINISHED)


@app.command()
def once(
    since_days: Annotated[
        int | None,
        typer.Option("--since-days", help="Fetch transactions from the last N days."),
    ] = None,
    json_out: JsonOption = False,
) -> None:
    """Run one incremental FinTS bank sync pass (handles SIGTERM cooperatively)."""
    config = runner.load_sync_config()
    with _database(json_out) as conn, runner.holding_lock(conn, runner.SYNC_LOCK_ID) as locked:
        if not locked:
            raise fail("another sync is already running", as_json=json_out)
        try:
            with _stop_on_sigterm() as stop:
                summary = runner.run_sync_once(
                    conn,
                    config,
                    since_days=since_days,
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
            raise typer.Exit(NOT_FINISHED) from exc
        except (ConfigError, runner.SyncError) as exc:
            raise fail(str(exc), as_json=json_out) from exc

    text = (
        f"sync completed: {summary.new_transactions} new transactions "
        f"across {summary.accounts} accounts (since {summary.since})"
    )
    emit(
        {
            "ok": True,
            "status": "synced",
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
    """Import historical bank transactions resumably across accounts."""
    first = _parse_date(since, "--since", json_out)
    last = _parse_date(until, "--until", json_out)
    assert first is not None
    config = runner.load_sync_config()

    with _database(json_out) as conn, runner.holding_lock(conn, runner.BACKFILL_LOCK_ID) as locked:
        if not locked:
            raise fail("another backfill is already running", as_json=json_out)
        try:
            with _stop_on_sigterm() as stop:
                summary = runner.run_backfill(
                    conn,
                    config,
                    since=first,
                    until=last,
                    restart=restart,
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
            raise typer.Exit(NOT_FINISHED) from exc
        except (ConfigError, runner.SyncError) as exc:
            raise fail(str(exc), as_json=json_out) from exc

    state = "finished" if summary.finished else "stopped (re-run to continue)"
    text = (
        f"backfill {first.isoformat()}..{(last or date.today()).isoformat()} {state}: "
        f"{summary.new_transactions} new transactions across {summary.accounts} accounts"
    )
    emit(summary, as_json=json_out, text=text)


@app.command()
def status(json_out: JsonOption = False) -> None:
    """Read-only status from Postgres and state directory (makes no bank network calls)."""
    config = runner.load_sync_config()
    with _database(json_out, read_only=True) as conn:
        report = runner.status_report(conn, config)
    emit(report, as_json=json_out, text=runner.status_text(report))
