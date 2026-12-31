"""Trade Republic sync through its unofficial app API (via the ``pytr`` library).

Trade Republic offers no FinTS/HBCI access. This module signs in the way Trade Republic's own
web app does (phone number + PIN, then approval in the Trade Republic app or a code from an
authenticator app) and reads the cash balance and timeline transactions. It is **read-only**:
no order, savings-plan, alarm or payout call of pytr is ever used, and pytr's AWS WAF
token / headless-browser login paths are never used (``use_v2_login=True, waf_token=None``).

The API is unofficial and can change whenever Trade Republic updates its apps.
Install with ``pip install 'savingstracker[traderepublic]'``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import psycopg

from savingstracker import logs
from savingstracker.banking.adapters.base import BankAccountInfo, RawTransaction
from savingstracker.banking.service import import_since_date
from savingstracker.classification.service import IBAN_RE, normalize_iban
from savingstracker.config import ConfigError
from savingstracker.sync import runner
from savingstracker.sync import state as st

logger = logging.getLogger(__name__)

KIND = "traderepublic"
DEFAULT_NAME = "Trade Republic"
ROLES = ("depot", "household", "personal")
COOKIES_FILENAME = "tr_cookies.txt"
LOGIN_PENDING_FILENAME = "tr_login_pending.json"
LOGIN_PENDING_FALLBACK_TTL_S = 300
TIMELINE_PAGE_TIMEOUT_S = 15.0
TIMELINE_MAX_PAGES = 200
PORTFOLIO_TIMEOUT_S = 45.0

# Timeline events that move money between the TR cash account and its securities depot
# (pytr's TRADE_INVOICE / SAVEBACK / PRIVATE_MARKETS_ORDER groups). They are tagged
# ``TR:<eventType>`` in the reference so the built-in "Depot Transfer" rule catches them.
TRADE_EVENT_TYPES = frozenset(
    {
        "ORDER_EXECUTED",
        "TRADE_INVOICE",
        "TRADE_CORRECTED",
        "TRADING_TRADE_EXECUTED",
        "IPO_TRADE_EXECUTED",
        "SAVINGS_PLAN_EXECUTED",
        "SAVINGS_PLAN_INVOICE_CREATED",
        "TRADING_SAVINGSPLAN_EXECUTED",
        "BENEFITS_SPARE_CHANGE_EXECUTION",
        "SPARE_CHANGE_AGGREGATE",
        "BENEFITS_SAVEBACK_EXECUTION",
        "SAVEBACK_AGGREGATE",
        "ACQUISITION_TRADE_PERK",
        "PRIVATE_MARKET_FUND_TRADE_EXECUTED",
        "PRIVATE_MARKETS_ORDER_CREATED",
        "PRIVATE_MARKETS_TRADE_EXECUTED",
    }
)
_SKIPPED_STATUSES = frozenset({"CANCELED", "CANCELLED", "FAILED", "REJECTED", "PENDING", "CREATED"})


@dataclass(frozen=True)
class TradeRepublicConfig:
    bank_id: str
    phone: str
    pin: str
    state_dir: Path
    iban: str = ""
    bank_name: str = DEFAULT_NAME
    role: str = "depot"
    database_url: str = ""
    env_prefix: str = "SAVINGSTRACKER_BANK_TR"

    kind = KIND

    @property
    def bank_blz(self) -> None:
        return None

    @property
    def has_credentials(self) -> bool:
        return bool(self.phone and self.pin)

    def state_key(self, name: str) -> str:
        return f"{name}:{self.bank_id}"

    def require_credentials(self) -> None:
        missing = []
        if not self.phone:
            missing.append(f"{self.env_prefix}_LOGIN")
        if not self.pin:
            missing.append(f"{self.env_prefix}_PIN")
        if missing:
            raise runner.AuthRequiredError(
                "Missing Trade Republic environment variable(s): "
                f"{', '.join(missing)} (LOGIN is the phone number, PIN the 4-digit app PIN)"
            )


def build_config(
    bank_id: str, env: Mapping[str, str], env_prefix: str, token_root: Path
) -> TradeRepublicConfig:
    role = (env.get(f"{env_prefix}_ROLE") or "depot").strip().lower()
    if role not in ROLES:
        raise ConfigError(f"{env_prefix}_ROLE must be one of {', '.join(ROLES)} (got {role!r})")
    iban = normalize_iban(env.get(f"{env_prefix}_IBAN"))
    if iban and not IBAN_RE.fullmatch(iban):
        raise ConfigError(f"{env_prefix}_IBAN must be a German IBAN (DE + 20 digits)")
    return TradeRepublicConfig(
        bank_id=bank_id,
        phone=(env.get(f"{env_prefix}_LOGIN") or "").strip(),
        pin=(env.get(f"{env_prefix}_PIN") or "").strip(),
        state_dir=token_root / bank_id,
        iban=iban,
        bank_name=(env.get(f"{env_prefix}_NAME") or "").strip() or DEFAULT_NAME,
        role=role,
        database_url=runner.default_database_url(env),
        env_prefix=env_prefix,
    )


# ── Pending two-step login (token dir, mode 0600) ──────────────────────────


def cookies_path(state_dir: Path) -> Path:
    return state_dir / COOKIES_FILENAME


def login_pending_path(state_dir: Path) -> Path:
    return state_dir / LOGIN_PENDING_FILENAME


def save_login_pending(
    state_dir: Path,
    *,
    process_id: str,
    needs_authenticator: bool,
    expires_in_s: int,
    kind: str,
    since: date | None = None,
    until: date | None = None,
    now: datetime | None = None,
) -> None:
    ts = now or st.utc_now()
    payload = {
        "version": 1,
        "process_id": process_id,
        "needs_authenticator": needs_authenticator,
        "kind": kind,
        "since": since.isoformat() if since else None,
        "until": until.isoformat() if until else None,
        "created_at": ts.isoformat(),
        "expires_at": (ts + timedelta(seconds=max(30, expires_in_s))).isoformat(),
    }
    st.ensure_state_dir(state_dir)
    st._atomic_write_bytes(login_pending_path(state_dir), json.dumps(payload).encode("utf-8"))


def load_login_pending(state_dir: Path, *, now: datetime | None = None) -> dict[str, Any] | None:
    path = login_pending_path(state_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text("utf-8"))
        expires = datetime.fromisoformat(data["expires_at"])
    except (OSError, ValueError, KeyError, TypeError):
        clear_login_pending(state_dir)
        return None
    if (now or st.utc_now()) >= expires:
        clear_login_pending(state_dir)
        return None
    return data


def clear_login_pending(state_dir: Path) -> None:
    with contextlib.suppress(FileNotFoundError):
        login_pending_path(state_dir).unlink()


# ── pytr wrapper (the only place that touches pytr) ────────────────────────


class TradeRepublicClient:
    """Thin read-only wrapper around ``pytr.api.TradeRepublicApi`` (v2 web login only)."""

    def __init__(self, config: TradeRepublicConfig) -> None:
        try:
            from pytr.api import TradeRepublicApi
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise ConfigError(
                "Trade Republic support needs the optional extra: "
                "pip install 'savingstracker[traderepublic]'"
            ) from exc
        st.ensure_state_dir(config.state_dir)
        logs.register_secret(config.phone, config.pin)
        self._cookies = cookies_path(config.state_dir)
        self.securities_value: Decimal | None = None
        self._api = TradeRepublicApi(
            phone_no=config.phone,
            pin=config.pin,
            locale="de",
            save_cookies=True,
            cookies_file=str(self._cookies),
            use_v2_login=True,
            waf_token=None,
        )

    def _secure_cookies(self) -> None:
        with contextlib.suppress(OSError):
            os.chmod(self._cookies, 0o600)

    def resume(self) -> bool:
        ok = bool(self._api.resume_websession())
        self._secure_cookies()
        return ok

    def start_login(self) -> dict[str, Any]:
        countdown = int(self._api.initiate_weblogin())
        self._api.save_websession()
        self._secure_cookies()
        return {
            "process_id": str(self._api._process_id),
            "needs_authenticator": bool(self._api.weblogin_needs_authenticator),
            "expires_in_s": countdown,
        }

    def complete_login(self, pending: Mapping[str, Any], code: str | None) -> None:
        self._api._process_id = pending["process_id"]
        self._api._required_action = (
            "AUTHENTICATOR_VERIFICATION" if pending.get("needs_authenticator") else None
        )
        if self._cookies.is_file():
            self._api._websession.cookies.load(ignore_discard=True)
        self._api.complete_weblogin(code if pending.get("needs_authenticator") else None)
        self._secure_cookies()

    def account_key(self) -> str:
        """A stable synthetic account id (the securities account number, never another IBAN)."""
        settings = self._api.settings()
        sec_acc = str((settings or {}).get("securitiesAccountNumber") or "").strip()
        return f"TRADEREPUBLIC-{sec_acc}" if sec_acc else ""

    def fetch(
        self,
        *,
        since: date,
        until: date | None,
        deadline: float | None,
        should_stop: Callable[[], bool] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
        return asyncio.run(self._fetch(since, until, deadline, should_stop))

    async def _fetch(
        self,
        since: date,
        until: date | None,
        deadline: float | None,
        should_stop: Callable[[], bool] | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
        api = self._api
        items: list[dict[str, Any]] = []
        finished = True
        try:
            cash = await api._receive_one(api.cash(), timeout=TIMELINE_PAGE_TIMEOUT_S)
            after = None
            for _page in range(TIMELINE_MAX_PAGES):
                if (should_stop and should_stop()) or (
                    deadline is not None and time.monotonic() >= deadline
                ):
                    finished = False
                    break
                resp = await api._receive_one(
                    api.timeline_transactions(after=after), timeout=TIMELINE_PAGE_TIMEOUT_S
                )
                page = list((resp or {}).get("items") or [])
                reached_older = False
                for item in page:
                    day = event_date(item)
                    if day is None:
                        continue
                    if day < since:
                        reached_older = True
                        break
                    if until is None or day <= until:
                        items.append(item)
                after = ((resp or {}).get("cursors") or {}).get("after")
                if reached_older or not after or not page:
                    break
            else:
                finished = False
            if deadline is None or time.monotonic() < deadline:
                try:
                    self.securities_value = await asyncio.wait_for(
                        self._portfolio_value(), timeout=PORTFOLIO_TIMEOUT_S
                    )
                except Exception as exc:  # noqa: BLE001 - value is optional, sync goes on
                    logger.warning("Trade Republic portfolio value unavailable: %s", exc)
        finally:
            with contextlib.suppress(Exception):
                await api.close()
        return list(cash or []), items, finished


    async def _portfolio_value(self) -> Decimal | None:
        """Market value of all positions: last price x size (read-only subscriptions)."""
        from pytr.tickers import fetch_instrument_details, fetch_tickers

        api = self._api
        resp = await api._receive_one(api.compact_portfolio(), timeout=TIMELINE_PAGE_TIMEOUT_S)
        positions = portfolio_positions(resp)
        if not positions:
            return Decimal("0")
        await fetch_instrument_details(api, positions)
        await fetch_tickers(api, positions, timeout=TIMELINE_PAGE_TIMEOUT_S)
        return portfolio_value(positions)


def portfolio_positions(resp: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Flatten compactPortfolioByType categories into positions with `instrumentId`."""
    positions: list[dict[str, Any]] = []
    for cat in (resp or {}).get("categories") or []:
        for pos in cat.get("positions") or []:
            pos = dict(pos)
            if "isin" in pos and "instrumentId" not in pos:
                pos["instrumentId"] = pos["isin"]
            if pos.get("instrumentId"):
                positions.append(pos)
    return positions


