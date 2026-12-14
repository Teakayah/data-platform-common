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
from platform_ui.icons import (
    LOGO_MARK_RAW_SVG,
    build_wordmark_svg,
    inline_icon_svg,
    material_icon,
    svg_to_data_uri,
)
from platform_ui.theme import (
    DEFAULT_BRAND_PROFILE,
    ThemePreferences,
    get_theme_mode,
    normalize_brand_profile,
    set_theme_mode,
)
from platform_ui.tokens import ALLOWED_THEME_MODES, THEME_SELECTOR_MODES, sanitize_logo_url

_JS_ESCAPE_TABLE = str.maketrans(
    {
        "<": "\\u003c",
        ">": "\\u003e",
        "&": "\\u0026",
        "\u2028": "\\u2028",
        "\u2029": "\\u2029",
    }
)


def _safe_js_json(value: Any) -> str:
    """Serialize ``value`` as JSON safe for inline HTML ``<script>`` blocks."""
    return _json.dumps(value).translate(_JS_ESCAPE_TABLE)

MS_LOGO_RAW_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 23 23" fill="none">
  <rect x="1" y="1" width="10" height="10" fill="#F25022"/>
  <rect x="12" y="1" width="10" height="10" fill="#7FBA00"/>
  <rect x="1" y="12" width="10" height="10" fill="#00A4EF"/>
  <rect x="12" y="12" width="10" height="10" fill="#FFB900"/>
