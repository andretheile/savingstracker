"""Keep unit tests off the developer/CI Postgres URL and encryption placeholder."""

import os

os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["ENCRYPTION_KEY"] = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="
os.environ.setdefault("AUTH_SECRET_KEY", "test-auth-secret-not-for-prod")

import savingstracker.auth.models  # noqa: E402,F401
import savingstracker.users.models  # noqa: E402,F401
from savingstracker.core.database import import_all_models  # noqa: E402

# Register every ORM model so any test module also runs on its own (relationships by name).
import_all_models()
