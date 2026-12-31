"""Unit tests for Bank Connection service and FinTS adapter."""

import uuid
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import savingstracker.accounts.models  # noqa
import savingstracker.banking.models  # noqa
import savingstracker.transactions.models  # noqa
import savingstracker.users.models  # noqa
from savingstracker.banking.adapters.base import AuthResult, BankAccountInfo, RawTransaction
from savingstracker.banking.adapters.fints_adapter import FinTSAdapter
from savingstracker.banking.service import (
    clear_pending_syncs,
    complete_tan_sync,
    confirm_household_sync,
    connection_pin,
    create_bank_connection,
    import_since_date,
    start_household_sync,
    sync_bank_connection,
    upsert_bank_connection,
)
from savingstracker.core.base_model import Base
from savingstracker.users.service import get_or_create_user_by_telegram_id


@pytest.fixture(autouse=True)
def setup_encryption_key():
    from savingstracker.config import settings
    from savingstracker.core import security
    key = Fernet.generate_key().decode()
    settings.encryption_key = key
    security._fernet = Fernet(key.encode())


@pytest.fixture
async def async_session():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        yield session
    await engine.dispose()


def test_import_since_date_starts_previous_month():
    assert import_since_date(date(2026, 8, 12)) == date(2026, 7, 1)
    assert import_since_date(date(2026, 1, 5)) == date(2025, 12, 1)


@pytest.mark.asyncio
async def test_create_and_sync_bank_connection(async_session: AsyncSession):
    user = await get_or_create_user_by_telegram_id(async_session, 777888999, "Bank User")
    
    conn = await create_bank_connection(
        session=async_session,
        user_id=user.id,
        bank_blz="12345678",
        bank_name="Test Bank",
        fints_url="https://fints.example.com",
        login_name="user123",
    )
    assert conn.id is not None
    assert conn.bank_blz == "12345678"

    # Test sync failure on invalid conn id
    ok, msg, auth = await sync_bank_connection(async_session, uuid.uuid4(), "1234")
    assert ok is False
    assert "not found" in msg

    # Test sync rate limit
    with patch("savingstracker.banking.service.rate_limit_check", return_value=False):
        ok_rl, msg_rl, _ = await sync_bank_connection(async_session, conn.id, "1234")
        assert ok_rl is False
        assert "Rate limit" in msg_rl

    # Test successful sync without TAN
    mock_adapter = AsyncMock()
    mock_adapter.connect.return_value = AuthResult(success=True, requires_tan=False, session_data={"client": MagicMock()})
    mock_adapter.fetch_accounts.return_value = [
        BankAccountInfo(iban="DE1234567890", account_name="Giro")
    ]
    mock_adapter.fetch_transactions.return_value = [
        RawTransaction(transaction_date=date.today(), value_date=date.today(), amount=Decimal("100.00"), description="Test deposit")
    ]

    with patch("savingstracker.banking.service.FinTSAdapter", return_value=mock_adapter), \
         patch("savingstracker.banking.service.rate_limit_check", return_value=True):
        ok_s, msg_s, _ = await sync_bank_connection(async_session, conn.id, "1234")
        assert ok_s is True

    # Test TAN flow
    mock_adapter_tan = AsyncMock()
    mock_adapter_tan.connect.return_value = AuthResult(success=True, requires_tan=True, session_data={"client": MagicMock()})
    with patch("savingstracker.banking.service.FinTSAdapter", return_value=mock_adapter_tan), \
         patch("savingstracker.banking.service.rate_limit_check", return_value=True):
        ok_t, msg_t, auth_t = await sync_bank_connection(async_session, conn.id, "1234")
        assert ok_t is True
        assert auth_t.requires_tan is True

    # Complete TAN sync
    mock_adapter_tan.handle_tan.return_value = AuthResult(success=True, session_data={"client": MagicMock()})
    mock_adapter_tan.fetch_accounts.return_value = []
    with patch("savingstracker.banking.service.FinTSAdapter", return_value=mock_adapter_tan):
        ok_tan_c, msg_tan_c = await complete_tan_sync(async_session, conn.id, {"client": MagicMock()}, "999999")
        assert ok_tan_c is True
        assert "new transactions" in msg_tan_c