def portfolio_value(positions: list[Mapping[str, Any]]) -> Decimal:
    """Sum of price x size; a position without a live price counts at its average buy-in."""
    total = Decimal("0")
    for pos in positions:
        try:
            size = Decimal(str(pos.get("netSize") or 0))
            price_raw = pos.get("price")
            if price_raw is None:
                price_raw = pos.get("averageBuyIn") or 0
            total += size * Decimal(str(price_raw))
        except ArithmeticError:
            continue
    return total.quantize(Decimal("0.01"))


# ── Mapping Trade Republic events to bookings ──────────────────────────────


def _berlin() -> Any:
    try:
        return ZoneInfo("Europe/Berlin")
    except ZoneInfoNotFoundError:  # pragma: no cover - minimal containers without tzdata
        return UTC


def event_date(item: Mapping[str, Any]) -> date | None:
    raw = str(item.get("timestamp") or "")
    if len(raw) < 10:
        return None
    try:
        ts = datetime.fromisoformat(raw)
    except ValueError:
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None
    if ts.tzinfo is not None:
        ts = ts.astimezone(_berlin())
    return ts.date()


def event_to_transaction(item: Mapping[str, Any]) -> RawTransaction | None:
    status = str(item.get("status") or "").upper()
    if status in _SKIPPED_STATUSES:
        return None
    raw_amount = (item.get("amount") or {}).get("value")
    if raw_amount is None:
        return None
    try:
        amount = Decimal(str(raw_amount))
    except InvalidOperation:
        return None
    day = event_date(item)
    if amount == 0 or day is None:
        return None
    event_type = str(item.get("eventType") or "").upper()
    title = str(item.get("title") or "").strip()
    subtitle = str(item.get("subtitle") or "").strip()
    return RawTransaction(
        transaction_date=day,
        value_date=day,
        amount=amount,
        description=subtitle or title or event_type or "Trade Republic",
        counterparty=title,
        reference=f"TR:{event_type}" if event_type else "TR",
        external_id=str(item.get("id") or "") or None,
    )


