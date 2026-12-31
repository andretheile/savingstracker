"""What SavingsTracker needs from outside, played by stand-ins: Google's sign-in and a bank.

People meet both as in real life: Google asks who they are on a page of its own, and the bank wants
its login approved in an app on their phone. Nobody's real account is behind any of it.
"""

import html
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from fints.client import NeedTANResponse
from fints.exceptions import FinTSClientPINError
from fints.models import SEPAAccount
from joserfc import jwt
from joserfc.jwk import RSAKey
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

PIN = "24680"
TIMEZONE = "Europe/Berlin"


def today() -> date:
    """The same day for the app, the browser, the bank and the tests, wherever they run."""
    return datetime.now(ZoneInfo(TIMEZONE)).date()


# ── Google ───────────────────────────────────────────────


class Google:
    """Signs in whoever says who they are, by the same steps as the real one."""

    CLIENT_ID = "savingstracker-tests"
    CLIENT_SECRET = "only-for-tests"
    HOST = "accounts.google.com"

    def __init__(self, address: str) -> None:
        self._address = address
        self._key = RSAKey.generate_key(2048, {"kid": "tests", "use": "sig", "alg": "RS256"})
        self._signed_in: dict[str, dict[str, str]] = {}

    def routes(self) -> list[Route]:
        return [
            Route("/.well-known/openid-configuration", self._configuration),
            Route("/google", self._ask_who),
            Route("/google/chosen", self._send_back),
            Route("/google/token", self._token, methods=["POST"]),
            Route("/google/keys", self._keys),
        ]

    async def _configuration(self, request: Request) -> Response:
        return JSONResponse(
            {
                "issuer": f"https://{self.HOST}",
                "authorization_endpoint": f"{self._address}/google",
                "token_endpoint": f"{self._address}/google/token",
                "jwks_uri": f"{self._address}/google/keys",
                "id_token_signing_alg_values_supported": ["RS256"],
            }
        )

    async def _ask_who(self, request: Request) -> Response:
        hidden = "".join(
            f'<input type="hidden" name="{name}" value="{html.escape(value)}">'
            for name, value in request.query_params.items()
        )
        return HTMLResponse(
            "<title>Sign in with Google</title><h1>Sign in with Google</h1>"
            f'<form action="/google/chosen">{hidden}'
            '<label>Email <input name="email"></label> <label>Name <input name="name"></label>'
            "<button>Next</button></form>"
        )

    async def _send_back(self, request: Request) -> Response:
        asked = request.query_params
        code = secrets.token_urlsafe()
        self._signed_in[code] = {
            "iss": f"https://{self.HOST}",
            "aud": asked["client_id"],
            "sub": asked["email"],
            "email": asked["email"],
            "name": asked["name"],
            "nonce": asked["nonce"],
        }
        return RedirectResponse(f"{asked['redirect_uri']}?code={code}&state={asked['state']}")

    async def _token(self, request: Request) -> Response:
        who = self._signed_in.pop(str((await request.form())["code"]), None)
        if who is None:
            return JSONResponse({"error": "invalid_grant"}, status_code=400)
        now = int(time.time())
        claims = {**who, "iat": now, "exp": now + 3600}
        return JSONResponse(
            {
                "access_token": secrets.token_urlsafe(),
                "token_type": "Bearer",
                "expires_in": 3600,
                "id_token": jwt.encode({"alg": "RS256", "kid": "tests"}, claims, self._key),
            }
        )

    async def _keys(self, request: Request) -> Response:
        return JSONResponse({"keys": [self._key.as_dict(private=False)]})


# ── The bank ─────────────────────────────────────────────


@dataclass
class Booking:
    day: date
    amount: str
    who: str
    purpose: str
    iban: str = ""  # of the other account


@dataclass
class Customer:
    """Somebody with a current account and a savings account at the bank."""

    current: str
    savings: str
    balances: dict[str, str]
    bookings: dict[str, list[Booking]]
    waiting: list[threading.Event] = field(default_factory=list)