@pytest.mark.asyncio
async def test_fints_adapter_full():
    adapter = FinTSAdapter()

    # Disconnect
    await adapter.disconnect({})
    mock_client = MagicMock()
    await adapter.disconnect({"client": mock_client})

    # Mock client for connect & fetch
    client_mock = MagicMock()
    client_mock.init_tan_response = None
    sepa_acc = MagicMock()
    sepa_acc.iban = "DE999"
    sepa_acc.accountnumber = "999"
    sepa_acc.currency = "EUR"
    client_mock.get_sepa_accounts.return_value = [sepa_acc]

    stmt_mock = MagicMock()
    stmt_mock.data.date = date.today()
    stmt_mock.data.amount = Decimal("50.00")
    stmt_mock.data.purpose = "Coffee"
    stmt_mock.data.applicant_name = "Starbucks"
    stmt_mock.data.bank_reference = "Ref 12"
    client_mock.get_tan_mechanisms.return_value = {}
    client_mock.get_transactions.return_value = [stmt_mock]

    with patch("fints.client.FinTS3PinTanClient", return_value=client_mock):
        auth_res = await adapter.connect("12345678", "https://fints", "user", "pin")
        assert auth_res.success is True
        client_mock.fetch_tan_mechanisms.assert_called()
        client_mock.__enter__.assert_called()

        accounts = await adapter.fetch_accounts({"client": client_mock})
        assert len(accounts) == 1
        assert accounts[0].iban == "DE999"
        client_mock.get_balance.assert_called()

        txs = await adapter.fetch_transactions({"client": client_mock}, "DE999", date.today())
        assert len(txs) == 1
        assert txs[0].amount == Decimal("50.00")
        client_mock.get_transactions.assert_called()

        # MT940 objects store fields on .data as a dict
        class Mt940Tx:
            def __init__(self):
                self.data = {
                    "date": date.today(),
                    "amount": Decimal("-850.00"),
                    "purpose": "Miete",
                    "applicant_name": "Vermieter GmbH",
                }

        parsed = adapter._parse_transaction(Mt940Tx(), date.today())
        assert parsed is not None
        assert parsed.amount == Decimal("-850.00")
        assert parsed.description == "Miete"

        # Handle TAN
        tan_res = await adapter.handle_tan({"client": client_mock, "tan_response": "resp"}, "123456")
        assert tan_res.success is True


def test_resolve_url_rewrites_legacy_dkb():
    adapter = FinTSAdapter()
    assert adapter._resolve_url("12030000", "") == "https://fints.dkb.de/fints"
    assert adapter._resolve_url("12030000", "https://fints.banking-dkb.de/fints/") == "https://fints.dkb.de/fints"
    assert adapter._resolve_url(
        "12030000", "https://banking-dkb.s-fints-pt-dkb.de/fints30"
    ) == "https://fints.dkb.de/fints"
    assert adapter._resolve_url("10070024", "") == "https://fints.deutsche-bank.de/"


def test_resolve_url_uses_registry_and_rejects_unknown_banks():
    from savingstracker.banking.banks import (
        UnknownBankError,
        bank_name_for,
        resolve_fints_url,
    )

    adapter = FinTSAdapter()
    assert adapter._resolve_url("20041111", "") == "https://fints.comdirect.de/fints"
    assert adapter._resolve_url("60090100", "") == "https://fints2.atruvia.de/cgi-bin/hbciservlet"
    assert resolve_fints_url("600 901 00") == "https://fints2.atruvia.de/cgi-bin/hbciservlet"
    assert bank_name_for("76030080") == "Consorsbank"
    assert bank_name_for("99999999") == "Bank 99999999"
    # Corrected endpoints for Postbank and HypoVereinsbank.
    assert resolve_fints_url("37010050") == "https://hbci.postbank.de/banking/hbci.do"
    assert resolve_fints_url("70020270") == "https://hbci-01.hypovereinsbank.de/bank/hbci"
    # An explicit URL always wins, also for banks not in the registry.
    custom = "https://banking-bw2.s-fints-pt-bw.de/fints30"
    assert adapter._resolve_url("60050101", custom) == custom
    assert resolve_fints_url("99999999", custom) == custom

    # Unknown banks no longer fall back to the DKB server.
    with pytest.raises(UnknownBankError, match="No FinTS server is known for BLZ 99999999"):
        adapter._resolve_url("99999999", "")
    with pytest.raises(UnknownBankError, match="does not offer FinTS"):
        resolve_fints_url("10011001")
    with pytest.raises(UnknownBankError, match="https"):
        resolve_fints_url("12030000", "http://fints.dkb.de/fints")


