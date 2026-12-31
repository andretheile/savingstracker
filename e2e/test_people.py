"""Who gets in, and what they get to see."""

from collections.abc import Callable

from people import Person
from playwright.sync_api import expect


def test_a_person_signs_in_with_google_and_out_again(new_person: Callable[[str], Person]) -> None:
    anna = new_person("Anna")
    anna.sign_in()
    expect(anna.page.get_by_text(anna.email)).to_be_visible()

    anna.page.reload()
    expect(anna.page.get_by_text(anna.email)).to_be_visible()

    anna.page.get_by_role("button", name="Log out").click()
    anna.page.reload()
    expect(anna.page.get_by_role("link", name="Continue with Google")).to_be_visible()


def test_nobody_sees_the_money_of_another_household(
    anna: Person, new_person: Callable[[str], Person]
) -> None:
    anna.link_bank()

    ben = new_person("Ben")
    ben.sign_in()
    expect(ben.page.get_by_text("No household accounts yet.")).to_be_visible()
    ben.open("Transactions")
    expect(ben.page.get_by_text("No transactions imported yet.")).to_be_visible()


def test_an_invited_partner_shares_the_household(
    anna: Person, new_person: Callable[[str], Person]
) -> None:
    anna.link_bank()
    ben = new_person("Ben")

    anna.page.get_by_role("button", name="Settings").click()
    anna.page.get_by_placeholder("partner@gmail.com").fill(ben.email)
    anna.page.get_by_role("button", name="Invite").click()
    expect(anna.page.get_by_role("listitem").filter(has_text=ben.email)).to_contain_text("pending")

    ben.sign_in()
    ben.open("Banking")
    expect(ben.page.get_by_role("heading", name="DKB (1111)")).to_be_visible()
