"""FastAPI router for Bank Connection management and FinTS sync."""

from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from savingstracker.accounts.models import Account
from savingstracker.accounts.service import (
    create_account,
    find_account_by_iban,
    get_account_balance,
)
from savingstracker.auth.dependencies import CurrentUser
from savingstracker.banking.adapters.fints_adapter import FinTSAdapter
from savingstracker.banking.banks import KNOWN_BANKS, NO_FINTS_BANKS, bank_name_for
from savingstracker.banking.models import BankConnection
from savingstracker.banking.service import (
    confirm_household_sync,
    import_since_date,
    import_traderepublic,
    start_household_sync,
    upsert_bank_connection,
)
from savingstracker.banking.traderepublic_web import (
    TR_ADAPTER,
    TR_BLZ,
    TR_ROLES,
    TRState,
    TRWebSession,
)
from savingstracker.classification.service import (
    IBAN_RE,
    normalize_iban,
    reclassify_user_transactions,
)
from savingstracker.core.dependencies import get_db
from savingstracker.insights.service import snapshot_user_accounts
from savingstracker.transactions.models import Transaction
from savingstracker.transactions.service import add_transaction

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/banking", tags=["banking"])

# In-memory session store for active FinTS connections (keyed by connection_id)
_active_sessions: dict[str, dict[str, Any]] = {}


# ── Request / Response schemas ───────────────────────────

class BankConnectRequest(BaseModel):
    bank_blz: str = ""
    login_name: str
    pin: str
    bank_name: str = ""
    fints_url: str = ""
    # "fints" (default) or "traderepublic" (login_name = phone number, pin = app PIN)
    bank_type: str = "fints"
    # Trade Republic only: IBAN of the TR account (links transfers) and how it counts.
    iban: str = ""
    role: str = "depot"


class TanSubmitRequest(BaseModel):
    session_id: str
    tan: str = ""


class BankConnectionResponse(BaseModel):
    id: str
    bank_blz: str
    bank_name: str
    adapter_type: str = "fints"
    sync_status: str
    is_active: bool
    last_synced_at: str | None = None
    last_error: str | None = None

    class Config:
        from_attributes = True


class ConnectResultResponse(BaseModel):
    success: bool
    session_id: str | None = None
    requires_tan: bool = False
    tan_challenge: str = ""
    tan_type: str = ""
    error: str = ""
    accounts_found: int = 0


class AccountSyncResponse(BaseModel):
    id: str
    name: str
    iban: str | None
    currency: str
    current_balance: float
    include_in_household: bool = True
    is_depot: bool = False
    securities_value: float | None = None
    securities_value_at: str | None = None


class DepotRegisterRequest(BaseModel):
    iban: str
    name: str = "DKB Depot"


class HouseholdSyncResponse(BaseModel):
    status: str
    message: str = ""
    bank: str | None = None
    last_synced_at: str | None = None
    connections: list[dict[str, Any]] | None = None


# ── Endpoints ────────────────────────────────────────────

