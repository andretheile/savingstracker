"""File import, insights (net worth, recurring payments, budgets, alerts), TR depot value and
the multi-bank / Trade Republic web flow."""

from __future__ import annotations

import asyncio
import io
import json
import uuid
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from typer.testing import CliRunner

from savingstracker import cli
from savingstracker.accounts.models import Account
from savingstracker.accounts.service import create_account, get_account_balance
from savingstracker.auth.dependencies import get_current_user, require_login
from savingstracker.banking import service as banking_service
from savingstracker.banking.adapters.base import RawTransaction
from savingstracker.banking.banks import resolve_fints_url, upgrade_legacy_url
from savingstracker.banking.models import BankConnection
from savingstracker.banking.traderepublic_web import TRFetchResult, TRState
from savingstracker.classification.service import seed_default_categories
from savingstracker.config import get_settings
from savingstracker.core.base_model import Base
from savingstracker.core.database import import_all_models, open_cli_session
from savingstracker.core.dependencies import get_db
from savingstracker.insights.models import AccountValueSnapshot, AlertLog
from savingstracker.insights.service import (
    BudgetError,
    budget_statuses,
    collect_new_alerts,
    delete_budget,
    detect_recurring_payments,
    merchant_key,
    net_worth_history,
    set_budget,
    set_securities_value,
    snapshot_user_accounts,
)
from savingstracker.sync import traderepublic as tr
from savingstracker.transactions.importers import (
    ImportFileError,
    import_statement,
    parse_amount,
    parse_date,
    parse_statement,
)
from savingstracker.transactions.models import Transaction
from savingstracker.transactions.service import add_bookings, add_transaction
from savingstracker.users.models import User

TODAY = date(2026, 12, 13)

N26_CSV = (
    b'"Booking Date","Value Date","Partner Name","Partner Iban","Type","Payment Reference",'
    b'"Account Name","Amount (EUR)","Original Amount","Original Currency","Exchange Rate"\n'
    b'"2026-03-01","2026-03-01","Netflix","","Presentment","NETFLIX.COM","Main","-13.99","-15.20","USD","1.08"\n'
    b'"2026-03-01","2026-03-01","Netflix","","Presentment","NETFLIX.COM","Main","-13.99","","",""\n'
    b'"2026-03-02","2026-03-02","Max Muster","DE89370400440532013000","Credit Transfer","Miete","Main","850.00","","",""\n'
)

DKB_CSV = (
    '"Girokonto";"DE12 1203 0000 0012 3456 78"\n'
    '"Kontostand vom 15.03.2026:";"1.234,56 €"\n\n'
    '"Buchungsdatum";"Wertstellung";"Status";"Zahlungspflichtige*r";"Zahlungsempfänger*in";'
    '"Verwendungszweck";"Umsatztyp";"IBAN";"Betrag (€)";"Gläubiger-ID";"Mandatsreferenz";"Kundenreferenz"\n'
    '"14.03.26";"14.03.26";"Gebucht";"Max";"REWE Markt";"REWE SAGT DANKE";"Ausgang";"";"-1.023,45";"";"";""\n'
    '"15.03.26";"15.03.26";"Vorgemerkt";"Max";"Bahn";"Ticket";"Ausgang";"";"-9,90";"";"";""\n'
    '"13.03.26";"13.03.26";"Gebucht";"ACME GmbH";"Max";"Gehalt";"Eingang";"DE89370400440532013000";"3.100,00";"";"";""\n'
).encode()

CAMT = (
    b'<?xml version="1.0" encoding="UTF-8"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02">'
    b"<BkToCstmrStmt><GrpHdr><MsgId>1</MsgId><CreDtTm>2026-03-15T10:00:00</CreDtTm></GrpHdr><Stmt><Id>1</Id>"
    b"<CreDtTm>2026-03-15T10:00:00</CreDtTm><Acct><Id><IBAN>DE12120300000012345678</IBAN></Id><Ccy>EUR</Ccy></Acct>"
    b'<Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="EUR">1234.56</Amt><CdtDbtInd>CRDT</CdtDbtInd>'
    b"<Dt><Dt>2026-03-15</Dt></Dt></Bal>"
    b'<Ntry><Amt Ccy="EUR">23.45</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts><BookgDt><Dt>2026-03-14</Dt></BookgDt>'
    b"<ValDt><Dt>2026-03-14</Dt></ValDt><AcctSvcrRef>REF1</AcctSvcrRef><BkTxCd/><NtryDtls><TxDtls><RltdPties>"
    b"<Cdtr><Nm>REWE Markt</Nm></Cdtr></RltdPties><RmtInf><Ustrd>REWE SAGT DANKE</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>"
    b"</Stmt></BkToCstmrStmt></Document>"
)


