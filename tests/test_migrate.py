"""Real PostgreSQL migration tests, including Tilee's plain single-schema role via PGOPTIONS."""

from __future__ import annotations

import importlib.resources
import os
import tomllib
import uuid
from datetime import date
from decimal import Decimal
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql

from savingstracker import db, migrate
from savingstracker.accounts.service import create_account
from savingstracker.classification.service import seed_default_categories
from savingstracker.config import get_settings
from savingstracker.core.database import open_cli_session
from savingstracker.transactions.service import add_transaction
from savingstracker.users.models import User


def _admin_url() -> str | None:
    url = os.environ.get("SAVINGSTRACKER_TEST_ADMIN_URL", "").strip()
    if not url:
        return None
    try:
        with psycopg.connect(url, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return url
    except psycopg.Error:
        return None


def _url_for(admin_url: str, *, user: str, password: str, dbname: str) -> str:
    parts = urlsplit(admin_url)
    host = parts.hostname or "localhost"
    port = f":{parts.port}" if parts.port else ""
    return urlunsplit((parts.scheme, f"{user}:{password}@{host}{port}", f"/{dbname}", "", ""))


@pytest.mark.db
async def test_plain_single_schema_role_migrates_and_queries_via_pgoptions(monkeypatch) -> None:
    """A plain role owning one schema (no CREATE on public) migrates and runs asyncpg via PGOPTIONS."""
    admin_url = _admin_url()
    if not admin_url:
        pytest.skip("PostgreSQL not reachable (set SAVINGSTRACKER_TEST_ADMIN_URL to run)")

    contract = tomllib.loads(
        importlib.resources.files("savingstracker")
        .joinpath("contract.toml")
        .read_text("utf-8")
    )
    contract_tables = set(contract["database"]["tables"])
    contract_views = set(contract["database"]["views"])

    suffix = uuid.uuid4().hex[:10]
    dbname = f"st_tilee_{suffix}"
    role = f"tilee_role_{suffix}"
    schema = f"tilee_sch_{suffix}"
    password = f"pw_{suffix}"

    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(dbname)))

    try:
        db_admin_url = _url_for(
            admin_url,
            user=urlsplit(admin_url).username or "postgres",
            password=urlsplit(admin_url).password or "",
            dbname=dbname,
        )
        with psycopg.connect(db_admin_url, autocommit=True) as admin:
            admin.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(dbname), sql.Identifier(role)
                )
            )
            admin.execute(
                sql.SQL("CREATE SCHEMA {} AUTHORIZATION {}").format(
                    sql.Identifier(schema), sql.Identifier(role)
                )
            )
            admin.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")

        plain_url = _url_for(admin_url, user=role, password=password, dbname=dbname)
        monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema}")
        monkeypatch.delenv("SAVINGSTRACKER_DATABASE_SCHEMA", raising=False)
        monkeypatch.setenv("SAVINGSTRACKER_DATABASE_URL", plain_url)
        get_settings.cache_clear()
        try:
            # 1. Plain-role migration via psycopg + PGOPTIONS
            with db.connect(plain_url) as conn:
                assert conn.execute("SELECT current_schema() AS s").fetchone()["s"] == schema
                applied = migrate.migrate(conn)
                assert [m.version for m in applied] == [m.version for m in migrate.discover()]
                assert migrate.migrate(conn) == []
                assert all(s.state == "applied" for s in migrate.status(conn))

                tables = {
                    r["tablename"]
                    for r in conn.execute(
                        "SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,)
                    )
                }
                assert tables >= contract_tables
                views = {
                    r["viewname"]
                    for r in conn.execute(
                        "SELECT viewname FROM pg_views WHERE schemaname = %s", (schema,)
                    )
                }
                assert views >= contract_views
                for view_name, expected_cols in contract["database"]["view_columns"].items():
                    actual_cols = [
                        r["column_name"]
                        for r in conn.execute(
                            """
                            SELECT column_name
                            FROM information_schema.columns
                            WHERE table_schema = %s AND table_name = %s
                            ORDER BY ordinal_position
                            """,
                            (schema, view_name),
                        )
                    ]
                    assert actual_cols == expected_cols, (
                        f"view {view_name} columns mismatch: {actual_cols} != {expected_cols}"
                    )
                in_public = conn.execute(
                    "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                ).fetchall()
                assert in_public == []

            # 2. SQLAlchemy asyncpg writes into the exact same schema via PGOPTIONS
            async with open_cli_session(plain_url) as session:
                user = User(name="Tilee Household")
                session.add(user)
                await session.flush()
                await seed_default_categories(session)
                acc = await create_account(
                    session,
                    user_id=user.id,
                    name="DKB Giro",
                    iban="DE89370400440532013000",
                    initial_balance=1000.0,
                )
                await add_transaction(
                    session,
                    user_id=user.id,
                    account_id=acc.id,
                    tx_date=date(2026, 3, 1),
                    amount=Decimal("4000.00"),
                    description="Gehalt March",
                    counterparty="ACME GmbH",
                )
                await add_transaction(
                    session,
                    user_id=user.id,
                    account_id=acc.id,
                    tx_date=date(2026, 3, 5),
                    amount=Decimal("-1200.00"),
                    description="Miete Wohnung",
                    counterparty="Landlord",
                )

            # 3. Verify stable dashboard views in target schema
            with db.connect_ro(plain_url) as ro:
                bal = ro.execute("SELECT * FROM account_balances").fetchone()
                assert bal is not None
                assert Decimal(str(bal["balance"])) == Decimal("3800.00")
                assert bal["transaction_count"] == 2

                enriched = ro.execute(
                    "SELECT category_name, amount FROM transactions_enriched ORDER BY transaction_date"
                ).fetchall()
                assert len(enriched) == 2
                assert enriched[0]["category_name"] == "Salary"
                assert enriched[1]["category_name"] == "Rent & Housing"

                cf = ro.execute("SELECT * FROM monthly_cashflow").fetchone()
                assert cf is not None
                assert Decimal(str(cf["total_income"])) == Decimal("4000.00")
                assert Decimal(str(cf["total_expense"])) == Decimal("1200.00")
                assert Decimal(str(cf["net_cashflow"])) == Decimal("2800.00")
                assert Decimal(str(cf["savings_rate_pct"])) == Decimal("70.00")
        finally:
            get_settings.cache_clear()
    finally:
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s",
                (dbname,),
            )
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(dbname)))
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))
