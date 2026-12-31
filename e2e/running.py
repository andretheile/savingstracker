"""Starts SavingsTracker on a database, with the made-up world around it.

It needs the Postgres and Redis of `docker compose up -d db redis`. A run makes databases of its own
and drops them at the end. What the app writes stays in test-results.
"""

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
from outside import TIMEZONE, Google

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "test-results"
POSTGRES = os.environ.get(
    "SAVINGSTRACKER_TEST_ADMIN_URL",
    "postgresql://savingstracker:changeme@localhost:5432/savingstracker",
)
REDIS = os.environ.get("REDIS_URL", "redis://localhost:6379/15")


@contextmanager
def new_database() -> Iterator[str]:
    """An empty database, which is gone at the end."""
    name = f"savingstracker_e2e_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(POSTGRES, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")
        try:
            yield urlsplit(POSTGRES)._replace(path=f"/{name}").geturl()
        finally:
            server.execute(f"DROP DATABASE {name} WITH (FORCE)")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class Running:
    """SavingsTracker, and the made-up world around it."""

    address: str  # where a person finds SavingsTracker
    outside: str  # where the stand-ins for Google and the bank are


@contextmanager
def savingstracker(database: str, log_name: str, migrate: bool = True) -> Iterator[Running]:
    """Starts the app on this database, as docker-compose.yml does or, without `migrate`, as
    docker-compose.prod.yml does."""
    running = Running(f"http://127.0.0.1:{_free_port()}", f"http://127.0.0.1:{_free_port()}")
    # Only what stands here: a developer's own settings can hold real passwords and a real bot.
    environment = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", ""),
        "TZ": TIMEZONE,
        "SAVINGSTRACKER_NO_DOTENV": "1",
        "DATABASE_URL": database,
        "REDIS_URL": REDIS,
        "GOOGLE_CLIENT_ID": Google.CLIENT_ID,
        "GOOGLE_CLIENT_SECRET": Google.CLIENT_SECRET,
        "AUTH_SECRET_KEY": "only-for-tests",
        "ENCRYPTION_KEY": "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA=",
    }
    ports = [str(urlsplit(url).port) for url in (running.address, running.outside)]
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / log_name).open("w") as log:
        if migrate:
            command = [Path(sys.executable).with_name("savingstracker"), "db", "migrate"]
            subprocess.run(command, env=environment, stdout=log, stderr=log, check=True)
        app = subprocess.Popen(
            [sys.executable, "e2e/app.py", *ports],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=log,
        )
        try:
            _wait_until_it_answers(app, f"{running.address}/api/health")
            yield running
        finally:
            app.terminate()
            app.wait(timeout=20)


def _wait_until_it_answers(app: subprocess.Popen[bytes], url: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert app.poll() is None, "SavingsTracker did not start, see test-results"
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    raise AssertionError("SavingsTracker does not answer, see test-results")