@pytest.fixture
async def session():
    import_all_models()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as s:
        yield s
    await engine.dispose()


@pytest.fixture
async def user(session: AsyncSession) -> User:
    u = User(name="Household")
    session.add(u)
    await session.flush()
    await seed_default_categories(session)
    return u


# ── parsing ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.234,56", "1234.56"),
        ("-1,234.56", "-1234.56"),
        ("−12,00 €", "-12.00"),
        ("12.5", "12.5"),
        ("1.234.567", "1234567"),
        ("42,10", "42.10"),
        ("12,50-", "-12.50"),
        ("", None),
        ("n/a", None),
    ],
)
def test_parse_amount(raw, expected):
    assert parse_amount(raw) == (Decimal(expected) if expected else None)


def test_parse_date_formats():
    assert parse_date("2026-03-01 10:00:00") == date(2026, 3, 1)
    assert parse_date("14.03.26") == date(2026, 3, 14)
    assert parse_date("14.03.2026") == date(2026, 3, 14)
    assert parse_date("03/05/2026") == date(2026, 5, 3)
    assert parse_date("garbage") is None


def test_n26_keeps_identical_same_day_payments_and_ignores_foreign_original_amount():
    parsed = parse_statement(N26_CSV, "n26.csv")
    assert parsed.source == "CSV (N26)"
    assert [t.amount for t in parsed.transactions] == [Decimal("-13.99"), Decimal("-13.99"), Decimal("850.00")]
    ids = [t.external_id for t in parsed.transactions]
    assert len(set(ids)) == 3
    assert "IBAN DE89370400440532013000" in parsed.transactions[2].reference
    # Parsing again yields the same ids, so a re-import dedupes.
    assert [t.external_id for t in parse_statement(N26_CSV).transactions] == ids


def test_dkb_csv_preamble_iban_pending_rows_and_sign_based_counterparty():
    parsed = parse_statement(DKB_CSV, "dkb.csv")
    assert parsed.source == "CSV (DKB)"
    assert parsed.account_iban == "DE12120300000012345678"
    assert parsed.skipped == 1  # "Vorgemerkt"
    out, salary = parsed.transactions
    assert (out.amount, out.counterparty, out.description) == (Decimal("-1023.45"), "REWE Markt", "REWE SAGT DANKE")
    assert (salary.amount, salary.counterparty) == (Decimal("3100.00"), "ACME GmbH")


def test_revolut_fee_pending_and_foreign_currency():
    data = (
        b"Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"
        b"CARD_PAYMENT,Current,2026-03-01 10:00:00,2026-03-02 09:00:00,Spotify,-10.99,0.50,EUR,COMPLETED,100\n"
        b"TOPUP,Current,2026-03-03 10:00:00,,Top-Up,50.00,0.00,EUR,PENDING,\n"
        b"CARD_PAYMENT,Current,2026-03-04 10:00:00,2026-03-04 11:00:00,Shop,-5.00,0.00,USD,COMPLETED,95\n"
    )
    parsed = parse_statement(data, "revolut.csv")
    assert parsed.source == "CSV (Revolut)"
    (only,) = parsed.transactions
    assert only.transaction_date == date(2026, 3, 2)
    assert only.amount == Decimal("-11.49")
    assert parsed.skipped == 2
    assert any("other currencies" in w for w in parsed.warnings)


def test_paypal_uses_net_amount_and_skips_top_ups():
    data = (
        '"Datum","Uhrzeit","Zeitzone","Name","Typ","Status","Währung","Brutto","Gebühr","Netto","Transaktionscode"\n'
        '"01.03.2026","10:00:00","CET","Steam","Website-Zahlung","Abgeschlossen","EUR","-19,99","-0,35","-20,34","1AB"\n'
        '"01.03.2026","10:00:00","CET","","Bankgutschrift auf PayPal-Konto","Abgeschlossen","EUR","19,99","0,00","19,99","2CD"\n'
    ).encode("cp1252")
    parsed = parse_statement(data, "paypal.csv")
    (only,) = parsed.transactions
    assert (only.amount, only.counterparty, only.external_id) == (Decimal("-20.34"), "Steam", "csv:1AB")
    assert any("top-up" in w for w in parsed.warnings)


