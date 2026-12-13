"""Multi-bank CLI config, Trade Republic sync (fake client), and bank-agnostic persistence."""

from __future__ import annotations

import json
import re
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from typer.testing import CliRunner

from savingstracker import cli, logs
from savingstracker.config import ConfigError
from savingstracker.core.database import import_all_models
from savingstracker.sync import profiles, runner
from savingstracker.sync import traderepublic as tr
from tests.test_cli_sync import _FakeConn

cli_runner = CliRunner()
NOW = datetime(2026, 3, 15, 12, 0, tzinfo=UTC)


# ── profiles ────────────────────────────────────────────────────────────────


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"SAVINGSTRACKER_TOKEN_DIR": str(tmp_path / "tokens"), **extra}


def test_without_banks_env_the_legacy_single_bank_is_used(tmp_path, monkeypatch):
    legacy = runner.SyncConfig(
        bank_blz="12030000",
        bank_login="u",
        bank_pin="p",
        fints_url="https://fints.dkb.de/fints",
        fints_product_id="X",
        state_dir=tmp_path,
    )
    monkeypatch.setattr(runner, "load_sync_config", lambda: legacy)
    configs = profiles.load_bank_configs(_env(tmp_path))
    assert configs == [legacy]
    assert legacy.bank_id == runner.DEFAULT_BANK_ID
    assert legacy.state_key("bank_auth") == "bank_auth"


def test_several_banks_get_own_dirs_keys_and_urls(tmp_path):
    env = _env(
        tmp_path,
        SAVINGSTRACKER_BANKS="dkb, haspa,tr",
        SAVINGSTRACKER_BANK_DKB_BLZ="12030000",
        SAVINGSTRACKER_BANK_DKB_LOGIN="dkb-user",
        SAVINGSTRACKER_BANK_DKB_PIN="dkb-pin",
        SAVINGSTRACKER_BANK_HASPA_BLZ="20050550",
        SAVINGSTRACKER_BANK_HASPA_LOGIN="h",
        SAVINGSTRACKER_BANK_HASPA_PIN="hp",
        SAVINGSTRACKER_BANK_TR_TYPE="traderepublic",
        SAVINGSTRACKER_BANK_TR_LOGIN="+491701234567",
        SAVINGSTRACKER_BANK_TR_PIN="1234",
        SAVINGSTRACKER_BANK_TR_IBAN="DE12 1001 1001 2620 1234 56",
    )
    dkb, haspa, trc = profiles.load_bank_configs(env)

    assert (dkb.bank_id, dkb.kind, dkb.bank_name) == ("dkb", "fints", "DKB")
    assert dkb.fints_url == "https://fints.dkb.de/fints"
    assert dkb.state_dir == tmp_path / "tokens" / "dkb"
    assert dkb.state_key("sync_status") == "sync_status:dkb"
    assert haspa.fints_url == "https://banking-hh7.s-fints-pt-hh.de/fints30"
    assert haspa.bank_name == "Hamburger Sparkasse"

    assert isinstance(trc, tr.TradeRepublicConfig)
    assert trc.phone == "+491701234567"
    assert trc.iban == "DE12100110012620123456"
    assert trc.role == "depot"
    assert trc.state_dir == tmp_path / "tokens" / "tr"
    assert trc.state_key("bank_auth") == "bank_auth:tr"

    assert profiles.select_banks([dkb, haspa, trc], "TR") == [trc]
    with pytest.raises(ConfigError, match="configured banks: dkb, haspa, tr"):
        profiles.select_banks([dkb, haspa, trc], "ing")


