"""CLI commands for headless FinTS bank sync (``savingstracker sync ...``)."""

from __future__ import annotations

import contextlib
import json
import signal
import sys
import threading
import time
from collections.abc import Iterator
from datetime import date
from typing import Annotated, Any

import psycopg
import typer

from savingstracker import db, logs
from savingstracker.cli import JsonOption, _json_default, emit, fail
from savingstracker.config import ConfigError
from savingstracker.sync import profiles, runner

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


BankOption = Annotated[
    str | None,
    typer.Option(
        "--bank",
        help="Bank id from SAVINGSTRACKER_BANKS (default: all banks; required for login "
        "when several are configured).",
    ),
]

# When several banks report problems, the one that needs the user acts first.
_EXIT_PRIORITY = (EXIT_MFA_REQUIRED, EXIT_AUTH_REQUIRED, EXIT_RATE_LIMITED, EXIT_ERROR)


def _load_banks(bank: str | None, json_out: bool) -> list[profiles.BankConfig]:
    try:
        return profiles.select_banks(profiles.load_bank_configs(), bank)
    except ConfigError as exc:
        raise fail(str(exc), as_json=json_out, code=2) from exc


def _error_result(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, runner.AuthRequiredError):
        code, kind = EXIT_AUTH_REQUIRED, "auth"
    elif isinstance(exc, runner.RateLimitedError):
        code, kind = EXIT_RATE_LIMITED, "rate_limit"
    else:
        code, kind = EXIT_ERROR, "error"
    return {
        "ok": False,
        "status": "error",
        "error": logs.redact(str(exc)),
        "error_kind": kind,
        "exit_code": code,
    }


def _mfa_result(exc: runner.TanRequiredError) -> dict[str, Any]:
    return {
        "ok": False,
        "status": "mfa_required",
        "error_kind": "mfa_required",
        "decoupled": exc.decoupled,
        "challenge": exc.challenge,
        "message": str(exc),
        "exit_code": EXIT_MFA_REQUIRED,
    }


def _combined_exit(results: list[dict[str, Any]]) -> tuple[int, dict[str, Any] | None]:
    for code in _EXIT_PRIORITY:
        for result in results:
            if result.get("exit_code") == code:
                return code, result
    return EXIT_OK, None


def _public(result: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in result.items() if k != "exit_code"}


def _raise_single(failing: dict[str, Any], exit_code: int, json_out: bool) -> None:
    """Single-bank failure output, identical to the pre-multi-bank CLI (plus ``bank``)."""
    if failing["status"] == "mfa_required":
        emit(_public(failing), as_json=json_out, text=failing["message"])
        raise typer.Exit(exit_code)
    if json_out:
        emit(
            {"ok": False, "error": failing["error"], "error_kind": failing["error_kind"],
             "bank": failing.get("bank")},
            as_json=True,
        )
    else:
        typer.echo(f"error: {failing['error']}", err=True)
    raise typer.Exit(exit_code)


