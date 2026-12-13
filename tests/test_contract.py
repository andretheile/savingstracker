"""Verify packaged SQL migrations, package version parity, and Tilee runtime contract."""

from __future__ import annotations

import importlib.metadata
import importlib.resources
import re
import tomllib
from urllib.parse import urlsplit

import savingstracker
from savingstracker import migrate
from savingstracker.banking.adapters.fints_adapter import KNOWN_FINTS_URLS


def test_version_matches_package_metadata() -> None:
    assert savingstracker.__version__ == importlib.metadata.version("savingstracker")


def test_packaged_migrations_are_discoverable() -> None:
    migrations = migrate.discover()
    assert [m.version for m in migrations] == [1, 2, 3]
    assert migrations[0].filename == "0001_init.sql"
    assert migrations[1].filename == "0002_cashflow_and_kpis.sql"
    assert migrations[2].filename == "0003_budgets_snapshots_imports.sql"
    assert migrations[0].path.parent == migrate.default_migrations_dir()


def test_contract_toml_is_valid_and_complete() -> None:
    raw = (
        importlib.resources.files("savingstracker")
        .joinpath("contract.toml")
        .read_text("utf-8")
    )
    contract = tomllib.loads(raw)

    assert contract["schema_version"] == 1
    assert contract["package"]["name"] == "savingstracker"
    assert contract["package"]["extra"] == "core"

    net = contract["network"]
    assert net["protocol"] == "https"
    assert net["honours_proxy_env"] is True
    assert net["honours_ca_env"] is True
    known_hosts = {urlsplit(url).hostname for url in KNOWN_FINTS_URLS.values()}
    assert known_hosts <= set(net["hosts"])
    assert all("://" not in h for h in net["hosts"])

    secrets = contract["secrets"]
    assert {
        "SAVINGSTRACKER_BANK_BLZ",
        "SAVINGSTRACKER_BANK_LOGIN",
        "SAVINGSTRACKER_BANK_PIN",
    } <= set(secrets["env"])
    assert len(secrets["outputs"]) >= 2
    assert all("$SAVINGSTRACKER_TOKEN_DIR/" in out["path"] for out in secrets["outputs"])

    settings_section = contract["settings"]
    assert settings_section["no_dotenv_env"] == "SAVINGSTRACKER_NO_DOTENV"

    db = contract["database"]
    assert db["migrate"][:3] == ["savingstracker", "db", "migrate"]
    assert db["migrate_idempotent"] is True
    assert db["status"][:3] == ["savingstracker", "db", "status"]
    assert {
        "account_balances",
        "transactions_enriched",
        "monthly_cashflow",
        "monthly_category_totals",
        "kpi_latest",
    } <= set(db["views"])
    assert {"accounts", "transactions", "categories", "sync_state"} <= set(db["tables"])

    view_columns = db["view_columns"]
    private_columns = db["private_columns"]
    for view in db["views"]:
        assert view in view_columns and view_columns[view]
        assert view in private_columns
        assert set(private_columns[view]) <= set(view_columns[view])
    assert "iban" in private_columns["account_balances"]
    assert {"account_iban", "description", "counterparty", "reference"} <= set(
        private_columns["transactions_enriched"]
    )
    assert "counts_in_cashflow" in view_columns["transactions_enriched"]
    assert "display_category_name" in view_columns["transactions_enriched"]

    # Every table and view named in the contract must exist in the packaged SQL migrations.
    all_sql = "\n".join(m.path.read_text("utf-8") for m in migrate.discover())
    for view in db["views"]:
        assert f"CREATE VIEW {view}" in all_sql
    for table in db["tables"]:
        assert f"CREATE TABLE {table}" in all_sql

    cmds = contract["commands"]
    assert {
        "tx_classify",
        "tx_exclude",
        "tx_reclassify",
        "account_set",
        "account_add_depot",
        "kpi_add",
        "kpi_eval",
    } <= set(cmds["actions"])
    assert cmds["login_start"][:3] == ["savingstracker", "sync", "login"]
    assert cmds["login_code"] == ["savingstracker", "sync", "login", "--code", "-", "--json"]
    assert cmds["login_code_stdin"]
    pattern = re.compile(cmds["login_code_pattern"])
    assert pattern.match("123456")
    assert pattern.match("OK")
    assert pattern.match("ok")
    assert not pattern.match("not-a-tan")

    assert cmds["sync_once"] == ["savingstracker", "sync", "once", "--budget-s", "25", "--json"]
    assert cmds["sync_once_budget_s"] == 25
    assert cmds["backfill"][:3] == ["savingstracker", "sync", "backfill"]
    assert cmds["backfill_progress"] == "ndjson"
    assert cmds["backfill_timeout_s"] > 0
    assert cmds["status"][:3] == ["savingstracker", "sync", "status"]

    codes = cmds["exit_codes"]
    assert codes == {
        "ok": 0,
        "error": 1,
        "usage": 2,
        "mfa_required": 3,
        "auth_required": 4,
        "busy": 5,
        "rate_limited": 75,
    }
    by_cmd = cmds["exit_codes_by_command"]
    assert set(by_cmd) == {"login_start", "login_code", "sync_once", "backfill", "status"}
    assert 5 in by_cmd["sync_once"]
    assert 4 in by_cmd["sync_once"]
    assert 75 in by_cmd["sync_once"]
    assert 3 in by_cmd["backfill"]
    assert "accounts_count" in cmds["status_schema"]

    disk = contract["disk"]
    assert disk["token_dir_env"] == "SAVINGSTRACKER_TOKEN_DIR"
    assert 0 < disk["token_dir_approx_bytes"] <= 8192