def test_unknown_blz_needs_a_url_and_names_the_variable(tmp_path):
    env = _env(
        tmp_path,
        SAVINGSTRACKER_BANKS="vb",
        SAVINGSTRACKER_BANK_VB_BLZ="99999999",
        SAVINGSTRACKER_BANK_VB_LOGIN="u",
        SAVINGSTRACKER_BANK_VB_PIN="p",
    )
    (vb,) = profiles.load_bank_configs(env)
    assert vb.fints_url == ""
    with pytest.raises(ConfigError, match="SAVINGSTRACKER_BANK_VB_FINTS_URL"):
        vb.require_credentials()

    env["SAVINGSTRACKER_BANK_VB_FINTS_URL"] = "https://fints1.atruvia.de/cgi-bin/hbciservlet"
    (vb,) = profiles.load_bank_configs(env)
    assert vb.fints_url == "https://fints1.atruvia.de/cgi-bin/hbciservlet"
    vb.require_credentials()


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"SAVINGSTRACKER_BANKS": "dkb,default"}, "invalid bank id"),
        ({"SAVINGSTRACKER_BANKS": "Bad-Id!"}, "invalid bank id"),
        ({"SAVINGSTRACKER_BANKS": "x", "SAVINGSTRACKER_BANK_X_TYPE": "n26"}, "_TYPE must be"),
        (
            {
                "SAVINGSTRACKER_BANKS": "tr",
                "SAVINGSTRACKER_BANK_TR_TYPE": "tr",
                "SAVINGSTRACKER_BANK_TR_ROLE": "savings",
            },
            "_ROLE must be",
        ),
    ],
)
def test_invalid_bank_settings_are_rejected(tmp_path, extra, message):
    with pytest.raises(ConfigError, match=message):
        profiles.load_bank_configs(_env(tmp_path, **extra))


def test_every_bank_pin_is_redacted_from_logs():
    found = logs.secrets_from_environ(
        {"SAVINGSTRACKER_BANK_TR_PIN": "4711", "SAVINGSTRACKER_BANK_PIN": "dkbpin", "SPIN": "x"}
    )
    assert {"4711", "dkbpin"} <= found
    assert "x" not in found


# ── Trade Republic event mapping ────────────────────────────────────────────


def test_events_map_to_bookings_with_stable_ids():
    card = tr.event_to_transaction(
        {
            "id": "evt-1",
            "timestamp": "2026-03-14T23:30:00.000+0000",
            "title": "CAFE.GUSTAV/STUTTGART",
            "subtitle": None,
            "eventType": "card_successful_transaction",
            "status": "EXECUTED",
            "amount": {"value": -4.2, "currency": "EUR"},
        }
    )
    assert card is not None
    # 23:30 UTC is already the next day in Germany.
    assert card.transaction_date == date(2026, 3, 15)
    assert card.amount == Decimal("-4.2")
    assert card.counterparty == "CAFE.GUSTAV/STUTTGART"
    assert card.description == "CAFE.GUSTAV/STUTTGART"
    assert card.reference == "TR:CARD_SUCCESSFUL_TRANSACTION"
    assert card.external_id == "evt-1"

    plan = tr.event_to_transaction(
        {
            "id": "evt-2",
            "timestamp": "2026-03-02T08:00:00.000+0000",
            "title": "MSCI World",
            "subtitle": "Sparplan ausgeführt",
            "eventType": "SAVINGS_PLAN_EXECUTED",
            "amount": {"value": -100},
        }
    )
    assert plan is not None and plan.description == "Sparplan ausgeführt"

    for skipped in (
        {"id": "a", "timestamp": "2026-03-01T10:00:00Z", "status": "CANCELED", "amount": {"value": -1}},
        {"id": "b", "timestamp": "2026-03-01T10:00:00Z", "amount": {"value": 0}},
        {"id": "c", "timestamp": "2026-03-01T10:00:00Z", "amount": {}},
        {"id": "d", "timestamp": "", "amount": {"value": 5}},
    ):
        assert tr.event_to_transaction(skipped) is None


