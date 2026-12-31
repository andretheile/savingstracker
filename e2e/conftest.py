"""Starts SavingsTracker as docker-compose.yml does, and gives the tests people who use it.

It needs the Postgres and Redis of `docker compose up -d db redis`. A run makes a database of its own
and drops it at the end. What the app writes stays in test-results/app.log.
"""

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from urllib.parse import urlsplit

import psycopg
import pytest
from outside import Google
from people import Person
from playwright.sync_api import BrowserContext

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "test-results"
POSTGRES = os.environ.get(
    "SAVINGSTRACKER_TEST_ADMIN_URL",
    "postgresql://savingstracker:changeme@localhost:5432/savingstracker",
)
REDIS = os.environ.get("REDIS_URL", "redis://localhost:6379/15")
# The app and the browser agree on what "this month" is.
TIMEZONE = "Europe/Berlin"


@pytest.fixture(scope="session")
def database() -> Iterator[str]:
    name = f"savingstracker_e2e_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(POSTGRES, autocommit=True) as server:
        server.execute(f"CREATE DATABASE {name}")
        try:
            yield urlsplit(POSTGRES)._replace(path=f"/{name}").geturl()
        finally:
            server.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture(scope="session")
def page_is_built() -> None:
    """Builds the page, so that the tests never look at an old one."""
    frontend = ROOT / "frontend"
    assert (frontend / "node_modules").exists(), "Run this first: npm ci --prefix frontend"
    built = subprocess.run(["npm", "run", "build"], cwd=frontend, capture_output=True, text=True)
    assert built.returncode == 0, f"The page does not build.\n{built.stdout}{built.stderr}"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(scope="session")
def outside_url() -> str:
    """Where the stand-ins for Google and the bank are."""
    return f"http://127.0.0.1:{_free_port()}"


@pytest.fixture(scope="session")
def base_url(database: str, page_is_built: None, outside_url: str) -> Iterator[str]:
    """Where a person finds SavingsTracker."""
    address = f"http://127.0.0.1:{_free_port()}"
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
    ports = [str(urlsplit(url).port) for url in (address, outside_url)]
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / "app.log").open("w") as log:
        migrate = [sys.executable, "-m", "savingstracker.cli", "db", "migrate"]
        subprocess.run(migrate, env=environment, stdout=log, stderr=log, check=True)
        app = subprocess.Popen(
            [sys.executable, "e2e/app.py", *ports],
            cwd=ROOT,
            env=environment,
            stdout=log,
            stderr=log,
        )
        try:
            _wait_until_it_answers(app, f"{address}/api/health")
            yield address
        finally:
            app.terminate()
            app.wait(timeout=20)


def _wait_until_it_answers(app: subprocess.Popen[bytes], url: str) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        assert app.poll() is None, "SavingsTracker did not start, see test-results/app.log"
        try:
            urllib.request.urlopen(url, timeout=2).close()
            return
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    raise AssertionError("SavingsTracker does not answer, see test-results/app.log")


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, object]) -> dict[str, object]:
    return {**browser_context_args, "timezone_id": TIMEZONE}


@pytest.fixture
def new_person(
    new_context: Callable[[], BrowserContext], outside_url: str
) -> Callable[[str], Person]:
    """A person with a browser of their own, who has never used SavingsTracker."""

    def create(name: str) -> Person:
        email = f"{name.lower()}.{uuid.uuid4().hex[:8]}@example.com"
        return Person(name, email, new_context().new_page(), outside_url)

    return create


@pytest.fixture
def anna(new_person: Callable[[str], Person]) -> Person:
    """Anna, who is signed in and has nothing in SavingsTracker yet."""
    person = new_person("Anna")
    person.sign_in()
    return person
