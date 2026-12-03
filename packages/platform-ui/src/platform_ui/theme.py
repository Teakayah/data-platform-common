"""Cached Portal branding consumer, Light/Dark/System toggle, and Streamlit CSS variable injector."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Mapping, Protocol

import httpx
import streamlit as st

from platform_ui.tokens import (
    ALLOWED_THEME_MODES,
    DEFAULT_DARK_TOKENS,
    DEFAULT_LIGHT_TOKENS,
    TOKEN_KEYS,
    normalize_tokens,
    sanitize_logo_url,
)

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
FONTS_CSS_PATH = ASSETS_DIR / "fonts.css"
EDITORIAL_CSS_PATH = ASSETS_DIR / "editorial.css"

GOOGLE_FONTS_IMPORT = (
    '@import url("https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,400;9..144,600'
    '&family=Manrope:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap");'
)

DEFAULT_BRAND_PROFILE: dict[str, Any] = {
    "version": 1,
    "company_name": "Data Platform",
    "logo_url": "/logo-mark.svg",
    "logo_alt_en": "Company logo",
    "logo_alt_fr": "Logo de l'entreprise",
    "default_theme_mode": "system",
    "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
    "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    "published_by": "system",
    "published_at": None,
}


def is_airgapped_mode() -> bool:
    """Return True when ``AIRGAPPED_MODE=true`` (uses local ``assets/fonts.css``)."""
    return os.getenv("AIRGAPPED_MODE", "").strip().lower() == "true"


class ThemePreferences(Protocol):
    def load(self) -> str | None: ...
    def save(self, mode: str) -> None: ...


def get_theme_mode(default: str = "system", *, preferences: ThemePreferences | None = None) -> str:
    """Load the signed-in user's saved theme, or use Streamlit session state."""
    mode = (preferences.load() or default) if preferences is not None else st.session_state.get("_platform_theme_mode", default)
    val = str(mode).strip().lower()
    return val if val in ALLOWED_THEME_MODES else "system"


def set_theme_mode(mode: str, *, preferences: ThemePreferences | None = None) -> str:
    """Validate and persist theme mode through the configured preference store."""
    normalized = str(mode or "system").strip().lower()
    if normalized not in ALLOWED_THEME_MODES:
        raise ValueError(f"Invalid theme mode: {mode!r}. Expected one of {ALLOWED_THEME_MODES}.")
    if preferences is not None:
        preferences.save(normalized)
    else:
        st.session_state["_platform_theme_mode"] = normalized
    return normalized


