"""An update of the app finds a database that an older release has filled.

databases/0.3.1-*.sql are what SavingsTracker 0.3.1 left behind after Anna, a made-up person, had
used it: a bank linked, a category chosen by hand, the salary left out of the totals, one account
marked as personal, a KPI of her own. The two differ in how the database came to be. They were
written with `pg_dump --inserts`; the next release that changes the database needs its own.
"""

import uuid
from collections.abc import Callable
from pathlib import Path

import psycopg
import pytest
from people import Person
from playwright.sync_api import BrowserContext, expect
from psycopg.rows import dict_row
from running import new_database, savingstracker

DATABASES = Path(__file__).parent / "databases"
LINK_TO_DKB = "00000000-0000-4000-8000-00000000d4b0"  # its id in both

# What releases before 0.3.0 stored for these banks, and the address that the bank answers on.
MOVED_BANKS: dict[object, str] = {
    "https://hbci.postbank.de/hbci": "https://hbci.postbank.de/banking/hbci.do",
    "https://hbci-01.hypovereinsbank.de/hbci/": "https://hbci-01.hypovereinsbank.de/bank/hbci",
    "https://fints.deutsche-bank.de/fints": "https://fints.deutsche-bank.de/",
}

Rows = list[dict[str, object]]


@pytest.mark.parametrize(
    "way",
    [
        pytest.param("migrated", id="docker-compose.yml"),
        pytest.param("started", id="docker-compose.prod.yml"),
    ],
)
def test_an_update_from_0_3_1_keeps_everything(
    way: str, page_is_built: None, new_context: Callable[..., BrowserContext]
) -> None:
    """`migrated` stands for `savingstracker db migrate` before each start. When the app is only
    `started`, it adds by itself what its database lacks."""
    with new_database() as database:
        _restore(database, f"0.3.1-{way}.sql")
        before = _everything_in(database)
        for login in before["bank_connections"]:
            login["fints_url"] = MOVED_BANKS.get(login["fints_url"], login["fints_url"])

        with savingstracker(database, f"update-{way}.log", migrate=way == "migrated") as running:
            assert _lost(before, _everything_in(database)) == []

            page = new_context().new_page()
            anna = Person("Anna", "anna@example.com", page, running.address, running.outside)
            anna.sign_in()
            _sees_what_was_there(anna)
            _syncs_with_the_stored_login(anna)


def _restore(database: str, name: str) -> None:
    # A new id each time, because Redis remembers for an hour that a bank was synced.
    filled = (DATABASES / name).read_text().replace(LINK_TO_DKB, str(uuid.uuid4()))
    with psycopg.connect(database) as connection:
        connection.execute(filled.encode())
        for address in MOVED_BANKS:
            connection.execute(
                """INSERT INTO public.bank_connections
                       (id, user_id, bank_blz, bank_name, fints_url, login_name, adapter_type,
                        sync_status, is_active, created_at)
                   SELECT gen_random_uuid(), user_id, bank_blz, 'Moved bank', %s, login_name,
                          adapter_type, sync_status, false, created_at
                   FROM public.bank_connections WHERE bank_name = 'DKB'""",
                (address,),
            )


def _everything_in(database: str) -> dict[str, Rows]:
    """All rows of all tables and views."""
    with psycopg.connect(database, row_factory=dict_row) as connection:
        found = connection.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'"
        ).fetchall()
        return {
            row["table_name"]: connection.execute(f'SELECT * FROM "{row["table_name"]}"').fetchall()
            for row in found
        }


def _lost(before: dict[str, Rows], after: dict[str, Rows]) -> list[str]:
    """The rows that are gone or changed. New tables, rows and columns take nothing away."""
    return [
        f"{table}: {row}"
        for table, rows in before.items()
        for row in rows
        if not any(row.items() <= now.items() for now in after.get(table, []))
    ]


def _sees_what_was_there(anna: Person) -> None:
    page = anna.page
    anna.open("Overview")
    expect(page.get_by_text("Liquid capital").locator("..")).to_contain_text("€1.842,50")
    # The page is new, and it knows the bookings of the old release.
    expect(page.get_by_text("Cash €7.143 · Securities €0")).to_be_visible()

    anna.open("Transactions")
    expect(anna.booking("Kiosk am Park")).to_contain_text("Dining Out")
    expect(anna.booking("Gehalt")).to_contain_text("Excluded from totals")
    expect(anna.booking("REWE Markt")).to_have_count(2)

    anna.open("KPIs")
    expect(page.get_by_text("Left after rent")).to_be_visible()

    anna.open("Banking")
    expect(anna.account("DKB (1111)")).to_contain_text("€1.842,50")
    expect(anna.account("DKB (1111)")).to_contain_text("Household")
    expect(anna.account("DKB (2222)")).to_contain_text("€5.300,00")
    expect(anna.account("DKB (2222)")).to_contain_text("Personal")


def _syncs_with_the_stored_login(anna: Person) -> None:
    anna.pay_by_card("Buchladen", "19.90")
    anna.sync()
    anna.open("Banking")
    expect(anna.account("DKB (1111)")).to_contain_text("€1.822,60")
    anna.open("Transactions")
    expect(anna.booking("Buchladen")).to_have_count(1)