def test_select_tan_mechanism_prefers_dkb_app():
    adapter = FinTSAdapter()
    tan2go = MagicMock()
    tan2go.name = "TAN2Go"
    dkb_app = MagicMock()
    dkb_app.name = "DKB App"
    assert adapter._select_tan_mechanism({"921": tan2go, "940": dkb_app}) == "940"


def test_submit_tan_polls_decoupled_until_confirmed():
    adapter = FinTSAdapter()
    client = MagicMock()

    class FakeNeedTAN:
        pass

    pending = FakeNeedTAN()
    client.send_tan.side_effect = [pending, pending, "ok"]

    with patch("fints.client.NeedTANResponse", FakeNeedTAN), \
         patch("savingstracker.banking.adapters.fints_adapter.time.sleep"):
        adapter._submit_tan(client, pending, "", True)

    assert client.send_tan.call_count == 3
    client.send_tan.assert_called_with(pending, "")


def test_submit_tan_marks_empty_tan_as_decoupled():
    adapter = FinTSAdapter()
    client = MagicMock()
    challenge = MagicMock()
    challenge.decoupled = False
    client.send_tan.return_value = "ok"

    with patch("fints.client.NeedTANResponse", type("X", (), {})):
        adapter._submit_tan(client, challenge, "", False)

    assert challenge.decoupled is True
    client.send_tan.assert_called_once()


def test_friendly_tan_error_rewrites_bpd_message():
    from savingstracker.banking.adapters.fints_adapter import _friendly_tan_error

    msg = _friendly_tan_error(
        Exception(
            "Error during dialog initialization, could not fetch BPD. "
            "Please check that you passed the correct bank identifier to the HBCI URL of the correct bank."
        )
    )
    assert "BPD" not in msg
    assert "Sync bank" in msg


@pytest.mark.asyncio
async def test_stored_pin_and_household_sync_flow(async_session: AsyncSession):
    clear_pending_syncs()
    user = await get_or_create_user_by_telegram_id(async_session, 111222, "Pin User")
    conn = await create_bank_connection(
        session=async_session,
        user_id=user.id,
        bank_blz="12030000",
        bank_name="DKB",
        fints_url="https://fints.example.com",
        login_name="user123",
        pin="secret-pin",
    )
    assert connection_pin(conn) == "secret-pin"

    same = await upsert_bank_connection(
        async_session,
        user_id=user.id,
        bank_blz="12030000",
        bank_name="DKB",
        fints_url="https://fints.example.com",
        login_name="user123",
        pin="new-pin",
    )
    assert same.id == conn.id
    assert connection_pin(same) == "new-pin"

    assert (await start_household_sync(async_session, uuid.uuid4()))["status"] == "no_connection"

    lonely = await get_or_create_user_by_telegram_id(async_session, 333444, "No Pin")
    await create_bank_connection(
        session=async_session,
        user_id=lonely.id,
        bank_blz="12030000",
        bank_name="DKB",
        fints_url="https://fints.example.com",
        login_name="nopin",
    )
    assert (await start_household_sync(async_session, lonely.id))["status"] == "missing_pin"

    mock_adapter = AsyncMock()
    mock_adapter.connect.return_value = AuthResult(
        success=True, requires_tan=True, session_data={"client": MagicMock()}
    )
    with patch("savingstracker.banking.service.FinTSAdapter", return_value=mock_adapter), patch(
        "savingstracker.banking.service.rate_limit_check", return_value=True
    ):
        waiting = await start_household_sync(async_session, user.id)
    assert waiting["status"] == "needs_approval"
    assert mock_adapter.connect.await_args.args[3] == "new-pin"

    mock_adapter.handle_tan.return_value = AuthResult(
        success=True, session_data={"client": MagicMock()}
    )
    mock_adapter.fetch_accounts.return_value = []
    mock_adapter.fetch_transactions.return_value = []
    with patch("savingstracker.banking.service.FinTSAdapter", return_value=mock_adapter):
        done = await confirm_household_sync(async_session, user.id)
    assert done["status"] == "synced"
    assert (await confirm_household_sync(async_session, user.id))["status"] == "idle"
    clear_pending_syncs()


OTHER_IBAN = "DE02120300000000012222"


