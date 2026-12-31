"""What people do with SavingsTracker, in the words they would use for it."""

from dataclasses import dataclass

from outside import PIN
from playwright.sync_api import Locator, Page, expect


@dataclass
class Person:
    name: str
    email: str
    page: Page
    outside: str

    def sign_in(self) -> None:
        self.page.goto("/")
        self.page.get_by_role("link", name="Continue with Google").click()
        self.page.get_by_label("Email").fill(self.email)
        self.page.get_by_label("Name").fill(self.name)
        self.page.get_by_role("button", name="Next").click()
        expect(self.page.get_by_role("heading", name="Balance sheet")).to_be_visible()

    def open(self, tab: str) -> None:
        self.page.get_by_role("navigation").get_by_role("button", name=tab, exact=True).click()

    # ── the bank ──

    def on_the_phone(self) -> Page:
        """The app of the bank, on this person's phone."""
        phone = self.page.context.new_page()
        phone.goto(f"{self.outside}/bank/{self.email}")
        return phone

    def approve_in_the_bank_app(self) -> None:
        phone = self.on_the_phone()
        phone.get_by_role("button", name="Approve login").click()
        expect(phone.get_by_text("Nothing to approve")).to_be_visible()
        phone.close()

    def pay_by_card(self, shop: str, amount: str) -> None:
        phone = self.on_the_phone()
        phone.get_by_label("Shop").fill(shop)
        phone.get_by_label("Amount").fill(amount)
        phone.get_by_role("button", name="Pay by card").click()
        phone.close()

    def give_bank_login(self, pin: str = PIN) -> None:
        self.open("Banking")
        self.page.get_by_role("button", name="Link account").click()
        self.page.get_by_placeholder("Online banking login").fill(self.email)
        self.page.locator("input[type=password]").fill(pin)
        self.page.get_by_role("button", name="Connect", exact=True).click()

    def link_bank(self) -> None:
        self.give_bank_login()
        expect(self.page.get_by_text("App approval required")).to_be_visible()
        self.approve_in_the_bank_app()
        self.page.get_by_role("button", name="Approved in app").click()
        expect(self.page.get_by_text("2 accounts imported.")).to_be_visible()
        # The dialog closes by itself.
        expect(self.page.get_by_role("heading", name="Connect bank")).to_be_hidden()

    # ── what the page shows ──

    def card(self, title: str) -> Locator:
        """One of the four numbers above every page."""
        return self.page.get_by_role("main").get_by_role("button", name=title)

    def booking(self, text: str) -> Locator:
        """The row of a booking on the page Transactions."""
        return self.page.get_by_role("row").filter(has_text=text)
