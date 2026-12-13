"""Top-level ``savingstracker`` CLI entry point (``db`` and ``sync`` core commands)."""

from __future__ import annotations

import dataclasses
import importlib
import importlib.util
import json
import os
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any

import typer

from savingstracker import logs

# package -> mount name under `savingstracker` (None = merge into top level)
PLUGINS: dict[str, str | None] = {
    "sync": "sync",
    "manage": None,
}

# Optional plugins that need extra dependencies beyond core (`db`, `sync`).
PLUGIN_EXTRAS: dict[str, tuple[str, tuple[str, ...]]] = {}


def _has_optional_deps(package: str) -> bool:
    spec = PLUGIN_EXTRAS.get(package)
    if spec is None:
        return True
    _, modules = spec
    for name in modules:
        try:
            if importlib.util.find_spec(name) is None:
                return False
        except ModuleNotFoundError:
            return False
    return True


JsonOption = Annotated[bool, typer.Option("--json", help="Print JSON instead of text.")]


def _json_default(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return dataclasses.asdict(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, set | frozenset | tuple):
        return list(value)
    return str(value)


def to_json(data: Any) -> str:
    """Serialise command output (dataclasses, dates, Decimals and Paths included)."""
    return json.dumps(data, default=_json_default, ensure_ascii=False, indent=2)


def emit(data: Any, *, as_json: bool, text: str | None = None) -> None:
    """Print ``data`` as JSON when ``as_json``; otherwise print ``text`` (or ``data``)."""
    if as_json:
        typer.echo(to_json(data))
    else:
        typer.echo(text if text is not None else str(data))


def fail(message: str, *, as_json: bool = False, code: int = 1) -> typer.Exit:
    """Print a redacted error (stderr in text mode, JSON stdout in ``--json`` mode)."""
    message = logs.redact(message)
    if as_json:
        typer.echo(to_json({"error": message}))
    else:
        typer.echo(f"error: {message}", err=True)
    return typer.Exit(code)


app = typer.Typer(
    name="savingstracker",
    help="SavingsTracker: personal finance sync, migrations, and household KPIs.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
db_app = typer.Typer(help="Database schema and migrations.", no_args_is_help=True)
app.add_typer(db_app, name="db")


@app.callback()
def _root(
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Log more.")] = False,
) -> None:
    logs.configure(verbose=verbose)


@db_app.command("migrate")
def db_migrate(
    json_out: JsonOption = False,
    migrations_dir: Annotated[
        Path | None, typer.Option(help="Directory with NNNN_name.sql files.")
    ] = None,
) -> None:
    """Apply pending SQL migrations in the current schema."""
    import psycopg

    from savingstracker import db, migrate
    from savingstracker.config import ConfigError

    try:
        with db.connect() as conn:
            applied = migrate.migrate(conn, migrations_dir)
    except (ConfigError, migrate.MigrationError, psycopg.Error) as exc:
        raise fail(str(exc), as_json=json_out) from exc
    data = {"applied": [m.filename for m in applied]}
    text = "\n".join(f"applied {m.filename}" for m in applied) if applied else "database is up to date"
    emit(data, as_json=json_out, text=text)


@db_app.command("status")
def db_status(
    json_out: JsonOption = False,
    migrations_dir: Annotated[
        Path | None, typer.Option(help="Directory with NNNN_name.sql files.")
    ] = None,
) -> None:
    """Show which migrations are applied, pending, changed or missing."""
    import psycopg

    from savingstracker import db, migrate
    from savingstracker.config import ConfigError

    try:
        with db.connect_ro() as conn:
            rows = migrate.status(conn, migrations_dir)
    except (ConfigError, migrate.MigrationError, psycopg.Error) as exc:
        raise fail(str(exc), as_json=json_out) from exc
    lines = [
        f"{r.version:04d}_{r.name:<30} {r.state:<8} "
        f"{r.applied_at.isoformat(timespec='seconds') if r.applied_at else ''}".rstrip()
        for r in rows
    ]
    emit(
        [dataclasses.asdict(r) for r in rows],
        as_json=json_out,
        text="\n".join(lines) or "no migrations",
    )


_registered = False


def register_plugins(root: typer.Typer = app) -> list[str]:
    """Mount every existing ``savingstracker.<name>.cli`` app; returns mounted package names."""
    mounted = []
    for package, mount in PLUGINS.items():
        module_name = f"savingstracker.{package}.cli"
        if module_name not in sys.modules and not _has_optional_deps(package):
            continue
        try:
            module = importlib.import_module(module_name)
        except ModuleNotFoundError as exc:
            if exc.name in (module_name, f"savingstracker.{package}"):
                continue
            if exc.name is not None and not exc.name.startswith("savingstracker"):
                continue
            raise
        sub = getattr(module, "app", None)
        if not isinstance(sub, typer.Typer):
            raise TypeError(f"{module_name}.app must be a typer.Typer")
        if mount is None:
            root.registered_commands.extend(sub.registered_commands)
            root.registered_groups.extend(sub.registered_groups)
        else:
            root.add_typer(sub, name=mount)
        mounted.append(package)
    return mounted


def get_app() -> typer.Typer:
    """The ``savingstracker`` Typer app with all plugins mounted (idempotent)."""
    global _registered
    if not _registered:
        register_plugins(app)
        _registered = True
    return app


TERMINAL_FORCING_VARIABLES = ("GITHUB_ACTIONS", "FORCE_COLOR", "PY_COLORS", "TTY_COMPATIBLE")


def plain_unless_terminal(stream: Any = None) -> None:
    """Keep help and usage errors free of ANSI escape codes unless stdout is a terminal."""
    if not any(os.environ.get(name) for name in TERMINAL_FORCING_VARIABLES):
        return
    stream = sys.stdout if stream is None else stream
    try:
        terminal = stream.isatty()
    except (AttributeError, ValueError):
        terminal = False
    if not terminal:
        from typer import rich_utils

        rich_utils.FORCE_TERMINAL = False


def main() -> None:
    """Console-script entry point (``savingstracker``)."""
    plain_unless_terminal()
    get_app()()