def test_amex_statement_is_inverted_automatically_and_can_be_overridden():
    data = (
        b'Datum,Beschreibung,Karteninhaber,Konto #,Betrag\n'
        b'03/03/2026,AMAZON.DE,MAX MUSTER,-11005,"42,10"\n'
        b'05/03/2026,ZAHLUNG ERHALTEN,MAX MUSTER,-11005,"-100,00"\n'
    )
    parsed = parse_statement(data, "amex.csv")
    assert [t.amount for t in parsed.transactions] == [Decimal("-42.10"), Decimal("100.00")]
    kept = parse_statement(data, "amex.csv", invert_sign=False)
    assert [t.amount for t in kept.transactions] == [Decimal("42.10"), Decimal("-100.00")]


def test_camt_xml_and_zip_use_the_fints_parser():
    parsed = parse_statement(CAMT, "statement.xml")
    assert parsed.format == "camt"
    assert parsed.account_iban == "DE12120300000012345678"
    assert parsed.closing_balance == Decimal("1234.56")
    (tx,) = parsed.transactions
    assert (tx.amount, tx.counterparty, tx.description) == (Decimal("-23.45"), "REWE Markt", "REWE SAGT DANKE")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.xml", CAMT)
        zf.writestr("b.xml", CAMT.replace(b"REF1", b"REF2").replace(b"23.45", b"5.00"))
        zf.writestr("readme.txt", b"ignored")
    zipped = parse_statement(buf.getvalue(), "camt.zip")
    assert len(zipped.transactions) == 2
    assert zipped.closing_balance is None  # several statements: balance not taken


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"hello world",
        b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><Document/>',
        b"PK\x03\x04broken",
    ],
)
def test_unreadable_files_raise_a_clear_error(data):
    with pytest.raises(ImportFileError):
        parse_statement(data, "x")


# ── import into the database ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_import_creates_account_dedupes_and_reuses_it_by_name(session, user):
    first = await import_statement(session, user.id, parse_statement(N26_CSV), new_account_name="N26")
    assert first.account_created and first.new_transactions == 3
    assert any("--balance" in w for w in first.warnings)
    again = await import_statement(session, user.id, parse_statement(N26_CSV), new_account_name="n26")
    assert (again.account_created, again.new_transactions, again.duplicates) == (False, 0, 3)
    assert again.account_id == first.account_id

    with pytest.raises(ImportFileError, match="Choose the account"):
        await import_statement(session, user.id, parse_statement(N26_CSV))


@pytest.mark.asyncio
async def test_camt_import_matches_account_by_iban_and_sets_balance(session, user):
    giro = await create_account(session, user.id, "DKB Giro", iban="DE12120300000012345678")
    res = await import_statement(session, user.id, parse_statement(CAMT))
    assert res.account_id == giro.id and res.balance_updated
    assert await get_account_balance(session, giro.id) == Decimal("1234.56")

    other = await create_account(session, user.id, "Other", iban="DE89370400440532013000")
    with pytest.raises(ImportFileError, match="belongs to account"):
        await import_statement(session, user.id, parse_statement(CAMT), account=other)


def _csv(*rows: str) -> bytes:
    """Bookings as day,payee,amount in a CSV file."""
    header = "Booking Date,Partner Name,Payment Reference,Amount (EUR)"
    lines = [row.split(",") for row in rows]
    return "\n".join([header, *(f"{day},{who},Card,{amount}" for day, who, amount in lines)]).encode()


def _from_the_bank(day: date, who: str, amount: str) -> RawTransaction:
    return RawTransaction(day, None, Decimal(amount), f"{who} says thanks", who)


@pytest.mark.asyncio
async def test_of_two_equal_payments_the_file_adds_the_one_the_bank_has_not_sent(session, user):
    acc = await create_account(session, user.id, "Giro")
    day = date(2026, 3, 1)
    assert len(await add_bookings(session, user.id, acc.id, [_from_the_bank(day, "Bakery", "-3.50")])) == 1

    file = _csv("2026-03-01,Kiosk,-3.50", "2026-03-01,Bakery,-3.50", "2026-03-02,Bakery,-3.50")
    res = await import_statement(session, user.id, parse_statement(file), account=acc)
    assert (res.new_transactions, res.duplicates) == (2, 1)
    again = await import_statement(session, user.id, parse_statement(file), account=acc)
    assert (again.new_transactions, again.duplicates) == (0, 3)

    # The bank now sends all three, in its own words.
    everything = [
        _from_the_bank(day, "Kiosk", "-3.50"),
        _from_the_bank(day, "Bakery", "-3.50"),
        _from_the_bank(date(2026, 3, 2), "Bakery", "-3.50"),
    ]
    assert await add_bookings(session, user.id, acc.id, everything) == []
    stored = (await session.execute(select(Transaction))).scalars().all()
    assert sorted((tx.transaction_date.day, tx.counterparty) for tx in stored) == [
        (1, "Bakery"),
        (1, "Kiosk"),
        (2, "Bakery"),
    ]


