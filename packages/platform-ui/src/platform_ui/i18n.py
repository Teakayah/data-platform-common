"""Bilingual EN/FR i18n catalog loader, interpolation, en-CA/fr-CA formatting, and parity checks."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Mapping

SUPPORTED_LOCALES = ("en", "fr")
DEFAULT_LOCALE = "en"
DEFAULT_LOCALE_DIR = Path(__file__).resolve().parent / "locale"

_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")

_FR_MONTHS = (
    "janv.",
    "févr.",
    "mars",
    "avr.",
    "mai",
    "juin",
    "juil.",
    "août",
    "sept.",
    "oct.",
    "nov.",
    "déc.",
)
_EN_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _flatten_keys(data: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for k, v in data.items():
        full_key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, Mapping):
            flat.update(_flatten_keys(v, full_key))
        else:
            flat[full_key] = str(v)
    return flat


def assert_locale_parity(
    en_catalog: Mapping[str, Any] | Path | None = None,
    fr_catalog: Mapping[str, Any] | Path | None = None,
) -> None:
    """Assert 100% key and interpolation-placeholder parity between ``en`` and ``fr`` catalogs."""
    if en_catalog is None:
        en_catalog = DEFAULT_LOCALE_DIR / "en.json"
    if fr_catalog is None:
        fr_catalog = DEFAULT_LOCALE_DIR / "fr.json"

    if isinstance(en_catalog, Path):
        en_data = json.loads(en_catalog.read_text(encoding="utf-8"))
    else:
        en_data = dict(en_catalog)

    if isinstance(fr_catalog, Path):
        fr_data = json.loads(fr_catalog.read_text(encoding="utf-8"))
    else:
        fr_data = dict(fr_catalog)

    en_flat = _flatten_keys(en_data)
    fr_flat = _flatten_keys(fr_data)

    missing_in_fr = sorted(set(en_flat) - set(fr_flat))
    missing_in_en = sorted(set(fr_flat) - set(en_flat))
    if missing_in_fr or missing_in_en:
        raise AssertionError(
            f"Locale parity violation: missing_in_fr={missing_in_fr}, missing_in_en={missing_in_en}"
        )

    mismatched_placeholders: list[str] = []
    for key in sorted(en_flat):
        en_ph = set(_PLACEHOLDER_RE.findall(en_flat[key]))
        fr_ph = set(_PLACEHOLDER_RE.findall(fr_flat[key]))
        if en_ph != fr_ph:
            mismatched_placeholders.append(
                f"{key}: en={sorted(en_ph)} vs fr={sorted(fr_ph)}"
            )
    if mismatched_placeholders:
        raise AssertionError(
            f"Locale placeholder parity violation: {'; '.join(mismatched_placeholders)}"
        )


class LocaleCatalog:
    """Loads ``locale/{en,fr}.json`` and translates keys with safe interpolation."""

    def __init__(self, locale_dir: str | Path | None = None) -> None:
        self.locale_dir = Path(locale_dir) if locale_dir else DEFAULT_LOCALE_DIR
        self._catalogs: dict[str, dict[str, str]] = {}
        for loc in SUPPORTED_LOCALES:
            path = self.locale_dir / f"{loc}.json"
            if path.exists():
                raw = json.loads(path.read_text(encoding="utf-8"))
                self._catalogs[loc] = _flatten_keys(raw)
            else:
                self._catalogs[loc] = {}

    def t(self, key: str, *, locale: str = DEFAULT_LOCALE, **kwargs: Any) -> str:
        loc = locale if locale in SUPPORTED_LOCALES else DEFAULT_LOCALE
        template = (
            self._catalogs.get(loc, {}).get(key)
            or self._catalogs.get(DEFAULT_LOCALE, {}).get(key)
            or key
        )
        if kwargs:
            try:
                return template.format(**kwargs)
            except (KeyError, ValueError):
                return template
        return template


_DEFAULT_CATALOG = LocaleCatalog()


def t(key: str, *, locale: str = DEFAULT_LOCALE, **kwargs: Any) -> str:
    """Translate ``key`` from the built-in ``platform-ui`` catalog."""
    return _DEFAULT_CATALOG.t(key, locale=locale, **kwargs)


def format_date_locale(value: date | datetime | str, *, locale: str = DEFAULT_LOCALE) -> str:
    """Format a date/datetime in ``en-CA`` or ``fr-CA`` human-readable form."""
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    elif isinstance(value, datetime):
        parsed = value
    else:
        parsed = datetime(value.year, value.month, value.day)

    if locale == "fr":
        month = _FR_MONTHS[parsed.month - 1]
        return f"{parsed.day} {month} {parsed.year}"
    month = _EN_MONTHS[parsed.month - 1]
    return f"{month} {parsed.day}, {parsed.year}"


def format_number_locale(
    value: int | float,
    *,
    locale: str = DEFAULT_LOCALE,
    decimals: int | None = None,
) -> str:
    """Format a number for ``en-CA`` (``1,234.56``) or ``fr-CA`` (``1 234,56``)."""
    if decimals is not None:
        formatted = f"{value:,.{decimals}f}"
    elif isinstance(value, float):
        formatted = f"{value:,.2f}"
    else:
        formatted = f"{value:,d}"

    if locale == "fr":
        return formatted.replace(",", "\u00a0").replace(".", ",")
    return formatted


def format_percent_locale(
    value: int | float,
    *,
    locale: str = DEFAULT_LOCALE,
    decimals: int = 1,
) -> str:
    """Format a percentage value cleanly in ``en-CA`` or ``fr-CA``."""
    num = format_number_locale(float(value), locale=locale, decimals=decimals)
    return f"{num} %" if locale == "fr" else f"{num}%"


def format_table_title(full_name: str) -> str:
    """Convert a dotted identifier (e.g. ``catalog.schema.table_name``) into a readable title."""
    short = (full_name or "").rsplit(".", 1)[-1].replace("_", " ").strip()
    return short.capitalize() if short else full_name


__all__ = [
    "DEFAULT_LOCALE",
    "DEFAULT_LOCALE_DIR",
    "LocaleCatalog",
    "SUPPORTED_LOCALES",
    "assert_locale_parity",
    "format_date_locale",
    "format_number_locale",
    "format_percent_locale",
    "format_table_title",
    "t",
]
