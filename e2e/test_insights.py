"""What the overview says about months: budgets, payments that come again, and the net worth."""

from datetime import date, timedelta

from files import n26
from outside import Booking, today
from people import Person
from playwright.sync_api import Locator, expect

TODAY = today()


def _panel(anna: Person, title: str) -> Locator:
    return anna.page.get_by_text(title, exact=True).locator("../..")


def _middle_of(months_ago: int) -> date:
    month = TODAY.year * 12 + TODAY.month - 1 - months_ago
    return date(month // 12, month % 12 + 1, 15)


def _end_of(months_ago: int) -> str:
    """The last day of a month, as the page writes it."""
    last = _middle_of(months_ago - 1).replace(day=1) - timedelta(days=1)
    return f"{last.day}.{last.month}.{last.year}"


def _set_budget(anna: Person, category: str, limit: str) -> None:
    budgets = _panel(anna, "Budgets this month")
    choice = budgets.get_by_role("option").filter(has_text=category)
    budgets.get_by_role("combobox").select_option(choice.get_attribute("value"))
    budgets.get_by_placeholder("€ / month").fill(limit)
    budgets.get_by_role("button", name="Set / change").click()


def test_a_budget_says_when_it_runs_out(anna: Person) -> None:
    anna.link_bank()
    anna.open("Overview")
    budgets = _panel(anna, "Budgets this month")

    # She has spent 84.30 € on groceries this month, and 61.20 € last month, which does not count.
    _set_budget(anna, "Groceries", "200")
    expect(budgets).to_contain_text("€84 / €200")
    expect(budgets).to_contain_text("On track · 42% · €116 left")

    _set_budget(anna, "Groceries", "100,00")
    expect(budgets).to_contain_text("80% used · 84% · €16 left")

    anna.pay_by_card("REWE Markt", "25.70")
    anna.sync()
    expect(budgets).to_contain_text("€110 / €100")
    expect(budgets).to_contain_text("Over budget · 110% · €10 over")

    budgets.get_by_title("Remove Groceries budget").click()
    expect(budgets).to_contain_text("No budgets yet")
    anna.load_again("Overview")
    expect(budgets).to_contain_text("No budgets yet")


def test_a_budget_needs_a_category_and_an_amount(anna: Person) -> None:
    anna.link_bank()
    anna.open("Overview")
    _set_budget(anna, "Groceries", "nothing")
    budgets = _panel(anna, "Budgets this month")
    expect(budgets).to_contain_text("Pick a category and a monthly limit above 0.")
    expect(budgets.get_by_role("option").filter(has_text="Salary")).to_have_count(0)


def test_payments_that_come_again_are_found(anna: Person) -> None:
    def monthly(who: str, amounts: list[str]) -> list[Booking]:
        """The last of the amounts was paid three days ago."""
        days = [TODAY - timedelta(days=3 + 30 * ago) for ago in reversed(range(len(amounts)))]
        return [Booking(day, a, who, "Abo") for day, a in zip(days, amounts, strict=True)]

    file = n26(
        [
            *monthly("Spotify", ["-9.99", "-9.99", "-9.99", "-9.99", "-9.99", "-12.99"]),
            *monthly("Fitness Halle", ["-30.00", "-30.00", "-30.00"]),
            Booking(TODAY - timedelta(days=50), "-240.00", "Möbelhaus", "Regal"),
            Booking(TODAY - timedelta(days=20), "-18.00", "Möbelhaus", "Kissen"),
        ]
    )
    anna.import_file(file, new_account="N26")
    anna.close_import()

    anna.open("Overview")
    payments = _panel(anna, "Recurring payments")
    expect(payments).to_contain_text("About €42,99 a month across 2 payments.")
    spotify = payments.get_by_role("listitem").filter(has_text="Spotify")
    expect(spotify).to_contain_text("Price up")
    expect(spotify).to_contain_text("€12,99€9,99")
    gym = payments.get_by_role("listitem").filter(has_text="Fitness Halle")
    expect(gym).to_contain_text("New")
    due = TODAY + timedelta(days=27)
    expect(gym).to_contain_text(f"monthly · Uncategorized · next ~{due.day}.{due.month}.{due.year}")


def test_the_net_worth_goes_back_to_the_first_booking(anna: Person) -> None:
    file = n26(
        [
            Booking(_middle_of(3), "1000.00", "Oma", "Geschenk"),
            Booking(_middle_of(2), "-200.00", "Möbelhaus", "Regal"),
            Booking(_middle_of(1), "50.00", "Flohmarkt", "Lampe"),
        ]
    )
    anna.import_file(file, new_account="N26")
    anna.close_import()
    expect(anna.account("N26")).to_contain_text("€850,00")
    # 150 € were there before the first booking.
    anna.set_balance("N26", "1000")
    expect(anna.account("N26")).to_contain_text("€1.000,00")

    anna.open("Overview")
    worth = _panel(anna, "Net worth")
    expect(worth).to_contain_text("Cash €1.000 · Securities €0")
    expect(worth).to_contain_text("−€150 since")

    chart = worth.get_by_role("img", name="Net worth over time")
    chart.hover(position={"x": 5, "y": 50})
    expect(worth).to_contain_text(f"{_end_of(3)}Total €1.150,00")

    worth.get_by_role("button", name="Table").click()
    expect(worth.get_by_role("row")).to_have_count(5)
    for months_ago, total in ((3, "€1.150,00"), (2, "€950,00"), (1, "€1.000,00")):
        expect(worth.get_by_role("row").filter(has_text=_end_of(months_ago))).to_contain_text(total)