@pytest.mark.asyncio
async def test_older_files_leave_a_known_balance_alone(session, user):
    acc = await create_account(session, user.id, "Card", iban="DE12120300000012345678", initial_balance=100.0)
    await import_statement(session, user.id, parse_statement(_csv("2026-05-10,Zoo,-20.00")), account=acc)
    assert await get_account_balance(session, acc.id) == Decimal("80.00")

    # A list without a balance, then a statement with one: both from before the zoo.
    older = await import_statement(session, user.id, parse_statement(_csv("2026-04-10,Shop,-5.00")), account=acc)
    assert older.warnings == []
    statement = await import_statement(session, user.id, parse_statement(CAMT))
    assert (statement.new_transactions, statement.balance_updated) == (1, False)
    assert await get_account_balance(session, acc.id) == Decimal("80.00")

    await import_statement(session, user.id, parse_statement(_csv("2026-05-11,Shop,-5.00")), account=acc)
    assert await get_account_balance(session, acc.id) == Decimal("75.00")


@pytest.mark.asyncio
async def test_an_older_statement_tells_a_balance_nobody_knew(session, user):
    acc = await create_account(session, user.id, "Giro", iban="DE12120300000012345678")
    first = await import_statement(session, user.id, parse_statement(_csv("2026-05-10,Zoo,-20.00")), account=acc)
    assert any("no account balance" in w for w in first.warnings)

    res = await import_statement(session, user.id, parse_statement(CAMT))  # closes with 1234.56 in March
    assert res.balance_updated
    assert await get_account_balance(session, acc.id) == Decimal("1214.56")


# ── recurring payments ──────────────────────────────────────────────────────


async def _book(session, user, acc, day, amount, cp, desc=None):
    await add_transaction(
        session, user.id, acc.id, day, Decimal(amount), desc or cp, cp, auto_classify=False,
        external_id=f"{cp}{day}{amount}",
    )


def test_merchant_key_looks_through_payment_processors():
    key, name = merchant_key("PayPal Europe S.a.r.l. et Cie S.C.A", "PP.1234.PP . NETFLIX INTERNATIONAL, Ihr Einkauf bei NETFLIX")
    assert key.startswith("netflix")
    assert merchant_key("Spotify AB", "abc")[0] == "spotify"


@pytest.mark.asyncio
async def test_detects_monthly_with_price_change_weekly_and_yearly(session, user):
    acc = await create_account(session, user.id, "Giro", iban="DE89370400440532013000")
    for m in range(6, 0, -1):
        day = date(2026, 12 - m, 5)
        await _book(session, user, acc, day, "-13.99" if m > 1 else "-15.99", "Netflix")
        await _book(session, user, acc, day, f"-{30 + m * 11}.10", "REWE Markt")
    await _book(session, user, acc, date(2026, 12, 5), "-15.99", "Netflix")
    for w in range(5):
        await _book(session, user, acc, TODAY - timedelta(days=7 * w + 1), "-4.50", "Bäckerei Abo")
    await _book(session, user, acc, date(2025, 12, 10), "-89.00", "ADAC")
    await _book(session, user, acc, date(2026, 12, 10), "-89.00", "ADAC")
    # A stopped subscription (last booking 4 months ago).
    for m in range(4):
        await _book(session, user, acc, date(2026, 4 + m, 10), "-9.99", "Disney Plus")

    found = {p.name: p for p in await detect_recurring_payments(session, user.id, TODAY)}
    assert "REWE Markt" not in found
    assert "Disney Plus" not in found
    netflix = found["Netflix"]
    assert (netflix.cadence, netflix.amount, netflix.previous_amount) == ("monthly", Decimal("15.99"), Decimal("13.99"))
    assert netflix.price_increased and netflix.price_changed_on == date(2026, 11, 5)
    assert found["Bäckerei Abo"].cadence == "weekly"
    assert found["Bäckerei Abo"].monthly_cost == Decimal("19.50")
    assert found["ADAC"].cadence == "yearly" and found["ADAC"].monthly_cost == Decimal("7.42")