def cash_balance(cash: list[Mapping[str, Any]]) -> tuple[Decimal | None, str]:
    eur = next((c for c in cash if str(c.get("currencyId") or "") == "EUR"), None)
    entry = eur or (cash[0] if cash else None)
    if entry is None:
        return None, "EUR"
    try:
        return Decimal(str(entry.get("amount"))), str(entry.get("currencyId") or "EUR")
    except InvalidOperation:
        return None, str(entry.get("currencyId") or "EUR")


def _role_flags(role: str) -> tuple[bool, bool]:
    """``(is_depot, include_in_household)`` for a newly created TR account."""
    if role == "household":
        return False, True
    if role == "personal":
        return False, False
    return True, False


# ── High-level commands (same shapes as the FinTS runner) ──────────────────


def _create_client(config: TradeRepublicConfig) -> TradeRepublicClient:
    return TradeRepublicClient(config)


def _approval_message(config: TradeRepublicConfig, needs_authenticator: bool) -> tuple[str, str]:
    bank_flag = f" --bank {config.bank_id}"
    if needs_authenticator:
        challenge = "Enter the 6-digit code from your authenticator app for Trade Republic."
        return challenge, (
            f"{challenge} Then run `savingstracker sync login{bank_flag} --code -` "
            "(passing the code on stdin)."
        )
    challenge = "Confirm the login in the Trade Republic app."
    return challenge, (
        f"{challenge} Then run `savingstracker sync login{bank_flag} --code -` "
        "(passing OK on stdin)."
    )


