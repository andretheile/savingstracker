"""Starts SavingsTracker for the browser tests: the real app, with stand-ins for what is outside.

    python e2e/app.py <port of the app> <port of the stand-ins>

Nothing in the app knows about the tests. What it sends to Google arrives at a stand-in, and the
FinTS library gives it a made-up bank. Any other address outside this computer is refused, so a test
can reach no real account, not even by mistake.
"""

import asyncio
import sys
import threading

import fints.client
import httpx
import uvicorn
from outside import Bank, Google, bank_connection, outside_world
from sqlalchemy.ext.asyncio import AsyncSession


def send_outside_requests_to(stand_ins: httpx.URL) -> None:
    really_send = httpx.AsyncHTTPTransport.handle_async_request

    async def send(transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        if request.url.host == Google.HOST:
            request.url = request.url.copy_with(
                scheme=stand_ins.scheme, host=stand_ins.host, port=stand_ins.port
            )
        if request.url.host != stand_ins.host:
            raise httpx.ConnectError(f"The tests have no stand-in for {request.url.host}")
        return await really_send(transport, request)

    httpx.AsyncHTTPTransport.handle_async_request = send


def take_time_to_save() -> None:
    """As on a busy server. If the app answers before a change is saved, the page then loads what
    was there before, and a test fails each time instead of now and then."""
    really_commit = AsyncSession.commit

    async def commit(session: AsyncSession) -> None:
        await asyncio.sleep(0.2)
        await really_commit(session)

    AsyncSession.commit = commit


def main() -> None:
    port, outside_port = int(sys.argv[1]), int(sys.argv[2])
    address = f"http://127.0.0.1:{outside_port}"
    bank = Bank()
    world = outside_world(Google(address), bank)
    outside = uvicorn.Server(uvicorn.Config(world, port=outside_port, log_level="warning"))
    threading.Thread(target=outside.run, daemon=True).start()

    send_outside_requests_to(httpx.URL(address))
    fints.client.FinTS3PinTanClient = bank_connection(bank)
    take_time_to_save()

    uvicorn.run("savingstracker.main:app", host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