# ── budgets & alerts ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_budget_lifecycle_and_status(session, user):
    acc = await create_account(session, user.id, "Giro", iban="DE89370400440532013000")
    await _book(session, user, acc, TODAY, "-90", "REWE Markt", "REWE SAGT DANKE")
    from savingstracker.classification.service import reclassify_user_transactions

    await reclassify_user_transactions(session, user.id)
    await set_budget(session, user.id, "groceries", "100")
    (st,) = await budget_statuses(session, user.id, TODAY)
    assert (st.category_name, st.spent, st.status) == ("Groceries", Decimal("90.00"), "warning")
    await set_budget(session, user.id, "Groceries", 80)  # update, not a second budget
    (st,) = await budget_statuses(session, user.id, TODAY)
    assert st.status == "over" and st.remaining == Decimal("-10.00")

    with pytest.raises(BudgetError, match="expense category"):
        await set_budget(session, user.id, "Salary", 100)
    with pytest.raises(BudgetError, match="not found"):
        await set_budget(session, user.id, "Nope", 100)
    with pytest.raises(BudgetError, match="greater than 0"):
        await set_budget(session, user.id, "Groceries", 0)
    assert await delete_budget(session, user.id, "Groceries") is True
    assert await budget_statuses(session, user.id, TODAY) == []


@pytest.mark.asyncio
async def test_alerts_are_sent_once_and_first_run_does_not_announce_old_subscriptions(session, user):
    acc = await create_account(session, user.id, "Giro", iban="DE89370400440532013000")
    for m in range(3):
        await _book(session, user, acc, date(2026, 10 + m, 3), "-29.99", "FitX")
    await _book(session, user, acc, TODAY, "-130", "REWE Markt", "REWE SAGT DANKE")
    from savingstracker.classification.service import reclassify_user_transactions

    await reclassify_user_transactions(session, user.id)
    await set_budget(session, user.id, "Groceries", 120)

    first = await collect_new_alerts(session, user.id, TODAY)
    assert [a.kind for a in first] == ["budget"]
    assert "exceeded" in first[0].message
    assert await collect_new_alerts(session, user.id, TODAY) == []
    logged = (await session.execute(select(AlertLog.kind))).scalars().all()
    assert {"baseline", "budget", "subscription"} <= set(logged)

    # After the baseline, a new subscription is announced once.
    for m in range(3):
        await _book(session, user, acc, date(2026, 10 + m, 12), "-7.99", "Spotify")
    new = await collect_new_alerts(session, user.id, TODAY)
    assert len(new) == 1 and "Spotify" in new[0].message


# ── net worth & snapshots ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_net_worth_rebuilds_cash_and_uses_securities_snapshots(session, user):
    giro = await create_account(session, user.id, "Giro", iban="DE89370400440532013000", initial_balance=1000)
    depot = await create_account(session, user.id, "TR", iban="TRADEREPUBLIC-1", is_depot=True)
    await _book(session, user, giro, date(2026, 10, 15), "500", "ACME")
    await _book(session, user, giro, date(2026, 11, 15), "-200", "Shop")
    session.add(AccountValueSnapshot(account_id=depot.id, snapshot_date=date(2026, 11, 20), securities_value=Decimal("3000")))
    await set_securities_value(session, depot, Decimal("3500"))

    points = await net_worth_history(session, user.id, months=4, today=TODAY)
    assert [p.date for p in points] == [date(2026, 10, 31), date(2026, 11, 30), TODAY]
    assert [p.cash for p in points] == [Decimal("1500.00"), Decimal("1300.00"), Decimal("1300.00")]
    assert [p.securities for p in points] == [Decimal("0.00"), Decimal("3000.00"), Decimal("3500.00")]
    assert points[-1].total == Decimal("4800.00")

    assert await snapshot_user_accounts(session, user.id, TODAY) == 2
    assert await snapshot_user_accounts(session, user.id, TODAY) == 2  # upsert, same day
    rows = (await session.execute(select(AccountValueSnapshot).where(AccountValueSnapshot.snapshot_date == TODAY))).scalars().all()
    assert {(r.cash_balance, r.securities_value) for r in rows} == {(Decimal("1300.00"), None), (Decimal("0.00"), Decimal("3500.00"))}


