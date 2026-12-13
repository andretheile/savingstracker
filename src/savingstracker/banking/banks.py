"""Curated registry of German banks and their FinTS/HBCI PIN/TAN endpoints.

Every URL below was checked against the open hbci4java bank list
(``hbci4java/src/main/resources/blz.properties``, PIN/TAN URL column). Only a hand-picked set
of banks is listed; any other bank works by passing its FinTS URL explicitly
(``SAVINGSTRACKER_FINTS_URL`` / ``SAVINGSTRACKER_BANK_<ID>_FINTS_URL`` or the web form field).

Sparkassen and Volks-/Raiffeisenbanken do **not** share one server per group
(Sparkassen use ``banking-<region><n>.s-fints-pt-<region>.de/fints30``, cooperative banks
use either ``fints1`` or ``fints2.atruvia.de``), so their URL cannot be derived from the BLZ.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class KnownBank:
    name: str
    fints_url: str


_DKB = "https://fints.dkb.de/fints"
_DEUTSCHE_BANK = "https://fints.deutsche-bank.de/"
_POSTBANK = "https://hbci.postbank.de/banking/hbci.do"
_COMDIRECT = "https://fints.comdirect.de/fints"
_HVB = "https://hbci-01.hypovereinsbank.de/bank/hbci"
_ATRUVIA_1 = "https://fints1.atruvia.de/cgi-bin/hbciservlet"
_ATRUVIA_2 = "https://fints2.atruvia.de/cgi-bin/hbciservlet"

KNOWN_BANKS: dict[str, KnownBank] = {
    # Direct banks and private banks
    "12030000": KnownBank("DKB", _DKB),
    "50010517": KnownBank("ING", "https://fints.ing.de/fints/"),
    "20041111": KnownBank("comdirect", _COMDIRECT),
    "20041133": KnownBank("comdirect", _COMDIRECT),
    "20041144": KnownBank("comdirect", _COMDIRECT),
    "20041155": KnownBank("comdirect", _COMDIRECT),
    "76030080": KnownBank("Consorsbank", "https://brokerage-hbci.consorsbank.de/hbci"),
    "10077777": KnownBank("norisbank", "https://fints.norisbank.de/"),
    "30020900": KnownBank(
        "TARGOBANK",
        "https://fints.targobank.de/travicretail_fints30pintanbroker/FinTs30PinTanHttpGate",
    ),
    "10040000": KnownBank("Commerzbank", "https://fints.commerzbank.de/fints"),
    "10070000": KnownBank("Deutsche Bank", _DEUTSCHE_BANK),
    "10070024": KnownBank("Deutsche Bank", _DEUTSCHE_BANK),
    "10010010": KnownBank("Postbank", _POSTBANK),
    "37010050": KnownBank("Postbank", _POSTBANK),
    "50010060": KnownBank("Postbank", _POSTBANK),
    "60010070": KnownBank("Postbank", _POSTBANK),
    # Kept for configs from earlier versions (not in the hbci4java list; same Postbank server).
    "37010060": KnownBank("Postbank", _POSTBANK),
    "70020270": KnownBank("HypoVereinsbank", _HVB),
    "60020290": KnownBank("HypoVereinsbank", _HVB),
    "28020050": KnownBank("Oldenburgische Landesbank", "https://hbci.olb.de"),
    "30060601": KnownBank("apoBank", "https://fints.apobank.de/FinTs30PinTanHttpGate"),
    # Cooperative banks (Atruvia)
    "10090000": KnownBank("Berliner Volksbank", _ATRUVIA_2),
    "60090100": KnownBank("Volksbank Stuttgart", _ATRUVIA_2),
    "60060396": KnownBank("Untertürkheimer Volksbank", _ATRUVIA_2),
    "60090700": KnownBank("Südwestbank", _ATRUVIA_2),
    "66090800": KnownBank("BBBank", _ATRUVIA_2),
    "12096597": KnownBank("Sparda-Bank Berlin", _ATRUVIA_2),
    "60090800": KnownBank("Sparda-Bank Baden-Württemberg", _ATRUVIA_2),
    "43060967": KnownBank("GLS Bank", _ATRUVIA_1),
    # Sparkassen (each has its own server)
    "20050550": KnownBank("Hamburger Sparkasse", "https://banking-hh7.s-fints-pt-hh.de/fints30"),
    "50050201": KnownBank(
        "Frankfurter Sparkasse / 1822direkt", "https://banking-hs6.s-fints-pt-hs.de/fints30"
    ),
    "70150000": KnownBank("Stadtsparkasse München", "https://banking-by6.s-fints-pt-by.de/fints30"),
    "60050101": KnownBank("BW-Bank", "https://banking-li4.s-fints-pt-li.de/fints30"),
    "60350130": KnownBank(
        "Kreissparkasse Böblingen", "https://banking-bw5.s-fints-pt-bw.de/fints30"
    ),
    "61150020": KnownBank(
        "Kreissparkasse Esslingen-Nürtingen", "https://banking-bw1.s-fints-pt-bw.de/fints30"
    ),
    "60450050": KnownBank(
        "Kreissparkasse Ludwigsburg", "https://banking-bw4.s-fints-pt-bw.de/fints30"
    ),
}

# Banks that exist but offer no FinTS/HBCI access at all.
NO_FINTS_BANKS: dict[str, str] = {
    "10011001": "N26",
}

# Kept for callers that only need BLZ -> URL.
KNOWN_FINTS_URLS: dict[str, str] = {blz: bank.fints_url for blz, bank in KNOWN_BANKS.items()}


# URLs earlier versions shipped that the banks don't serve; stored connections are rewritten.
LEGACY_FINTS_URLS: dict[str, str] = {
    "https://hbci.postbank.de/hbci": "https://hbci.postbank.de/banking/hbci.do",
    "https://hbci-01.hypovereinsbank.de/hbci": "https://hbci-01.hypovereinsbank.de/bank/hbci",
    "https://fints.deutsche-bank.de/fints": "https://fints.deutsche-bank.de/",
}


def upgrade_legacy_url(url: str | None) -> str:
    """Map a FinTS URL from an older release to the bank's current one."""
    raw = (url or "").strip()
    return LEGACY_FINTS_URLS.get(raw.rstrip("/"), LEGACY_FINTS_URLS.get(raw, raw))


