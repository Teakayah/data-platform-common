"""Reusable Streamlit chrome: header, footer, MSAL/persona sign-in, confirmation modal, status card."""

from __future__ import annotations

import html as _html
from base64 import b64encode
from typing import Any, Callable, Mapping, Sequence

import streamlit as st
import streamlit.components.v1 as components

from platform_ui.i18n import t
from platform_ui.theme import (
    DEFAULT_BRAND_PROFILE,
    ThemePreferences,
    get_theme_mode,
    normalize_brand_profile,
    set_theme_mode,
)
from platform_ui.tokens import ALLOWED_THEME_MODES

LOGO_MARK_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none" height="30" role="img" aria-label="Platform logo">
  <rect x="4.5" y="6.5" width="55" height="51" rx="1" fill="#FAF7F0" stroke="#14110C" stroke-width="1.5"/>
  <line x1="4.5" y1="19" x2="59.5" y2="19" stroke="#14110C" stroke-width="1.25"/>
  <circle cx="11" cy="12.75" r="2.5" fill="#B8362A"/>
  <line x1="10" y1="28" x2="54" y2="28" stroke="#C9C2B4" stroke-width="1.25"/>
  <line x1="10" y1="36" x2="54" y2="36" stroke="#C9C2B4" stroke-width="1.25"/>
  <line x1="10" y1="44" x2="40" y2="44" stroke="#C9C2B4" stroke-width="1.25"/>
</svg>"""

_LOGO_MARK_URL = "data:image/svg+xml;base64," + b64encode(LOGO_MARK_SVG.encode("utf-8")).decode("ascii")
_LOGO_MARK_HTML = f'<img class="platform-default-logo" src="{_LOGO_MARK_URL}" alt="">'

MS_LOGO_SVG = """<svg width="16" height="16" viewBox="0 0 23 23" fill="none" aria-hidden="true">
  <rect x="1" y="1" width="10" height="10" fill="#F25022"/>
  <rect x="12" y="1" width="10" height="10" fill="#7FBA00"/>
  <rect x="1" y="12" width="10" height="10" fill="#00A4EF"/>
  <rect x="12" y="12" width="10" height="10" fill="#FFB900"/>
</svg>"""


def build_header_observer_js(theme_mode: str = "system") -> str:
    """Return guarded single-observer JS using ``window.__platformHeaderObserver``."""
    safe_mode = theme_mode if theme_mode in ALLOWED_THEME_MODES else "system"
    return f"""<script>