# ── Trade Republic depot value ──────────────────────────────────────────────


def test_portfolio_value_uses_last_price_and_falls_back_to_buy_in():
    positions = tr.portfolio_positions(
        {"categories": [{"positions": [{"isin": "IE00B4L5Y983", "netSize": "10.5"}, {"isin": "US0378331005", "netSize": "2", "averageBuyIn": "150"}]}]}
    )
    assert [p["instrumentId"] for p in positions] == ["IE00B4L5Y983", "US0378331005"]
    positions[0]["price"] = "100.10"
    assert tr.portfolio_value(positions) == Decimal("1351.05")
    assert tr.portfolio_value([]) == Decimal("0.00")


def test_cli_sync_stores_depot_value_and_snapshots(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'tr.db'}"

    async def _setup():
        import_all_models()
        async with open_cli_session(url) as s:
            conn = await s.connection()
            await conn.run_sync(Base.metadata.create_all)

    asyncio.run(_setup())

    class _Client:
        securities_value = Decimal("4321.09")

        def resume(self):
            return True

        def account_key(self):
            return "TRADEREPUBLIC-1"

        def fetch(self, **_kw):
            return [{"currencyId": "EUR", "amount": 12}], [], True

    cfg = tr.TradeRepublicConfig(bank_id="tr", phone="+49170", pin="1234", state_dir=tmp_path / "tr", database_url=url)
    from tests.test_cli_sync import _FakeConn

    tr.run_sync_once(_FakeConn(), cfg, client_factory=lambda _c: _Client())

    async def _check():
        async with open_cli_session(url) as s:
            acc = (await s.execute(select(Account))).scalar_one()
            snap = (await s.execute(select(AccountValueSnapshot))).scalar_one()
            return acc.securities_value, snap.securities_value, snap.cash_balance

    assert asyncio.run(_check()) == (Decimal("4321.09"), Decimal("4321.09"), Decimal("12.00"))


# ── several banks / Trade Republic in the web app ───────────────────────────


def test_tr_state_round_trips_encrypted():
    blob = TRState(cookies="# Netscape HTTP Cookie File\n", account_iban="DE1", role="household").encrypt()
    assert "DE1" not in blob
    back = TRState.decrypt(blob)
    assert (back.account_iban, back.role) == ("DE1", "household")
    assert TRState.decrypt("garbage").role == "depot"


