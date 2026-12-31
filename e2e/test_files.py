"""Bookings that come in by file: from banks without an interface, and from times before the link."""

from datetime import timedelta

from files import File, bank_statement, dkb, n26
from outside import Booking, today
from people import Person
from playwright.sync_api import expect

TODAY = today()
YESTERDAY = TODAY - timedelta(days=1)

# On the current account of each made-up person with a bank, see outside.py.
RENT = Booking(TODAY, "-1100.00", "Hausverwaltung Muster", "Miete Wohnung 4")
# From before the time that the bank's interface tells about.
ZOO = Booking(TODAY - timedelta(days=200), "-40.00", "Zoo", "Eintritt")


def test_a_bank_without_an_interface_comes_in_by_file(anna: Person) -> None:
    coffee = Booking(TODAY, "-3.50", "Café Ecke", "Kaffee")
    file = n26([coffee, coffee, Booking(TODAY, "850.00", "Ben Beispiel", "Anteil Urlaub")])

    result = anna.import_file(file, new_account="N26")
    expect(result).to_contain_text("3 new bookings in N26")
    expect(result).to_contain_text("CSV (N26)")
    expect(result).to_contain_text("The file has no account balance")
    anna.close_import()

    expect(anna.account("N26")).to_contain_text("€843,00")
    # The file has no balance, so she tells the app what is on the account today.
    anna.set_balance("N26", "1.234,56")
    expect(anna.account("N26")).to_contain_text("€1.234,56")

    anna.open("Transactions")
    expect(anna.booking("Café Ecke")).to_have_count(2)
    expect(anna.card("Net saved")).to_contain_text("Income €850,00 − Expense €7,00")


def test_the_same_file_again_adds_nothing(anna: Person) -> None:
    coffee = Booking(TODAY, "-3.50", "Café Ecke", "Kaffee")
    anna.import_file(n26([coffee, coffee]), new_account="N26")
    anna.close_import()

    # A later file holds the old bookings once more.
    book = Booking(TODAY, "-12.00", "Buchladen", "Krimi")
    result = anna.import_file(n26([coffee, coffee, book]), account="N26")
    expect(result).to_contain_text("1 new booking in N26")
    expect(result).to_contain_text("2 already imported")
    anna.close_import()

    expect(anna.account("N26")).to_contain_text("€-19,00")
    anna.open("Transactions")
    expect(anna.booking("Café Ecke")).to_have_count(2)
    expect(anna.booking("Buchladen")).to_have_count(1)


def test_a_statement_finds_its_account_by_the_iban(anna: Person) -> None:
    anna.link_bank()
    iban = anna.iban("DKB (1111)")

    # Of the two bookings, the bank's interface has brought the rent already.
    flowers = Booking(TODAY, "-15.00", "Blumen Hof", "Strauß")
    result = anna.import_file(bank_statement(iban, [RENT, flowers], closing="1827.50"))
    expect(result).to_contain_text("1 new booking in DKB (1111)")
    expect(result).to_contain_text("1 already imported")
    anna.close_import()

    expect(anna.account("DKB (1111)")).to_contain_text("€1.827,50")
    expect(anna.card("Expenses")).to_contain_text("€1.222,80")
    anna.open("Transactions")
    expect(anna.booking("Miete Wohnung 4")).to_have_count(1)


def test_a_personal_account_does_not_count_for_the_household(anna: Person) -> None:
    anna.link_bank()
    game = Booking(TODAY, "-59.99", "Spieleladen", "Brettspiel")
    anna.import_file(n26([game]), new_account="Taschengeld", personal=True)
    anna.close_import()

    anna.load_again("Banking")
    expect(anna.account("Taschengeld")).to_contain_text("Personal")
    expect(anna.account("Taschengeld")).to_contain_text("€-59,99")
    expect(anna.card("Expenses")).to_contain_text("€1.207,80")


def test_what_is_not_booked_yet_stays_out(anna: Person) -> None:
    file = dkb(
        "DE02120300009999999999",
        [Booking(YESTERDAY, "-1023.45", "Möbelhaus", "Sofa")],
        still_open=[Booking(TODAY, "-80.00", "Tankstelle", "Benzin")],
    )
    result = anna.import_file(file, new_account="Giro")
    expect(result).to_contain_text("1 new booking in Giro")
    expect(result).to_contain_text("1 skipped")
    anna.close_import()

    expect(anna.account("Giro")).to_contain_text("DE02120300009999999999")
    expect(anna.account("Giro")).to_contain_text("€-1.023,45")


def test_a_file_that_is_no_statement_is_refused(anna: Person) -> None:
    anna.import_file(File("holiday.csv", b"Berg;Hoehe\nZugspitze;2962"), new_account="N26")
    expect(anna.page.get_by_text("No header row with a date and an amount column")).to_be_visible()

    anna.page.get_by_role("button", name="Cancel").click()
    expect(anna.page.get_by_text("No accounts linked")).to_be_visible()


def test_an_older_statement_leaves_the_balance_of_today(anna: Person) -> None:
    anna.link_bank()
    iban = anna.iban("DKB (1111)")

    old = bank_statement(iban, [ZOO], closing="77.00")
    expect(anna.import_file(old)).to_contain_text("1 new booking in DKB (1111)")
    anna.close_import()

    anna.load_again("Banking")
    expect(anna.account("DKB (1111)")).to_contain_text("€1.842,50")


def test_a_file_does_not_double_what_the_bank_has_sent(anna: Person) -> None:
    anna.link_bank()
    iban = anna.iban("DKB (1111)")

    result = anna.import_file(dkb(iban, [ZOO, RENT]))
    expect(result).to_contain_text("1 new booking in DKB (1111)")
    expect(result).to_contain_text("1 already imported")
    anna.close_import()

    anna.load_again("Banking")
    expect(anna.account("DKB (1111)")).to_contain_text("€1.842,50")
    expect(anna.card("Expenses")).to_contain_text("€1.207,80")
    anna.open("Transactions")
    expect(anna.booking("Miete Wohnung 4")).to_have_count(1)


def test_the_bank_does_not_double_what_a_file_has_brought(anna: Person) -> None:
    file = dkb(anna.iban_at_the_bank(), [ZOO, RENT])
    anna.import_file(file, new_account="Giro")
    anna.close_import()

    anna.link_bank()
    expect(anna.account("Giro")).to_contain_text("€1.842,50")
    expect(anna.card("Expenses")).to_contain_text("€1.207,80")
    anna.open("Transactions")
    expect(anna.booking("Miete Wohnung 4")).to_have_count(1)
    expect(anna.booking("REWE Markt")).to_have_count(2)