@router.post("/connect", response_model=ConnectResultResponse)
async def api_connect_bank(
    data: BankConnectRequest,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Step 1: Connect to bank via FinTS. Returns session_id if TAN required."""
    if data.bank_type == TR_ADAPTER:
        return await _connect_traderepublic(data, user, db)
    if not data.bank_name.strip():
        data.bank_name = bank_name_for(data.bank_blz)
    adapter = FinTSAdapter()

    # Attempt FinTS connection
    auth_result = await adapter.connect(
        bank_blz=data.bank_blz,
        fints_url=data.fints_url,
        login_name=data.login_name,
        pin=data.pin,
    )

    if not auth_result.success:
        return ConnectResultResponse(
            success=False,
            error=auth_result.error or "Connection failed",
        )

    # Save login + PIN immediately so Sync can start a new consent if this dialog dies.
    resolved_url = adapter._resolve_url(data.bank_blz, data.fints_url)
    conn = await upsert_bank_connection(
        db,
        user_id=user.id,
        bank_blz=data.bank_blz,
        bank_name=data.bank_name,
        fints_url=resolved_url,
        login_name=data.login_name,
        pin=data.pin,
    )
    conn.sync_status = "syncing" if auth_result.requires_tan else "idle"
    conn.last_error = None
    await db.flush()

    # Generate a session ID and store the live FinTS client
    session_id = str(uuid.uuid4())
    _active_sessions[session_id] = {
        "client_session_data": auth_result.session_data,
        "adapter": adapter,
        "bank_blz": data.bank_blz,
        "bank_name": data.bank_name,
        "login_name": data.login_name,
        "pin": data.pin,
        "fints_url": data.fints_url,
        "user_id": user.id,
    }

    if auth_result.requires_tan:
        return ConnectResultResponse(
            success=True,
            session_id=session_id,
            requires_tan=True,
            tan_challenge=auth_result.tan_challenge,
            tan_type=auth_result.tan_type,
        )

    # No TAN needed — immediately fetch accounts
    accounts_count = await _fetch_and_store_accounts(db, session_id)
    return ConnectResultResponse(
        success=True,
        session_id=session_id,
        requires_tan=False,
        accounts_found=accounts_count,
    )


@router.post("/tan", response_model=ConnectResultResponse)
async def api_submit_tan(
    data: TanSubmitRequest,
    db: AsyncSession = Depends(get_db),
):
    """Step 2: Submit TAN / confirm App approval, then fetch accounts."""
    session = _active_sessions.get(data.session_id)
    if not session:
        return ConnectResultResponse(
            success=False,
            error="Session expired or invalid. Please reconnect.",
        )
    if session.get("kind") == TR_ADAPTER:
        return await _finish_traderepublic(data, session, db)

    adapter: FinTSAdapter = session["adapter"]
    tan_result = await adapter.handle_tan(
        session["client_session_data"],
        data.tan,
    )

    if not tan_result.success:
        user_id = session.get("user_id")
        if user_id is not None:
            stmt = select(BankConnection).where(
                BankConnection.user_id == user_id,
                BankConnection.is_active.is_(True),
            )
            conn = (await db.execute(stmt)).scalars().first()
            if conn:
                conn.sync_status = "error"
                conn.last_error = tan_result.error
                await db.flush()
        return ConnectResultResponse(
            success=False,
            error=tan_result.error or "TAN verification failed",
        )

    # TAN accepted — fetch accounts
    accounts_count = await _fetch_and_store_accounts(db, data.session_id)
    return ConnectResultResponse(
        success=True,
        session_id=data.session_id,
        requires_tan=False,
        accounts_found=accounts_count,
    )


@router.get("/accounts", response_model=list[AccountSyncResponse])
async def api_list_bank_accounts(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """List synced bank accounts with current balances for this household."""
    stmt = select(Account).where(Account.is_active.is_(True), Account.user_id == user.id)
    result = await db.execute(stmt)
    accounts = result.scalars().all()

    response = []
    for acc in accounts:
        bal = await get_account_balance(db, acc.id)
        response.append(AccountSyncResponse(
            id=str(acc.id),
            name=acc.name,
            iban=acc.iban,
            currency=acc.currency,
            current_balance=float(bal),
            include_in_household=bool(acc.include_in_household),
            is_depot=bool(acc.is_depot),
            securities_value=float(acc.securities_value) if acc.securities_value is not None else None,
            securities_value_at=acc.securities_value_at.isoformat() if acc.securities_value_at else None,
        ))
    return response


@router.get("/banks")
async def api_list_banks() -> list[dict[str, Any]]:
    """Banks the connect dialog offers: built-in FinTS servers plus Trade Republic."""
    seen: dict[str, dict[str, Any]] = {}
    for blz, bank in KNOWN_BANKS.items():
        seen.setdefault(bank.name, {"name": bank.name, "blz": blz, "type": "fints"})
    banks = sorted(seen.values(), key=lambda b: b["name"].lower())
    banks.append({"name": "Trade Republic", "blz": "", "type": TR_ADAPTER})
    banks.extend(
        {"name": name, "blz": blz, "type": "none"} for blz, name in NO_FINTS_BANKS.items()
    )
    return banks


@router.delete("/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def api_remove_connection(
    connection_id: uuid.UUID,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
) -> None:
    """Unlink a bank: forget its login, PIN and session. Accounts and bookings stay."""
    conn = (
        await db.execute(
            select(BankConnection).where(
                BankConnection.id == connection_id, BankConnection.user_id == user.id
            )
        )
    ).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Connection not found")
    conn.is_active = False
    conn.pin_encrypted = None
    conn.session_state_encrypted = None
    await db.flush()


@router.post("/depot", response_model=AccountSyncResponse, status_code=status.HTTP_201_CREATED)
async def api_register_depot(
    data: DepotRegisterRequest,
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Register a depot by IBAN before FinTS lists it, so giro transfers can be tagged."""
    iban = normalize_iban(data.iban)
    if not IBAN_RE.fullmatch(iban):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a German IBAN (DE followed by 20 digits).",
        )

    name = (data.name or "").strip() or "DKB Depot"
    acc = await find_account_by_iban(db, iban, user_id=user.id)
    if acc:
        acc.iban = iban
        acc.is_depot = True
        acc.name = name
    else:
        acc = await create_account(
            db,
            user_id=user.id,
            name=name,
            iban=iban,
            is_depot=True,
            include_in_household=False,
        )
    await db.flush()
    await reclassify_user_transactions(db, user.id)
    bal = await get_account_balance(db, acc.id)
    return AccountSyncResponse(
        id=str(acc.id),
        name=acc.name,
        iban=acc.iban,
        currency=acc.currency,
        current_balance=float(bal),
        include_in_household=bool(acc.include_in_household),
        is_depot=bool(acc.is_depot),
    )