def _set_auth(conn: psycopg.Connection[Any] | None, config: TradeRepublicConfig, value: dict, ts):
    if conn is not None:
        st.set_sync_state(conn, config.state_key("bank_auth"), value, now=ts)


def _begin_login(
    client: Any,
    config: TradeRepublicConfig,
    *,
    kind: str,
    since: date | None = None,
    until: date | None = None,
    now: datetime,
) -> tuple[bool, str, str]:
    """Start a TR login (unless one is already pending) -> ``(decoupled, challenge, message)``."""
    pending = load_login_pending(config.state_dir, now=now)
    if pending is None:
        info = client.start_login()
        save_login_pending(
            config.state_dir,
            process_id=info["process_id"],
            needs_authenticator=info["needs_authenticator"],
            expires_in_s=int(info.get("expires_in_s") or LOGIN_PENDING_FALLBACK_TTL_S),
            kind=kind,
            since=since,
            until=until,
            now=now,
        )
        needs_auth = bool(info["needs_authenticator"])
    else:
        needs_auth = bool(pending.get("needs_authenticator"))
    challenge, message = _approval_message(config, needs_auth)
    return not needs_auth, challenge, message


def _sync_with_client(
    client: Any,
    config: TradeRepublicConfig,
    *,
    since: date,
    until: date | None,
    budget_s: float | None,
    should_stop: Callable[[], bool] | None,
    on_progress: Callable[[float, str], None] | None,
    persist_fn: Callable[..., Any] | None,
) -> runner.ImportSummary:
    deadline = None
    if budget_s is not None and budget_s > 0:
        deadline = time.monotonic() + max(budget_s - min(10.0, budget_s / 2.0), 1.0)
    account_key = config.iban or client.account_key() or f"TRADEREPUBLIC-{config.bank_id.upper()}"
    cash, items, finished = client.fetch(
        since=since, until=until, deadline=deadline, should_stop=should_stop
    )
    warnings = [] if finished else ["Trade Republic timeline not fully read; re-run to continue"]
    txs = [tx for tx in (event_to_transaction(i) for i in items) if tx is not None]
    balance, currency = cash_balance(cash)
    is_depot, household = _role_flags(config.role)
    account = BankAccountInfo(
        iban=account_key,
        account_name=config.bank_name,
        currency=currency,
        balance=balance,
        display_name=config.bank_name,
        is_depot=is_depot,
        include_in_household=household,
        securities_value=getattr(client, "securities_value", None),
    )
    if on_progress is not None:
        on_progress(1.0, "account 1/1")
    persister = persist_fn or runner._persist_imported_data
    return asyncio.run(
        persister(
            config.database_url,
            bank_name=config.bank_name,
            accounts=[account],
            tx_by_iban={account_key: txs},
            since=since,
            until=until,
            finished=finished,
            warnings=warnings,
        )
    )