class _FakeTRWeb:
    instances: list[_FakeTRWeb] = []

    def __init__(self, phone, pin, state=None):
        self.state = state or TRState()
        self.logged_in = False
        self.closed = False
        self.codes: list[str | None] = []
        _FakeTRWeb.instances.append(self)

    async def resume(self):
        return False

    async def start_login(self):
        self.state.cookies = "cookie-after-start"
        return {"process_id": "p1", "needs_authenticator": False, "expires_in_s": 120}

    async def complete_login(self, pending, code):
        self.codes.append(code)
        self.logged_in = True

    async def fetch(self, since):
        return TRFetchResult(
            account_key=self.state.account_iban or "TRADEREPUBLIC-9",
            balance=Decimal("50"),
            currency="EUR",
            transactions=[
                tr.event_to_transaction(
                    {"id": "e1", "timestamp": "2026-12-01T10:00:00Z", "title": "MSCI World", "eventType": "SAVINGS_PLAN_EXECUTED", "amount": {"value": -100}}
                )
            ],
            securities_value=Decimal("777"),
            finished=True,
        )

    def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_household_sync_waits_for_every_bank_then_confirms_all(session, user, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock, patch

    from savingstracker.banking.adapters.base import AuthResult

    banking_service.clear_pending_syncs()
    _FakeTRWeb.instances.clear()
    monkeypatch.setattr(banking_service, "TRWebSession", _FakeTRWeb)

    async def _allow(*_a, **_k):
        return True

    monkeypatch.setattr(banking_service, "rate_limit_check", _allow)
    await banking_service.upsert_bank_connection(
        session, user.id, "12030000", "DKB", "https://fints.dkb.de/fints", "dkb-user", pin="p"
    )
    await banking_service.upsert_bank_connection(
        session, user.id, "traderepublic", "Trade Republic", "", "+49170", pin="1234", adapter_type="traderepublic"
    )
    # A second DKB login in the same household gets its own connection.
    second = await banking_service.upsert_bank_connection(
        session, user.id, "12030000", "DKB", "https://fints.dkb.de/fints", "partner", pin="q"
    )
    assert len(await banking_service.list_active_connections(session, user.id)) == 3
    second.is_active = False

    adapter = AsyncMock()
    adapter.connect.return_value = AuthResult(success=True, requires_tan=True, session_data={"client": MagicMock()})
    adapter.handle_tan.return_value = AuthResult(success=True, session_data={"client": MagicMock()})
    adapter.fetch_accounts.return_value = []
    with patch("savingstracker.banking.service.FinTSAdapter", return_value=adapter):
        waiting = await banking_service.start_household_sync(session, user.id)
        assert waiting["status"] == "needs_approval"
        assert {c["bank"] for c in waiting["connections"]} == {"DKB", "Trade Republic"}
        assert "Trade Republic app" in waiting["message"]
        assert len(banking_service.get_pending_syncs(user.id)) == 2

        done = await banking_service.confirm_household_sync(session, user.id)
    assert done["status"] == "multi"
    assert all(c["status"] == "synced" for c in done["connections"])
    web = _FakeTRWeb.instances[-1]
    assert web.codes == [None] and web.closed

    acc = (await session.execute(select(Account).where(Account.iban == "TRADEREPUBLIC-9"))).scalar_one()
    assert (acc.is_depot, acc.include_in_household, acc.securities_value) == (True, False, Decimal("777.00"))
    tx = (await session.execute(select(Transaction).where(Transaction.account_id == acc.id))).scalar_one()
    assert tx.reference == "TR:SAVINGS_PLAN_EXECUTED"
    conn = (await session.execute(select(BankConnection).where(BankConnection.adapter_type == "traderepublic"))).scalar_one()
    assert TRState.decrypt(conn.session_state_encrypted).account_iban == "TRADEREPUBLIC-9"
    assert conn.sync_status == "idle"
    banking_service.clear_pending_syncs()


def test_legacy_fints_urls_are_upgraded():
    assert upgrade_legacy_url("https://hbci.postbank.de/hbci/") == "https://hbci.postbank.de/banking/hbci.do"
    assert resolve_fints_url("70020270", "https://hbci-01.hypovereinsbank.de/hbci") == "https://hbci-01.hypovereinsbank.de/bank/hbci"
    assert upgrade_legacy_url("https://example.org/x") == "https://example.org/x"


# ── HTTP API ────────────────────────────────────────────────────────────────


@pytest.fixture
async def client(session, user, monkeypatch):
    from savingstracker.banking import router as banking_router
    from savingstracker.main import app

    async def _db():
        yield session

    async def _user():
        return user

    monkeypatch.setattr(banking_router, "TRWebSession", _FakeTRWeb)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_current_user] = _user
    app.dependency_overrides[require_login] = _user
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_import_budgets_insights_and_balance(client: AsyncClient):
    res = await client.post(
        "/api/transactions/import",
        files={"file": ("n26.csv", N26_CSV, "text/csv")},
        data={"new_account_name": "N26", "personal": "true"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["new_transactions"] == 3 and body["account_created"]
    bad = await client.post("/api/transactions/import", files={"file": ("x.csv", b"nothing", "text/csv")}, data={"new_account_name": "X"})
    assert bad.status_code == 422

    accounts = (await client.get("/api/banking/accounts")).json()
    n26 = next(a for a in accounts if a["name"] == "N26")
    assert n26["include_in_household"] is False and n26["securities_value"] is None
    set_bal = await client.patch(f"/api/accounts/{n26['id']}/balance", json={"balance": "512.40"})
    assert set_bal.status_code == 200 and float(set_bal.json()["current_balance"]) == 512.40

    cats = (await client.get("/api/budgets/categories")).json()
    groceries = next(c for c in cats if c["name"] == "Groceries")
    assert all(c["name"] != "Salary" for c in cats)
    put = await client.put("/api/budgets", json={"category": groceries["id"], "monthly_limit": 300})
    assert put.status_code == 200 and put.json()["status"] == "ok"
    assert (await client.put("/api/budgets", json={"category": "Salary", "monthly_limit": 1})).status_code == 422
    listed = (await client.get("/api/budgets")).json()
    assert [b["category_name"] for b in listed] == ["Groceries"]
    assert (await client.delete(f"/api/budgets/{listed[0]['id']}")).status_code == 204
    assert (await client.delete(f"/api/budgets/{uuid.uuid4()}")).status_code == 404

    nw = (await client.get("/api/insights/net-worth?months=3")).json()
    assert nw[-1]["total"] == pytest.approx(512.40)
    subs = (await client.get("/api/insights/subscriptions")).json()
    assert subs == {"items": [], "monthly_total": 0.0}


@pytest.mark.asyncio
async def test_api_banks_list_and_trade_republic_connect_flow(client: AsyncClient, session):
    banks = (await client.get("/api/banking/banks")).json()
    names = {b["name"]: b for b in banks}
    assert names["Trade Republic"]["type"] == "traderepublic"
    assert names["N26"]["type"] == "none"
    assert names["comdirect"]["type"] == "fints"

    start = await client.post(
        "/api/banking/connect",
        json={"bank_type": "traderepublic", "login_name": "+49 170 1234567", "pin": "1234", "role": "household"},
    )
    body = start.json()
    assert body["success"] and body["requires_tan"] and body["tan_type"] == "decoupled"
    rows = (await client.get("/api/banking/connections")).json()
    assert [(r["bank_name"], r["adapter_type"], r["sync_status"]) for r in rows] == [("Trade Republic", "traderepublic", "syncing")]

    done = await client.post("/api/banking/tan", json={"session_id": body["session_id"], "tan": ""})
    assert done.json()["success"] is True
    acc = (await session.execute(select(Account).where(Account.iban == "TRADEREPUBLIC-9"))).scalar_one()
    assert (acc.is_depot, acc.include_in_household) == (False, True)

    removed = await client.delete(f"/api/banking/connections/{rows[0]['id']}")
    assert removed.status_code == 204
    assert (await client.get("/api/banking/connections")).json() == []
    conn = (await session.execute(select(BankConnection))).scalar_one()
    assert conn.pin_encrypted is None and conn.session_state_encrypted is None

    bad_iban = await client.post(
        "/api/banking/connect",
        json={"bank_type": "traderepublic", "login_name": "+49170", "pin": "1", "iban": "NL00"},
    )
    assert bad_iban.json()["success"] is False


# ── CLI ─────────────────────────────────────────────────────────────────────


def test_cli_import_budget_and_insights(tmp_path: Path, monkeypatch):
    url = f"sqlite+aiosqlite:///{tmp_path / 'cli.db'}"
    monkeypatch.setenv("SAVINGSTRACKER_DATABASE_URL", url)
    monkeypatch.setenv("SAVINGSTRACKER_NO_DOTENV", "1")
    get_settings.cache_clear()

    async def _setup():
        import_all_models()
        async with open_cli_session(url) as s:
            conn = await s.connection()
            await conn.run_sync(Base.metadata.create_all)
            s.add(User(name="CLI"))

    asyncio.run(_setup())
    csv_file = tmp_path / "n26.csv"
    csv_file.write_bytes(N26_CSV)
    app = cli.get_app()
    run = CliRunner().invoke
    try:
        dry = run(app, ["tx", "import", str(csv_file), "--dry-run", "--json"])
        assert dry.exit_code == 0, dry.output
        assert json.loads(dry.output)["rows"] == 3
        res = run(app, ["tx", "import", str(csv_file), "--new-account", "N26", "--json"])
        assert res.exit_code == 0, res.output
        assert '"new_transactions": 3' in res.output
        res = run(app, ["tx", "import", str(csv_file), "--account", "N26", "--json"])
        assert '"duplicates": 3' in res.output
        missing = run(app, ["tx", "import", str(tmp_path / "nope.csv"), "--json"])
        assert missing.exit_code == 2

        bal = run(app, ["account", "set", "N26", "--balance", "100,5", "--json"])
        assert bal.exit_code == 0 and '"balance": 100.5' in bal.output
        assert run(app, ["budget", "set", "Groceries", "250", "--json"]).exit_code == 0
        assert run(app, ["budget", "set", "Salary", "250", "--json"]).exit_code == 2
        listed = run(app, ["budget", "list", "--json"])
        assert '"Groceries"' in listed.output
        assert run(app, ["budget", "remove", "Groceries", "--json"]).exit_code == 0
        assert run(app, ["budget", "remove", "Groceries", "--json"]).exit_code == 1
        nw = run(app, ["insights", "networth", "--months", "2", "--json"])
        assert nw.exit_code == 0 and '"total": 100.5' in nw.output
        assert run(app, ["insights", "subscriptions", "--json"]).exit_code == 0
    finally:
        get_settings.cache_clear()
