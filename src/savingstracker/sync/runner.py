"""Headless FinTS login, incremental sync, resumable backfill, and status reporting."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from sqlalchemy import func, select

from savingstracker.accounts.service import (
    apply_default_household_selection,
    create_account,
    find_account_by_iban,
)
from savingstracker.banking.adapters.base import BankAccountInfo, RawTransaction
from savingstracker.banking.adapters.fints_adapter import (
    DEFAULT_FINTS_PRODUCT_ID,
    DKB_FINTS_URL,
    KNOWN_FINTS_URLS,
    FinTSAdapter,
    _friendly_tan_error,
)
from savingstracker.banking.service import import_since_date
from savingstracker.classification.service import (
    reclassify_user_transactions,
    seed_default_categories,
)
from savingstracker.config import ConfigError, get_settings
from savingstracker.core.database import open_cli_session
from savingstracker.kpis.service import ensure_builtin_kpis_seeded
from savingstracker.sync import state as st
from savingstracker.transactions.models import Transaction
from savingstracker.transactions.service import add_transaction
from savingstracker.users.models import User

logger = logging.getLogger(__name__)

# Postgres advisory lock IDs (distinct from migrate.ADVISORY_LOCK_ID)
SYNC_LOCK_ID = 0x5356_5453      # "SVTS"
BACKFILL_LOCK_ID = 0x5356_5442  # "SVTB"

KNOWN_BANK_NAMES: dict[str, str] = {
    "12030000": "DKB",
    "10070024": "Deutsche Bank",
    "37010060": "Postbank",
    "50010517": "ING",
    "10040000": "Commerzbank",
    "70020270": "HypoVereinsbank",
}


class SyncError(RuntimeError):
    """FinTS connection or sync pass failed."""


class TanRequiredError(RuntimeError):
    """Bank requested a TAN or decoupled app approval; dialog paused in state_dir."""

    def __init__(self, message: str, *, challenge: str = "", decoupled: bool = False) -> None:
        super().__init__(message)
        self.challenge = challenge
        self.decoupled = decoupled


@dataclass(frozen=True)
class SyncConfig:
    bank_blz: str
    bank_login: str
    bank_pin: str
    fints_url: str
    fints_product_id: str
    state_dir: Path
    bank_name: str = ""
    database_url: str = ""

    @property
    def has_credentials(self) -> bool:
        return bool(self.bank_blz and self.bank_login and self.bank_pin)

    def require_credentials(self) -> None:
        missing = []
        if not self.bank_blz:
            missing.append("SAVINGSTRACKER_BANK_BLZ")
        if not self.bank_login:
            missing.append("SAVINGSTRACKER_BANK_LOGIN")
        if not self.bank_pin:
            missing.append("SAVINGSTRACKER_BANK_PIN")
        if missing:
            raise ConfigError(
                f"Missing required bank environment variable(s): {', '.join(missing)}"
            )


def load_sync_config() -> SyncConfig:
    """Build :class:`SyncConfig` from current environment variables / settings."""
    cfg = get_settings()
    blz = (os.environ.get("SAVINGSTRACKER_BANK_BLZ") or cfg.savingstracker_bank_blz).strip()
    login = (os.environ.get("SAVINGSTRACKER_BANK_LOGIN") or cfg.savingstracker_bank_login).strip()
    pin = (os.environ.get("SAVINGSTRACKER_BANK_PIN") or cfg.savingstracker_bank_pin).strip()
    raw_url = (os.environ.get("SAVINGSTRACKER_FINTS_URL") or cfg.savingstracker_fints_url).strip()
    fints_url = raw_url or KNOWN_FINTS_URLS.get(blz, DKB_FINTS_URL)
    product_id = (
        os.environ.get("FINTS_PRODUCT_ID") or cfg.fints_product_id or DEFAULT_FINTS_PRODUCT_ID
    ).strip()
    raw_state = (os.environ.get("SAVINGSTRACKER_STATE_DIR") or cfg.savingstracker_state_dir).strip()
    state_dir = Path(raw_state).expanduser() if raw_state else cfg.state_dir
    bank_name = KNOWN_BANK_NAMES.get(blz, f"Bank {blz}" if blz else "Bank")
    db_url = (
        os.environ.get("SAVINGSTRACKER_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or cfg.effective_database_url
    ).strip()
    return SyncConfig(
        bank_blz=blz,
        bank_login=login,
        bank_pin=pin,
        fints_url=fints_url,
        fints_product_id=product_id,
        state_dir=state_dir,
        bank_name=bank_name,
        database_url=db_url,
    )


@contextmanager
def holding_lock(conn: psycopg.Connection[Any], lock_id: int):
    """Try to acquire a Postgres session advisory lock without blocking."""
    row = conn.execute("SELECT pg_try_advisory_lock(%s) AS locked", (lock_id,)).fetchone()
    locked = bool(row["locked"] if isinstance(row, dict) else row[0])
    try:
        yield locked
    finally:
        if locked:
            conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))


@dataclass
class ImportSummary:
    accounts: int = 0
    new_transactions: int = 0
    classified: int = 0
    since: date | None = None
    until: date | None = None
    finished: bool = True
    warnings: list[str] = field(default_factory=list)
    completed_ibans: list[str] = field(default_factory=list)


@dataclass
class LoginOutcome:
    status: str  # "signed_in" | "mfa_required"
    message: str
    decoupled: bool = False
    challenge: str = ""
    sync_summary: ImportSummary | None = None


# ── Low-level FinTS dialog helpers ─────────────────────────────────────────


def _create_fints_client(config: SyncConfig, from_data: bytes | None = None) -> Any:
    from fints.client import FinTS3PinTanClient

    return FinTS3PinTanClient(
        config.bank_blz,
        config.bank_login,
        config.bank_pin,
        config.fints_url,
        customer_id=config.bank_login,
        product_id=config.fints_product_id,
        from_data=from_data,
    )


def _pause_and_save_tan(
    client: Any,
    tan_response: Any,
    config: SyncConfig,
    *,
    kind: str,
    since: date | None = None,
    until: date | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    mech = str(getattr(client, "selected_security_function", "") or "")
    is_decoupled = bool(getattr(tan_response, "decoupled", False)) or mech == "940"
    if is_decoupled:
        tan_response.decoupled = True
    challenge = str(
        getattr(tan_response, "challenge", None)
        or "Approve the login request in your banking app."
    )
    dialog_data = client.pause_dialog()
    client_data = client.deconstruct(including_private=True)
    tan_data = tan_response.get_data()
    st.save_tan_pending(
        config.state_dir,
        client_data=client_data,
        dialog_data=dialog_data,
        tan_response_data=tan_data,
        decoupled=is_decoupled,
        challenge=challenge,
        kind=kind,
        since=since.isoformat() if since else None,
        until=until.isoformat() if until else None,
        now=now,
    )
    return is_decoupled, challenge


def _fetch_from_open_client(
    client: Any,
    adapter: FinTSAdapter,
    *,
    since: date,
    until: date | None = None,
    skip_ibans: set[str] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[list[BankAccountInfo], dict[str, list[RawTransaction]], bool]:
    """Pull SEPA accounts, live balances, and transactions on an already-open FinTS dialog."""
    accounts = adapter._fetch_accounts_sync(client)
    tx_by_iban: dict[str, list[RawTransaction]] = {}
    finished = True
    skip = {i.replace(" ", "").upper() for i in (skip_ibans or set())}

    for acc in accounts:
        if should_stop and should_stop():
            finished = False
            break
        norm_iban = (acc.iban or "").replace(" ", "").upper()
        if norm_iban and norm_iban in skip:
            continue
        raw_txs = adapter._fetch_transactions_sync(client, acc.iban, since)
        if until is not None:
            raw_txs = [tx for tx in raw_txs if tx.transaction_date <= until]
        tx_by_iban[acc.iban] = raw_txs

    return accounts, tx_by_iban, finished


async def _persist_imported_data(
    database_url: str,
    *,
    bank_name: str,
    accounts: list[BankAccountInfo],
    tx_by_iban: dict[str, list[RawTransaction]],
    since: date,
    until: date | None,
    finished: bool,
) -> ImportSummary:
    """Persist fetched accounts, live balances, and deduplicated transactions into Postgres."""
    summary = ImportSummary(since=since, until=until, finished=finished)

    async with open_cli_session(database_url or None) as session:
        user = (
            await session.execute(
                select(User).where(User.is_active.is_(True)).order_by(User.created_at.asc())
            )
        ).scalars().first()
        if user is None:
            user = User(name="Household")
            session.add(user)
            await session.flush()

        await seed_default_categories(session)
        await ensure_builtin_kpis_seeded(session)

        for b_acc in accounts:
            acc = await find_account_by_iban(session, b_acc.iban, user_id=user.id)
            if not acc and b_acc.iban:
                acc = await create_account(
                    session=session,
                    user_id=user.id,
                    name=f"{bank_name} ({b_acc.iban[-4:]})",
                    iban=b_acc.iban,
                    currency=b_acc.currency,
                    initial_balance=float(b_acc.balance) if b_acc.balance is not None else 0.0,
                )
            if not acc:
                continue

            summary.accounts += 1

            raw_txs = tx_by_iban.get(b_acc.iban)
            if raw_txs is not None:
                for r_tx in raw_txs:
                    try:
                        await add_transaction(
                            session=session,
                            user_id=user.id,
                            account_id=acc.id,
                            tx_date=r_tx.transaction_date,
                            amount=r_tx.amount,
                            description=r_tx.description,
                            counterparty=r_tx.counterparty,
                            reference=r_tx.reference,
                            auto_classify=True,
                        )
                        summary.new_transactions += 1
                    except ValueError:
                        pass  # duplicate import_hash
                if b_acc.iban:
                    summary.completed_ibans.append(b_acc.iban.replace(" ", "").upper())

            if b_acc.balance is not None:
                tx_sum_stmt = select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                    Transaction.account_id == acc.id
                )
                tx_sum = (await session.execute(tx_sum_stmt)).scalar() or 0
                acc.initial_balance = b_acc.balance - Decimal(str(tx_sum))

        await apply_default_household_selection(session)
        summary.classified = await reclassify_user_transactions(session, user.id)

    return summary


# ── High-level commands ────────────────────────────────────────────────────


def run_login(
    config: SyncConfig,
    *,
    conn: psycopg.Connection[Any] | None = None,
    code: str | None = None,
    confirm: bool = False,
    restart: bool = False,
    now: datetime | None = None,
    client_factory: Callable[[SyncConfig, bytes | None], Any] = _create_fints_client,
    persist_fn: Callable[..., Any] | None = None,
) -> LoginOutcome:
    """Two-step non-interactive FinTS login / TAN confirmation.

    - Step 1 (``code is None`` and not ``confirm``): connects using BLZ/login/PIN. If the bank
      issues a TAN / decoupled app challenge, pauses the dialog to ``tan_pending.json`` (0600)
      and returns ``status="mfa_required"``.
    - Step 2 (``code`` provided or ``confirm=True``): resumes the paused dialog, submits the TAN
      or polls decoupled app approval, saves ``fints_state.bin`` (0600), and removes
      ``tan_pending.json``. If the paused dialog belonged to a ``sync_once`` / ``backfill``,
      completes the import within the approved dialog.
    """
    ts = now or st.utc_now()
    config.require_credentials()
    adapter = FinTSAdapter()

    if restart:
        st.clear_tan_pending(config.state_dir)
        st.clear_fints_state(config.state_dir)

    # Step 2: finish a pending TAN / decoupled app approval
    if code is not None or confirm:
        pending = st.load_tan_pending(config.state_dir, now=ts)
        if pending is None:
            raise SyncError(
                "No pending bank approval found (or it expired). "
                "Start again with `savingstracker sync login`."
            )
        from fints.client import NeedRetryResponse

        tan_response = NeedRetryResponse.from_data(pending["tan_response_data"])
        if pending["decoupled"]:
            tan_response.decoupled = True
        tan_value = "" if confirm else (code or "")

        client = client_factory(config, pending["client_data"])
        try:
            with client.resume_dialog(pending["dialog_data"]):
                adapter._submit_tan(client, tan_response, tan_value, pending["decoupled"])
                sync_summary: ImportSummary | None = None
                if pending["kind"] in ("sync_once", "backfill"):
                    since = (
                        date.fromisoformat(pending["since"])
                        if pending.get("since")
                        else import_since_date()
                    )
                    until = date.fromisoformat(pending["until"]) if pending.get("until") else None
                    accounts, tx_by_iban, finished = _fetch_from_open_client(
                        client, adapter, since=since, until=until
                    )
                    persister = persist_fn or _persist_imported_data
                    sync_summary = asyncio.run(
                        persister(
                            config.database_url,
                            bank_name=config.bank_name,
                            accounts=accounts,
                            tx_by_iban=tx_by_iban,
                            since=since,
                            until=until,
                            finished=finished,
                        )
                    )
            blob = client.deconstruct(including_private=True)
            st.save_fints_state(config.state_dir, blob)
            st.clear_tan_pending(config.state_dir)
        except Exception as exc:
            st.clear_tan_pending(config.state_dir)
            msg = _friendly_tan_error(exc)
            if conn is not None:
                st.set_sync_state(
                    conn,
                    "bank_auth",
                    {"status": "error", "error": msg, "updated_at": ts.isoformat()},
                    now=ts,
                )
            raise SyncError(f"TAN verification failed: {msg}") from exc

        if conn is not None:
            st.set_sync_state(
                conn,
                "bank_auth",
                {
                    "status": "signed_in",
                    "bank_blz": config.bank_blz,
                    "bank_name": config.bank_name,
                    "signed_in_at": ts.isoformat(),
                },
                now=ts,
            )
            if sync_summary is not None:
                st.set_sync_state(
                    conn,
                    "sync_status",
                    {
                        "ok": True,
                        "last_synced_at": ts.isoformat(),
                        "accounts": sync_summary.accounts,
                        "new_transactions": sync_summary.new_transactions,
                        "classified": sync_summary.classified,
                        "since": sync_summary.since.isoformat() if sync_summary.since else None,
                    },
                    now=ts,
                )

        msg = (
            f"Approved and synced {sync_summary.new_transactions} new transactions "
            f"across {sync_summary.accounts} accounts."
            if sync_summary is not None
            else f"Signed in to {config.bank_name} (BLZ {config.bank_blz}); FinTS state saved."
        )
        return LoginOutcome(status="signed_in", message=msg, sync_summary=sync_summary)

    # Step 1: check if a pending challenge already exists
    existing = st.load_tan_pending(config.state_dir, now=ts)
    if existing is not None:
        return LoginOutcome(
            status="mfa_required",
            decoupled=existing["decoupled"],
            challenge=existing["challenge"],
            message=(
                "A bank approval is already pending. Approve in your banking app, then run "
                "`savingstracker sync login --code OK` (or pass the TAN code with `--code`)."
            ),
        )

    saved_state = st.load_fints_state(config.state_dir)
    client = client_factory(config, saved_state)
    try:
        adapter._configure_tan_mechanism(client)
        with client:
            if getattr(client, "init_tan_response", None):
                is_decoupled, challenge = _pause_and_save_tan(
                    client,
                    client.init_tan_response,
                    config,
                    kind="login",
                    now=ts,
                )
                if conn is not None:
                    st.set_sync_state(
                        conn,
                        "bank_auth",
                        {
                            "status": "mfa_required",
                            "bank_blz": config.bank_blz,
                            "bank_name": config.bank_name,
                            "decoupled": is_decoupled,
                            "challenge": challenge,
                            "updated_at": ts.isoformat(),
                        },
                        now=ts,
                    )
                return LoginOutcome(
                    status="mfa_required",
                    decoupled=is_decoupled,
                    challenge=challenge,
                    message=(
                        f"{challenge} Then run `savingstracker sync login --code OK` "
                        "(or `--code <TAN>`)."
                    ),
                )
        blob = client.deconstruct(including_private=True)
        st.save_fints_state(config.state_dir, blob)
    except Exception as exc:
        if conn is not None:
            st.set_sync_state(
                conn,
                "bank_auth",
                {"status": "error", "error": str(exc), "updated_at": ts.isoformat()},
                now=ts,
            )
        raise SyncError(f"FinTS login failed: {exc}") from exc

    if conn is not None:
        st.set_sync_state(
            conn,
            "bank_auth",
            {
                "status": "signed_in",
                "bank_blz": config.bank_blz,
                "bank_name": config.bank_name,
                "signed_in_at": ts.isoformat(),
            },
            now=ts,
        )
    return LoginOutcome(
        status="signed_in",
        message=f"Signed in to {config.bank_name} (BLZ {config.bank_blz}); FinTS state saved.",
    )


def run_sync_once(
    conn: psycopg.Connection[Any],
    config: SyncConfig,
    *,
    since_days: int | None = None,
    since_date: date | None = None,
    until_date: date | None = None,
    skip_ibans: set[str] | None = None,
    kind: str = "sync_once",
    now: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    client_factory: Callable[[SyncConfig, bytes | None], Any] = _create_fints_client,
    persist_fn: Callable[..., Any] | None = None,
) -> ImportSummary:
    """Execute one incremental FinTS sync pass.

    Raises :class:`TanRequiredError` if the bank challenges for TAN / decoupled app approval
    (after pausing the FinTS dialog in ``tan_pending.json`` so ``sync login --code ...`` can
    complete both authentication and import).
    """
    ts = now or st.utc_now()
    config.require_credentials()
    adapter = FinTSAdapter()

    since = since_date or (
        date.today() - timedelta(days=since_days)
        if since_days is not None
        else import_since_date()
    )
    saved_state = st.load_fints_state(config.state_dir)
    client = client_factory(config, saved_state)

    try:
        adapter._configure_tan_mechanism(client)
        with client:
            if getattr(client, "init_tan_response", None):
                is_decoupled, challenge = _pause_and_save_tan(
                    client,
                    client.init_tan_response,
                    config,
                    kind=kind,
                    since=since,
                    until=until_date,
                    now=ts,
                )
                st.set_sync_state(
                    conn,
                    "bank_auth",
                    {
                        "status": "mfa_required",
                        "bank_blz": config.bank_blz,
                        "bank_name": config.bank_name,
                        "decoupled": is_decoupled,
                        "challenge": challenge,
                        "updated_at": ts.isoformat(),
                    },
                    now=ts,
                )
                raise TanRequiredError(
                    f"{challenge} Approve and run `savingstracker sync login --code OK` "
                    "(or `--code <TAN>`).",
                    challenge=challenge,
                    decoupled=is_decoupled,
                )

            accounts, tx_by_iban, finished = _fetch_from_open_client(
                client,
                adapter,
                since=since,
                until=until_date,
                skip_ibans=skip_ibans,
                should_stop=should_stop,
            )

        blob = client.deconstruct(including_private=True)
        st.save_fints_state(config.state_dir, blob)
    except TanRequiredError:
        raise
    except Exception as exc:
        st.set_sync_state(
            conn,
            "sync_status",
            {"ok": False, "error": str(exc), "failed_at": ts.isoformat()},
            now=ts,
        )
        raise SyncError(f"FinTS sync failed: {exc}") from exc

    persister = persist_fn or _persist_imported_data
    summary: ImportSummary = asyncio.run(
        persister(
            config.database_url,
            bank_name=config.bank_name,
            accounts=accounts,
            tx_by_iban=tx_by_iban,
            since=since,
            until=until_date,
            finished=finished,
        )
    )
    st.set_sync_state(
        conn,
        "sync_status",
        {
            "ok": True,
            "last_synced_at": ts.isoformat(),
            "accounts": summary.accounts,
            "new_transactions": summary.new_transactions,
            "classified": summary.classified,
            "since": since.isoformat(),
            "until": until_date.isoformat() if until_date else None,
        },
        now=ts,
    )
    return summary


def run_backfill(
    conn: psycopg.Connection[Any],
    config: SyncConfig,
    *,
    since: date,
    until: date | None = None,
    restart: bool = False,
    now: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    client_factory: Callable[[SyncConfig, bytes | None], Any] = _create_fints_client,
    persist_fn: Callable[..., Any] | None = None,
) -> ImportSummary:
    """Resumable historical import across accounts; persists completed IBANs in ``sync_state``."""
    ts = now or st.utc_now()
    prev = None if restart else st.get_sync_state(conn, "backfill")
    done_ibans: set[str] = set()
    if (
        prev
        and prev.get("since") == since.isoformat()
        and prev.get("until") == (until.isoformat() if until else None)
        and not prev.get("finished")
    ):
        done_ibans = set(prev.get("completed_ibans") or [])

    summary = run_sync_once(
        conn,
        config,
        since_date=since,
        until_date=until,
        skip_ibans=done_ibans,
        kind="backfill",
        now=ts,
        should_stop=should_stop,
        client_factory=client_factory,
        persist_fn=persist_fn,
    )
    all_done = sorted(done_ibans | set(summary.completed_ibans))
    st.set_sync_state(
        conn,
        "backfill",
        {
            "since": since.isoformat(),
            "until": until.isoformat() if until else None,
            "finished": summary.finished,
            "completed_ibans": all_done,
            "new_transactions": summary.new_transactions,
            "updated_at": ts.isoformat(),
        },
        now=ts,
    )
    return summary


def status_report(
    conn: psycopg.Connection[Any],
    config: SyncConfig,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only status report from Postgres and state_dir (makes zero bank network calls)."""
    sync_status = st.get_sync_state(conn, "sync_status") or {}
    bank_auth = st.get_sync_state(conn, "bank_auth") or {}
    backfill = st.get_sync_state(conn, "backfill") or {}

    acc_row = conn.execute(
        "SELECT COUNT(*) AS n FROM accounts WHERE is_active"
    ).fetchone()
    tx_row = conn.execute(
        "SELECT COUNT(*) AS n, MAX(transaction_date) AS latest FROM transactions"
    ).fetchone()

    pending = st.load_tan_pending(config.state_dir, now=now)
    has_state = st.fints_state_path(config.state_dir).is_file()

    return {
        "bank_blz": config.bank_blz or None,
        "bank_name": config.bank_name,
        "fints_url": config.fints_url,
        "has_credentials": config.has_credentials,
        "has_fints_state": has_state,
        "tan_pending": pending is not None,
        "tan_pending_kind": pending["kind"] if pending else None,
        "tan_pending_decoupled": pending["decoupled"] if pending else None,
        "auth": bank_auth,
        "sync": sync_status,
        "backfill": backfill,
        "accounts_count": int(acc_row["n"]) if acc_row else 0,
        "transactions_count": int(tx_row["n"]) if tx_row else 0,
        "latest_transaction_date": (
            tx_row["latest"].isoformat() if tx_row and tx_row["latest"] else None
        ),
    }


def status_text(report: dict[str, Any]) -> str:
    """Human-readable summary of :func:`status_report`."""
    lines = [
        f"bank: {report['bank_name']} (BLZ {report['bank_blz'] or 'unset'})",
        f"fints_state: {'present' if report['has_fints_state'] else 'absent'}",
        f"tan_pending: {'yes' if report['tan_pending'] else 'no'}",
        f"accounts: {report['accounts_count']}, transactions: {report['transactions_count']}",
    ]
    if report.get("latest_transaction_date"):
        lines.append(f"latest_transaction: {report['latest_transaction_date']}")
    last_sync = (report.get("sync") or {}).get("last_synced_at")
    if last_sync:
        lines.append(f"last_synced_at: {last_sync}")
    last_error = (report.get("sync") or {}).get("error")
    if last_error:
        lines.append(f"last_error: {last_error}")
    return "\n".join(lines)