def run_login(
    config: TradeRepublicConfig,
    *,
    conn: psycopg.Connection[Any] | None = None,
    code: str | None = None,
    confirm: bool = False,
    restart: bool = False,
    now: datetime | None = None,
    client_factory: Callable[[TradeRepublicConfig], Any] | None = None,
    persist_fn: Callable[..., Any] | None = None,
) -> runner.LoginOutcome:
    """Two-step TR login: start (exit 3 + app approval) then ``--code -`` with OK or a code."""
    factory = client_factory or _create_client
    ts = now or st.utc_now()
    try:
        config.require_credentials()
    except runner.AuthRequiredError as exc:
        runner._record_auth_error(conn, exc, ts, config)
        raise

    if restart:
        clear_login_pending(config.state_dir)
        with contextlib.suppress(FileNotFoundError):
            cookies_path(config.state_dir).unlink()

    if code is not None or confirm:
        pending = load_login_pending(config.state_dir, now=ts)
        if pending is None:
            err = runner.SyncError(
                "No pending Trade Republic login found (or it expired). Start again with "
                f"`savingstracker sync login --bank {config.bank_id}`."
            )
            runner._record_auth_error(conn, err, ts, config)
            raise err
        value = "" if confirm else (code or "").strip()
        if value.upper() == "OK":
            value = ""
        sync_summary: runner.ImportSummary | None = None
        try:
            client = factory(config)
            client.complete_login(pending, value or None)
            if pending.get("kind") in ("sync_once", "backfill"):
                since = (
                    date.fromisoformat(pending["since"])
                    if pending.get("since")
                    else import_since_date()
                )
                until = date.fromisoformat(pending["until"]) if pending.get("until") else None
                sync_summary = _sync_with_client(
                    client,
                    config,
                    since=since,
                    until=until,
                    budget_s=None,
                    should_stop=None,
                    on_progress=None,
                    persist_fn=persist_fn,
                )
        except Exception as exc:
            clear_login_pending(config.state_dir)
            err = runner._classify_exception(exc, prefix="Trade Republic login failed")
            runner._record_auth_error(conn, err, ts, config)
            raise err from exc
        clear_login_pending(config.state_dir)
        _set_auth(conn, config, {"status": "signed_in", "updated_at": ts.isoformat()}, ts)
        return runner.LoginOutcome(
            status="signed_in",
            message="Signed in to Trade Republic.",
            sync_summary=sync_summary,
        )

    try:
        client = factory(config)
        if load_login_pending(config.state_dir, now=ts) is None and client.resume():
            _set_auth(conn, config, {"status": "signed_in", "updated_at": ts.isoformat()}, ts)
            return runner.LoginOutcome(
                status="signed_in", message="Already signed in to Trade Republic."
            )
        decoupled, challenge, message = _begin_login(client, config, kind="login", now=ts)
    except Exception as exc:
        err = runner._classify_exception(exc, prefix="Trade Republic login failed")
        runner._record_auth_error(conn, err, ts, config)
        raise err from exc
    _set_auth(
        conn,
        config,
        {"status": "mfa_required", "decoupled": decoupled, "updated_at": ts.isoformat()},
        ts,
    )
    return runner.LoginOutcome(
        status="mfa_required", message=message, decoupled=decoupled, challenge=challenge
    )