</svg>"""

LOGO_MARK_SVG = (
    f'<img class="platform-default-logo" src="{svg_to_data_uri(LOGO_MARK_RAW_SVG)}" '
    'width="30" height="30" alt="Platform logo" style="width:30px;height:30px;display:block;flex:0 0 auto;" />'
)

MS_LOGO_SVG = (
    f'<img src="{svg_to_data_uri(MS_LOGO_RAW_SVG)}" width="16" height="16" alt="" '
    'aria-hidden="true" style="width:16px;height:16px;display:inline-block;vertical-align:middle;flex:0 0 auto;" />'
)


_DEFAULT_BRAND_TITLES = frozenset({"data platform", "plateforme de données"})


def format_brand_title(app_name: str, brand_profile: Mapping[str, Any] | None = None) -> str:
    """Format a consistent platform header title combining optional org branding with ``app_name``."""
    clean_app = str(app_name or "").strip() or "Data Platform"
    company = str((brand_profile or {}).get("company_name") or "").strip()
    if not company or company.lower() in _DEFAULT_BRAND_TITLES:
        return clean_app
    if clean_app.lower() in company.lower():
        return company
    return f"{company} · {clean_app}"


def build_header_observer_js(
    theme_mode: str = "light",
    *,
    locale: str = "en",
    page_title: str | None = None,
    enable_search_shortcut: bool = True,
    persist_cookie: bool = True,
) -> str:
    """Return guarded single-observer JS syncing theme, ``<html lang>``, title, ``⌘K`` shortcut, and logos."""
    safe_mode = theme_mode if theme_mode in ALLOWED_THEME_MODES else "system"
    safe_locale = "fr" if str(locale).strip().lower() == "fr" else "en"
    cookie_stmt = (
        f'if (parentDoc) {{ parentDoc.cookie = "platform_theme_mode={safe_mode}; path=/; SameSite=Lax; max-age=31536000"; }}'
        f' try {{ if (parentWin && parentWin.localStorage) {{ parentWin.localStorage.setItem("platform_theme_mode", "{safe_mode}"); }} }} catch (e) {{}}'
        if persist_cookie
        else ""
    )
    title_stmt = (
        f"var __expectedTitle = {_safe_js_json(str(page_title))};\n"
        f"  window.__platformExpectedTitle = __expectedTitle;\n"
        f"  if (parentDoc) {{ parentDoc.title = {_safe_js_json(str(page_title))}; }}\n"
        if page_title
        else "  window.__platformExpectedTitle = null;\n"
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
  var parentWin = null;
  try {{ parentWin = window.parent || null; }} catch (e) {{}}
  var root = parentDoc ? parentDoc.documentElement : document.documentElement;
  if (root) {{
    root.setAttribute("data-theme", "{safe_mode}");
    root.setAttribute("lang", "{safe_locale}");
  }}
  try {{ {cookie_stmt} }} catch (e) {{}}
  {title_stmt}
  {shortcut_stmt}
  if (parentWin && !parentWin.__platformThemeSyncBound) {{
    var _themeKey = ["platform", "theme", "mode"].join("_");
    var _applySyncedTheme = function(nextMode) {{
      if (nextMode !== "light" && nextMode !== "dark") {{ return; }}
      var curRoot = parentDoc ? parentDoc.documentElement : document.documentElement;
      if (curRoot && curRoot.getAttribute("data-theme") !== nextMode) {{
        curRoot.setAttribute("data-theme", nextMode);
      }}
    }};
    parentWin.addEventListener("storage", function(ev) {{
      if (ev && ev.key === _themeKey) {{
        _applySyncedTheme(String(ev.newValue || "").trim().toLowerCase());
      }}
    }});
    if (parentDoc) {{
      parentDoc.addEventListener("visibilitychange", function() {{
        if (parentDoc.visibilityState !== "visible") {{ return; }}
        var parts = (parentDoc.cookie || "").split(";");
        for (var i = 0; i < parts.length; i++) {{
          var item = parts[i].trim();
          if (item.indexOf(_themeKey + "=") === 0) {{
            _applySyncedTheme(item.slice(_themeKey.length + 1).trim().toLowerCase());
            break;
          }}
        }}
      }});
    }}
    parentWin.__platformThemeSyncBound = true;
  }}
  if (window.__platformHeaderObserver) {{
    try {{ window.__platformHeaderObserver.disconnect(); }} catch (e) {{}}
    window.__platformHeaderObserver = null;
  }}
  if (parentWin && parentWin.__platformHeaderObserver) {{
    try {{ parentWin.__platformHeaderObserver.disconnect(); }} catch (e) {{}}
    parentWin.__platformHeaderObserver = null;
  }}
  var target = parentDoc ? parentDoc.body : document.body;
  if (!target || typeof MutationObserver === "undefined") {{
    return;
  }}
  var syncHeaderDom = function() {{
    if (parentDoc && window.__platformExpectedTitle && parentDoc.title !== window.__platformExpectedTitle) {{
      parentDoc.title = window.__platformExpectedTitle;
    }}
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
  }};
  var __pending = false;
  var scheduleSync = function() {{
    if (__pending) {{ return; }}
    __pending = true;
    var raf = (parentWin && parentWin.requestAnimationFrame) || window.requestAnimationFrame;
    if (typeof raf === "function") {{
      raf(function() {{ __pending = false; syncHeaderDom(); }});
    }} else {{
      setTimeout(function() {{ __pending = false; syncHeaderDom(); }}, 50);
    }}
  }};
  var observer = new MutationObserver(scheduleSync);
  observer.observe(target, {{ childList: true, subtree: true }});
  window.__platformHeaderObserver = observer;
  if (parentWin) {{
    parentWin.__platformHeaderObserver = observer;
  }}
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


def _render_header_brand(
    *,
    resolved_title: str,
    logo_html: str,
    badge_html_str: str,
    on_brand_click: Callable[[], None] | None,
) -> bool:
    """Render the left brand logo, clickable or static title, and optional status pill."""
    if on_brand_click is None:
        st.html(
            f'<div class="platform-brand">{logo_html}<strong>{_html.escape(resolved_title)}</strong>{badge_html_str}</div>',
            width="content",
        )
        return False

    clicked = False
    with st.container(key="platform_brand_btn", horizontal=True, width="content", vertical_alignment="center"):
        st.html(f'<div class="platform-brand-logo-wrap">{logo_html}</div>', width="content")
        if st.button(resolved_title, key="platform_brand_home_btn"):
            clicked = True
            on_brand_click()
        if badge_html_str:
            st.html(badge_html_str, width="content")
    return clicked


def _render_header_controls(
    *,
    locale: str,
    on_locale_change: Callable[[str], None] | None,
    resolved_theme: str,
    on_theme_change: Callable[[str], None] | None,
    theme_preferences: ThemePreferences | None,
    user_email: str,
    user_role: str,
    user_name: str,
    user_department: str,
    on_sign_out: Callable[[], None] | None,
) -> tuple[str, str, bool]:
    """Render right-hand masthead controls: EN/FR toggle, theme toggle, account badge, and sign-out."""
    selected_locale = locale
    selected_theme = resolved_theme
    signed_out = False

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
            active_selector_theme = resolved_theme if resolved_theme in THEME_SELECTOR_MODES else "light"
            for mode in THEME_SELECTOR_MODES:
                if st.button(
                    t(f"theme.{mode}", locale=locale),
                    key=f"platform_theme_{mode}",
                    type="primary" if active_selector_theme == mode else "secondary",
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
                    was_explicit = bool(st.session_state.get("_platform_theme_explicit"))
                    st.session_state["_platform_theme_explicit"] = False
                    st.session_state["_platform_theme_sync_cookie"] = (
                        was_explicit or bool(st.session_state.get("_platform_theme_sync_cookie"))
                    )
                except Exception:
                    pass
                if on_sign_out is not None:
                    on_sign_out()

    return selected_locale, selected_theme, signed_out


def _render_nav_buttons(
    items: Sequence[tuple[str, str]],
    *,
    nav_icons: Mapping[str, str] | None,
    active_tab: str,
    on_tab_select: Callable[[str], None] | None,
) -> str | None:
    """Render a slice of header tab buttons and return the clicked tab id, if any."""
    clicked_tab: str | None = None
    for tab_id, tab_label in items:
        icon_token = material_icon(nav_icons[tab_id]) if nav_icons and tab_id in nav_icons else None
        if st.button(
            tab_label,
            key=f"platform_nav_{tab_id}",
            type="primary" if tab_id == active_tab else "secondary",
            icon=icon_token,
        ):
            clicked_tab = tab_id
            if on_tab_select is not None:
                on_tab_select(tab_id)
    return clicked_tab


def _render_header_nav(
    *,
    nav_tabs: Sequence[tuple[str, str]],
    nav_icons: Mapping[str, str] | None,
    show_nav_indices: bool,
    active_tab: str,
    companion_link: tuple[str, str] | None,
    companion_before_admin: bool,
    on_tab_select: Callable[[str], None] | None,
) -> str | None:
    """Render primary navigation bar and optional companion app link."""
    if not (nav_tabs or companion_link):
        return None

    selected_tab: str | None = None

    def _render_nav_items() -> None:
        nonlocal selected_tab
        safe_companion_url = safe_external_href(companion_link[1]) if companion_link else None
        admin_split = companion_before_admin and any(tid == "admin" for tid, _ in nav_tabs)
        before_admin = [(tid, lbl) for tid, lbl in nav_tabs if not admin_split or tid != "admin"]
        admin_only = [(tid, lbl) for tid, lbl in nav_tabs if admin_split and tid == "admin"]

        first_pick = _render_nav_buttons(
            before_admin, nav_icons=nav_icons, active_tab=active_tab, on_tab_select=on_tab_select
        )
        if first_pick is not None:
            selected_tab = first_pick
        if companion_link and safe_companion_url:
            st.link_button(
                companion_link[0],
                safe_companion_url,
                icon=material_icon("external"),
            )
        second_pick = _render_nav_buttons(
            admin_only, nav_icons=nav_icons, active_tab=active_tab, on_tab_select=on_tab_select
        )
        if second_pick is not None:
            selected_tab = second_pick

    if show_nav_indices:
        with st.container(key="platform_nav_numbered"):
            with st.container(key="platform_nav", horizontal=True, gap="small"):
                _render_nav_items()
    else:
        with st.container(key="platform_nav", horizontal=True, gap="small"):
            _render_nav_items()
    return selected_tab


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
    badge_html_str = (
        f'<span class="platform-brand-pill">{_html.escape(brand_badge)}</span>' if brand_badge else ""
    )

    with st.container(key="platform_masthead"):
        with st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center"):
            if _render_header_brand(
                resolved_title=resolved_title,
                logo_html=logo_html,
                badge_html_str=badge_html_str,
                on_brand_click=on_brand_click,
            ):
                selected_tab = "overview"

            selected_locale, selected_theme, signed_out = _render_header_controls(
                locale=locale,
                on_locale_change=on_locale_change,
                resolved_theme=resolved_theme,
                on_theme_change=on_theme_change,
                theme_preferences=theme_preferences,
                user_email=user_email,
                user_role=user_role,
                user_name=user_name,
                user_department=user_department,
                on_sign_out=on_sign_out,
            )

        nav_pick = _render_header_nav(
            nav_tabs=nav_tabs,
            nav_icons=nav_icons,
            show_nav_indices=show_nav_indices,
            active_tab=active_tab,
            companion_link=companion_link,
            companion_before_admin=companion_before_admin,
            on_tab_select=on_tab_select,
        )
        if nav_pick is not None:
            selected_tab = nav_pick

    if inject_observer:
        with st.container(key="platform_bg_stage_wrap"):
            st.html(build_background_stage_html())
        with st.container(key="platform_logo_fallback"):
            try:
                should_persist_cookie = bool(
                    st.session_state.get("_platform_theme_explicit")
                    or st.session_state.get("_platform_theme_sync_cookie")
                )
            except Exception:
                should_persist_cookie = False
            st.html(
                build_header_observer_js(
                    selected_theme,
                    locale=selected_locale,
                    page_title=page_title,
                    persist_cookie=should_persist_cookie,
                ),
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
    """Append the selected theme to an outbound companion URL if not already present."""
    if not url or theme_mode not in ALLOWED_THEME_MODES:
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
        raw_logo_url = str(brand_profile.get("logo_url") or "").strip()
        if raw_logo_url and raw_logo_url != "/logo-mark.svg":
            try:
                logo_url = sanitize_logo_url(raw_logo_url)
            except ValueError:
                logo_url = ""
            if logo_url:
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
    "MS_LOGO_RAW_SVG",
    "MS_LOGO_SVG",
    "append_theme_query_param",
    "build_background_stage_html",
    "build_brand_hero_mark_html",
    "build_brand_logo_html",
    "build_header_observer_js",
    "format_brand_title",
    "render_brand_hero_mark",
    "render_confirmation_modal",
    "render_footer",
    "render_header",
    "render_signin_hero",
    "render_signin_view",
    "render_status_card",
]