@router.post("/sync", response_model=HouseholdSyncResponse)
async def api_start_household_sync(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Refresh linked banks using the stored PIN. May require banking-app approval."""
    result = await start_household_sync(db, user.id)
    return HouseholdSyncResponse(**result)


@router.post("/sync/confirm", response_model=HouseholdSyncResponse)
async def api_confirm_household_sync(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """Finish a sync after the user approved the login in the banking app."""
    result = await confirm_household_sync(db, user.id)
    return HouseholdSyncResponse(**result)


@router.get("/connections", response_model=list[BankConnectionResponse])
async def api_list_connections(
    user: CurrentUser,
    db: AsyncSession = Depends(get_db),
):
    """List bank connections for this household."""
    stmt = select(BankConnection).where(
        BankConnection.is_active.is_(True),
        BankConnection.user_id == user.id,
    )
    result = await db.execute(stmt)
    connections = result.scalars().all()

    return [
        BankConnectionResponse(
            id=str(c.id),
            bank_blz=c.bank_blz,
            bank_name=c.bank_name,
            adapter_type=c.adapter_type or "fints",
            sync_status=c.sync_status,
            is_active=c.is_active,
            last_synced_at=str(c.last_synced_at) if c.last_synced_at else None,
            last_error=c.last_error,
        )
        for c in connections
    ]


# ── Internal helpers ─────────────────────────────────────

async def _connect_traderepublic(
    data: BankConnectRequest, user: Any, db: AsyncSession
) -> ConnectResultResponse:
    """Start a Trade Republic web login: the app shows a push (or asks for a 2FA code)."""
    phone = "".join(ch for ch in data.login_name if ch.isdigit() or ch == "+")
    pin = data.pin.strip()
    if not phone or not pin:
        return ConnectResultResponse(success=False, error="Enter your phone number and app PIN.")
    role = data.role if data.role in TR_ROLES else "depot"
    iban = normalize_iban(data.iban) if data.iban.strip() else ""
    if iban and not IBAN_RE.fullmatch(iban):
        return ConnectResultResponse(success=False, error="Enter a German IBAN (DE followed by 20 digits).")
    try:
        web = TRWebSession(phone, pin, TRState(account_iban=iban, role=role))
    except Exception as exc:  # noqa: BLE001 - e.g. the optional extra is not installed
        return ConnectResultResponse(success=False, error=str(exc))
    try:
        pending = await web.start_login()
    except Exception as exc:  # noqa: BLE001 - wrong PIN, rate limits, API changes
        web.close()
        return ConnectResultResponse(success=False, error=f"Trade Republic login failed: {exc}")

    bank_name = data.bank_name.strip() or "Trade Republic"
    conn = await upsert_bank_connection(
        db,
        user_id=user.id,
        bank_blz=TR_BLZ,
        bank_name=bank_name,
        fints_url="",
        login_name=phone,
        pin=pin,
        adapter_type=TR_ADAPTER,
    )
    conn.sync_status = "syncing"
    conn.last_error = None
    await db.flush()

    session_id = str(uuid.uuid4())
    _active_sessions[session_id] = {
        "kind": TR_ADAPTER,
        "web": web,
        "pending": pending,
        "connection_id": conn.id,
        "user_id": user.id,
    }
    needs_code = bool(pending.get("needs_authenticator"))
    return ConnectResultResponse(
        success=True,
        session_id=session_id,
        requires_tan=True,
        tan_type="authenticator" if needs_code else "decoupled",
        tan_challenge=(
            "Enter the 6-digit code from your authenticator app."
            if needs_code
            else "Confirm the login in the Trade Republic app, then continue."
        ),
    )


async def _finish_traderepublic(
    data: TanSubmitRequest, session: dict[str, Any], db: AsyncSession
) -> ConnectResultResponse:
    web: TRWebSession = session["web"]
    conn = await db.get(BankConnection, session["connection_id"])
    if conn is None:
        web.close()
        _active_sessions.pop(data.session_id, None)
        return ConnectResultResponse(success=False, error="Session expired or invalid. Please reconnect.")
    code = (data.tan or "").strip() or None
    try:
        await web.complete_login(session["pending"], code)
    except Exception as exc:  # noqa: BLE001 - not approved yet / wrong code: keep the session
        return ConnectResultResponse(
            success=False,
            session_id=data.session_id,
            error=f"Trade Republic did not confirm the login yet: {exc}",
        )
    try:
        summary = await import_traderepublic(db, conn, web)
    except Exception as exc:  # noqa: BLE001
        logger.error("Trade Republic import failed: %s", exc, exc_info=True)
        conn.sync_status = "error"
        conn.last_error = str(exc)
        conn.session_state_encrypted = web.state.encrypt()
        await db.flush()
        return ConnectResultResponse(success=False, error=f"Signed in, but the import failed: {exc}")
    finally:
        web.close()
        _active_sessions.pop(data.session_id, None)
    return ConnectResultResponse(success=True, session_id=data.session_id, accounts_found=summary["accounts"])


async def _fetch_and_store_accounts(
    db: AsyncSession,
    session_id: str,
) -> int:
    """Use the live FinTS session to fetch accounts and persist them."""
    session = _active_sessions.get(session_id)
    if not session:
        return 0

    adapter: FinTSAdapter = session["adapter"]
    client_data = session["client_session_data"]

    try:
        bank_accounts = await adapter.fetch_accounts(client_data)
        logger.info("FinTS returned %d accounts", len(bank_accounts))

        user_id = session.get("user_id")
        if user_id is None:
            logger.error("FinTS session missing user_id")
            return 0
        from savingstracker.users.service import get_user_by_id

        user = await get_user_by_id(db, user_id)
        if user is None:
            logger.error("FinTS session user %s not found", user_id)
            return 0

        conn = await upsert_bank_connection(
            db,
            user_id=user.id,
            bank_blz=session["bank_blz"],
            bank_name=session["bank_name"],
            fints_url=session.get("fints_url", ""),
            login_name=session["login_name"],
            pin=session.get("pin"),
        )
        conn.sync_status = "idle"
        await db.flush()

        count = 0
        since = import_since_date()
        logger.info("Importing transactions since %s", since)
        for b_acc in bank_accounts:
            acc = None
            if b_acc.iban:
                acc = await find_account_by_iban(db, b_acc.iban, user_id=user.id)

            if acc is None:
                acc = await create_account(
                    session=db,
                    user_id=user.id,
                    name=f"{session['bank_name']} ({b_acc.iban[-4:] if b_acc.iban else 'N/A'})",
                    iban=b_acc.iban,
                    currency=b_acc.currency,
                    initial_balance=float(b_acc.balance) if b_acc.balance is not None else 0.0,
                )
                logger.info("Created account: %s (%s)", acc.name, b_acc.iban)
            else:
                logger.info("Updating existing account %s", b_acc.iban)

            if b_acc.iban:
                raw_txs = await adapter.fetch_transactions(client_data, b_acc.iban, since)
                imported = 0
                for r_tx in raw_txs:
                    try:
                        await add_transaction(
                            session=db,
                            user_id=user.id,
                            account_id=acc.id,
                            tx_date=r_tx.transaction_date,
                            amount=r_tx.amount,
                            description=r_tx.description,
                            counterparty=r_tx.counterparty,
                            reference=r_tx.reference,
                            bank_connection_id=conn.id,
                            auto_classify=True,
                        )
                        imported += 1
                    except ValueError:
                        pass
                logger.info("Imported %d new transactions for %s", imported, b_acc.iban)

            if b_acc.balance is not None:
                tx_sum_stmt = select(
                    func.coalesce(func.sum(Transaction.amount), 0)
                ).where(Transaction.account_id == acc.id)
                tx_sum = (await db.execute(tx_sum_stmt)).scalar() or 0
                acc.initial_balance = b_acc.balance - Decimal(str(tx_sum))
                logger.info(
                    "Set %s initial_balance=%s so ledger matches live balance %s",
                    acc.name,
                    acc.initial_balance,
                    b_acc.balance,
                )

            count += 1

        classified = await reclassify_user_transactions(db, user.id)
        logger.info("Auto-classified %d transactions after bank import", classified)
        await snapshot_user_accounts(db, user.id)
        return count

    except Exception as e:
        logger.error("Failed to fetch and store accounts: %s", e, exc_info=True)
        return 0
    finally:
        # Clean up the FinTS session
        try:
            await adapter.disconnect(client_data)
        except Exception:
            pass
        _active_sessions.pop(session_id, None)
