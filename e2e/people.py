"""What people do with SavingsTracker, in the words they would use for it."""

from dataclasses import dataclass

from files import File
from outside import PIN
from playwright.sync_api import Locator, Page, expect


@dataclass
class Person:
    name: str
    email: str
    page: Page
    app: str  # the address of SavingsTracker
    outside: str  # the address of the bank

    def sign_in(self) -> None:
        self.page.goto(self.app)
        self.page.get_by_role("link", name="Continue with Google").click()
        self.page.get_by_label("Email").fill(self.email)
        self.page.get_by_label("Name").fill(self.name)
        self.page.get_by_role("button", name="Next").click()
        expect(self.page.get_by_role("heading", name="Balance sheet")).to_be_visible()

    def open(self, tab: str) -> None:
        self.page.get_by_role("navigation").get_by_role("button", name=tab, exact=True).click()

    def load_again(self, tab: str) -> None:
        """Before a test says that something is as it was: the page can still show an old number."""
        self.page.reload()
        self.open(tab)

    # ── the bank ──

    def bank_login(self, bank: str) -> str:
        return self.email if bank == "DKB" else f"{bank.lower()}.{self.email}"

    def on_the_phone(self, bank: str = "DKB") -> Page:
        """The app of the bank, on this person's phone."""
        phone = self.page.context.new_page()
        phone.goto(f"{self.outside}/bank/{self.bank_login(bank)}")
        return phone

    def approve_in_the_bank_app(self, bank: str = "DKB") -> None:
        phone = self.on_the_phone(bank)
        phone.get_by_role("button", name="Approve login").click()
        expect(phone.get_by_text("Nothing to approve")).to_be_visible()
        phone.close()

    def pay_by_card(self, shop: str, amount: str) -> None:
        phone = self.on_the_phone()
        phone.get_by_label("Shop").fill(shop)
        phone.get_by_label("Amount").fill(amount)
        phone.get_by_role("button", name="Pay by card").click()
        phone.close()

    def give_bank_login(self, bank: str = "DKB", pin: str = PIN) -> None:
        self.open("Banking")
        self.page.get_by_role("button", name="Link account").click()
        dialog = self.page.get_by_role("heading", name="Connect bank").locator("../..")
        dialog.get_by_role("combobox").select_option(bank)
        self.page.get_by_placeholder("Online banking login").fill(self.bank_login(bank))
        self.page.locator("input[type=password]").fill(pin)
        self.page.get_by_role("button", name="Connect", exact=True).click()

    def sync(self) -> None:
        self.page.get_by_role("button", name="Sync", exact=True).click()
        expect(self.page.get_by_role("heading", name="Approve bank login")).to_be_visible()
        self.approve_in_the_bank_app()
        self.page.get_by_role("button", name="I approved it").click()
        expect(self.page.get_by_text("new transactions across")).to_be_visible()
        self.page.get_by_role("button", name="Close").click()

    def link_bank(self, bank: str = "DKB") -> None:
        self.give_bank_login(bank)
        expect(self.page.get_by_text("App approval required")).to_be_visible()
        self.approve_in_the_bank_app(bank)
        self.page.get_by_role("button", name="Approved in app").click()
        expect(self.page.get_by_text("2 accounts imported.")).to_be_visible()
        # The dialog closes by itself.
        expect(self.page.get_by_role("heading", name="Connect bank")).to_be_hidden()

    # ── files and balances ──

    def iban(self, account: str) -> str:
        return self.account(account).locator("code").inner_text()

    def iban_at_the_bank(self) -> str:
        phone = self.on_the_phone()
        iban = phone.locator("code").inner_text()
        phone.close()
        return iban

    def import_file(
        self, file: File, account: str = "", new_account: str = "", personal: bool = False
    ) -> Locator:
        """Without an account, the file has to say itself which one it is about. Returns the
        dialog, which then shows what has come in."""
        self.open("Banking")
        self.page.get_by_role("button", name="Import file").click()
        dialog = self.page.get_by_role("heading", name="Import bank statement").locator("../..")
        dialog.locator("input[type=file]").set_input_files(
            {"name": file.name, "mimeType": "application/octet-stream", "buffer": file.content}
        )
        if account:
            option = dialog.get_by_role("option").filter(has_text=account)
            dialog.get_by_role("combobox").select_option(option.get_attribute("value"))
        if new_account:
            dialog.get_by_role("combobox").select_option("New account…")
            dialog.get_by_placeholder("e.g. N26, Amex, PayPal").fill(new_account)
            dialog.get_by_label("Personal account").set_checked(personal)
        dialog.get_by_role("button", name="Import", exact=True).click()
        return dialog

    def close_import(self) -> None:
        self.page.get_by_role("button", name="Done").click()

    def set_balance(self, account: str, amount: str) -> None:
        self.page.once("dialog", lambda question: question.accept(amount))
        self.account(account).get_by_role("button", name="Set balance").click()

    # ── what the page shows ──

    def card(self, title: str) -> Locator:
        """One of the four numbers above every page."""
        return self.page.get_by_role("main").get_by_role("button", name=title)

    def account(self, name: str) -> Locator:
        """An account on the page Banking."""
        return self.page.get_by_role("heading", name=name, exact=True).locator("..")

    def booking(self, text: str) -> Locator:
        """The row of a booking on the page Transactions."""
        return self.page.get_by_role("row").filter(has_text=text)