class UnknownBankError(ValueError):
    """No FinTS URL is known for this BLZ and none was configured."""


def normalize_blz(blz: str | None) -> str:
    return "".join(ch for ch in (blz or "") if ch.isdigit())


def bank_name_for(blz: str | None) -> str:
    norm = normalize_blz(blz)
    known = KNOWN_BANKS.get(norm)
    if known is not None:
        return known.name
    return f"Bank {norm}" if norm else "Bank"


def resolve_fints_url(blz: str | None, configured_url: str | None = None) -> str:
    """Return the configured FinTS URL, else the registry URL; raise if neither exists."""
    url = upgrade_legacy_url(configured_url)
    if url:
        if urlsplit(url).scheme != "https":
            raise UnknownBankError(f"FinTS URL must use https:// (got {url!r})")
        return url
    norm = normalize_blz(blz)
    if norm in NO_FINTS_BANKS:
        raise UnknownBankError(
            f"{NO_FINTS_BANKS[norm]} (BLZ {norm}) does not offer FinTS/HBCI access."
        )
    known = KNOWN_BANKS.get(norm)
    if known is not None:
        return known.fints_url
    raise UnknownBankError(
        f"No FinTS server is known for BLZ {norm or '(empty)'}. Enter your bank's FinTS URL "
        "(Sparkassen: https://banking-<region>.s-fints-pt-<region>.de/fints30, "
        "Volks-/Raiffeisenbanken: https://fints1.atruvia.de/cgi-bin/hbciservlet or fints2); "
        "your bank's online-banking help lists it under FinTS/HBCI PIN/TAN."
    )


def known_fints_hosts() -> set[str]:
    return {urlsplit(url).hostname or "" for url in KNOWN_FINTS_URLS.values()} - {""}
