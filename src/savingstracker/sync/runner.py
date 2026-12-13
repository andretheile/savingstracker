"""Headless FinTS login, incremental sync, resumable backfill, and status reporting."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Mapping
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
    FinTSAdapter,
    _friendly_tan_error,
)
from savingstracker.banking.banks import (
    UnknownBankError,
    bank_name_for,
    normalize_blz,
    resolve_fints_url,
)
from savingstracker.banking.service import import_since_date
from savingstracker.classification.service import (
    reclassify_user_transactions,
    seed_default_categories,
)
from savingstracker.config import ConfigError, get_settings
from savingstracker.core.database import import_all_models, open_cli_session
from savingstracker.insights.service import set_securities_value, snapshot_user_accounts
from savingstracker.kpis.service import (
    ensure_builtin_kpis_seeded,
    evaluate_and_save_kpis_for_user,
    month_bounds,
)
from savingstracker.sync import state as st
from savingstracker.transactions.models import Transaction
from savingstracker.transactions.service import add_transaction
from savingstracker.users.models import User

logger = logging.getLogger(__name__)

# Postgres advisory lock IDs (distinct from migrate.ADVISORY_LOCK_ID)
SYNC_LOCK_ID = 0x5356_5453      # "SVTS"
BACKFILL_LOCK_ID = 0x5356_5442  # "SVTB"


_AUTH_ERROR_MARKERS = (
    "9910",
    "9930",
    "9931",
    "9942",
    "pin falsch",
    "pin ungültig",
    "pin ungueltig",
    "anmeldung fehlgeschlagen",
    "zugang gesperrt",
    "invalid credentials",
    "unauthorized",
    "http 401",
    "401 client error",
    "http 403",
    "403 client error",
)

_RATE_LIMIT_MARKERS = (
    "429",
    "too many requests",
    "rate limit",
    "rate-limit",
    "zu viele anfragen",
)


class SyncError(RuntimeError):
    """FinTS connection, persistence, or sync pass failed (exit 1)."""

    error_kind = "error"


class AuthRequiredError(SyncError):
    """Bank credentials missing, rejected, or session expired — login required (exit 4)."""

    error_kind = "auth"


class RateLimitedError(SyncError):
    """Bank returned HTTP 429 or throttled the connection — retry later (exit 75)."""

    error_kind = "rate_limit"


class TanRequiredError(RuntimeError):
    """Bank requested a TAN or decoupled app approval; dialog paused in token_dir (exit 3)."""

    def __init__(self, message: str, *, challenge: str = "", decoupled: bool = False) -> None:
        super().__init__(message)
        self.challenge = challenge
        self.decoupled = decoupled


def _classify_exception(exc: Exception, *, prefix: str, friendly: str | None = None) -> SyncError:
    """Map an arbitrary exception to AuthRequiredError, RateLimitedError, or SyncError."""
    if isinstance(exc, (AuthRequiredError, RateLimitedError, SyncError)):
        return exc
    detail = friendly if friendly is not None else str(exc)
    lowered = detail.lower()
    if any(marker in lowered for marker in _RATE_LIMIT_MARKERS):
        return RateLimitedError(f"{prefix}: {detail}")
    if any(marker in lowered for marker in _AUTH_ERROR_MARKERS):
        return AuthRequiredError(f"{prefix}: {detail}")
    return SyncError(f"{prefix}: {detail}")


DEFAULT_BANK_ID = "default"
LEGACY_ENV_PREFIX = "SAVINGSTRACKER_BANK"


@dataclass(frozen=True)
class SyncConfig:
    """One FinTS bank login (the single legacy bank, or one entry of ``SAVINGSTRACKER_BANKS``)."""

    bank_blz: str
    bank_login: str
    bank_pin: str
    fints_url: str
    fints_product_id: str
    state_dir: Path
    bank_name: str = ""
    database_url: str = ""
    bank_id: str = DEFAULT_BANK_ID
    env_prefix: str = LEGACY_ENV_PREFIX
    url_env: str = "SAVINGSTRACKER_FINTS_URL"
    url_error: str = ""

    kind = "fints"

    @property
    def token_dir(self) -> Path:
        return self.state_dir

    @property
    def has_credentials(self) -> bool:
        return bool(self.bank_blz and self.bank_login and self.bank_pin)

    def state_key(self, name: str) -> str:
        """``sync_state`` key; the legacy single bank keeps the unsuffixed keys."""
        return name if self.bank_id == DEFAULT_BANK_ID else f"{name}:{self.bank_id}"

    def require_credentials(self) -> None:
        missing = []
        if not self.bank_blz:
            missing.append(f"{self.env_prefix}_BLZ")
        if not self.bank_login:
            missing.append(f"{self.env_prefix}_LOGIN")
        if not self.bank_pin:
            missing.append(f"{self.env_prefix}_PIN")
        if missing:
            raise AuthRequiredError(
                f"Missing required bank environment variable(s): {', '.join(missing)}"
            )
        if not self.fints_url:
            raise ConfigError(
                f"{self.url_error or 'No FinTS URL configured.'} (set {self.url_env})"
            )


def default_token_dir(environ: Mapping[str, str] | None = None) -> Path:
    cfg = get_settings()
    env = os.environ if environ is None else environ
    raw_dir = (
        env.get("SAVINGSTRACKER_TOKEN_DIR")
        or env.get("SAVINGSTRACKER_STATE_DIR")
        or cfg.savingstracker_token_dir
        or cfg.savingstracker_state_dir
    ).strip()
    return Path(raw_dir).expanduser() if raw_dir else cfg.token_dir


def default_database_url(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return (
        env.get("SAVINGSTRACKER_DATABASE_URL")
        or env.get("DATABASE_URL")
        or get_settings().effective_database_url
    ).strip()


def fints_product_id(environ: Mapping[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return (
        env.get("FINTS_PRODUCT_ID") or get_settings().fints_product_id or DEFAULT_FINTS_PRODUCT_ID
    ).strip()


def build_fints_config(
    *,
    blz: str,
    login: str,
    pin: str,
    configured_url: str,
    state_dir: Path,
    bank_id: str = DEFAULT_BANK_ID,
    env_prefix: str = LEGACY_ENV_PREFIX,
    url_env: str = "SAVINGSTRACKER_FINTS_URL",
    name: str = "",
    environ: Mapping[str, str] | None = None,
) -> SyncConfig:
    """Resolve the FinTS URL / bank name for one login (unknown BLZ -> error on use)."""
    blz = normalize_blz(blz)
    url_error = ""
    try:
        fints_url = resolve_fints_url(blz, configured_url) if blz or configured_url else ""
    except UnknownBankError as exc:
        fints_url, url_error = "", str(exc)
    return SyncConfig(
        bank_blz=blz,
        bank_login=login.strip(),
        bank_pin=pin.strip(),
        fints_url=fints_url,
        fints_product_id=fints_product_id(environ),
        state_dir=state_dir,
        bank_name=name.strip() or bank_name_for(blz),
        database_url=default_database_url(environ),
        bank_id=bank_id,
        env_prefix=env_prefix,
        url_env=url_env,
        url_error=url_error,
    )


def load_sync_config() -> SyncConfig:
    """Build the legacy single-bank :class:`SyncConfig` from ``SAVINGSTRACKER_BANK_*``."""
    cfg = get_settings()
    return build_fints_config(
        blz=os.environ.get("SAVINGSTRACKER_BANK_BLZ") or cfg.savingstracker_bank_blz,
        login=os.environ.get("SAVINGSTRACKER_BANK_LOGIN") or cfg.savingstracker_bank_login,
        pin=os.environ.get("SAVINGSTRACKER_BANK_PIN") or cfg.savingstracker_bank_pin,
        configured_url=os.environ.get("SAVINGSTRACKER_FINTS_URL") or cfg.savingstracker_fints_url,
        state_dir=default_token_dir(),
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
    kpis_updated: int = 0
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
    budget_s: float | None = None,
    on_progress: Callable[[float, str], None] | None = None,
) -> tuple[list[BankAccountInfo], dict[str, list[RawTransaction]], bool, list[str]]:
    """Pull SEPA accounts, live balances, and transactions on an already-open FinTS dialog."""
    deadline = (time.monotonic() + budget_s) if budget_s is not None and budget_s > 0 else None
    reserve_s = min(10.0, budget_s / 2.0) if budget_s is not None and budget_s > 0 else 0.0

    accounts = adapter._fetch_accounts_sync(client)
    tx_by_iban: dict[str, list[RawTransaction]] = {}
    warnings: list[str] = []
    finished = True
    skip = {i.replace(" ", "").upper() for i in (skip_ibans or set())}
    total = len(accounts)

    for idx, acc in enumerate(accounts, start=1):
        if should_stop and should_stop():
            finished = False
            warnings.append("stopped cooperatively before all accounts finished")
            break
        if deadline is not None and (deadline - time.monotonic()) < reserve_s:
            finished = False
            warnings.append(
                f"time budget ({budget_s:g}s) reached after {idx - 1}/{total} accounts; "
                "remaining accounts deferred to next pass"
            )
            break

        norm_iban = (acc.iban or "").replace(" ", "").upper()
        if norm_iban and norm_iban in skip:
            if on_progress is not None and total > 0:
                on_progress(round(idx / total, 4), f"account {idx}/{total} (cached)")
            continue

        raw_txs = adapter._fetch_transactions_sync(client, acc.iban, since)
        if until is not None:
            raw_txs = [tx for tx in raw_txs if tx.transaction_date <= until]
        tx_by_iban[acc.iban] = raw_txs
        if on_progress is not None and total > 0:
            on_progress(round(idx / total, 4), f"account {idx}/{total}")

    return accounts, tx_by_iban, finished, warnings


async def _persist_imported_data(
    database_url: str,
    *,
    bank_name: str,
    accounts: list[BankAccountInfo],
    tx_by_iban: dict[str, list[RawTransaction]],
    since: date,
    until: date | None,
    finished: bool,
    warnings: list[str] | None = None,
) -> ImportSummary:
    """Persist fetched accounts, live balances, and deduplicated transactions into Postgres."""
    import_all_models()
    summary = ImportSummary(
        since=since,
        until=until,
        finished=finished,
        warnings=list(warnings or []),
    )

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
                    name=b_acc.display_name or f"{bank_name} ({b_acc.iban[-4:]})",
                    iban=b_acc.iban,
                    currency=b_acc.currency,
                    initial_balance=float(b_acc.balance) if b_acc.balance is not None else 0.0,
                    is_depot=b_acc.is_depot,
                    include_in_household=b_acc.include_in_household,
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
                            external_id=r_tx.external_id,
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
            await set_securities_value(session, acc, b_acc.securities_value)

        await apply_default_household_selection(session)
        await snapshot_user_accounts(session, user.id)
        summary.classified = await reclassify_user_transactions(session, user.id)
        period_start, period_end = month_bounds()
        snapshots = await evaluate_and_save_kpis_for_user(
            session, user.id, period_start, period_end
        )
        summary.kpis_updated = len(snapshots)

    return summary


# ── High-level commands ────────────────────────────────────────────────────


def _record_auth_error(
    conn: psycopg.Connection[Any] | None, err: SyncError, ts: datetime, config: Any
) -> None:
    if conn is None:
        return
    st.set_sync_state(
        conn,
        config.state_key("bank_auth"),
        {
            "status": "error",
            "error": str(err),
            "error_kind": err.error_kind,
            "updated_at": ts.isoformat(),
        },
        now=ts,
    )


def _record_sync_error(
    conn: psycopg.Connection[Any] | None, err: SyncError, ts: datetime, config: Any
) -> None:
    if conn is None:
        return
    st.set_sync_state(
        conn,
        config.state_key("sync_status"),
        {
            "ok": False,
            "error": str(err),
            "error_kind": err.error_kind,
            "failed_at": ts.isoformat(),
        },
        now=ts,
    )


def run_login(
    config: SyncConfig,
    *,
    conn: psycopg.Connection[Any] | None = None,
    code: str | None = None,
    confirm: bool = False,
    restart: bool = False,
    now: datetime | None = None,
    client_factory: Callable[[SyncConfig, bytes | None], Any] | None = None,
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
    factory = client_factory or _create_fints_client
    ts = now or st.utc_now()
    try:
        config.require_credentials()
    except AuthRequiredError as exc:
        _record_auth_error(conn, exc, ts, config)
        raise

    adapter = FinTSAdapter()

    if restart:
        st.clear_tan_pending(config.state_dir)
        st.clear_fints_state(config.state_dir)

    # Step 2: finish a pending TAN / decoupled app approval
    if code is not None or confirm:
        pending = st.load_tan_pending(config.state_dir, now=ts)
        if pending is None:
            err = SyncError(
                "No pending bank approval found (or it expired). "
                "Start again with `savingstracker sync login`."
            )
            _record_auth_error(conn, err, ts, config)
            raise err

        tan_value = "" if confirm else (code or "")
        sync_summary: ImportSummary | None = None
        try:
            from fints.client import NeedRetryResponse

            tan_response = NeedRetryResponse.from_data(pending["tan_response_data"])
            if pending["decoupled"]:
                tan_response.decoupled = True

            client = factory(config, pending["client_data"])
            with client.resume_dialog(pending["dialog_data"]):
                adapter._submit_tan(client, tan_response, tan_value, pending["decoupled"])
                if pending["kind"] in ("sync_once", "backfill"):
                    since = (
                        date.fromisoformat(pending["since"])
                        if pending.get("since")
                        else import_since_date()
                    )
                    until = date.fromisoformat(pending["until"]) if pending.get("until") else None
                    accounts, tx_by_iban, finished, warnings = _fetch_from_open_client(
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
                            warnings=warnings,
                        )
                    )
            blob = client.deconstruct(including_private=False)
            st.save_fints_state(config.state_dir, blob)
            st.clear_tan_pending(config.state_dir)
        except Exception as exc:
            st.clear_tan_pending(config.state_dir)
            err = _classify_exception(
                exc, prefix="TAN verification failed", friendly=_friendly_tan_error(exc)
            )
            _record_auth_error(conn, err, ts, config)
            if pending["kind"] in ("sync_once", "backfill"):
                _record_sync_error(conn, err, ts, config)
            raise err from exc

        if conn is not None:
            st.set_sync_state(
                conn,
                config.state_key("bank_auth"),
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
                    config.state_key("sync_status"),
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
                "`savingstracker sync login --code -` (passing OK or the TAN on stdin)."
            ),
        )

    saved_state = st.load_fints_state(config.state_dir)
    try:
        client = factory(config, saved_state)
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
                        config.state_key("bank_auth"),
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
                        f"{challenge} Then run `savingstracker sync login --code -` "
                        "(passing OK or the TAN on stdin)."
                    ),
                )
        blob = client.deconstruct(including_private=False)
        st.save_fints_state(config.state_dir, blob)
    except Exception as exc:
        err = _classify_exception(exc, prefix="FinTS login failed")
        _record_auth_error(conn, err, ts, config)
        raise err from exc

    if conn is not None:
        st.set_sync_state(
            conn,
            config.state_key("bank_auth"),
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
    budget_s: float | None = None,
    now: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    client_factory: Callable[[SyncConfig, bytes | None], Any] | None = None,
    persist_fn: Callable[..., Any] | None = None,
) -> ImportSummary:
    """Execute one incremental FinTS sync pass.

    Raises :class:`TanRequiredError` if the bank challenges for TAN / decoupled app approval
    (after pausing the FinTS dialog in ``tan_pending.json`` so ``sync login --code -`` can
    complete both authentication and import).
    """
    factory = client_factory or _create_fints_client
    ts = now or st.utc_now()
    try:
        config.require_credentials()
    except AuthRequiredError as exc:
        _record_auth_error(conn, exc, ts, config)
        _record_sync_error(conn, exc, ts, config)
        raise

    adapter = FinTSAdapter()
    since = since_date or (
        date.today() - timedelta(days=since_days)
        if since_days is not None
        else import_since_date()
    )
    saved_state = st.load_fints_state(config.state_dir)

    try:
        client = factory(config, saved_state)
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
                    config.state_key("bank_auth"),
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
                    f"{challenge} Approve and run `savingstracker sync login --code -` "
                    "(passing OK or the TAN on stdin).",
                    challenge=challenge,
                    decoupled=is_decoupled,
                )

            accounts, tx_by_iban, finished, warnings = _fetch_from_open_client(
                client,
                adapter,
                since=since,
                until=until_date,
                skip_ibans=skip_ibans,
                should_stop=should_stop,
                budget_s=budget_s,
                on_progress=on_progress,
            )

        blob = client.deconstruct(including_private=False)
        st.save_fints_state(config.state_dir, blob)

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
                warnings=warnings,
            )
        )
    except TanRequiredError:
        raise
    except Exception as exc:
        err = _classify_exception(exc, prefix="FinTS sync failed")
        if isinstance(err, AuthRequiredError):
            _record_auth_error(conn, err, ts, config)
        _record_sync_error(conn, err, ts, config)
        raise err from exc

    st.set_sync_state(
        conn,
        config.state_key("sync_status"),
        {
            "ok": True,
            "last_synced_at": ts.isoformat(),
            "accounts": summary.accounts,
            "new_transactions": summary.new_transactions,
            "classified": summary.classified,
            "finished": summary.finished,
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
    on_progress: Callable[[float, str], None] | None = None,
    client_factory: Callable[[SyncConfig, bytes | None], Any] | None = None,
    persist_fn: Callable[..., Any] | None = None,
) -> ImportSummary:
    """Resumable historical import across accounts; persists completed IBANs in ``sync_state``."""
    ts = now or st.utc_now()
    prev = None if restart else st.get_sync_state(conn, config.state_key("backfill"))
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
        on_progress=on_progress,
        client_factory=client_factory,
        persist_fn=persist_fn,
    )
    all_done = sorted(done_ibans | set(summary.completed_ibans))
    summary.completed_ibans = all_done
    st.set_sync_state(
        conn,
        config.state_key("backfill"),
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
    """Read-only status report from Postgres and token_dir (makes zero bank network calls)."""
    sync_status = st.get_sync_state(conn, config.state_key("sync_status")) or {}
    bank_auth = st.get_sync_state(conn, config.state_key("bank_auth")) or {}
    backfill = st.get_sync_state(conn, config.state_key("backfill")) or {}

    pending = st.load_tan_pending(config.state_dir, now=now)
    has_state = st.fints_state_path(config.state_dir).is_file()

    return {
        "bank_id": config.bank_id,
        "bank_type": config.kind,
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
        **database_totals(conn),
    }


def database_totals(conn: psycopg.Connection[Any]) -> dict[str, Any]:
    """Account / transaction counts shared by every bank's status report."""
    acc_row = conn.execute("SELECT COUNT(*) AS n FROM accounts WHERE is_active").fetchone()
    tx_row = conn.execute(
        "SELECT COUNT(*) AS n, MAX(transaction_date) AS latest FROM transactions"
    ).fetchone()
    return {
        "accounts_count": int(acc_row["n"]) if acc_row else 0,
        "transactions_count": int(tx_row["n"]) if tx_row else 0,
        "latest_transaction_date": (
            tx_row["latest"].isoformat() if tx_row and tx_row["latest"] else None
        ),
    }


def status_text(report: dict[str, Any]) -> str:
    """Human-readable summary of :func:`status_report`."""
    if report.get("bank_type") == "traderepublic":
        session = "present" if report.get("has_session") else "absent"
        lines = [f"bank: {report['bank_name']} [{report.get('bank_id')}]", f"session: {session}"]
    else:
        lines = [
            f"bank: {report['bank_name']} (BLZ {report['bank_blz'] or 'unset'})"
            + (f" [{report['bank_id']}]" if report.get("bank_id") not in (None, DEFAULT_BANK_ID) else ""),
            f"fints_state: {'present' if report['has_fints_state'] else 'absent'}",
        ]
    lines += [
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
