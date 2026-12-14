"""Cached Portal branding consumer, Light/Dark/System toggle, and Streamlit CSS variable injector."""

from __future__ import annotations

import ast
import re
import time
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping

import httpx
import streamlit as st
from platform_core.config import is_airgapped_mode as _core_is_airgapped_mode
from platform_core.http_client import create_sync_client
from platform_core.preferences import ThemePreferences as ThemePreferences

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
    '@import url("https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,300;9..144,400;9..144,500;9..144,600'
    '&family=Manrope:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap");'
)

DEFAULT_BRAND_PROFILE: dict[str, Any] = {
    "version": 1,
    "company_name": "Data Platform",
    "logo_url": "/logo-mark.svg",
    "logo_alt_en": "Company logo",
    "logo_alt_fr": "Logo de l'entreprise",
    "default_theme_mode": "light",
    "light_tokens": dict(DEFAULT_LIGHT_TOKENS),
    "dark_tokens": dict(DEFAULT_DARK_TOKENS),
    "published_by": "system",
    "published_at": None,
}


def is_airgapped_mode() -> bool:
    """Return True when ``AIRGAPPED_MODE=true`` (delegates to ``platform_core.config``)."""
    return _core_is_airgapped_mode()


_THEME_COOKIE_NAME = "platform_theme_mode"


def _normalize_theme_choice(raw: Any) -> str | None:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in ALLOWED_THEME_MODES:
            return val
    return None


def _read_query_param_theme_mode() -> str | None:
    try:
        return _normalize_theme_choice(st.query_params.get("theme"))
    except Exception:
        return None


def _read_cookie_theme_mode() -> str | None:
    try:
        cookies = getattr(st.context, "cookies", None) or {}
        return _normalize_theme_choice(cookies.get(_THEME_COOKIE_NAME))
    except Exception:
        return None


def _read_session_theme() -> tuple[str | None, bool]:
    try:
        mode = _normalize_theme_choice(st.session_state.get("_platform_theme_mode"))
        explicit = bool(st.session_state.get("_platform_theme_explicit"))
        return mode, explicit
    except Exception:
        return None, False


def _write_session_theme(mode: str, *, explicit: bool | None = None) -> None:
    try:
        st.session_state["_platform_theme_mode"] = mode
        if explicit is not None:
            st.session_state["_platform_theme_explicit"] = explicit
    except Exception:
        pass


def get_theme_mode(default: str = "light", *, preferences: ThemePreferences | None = None) -> str:
    """Resolve the signed-in preference, using browser state as a fallback."""
    fallback = _normalize_theme_choice(default) or "light"
    session_mode, is_explicit = _read_session_theme()
    saved_mode = _normalize_theme_choice(preferences.load()) if preferences is not None else None
    cookie_mode = _read_cookie_theme_mode()
    qp_mode = _read_query_param_theme_mode()
    if saved_mode is not None:
        _write_session_theme(saved_mode, explicit=False)
        try:
            st.session_state["_platform_theme_sync_cookie"] = saved_mode != cookie_mode
            st.session_state["_platform_theme_qp_applied"] = qp_mode
        except Exception:
            pass
        return saved_mode
    if is_explicit and session_mode is not None:
        if preferences is not None:
            preferences.save(session_mode)
        return session_mode

    if qp_mode is not None:
        try:
            applied = _normalize_theme_choice(st.session_state.get("_platform_theme_qp_applied"))
        except Exception:
            applied = None
        if applied != qp_mode:
            try:
                st.session_state["_platform_theme_qp_applied"] = qp_mode
            except Exception:
                pass
            _write_session_theme(qp_mode, explicit=False)
            return qp_mode
    return session_mode or cookie_mode or fallback


def set_theme_mode(mode: str, *, preferences: ThemePreferences | None = None) -> str:
    """Validate and persist theme mode across session state, query param, and optional preference store."""
    normalized = _normalize_theme_choice(mode)
    if normalized is None:
        raise ValueError(f"Invalid theme mode: {mode!r}. Expected one of {ALLOWED_THEME_MODES}.")
    _write_session_theme(normalized, explicit=True)
    try:
        if "theme" in st.query_params:
            st.query_params["theme"] = normalized
        st.session_state["_platform_theme_qp_applied"] = normalized
    except Exception:
        pass
    if preferences is not None:
        preferences.save(normalized)
    return normalized


@lru_cache(maxsize=16)
def _read_css_file(path_str: str) -> str:
    """Cache static CSS assets in memory to avoid synchronous disk I/O per Streamlit rerun."""
    return Path(path_str).read_text(encoding="utf-8")