def test_trade_events_hit_the_depot_transfer_builtin_rule():
    from savingstracker.classification.service import BUILTIN_RULES

    def first_rule(blob: str) -> str | None:
        hit = next((r for r in BUILTIN_RULES if re.search(r.pattern, blob, re.I)), None)
        return hit.category_name if hit else None

    assert first_rule("Sparplan ausgeführt MSCI World TR:SAVINGS_PLAN_EXECUTED") == "Depot Transfer"
    assert first_rule("Kauforder Apple TR:TRADE_INVOICE") == "Depot Transfer"
    assert first_rule("REWE TR:CARD_SUCCESSFUL_TRANSACTION") == "Groceries"


def test_cash_balance_prefers_eur():
    assert tr.cash_balance([{"currencyId": "USD", "amount": 3}, {"currencyId": "EUR", "amount": 12.5}]) == (
        Decimal("12.5"),
        "EUR",
    )
    assert tr.cash_balance([]) == (None, "EUR")


# ── Trade Republic login / sync with a fake client ─────────────────────────


class _FakeTRClient:
    def __init__(self, *, session_valid: bool = False, needs_authenticator: bool = False) -> None:
        self.session_valid = session_valid
        self.needs_authenticator = needs_authenticator
        self.started = 0
        self.completed: list[tuple[str, str | None]] = []

    def resume(self) -> bool:
        return self.session_valid

    def start_login(self) -> dict[str, Any]:
        self.started += 1
        return {
            "process_id": f"proc-{self.started}",
            "needs_authenticator": self.needs_authenticator,
            "expires_in_s": 120,
        }

    def complete_login(self, pending: dict[str, Any], code: str | None) -> None:
        self.completed.append((pending["process_id"], code))
        self.session_valid = True

    def account_key(self) -> str:
        return "TRADEREPUBLIC-0123456789"

    def fetch(self, *, since, until, deadline, should_stop):
        items = [
            {
                "id": "e1",
                "timestamp": "2026-03-10T10:00:00.000+0000",
                "title": "Max Muster",
                "eventType": "INCOMING_TRANSFER",
                "amount": {"value": 500},
            },
            {
                "id": "e2",
                "timestamp": "2026-03-11T10:00:00.000+0000",
                "title": "Bäckerei",
                "eventType": "CARD_SUCCESSFUL_TRANSACTION",
                "amount": {"value": -3},
            },
            {
                "id": "e3",
                "timestamp": "2026-03-11T10:05:00.000+0000",
                "title": "Bäckerei",
                "eventType": "CARD_SUCCESSFUL_TRANSACTION",
                "amount": {"value": -3},
            },
        ]
        return [{"currencyId": "EUR", "amount": 494}], items, True


def _tr_config(tmp_path: Path, **kw: Any) -> tr.TradeRepublicConfig:
    return tr.TradeRepublicConfig(
        bank_id="tr", phone="+491701234567", pin="1234", state_dir=tmp_path / "tr", **kw
    )


def _capture_persist(calls: list[dict[str, Any]]):
    async def _persist(database_url, **kwargs):
        calls.append(kwargs)
        return runner.ImportSummary(
            accounts=1,
            new_transactions=sum(len(v) for v in kwargs["tx_by_iban"].values()),
            since=kwargs["since"],
            finished=kwargs["finished"],
        )

    return _persist


def test_tr_login_is_two_step_and_never_spams_new_approvals(tmp_path):
    conn = _FakeConn()
    cfg = _tr_config(tmp_path)
    client = _FakeTRClient()

    first = tr.run_login(cfg, conn=conn, now=NOW, client_factory=lambda _c: client)
    assert first.status == "mfa_required" and first.decoupled is True
    assert "--bank tr --code -" in first.message
    assert conn.store["bank_auth:tr"]["status"] == "mfa_required"
    pending_file = tr.login_pending_path(cfg.state_dir)
    assert pending_file.is_file() and oct(pending_file.stat().st_mode & 0o777) == "0o600"

    again = tr.run_login(cfg, conn=conn, now=NOW, client_factory=lambda _c: client)
    assert again.status == "mfa_required"
    assert client.started == 1  # the pending login is reused, no second push to the phone

    done = tr.run_login(cfg, conn=conn, code="OK", now=NOW, client_factory=lambda _c: client)
    assert done.status == "signed_in"
    assert client.completed == [("proc-1", None)]
    assert not pending_file.exists()
    assert conn.store["bank_auth:tr"]["status"] == "signed_in"


