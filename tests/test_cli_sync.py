"""Tests for the savingstracker CLI (`db` & `sync`) and two-step FinTS TAN flow."""

from __future__ import annotations

import json
import stat
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from savingstracker import cli
from savingstracker.banking.adapters.base import BankAccountInfo, RawTransaction
from savingstracker.sync import runner, state

cli_runner = CliRunner()


class _FakeTanResponse:
    def __init__(self, challenge: str = "Approve in DKB App", decoupled: bool = True) -> None:
        self.challenge = challenge
        self.decoupled = decoupled

    def get_data(self) -> bytes:
        return b"fake-tan-blob"


class _FakeFinTSClient:
    def __init__(
        self,
        *,
        require_tan: bool = False,
        accounts: list[BankAccountInfo] | None = None,
        transactions: dict[str, list[RawTransaction]] | None = None,
    ) -> None:
        self.require_tan = require_tan
        self.selected_security_function = "940"
        self.init_tan_response = _FakeTanResponse() if require_tan else None
        self._accounts = accounts or []
        self._transactions = transactions or {}
        self.tan_submitted: list[tuple[str, bool]] = []
        self.resumed = False

    def fetch_tan_mechanisms(self) -> None:
        pass

    def get_tan_mechanisms(self) -> dict[str, str]:
        return {"940": "DKB App"}

    def set_tan_mechanism(self, mech: str) -> None:
        self.selected_security_function = mech

    def __enter__(self) -> _FakeFinTSClient:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def pause_dialog(self) -> bytes:
        return b"fake-dialog-blob"

    @contextmanager
    def resume_dialog(self, dialog_data: bytes):
        assert dialog_data == b"fake-dialog-blob"
        self.resumed = True
        yield self

    def send_tan(self, tan_response: Any, tan_value: str) -> str:
        self.tan_submitted.append((tan_value, bool(getattr(tan_response, "decoupled", False))))
        return "OK"

    def deconstruct(self, including_private: bool = False) -> bytes:
        return b"fake-client-state-v1"


class _FakeConn:
    """In-memory stand-in for psycopg.Connection used by unit tests."""

    def __init__(self) -> None:
        self.store: dict[str, dict[str, Any]] = {}
        self.accounts_count = 2
        self.tx_count = 42
        self.latest_date = date(2026, 3, 15)

    def execute(self, query: str, params: tuple[Any, ...] = ()):
        q = " ".join(query.split()).lower()
        if q.startswith("select value from sync_state"):
            val = self.store.get(params[0])
            return _FakeCursor({"value": val} if val is not None else None)
        if q.startswith("insert into sync_state"):
            key, jsonb_val, _ts = params
            self.store[key] = jsonb_val.obj
            return _FakeCursor(None)
        if "from accounts" in q:
            return _FakeCursor({"n": self.accounts_count})
        if "from transactions" in q:
            return _FakeCursor({"n": self.tx_count, "latest": self.latest_date})
        if "pg_try_advisory_lock" in q:
            return _FakeCursor({"locked": True})
        return _FakeCursor(None)

    def close(self) -> None:
        pass


class _FakeCursor:
    def __init__(self, row: Any) -> None:
        self._row = row

    def fetchone(self) -> Any:
        return self._row


def _make_config(tmp_path: Path) -> runner.SyncConfig:
    return runner.SyncConfig(
        bank_blz="12030000",
        bank_login="testuser",
        bank_pin="testpin123",
        fints_url="https://fints.dkb.de/fints",
        fints_product_id="TESTPROD",
        state_dir=tmp_path / "state",
        bank_name="DKB",
        database_url="sqlite+aiosqlite:///:memory:",
    )


def test_cli_help_lists_db_and_sync_commands() -> None:
    app = cli.get_app()
    for args in (["--help"], ["db", "--help"], ["sync", "--help"]):
        res = cli_runner.invoke(app, args)
        assert res.exit_code == 0, res.output
    res = cli_runner.invoke(app, ["db", "--help"])
    assert "migrate" in res.output and "status" in res.output
    res = cli_runner.invoke(app, ["sync", "--help"])
    for cmd in ("login", "once", "backfill", "status"):
        assert cmd in res.output