def run_sync_once(
    conn: psycopg.Connection[Any],
    config: TradeRepublicConfig,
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
    client_factory: Callable[[TradeRepublicConfig], Any] | None = None,
    persist_fn: Callable[..., Any] | None = None,
) -> runner.ImportSummary:
    """One TR pass: resume the saved session, else start a login and raise TanRequiredError."""
    del skip_ibans  # a single account; dedupe makes re-reads harmless
    factory = client_factory or _create_client
    ts = now or st.utc_now()
    try:
        config.require_credentials()
    except runner.AuthRequiredError as exc:
        runner._record_auth_error(conn, exc, ts, config)
        runner._record_sync_error(conn, exc, ts, config)
        raise

    since = since_date or (
        date.today() - timedelta(days=since_days) if since_days is not None else import_since_date()
    )
    try:
        client = factory(config)
        if load_login_pending(config.state_dir, now=ts) is not None or not client.resume():
            decoupled, challenge, message = _begin_login(
                client, config, kind=kind, since=since, until=until_date, now=ts
            )
            _set_auth(
                conn,
                config,
                {"status": "mfa_required", "decoupled": decoupled, "updated_at": ts.isoformat()},
                ts,
            )
            raise runner.TanRequiredError(message, challenge=challenge, decoupled=decoupled)
        summary = _sync_with_client(
            client,
            config,
            since=since,
            until=until_date,
            budget_s=budget_s,
            should_stop=should_stop,
            on_progress=on_progress,
            persist_fn=persist_fn,
        )
    except runner.TanRequiredError:
        raise
    except Exception as exc:
        err = runner._classify_exception(exc, prefix="Trade Republic sync failed")
        if isinstance(err, runner.AuthRequiredError):
            runner._record_auth_error(conn, err, ts, config)
        runner._record_sync_error(conn, err, ts, config)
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
    config: TradeRepublicConfig,
    *,
    since: date,
    until: date | None = None,
    restart: bool = False,
    now: datetime | None = None,
    should_stop: Callable[[], bool] | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    client_factory: Callable[[TradeRepublicConfig], Any] | None = None,
    persist_fn: Callable[..., Any] | None = None,
) -> runner.ImportSummary:
    """Historical import: one timeline walk back to ``since`` (re-runs are deduplicated)."""
    del restart
    ts = now or st.utc_now()
    summary = run_sync_once(
        conn,
        config,
        since_date=since,
        until_date=until,
        kind="backfill",
        now=ts,
        should_stop=should_stop,
        on_progress=on_progress,
        client_factory=client_factory,
        persist_fn=persist_fn,
    )
    st.set_sync_state(
        conn,
        config.state_key("backfill"),
        {
            "since": since.isoformat(),
            "until": until.isoformat() if until else None,
            "finished": summary.finished,
            "completed_ibans": summary.completed_ibans,
            "new_transactions": summary.new_transactions,
            "updated_at": ts.isoformat(),
        },
        now=ts,
    )
    return summary


def status_report(
    conn: psycopg.Connection[Any],
    config: TradeRepublicConfig,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only status (no network calls)."""
    pending = load_login_pending(config.state_dir, now=now)
    return {
        "bank_id": config.bank_id,
        "bank_type": KIND,
        "bank_blz": None,
        "bank_name": config.bank_name,
        "fints_url": None,
        "has_credentials": config.has_credentials,
        "has_session": cookies_path(config.state_dir).is_file(),
        "tan_pending": pending is not None,
        "tan_pending_kind": pending["kind"] if pending else None,
        "tan_pending_decoupled": (not pending.get("needs_authenticator")) if pending else None,
        "auth": st.get_sync_state(conn, config.state_key("bank_auth")) or {},
        "sync": st.get_sync_state(conn, config.state_key("sync_status")) or {},
        "backfill": st.get_sync_state(conn, config.state_key("backfill")) or {},
    }
