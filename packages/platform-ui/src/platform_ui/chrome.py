"""Reusable Streamlit chrome: header, footer, MSAL/persona sign-in, confirmation modal, status card."""

from __future__ import annotations

import html as _html
import json as _json
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import streamlit as st
from platform_core.auth import safe_external_href

from platform_ui.components import render_badge_row, render_eyebrow
from platform_ui.i18n import t
from platform_ui.icons import build_wordmark_svg, inline_icon_svg, material_icon
from platform_ui.theme import (
    DEFAULT_BRAND_PROFILE,
    ThemePreferences,
    get_theme_mode,
    normalize_brand_profile,
    set_theme_mode,
)
from platform_ui.tokens import ALLOWED_THEME_MODES

LOGO_MARK_SVG = """<svg class="platform-default-logo" xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none" height="30" role="img" aria-label="Platform logo">
  <rect x="4.5" y="6.5" width="55" height="51" rx="1" fill="#FAF7F0" stroke="#14110C" stroke-width="1.5"/>
  <line x1="4.5" y1="19" x2="59.5" y2="19" stroke="#14110C" stroke-width="1.25"/>
  <circle cx="11" cy="12.75" r="2.5" fill="#B8362A"/>
  <line x1="10" y1="28" x2="54" y2="28" stroke="#C9C2B4" stroke-width="1.25"/>
  <line x1="10" y1="36" x2="54" y2="36" stroke="#C9C2B4" stroke-width="1.25"/>
  <line x1="10" y1="44" x2="40" y2="44" stroke="#C9C2B4" stroke-width="1.25"/>
</svg>"""

MS_LOGO_SVG = """<svg width="16" height="16" viewBox="0 0 23 23" fill="none" aria-hidden="true">
  <rect x="1" y="1" width="10" height="10" fill="#F25022"/>
  <rect x="12" y="1" width="10" height="10" fill="#7FBA00"/>
  <rect x="1" y="12" width="10" height="10" fill="#00A4EF"/>
  <rect x="12" y="12" width="10" height="10" fill="#FFB900"/>
</svg>"""


