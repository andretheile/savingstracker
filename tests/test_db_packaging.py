"""Unit tests for PGOPTIONS preservation, Unix-socket URLs, lazy DB init, NO_DOTENV, and redaction."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from savingstracker import db, logs
from savingstracker.config import get_settings
from savingstracker.core.database import build_async_engine


@pytest.mark.parametrize("read_only,timeout", [(False, None), (True, 30)])
def test_connection_options_preserves_pgoptions(
    monkeypatch, tmp_path, read_only: bool, timeout: float | None
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SAVINGSTRACKER_DATABASE_SCHEMA", raising=False)
    monkeypatch.setenv("PGOPTIONS", "-c search_path=tilee_s1")
    get_settings.cache_clear()
    try:
        opts = db.connection_options(
            "postgresql://u:p@localhost/db",
            read_only=read_only,
            statement_timeout_s=timeout,
        )
        assert opts.startswith("-c search_path=tilee_s1 ")
        assert "-c TimeZone=UTC" in opts
        assert ("-c default_transaction_read_only=on" in opts) is read_only
        if timeout is not None:
            assert f"-c statement_timeout={int(timeout * 1000)}" in opts
    finally:
        get_settings.cache_clear()


def test_connection_options_url_options_and_schema_setting(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PGOPTIONS", "-c search_path=from_env")
    monkeypatch.setenv("SAVINGSTRACKER_DATABASE_SCHEMA", "from_setting")
    get_settings.cache_clear()
    try:
        opts = db.connection_options(
            "postgresql://u:p@localhost/db?options=-c%20search_path%3Dfrom_url",
            read_only=False,
        )
        assert "-c search_path=from_url" in opts
        assert "from_env" not in opts
        assert "-c search_path=from_setting" in opts
        assert "-c TimeZone=UTC" in opts
    finally:
        get_settings.cache_clear()


def test_normalize_urls_and_asyncpg_server_settings(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SAVINGSTRACKER_DATABASE_SCHEMA", raising=False)
    monkeypatch.setenv("PGOPTIONS", "-c search_path=tilee_finance")
    get_settings.cache_clear()
    try:
        assert (
            db.normalize_psycopg_url("postgresql+asyncpg://u:p@h:5432/db")
            == "postgresql://u:p@h:5432/db"
        )
        clean, url_opts = db.normalize_asyncpg_url(
            "postgresql://u:p@h:5432/db?options=-c%20search_path%3Durl_sch&sslmode=prefer"
        )
        assert clean == "postgresql+asyncpg://u:p@h:5432/db?sslmode=prefer"
        assert url_opts == "-c search_path=url_sch"

        ss_url = db.asyncpg_server_settings(
            "postgresql://u:p@h:5432/db?options=-c%20search_path%3Durl_sch"
        )
        assert ss_url["search_path"] == "url_sch"
        assert ss_url["TimeZone"] == "UTC"

        ss_env = db.asyncpg_server_settings("postgresql://u:p@h:5432/db")
        assert ss_env["search_path"] == "tilee_finance"
        assert ss_env["TimeZone"] == "UTC"
    finally:
        get_settings.cache_clear()


def test_unix_socket_url_without_user_preserves_triple_slash(monkeypatch, tmp_path) -> None:
    """Unix-socket URLs like postgresql:///board?host=%2Frun%2Fboard%2Fdb&options=... must work."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PGOPTIONS", raising=False)
    monkeypatch.delenv("SAVINGSTRACKER_DATABASE_SCHEMA", raising=False)
    get_settings.cache_clear()
    try:
        raw = "postgresql:///board?host=%2Frun%2Fboard%2Fdb&options=-c%20search_path%3Dtilee_s1"
        clean, url_opts = db.normalize_asyncpg_url(raw)
        assert clean.startswith("postgresql+asyncpg:///board?")
        assert "host=%2Frun%2Fboard%2Fdb" in clean
        assert "options=" not in clean
        assert url_opts == "-c search_path=tilee_s1"

        ss = db.asyncpg_server_settings(raw)
        assert ss["search_path"] == "tilee_s1"
        assert ss["TimeZone"] == "UTC"

        opts = db.connection_options(raw)
        assert "-c search_path=tilee_s1" in opts

        # Must construct an AsyncEngine without raising ArgumentError.
        eng = build_async_engine(raw, use_null_pool=True)
        assert eng.url.database == "board"
        assert eng.url.query["host"] == "/run/board/db"
    finally:
        get_settings.cache_clear()


def test_database_module_is_lazy_on_import_and_cli_session_loads_all_models() -> None:
    """Importing core.database must not build an engine; open_cli_session must register all models."""
    env = {
        **os.environ,
        "DATABASE_URL": "not-a-valid-sqlalchemy-url",
        "SAVINGSTRACKER_DATABASE_URL": "",
        "SAVINGSTRACKER_NO_DOTENV": "1",
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import asyncio\n"
                "from sqlalchemy import select\n"
                "import savingstracker.core.database as dbmod\n"
                "assert dbmod.engine is None\n"
                "assert dbmod.async_session_factory is None\n"
                "async def run():\n"
                "    async with dbmod.open_cli_session('sqlite+aiosqlite:///:memory:') as session:\n"
                "        from savingstracker.core.base_model import Base\n"
                "        from savingstracker.users.models import User\n"
                "        conn = await session.connection()\n"
                "        await conn.run_sync(Base.metadata.create_all)\n"
                "        res = await session.execute(select(User))\n"
                "        assert res.scalars().all() == []\n"
                "asyncio.run(run())\n"
            ),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_no_dotenv_env_ignores_cwd_dotenv(monkeypatch, tmp_path) -> None:
    (tmp_path / ".env").write_text("SAVINGSTRACKER_BANK_BLZ=99999999\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SAVINGSTRACKER_BANK_BLZ", raising=False)

    monkeypatch.setenv("SAVINGSTRACKER_NO_DOTENV", "1")
    get_settings.cache_clear()
    try:
        assert get_settings().savingstracker_bank_blz == ""
    finally:
        get_settings.cache_clear()

    monkeypatch.delenv("SAVINGSTRACKER_NO_DOTENV", raising=False)
    get_settings.cache_clear()
    try:
        assert get_settings().savingstracker_bank_blz == "99999999"
    finally:
        get_settings.cache_clear()


def test_logs_redact_masks_pin_and_db_password() -> None:
    logs.register_secret("super-secret-pin-9876")
    text = (
        "Failed connecting postgresql://user:db_secret_pass@db:5432/app "
        "with SAVINGSTRACKER_BANK_PIN=123456 and super-secret-pin-9876"
    )
    redacted = logs.redact(text)
    assert "db_secret_pass" not in redacted
    assert "123456" not in redacted
    assert "super-secret-pin-9876" not in redacted
    assert logs.MASK in redacted