def _camt(account: str, *, value_date: bool = True) -> bytes:
    """One transfer of 300 € out, with the other account where the CAMT format has a place for it."""
    day = date.today()
    valued = f"<ValDt><Dt>{day}</Dt></ValDt>" if value_date else ""
    return (
        '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.052.001.08"><BkToCstmrAcctRpt><Rpt>'
        '<Acct><Id><IBAN>DE02120300000000011111</IBAN></Id><Ccy>EUR</Ccy></Acct><Ntry><Amt Ccy="EUR">300.00</Amt>'
        f"<CdtDbtInd>DBIT</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts><BookgDt><Dt>{day}</Dt></BookgDt>{valued}"
        "<AcctSvcrRef>R1</AcctSvcrRef><NtryDtls><TxDtls><RltdPties>"
        "<Dbtr><Pty><Nm>Account Holder</Nm></Pty></Dbtr>"
        "<DbtrAcct><Id><IBAN>DE02120300000000011111</IBAN></Id></DbtrAcct>"
        f"<Cdtr><Pty><Nm>Test Person</Nm></Pty></Cdtr>{account}</RltdPties>"
        "<RmtInf><Ustrd>Sparen</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry></Rpt></BkToCstmrAcctRpt></Document>"
    ).encode()


@pytest.mark.parametrize("value_date", [True, False], ids=["library", "own parser"])
def test_the_other_account_of_a_camt_booking_is_kept(value_date: bool):
    account = f"<CdtrAcct><Id><IBAN>{OTHER_IBAN}</IBAN></Id></CdtrAcct>"
    adapter = FinTSAdapter()
    [record] = adapter._parse_camt_bytes(_camt(account, value_date=value_date))
    parsed = adapter._parse_transaction(record, date.today())
    assert parsed is not None
    assert parsed.amount == Decimal("-300.00")
    assert parsed.counterparty == "Test Person"
    assert parsed.reference == f"R1 {OTHER_IBAN}"

    [record] = adapter._parse_camt_bytes(_camt("", value_date=value_date))
    parsed = adapter._parse_transaction(record, date.today())
    assert parsed is not None
    assert parsed.reference == "R1"


def test_the_other_account_is_not_written_twice():
    record = {
        "amount": Decimal("-300.00"),
        "applicant_name": f"{OTHER_IBAN}Test Person",
        "applicant_iban": OTHER_IBAN,
        "bank_reference": "R1",
    }
    parsed = FinTSAdapter()._parse_transaction(record, date.today())
    assert parsed is not None
    assert parsed.reference == "R1"


@pytest.mark.asyncio
async def test_a_sync_completes_bookings_that_were_stored_without_the_other_account(
    async_session: AsyncSession,
):
    from savingstracker.accounts.service import create_account
    from savingstracker.balance_sheets.service import generate_balance_sheet
    from savingstracker.banking.adapters.base import BankAccountInfo, RawTransaction
    from savingstracker.classification.service import seed_default_categories
    from savingstracker.transactions.service import list_transactions

    current, savings = "DE02120300000000011111", OTHER_IBAN
    today = date.today()
    user = await get_or_create_user_by_telegram_id(async_session, 555777, "Saver")
    await seed_default_categories(async_session)
    for name, iban in (("Current", current), ("Savings", savings)):
        await create_account(async_session, user.id, name, iban=iban)
    conn = await create_bank_connection(
        async_session, user.id, "12030000", "DKB", "https://fints", "saver", pin="1234"
    )

    async def sync(*, with_other_account: bool) -> tuple[float, float]:
        def booking(amount: str, other: str) -> RawTransaction:
            return RawTransaction(
                transaction_date=today,
                value_date=today,
                amount=Decimal(amount),
                description="Sparen",
                counterparty="Test Person",
                reference=f"R1 {other}" if with_other_account else "R1",
            )

        bookings = {current: [booking("-300.00", savings)], savings: [booking("300.00", current)]}
        adapter = AsyncMock()
        adapter.connect.return_value = AuthResult(success=True, session_data={"client": MagicMock()})
        adapter.fetch_accounts.return_value = [
            BankAccountInfo(iban=iban, account_name=iban) for iban in bookings
        ]
        adapter.fetch_transactions.side_effect = lambda _session, iban, _since: bookings[iban]
        with patch("savingstracker.banking.service.FinTSAdapter", return_value=adapter), \
             patch("savingstracker.banking.service.rate_limit_check", return_value=True):
            ok, message, _ = await sync_bank_connection(async_session, conn.id, "1234")
        assert ok is True, message
        sheet = await generate_balance_sheet(async_session, user.id, today, today)
        return float(sheet.total_income), float(sheet.total_expense)

    assert await sync(with_other_account=False) == (300.0, 300.0)
    assert await sync(with_other_account=True) == (0.0, 0.0)
    assert len(await list_transactions(async_session, user_id=user.id)) == 2
