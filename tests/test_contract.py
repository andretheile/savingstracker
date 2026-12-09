"""Verify packaged SQL migrations and the Tilee runtime contract file."""

from __future__ import annotations

import importlib.resources
import tomllib
from urllib.parse import urlsplit

from savingstracker import migrate
from savingstracker.banking.adapters.fints_adapter import KNOWN_FINTS_URLS


def test_packaged_migrations_are_discoverable() -> None:
    migrations = migrate.discover()
    assert [m.version for m in migrations] == [1]
    assert migrations[0].filename == "0001_init.sql"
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

    db = contract["database"]
    assert db["migrate"][:3] == ["savingstracker", "db", "migrate"]
    assert db["status"][:3] == ["savingstracker", "db", "status"]
    assert {"account_balances", "transactions_enriched", "monthly_cashflow"} <= set(db["views"])
    assert {"accounts", "transactions", "categories", "sync_state"} <= set(db["tables"])

    # Every table and view named in the contract must exist in the packaged SQL migrations.
    all_sql = "\n".join(m.path.read_text("utf-8") for m in migrate.discover())
    for view in db["views"]:
        assert f"CREATE VIEW {view}" in all_sql
    for table in db["tables"]:
        assert f"CREATE TABLE {table}" in all_sql

    cmds = contract["commands"]
    assert cmds["login_start"][:3] == ["savingstracker", "sync", "login"]
    assert "--code" in cmds["login_code"]
    assert cmds["sync_once"][:3] == ["savingstracker", "sync", "once"]
    assert cmds["sync_once_budget_s"] <= 60
    assert cmds["backfill"][:3] == ["savingstracker", "sync", "backfill"]
    assert cmds["status"][:3] == ["savingstracker", "sync", "status"]

    disk = contract["disk"]
    assert disk["state_dir_env"] == "SAVINGSTRACKER_STATE_DIR"
    assert disk["state_dir_approx_bytes"] > 0