def test_login_no_tan_saves_state_with_0600(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    conn = _FakeConn()
    fake_client = _FakeFinTSClient(require_tan=False)

    outcome = runner.run_login(
        cfg,
        conn=conn,  # type: ignore[arg-type]
        client_factory=lambda _c, _d: fake_client,
    )
    assert outcome.status == "signed_in"
    state_file = state.fints_state_path(cfg.state_dir)
    assert state_file.read_bytes() == b"fake-client-state-v1"
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(cfg.state_dir.stat().st_mode) == 0o700
    assert conn.store["bank_auth"]["status"] == "signed_in"


def test_two_step_decoupled_login_and_confirm(tmp_path: Path, monkeypatch) -> None:
    cfg = _make_config(tmp_path)
    conn = _FakeConn()
    step1_client = _FakeFinTSClient(require_tan=True)

    # Step 1: pauses dialog and writes 0600 tan_pending.json
    outcome1 = runner.run_login(
        cfg,
        conn=conn,  # type: ignore[arg-type]
        client_factory=lambda _c, _d: step1_client,
    )
    assert outcome1.status == "mfa_required"
    assert outcome1.decoupled is True
    pending_file = state.tan_pending_path(cfg.state_dir)
    assert pending_file.is_file()
    assert stat.S_IMODE(pending_file.stat().st_mode) == 0o600
    # PIN must never be written to tan_pending.json
    assert cfg.bank_pin not in pending_file.read_text(encoding="utf-8")

    # Step 2: resumes paused dialog, confirms decoupled approval, cleans up tan_pending.json
    step2_client = _FakeFinTSClient(require_tan=False)
    monkeypatch.setattr(
        "fints.client.NeedRetryResponse.from_data",
        classmethod(lambda cls, data: _FakeTanResponse(decoupled=False)),
    )
    outcome2 = runner.run_login(
        cfg,
        conn=conn,  # type: ignore[arg-type]
        code="OK",
        client_factory=lambda _c, _d: step2_client,
    )
    assert outcome2.status == "signed_in"
    assert step2_client.resumed is True
    assert step2_client.tan_submitted == [("", True)]
    assert not pending_file.exists()
    assert state.fints_state_path(cfg.state_dir).is_file()


def test_sync_once_pauses_on_tan_then_login_completes_import(tmp_path: Path, monkeypatch) -> None:
    cfg = _make_config(tmp_path)
    conn = _FakeConn()
    step1_client = _FakeFinTSClient(require_tan=True)

    # sync once hits TAN -> raises TanRequiredError & saves kind="sync_once"
    try:
        runner.run_sync_once(
            conn,  # type: ignore[arg-type]
            cfg,
            since_date=date(2026, 2, 1),
            client_factory=lambda _c, _d: step1_client,
        )
        raise AssertionError("expected TanRequiredError")
    except runner.TanRequiredError as exc:
        assert exc.decoupled is True

    pending = state.load_tan_pending(cfg.state_dir)
    assert pending is not None
    assert pending["kind"] == "sync_once"
    assert pending["since"] == "2026-02-01"

    # Step 2 completes both auth and import inside the approved dialog
    step2_client = _FakeFinTSClient(require_tan=False)
    monkeypatch.setattr(
        "fints.client.NeedRetryResponse.from_data",
        classmethod(lambda cls, data: _FakeTanResponse(decoupled=False)),
    )
    monkeypatch.setattr(
        runner,
        "_fetch_from_open_client",
        lambda *_a, **_kw: (
            [BankAccountInfo("DE89370400440532013000", "Giro", "EUR", Decimal("2500.00"))],
            {
                "DE89370400440532013000": [
                    RawTransaction(date(2026, 2, 10), None, Decimal("-45.00"), "REWE", "REWE", "")
                ]
            },
            True,
        ),
    )

    async def fake_persist(*_a, **_kw):
        return runner.ImportSummary(
            accounts=1, new_transactions=1, classified=1, since=date(2026, 2, 1)
        )

    outcome = runner.run_login(
        cfg,
        conn=conn,  # type: ignore[arg-type]
        code="OK",
        client_factory=lambda _c, _d: step2_client,
        persist_fn=fake_persist,
    )
    assert outcome.status == "signed_in"
    assert outcome.sync_summary is not None
    assert outcome.sync_summary.new_transactions == 1
    assert conn.store["sync_status"]["ok"] is True


def test_sync_cli_exit_code_3_on_mfa_required(tmp_path: Path, monkeypatch) -> None:
    cfg = _make_config(tmp_path)
    conn = _FakeConn()
    monkeypatch.setattr(runner, "load_sync_config", lambda: cfg)
    monkeypatch.setattr("savingstracker.db.connect", lambda: conn)
    monkeypatch.setattr(
        runner,
        "run_login",
        lambda *_a, **_kw: runner.LoginOutcome(
            status="mfa_required",
            decoupled=True,
            challenge="Approve in DKB app",
            message="Approve in DKB app",
        ),
    )
    res = cli_runner.invoke(cli.get_app(), ["sync", "login", "--json"])
    assert res.exit_code == 3
    payload = json.loads(res.output)
    assert payload["status"] == "mfa_required"
    assert payload["decoupled"] is True


def test_sync_status_is_read_only_without_network(tmp_path: Path, monkeypatch) -> None:
    cfg = _make_config(tmp_path)
    state.save_fints_state(cfg.state_dir, b"saved")
    conn = _FakeConn()
    conn.store["sync_status"] = {"ok": True, "last_synced_at": "2026-03-15T10:00:00+00:00"}

    monkeypatch.setattr(runner, "load_sync_config", lambda: cfg)
    monkeypatch.setattr("savingstracker.db.connect_ro", lambda: conn)

    res = cli_runner.invoke(cli.get_app(), ["sync", "status", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["has_fints_state"] is True
    assert data["tan_pending"] is False
    assert data["accounts_count"] == 2
    assert data["transactions_count"] == 42
    assert data["latest_transaction_date"] == "2026-03-15"
