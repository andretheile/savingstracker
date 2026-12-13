"""Bank logins for the CLI sync: the legacy single bank, or several via ``SAVINGSTRACKER_BANKS``.

Single bank (unchanged)::

    SAVINGSTRACKER_BANK_BLZ / _LOGIN / _PIN, SAVINGSTRACKER_FINTS_URL

Several banks::

    SAVINGSTRACKER_BANKS=dkb,haspa,tr
    SAVINGSTRACKER_BANK_DKB_BLZ=12030000      # FinTS (default type)
    SAVINGSTRACKER_BANK_DKB_LOGIN=...
    SAVINGSTRACKER_BANK_DKB_PIN=...
    SAVINGSTRACKER_BANK_HASPA_BLZ=20050550
    SAVINGSTRACKER_BANK_HASPA_FINTS_URL=...   # only needed for banks not in the registry
    SAVINGSTRACKER_BANK_TR_TYPE=traderepublic
    SAVINGSTRACKER_BANK_TR_LOGIN=+491701234567
    SAVINGSTRACKER_BANK_TR_PIN=1234
    SAVINGSTRACKER_BANK_TR_IBAN=DE...          # optional, links DKB -> TR transfers
    SAVINGSTRACKER_BANK_TR_ROLE=depot          # depot (default) | household | personal

Each bank keeps its files in ``$SAVINGSTRACKER_TOKEN_DIR/<id>/`` and its ``sync_state`` entries
under ``<key>:<id>``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from savingstracker import logs
from savingstracker.config import ConfigError
from savingstracker.sync import runner
from savingstracker.sync import traderepublic as tr

BANKS_ENV = "SAVINGSTRACKER_BANKS"
BANK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,31}$")
FINTS_TYPES = {"", "fints", "hbci"}
TR_TYPES = {"traderepublic", "trade_republic", "trade-republic", "tr"}

BankConfig = runner.SyncConfig | tr.TradeRepublicConfig


def env_prefix(bank_id: str) -> str:
    return f"SAVINGSTRACKER_BANK_{bank_id.upper()}"


def configured_bank_ids(env: Mapping[str, str]) -> list[str]:
    raw = env.get(BANKS_ENV, "")
    ids: list[str] = []
    for part in re.split(r"[\s,]+", raw.strip()):
        bank_id = part.strip().lower()
        if not bank_id:
            continue
        if not BANK_ID_RE.fullmatch(bank_id) or bank_id == runner.DEFAULT_BANK_ID:
            raise ConfigError(
                f"{BANKS_ENV}: invalid bank id {part!r} (use a-z, 0-9 and _, max 32 chars, "
                f"not {runner.DEFAULT_BANK_ID!r})"
            )
        if bank_id not in ids:
            ids.append(bank_id)
    return ids


def load_bank_configs(environ: Mapping[str, str] | None = None) -> list[BankConfig]:
    """Every configured bank login, in ``SAVINGSTRACKER_BANKS`` order."""
    env = logs._environment() if environ is None else environ
    ids = configured_bank_ids(env)
    if not ids:
        return [runner.load_sync_config()]
    token_root = runner.default_token_dir(env)
    configs: list[BankConfig] = []
    for bank_id in ids:
        prefix = env_prefix(bank_id)
        bank_type = (env.get(f"{prefix}_TYPE") or "").strip().lower()
        if bank_type in TR_TYPES:
            configs.append(tr.build_config(bank_id, env, prefix, token_root))
        elif bank_type in FINTS_TYPES:
            configs.append(
                runner.build_fints_config(
                    blz=env.get(f"{prefix}_BLZ", ""),
                    login=env.get(f"{prefix}_LOGIN", ""),
                    pin=env.get(f"{prefix}_PIN", ""),
                    configured_url=env.get(f"{prefix}_FINTS_URL", ""),
                    state_dir=token_root / bank_id,
                    bank_id=bank_id,
                    env_prefix=prefix,
                    url_env=f"{prefix}_FINTS_URL",
                    name=env.get(f"{prefix}_NAME", ""),
                    environ=env,
                )
            )
        else:
            raise ConfigError(
                f"{prefix}_TYPE must be 'fints' or 'traderepublic' (got {bank_type!r})"
            )
    return configs


def select_banks(configs: list[BankConfig], bank: str | None) -> list[BankConfig]:
    if not bank:
        return configs
    wanted = bank.strip().lower()
    chosen = [c for c in configs if c.bank_id == wanted]
    if not chosen:
        known = ", ".join(c.bank_id for c in configs)
        raise ConfigError(f"Unknown bank {bank!r}; configured banks: {known}")
    return chosen


def _module(config: BankConfig) -> Any:
    return tr if config.kind == tr.KIND else runner


def run_login(config: BankConfig, **kwargs: Any) -> runner.LoginOutcome:
    return _module(config).run_login(config, **kwargs)


def run_sync_once(conn: Any, config: BankConfig, **kwargs: Any) -> runner.ImportSummary:
    return _module(config).run_sync_once(conn, config, **kwargs)


def run_backfill(conn: Any, config: BankConfig, **kwargs: Any) -> runner.ImportSummary:
    return _module(config).run_backfill(conn, config, **kwargs)


def status_report(conn: Any, config: BankConfig, **kwargs: Any) -> dict[str, Any]:
    report = _module(config).status_report(conn, config, **kwargs)
    report.setdefault("bank_id", config.bank_id)
    report.setdefault("bank_type", config.kind)
    return report
