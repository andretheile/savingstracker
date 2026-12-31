"""Import bank statements from files: CAMT.052/053 XML (also zipped) and bank CSV exports.

CSV columns are recognised by their header names (German and English), so exports from N26,
DKB, ING, comdirect, Revolut, PayPal, American Express and most other banks work without a
preset. CAMT files go through the same parser as FinTS sync, so a booking imported from a
file and later synced from the bank is recognised as the same booking.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from xml.etree import ElementTree

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from savingstracker.accounts.models import Account
from savingstracker.accounts.service import create_account, find_account_by_iban
from savingstracker.banking.adapters.base import RawTransaction
from savingstracker.classification.service import (
    normalize_iban,
    reclassify_user_transactions,
    seed_default_categories,
)
from savingstracker.transactions.models import Transaction
from savingstracker.transactions.service import add_bookings

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_ZIP_MEMBERS = 200
HEADER_SCAN_LINES = 40
ANY_IBAN_RE = re.compile(r"\b[A-Z]{2}[0-9]{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")


class ImportFileError(ValueError):
    """The file could not be read as a bank statement."""


@dataclass
class ParsedStatement:
    format: str  # camt | csv
    source: str  # what was recognised, e.g. "CAMT.053", "CSV (N26)"
    transactions: list[RawTransaction]
    account_iban: str | None = None
    currency: str = "EUR"
    closing_balance: Decimal | None = None
    closing_date: date | None = None  # the day of the closing balance
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def first_date(self) -> date | None:
        return min((t.transaction_date for t in self.transactions), default=None)

    @property
    def last_date(self) -> date | None:
        return max((t.transaction_date for t in self.transactions), default=None)


# ── Value parsing ──────────────────────────────────────────────────────────


def parse_amount(raw: Any) -> Decimal | None:
    """Parse German and English money strings: '1.234,56', '-1,234.56', '−12,00 €', '12.5'."""
    if raw is None:
        return None
    text = str(raw).strip().replace("−", "-").replace("\xa0", "").replace(" ", "")
    negative = text.startswith("-") or text.endswith("-") or (text.startswith("(") and text.endswith(")"))
    text = re.sub(r"[^0-9,.]", "", text)
    if not text or not re.search(r"\d", text):
        return None
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".") if text.count(",") == 1 else text.replace(",", "")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return -value if negative else value


_DATE_FORMATS = ("%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y")


def parse_date(raw: Any) -> date | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}", text):
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    head = text.split()[0]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(head, fmt).date()
        except ValueError:
            continue
    return None


# ── CAMT ───────────────────────────────────────────────────────────────────


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _camt_meta(xml: bytes) -> tuple[str | None, str, Decimal | None, date | None]:
    """(account IBAN, currency, closing balance, its day) from one CAMT document."""
    root = ElementTree.fromstring(xml)
    for el in root.iter():
        el.tag = _strip_ns(el.tag)
    stmts = [el for el in root.iter() if el.tag in ("Stmt", "Rpt", "Ntfctn")]
    ibans = {(s.findtext("Acct/Id/IBAN") or "").strip() for s in stmts} - {""}
    iban = ibans.pop() if len(ibans) == 1 else None
    currency = (stmts[0].findtext("Acct/Ccy") if stmts else None) or "EUR"
    closing: Decimal | None = None
    closing_day: date | None = None
    if len(stmts) >= 1:
        last = stmts[-1]
        for bal in last.findall("Bal"):
            code = bal.findtext("Tp/CdOrPrtry/Cd") or ""
            if code in ("CLBD", "ITBD") and bal.findtext("Amt"):
                amount = Decimal(bal.findtext("Amt") or "0")
                if (bal.findtext("CdtDbtInd") or "CRDT") == "DBIT":
                    amount = -amount
                closing = amount
                closing_day = parse_date(bal.findtext("Dt/Dt") or bal.findtext("Dt/DtTm"))
                if code == "CLBD":
                    break
    return iban, currency, closing, closing_day


def _guard_xml(xml: bytes) -> None:
    head = xml[:4096].lower()
    if b"<!doctype" in head or b"<!entity" in xml.lower():
        raise ImportFileError("XML files with a DOCTYPE or entities are not accepted.")


def parse_camt(documents: list[bytes]) -> ParsedStatement:
    from savingstracker.banking.adapters.fints_adapter import FinTSAdapter

    adapter = FinTSAdapter()
    txs: list[RawTransaction] = []
    ibans: set[str] = set()
    currency = "EUR"
    closing: Decimal | None = None
    closing_day: date | None = None
    kinds: set[str] = set()
    for xml in documents:
        _guard_xml(xml)
        try:
            iban, currency, closing_doc, closing_day = _camt_meta(xml)
        except ElementTree.ParseError as exc:
            raise ImportFileError(f"Not a readable CAMT XML file: {exc}") from exc
        kinds.add("CAMT.052" if b"camt.052" in xml[:2048] else "CAMT.054" if b"camt.054" in xml[:2048] else "CAMT.053")
        if iban:
            ibans.add(normalize_iban(iban))
        if closing_doc is not None:
            closing = closing_doc
        for record in adapter._parse_camt_bytes(xml):
            raw = adapter._parse_transaction(record, date.today())
            if raw is not None and raw.amount != 0:
                txs.append(raw)
    warnings = []
    if len(ibans) > 1:
        warnings.append("The files cover several accounts; import them one account at a time.")
    parsed = ParsedStatement(
        format="camt",
        source="/".join(sorted(kinds)) or "CAMT",
        transactions=txs,
        account_iban=ibans.pop() if len(ibans) == 1 else None,
        currency=currency,
        closing_balance=closing if len(documents) == 1 else None,
        closing_date=closing_day,
        warnings=warnings,
    )
    if len(documents) > 1 and closing is not None:
        parsed.warnings.append("Several statements: the account balance was not updated from the file.")
    return parsed


# ── CSV ────────────────────────────────────────────────────────────────────


def _norm_header(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("﻿", "").strip().strip('"').lower())


# Column aliases in priority order.
DATE_COLS = (
    "booking date", "buchungsdatum", "buchungstag", "buchung", "completed date", "date",
    "datum", "transaction date", "started date", "belegdatum", "umsatzdatum",
)
VALUE_DATE_COLS = ("value date", "wertstellung", "wertstellungsdatum", "valuta", "valutadatum")
AMOUNT_COLS = (
    "amount (eur)", "betrag (€)", "betrag (eur)", "betrag in eur", "umsatz in eur", "netto",
    "betrag", "amount", "brutto", "umsatz", "value",
)
CURRENCY_COLS = ("currency", "währung", "waehrung")
PAYEE_COLS = ("zahlungsempfänger*in", "zahlungsempfänger", "empfänger", "payee")
PAYER_COLS = ("zahlungspflichtige*r", "zahlungspflichtiger", "auftraggeber")
PARTY_COLS = (
    "partner name", "auftraggeber/empfänger", "auftraggeber / begünstigter",
    "beguenstigter/zahlungspflichtiger", "begünstigter/zahlungspflichtiger", "name",
    "counterparty", "merchant",
)
PURPOSE_COLS = (
    "verwendungszweck", "payment reference", "description", "beschreibung", "betreff",
    "buchungstext", "details", "reference", "erläuterung", "artikelbezeichnung", "hinweis",
)
TYPE_COLS = ("umsatztyp", "transaction type", "type", "typ", "buchungstext")
IBAN_COLS = ("partner iban", "iban", "kontonummer/iban", "account number", "iban zahlungsbeteiligter")
ID_COLS = ("transaktionscode", "transaction id", "transaktions-id", "referenz", "reference id", "id")
STATUS_COLS = ("status", "state")
FEE_COLS = ("fee", "gebühr", "gebuehr")
CARD_STATEMENT_MARKERS = ("karteninhaber", "card member", "kartenmitglied")
SKIP_STATUSES = {
    "pending", "vorgemerkt", "ausstehend", "reverted", "declined", "failed", "storniert",
    "abgelehnt", "canceled", "cancelled", "offen",
}

_KNOWN_SOURCES = (
    ("N26", ("partner name", "amount (eur)")),
    ("N26", ("payee", "amount (eur)")),
    ("DKB", ("zahlungspflichtige*r", "zahlungsempfänger*in")),
    ("ING", ("auftraggeber/empfänger", "buchungstext")),
    ("Revolut", ("started date", "completed date")),
    ("PayPal", ("transaktionscode", "brutto")),
    ("American Express", ("karteninhaber",)),
    ("comdirect", ("buchungstag", "umsatz in eur")),
)


def _pick(headers: list[str], aliases: tuple[str, ...]) -> int | None:
    for alias in aliases:
        if alias in headers:
            return headers.index(alias)
    return None


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


def _find_header(lines: list[str]) -> tuple[int, str, list[str]] | None:
    for idx, line in enumerate(lines[:HEADER_SCAN_LINES]):
        for delim in (";", ",", "\t", "|"):
            if delim not in line:
                continue
            cells = [_norm_header(c) for c in next(csv.reader([line], delimiter=delim))]
            if _pick(cells, DATE_COLS) is not None and _pick(cells, AMOUNT_COLS) is not None:
                return idx, delim, cells
    return None


def parse_csv(data: bytes, *, invert_sign: bool | None = None) -> ParsedStatement:
    text = _decode(data)
    lines = text.splitlines()
    found = _find_header(lines)
    if found is None:
        raise ImportFileError(
            "No header row with a date and an amount column was found. Export the statement "
            "as CSV (or CAMT) from your bank and try again."
        )
    header_idx, delim, headers = found
    preamble = "\n".join(lines[:header_idx])
    preamble_ibans = {normalize_iban(m.group(0)) for m in ANY_IBAN_RE.finditer(preamble.upper())}

    col = {
        "date": _pick(headers, DATE_COLS),
        "value_date": _pick(headers, VALUE_DATE_COLS),
        "amount": _pick(headers, AMOUNT_COLS),
        "currency": _pick(headers, CURRENCY_COLS),
        "payee": _pick(headers, PAYEE_COLS),
        "payer": _pick(headers, PAYER_COLS),
        "party": _pick(headers, PARTY_COLS),
        "purpose": _pick(headers, PURPOSE_COLS),
        "type": _pick(headers, TYPE_COLS),
        "iban": _pick(headers, IBAN_COLS),
        "id": _pick(headers, ID_COLS),
        "status": _pick(headers, STATUS_COLS),
        "fee": _pick(headers, FEE_COLS),
    }
    if col["date"] == col["value_date"]:
        col["value_date"] = None
    if col["purpose"] == col["type"]:
        col["type"] = None
    net_amount = headers[col["amount"]] == "netto"  # PayPal: net already includes the fee
    source = next(
        (name for name, marks in _KNOWN_SOURCES if all(m in headers for m in marks)), "CSV"
    )
    card_statement = any(m in headers for m in CARD_STATEMENT_MARKERS)
    invert = card_statement if invert_sign is None else invert_sign

    reader = csv.reader(io.StringIO("\n".join(lines[header_idx + 1 :])), delimiter=delim)
    rows: list[dict[str, Any]] = []
    skipped = 0
    funding_rows = 0
    currencies: Counter[str] = Counter()
    for cells in reader:
        if not any(c.strip() for c in cells):
            continue

        def cell(key: str, cells: list[str] = cells) -> str:
            i = col[key]
            return cells[i].strip() if i is not None and i < len(cells) else ""

        day = parse_date(cell("date"))
        amount = parse_amount(cell("amount"))
        if day is None or amount is None:
            skipped += 1
            continue
        if cell("status").lower() in SKIP_STATUSES:
            skipped += 1
            continue
        fee = parse_amount(cell("fee")) if col["fee"] is not None and not net_amount else None
        if fee:
            amount -= abs(fee)
        if invert:
            amount = -amount
        if amount == 0:
            skipped += 1
            continue
        currency = cell("currency").upper()[:3]
        if currency:
            currencies[currency] += 1
        if amount < 0:
            party = cell("payee") or cell("party") or cell("payer")
        else:
            party = cell("payer") or cell("party") or cell("payee")
        if source == "PayPal" and not party:
            # Bank top-ups, currency conversions and holds have no counterparty name.
            funding_rows += 1
            skipped += 1
            continue
        purpose = cell("purpose") or cell("type") or party
        iban = normalize_iban(cell("iban")) if ANY_IBAN_RE.search(cell("iban").upper()) else ""
        rows.append(
            {
                "date": day,
                "value_date": parse_date(cell("value_date")),
                "amount": amount,
                "currency": currency,
                "party": party,
                "purpose": purpose,
                "reference": " ".join(x for x in (cell("type"), f"IBAN {iban}" if iban else "") if x),
                "id": cell("id"),
            }
        )

    main_currency = currencies.most_common(1)[0][0] if currencies else "EUR"
    warnings: list[str] = []
    foreign = [r for r in rows if r["currency"] and r["currency"] != main_currency]
    if foreign:
        warnings.append(
            f"Skipped {len(foreign)} rows in other currencies than {main_currency}."
        )
        skipped += len(foreign)
        rows = [r for r in rows if not r["currency"] or r["currency"] == main_currency]
    if funding_rows:
        warnings.append(
            f"Skipped {funding_rows} PayPal top-up / currency-conversion rows without a "
            "counterparty; only purchases and payments were imported."
        )
    if invert and invert_sign is None:
        warnings.append("Card statement detected: charges were booked as expenses (sign inverted).")

    # Stable ids so identical bookings on the same day stay separate and re-imports dedupe.
    seen: Counter[tuple[Any, ...]] = Counter()
    txs: list[RawTransaction] = []
    for r in rows:
        if r["id"]:
            ext = f"csv:{r['id']}"
        else:
            sig = (r["date"].isoformat(), str(r["amount"]), r["party"], r["purpose"])
            seen[sig] += 1
            ext = "csv:" + "|".join(sig) + f"|{seen[sig]}"
        txs.append(
            RawTransaction(
                transaction_date=r["date"],
                value_date=r["value_date"],
                amount=r["amount"],
                description=r["purpose"][:2000],
                counterparty=r["party"][:500],
                reference=r["reference"][:500],
                external_id=ext[:500],
            )
        )
    return ParsedStatement(
        format="csv",
        source=f"CSV ({source})" if source != "CSV" else "CSV",
        transactions=txs,
        account_iban=preamble_ibans.pop() if len(preamble_ibans) == 1 else None,
        currency=main_currency,
        skipped=skipped,
        warnings=warnings,
    )


# ── Entry point ────────────────────────────────────────────────────────────


def parse_statement(
    data: bytes, filename: str = "", *, invert_sign: bool | None = None
) -> ParsedStatement:
    """Detect the file type (zip of CAMT, CAMT XML, CSV) and parse it."""
    if not data:
        raise ImportFileError("The file is empty.")
    if len(data) > MAX_FILE_BYTES:
        raise ImportFileError("The file is larger than 20 MB.")
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                members = [m for m in zf.infolist() if m.filename.lower().endswith(".xml")]
                if not members:
                    raise ImportFileError("The zip file contains no CAMT .xml statements.")
                if len(members) > MAX_ZIP_MEMBERS:
                    raise ImportFileError("The zip file contains too many statements.")
                if sum(m.file_size for m in members) > MAX_FILE_BYTES * 5:
                    raise ImportFileError("The zip file is too large when unpacked.")
                docs = [zf.read(m) for m in sorted(members, key=lambda m: m.filename)]
        except zipfile.BadZipFile as exc:
            raise ImportFileError("The zip file is damaged.") from exc
        return parse_camt(docs)
    head = data[:1024].lstrip(b"\xef\xbb\xbf \r\n\t")
    if head.startswith(b"<") or filename.lower().endswith(".xml"):
        return parse_camt([data])
    return parse_csv(data, invert_sign=invert_sign)


@dataclass
class ImportResult:
    account_id: uuid.UUID
    account_name: str
    account_created: bool
    source: str
    rows: int
    new_transactions: int
    duplicates: int
    skipped: int
    first_date: date | None
    last_date: date | None
    balance_updated: bool
    classified: int = 0
    kpis_updated: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account_id": str(self.account_id),
            "account_name": self.account_name,
            "account_created": self.account_created,
            "source": self.source,
            "rows": self.rows,
            "new_transactions": self.new_transactions,
            "duplicates": self.duplicates,
            "skipped": self.skipped,
            "first_date": self.first_date.isoformat() if self.first_date else None,
            "last_date": self.last_date.isoformat() if self.last_date else None,
            "balance_updated": self.balance_updated,
            "classified": self.classified,
            "kpis_updated": self.kpis_updated,
            "warnings": self.warnings,
        }


async def _follow_the_balance(
    session: AsyncSession,
    account: Account,
    parsed: ParsedStatement,
    new: list[Transaction],
    newest: date | None,
) -> bool:
    """Bring the balance in line with a file; True if the file itself said what it was.

    `newest` is the day of the last booking before the import. An initial balance of 0 means that
    nobody has said yet what is on the account.
    """
    from savingstracker.insights.service import ledger_balance

    known = bool(account.initial_balance)
    initial = Decimal(str(account.initial_balance or 0))
    if parsed.closing_balance is not None:
        day = parsed.closing_date or parsed.last_date
        if not known or newest is None or day is None or day >= newest:
            account.initial_balance = (
                initial + parsed.closing_balance - await ledger_balance(session, account, day)
            )
            return True
    if known and newest is not None:
        # What was booked before does not change what is on the account today.
        account.initial_balance = initial - sum(
            (Decimal(str(tx.amount)) for tx in new if tx.transaction_date < newest), Decimal(0)
        )
    return False


async def import_statement(
    session: AsyncSession,
    user_id: uuid.UUID,
    parsed: ParsedStatement,
    *,
    account: Account | None = None,
    new_account_name: str | None = None,
    new_account_iban: str | None = None,
    is_depot: bool = False,
    include_in_household: bool | None = None,
) -> ImportResult:
    """Store parsed bookings in an account (existing, matched by the file's IBAN, or new)."""
    from savingstracker.insights.service import snapshot_user_accounts
    from savingstracker.kpis.service import evaluate_and_save_kpis_for_user, month_bounds

    await seed_default_categories(session)
    created = False
    file_iban = normalize_iban(parsed.account_iban) if parsed.account_iban else ""
    if account is not None and file_iban and account.iban and normalize_iban(account.iban) != file_iban:
        raise ImportFileError(
            f"This file belongs to account …{file_iban[-4:]}, not to {account.name}."
        )
    if account is None and file_iban:
        account = await find_account_by_iban(session, file_iban, user_id=user_id)
    name = (new_account_name or "").strip()
    if account is None and name:
        # Importing again with the same "new account" name must reuse that account.
        account = (
            (
                await session.execute(
                    select(Account).where(
                        Account.user_id == user_id,
                        Account.is_active.is_(True),
                        func.lower(Account.name) == name.lower(),
                    )
                )
            )
            .scalars()
            .first()
        )
    if account is None:
        if not name:
            raise ImportFileError(
                "Choose the account to import into, or give a name for a new account."
            )
        iban = normalize_iban(new_account_iban) if new_account_iban else file_iban
        account = await create_account(
            session,
            user_id,
            name,
            iban=iban or None,
            currency=parsed.currency,
            is_depot=is_depot,
            include_in_household=include_in_household,
        )
        created = True

    newest = await session.scalar(
        select(func.max(Transaction.transaction_date)).where(Transaction.account_id == account.id)
    )
    new = await add_bookings(
        session, user_id, account.id, parsed.transactions, auto_classify=False
    )
    balance_updated = await _follow_the_balance(session, account, parsed, new, newest)
    await session.flush()

    classified = await reclassify_user_transactions(session, user_id)
    months = sorted({month_bounds(t.transaction_date) for t in parsed.transactions})[-24:]
    if month_bounds() not in months:
        months.append(month_bounds())
    kpis = 0
    for start, end in months:
        kpis += len(await evaluate_and_save_kpis_for_user(session, user_id, start, end))
    await snapshot_user_accounts(session, user_id)

    warnings = list(parsed.warnings)
    if new and not balance_updated and not account.initial_balance:
        warnings.append(
            "The file has no account balance, so the balance is the sum of the imported bookings. "
            f'Set the real one with: savingstracker account set "{account.name}" --balance <amount>'
        )
    return ImportResult(
        account_id=account.id,
        account_name=account.name,
        account_created=created,
        source=parsed.source,
        rows=len(parsed.transactions),
        new_transactions=len(new),
        duplicates=len(parsed.transactions) - len(new),
        skipped=parsed.skipped,
        first_date=parsed.first_date,
        last_date=parsed.last_date,
        balance_updated=balance_updated,
        classified=classified,
        kpis_updated=kpis,
        warnings=warnings,
    )
