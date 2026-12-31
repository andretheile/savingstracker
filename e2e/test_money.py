"""What people do with their bookings, and the numbers that follow from it."""

from people import Person
from playwright.sync_api import expect


def test_a_booking_added_by_hand_counts(anna: Person) -> None:
    anna.link_bank()

    page = anna.page
    page.get_by_role("button", name="Add transaction").click()
    page.get_by_role("spinbutton").fill("12.50")
    page.get_by_placeholder("REWE, rent, salary…").fill("Flohmarkt")
    page.get_by_role("button", name="Save", exact=True).click()

    expect(anna.card("Expenses")).to_contain_text("€1.220,30")
    anna.open("Transactions")
    expect(anna.booking("Flohmarkt")).to_contain_text("€-12,5")


def test_a_category_chosen_by_hand_stays(anna: Person) -> None:
    anna.link_bank()

    anna.open("Transactions")
    anna.booking("Kiosk am Park").get_by_role("button", name="Set category").click()
    anna.page.get_by_role("option", name="Dining Out").click()
    expect(anna.booking("Kiosk am Park")).to_contain_text("Dining Out")

    anna.page.reload()
    expect(anna.page.get_by_role("main")).to_contain_text("Dining Out")
    anna.open("Transactions")
    expect(anna.booking("Kiosk am Park")).to_contain_text("Dining Out")


def test_a_booking_left_out_of_the_totals_no_longer_counts(anna: Person) -> None:
    anna.link_bank()

    anna.open("Transactions")
    anna.booking("Miete Wohnung 4").get_by_title("Exclude from totals").click()
    expect(anna.card("Expenses")).to_contain_text("€107,80")
    expect(anna.booking("Miete Wohnung 4")).to_contain_text("Excluded from totals")

    anna.booking("Miete Wohnung 4").get_by_title("Include in totals").click()
    expect(anna.card("Expenses")).to_contain_text("€1.207,80")


def test_an_account_can_be_left_out_of_the_household(anna: Person) -> None:
    anna.link_bank()

    savings = anna.page.get_by_role("heading", name="DKB (2222)").locator("..")
    savings.get_by_role("button", name="Exclude from household totals").click()
    expect(savings).to_contain_text("Personal")

    anna.open("Overview")
    expect(anna.page.get_by_text("Liquid capital").locator("..")).to_contain_text("€1.842,50")


def test_a_person_defines_a_number_of_their_own(anna: Person) -> None:
    anna.link_bank()

    page = anna.page
    anna.open("KPIs")
    page.get_by_placeholder("e.g. Leisure budget ratio").fill("Left after rent")
    formula = page.get_by_placeholder("pct(category_dining_out_total")
    formula.fill("total_income - ")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("Invalid", exact=True)).to_be_visible()

    formula.fill("total_income - category_rent_and_housing_total")
    page.get_by_role("button", name="Test", exact=True).click()
    expect(page.get_by_text("Valid", exact=True)).to_be_visible()
    page.get_by_role("button", name="Unit").click()
    page.get_by_role("option", name="€").click()
    page.get_by_role("button", name="Save", exact=True).click()

    metric = page.get_by_text("Left after rent").locator("..")
    expect(metric).to_contain_text("€2100.00")
