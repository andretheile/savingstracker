"""Trade Republic for the web app: a pytr session whose cookies live encrypted in Postgres.

The CLI keeps Trade Republic cookies in its token directory. The web app and Celery worker
may run in different containers, so here the cookie jar is stored encrypted in
``bank_connections.session_state_encrypted`` and copied into a private temporary directory
for the duration of one login or sync. Everything blocking runs in a worker thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from savingstracker.banking.adapters.base import RawTransaction
from savingstracker.core.security import decrypt_field, encrypt_field

TR_BLZ = "traderepublic"
TR_ADAPTER = "traderepublic"
TR_ROLES = ("depot", "household", "personal")


@dataclass
class TRState:
    """What is kept between syncs (encrypted): cookies, account key and role."""

    cookies: str = ""
    account_iban: str = ""
    role: str = "depot"

    def encrypt(self) -> str:
        return encrypt_field(json.dumps(self.__dict__))

    @classmethod
    def decrypt(cls, blob: str | None) -> TRState:
        if not blob:
            return cls()
        try:
            data = json.loads(decrypt_field(blob))
        except (ValueError, RuntimeError, TypeError):
            return cls()
        return cls(
            cookies=str(data.get("cookies") or ""),
            account_iban=str(data.get("account_iban") or ""),
            role=str(data.get("role") or "depot"),
        )


@dataclass
class TRFetchResult:
    account_key: str
    balance: Decimal | None
    currency: str
    transactions: list[RawTransaction]
    securities_value: Decimal | None
    finished: bool
    warnings: list[str] = field(default_factory=list)


class TRWebSession:
    """One TradeRepublicClient in a private temp dir, seeded with stored cookies."""

    def __init__(self, phone: str, pin: str, state: TRState | None = None) -> None:
        from savingstracker.sync import traderepublic as tr

        self.state = state or TRState()
        self._dir = Path(tempfile.mkdtemp(prefix="savingstracker-tr-"))
        os.chmod(self._dir, 0o700)
        self._cookies = tr.cookies_path(self._dir)
        if self.state.cookies:
            self._cookies.write_text(self.state.cookies, encoding="utf-8")
            os.chmod(self._cookies, 0o600)
        config = tr.TradeRepublicConfig(bank_id="web", phone=phone, pin=pin, state_dir=self._dir)
        self.client = tr.TradeRepublicClient(config)

    def _read_cookies(self) -> None:
        with contextlib.suppress(OSError):
            self.state.cookies = self._cookies.read_text(encoding="utf-8")

    async def resume(self) -> bool:
        return bool(await asyncio.to_thread(self.client.resume))

    async def start_login(self) -> dict[str, Any]:
        pending = await asyncio.to_thread(self.client.start_login)
        self._read_cookies()
        return pending

    async def complete_login(self, pending: dict[str, Any], code: str | None) -> None:
        await asyncio.to_thread(self.client.complete_login, pending, code)
        self._read_cookies()

    async def fetch(self, since: date) -> TRFetchResult:
        from savingstracker.sync import traderepublic as tr

        def _run() -> TRFetchResult:
            key = self.state.account_iban or self.client.account_key()
            cash, items, finished = self.client.fetch(
                since=since, until=None, deadline=None, should_stop=None
            )
            balance, currency = tr.cash_balance(cash)
            txs = [t for t in (tr.event_to_transaction(i) for i in items) if t is not None]
            return TRFetchResult(
                account_key=key,
                balance=balance,
                currency=currency,
                transactions=txs,
                securities_value=getattr(self.client, "securities_value", None),
                finished=finished,
                warnings=[] if finished else ["Trade Republic timeline not fully read"],
            )

        result = await asyncio.to_thread(_run)
        self._read_cookies()
        return result

    def close(self) -> None:
        shutil.rmtree(self._dir, ignore_errors=True)


def role_flags(role: str) -> tuple[bool, bool]:
    """(is_depot, include_in_household) for a Trade Republic account role."""
    from savingstracker.sync import traderepublic as tr

    return tr._role_flags(role if role in TR_ROLES else "depot")


def approval_message(bank_name: str, needs_authenticator: bool) -> str:
    if needs_authenticator:
        return (
            "Enter the 6-digit code from your authenticator app for Trade Republic. "
            "From chat or Telegram this is not possible: re-link it in Banking."
        )
    return f"Approve the login in the {bank_name or 'Trade Republic'} app, then confirm the bank sync."