class BrandProfileClient:
    """TTL-cached consumer for Portal ``GET /api/v1/brand/active`` with graceful default fallback."""

    def __init__(
        self,
        portal_base_url: str = "",
        *,
        ttl_seconds: float = 60.0,
        timeout_seconds: float = 3.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.portal_base_url = portal_base_url.rstrip("/")
        self.ttl_seconds = ttl_seconds
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._cached_profile: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    def get_active_profile(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if (
            not force_refresh
            and self._cached_profile is not None
            and (now - self._cached_at) < self.ttl_seconds
        ):
            return dict(self._cached_profile)

        if not self.portal_base_url and self._transport is None:
            return dict(DEFAULT_BRAND_PROFILE)

        url = f"{self.portal_base_url}/api/v1/brand/active" if self.portal_base_url else "/api/v1/brand/active"
        try:
            client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(self.timeout_seconds)}
            if self._transport is not None:
                client_kwargs["transport"] = self._transport
                if not self.portal_base_url:
                    client_kwargs["base_url"] = "http://portal.local"
            with httpx.Client(**client_kwargs) as client:
                resp = client.get(url)
                resp.raise_for_status()
                payload = resp.json()
            normalized = normalize_brand_profile(payload)
            self._cached_profile = normalized
            self._cached_at = time.monotonic()
            return dict(normalized)
        except Exception:
            if self._cached_profile is not None:
                return dict(self._cached_profile)
            return dict(DEFAULT_BRAND_PROFILE)


def normalize_brand_profile(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize and validate an incoming brand profile payload against editorial defaults."""
    if not raw:
        return dict(DEFAULT_BRAND_PROFILE)

    default_mode = str(raw.get("default_theme_mode") or "system").strip().lower()
    if default_mode not in ALLOWED_THEME_MODES:
        default_mode = "system"

    try:
        logo_url = sanitize_logo_url(str(raw.get("logo_url") or DEFAULT_BRAND_PROFILE["logo_url"]))
    except ValueError:
        logo_url = str(DEFAULT_BRAND_PROFILE["logo_url"])

    return {
        "version": int(raw.get("version") or 1),
        "company_name": str(raw.get("company_name") or DEFAULT_BRAND_PROFILE["company_name"]),
        "logo_url": logo_url,
        "logo_alt_en": str(raw.get("logo_alt_en") or DEFAULT_BRAND_PROFILE["logo_alt_en"]),
        "logo_alt_fr": str(raw.get("logo_alt_fr") or DEFAULT_BRAND_PROFILE["logo_alt_fr"]),
        "default_theme_mode": default_mode,
        "light_tokens": normalize_tokens(raw.get("light_tokens"), DEFAULT_LIGHT_TOKENS),
        "dark_tokens": normalize_tokens(raw.get("dark_tokens"), DEFAULT_DARK_TOKENS),
        "published_by": raw.get("published_by"),
        "published_at": raw.get("published_at"),
    }


def _tokens_to_css_vars(tokens: Mapping[str, str]) -> str:
    lines: list[str] = []
    for key in TOKEN_KEYS:
        css_name = "--" + key.replace("_", "-")
        lines.append(f"  {css_name}: {tokens[key]};")
    return "\n".join(lines)


def build_theme_css(
    brand_profile: Mapping[str, Any] | None = None,
    *,
    theme_mode: str = "system",
    airgapped: bool | None = None,
) -> str:
    """Build Editorial Light/Dark CSS variables + font rules (respecting ``AIRGAPPED_MODE=true``)."""
    profile = normalize_brand_profile(brand_profile)
    light_vars = _tokens_to_css_vars(profile["light_tokens"])
    dark_vars = _tokens_to_css_vars(profile["dark_tokens"])

    use_airgapped = is_airgapped_mode() if airgapped is None else airgapped
    if use_airgapped:
        font_block = FONTS_CSS_PATH.read_text(encoding="utf-8")
    else:
        font_block = (
            f"{GOOGLE_FONTS_IMPORT}\n"
            ":root {\n"
            '  --font-display: "Fraunces", Georgia, "Times New Roman", serif;\n'
            '  --font-sans:    "Manrope", -apple-system, "Segoe UI", system-ui, sans-serif;\n'
            '  --font-mono:    "JetBrains Mono", ui-monospace, Menlo, monospace;\n'
            "}\n"
        )

    mode = theme_mode if theme_mode in ALLOWED_THEME_MODES else "system"
    if mode == "dark":
        active_block = f":root {{\n{dark_vars}\n  color-scheme: dark;\n}}"
    elif mode == "light":
        active_block = f":root {{\n{light_vars}\n  color-scheme: light;\n}}"
    else:
        active_block = (
            f":root {{\n{light_vars}\n  color-scheme: light;\n}}\n"
            f"@media (prefers-color-scheme: dark) {{\n"
            f"  :root {{\n{dark_vars}\n  color-scheme: dark;\n  }}\n"
            f"}}"
        )

    return (
        "<style id=\"platform-ui-theme\">\n"
        f"{font_block}\n"
        f"{active_block}\n"
        f":root[data-theme=\"light\"] {{\n{light_vars}\n  color-scheme: light;\n}}\n"
        f":root[data-theme=\"dark\"] {{\n{dark_vars}\n  color-scheme: dark;\n}}\n"
        ".stApp {\n"
        "  background-color: var(--paper);\n"
        "  color: var(--ink);\n"
        "  font-family: var(--font-sans);\n"
        "}\n"
        ".platform-card {\n"
        "  background: var(--paper-deep);\n"
        "  border: 1px solid var(--border-control);\n"
        "  padding: 16px;\n"
        "}\n"
        f"{EDITORIAL_CSS_PATH.read_text(encoding='utf-8')}\n"
        "</style>"
    )


def inject_theme_css(
    brand_profile: Mapping[str, Any] | None = None,
    *,
    theme_mode: str | None = None,
    theme_preferences: ThemePreferences | None = None,
    airgapped: bool | None = None,
) -> str:
    """Inject Editorial CSS variables into the active Streamlit page."""
    profile = normalize_brand_profile(brand_profile or DEFAULT_BRAND_PROFILE)
    resolved_mode = theme_mode or get_theme_mode(profile["default_theme_mode"], preferences=theme_preferences)
    css = build_theme_css(
        profile,
        theme_mode=resolved_mode,
        airgapped=airgapped,
    )
    st.html(css)
    return css


__all__ = [
    "ASSETS_DIR",
    "BrandProfileClient",
    "DEFAULT_BRAND_PROFILE",
    "FONTS_CSS_PATH",
    "build_theme_css",
    "get_theme_mode",
    "inject_theme_css",
    "is_airgapped_mode",
    "normalize_brand_profile",
    "set_theme_mode",
]
