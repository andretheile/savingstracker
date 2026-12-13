"""End-to-end tests for domain CLI commands (`tx`, `account`, `kpi`)."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from pathlib import Path

from typer.testing import CliRunner

from savingstracker import cli
from savingstracker.accounts.service import create_account
from savingstracker.config import get_settings
from savingstracker.core.base_model import Base
from savingstracker.core.database import import_all_models, open_cli_session
from savingstracker.users.models import User

runner = CliRunner()


def _init_sqlite_db(tmp_path: Path, monkeypatch) -> str:
    db_file = tmp_path / "manage_cli.db"
    url = f"sqlite+aiosqlite:///{db_file}"
    monkeypatch.setenv("SAVINGSTRACKER_DATABASE_URL", url)
    monkeypatch.setenv("SAVINGSTRACKER_NO_DOTENV", "1")
    get_settings.cache_clear()

    async def _setup() -> None:
        import_all_models()
        async with open_cli_session(url) as session:
            conn = await session.connection()
            await conn.run_sync(Base.metadata.create_all)
            user = User(name="CLI Household")
            session.add(user)
            await session.flush()
            await create_account(
                session,
                user_id=user.id,
                name="Joint Giro",
                iban="DE89370400440532013000",
                initial_balance=2000.0,
                include_in_household=True,
            )

    asyncio.run(_setup())
    return url


def test_manage_cli_help_lists_tx_account_kpi() -> None:
    app = cli.get_app()
    root_help = runner.invoke(app, ["--help"])
    assert root_help.exit_code == 0
    for grp in ("db", "sync", "tx", "account", "kpi"):
        assert grp in root_help.output

    for grp in ("tx", "account", "kpi"):
        res = runner.invoke(app, [grp, "--help"])
        assert res.exit_code == 0, res.output


def test_tx_add_classify_learns_rule_and_exclude_roundtrip(tmp_path: Path, monkeypatch) -> None:
    _init_sqlite_db(tmp_path, monkeypatch)
    app = cli.get_app()
    today_iso = date.today().isoformat()
    try:
        # 1. List seeded categories
        res_cats = runner.invoke(app, ["tx", "categories", "--json"])
        assert res_cats.exit_code == 0, res_cats.output
        cat_names = {c["name"] for c in json.loads(res_cats.output)}
        assert {"Salary", "Groceries", "Depot Transfer"} <= cat_names

        # 2. Add two uncategorized bookings from the same custom merchant
        r1 = runner.invoke(
            app,
            [
                "tx", "add",
                "--account", "Joint Giro",
                "--date", today_iso,
                "--amount", "-34.50",
                "--description", "Baeckerei Sonnenschein Brot",
                "--counterparty", "Baeckerei Sonnenschein",
                "--json",
            ],
        )
        assert r1.exit_code == 0, r1.output
        tx1 = json.loads(r1.output)

        r2 = runner.invoke(
            app,
            [
                "tx", "add",
                "--account", "DE89370400440532013000",
                "--date", today_iso,
                "--amount", "-12.00",
                "--description", "Baeckerei Sonnenschein Brezel",
                "--counterparty", "Baeckerei Sonnenschein",
                "--json",
            ],
        )
        assert r2.exit_code == 0, r2.output

        # 3. Manually classify tx1 -> learns merchant rule and reclassifies tx2 automatically!
        r_cls = runner.invoke(app, ["tx", "classify", tx1["id"], "Groceries", "--json"])
        assert r_cls.exit_code == 0, r_cls.output
        cls_data = json.loads(r_cls.output)
        assert cls_data["category_name"] == "Groceries"
        assert cls_data["reclassified"] >= 1
        assert cls_data["kpis_updated"] > 0

        # 4. Exclude and re-include tx1
        r_ex = runner.invoke(app, ["tx", "exclude", tx1["id"], "--json"])
        assert r_ex.exit_code == 0, r_ex.output
        assert json.loads(r_ex.output)["exclude_from_totals"] is True

        r_inc = runner.invoke(app, ["tx", "exclude", tx1["id"], "--include", "--json"])
        assert r_inc.exit_code == 0, r_inc.output
        assert json.loads(r_inc.output)["exclude_from_totals"] is False

        # 5. Reclassify command runs cleanly
        r_re = runner.invoke(app, ["tx", "reclassify", "--json"])
        assert r_re.exit_code == 0, r_re.output
        assert "updated" in json.loads(r_re.output)
    finally:
        get_settings.cache_clear()


def test_account_set_and_add_depot_reclassifies(tmp_path: Path, monkeypatch) -> None:
    _init_sqlite_db(tmp_path, monkeypatch)
    app = cli.get_app()
    today_iso = date.today().isoformat()
    depot_iban = "DE44500105175407324931"
    try:
        # List accounts
        r_list = runner.invoke(app, ["account", "list", "--json"])
        assert r_list.exit_code == 0, r_list.output
        accs = json.loads(r_list.output)
        assert len(accs) == 1
        acc_id = accs[0]["id"]

        # Add a transfer to the future depot IBAN before depot is registered
        r_tx = runner.invoke(
            app,
            [
                "tx", "add",
                "--account", acc_id,
                "--date", today_iso,
                "--amount", "-500.00",
                "--description", f"Sparplan an {depot_iban}",
                "--counterparty", "Broker",
                "--json",
            ],
        )
        assert r_tx.exit_code == 0, r_tx.output

        # Invalid IBAN rejected with exit 2
        r_bad = runner.invoke(app, ["account", "add-depot", "--iban", "NOT-AN-IBAN", "--json"])
        assert r_bad.exit_code == 2

        # Register depot IBAN -> sets is_depot=True, include_in_household=False, reclassifies transfer
        r_dep = runner.invoke(
            app,
            ["account", "add-depot", "--iban", depot_iban, "--name", "DKB Depot", "--json"],
        )
        assert r_dep.exit_code == 0, r_dep.output
        dep_data = json.loads(r_dep.output)
        assert dep_data["is_depot"] is True
        assert dep_data["include_in_household"] is False
        assert dep_data["reclassified"] >= 1

        # Toggle household -> personal -> household
        r_pers = runner.invoke(app, ["account", "set", acc_id, "--personal", "--json"])
        assert r_pers.exit_code == 0, r_pers.output
        assert json.loads(r_pers.output)["include_in_household"] is False

        r_hh = runner.invoke(app, ["account", "set", acc_id, "--household", "--json"])
        assert r_hh.exit_code == 0, r_hh.output
        assert json.loads(r_hh.output)["include_in_household"] is True
    finally:
        get_settings.cache_clear()


def test_kpi_validate_add_eval_and_list(tmp_path: Path, monkeypatch) -> None:
    _init_sqlite_db(tmp_path, monkeypatch)
    app = cli.get_app()
    today = date.today()
    month_str = today.strftime("%Y-%m")
    try:
        # Validate valid and invalid formulas
        r_ok = runner.invoke(
            app, ["kpi", "validate", "pct(net_cashflow, total_income)", "--json"]
        )
        assert r_ok.exit_code == 0, r_ok.output
        assert json.loads(r_ok.output)["is_valid"] is True

        r_bad = runner.invoke(app, ["kpi", "validate", "__import__('os')", "--json"])
        assert r_bad.exit_code == 1
        assert json.loads(r_bad.output)["is_valid"] is False

        # Add income and expense transactions
        runner.invoke(
            app,
            [
                "tx", "add",
                "--account", "Joint Giro",
                "--date", today.isoformat(),
                "--amount", "2000.00",
                "--description", "Gehalt",
                "--json",
            ],
        )
        runner.invoke(
            app,
            [
                "tx", "add",
                "--account", "Joint Giro",
                "--date", today.isoformat(),
                "--amount", "-500.00",
                "--description", "REWE Markt",
                "--json",
            ],
        )

        # Add custom KPI and verify immediate evaluation
        r_add = runner.invoke(
            app,
            [
                "kpi", "add",
                "--name", "Groceries Ratio",
                "--formula", "pct(category_groceries_total, total_expense)",
                "--unit", "%",
                "--json",
            ],
        )
        assert r_add.exit_code == 0, r_add.output
        added = json.loads(r_add.output)
        assert added["name"] == "Groceries Ratio"
        assert added["value"] == 100.0

        # Evaluate explicit month and list KPIs
        r_eval = runner.invoke(app, ["kpi", "eval", "--month", month_str, "--json"])
        assert r_eval.exit_code == 0, r_eval.output
        evaluated = {k["name"]: k["value"] for k in json.loads(r_eval.output)}
        assert evaluated["Savings Rate"] == 75.0
        assert evaluated["Groceries Ratio"] == 100.0

        r_list = runner.invoke(app, ["kpi", "list", "--json"])
        assert r_list.exit_code == 0, r_list.output
        listed = {k["name"]: k["value"] for k in json.loads(r_list.output)}
        assert listed["Savings Rate"] == 75.0
        assert listed["Groceries Ratio"] == 100.0
    finally:
        get_settings.cache_clear()