def test_tr_authenticator_code_is_passed_through(tmp_path):
    cfg = _tr_config(tmp_path)
    client = _FakeTRClient(needs_authenticator=True)
    start = tr.run_login(cfg, now=NOW, client_factory=lambda _c: client)
    assert start.decoupled is False and "authenticator" in start.challenge
    tr.run_login(cfg, code=" 123456 ", now=NOW, client_factory=lambda _c: client)
    assert client.completed == [("proc-1", "123456")]


def test_tr_code_without_pending_login_is_an_error(tmp_path):
    conn = _FakeConn()
    with pytest.raises(runner.SyncError, match="No pending Trade Republic login"):
        tr.run_login(_tr_config(tmp_path), conn=conn, code="OK", now=NOW, client_factory=lambda _c: _FakeTRClient())
    assert conn.store["bank_auth:tr"]["status"] == "error"


def test_tr_missing_credentials_name_the_variables(tmp_path):
    cfg = tr.TradeRepublicConfig(bank_id="tr", phone="", pin="", state_dir=tmp_path)
    with pytest.raises(runner.AuthRequiredError, match="SAVINGSTRACKER_BANK_TR_LOGIN"):
        tr.run_login(cfg, now=NOW, client_factory=lambda _c: _FakeTRClient())


def test_tr_sync_persists_depot_account_and_keeps_identical_card_payments(tmp_path):
    conn = _FakeConn()
    calls: list[dict[str, Any]] = []
    cfg = _tr_config(tmp_path, iban="DE12100110012620123456")
    summary = tr.run_sync_once(
        conn,
        cfg,
        now=NOW,
        client_factory=lambda _c: _FakeTRClient(session_valid=True),
        persist_fn=_capture_persist(calls),
    )
    assert summary.new_transactions == 3
    (call,) = calls
    (account,) = call["accounts"]
    assert account.iban == "DE12100110012620123456"
    assert account.balance == Decimal("494")
    assert (account.is_depot, account.include_in_household) == (True, False)
    assert account.display_name == "Trade Republic"
    txs = call["tx_by_iban"]["DE12100110012620123456"]
    assert [t.external_id for t in txs] == ["e1", "e2", "e3"]
    assert conn.store["sync_status:tr"]["ok"] is True


def test_tr_sync_without_session_starts_login_then_finishes_after_approval(tmp_path):
    conn = _FakeConn()
    calls: list[dict[str, Any]] = []
    cfg = _tr_config(tmp_path, role="household")
    client = _FakeTRClient(session_valid=False)
    with pytest.raises(runner.TanRequiredError) as excinfo:
        tr.run_sync_once(conn, cfg, now=NOW, client_factory=lambda _c: client, persist_fn=_capture_persist(calls))
    assert excinfo.value.decoupled is True
    assert json.loads(tr.login_pending_path(cfg.state_dir).read_text())["kind"] == "sync_once"
    assert calls == []

    outcome = tr.run_login(
        cfg, conn=conn, code="OK", now=NOW, client_factory=lambda _c: client, persist_fn=_capture_persist(calls)
    )
    assert outcome.sync_summary is not None and outcome.sync_summary.new_transactions == 3
    (account,) = calls[0]["accounts"]
    assert account.iban == "TRADEREPUBLIC-0123456789"
    assert (account.is_depot, account.include_in_household) == (False, True)


def test_tr_client_uses_only_the_v2_login_without_waf_token(tmp_path):
    pytest.importorskip("pytr")
    client = tr.TradeRepublicClient(_tr_config(tmp_path))
    assert client._api._use_v2_login is True
    assert client._api._waf_token is None


# ── multi-bank CLI ──────────────────────────────────────────────────────────