class BrandProfileClient:
    """TTL-cached consumer for Portal ``GET /api/v1/brand/active`` with graceful default fallback."""

    def __init__(
        self,
        portal_base_url: str = "",
        *,
        ttl_seconds: float = 60.0,
        error_ttl_seconds: float = 15.0,
        timeout_seconds: float = 3.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.portal_base_url = portal_base_url.rstrip("/")
        self.ttl_seconds = ttl_seconds
        self.error_ttl_seconds = error_ttl_seconds
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._cached_profile: dict[str, Any] | None = None
        self._cached_at: float = 0.0
        self._failed_until: float = 0.0

    def get_active_profile(self, *, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        if (
            not force_refresh
            and self._cached_profile is not None
            and (now - self._cached_at) < self.ttl_seconds
        ):
            return dict(self._cached_profile)
        if not force_refresh and now < self._failed_until:
            return dict(self._cached_profile or DEFAULT_BRAND_PROFILE)

        if not self.portal_base_url and self._transport is None:
            return dict(DEFAULT_BRAND_PROFILE)

        url = f"{self.portal_base_url}/api/v1/brand/active" if self.portal_base_url else "/api/v1/brand/active"
        try:
            base_url = "" if self.portal_base_url or self._transport is None else "http://portal.local"
            with create_sync_client(
                base_url=base_url,
                timeout=self.timeout_seconds,
                transport=self._transport,
            ) as client:
                resp = client.get(url)
                resp.raise_for_status()
                payload = resp.json()
            normalized = normalize_brand_profile(payload)
            self._cached_profile = normalized
            self._cached_at = time.monotonic()
            self._failed_until = 0.0
            return dict(normalized)
        except Exception:
            if self.error_ttl_seconds > 0:
                self._failed_until = time.monotonic() + self.error_ttl_seconds
            if self._cached_profile is not None:
                return dict(self._cached_profile)
            return dict(DEFAULT_BRAND_PROFILE)


def normalize_brand_profile(raw: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalize and validate an incoming brand profile payload against editorial defaults."""
    if not raw:
        return dict(DEFAULT_BRAND_PROFILE)

    default_mode = str(raw.get("default_theme_mode") or "light").strip().lower()
    if default_mode not in ALLOWED_THEME_MODES:
        default_mode = "light"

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
    lines.extend(
        (
            f"  --background-color: {tokens['paper']};",
            f"  --secondary-background-color: {tokens['paper_deep']};",
            f"  --text-color: {tokens['ink']};",
            f"  --primary-color: {tokens['accent']};",
        )
    )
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
        font_block = _read_css_file(str(FONTS_CSS_PATH))
    else:
        font_block = (
            f"{GOOGLE_FONTS_IMPORT}\n"
            ":root {\n"
            '  --font-display: "Fraunces", Georgia, "Times New Roman", serif;\n'
            '  --font-sans:    "Manrope", -apple-system, "Segoe UI", system-ui, sans-serif;\n'
            '  --font-mono:    "JetBrains Mono", ui-monospace, Menlo, monospace;\n'
            "}\n"
        )

    mode = theme_mode if theme_mode in ALLOWED_THEME_MODES else "light"
    if mode == "dark":
        theme_blocks = (
            f":root, :root[data-theme=\"dark\"] {{\n{dark_vars}\n  color-scheme: dark;\n}}\n"
            f":root[data-theme=\"light\"] {{\n{light_vars}\n  color-scheme: light;\n}}"
        )
    elif mode == "light":
        theme_blocks = (
            f":root, :root[data-theme=\"light\"] {{\n{light_vars}\n  color-scheme: light;\n}}\n"
            f":root[data-theme=\"dark\"] {{\n{dark_vars}\n  color-scheme: dark;\n}}"
        )
    else:
        theme_blocks = (
            f":root, :root[data-theme=\"system\"] {{\n{light_vars}\n  color-scheme: light;\n}}\n"
            f"@media (prefers-color-scheme: dark) {{\n"
            f"  :root, :root[data-theme=\"system\"] {{\n{dark_vars}\n  color-scheme: dark;\n  }}\n"
            f"}}\n"
            f":root[data-theme=\"light\"] {{\n{light_vars}\n  color-scheme: light;\n}}\n"
            f":root[data-theme=\"dark\"] {{\n{dark_vars}\n  color-scheme: dark;\n}}"
        )

    return (
        "<style id=\"platform-ui-theme\">\n"
        f"{font_block}\n"
        f"{theme_blocks}\n"
        ".stApp {\n"
        "  background-color: var(--paper);\n"
        "  color: var(--ink);\n"
        "  font-family: var(--font-sans);\n"
        "}\n"
        ".platform-card {\n"
        "  background: var(--paper-deep);\n"
        "  border: 1px solid var(--ink-10);\n"
        "  border-top: 2px solid var(--ink);\n"
        "  border-radius: 0;\n"
        "  padding: 16px;\n"
        "}\n"
        f"{_read_css_file(str(EDITORIAL_CSS_PATH))}\n"
        "</style>"
    )


def inject_theme_css(
    brand_profile: Mapping[str, Any] | None = None,
    *,
    theme_mode: str | None = None,
    theme_preferences: ThemePreferences | None = None,
    airgapped: bool | None = None,
    app_stylesheet: Path | None = None,
) -> str:
    """Mount the validated brand theme and an optional bundled app stylesheet."""
    profile = normalize_brand_profile(brand_profile or DEFAULT_BRAND_PROFILE)
    resolved_mode = theme_mode or get_theme_mode(profile["default_theme_mode"], preferences=theme_preferences)
    css = build_theme_css(
        profile,
        theme_mode=resolved_mode,
        airgapped=airgapped,
    )
    if app_stylesheet is not None:
        css = f'{css}\n<style>{_read_css_file(str(app_stylesheet))}</style>'
    # Streamlit's st.html sanitizer strips style tags in the pinned frontend.
    # This Markdown contains only bundled CSS and normalized theme color tokens.
    with st.container(key="platform_theme_styles"):
        st.markdown(css, unsafe_allow_html=True)
    return css


_PORTAL_ROOTS = (
    '[data-testid="stDialog"]',
    '[data-testid="stToast"]',
    '[data-baseweb="popover"]',
    '[data-baseweb="menu"]',
    '[data-testid="stTooltipContent"]',
)
_CSS_RULE_RE = re.compile(r"([^{}@]+)\{([^{}]*)\}")

# Maps Streamlit widget method names -> (CSS selector fragment, needs dialog scope, needs bg/fg tokens).
WIDGET_CSS_TARGETS: dict[str, tuple[str, bool, bool]] = {
    "button": ('[data-testid="stButton"]', True, True),
    "download_button": ('[data-testid="stDownloadButton"]', True, True),
    "link_button": ('[data-testid="stLinkButton"]', True, True),
    "form_submit_button": ('[data-testid="stFormSubmitButton"]', True, True),
    "text_input": ('[data-baseweb="input"]', True, True),
    "text_area": ('[data-baseweb="textarea"]', True, True),
    "number_input": ('[data-testid="stNumberInput"]', True, True),
    "selectbox": ('[data-baseweb="select"]', True, True),
    "multiselect": ('[data-baseweb="select"]', True, True),
    "checkbox": ('[data-testid="stCheckbox"]', True, True),
    "toggle": ('label[data-baseweb="checkbox"]', True, True),
    "file_uploader": ('[data-testid="stFileUploaderDropzone"]', True, True),
    "color_picker": ('[data-testid="stColorPicker"]', True, True),
    "tabs": ('[data-baseweb="tab-list"]', True, False),
    "expander": ('[data-testid="stExpander"]', True, True),
    "dataframe": ('[data-testid="stDataFrame"]', True, False),
    "dialog": ('[data-testid="stDialog"] [role="dialog"]', False, True),
    "toast": ('[data-testid="stToast"]', False, True),
    "popover": ('[data-baseweb="popover"]', False, True),
    "form": ('[data-testid="stForm"]', True, True),
    "info": ('[data-testid="stAlert"]', True, True),
    "warning": ('[data-testid="stAlert"]', True, True),
    "error": ('[data-testid="stAlert"]', True, True),
    "success": ('[data-testid="stAlert"]', True, True),
}

_DISCOVERABLE_WIDGETS = frozenset(WIDGET_CSS_TARGETS) | frozenset(
    {"radio", "slider", "select_slider", "date_input", "time_input", "data_editor", "segmented_control", "pills"}
)


def discover_streamlit_widgets(paths: Sequence[Path | str]) -> set[str]:
    """Scan Python files/directories via AST and return all Streamlit widget methods called."""
    found: set[str] = set()
    py_files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_file() and p.suffix == ".py":
            py_files.append(p)
        elif p.is_dir():
            py_files.extend(f for f in p.rglob("*.py") if "__pycache__" not in f.parts)
    for file_path in py_files:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr in _DISCOVERABLE_WIDGETS:
                    found.add(node.func.attr)
    return found


def _audit_portal_surfaces(decl_by_selector: list[tuple[str, str]]) -> list[str]:
    """Verify React portal selectors and control rules escape ``.stApp`` trapping."""
    violations: list[str] = []
    for sel, _body in decl_by_selector:
        for portal_root in _PORTAL_ROOTS:
            if portal_root in sel and re.search(rf"\.stApp\s+{re.escape(portal_root)}", sel):
                violations.append(f"Portal selector trapped inside .stApp: {sel}")

    for portal_sel, label, fg_pat in (
        ('[data-testid="stDialog"] [role="dialog"]', "stDialog surface", r"var\(--ink"),
        ('[data-testid="stToast"]', "stToast surface", r"var\(--ink"),
        ('[data-baseweb="popover"]', "BaseWeb popover surface", r"var\(--ink"),
        ('[data-testid="stTooltipContent"]', "Tooltip surface", r"var\(--(?:paper|ink)"),
    ):
        bodies = [
            body
            for sel, body in decl_by_selector
            if portal_sel in sel and not re.search(rf"\.stApp\s+{re.escape(portal_sel)}", sel)
        ]
        combined = "\n".join(bodies)
        has_bg = bool(re.search(r"\bbackground(?:-color)?\s*:\s*var\(--(?:paper|ink)", combined))
        has_fg = bool(re.search(rf"(?:^|[;\s])color\s*:\s*{fg_pat}", combined))
        if not (has_bg and has_fg):
            violations.append(f"{label} ({portal_sel}) must set explicit token background and foreground color.")

    for control_sel in ('[data-testid="stCaptionContainer"]', '[data-testid="stMarkdownContainer"] a'):
        covered = any(
            control_sel in sel and ('[data-testid="stDialog"]' in sel or ".stApp" not in sel)
            for sel, _body in decl_by_selector
        )
        if not covered:
            violations.append(f"Control rule {control_sel} is not scoped to [data-testid=\"stDialog\"] portals.")
    return violations


def _audit_widget_coverage(
    decl_by_selector: list[tuple[str, str]],
    required_widgets: Sequence[str] | set[str] | None,
) -> list[str]:
    """Verify required Streamlit widgets have shared WCAG background/foreground rules."""
    violations: list[str] = []
    widgets_to_check = (
        sorted(set(required_widgets))
        if required_widgets is not None
        else ["button", "download_button", "link_button", "form_submit_button", "text_area", "dialog", "toast"]
    )
    for widget in widgets_to_check:
        spec = WIDGET_CSS_TARGETS.get(widget)
        if spec is None:
            violations.append(f"Unmapped Streamlit widget '{widget}' has no WCAG CSS rule mapping.")
            continue
        target_sel, needs_dialog_scope, needs_bg_fg = spec
        matching = [
            (sel, body)
            for sel, body in decl_by_selector
            if target_sel in sel
            and not re.search(rf"\.stApp\s+{re.escape(target_sel)}", sel)
            and (not needs_dialog_scope or '[data-testid="stDialog"]' in sel or ".stApp" not in sel)
        ]
        if not matching:
            violations.append(f"Widget '{widget}' ({target_sel}) lacks explicit shared CSS coverage.")
            continue
        if needs_bg_fg:
            combined = "\n".join(body for _sel, body in matching)
            has_bg = bool(re.search(r"\bbackground(?:-color)?\s*:\s*var\(--", combined))
            has_fg = bool(re.search(r"(?:^|[;\s])color\s*:\s*var\(--", combined))
            if not (has_bg and has_fg):
                violations.append(f"Widget '{widget}' ({target_sel}) lacks explicit background and foreground color tokens.")
    return violations


def audit_theme_css_wcag(
    css: str,
    *,
    required_widgets: Sequence[str] | set[str] | None = None,
) -> list[str]:
    """Audit emitted CSS so React portals, root vars, and all active Streamlit widgets pass WCAG."""
    stripped = re.sub(r"/\*.*?\*/", "", css or "", flags=re.S)
    violations: list[str] = []
    decl_by_selector: list[tuple[str, str]] = [
        (sel.strip(), body.strip()) for sel, body in _CSS_RULE_RE.findall(stripped)
    ]
    for root_var in ("--background-color", "--secondary-background-color", "--text-color", "--primary-color"):
        if f"{root_var}:" not in stripped:
            violations.append(f"Root Streamlit theme variable missing: {root_var}")
    violations.extend(_audit_portal_surfaces(decl_by_selector))
    violations.extend(_audit_widget_coverage(decl_by_selector, required_widgets))
    return violations


@st.cache_resource
def get_cached_brand_client(
    portal_base_url: str = "",
    ttl_seconds: float = 30.0,
) -> BrandProfileClient:
    """Return a shared TTL-cached ``BrandProfileClient`` across Streamlit reruns."""
    return BrandProfileClient(portal_base_url, ttl_seconds=ttl_seconds)


__all__ = [
    "ASSETS_DIR",
    "BrandProfileClient",
    "DEFAULT_BRAND_PROFILE",
    "FONTS_CSS_PATH",
    "WIDGET_CSS_TARGETS",
    "audit_theme_css_wcag",
    "build_theme_css",
    "discover_streamlit_widgets",
    "get_cached_brand_client",
    "get_theme_mode",
    "inject_theme_css",
    "is_airgapped_mode",
    "normalize_brand_profile",
    "set_theme_mode",
]
