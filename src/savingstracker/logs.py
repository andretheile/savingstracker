"""Secret-redacting logging for CLI commands and background sync passes."""

from __future__ import annotations

import contextlib
import copy
import logging
import os
import re
import sys
import threading
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
MASK = "[REDACTED]"
MIN_SECRET_LENGTH = 4

QUIET_LOGGERS: dict[str, int] = {
    "httpx": logging.WARNING,
    "httpcore": logging.WARNING,
    "urllib3": logging.WARNING,
    "fints": logging.WARNING,
}

_URL_PASSWORD = re.compile(r"([a-z][a-z0-9+.-]*://)([^:@/\s]+):([^@/\s]+)@", re.I)
_PASSWORD_ASSIGNMENT = re.compile(r"(\bpassword\s*=\s*)('[^']*'|\"[^\"]*\"|[^\s]+)", re.I)

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_URL_PASSWORD, rf"\1\2:{MASK}@"),
    (_PASSWORD_ASSIGNMENT, rf"\1{MASK}"),
    (
        re.compile(r"\b([A-Z][A-Z0-9_]*(?:TOKEN|SECRET|API_KEY|PIN|ENCRYPTION_KEY)=)[^\s\"']+"),
        rf"\1{MASK}",
    ),
]

_SECRET_NAME = re.compile(
    r"(TOKEN|PASSWORD|PASSWD|SECRET|API_KEY|ACCESS_KEY|PRIVATE_KEY|ENCRYPTION_KEY|(?:^|_)PIN)$",
    re.I,
)
_URL_NAME = re.compile(r"(?:^|_)URL(?:_|$)", re.I)
_USER_ASSIGNMENT = re.compile(r"\buser\s*=\s*['\"]?([^\s'\"]+)")

_lock = threading.Lock()
_secrets: set[str] = set()
_known: re.Pattern[str] | None = None


def register_secret(*values: str | None) -> None:
    """Never write these values (nor their percent-encoded forms) to logs or CLI errors."""
    global _known
    added = set()
    for value in values:
        if not value:
            continue
        for form in (value, quote(value, safe=""), unquote(value)):
            if len(form) >= MIN_SECRET_LENGTH and form not in _secrets:
                added.add(form)
    if not added:
        return
    with _lock:
        _secrets.update(added)
        ordered = sorted(_secrets, key=len, reverse=True)
        _known = re.compile("|".join(re.escape(s) for s in ordered))


def secrets_from_environ(environ: Mapping[str, str]) -> set[str]:
    """Collect secret values from environment variables and credential-bearing URLs."""
    found: set[str] = set()
    for name, value in environ.items():
        if not value:
            continue
        if _SECRET_NAME.search(name):
            found.add(value)
        for match in _URL_PASSWORD.finditer(value):
            user, password = match.group(2), match.group(3)
            if password and unquote(password) != unquote(user):
                found.add(password)
                if _URL_NAME.search(name):
                    found.add(value)
        users = set(_USER_ASSIGNMENT.findall(value))
        for match in _PASSWORD_ASSIGNMENT.finditer(value):
            password = match.group(2).strip("'\"")
            if password and password not in users:
                found.add(password)
                if _URL_NAME.search(name):
                    found.add(value)
    return found


def _environment() -> dict[str, str]:
    values: dict[str, str] = {}
    no_dotenv = os.environ.get("SAVINGSTRACKER_NO_DOTENV", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not no_dotenv:
        with contextlib.suppress(Exception):
            if Path(".env").is_file():
                from dotenv import dotenv_values

                values.update({k: v for k, v in dotenv_values(".env").items() if v})
    values.update(os.environ)
    return values


def redact(text: str) -> str:
    """Return ``text`` with known secrets and credential-shaped patterns masked."""
    if not text:
        return text
    known = _known
    if known is not None:
        text = known.sub(MASK, text)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class RedactingFilter(logging.Filter):
    """Redacts secrets from every log record and formatted traceback."""

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> logging.LogRecord:
        clean = copy.copy(record)
        try:
            message = record.getMessage()
        except Exception:
            message = f"{record.msg!r} (the log arguments could not be formatted)"
        clean.msg = redact(message)
        clean.args = None
        if record.exc_info:
            text = record.exc_text or self._formatter.formatException(record.exc_info)
            clean.exc_text = redact(text)
            clean.exc_info = None
        elif record.exc_text:
            clean.exc_text = redact(record.exc_text)
        if record.stack_info:
            clean.stack_info = redact(record.stack_info)
        return clean


class StderrHandler(logging.StreamHandler):
    """StreamHandler following the current ``sys.stderr``."""

    def __init__(self, level: int = logging.NOTSET) -> None:
        logging.Handler.__init__(self, level)

    @property
    def stream(self) -> Any:  # type: ignore[override]
        return sys.stderr


def _redacting(handler: logging.Handler) -> logging.Handler:
    if not any(isinstance(f, RedactingFilter) for f in handler.filters):
        handler.addFilter(RedactingFilter())
    return handler


def _write_redacted(text: str) -> None:
    try:
        sys.stderr.write(redact(text))
        sys.stderr.flush()
    except Exception:
        pass


def excepthook(exc_type: Any, exc: Any, tb: Any) -> None:
    _write_redacted("".join(traceback.format_exception(exc_type, exc, tb)))


def thread_excepthook(args: Any) -> None:
    if args.exc_type is SystemExit:
        return
    name = args.thread.name if args.thread is not None else threading.get_ident()
    text = "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    _write_redacted(f"Exception in thread {name}:\n{text}")


def _default_hook(hook: Any, default: Any) -> bool:
    return hook is default or getattr(hook, "__module__", None) == "typer.main"


def configure(*, verbose: bool = False, environ: Mapping[str, str] | None = None) -> None:
    """Configure root logging on stderr with secret redaction (idempotent)."""
    register_secret(*secrets_from_environ(_environment() if environ is None else environ))
    root = logging.getLogger()
    if not root.handlers:
        root.setLevel(logging.DEBUG if verbose else logging.INFO)
        handler = StderrHandler()
        handler.setFormatter(logging.Formatter(FORMAT))
        root.addHandler(handler)
    for handler in root.handlers:
        _redacting(handler)
    for name, level in QUIET_LOGGERS.items():
        logging.getLogger(name).setLevel(level)
    if not isinstance(logging.lastResort, StderrHandler):
        logging.lastResort = _redacting(StderrHandler(logging.WARNING))
    if _default_hook(sys.excepthook, sys.__excepthook__):
        sys.excepthook = excepthook
    if _default_hook(threading.excepthook, threading.__excepthook__):
        threading.excepthook = thread_excepthook