(function() {{
  var root = window.parent ? window.parent.document.documentElement : document.documentElement;
  if (root) {{
    root.setAttribute("data-theme", "{safe_mode}");
  }}
  if (window.__platformHeaderObserver) {{
    try {{ window.__platformHeaderObserver.disconnect(); }} catch (e) {{}}
    window.__platformHeaderObserver = null;
  }}
  var target = window.parent ? window.parent.document.body : document.body;
  if (!target || typeof MutationObserver === "undefined") {{
    return;
  }}
  var observer = new MutationObserver(function() {{
    var imgs = target.querySelectorAll("img.platform-brand-logo");
    imgs.forEach(function(img) {{
      if (img.complete && img.naturalWidth === 0) {{
        img.style.display = "none";
        var fb = img.nextElementSibling;
        if (fb && fb.classList.contains("platform-brand-logo-fallback")) {{
          fb.style.display = "inline-flex";
        }}
      }}
    }});
  }});
  observer.observe(target, {{ childList: true, subtree: true }});
  window.__platformHeaderObserver = observer;
}})();
</script>"""


def build_brand_logo_html(
    brand_profile: Mapping[str, Any] | None,
    *,
    locale: str = "en",
) -> str:
    """Render company logo HTML with localized alt text and inline SVG fallback."""
    profile = normalize_brand_profile(brand_profile)
    logo_url = str(profile.get("logo_url") or "").strip()
    if not logo_url or logo_url == "/logo-mark.svg":
        return _LOGO_MARK_HTML

    alt_key = "logo_alt_fr" if locale == "fr" else "logo_alt_en"
    alt_text = str(
        profile.get(alt_key)
        or profile.get("logo_alt_en")
        or profile.get("company_name")
        or t("common.app_title", locale=locale)
    )
    return (
        f'<img src="{_html.escape(logo_url)}" alt="{_html.escape(alt_text)}" '
        f'class="platform-brand-logo" style="height:30px;width:auto;max-width:140px;object-fit:contain;" />'
        f'<span class="platform-brand-logo-fallback" style="display:none;align-items:center;">{_LOGO_MARK_HTML}</span>'
    )


def render_header(
    *,
    app_title: str | None = None,
    brand_profile: Mapping[str, Any] | None = None,
    nav_tabs: Sequence[tuple[str, str]] = (),
    active_tab: str = "",
    companion_link: tuple[str, str] | None = None,
    on_tab_select: Callable[[str], None] | None = None,
    locale: str = "en",
    on_locale_change: Callable[[str], None] | None = None,
    theme_mode: str | None = None,
    on_theme_change: Callable[[str], None] | None = None,
    theme_preferences: ThemePreferences | None = None,
    user_email: str = "",
    user_role: str = "",
    on_sign_out: Callable[[], None] | None = None,
    inject_observer: bool = True,
) -> dict[str, Any]:
    """Render shared editorial header with logo, nav tabs, EN/FR, theme toggle, user badge, and sign-out."""
    profile = normalize_brand_profile(brand_profile or DEFAULT_BRAND_PROFILE)
    resolved_title = app_title or str(profile.get("company_name") or t("common.app_title", locale=locale))
    resolved_theme = theme_mode or get_theme_mode(profile["default_theme_mode"], preferences=theme_preferences)
    logo_html = build_brand_logo_html(profile, locale=locale)

    selected_tab = active_tab
    selected_locale = locale
    selected_theme = resolved_theme
    signed_out = False

    with st.container(key="platform_masthead"):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            st.html(f'<div class="platform-brand">{logo_html}<strong>{_html.escape(resolved_title)}</strong></div>', width="content")
            with st.container(key="platform_header_controls", horizontal=True, width="content", vertical_alignment="center"):
                with st.container(key="platform_language", horizontal=True, width="content", gap=None):
                    for choice in ("en", "fr"):
                        if st.button(
                            t(f"language.{choice}", locale=locale),
                            key=f"platform_lang_{choice}",
                            type="primary" if locale == choice else "secondary",
                            help=t("nav.aria_language_selector", locale=locale),
                        ):
                            selected_locale = choice
                            if on_locale_change is not None:
                                on_locale_change(choice)
                with st.container(key="platform_theme", horizontal=True, width="content", gap=None):
                    for mode in ALLOWED_THEME_MODES:
                        if st.button(
                            t(f"theme.{mode}", locale=locale),
                            key=f"platform_theme_{mode}",
                            type="primary" if resolved_theme == mode else "secondary",
                        ):
                            selected_theme = set_theme_mode(mode, preferences=theme_preferences)
                            if on_theme_change is not None:
                                on_theme_change(mode)
                if user_email:
                    st.html(
                        f'<span class="platform-account" title="{_html.escape(user_email, quote=True)}">'
                        f'{_html.escape(user_role or user_email)}</span>',
                        width="content",
                    )
                    if st.button(t("common.sign_out", locale=locale), key="platform_sign_out"):
                        signed_out = True
                        if on_sign_out is not None:
                            on_sign_out()

        if nav_tabs or companion_link:
            with st.container(key="platform_nav", horizontal=True, gap="small"):
                for tab_id, tab_label in nav_tabs:
                    if st.button(
                        tab_label,
                        key=f"platform_nav_{tab_id}",
                        type="primary" if tab_id == active_tab else "secondary",
                    ):
                        selected_tab = tab_id
                        if on_tab_select is not None:
                            on_tab_select(tab_id)
                if companion_link:
                    st.link_button(*companion_link)

    if inject_observer:
        with st.container(key="platform_logo_fallback"):
            components.html(build_header_observer_js(selected_theme), height=0)

    return {
        "tab": selected_tab,
        "locale": selected_locale,
        "theme_mode": selected_theme,
        "signed_out": signed_out,
    }


def render_footer(*, locale: str = "en", extra_text: str = "") -> None:
    """Render standardized bilingual footer."""
    text = t("footer.copyright", locale=locale)
    if extra_text:
        text = f"{text} · {extra_text}"
    st.html(f'<footer class="platform-footer">{_html.escape(text)}</footer>')


def render_signin_view(
    *,
    locale: str = "en",
    auth_url: str | None = None,
    on_entra_signin: Callable[[], None] | None = None,
    dev_personas: Sequence[Mapping[str, Any]] = (),
    on_persona_signin: Callable[[str], None] | None = None,
    show_heading: bool = True,
) -> str | None:
    """Render Entra ID MSAL sign-in view and optional dev-persona selector."""
    if show_heading:
        st.subheader(t("common.app_title", locale=locale))
    if auth_url:
        st.link_button(t("common.sign_in_entra", locale=locale), auth_url, type="primary")
    elif on_entra_signin and not dev_personas and st.button(
        t("common.sign_in_entra", locale=locale), key="platform_entra_signin", type="primary",
    ):
        on_entra_signin()
        return "entra"

    if dev_personas:
        st.subheader(t("common.dev_personas", locale=locale), anchor=False)
        with st.container(key="platform_personas"):
            for persona in dev_personas:
                pid = str(persona.get("id") or persona.get("token") or "")
                pname = str(persona.get("name") or pid)
                if st.button(
                    t("common.sign_in_as", locale=locale, name=pname),
                    key=f"platform_persona_{pid}",
                    width="stretch",
                ):
                    if on_persona_signin is not None:
                        on_persona_signin(pid)
                    return pid
    return None


def render_confirmation_modal(
    *,
    title: str,
    message: str,
    locale: str = "en",
    key_prefix: str = "platform_confirm",
    on_confirm: Callable[[], None] | None = None,
    on_cancel: Callable[[], None] | None = None,
) -> str | None:
    """Render an inline confirmation dialog card returning ``'confirm'``, ``'cancel'``, or ``None``."""
    st.markdown(
        f'<div class="platform-card" role="dialog" aria-modal="true" '
        f'aria-label="{_html.escape(title)}">'
        f'<h4>{_html.escape(title)}</h4>'
        f'<p>{_html.escape(message)}</p></div>',
        unsafe_allow_html=True,
    )
    c1, c2 = st.columns(2)
    with c1:
        if st.button(t("common.confirm", locale=locale), key=f"{key_prefix}_ok", type="primary"):
            if on_confirm is not None:
                on_confirm()
            return "confirm"
    with c2:
        if st.button(t("common.cancel", locale=locale), key=f"{key_prefix}_cancel"):
            if on_cancel is not None:
                on_cancel()
            return "cancel"
    return None


def render_status_card(
    *,
    status_value: str,
    service_name: str,
    watermark_iso: str | None = None,
    detail: str = "",
    locale: str = "en",
) -> None:
    """Render a standardized service freshness / degraded / unavailable status card."""
    normalized = status_value.strip().lower()
    if normalized not in {"healthy", "degraded", "unavailable"}:
        normalized = "unavailable"
    label = t(f"common.status_{normalized}", locale=locale)
    ts_text = (
        t("common.last_updated", locale=locale, timestamp=watermark_iso)
        if watermark_iso
        else t("common.stale_warning", locale=locale)
    )
    detail_html = f'<p class="platform-status-detail">{_html.escape(detail)}</p>' if detail else ""
    st.html(
        f'<div class="platform-status-card" role="status">'
        f'<div class="platform-status-heading"><h2>{_html.escape(service_name)}</h2>'
        f'<span class="platform-state platform-state-{normalized}">{_html.escape(label)}</span></div>'
        f'<p class="platform-status-time">{_html.escape(ts_text)}</p>'
        f'{detail_html}</div>'
    )


__all__ = [
    "LOGO_MARK_SVG",
    "MS_LOGO_SVG",
    "build_brand_logo_html",
    "build_header_observer_js",
    "render_confirmation_modal",
    "render_footer",
    "render_header",
    "render_signin_view",
    "render_status_card",
]
