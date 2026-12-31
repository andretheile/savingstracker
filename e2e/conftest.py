"""What each test gets: the running app, and people who use it."""

import subprocess
import uuid
from collections.abc import Callable, Iterator

import pytest
from outside import TIMEZONE
from people import Person
from playwright.sync_api import BrowserContext
from running import ROOT, Running, new_database, savingstracker


@pytest.fixture(scope="session")
def page_is_built() -> None:
    """Builds the page, so that the tests never look at an old one."""
    frontend = ROOT / "frontend"
    assert (frontend / "node_modules").exists(), "Run this first: npm ci --prefix frontend"
    built = subprocess.run(["npm", "run", "build"], cwd=frontend, capture_output=True, text=True)
    assert built.returncode == 0, f"The page does not build.\n{built.stdout}{built.stderr}"


@pytest.fixture(scope="session")
def running(page_is_built: None) -> Iterator[Running]:
    """The app that the tests share. Each test brings people of its own."""
    with new_database() as database, savingstracker(database, "app.log") as running:
        yield running


@pytest.fixture(scope="session")
def browser_context_args(browser_context_args: dict[str, object]) -> dict[str, object]:
    return {**browser_context_args, "timezone_id": TIMEZONE}


@pytest.fixture
def new_person(
    new_context: Callable[[], BrowserContext], running: Running
) -> Callable[[str], Person]:
    """A person with a browser of their own, who has never used SavingsTracker."""

    def create(name: str) -> Person:
        email = f"{name.lower()}.{uuid.uuid4().hex[:8]}@example.com"
        return Person(name, email, new_context().new_page(), running.address, running.outside)

    return create


@pytest.fixture
def anna(new_person: Callable[[str], Person]) -> Person:
    """Anna, who is signed in and has nothing in SavingsTracker yet."""
    person = new_person("Anna")
    person.sign_in()
    return person
