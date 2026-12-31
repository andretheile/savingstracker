"""Bank accounts: from the login to the numbers on the overview."""

from people import Person
from playwright.sync_api import expect


def test_a_linked_bank_fills_the_overview(anna: Person) -> None:
    anna.link_bank()

    page = anna.page
    expect(page.get_by_role("heading", name="DKB (1111)")).to_be_visible()
    expect(page.get_by_text("€1.842,50")).to_be_visible()
    expect(page.get_by_role("heading", name="DKB (2222)")).to_be_visible()
    expect(page.get_by_text("€5.300,00")).to_be_visible()

    # The 300 € that went from one account to the other are neither spent nor earned, and what was
    # paid last month does not count for this one.
    expect(anna.card("Net saved")).to_contain_text("€1.992,20")
    expect(anna.card("Net saved")).to_contain_text("Income €3.200,00 − Expense €1.207,80")
    expect(anna.card("Savings rate")).to_contain_text("62.3%")

    anna.open("Overview")
    expect(page.get_by_text("Liquid capital").locator("..")).to_contain_text("€7.142,50")

    anna.open("Transactions")
    expect(anna.booking("Gehalt")).to_contain_text("Salary")
    expect(anna.booking("Miete Wohnung 4")).to_contain_text("Rent & Housing")
    expect(anna.booking("Kiosk am Park")).to_contain_text("Uncategorized")
    expect(anna.booking("REWE Markt")).to_have_count(2)


def test_the_app_waits_for_an_approval_that_comes_late(anna: Person) -> None:
    anna.give_bank_login()
    anna.page.get_by_role("button", name="Approved in app").click()
    expect(anna.page.get_by_role("button", name="Waiting…")).to_be_visible()

    anna.approve_in_the_bank_app()
    expect(anna.page.get_by_text("2 accounts imported.")).to_be_visible()


def test_a_wrong_pin_is_reported_and_links_nothing(anna: Person) -> None:
    anna.give_bank_login(pin="11111")
    expect(anna.page.get_by_text("Connection failed")).to_be_visible()
    expect(anna.page.get_by_text("PIN wrong?")).to_be_visible()

    anna.page.reload()
    anna.open("Banking")
    expect(anna.page.get_by_text("No accounts linked")).to_be_visible()


def test_a_sync_brings_what_is_new_without_asking_for_the_pin(anna: Person) -> None:
    anna.link_bank()
    anna.pay_by_card("Buchladen", "19.90")

    page = anna.page
    page.get_by_role("button", name="Sync", exact=True).click()
    expect(page.get_by_role("heading", name="Approve bank login")).to_be_visible()
    anna.approve_in_the_bank_app()
    page.get_by_role("button", name="I approved it").click()
    expect(page.get_by_text("1 new transactions across 2 accounts")).to_be_visible()
    page.get_by_role("button", name="Close").click()

    expect(anna.card("Expenses")).to_contain_text("€1.227,70")
    expect(page.get_by_text("€1.822,60")).to_be_visible()
    anna.open("Transactions")
    expect(anna.booking("Buchladen")).to_have_count(1)
    expect(anna.booking("Kiosk am Park")).to_have_count(1)


def test_one_sync_covers_every_bank(anna: Person) -> None:
    anna.link_bank()
    anna.link_bank("ING")
    page = anna.page
    expect(anna.account("DKB (1111)")).to_be_visible()
    expect(anna.account("ING (1111)")).to_be_visible()

    page.get_by_role("button", name="Sync", exact=True).click()
    expect(page.get_by_text("DKB: Approve the login in the DKB app")).to_be_visible()
    expect(page.get_by_text("ING: Approve the login in the ING app")).to_be_visible()
    anna.approve_in_the_bank_app("DKB")
    anna.approve_in_the_bank_app("ING")
    page.get_by_role("button", name="I approved it").click()
    expect(page.get_by_text("DKB: Sync completed")).to_be_visible()
    expect(page.get_by_text("ING: Sync completed")).to_be_visible()


def test_an_unlinked_bank_leaves_its_accounts(anna: Person) -> None:
    anna.link_bank()
    page = anna.page
    page.once("dialog", lambda question: question.accept())
    page.get_by_role("button", name="Unlink").click()
    expect(page.get_by_text("Linked logins")).to_be_hidden()

    anna.load_again("Banking")
    expect(anna.account("DKB (1111)")).to_contain_text("€1.842,50")
    expect(page.get_by_text("Linked logins")).to_be_hidden()
    page.get_by_role("button", name="Sync", exact=True).click()
    expect(page.get_by_text("No bank is linked.")).to_be_visible()