@app.command()
def login(
    code: Annotated[
        str | None,
        typer.Option(
            "--code",
            help="TAN / authenticator code (or 'OK' after app approval). Pass '-' to read one "
            "line from stdin.",
        ),
    ] = None,
    confirm: Annotated[
        bool,
        typer.Option("--confirm", help="Confirm decoupled banking-app approval without typing a code."),
    ] = False,
    restart: Annotated[
        bool,
        typer.Option("--restart", help="Clear saved bank session state and any pending login first."),
    ] = False,
    bank: BankOption = None,
    json_out: JsonOption = False,
) -> None:
    """Two-step non-interactive bank login (FinTS or Trade Republic).

    Exit codes: 0 = signed in, 3 = mfa_required, 4 = auth_required, 75 = rate_limited, 1 = error.
    """
    resolved_code = _resolve_code(code)
    configs = _load_banks(bank, json_out)
    if len(configs) > 1:
        known = ", ".join(c.bank_id for c in configs)
        raise fail(f"Several banks are configured ({known}); pass --bank", as_json=json_out, code=2)
    config = configs[0]
    conn: psycopg.Connection | None = None
    try:
        conn = db.connect()
    except (ConfigError, psycopg.Error) as exc:
        typer.echo(f"note: login state is not recorded in the database ({exc})", err=True)

    try:
        outcome = profiles.run_login(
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
        "bank": config.bank_id,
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
            help="Soft time budget in seconds for all banks together; no new account fetch "
            "starts once the reserve is hit.",
        ),
    ] = None,
    bank: BankOption = None,
    json_out: JsonOption = False,
) -> None:
    """Run one incremental sync pass over every configured bank (SIGTERM / ``--budget-s`` aware)."""
    if budget_s is not None and budget_s <= 0:
        raise fail("--budget-s must be positive", as_json=json_out, code=2)

    configs = _load_banks(bank, json_out)
    results: list[dict[str, Any]] = []
    with _database(json_out) as conn, runner.holding_lock(conn, runner.SYNC_LOCK_ID) as locked:
        if not locked:
            raise _fail_with_kind(
                "another sync is already running",
                as_json=json_out,
                code=EXIT_BUSY,
                error_kind="busy",
            )
        started = time.monotonic()
        with _stop_on_sigterm() as stop:
            for index, config in enumerate(configs):
                remaining = None if budget_s is None else budget_s - (time.monotonic() - started)
                if index > 0 and (stop.is_set() or (remaining is not None and remaining <= 1.0)):
                    results.append(
                        {
                            "bank": config.bank_id,
                            "ok": True,
                            "status": "skipped",
                            "finished": False,
                            "warnings": ["time budget or stop signal reached; deferred to next pass"],
                        }
                    )
                    continue
                try:
                    summary = profiles.run_sync_once(
                        conn,
                        config,
                        since_days=since_days,
                        budget_s=remaining,
                        should_stop=stop.is_set,
                    )
                except runner.TanRequiredError as exc:
                    results.append({"bank": config.bank_id, **_mfa_result(exc)})
                except (ConfigError, runner.SyncError) as exc:
                    results.append({"bank": config.bank_id, **_error_result(exc)})
                else:
                    results.append(
                        {
                            "bank": config.bank_id,
                            "ok": True,
                            "status": "synced",
                            "finished": summary.finished,
                            "result": summary,
                            "warnings": summary.warnings,
                        }
                    )

    exit_code, failing = _combined_exit(results)
    if len(results) == 1 and failing is not None:
        _raise_single(failing, exit_code, json_out)

    synced = [r for r in results if r["status"] == "synced"]
    new_tx = sum(r["result"].new_transactions for r in synced)
    accounts = sum(r["result"].accounts for r in synced)
    lines = []
    for r in results:
        if r["status"] == "synced":
            lines.append(
                f"{r['bank']}: {r['result'].new_transactions} new transactions "
                f"across {r['result'].accounts} accounts"
            )
        else:
            lines.append(f"{r['bank']}: {r['status']} - {r.get('message') or r.get('error') or ''}")
    if len(results) == 1:
        summary = results[0]["result"]
        text = (
            f"sync completed: {summary.new_transactions} new transactions "
            f"across {summary.accounts} accounts (since {summary.since})"
        )
    else:
        text = f"sync: {new_tx} new transactions across {accounts} accounts\n" + "\n".join(lines)
    payload: dict[str, Any] = {
        "ok": failing is None,
        "status": "synced" if failing is None else failing["status"],
        "finished": failing is None and all(r.get("finished") for r in results),
        "summary": text,
        "warnings": [w for r in results for w in (r.get("warnings") or [])],
        "banks": [_public(r) for r in results],
    }
    if len(results) == 1:
        payload["bank"] = results[0]["bank"]
        payload["result"] = results[0]["result"]
    if failing is not None:
        # Top-level fields of the bank that decides the exit code (e.g. which bank needs a TAN).
        payload.update(
            {k: v for k, v in _public(failing).items() if k not in ("ok", "status", "finished")}
        )
    emit(payload, as_json=json_out, text=text)
    if exit_code:
        raise typer.Exit(exit_code)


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
    bank: BankOption = None,
    json_out: JsonOption = False,
) -> None:
    """Import historical bank transactions resumably across banks and accounts.

    With ``--json``, streams NDJSON progress lines ``{"progress": 0.5, "note": "..."}`` followed
    by a final single-line summary containing ``"finished": true|false``. Exits 3 if stopped
    before finishing (progress is saved; re-run to continue).
    """
    first = _parse_date(since, "--since", json_out)
    last = _parse_date(until, "--until", json_out)
    assert first is not None
    configs = _load_banks(bank, json_out)
    total = len(configs)
    results: list[dict[str, Any]] = []

    with _database(json_out) as conn, runner.holding_lock(conn, runner.BACKFILL_LOCK_ID) as locked:
        if not locked:
            raise _fail_with_kind(
                "another backfill is already running",
                as_json=json_out,
                code=EXIT_BUSY,
                error_kind="busy",
            )
        with _stop_on_sigterm() as stop:
            for index, config in enumerate(configs):

                def _progress(fraction: float, note: str, _i: int = index, _id: str = config.bank_id) -> None:
                    if total == 1:
                        _emit_ndjson_line({"progress": fraction, "note": note})
                    else:
                        _emit_ndjson_line(
                            {"progress": round((_i + fraction) / total, 4), "note": f"{_id}: {note}"}
                        )

                if index > 0 and stop.is_set():
                    results.append({"bank": config.bank_id, "ok": True, "status": "skipped", "finished": False})
                    continue
                try:
                    summary = profiles.run_backfill(
                        conn,
                        config,
                        since=first,
                        until=last,
                        restart=restart,
                        should_stop=stop.is_set,
                        on_progress=_progress if json_out else None,
                    )
                except runner.TanRequiredError as exc:
                    results.append({"bank": config.bank_id, "finished": False, **_mfa_result(exc)})
                except (ConfigError, runner.SyncError) as exc:
                    results.append({"bank": config.bank_id, "finished": False, **_error_result(exc)})
                else:
                    results.append(
                        {
                            "bank": config.bank_id,
                            "ok": True,
                            "status": "backfilled",
                            "finished": summary.finished,
                            "result": summary,
                        }
                    )

    exit_code, failing = _combined_exit(results)
    if total == 1:
        only = results[0]
        if failing is not None:
            if failing["status"] == "mfa_required":
                if json_out:
                    _emit_ndjson_line(_public(failing))
                else:
                    typer.echo(failing["message"])
                raise typer.Exit(exit_code)
            _raise_single(failing, exit_code, json_out)
        summary = only["result"]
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
        return

    finished = failing is None and all(r.get("finished") for r in results)
    final = {
        "ok": failing is None,
        "finished": finished,
        "new_transactions": sum(r["result"].new_transactions for r in results if "result" in r),
        "accounts": sum(r["result"].accounts for r in results if "result" in r),
        "banks": [_public(r) for r in results],
    }
    if failing is not None:
        final.update({k: v for k, v in _public(failing).items() if k not in ("ok", "finished")})
    if json_out:
        _emit_ndjson_line(final)
    else:
        for r in results:
            detail = (
                f"{r['result'].new_transactions} new transactions"
                if "result" in r
                else (r.get("message") or r.get("error") or r["status"])
            )
            typer.echo(f"{r['bank']}: {r['status']} - {detail}")
    if exit_code:
        raise typer.Exit(exit_code)
    if not finished:
        raise typer.Exit(EXIT_MFA_REQUIRED)


@app.command()
def status(bank: BankOption = None, json_out: JsonOption = False) -> None:
    """Read-only status from Postgres and token directory (makes no bank network calls)."""
    configs = _load_banks(bank, json_out)
    with _database(json_out, read_only=True) as conn:
        reports = [profiles.status_report(conn, config) for config in configs]
        totals = runner.database_totals(conn)
    report = {**reports[0], **totals, "banks": reports}
    if len(reports) == 1:
        text = runner.status_text(report)
    else:
        text = "\n\n".join(runner.status_text({**r, **totals}) for r in reports)
    emit(report, as_json=json_out, text=text)
