"""Unit tests for PGOPTIONS preservation, URL normalization, and secret redaction."""

from __future__ import annotations

import pytest

from savingstracker import db, logs
from savingstracker.config import get_settings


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