class Bank:
    """A bank like DKB: a PIN, then an approval in the app; account statements as CAMT files."""

    def __init__(self) -> None:
        self._customers: dict[str, Customer] = {}

    def customer(self, login: str) -> Customer:
        """The customer with this login, who comes into being with the first question for them."""
        if login not in self._customers:
            number = f"DE021203000{len(self._customers):07d}"
            current, savings = f"{number}1111", f"{number}2222"
            last_month = today().replace(day=1) - timedelta(days=1)
            self._customers[login] = Customer(
                current,
                savings,
                {current: "1842.50", savings: "5300.00"},
                {
                    current: [
                        Booking(last_month, "-61.20", "REWE Markt", "Einkauf"),
                        Booking(today(), "3200.00", "Beispiel GmbH", "Gehalt"),
                        Booking(today(), "-1100.00", "Hausverwaltung Muster", "Miete Wohnung 4"),
                        Booking(today(), "-84.30", "REWE Markt", "Einkauf"),
                        Booking(today(), "-23.50", "Kiosk am Park", "Danke"),
                        Booking(today(), "-300.00", "Test Person", "Sparen", savings),
                    ],
                    savings: [Booking(today(), "300.00", "Test Person", "Sparen", current)],
                },
            )
        return self._customers[login]

    def routes(self) -> list[Route]:
        return [
            Route("/bank/{login}", self._app),
            Route("/bank/{login}/approve", self._approve, methods=["POST"]),
            Route("/bank/{login}/pay", self._pay, methods=["POST"]),
        ]

    async def _app(self, request: Request) -> Response:
        """The bank's app on the phone of its customer."""
        login = request.path_params["login"]
        customer = self.customer(login)
        approve = f'<form method="post" action="/bank/{login}/approve"><button>Approve login</button></form>'
        return HTMLResponse(
            f"<title>Bank app</title><h1>Bank app</h1><p>Your account <code>{customer.current}</code></p>"
            + (approve if customer.waiting else "<p>Nothing to approve</p>")
            + f'<form method="post" action="/bank/{login}/pay"><label>Shop <input name="who"></label>'
            '<label>Amount <input name="amount"></label><button>Pay by card</button></form>'
        )

    async def _approve(self, request: Request) -> Response:
        login = request.path_params["login"]
        customer = self.customer(login)
        for login_attempt in customer.waiting:
            login_attempt.set()
        customer.waiting.clear()
        return RedirectResponse(f"/bank/{login}", status_code=303)

    async def _pay(self, request: Request) -> Response:
        login = request.path_params["login"]
        customer, form = self.customer(login), await request.form()
        amount = Decimal(str(form["amount"]))
        customer.bookings[customer.current].append(
            Booking(today(), str(-amount), str(form["who"]), "Kartenzahlung")
        )
        customer.balances[customer.current] = str(
            Decimal(customer.balances[customer.current]) - amount
        )
        return RedirectResponse(f"/bank/{login}", status_code=303)


class _WaitingForApproval(NeedTANResponse):
    challenge = "Bitte bestätigen Sie den Login in Ihrer Banking-App."
    decoupled = True

    def __init__(self, approved: threading.Event) -> None:
        self.approved = approved