def _two_banks(tmp_path: Path) -> list[profiles.BankConfig]:
    dkb = runner.build_fints_config(
        blz="12030000",
        login="u",
        pin="p",
        configured_url="",
        state_dir=tmp_path / "dkb",
        bank_id="dkb",
        env_prefix="SAVINGSTRACKER_BANK_DKB",
    )
    return [dkb, _tr_config(tmp_path)]


def test_cli_once_reports_each_bank_and_exits_for_the_bank_needing_approval(tmp_path, monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(profiles, "load_bank_configs", lambda: _two_banks(tmp_path))
    monkeypatch.setattr("savingstracker.db.connect", lambda: conn)

    def _fake_once(_conn, config, **_kw):
        if config.bank_id == "tr":
            raise runner.TanRequiredError(
                "Confirm in the Trade Republic app.", challenge="Confirm", decoupled=True
            )
        return runner.ImportSummary(accounts=2, new_transactions=7, since=date(2026, 3, 1))

    monkeypatch.setattr(profiles, "run_sync_once", _fake_once)
    res = cli_runner.invoke(cli.get_app(), ["sync", "once", "--json"])
    assert res.exit_code == 3, res.output
    payload = json.loads(res.output)
    assert payload["bank"] == "tr"
    assert payload["status"] == "mfa_required"
    assert payload["decoupled"] is True
    assert [b["bank"] for b in payload["banks"]] == ["dkb", "tr"]
    assert payload["banks"][0]["result"]["new_transactions"] == 7
    assert "exit_code" not in payload["banks"][1]


def test_cli_once_all_banks_ok_exits_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "load_bank_configs", lambda: _two_banks(tmp_path))
    monkeypatch.setattr("savingstracker.db.connect", lambda: _FakeConn())
    monkeypatch.setattr(
        profiles,
        "run_sync_once",
        lambda _c, config, **_kw: runner.ImportSummary(accounts=1, new_transactions=2, since=date(2026, 3, 1)),
    )
    res = cli_runner.invoke(cli.get_app(), ["sync", "once", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["ok"] is True and payload["finished"] is True
    assert "4 new transactions across 2 accounts" in payload["summary"]


def test_cli_login_needs_bank_when_several_are_configured(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "load_bank_configs", lambda: _two_banks(tmp_path))
    res = cli_runner.invoke(cli.get_app(), ["sync", "login", "--json"])
    assert res.exit_code == 2
    assert "pass --bank" in res.output

    res = cli_runner.invoke(cli.get_app(), ["sync", "login", "--bank", "ing", "--json"])
    assert res.exit_code == 2
    assert "configured banks: dkb, tr" in res.output


# ── persistence ─────────────────────────────────────────────────────────────


@pytest.fixture
async def async_session():
    import_all_models()
    from savingstracker.core.base_model import Base

    engine = create_async_engine("sqlite+aiosqlite:///:memory:", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


@pytest.mark.asyncio
async def test_external_ids_keep_identical_same_day_bookings(async_session: AsyncSession):
    from savingstracker.accounts.service import create_account
    from savingstracker.transactions.service import add_transaction
    from savingstracker.users.models import User

    user = User(name="Household")
    async_session.add(user)
    await async_session.flush()
    acc = await create_account(async_session, user.id, "Trade Republic", iban="TRADEREPUBLIC-1")

    common = dict(
        session=async_session,
        user_id=user.id,
        account_id=acc.id,
        tx_date=date(2026, 3, 11),
        amount=Decimal("-3"),
        description="Bäckerei",
        auto_classify=False,
    )
    a = await add_transaction(**common, external_id="e2")
    b = await add_transaction(**common, external_id="e3")
    assert a.id != b.id
    with pytest.raises(ValueError):
        await add_transaction(**common, external_id="e2")
    # Without external ids the old (date, amount, description) dedupe still applies.
    await add_transaction(**common)
    with pytest.raises(ValueError):
        await add_transaction(**common)
    assert uuid.UUID(str(a.id))
