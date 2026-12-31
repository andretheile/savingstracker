"""The files that people download from banks to import them, with made-up bookings."""

from collections.abc import Sequence
from dataclasses import dataclass

from outside import Booking, camt


@dataclass
class File:
    name: str
    content: bytes


def n26(bookings: list[Booking]) -> File:
    """A bank without an interface: English column names, a point in the amounts, no balance."""
    header = '"Booking Date","Value Date","Partner Name","Partner Iban",Type,"Payment Reference","Account Name","Amount (EUR)"'
    rows = [
        f'{b.day},{b.day},"{b.who}",{b.iban},Presentment,"{b.purpose}","Main Account",{b.amount}'
        for b in bookings
    ]
    return File("n26.csv", "\n".join([header, *rows]).encode())


def dkb(iban: str, bookings: list[Booking], still_open: Sequence[Booking] = ()) -> File:
    """The list from the website of DKB: it names its account and holds what is not yet booked."""

    def row(booking: Booking, status: str) -> str:
        day, amount = f"{booking.day:%d.%m.%y}", booking.amount.replace(".", ",")
        incoming = not amount.startswith("-")
        payer, payee = (booking.who, "Anna") if incoming else ("Anna", booking.who)
        cells = [day, day, status, payer, payee, booking.purpose]
        cells += ["Eingang" if incoming else "Ausgang", booking.iban, amount]
        return ";".join(f'"{cell}"' for cell in cells)

    header = (
        '"Buchungsdatum";"Wertstellung";"Status";"Zahlungspflichtige*r";"Zahlungsempfänger*in";'
        '"Verwendungszweck";"Umsatztyp";"IBAN";"Betrag (€)"'
    )
    rows = [row(b, "Gebucht") for b in bookings] + [row(b, "Vorgemerkt") for b in still_open]
    return File("dkb.csv", "\n".join([f'"Girokonto";"{iban}"', '""', header, *rows]).encode())


def bank_statement(iban: str, bookings: list[Booking], closing: str) -> File:
    """A CAMT.053 file, which says what was on the account at its end."""
    return File("statement.xml", camt(iban, bookings, closing))