def build_header_observer_js(
    theme_mode: str = "system",
    *,
    locale: str = "en",
    page_title: str | None = None,
    enable_search_shortcut: bool = True,
) -> str:
    """Return guarded single-observer JS syncing theme, ``<html lang>``, title, ``⌘K`` shortcut, and logos."""
    safe_mode = theme_mode if theme_mode in ALLOWED_THEME_MODES else "system"
    safe_locale = "fr" if str(locale).strip().lower() == "fr" else "en"
    title_stmt = (
        f"if (parentDoc) {{ parentDoc.title = {_json.dumps(str(page_title))}; }}\n"
        if page_title
        else ""
    )
    shortcut_stmt = (
        """
  if (window.__platformSearchKeydown && parentDoc) {
    try { parentDoc.removeEventListener("keydown", window.__platformSearchKeydown); } catch (e) {}
    window.__platformSearchKeydown = null;
  }
  if (parentDoc) {
    var onKeyDown = function(e) {
      if ((e.metaKey || e.ctrlKey) && (e.key || "").toLowerCase() === "k") {
        if (parentDoc.querySelector('[role="dialog"], dialog[open]')) { return; }
        var searchInput = parentDoc.querySelector('.st-key-portal_search_filters input, .st-key-portal_hero input');
        if (searchInput) {
          e.preventDefault();
          searchInput.focus();
          return;
        }
        var navBtn = parentDoc.querySelector('.st-key-platform_nav_search button');
        if (navBtn) {
          e.preventDefault();
          navBtn.click();
        }
      }
    };
    parentDoc.addEventListener("keydown", onKeyDown);
    window.__platformSearchKeydown = onKeyDown;
  }
"""
        if enable_search_shortcut
        else ""
    )
    return f"""<script>
(function() {{
  var parentDoc = document;
  try {{ if (window.parent && window.parent.document) {{ parentDoc = window.parent.document; }} }} catch (e) {{}}
  var root = parentDoc ? parentDoc.documentElement : document.documentElement;
  if (root) {{
    root.setAttribute("data-theme", "{safe_mode}");
    root.setAttribute("lang", "{safe_locale}");
  }}
  try {{ if (parentDoc) {{ parentDoc.cookie = "platform_theme_mode={safe_mode}; path=/; SameSite=Lax; max-age=31536000"; }} }} catch (e) {{}}
  {title_stmt}
  {shortcut_stmt}
  if (window.__platformHeaderObserver) {{
    try {{ window.__platformHeaderObserver.disconnect(); }} catch (e) {{}}
    window.__platformHeaderObserver = null;
  }}
  var target = parentDoc ? parentDoc.body : document.body;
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


def build_background_stage_html() -> str:
    """Return fixed calm paper atmosphere matching Data Dictionary (subtle paper grain only)."""
    return '<div class="platform-bg-stage" aria-hidden="true"><div class="platform-paper-grain"></div></div>'


def build_brand_logo_html(
    brand_profile: Mapping[str, Any] | None,
    *,
    locale: str = "en",
) -> str:
    """Render company logo HTML with localized alt text and inline SVG fallback."""
    profile = normalize_brand_profile(brand_profile)
    logo_url = str(profile.get("logo_url") or "").strip()
    if not logo_url or logo_url == "/logo-mark.svg":
        return LOGO_MARK_SVG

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
        f'<span class="platform-brand-logo-fallback" style="display:none;align-items:center;">{LOGO_MARK_SVG}</span>'
    )


def render_header(
    *,
    app_title: str | None = None,
    brand_profile: Mapping[str, Any] | None = None,
    brand_badge: str = "",
    nav_tabs: Sequence[tuple[str, str]] = (),
    nav_icons: Mapping[str, str] | None = None,
    show_nav_indices: bool = False,
    active_tab: str = "",
    companion_link: tuple[str, str] | None = None,
    companion_before_admin: bool = False,
    on_tab_select: Callable[[str], None] | None = None,
    on_brand_click: Callable[[], None] | None = None,
    locale: str = "en",
    on_locale_change: Callable[[str], None] | None = None,
    theme_mode: str | None = None,
    on_theme_change: Callable[[str], None] | None = None,
    theme_preferences: ThemePreferences | None = None,
    user_email: str = "",
    user_role: str = "",
    user_name: str = "",
    user_department: str = "",
    on_sign_out: Callable[[], None] | None = None,
    page_title: str | None = None,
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
    badge_html_str = (
        f'<span class="platform-brand-pill">{_html.escape(brand_badge)}</span>' if brand_badge else ""
    )

    with st.container(key="platform_masthead"):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            if on_brand_click is not None:
                with st.container(key="platform_brand_btn", horizontal=True, width="content", vertical_alignment="center"):
                    st.html(f'<div class="platform-brand-logo-wrap">{logo_html}</div>', width="content")
                    if st.button(resolved_title, key="platform_brand_home_btn"):
                        selected_tab = "overview"
                        on_brand_click()
                    if badge_html_str:
                        st.html(badge_html_str, width="content")
            else:
                st.html(
                    f'<div class="platform-brand">{logo_html}<strong>{_html.escape(resolved_title)}</strong>{badge_html_str}</div>',
                    width="content",
                )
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
                if user_email or user_name:
                    dept_badge = (
                        f'<span class="platform-badge platform-badge-info">{_html.escape(user_department)}</span> '
                        if user_department
                        else ""
                    )
                    account_text = user_name or user_role or user_email
                    st.html(
                        f'<span class="platform-account-group" title="{_html.escape(user_email, quote=True)}">'
                        f'{dept_badge}<span class="platform-account">{_html.escape(account_text)}</span></span>',
                        width="content",
                    )
                    if st.button(
                        t("common.sign_out", locale=locale),
                        key="platform_sign_out",
                        icon=material_icon("logout"),
                    ):
                        signed_out = True
                        try:
                            st.session_state["_platform_theme_explicit"] = False
                        except Exception:
                            pass
                        if on_sign_out is not None:
                            on_sign_out()

        if nav_tabs or companion_link:
            def _render_nav_items() -> None:
                nonlocal selected_tab
                safe_companion_url = safe_external_href(companion_link[1]) if companion_link else None
                admin_split = companion_before_admin and any(tid == "admin" for tid, _ in nav_tabs)
                before_admin = [(tid, lbl) for tid, lbl in nav_tabs if not admin_split or tid != "admin"]
                admin_only = [(tid, lbl) for tid, lbl in nav_tabs if admin_split and tid == "admin"]

                for tab_id, tab_label in before_admin:
                    icon_token = material_icon(nav_icons[tab_id]) if nav_icons and tab_id in nav_icons else None
                    if st.button(
                        tab_label,
                        key=f"platform_nav_{tab_id}",
                        type="primary" if tab_id == active_tab else "secondary",
                        icon=icon_token,
                    ):
                        selected_tab = tab_id
                        if on_tab_select is not None:
                            on_tab_select(tab_id)
                if companion_link and safe_companion_url:
                    st.link_button(
                        companion_link[0],
                        safe_companion_url,
                        icon=material_icon("external"),
                    )
                for tab_id, tab_label in admin_only:
                    icon_token = material_icon(nav_icons[tab_id]) if nav_icons and tab_id in nav_icons else None
                    if st.button(
                        tab_label,
                        key=f"platform_nav_{tab_id}",
                        type="primary" if tab_id == active_tab else "secondary",
                        icon=icon_token,
                    ):
                        selected_tab = tab_id
                        if on_tab_select is not None:
                            on_tab_select(tab_id)

            if show_nav_indices:
                with st.container(key="platform_nav_numbered"):
                    with st.container(key="platform_nav", horizontal=True, gap="small"):
                        _render_nav_items()
            else:
                with st.container(key="platform_nav", horizontal=True, gap="small"):
                    _render_nav_items()

    if inject_observer:
        with st.container(key="platform_bg_stage_wrap"):
            st.html(build_background_stage_html())
        with st.container(key="platform_logo_fallback"):
            st.html(
                build_header_observer_js(selected_theme, locale=selected_locale, page_title=page_title),
                unsafe_allow_javascript=True,
            )

    return {
        "tab": selected_tab,
        "locale": selected_locale,
        "theme_mode": selected_theme,
        "signed_out": signed_out,
    }


def render_footer(
    *,
    locale: str = "en",
    extra_text: str = "",
    companion_label: str = "",
    companion_name: str = "",
    companion_url: str = "",
) -> None:
    """Render standardized bilingual footer with optional companion Data Dictionary link."""
    text = t("footer.copyright", locale=locale)
    if extra_text:
        text = f"{text} · {extra_text}"
    safe_url = safe_external_href(companion_url) if companion_url else None
    right_html = ""
    if companion_name:
        label_prefix = f"{_html.escape(companion_label)} " if companion_label else ""
        if safe_url:
            ext_icon = inline_icon_svg("external", size=12)
            right_html = (
                f'<span class="platform-footer-companion">{label_prefix}'
                f'<a href="{_html.escape(safe_url, quote=True)}" target="_blank" rel="noopener noreferrer">'
                f"{_html.escape(companion_name)}{ext_icon}</a></span>"
            )
        else:
            right_html = f'<span class="platform-footer-companion">{label_prefix}{_html.escape(companion_name)}</span>'
    st.html(
        '<footer class="platform-footer">'
        '<div class="platform-footer-inner">'
        f"<span>{_html.escape(text)}</span>"
        f"{right_html}"
        "</div>"
        "</footer>"
    )


def render_signin_view(
    *,
    locale: str = "en",
    auth_url: str | None = None,
    on_entra_signin: Callable[[], None] | None = None,
    dev_personas: Sequence[Mapping[str, Any]] = (),
    on_persona_signin: Callable[[str], None] | None = None,
    show_heading: bool = True,
    entra_label: str | None = None,
    dev_personas_label: str | None = None,
) -> str | None:
    """Render Entra ID MSAL sign-in view and optional dev-persona selector."""
    if show_heading:
        st.subheader(t("common.app_title", locale=locale))
    sso_text = entra_label or t("common.sign_in_entra", locale=locale)
    safe_auth = safe_external_href(auth_url) if auth_url else None
    if safe_auth:
        st.html(
            f'<a href="{_html.escape(safe_auth, quote=True)}" target="_self" class="platform-sso-btn">'
            f"{MS_LOGO_SVG}<span>{_html.escape(sso_text)}</span></a>"
        )
    elif on_entra_signin is not None:
        st.html(f'<div class="platform-sso-brand">{MS_LOGO_SVG}<span>Microsoft Entra ID</span></div>')
        if st.button(
            sso_text,
            key="platform_entra_signin",
            type="primary",
            icon=material_icon("login"),
            width="stretch",
        ):
            on_entra_signin()
            return "entra"

    if dev_personas:
        st.subheader(dev_personas_label or t("common.dev_personas", locale=locale), anchor=False)
        with st.container(key="platform_personas"):
            for persona in dev_personas:
                pid = str(persona.get("id") or persona.get("token") or "")
                pname = str(persona.get("name") or pid)
                plabel = str(persona.get("label") or "")
                pdept = str(persona.get("department") or "")
                pdesc = str(persona.get("description") or "")
                btn_label = (
                    f"{pname} · {plabel}"
                    if plabel
                    else t("common.sign_in_as", locale=locale, name=pname)
                )
                clicked = st.button(
                    btn_label,
                    key=f"platform_persona_{pid}",
                    icon=material_icon("arrow"),
                    width="stretch",
                )
                if pdept or pdesc:
                    meta_line = f"{pdept} — {pdesc}" if (pdept and pdesc) else (pdept or pdesc)
                    st.caption(meta_line)
                if clicked:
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


def append_theme_query_param(url: str | None, theme_mode: str | None) -> str | None:
    """Append ``?theme=light|dark`` to an outbound companion URL if not already present."""
    if not url or theme_mode not in ("light", "dark"):
        return url
    parsed = urlsplit(str(url))
    params = parse_qsl(parsed.query, keep_blank_values=True)
    if any(k == "theme" for k, _ in params):
        return url
    params.append(("theme", str(theme_mode)))
    return urlunsplit(parsed._replace(query=urlencode(params)))


def build_brand_hero_mark_html(
    brand_profile: Mapping[str, Any] | None,
    *,
    title: str,
    locale: str = "en",
) -> str:
    """Return escaped HTML for the sign-in hero brand mark (custom uploaded logo or wordmark SVG)."""
    if brand_profile:
        logo_url = str(brand_profile.get("logo_url") or "").strip()
        if logo_url and logo_url != "/logo-mark.svg" and (
            logo_url.startswith("/") or logo_url.startswith("http")
        ):
            alt_key = "logo_alt_fr" if locale == "fr" else "logo_alt_en"
            alt_text = str(brand_profile.get(alt_key) or brand_profile.get("logo_alt_en") or title)
            return (
                f'<img src="{_html.escape(logo_url, quote=True)}" alt="{_html.escape(alt_text, quote=True)}" '
                'style="height:44px;max-width:240px;object-fit:contain;margin-bottom:16px;" />'
            )
    return build_wordmark_svg(title)


def render_brand_hero_mark(
    brand_profile: Mapping[str, Any] | None,
    *,
    title: str,
    locale: str = "en",
) -> None:
    """Render the sign-in hero brand mark (custom logo image or fallback wordmark SVG)."""
    st.html(build_brand_hero_mark_html(brand_profile, title=title, locale=locale))


def render_signin_hero(
    brand_profile: Mapping[str, Any] | None,
    *,
    title: str,
    eyebrow: str,
    headline: str,
    subcopy: str,
    badges: Sequence[str | Mapping[str, Any]] = (),
    locale: str = "en",
    container_key: str = "platform_signin_intro",
) -> None:
    """Render the shared editorial sign-in hero intro column with brand mark, eyebrow, title, and badges."""
    with st.container(key=container_key):
        render_brand_hero_mark(brand_profile, title=title, locale=locale)
        render_eyebrow(eyebrow)
        st.title(headline, anchor=False)
        st.write(subcopy)
        if badges:
            render_badge_row(badges)


__all__ = [
    "LOGO_MARK_SVG",
    "MS_LOGO_SVG",
    "append_theme_query_param",
    "build_background_stage_html",
    "build_brand_hero_mark_html",
    "build_brand_logo_html",
    "build_header_observer_js",
    "render_brand_hero_mark",
    "render_confirmation_modal",
    "render_footer",
    "render_header",
    "render_signin_hero",
    "render_signin_view",
    "render_status_card",
]