def bank_connection(bank: Bank) -> type:
    """What takes the place of FinTS3PinTanClient, the library's connection to a real bank."""

    class Connection:
        def __init__(self, blz: str, login: str, pin: str, url: str, **_: str) -> None:
            self._blz, self._login, self._pin = blz, login, pin
            self.init_tan_response: _WaitingForApproval | None = None
            self.selected_security_function = "940"

        def fetch_tan_mechanisms(self) -> None:
            pass

        def get_tan_mechanisms(self) -> dict[str, SimpleNamespace]:
            return {"940": SimpleNamespace(name="Banking-App")}

        def set_tan_mechanism(self, mechanism: str) -> None:
            self.selected_security_function = mechanism

        def __enter__(self) -> "Connection":
            if self._pin != PIN:
                raise FinTSClientPINError("Error during dialog initialization, PIN wrong?")
            self._customer = bank.customer(self._login)
            approved = threading.Event()
            self._customer.waiting.append(approved)
            self.init_tan_response = _WaitingForApproval(approved)
            return self

        def __exit__(self, *_: object) -> None:
            pass

        def send_tan(self, waiting: _WaitingForApproval, tan: str) -> object:
            return SimpleNamespace() if waiting.approved.is_set() else waiting

        def _only_after_approval(self) -> Customer:
            if self.init_tan_response is None or not self.init_tan_response.approved.is_set():
                raise AssertionError("asked for data before the login was approved")
            return self._customer

        def get_sepa_accounts(self) -> list[SEPAAccount]:
            customer = self._only_after_approval()
            return [
                SEPAAccount(iban, "BYLADEM1001", iban[-10:], None, self._blz)
                for iban in (customer.current, customer.savings)
            ]

        def get_balance(self, account: SEPAAccount) -> SimpleNamespace:
            balance = Decimal(self._only_after_approval().balances[account.iban])
            return SimpleNamespace(amount=SimpleNamespace(amount=balance, currency="EUR"))

        def get_transactions(self, *_: object) -> list[object]:
            return []  # as at DKB, which has only the newer format below

        def get_transactions_xml(
            self, account: SEPAAccount, start: date, end: date
        ) -> tuple[list[bytes], list[bytes]]:
            bookings = self._only_after_approval().bookings[account.iban]
            asked_for = [b for b in bookings if start <= b.day <= end]
            return [camt(account.iban, asked_for)], []

    return Connection


def camt(iban: str, bookings: list[Booking], closing: str = "") -> bytes:
    """The form in which German banks hand out bookings: CAMT.052 over the interface; CAMT.053,
    which also says what was on the account at the end, for a statement that people download."""

    def entry(number: int, booking: Booking) -> str:
        amount = Decimal(booking.amount)
        incoming = amount > 0
        party = "Dbtr" if incoming else "Cdtr"
        account = (
            f"<{party}Acct><Id><IBAN>{booking.iban}</IBAN></Id></{party}Acct>"
            if booking.iban
            else ""
        )
        return (
            f'<Ntry><Amt Ccy="EUR">{abs(amount)}</Amt>'
            f"<CdtDbtInd>{'CRDT' if incoming else 'DBIT'}</CdtDbtInd><Sts><Cd>BOOK</Cd></Sts>"
            f"<BookgDt><Dt>{booking.day}</Dt></BookgDt><ValDt><Dt>{booking.day}</Dt></ValDt>"
            f"<AcctSvcrRef>{number:06d}</AcctSvcrRef><NtryDtls><TxDtls><RltdPties>"
            f"<{party}><Pty><Nm>{html.escape(booking.who)}</Nm></Pty></{party}>{account}</RltdPties>"
            f"<RmtInf><Ustrd>{html.escape(booking.purpose)}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>"
        )

    entries = "".join(entry(number, booking) for number, booking in enumerate(bookings))
    kind, root, part = (
        ("053", "BkToCstmrStmt", "Stmt") if closing else ("052", "BkToCstmrAcctRpt", "Rpt")
    )
    balance = (
        f'<Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="EUR">{closing}</Amt>'
        f"<CdtDbtInd>CRDT</CdtDbtInd><Dt><Dt>{max(b.day for b in bookings)}</Dt></Dt></Bal>"
        if closing
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.{kind}.001.08"><{root}><{part}>'
        f"<Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>EUR</Ccy></Acct>{balance}{entries}"
        f"</{part}></{root}></Document>"
    ).encode()


def outside_world(google: Google, bank: Bank) -> Starlette:
    return Starlette(routes=[*google.routes(), *bank.routes()])
