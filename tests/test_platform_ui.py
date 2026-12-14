"""Tests for platform_ui tokens, WCAG contrast, logo magic-bytes, theme, i18n, and Streamlit AppTest."""

from __future__ import annotations

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from platform_ui.chrome import build_header_observer_js
from platform_ui.i18n import (
    assert_locale_parity,
    format_date_locale,
    format_number_locale,
    t,
)
from platform_ui.theme import BrandProfileClient, build_theme_css
from platform_ui.tokens import (
    DEFAULT_DARK_TOKENS,
    DEFAULT_LIGHT_TOKENS,
    MAX_LOGO_BYTES,
    contrast_ratio,
    relative_luminance,
    validate_logo_bytes,
    validate_palette_contrast,
)


def test_wcag_contrast_and_logo_magic_byte_validation() -> None:
    assert relative_luminance("#FFFFFF") == pytest.approx(1.0, abs=1e-4)
    assert relative_luminance("#000000") == pytest.approx(0.0, abs=1e-4)
    assert contrast_ratio("#14110C", "#FAF7F0") >= 15.0

    passed, checks = validate_palette_contrast(DEFAULT_LIGHT_TOKENS, DEFAULT_DARK_TOKENS)
    assert passed is True
    assert len(checks) == 28

    bad_light = {**DEFAULT_LIGHT_TOKENS, "ink_40": "#FAF0E6"}
    bad_passed, _ = validate_palette_contrast(bad_light, DEFAULT_DARK_TOKENS)
    assert bad_passed is False

    # Logo magic-byte checks
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    jpg_bytes = b"\xff\xd8\xff" + b"\x00" * 32
    webp_bytes = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 32
    assert validate_logo_bytes(png_bytes, alt_en="Logo", alt_fr="Logo") == "image/png"
    assert validate_logo_bytes(jpg_bytes, alt_en="Logo", alt_fr="Logo") == "image/jpeg"
    assert validate_logo_bytes(webp_bytes, alt_en="Logo", alt_fr="Logo") == "image/webp"

    with pytest.raises(ValueError, match="SVG"):
        validate_logo_bytes(b"<svg><script>alert(1)</script></svg>", alt_en="A", alt_fr="B")
    with pytest.raises(ValueError, match="HTML|SVG"):
        validate_logo_bytes(b"<!DOCTYPE html><html></html>", alt_en="A", alt_fr="B")
    with pytest.raises(ValueError, match="256 KB"):
        validate_logo_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * (MAX_LOGO_BYTES + 1), alt_en="A", alt_fr="B")
    with pytest.raises(ValueError, match="alt_en"):
        validate_logo_bytes(png_bytes, alt_en="", alt_fr="Logo")


def test_brand_consumer_theme_css_and_airgapped_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"count": 0}

    def ok_handler(request: httpx.Request) -> httpx.Response:
        del request
        calls["count"] += 1
        return httpx.Response(
            200,
            json={
                "version": 3,
                "company_name": "Acme Research",
                "logo_url": "/assets/acme.png",
                "logo_alt_en": "Acme logo",
                "logo_alt_fr": "Logo Acme",
                "default_theme_mode": "dark",
                "light_tokens": DEFAULT_LIGHT_TOKENS,
                "dark_tokens": DEFAULT_DARK_TOKENS,
            },
        )

    client = BrandProfileClient("http://portal.local", transport=httpx.MockTransport(ok_handler))
    p1 = client.get_active_profile()
    p2 = client.get_active_profile()
    assert p1["company_name"] == "Acme Research"
    assert p2["version"] == 3
    assert calls["count"] == 1  # cached

    # Fallback when Portal is unreachable
    def fail_handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(503)

    fallback_client = BrandProfileClient("http://portal.local", transport=httpx.MockTransport(fail_handler))
    fb = fallback_client.get_active_profile()
    assert fb["company_name"] == "Data Platform"

    monkeypatch.setenv("AIRGAPPED_MODE", "true")
    css_air = build_theme_css(p1, theme_mode="dark")
    assert "fonts.googleapis.com" not in css_air
    assert "--paper: #161412;" in css_air

    monkeypatch.setenv("AIRGAPPED_MODE", "false")
    css_net = build_theme_css(p1, theme_mode="system")
    assert "fonts.googleapis.com" in css_net
    assert "prefers-color-scheme: dark" in css_net


def test_i18n_parity_and_locale_formatting() -> None:
    assert_locale_parity()
    assert t("common.sign_out", locale="en") == "Sign out"
    assert t("common.sign_out", locale="fr") == "Déconnexion"
    assert t("nav.role_badge", locale="fr", role="admin") == "Rôle : admin"

    assert format_date_locale("2026-12-01T12:00:00Z", locale="en") == "Dec 1, 2026"
    assert format_date_locale("2026-12-01T12:00:00Z", locale="fr") == "1 déc. 2026"
    assert format_number_locale(12345.67, locale="en") == "12,345.67"
    assert format_number_locale(12345.67, locale="fr") == "12\u00a0345,67"


def test_header_observer_js_guard_and_streamlit_apptest() -> None:
    js = build_header_observer_js("dark")
    assert "window.__platformHeaderObserver" in js
    assert "disconnect()" in js

    def app_script() -> None:
        import streamlit as st
        from platform_ui.chrome import (
            render_confirmation_modal,
            render_footer,
            render_header,
            render_signin_view,
            render_status_card,
        )
        from platform_ui.theme import inject_theme_css

        class Preferences:
            def load(self):
                return st.session_state.get("persisted_mode")

            def save(self, mode):
                st.session_state["persisted_mode"] = mode

        inject_theme_css(theme_mode="light", airgapped=True)
        res = render_header(
            app_title="Test App",
            nav_tabs=[("catalog", "Catalog"), ("admin", "Admin")],
            active_tab="catalog",
            locale="en",
            user_email="alice@example.com",
            user_role="admin",
            theme_preferences=Preferences(),
            inject_observer=False,
        )
        st.session_state["header_res"] = res
        render_status_card(
            status_value="degraded",
            service_name="data-dictionary",
            watermark_iso="2026-12-01T10:00:00Z",
        )
        modal_res = render_confirmation_modal(
            title="Rebuild Snapshot",
            message="Proceed with rebuild?",
            locale="en",
        )
        st.session_state["modal_res"] = modal_res
        signin_res = render_signin_view(
            locale="en",
            dev_personas=[{"id": "mock-admin", "name": "Platform Admin"}],
        )
        st.session_state["signin_res"] = signin_res
        render_footer(locale="en")

    at = AppTest.from_function(app_script)
    at.run()
    assert not at.exception
    assert any('<style id="platform-ui-theme">' in element.value for element in at.markdown)
    assert at.session_state["header_res"]["tab"] == "catalog"
    at.button(key="platform_theme_dark").click().run()
    assert at.session_state["persisted_mode"] == "dark"
    at.run()
    assert at.session_state["header_res"]["theme_mode"] == "dark"

    # Click French toggle & Confirm button
    at.button(key="platform_lang_fr").click().run()
    assert at.session_state["header_res"]["locale"] == "fr"

    at.button(key="platform_confirm_ok").click().run()
    assert at.session_state["modal_res"] == "confirm"


def test_icons_components_and_enhanced_chrome() -> None:
    from pathlib import Path
    from platform_ui.chrome import LOGO_MARK_SVG, MS_LOGO_SVG, build_header_observer_js
    from platform_ui.icons import (
        FAVICON_PATH,
        LOGO_MARK_PATH,
        MATERIAL_ICONS,
        build_wordmark_svg,
        get_favicon_data_uri,
        inline_icon_svg,
        material_icon,
    )
    from platform_ui.theme import get_cached_brand_client

    assert FAVICON_PATH.exists()
    assert LOGO_MARK_PATH.exists()
    assert get_favicon_data_uri().startswith("data:image/png;base64,")
    assert LOGO_MARK_SVG.startswith("<img ")
    assert "data:image/svg+xml;base64," in LOGO_MARK_SVG
    assert "<svg" not in LOGO_MARK_SVG
    assert MS_LOGO_SVG.startswith("<img ") and 'aria-hidden="true"' in MS_LOGO_SVG
    assert "data:image/svg+xml;base64," in MS_LOGO_SVG and "<svg" not in MS_LOGO_SVG

    pyproject = (Path(__file__).resolve().parents[1] / "packages" / "platform-ui" / "pyproject.toml").read_text(encoding="utf-8")
    assert "assets/*.png" in pyproject and "assets/*.svg" in pyproject

    expected_icons = {
        "search", "book", "db", "table", "check", "clock", "user", "arrow", "chev",
        "filter", "tag", "lock", "link", "pin", "compass", "shield", "activity",
        "barChart", "plus", "trash", "edit", "refresh", "download", "x", "external",
    }
    for name in expected_icons:
        svg = inline_icon_svg(name, size=14)
        assert not svg.startswith("<svg")
        assert "<span " in svg
        assert "data:image/svg+xml;base64," in svg
        assert 'aria-hidden="true"' in svg
        assert material_icon(name) == MATERIAL_ICONS[name]

    assert inline_icon_svg("unknown_icon") == ""
    wordmark = build_wordmark_svg('Acme <Org> & "Co"')
    assert "<svg" not in wordmark
    assert "data:image/svg+xml;base64," in wordmark
    assert "&lt;Org&gt;" in wordmark
    assert "<script" not in wordmark

    c1 = get_cached_brand_client("http://portal.local", ttl_seconds=30.0)
    c2 = get_cached_brand_client("http://portal.local", ttl_seconds=30.0)
    assert c1 is c2

    js = build_header_observer_js("light", locale="fr", page_title='Accueil — "Portal"')
    assert 'setAttribute("lang", "fr")' in js
    assert "parentDoc.title" in js
    assert "window.__platformExpectedTitle" in js
    assert "parentDoc.title !== window.__platformExpectedTitle" in js
    assert "window.__platformSearchKeydown" in js
    assert "metaKey" in js and "ctrlKey" in js

    def enhanced_script() -> None:
        from platform_ui.chrome import render_footer, render_header, render_signin_view
        from platform_ui.components import (
            render_bar_list,
            render_editorial_table,
            render_kpi_strip,
            render_notice_strip,
            render_section_header,
        )

        render_header(
            app_title="Data Portal",
            brand_badge="Home",
            nav_tabs=[("overview", "Home"), ("admin", "Stewardship")],
            nav_icons={"overview": "home", "admin": "shield"},
            show_nav_indices=True,
            companion_link=("Data Dictionary", "https://dd.example.com/"),
            companion_before_admin=True,
            active_tab="overview",
            locale="en",
            user_email="alice@example.com",
            user_name="Alice <Admin>",
            user_department="Finance",
            inject_observer=True,
        )
        render_section_header("<Overview>", eyebrow="§ Home", subtitle="Sub <tag>")
        render_kpi_strip([{"eyebrow": "DAU", "value": "12", "suffix": "/ 40", "meta": "WAU: 20"}])
        render_bar_list([{"label": "Finance & <HR>", "summary": "10 events", "value": 10}], aria_label="Depts")
        render_editorial_table(
            ["Col"],
            [[{"text": "<Script>", "href": "javascript:alert(1)", "badge": ("OK", "granted", "check")}]],
        )
        render_notice_strip("Body <tag>", title="Alert", badge="Release", badge_variant="accent", icon="activity")
        render_signin_view(
            locale="en",
            auth_url="/api/v1/auth/login",
            dev_personas=[{
                "id": "fin",
                "name": "Alice",
                "label": "Finance",
                "department": "Finance",
                "description": "Grant analytics",
            }],
        )
        render_footer(
            locale="en",
            extra_text="Personalized",
            companion_label="Companion:",
            companion_name="Data Dictionary",
            companion_url="https://dd.example.com/",
        )

    at = AppTest.from_function(enhanced_script)
    at.run()
    assert not at.exception
    html_dump = "\n".join(str(getattr(el, "body", "")) for el in at.get("html"))
    assert "Alice &lt;Admin&gt;" in html_dump
    assert "Finance &amp; &lt;HR&gt;" in html_dump
    assert "javascript:alert(1)" not in html_dump
    assert "https://dd.example.com/" in html_dump
    assert at.button(key="platform_persona_fin").label == "Alice · Finance"


def test_theme_persistence_across_signin_signout_css_and_cookie() -> None:
    from platform_ui.chrome import build_header_observer_js
    from platform_ui.theme import build_theme_css

    dark_css = build_theme_css(theme_mode="dark", airgapped=True)
    assert ':root, :root[data-theme="dark"] {' in dark_css
    assert "--paper: #161412;" in dark_css
    assert ':root[data-theme="light"] {' in dark_css

    light_css = build_theme_css(theme_mode="light", airgapped=True)
    assert ':root, :root[data-theme="light"] {' in light_css
    assert "--paper: #FAF7F0;" in light_css
    assert ':root[data-theme="dark"] {' in light_css

    js = build_header_observer_js("dark")
    assert "platform_theme_mode=dark" in js

    def theme_flow_script() -> None:
        import streamlit as st
        from platform_ui.chrome import render_header
        from platform_ui.theme import get_theme_mode, inject_theme_css

        class MemPrefs:
            def __init__(self, store: dict[str, str]) -> None:
                self.store = store

            def load(self) -> str | None:
                return self.store.get("saved")

            def save(self, mode: str) -> None:
                self.store["saved"] = mode

        pref_backing = st.session_state.setdefault("mem_prefs", {})
        signed_in = bool(st.session_state.get("signed_in", False))
        prefs = MemPrefs(pref_backing) if signed_in else None

        inject_theme_css(theme_preferences=prefs, airgapped=True)
        res = render_header(
            app_title="Test App",
            nav_tabs=[("overview", "Overview")] if signed_in else (),
            active_tab="overview",
            theme_preferences=prefs,
            user_email="alice@example.com" if signed_in else "",
            inject_observer=True,
        )
        st.session_state["resolved_theme"] = get_theme_mode(preferences=prefs)
        st.session_state["header_theme"] = res["theme_mode"]

    at = AppTest.from_function(theme_flow_script)
    at.run()
    assert not at.exception
    assert at.session_state["resolved_theme"] == "light"
    btn_keys = {b.key for b in at.button if b.key}
    assert {"platform_theme_light", "platform_theme_dark"}.issubset(btn_keys)
    assert "platform_theme_system" not in btn_keys

    # Pick dark on sign-in -> must survive signing in and persist to preference store
    at.button(key="platform_theme_dark").click().run()
    assert at.session_state["resolved_theme"] == "dark"

    at.session_state["signed_in"] = True
    at.run()
    assert not at.exception
    assert at.session_state["resolved_theme"] == "dark"
    assert at.session_state["mem_prefs"]["saved"] == "dark"

    # Switch to light while signed in -> must survive signing out
    at.button(key="platform_theme_light").click().run()
    assert at.session_state["resolved_theme"] == "light"
    assert at.session_state["mem_prefs"]["saved"] == "light"

    at.button(key="platform_sign_out").click()
    at.session_state["signed_in"] = False
    at.run()
    assert not at.exception
    assert at.session_state["resolved_theme"] == "light"


def test_extended_wcag_tokens_and_portal_css_audit() -> None:
    from platform_ui.theme import WIDGET_CSS_TARGETS, audit_theme_css_wcag, build_theme_css
    from platform_ui.tokens import validate_extended_contrast

    ext_ok, ext_checks = validate_extended_contrast(DEFAULT_LIGHT_TOKENS, DEFAULT_DARK_TOKENS)
    assert ext_ok is True, [c for c in ext_checks if not c["passed"]]

    for mode in ("light", "dark", "system"):
        css = build_theme_css(theme_mode=mode, airgapped=True)
        violations = audit_theme_css_wcag(css, required_widgets=WIDGET_CSS_TARGETS.keys())
        assert violations == [], f"Unexpected WCAG CSS violations in {mode}: {violations}"

    broken_css = '.stApp [data-testid="stDialog"] [role="dialog"] { background: var(--paper); color: var(--ink); }'
    broken_violations = audit_theme_css_wcag(broken_css)
    assert any("trapped inside .stApp" in v for v in broken_violations)

    missing_download = audit_theme_css_wcag(
        build_theme_css(theme_mode="light", airgapped=True).replace("stDownloadButton", "stOther"),
        required_widgets=["download_button"],
    )
    assert any("download_button" in v for v in missing_download)

    unmapped = audit_theme_css_wcag(
        build_theme_css(theme_mode="light", airgapped=True),
        required_widgets=["radio"],
    )
    assert any("Unmapped Streamlit widget 'radio'" in v for v in unmapped)


def test_ported_portal_formatters_and_url_helpers() -> None:
    from platform_ui.chrome import append_theme_query_param, build_brand_hero_mark_html
    from platform_ui.i18n import format_percent_locale, format_table_title

    assert format_percent_locale(87.4, locale="en") == "87.4%"
    assert format_percent_locale(87.4, locale="fr", decimals=0) == "87 %"
    assert format_table_title("org.fin.gl_transactions") == "Gl transactions"
    assert format_table_title("datasets") == "Datasets"
    assert format_table_title("") == ""

    assert append_theme_query_param("https://dd.example.com/?table=x", "light") == "https://dd.example.com/?table=x&theme=light"
    assert append_theme_query_param("https://dd.example.com/?theme=dark", "light") == "https://dd.example.com/?theme=dark"
    assert append_theme_query_param("https://dd.example.com/", "system") == "https://dd.example.com/?theme=system"
    assert append_theme_query_param(None, "dark") is None

    default_hero = build_brand_hero_mark_html(None, title="Acme <Portal>", locale="en")
    assert "<svg" not in default_hero
    assert "data:image/svg+xml;base64," in default_hero and "Acme &lt;Portal&gt;" in default_hero
    custom_hero = build_brand_hero_mark_html(
        {"logo_url": "https://cdn.example.com/logo.png", "logo_alt_fr": "Logo FR"},
        title="Acme",
        locale="fr",
    )
    assert 'src="https://cdn.example.com/logo.png"' in custom_hero
    assert 'alt="Logo FR"' in custom_hero


def test_ported_editorial_html_components() -> None:
    from platform_ui.components import (
        badge_row_html,
        build_brand_preview_card_html,
        drawer_header_html,
        kbd_hint_html,
    )
    from platform_ui.tokens import DEFAULT_LIGHT_TOKENS

    head = drawer_header_html("Reference <Shelf>", icon="pin", count=12, locale="en")
    assert 'class="platform-drawer-head"' in head
    assert "Reference &lt;Shelf&gt;" in head
    assert "12" in head

    kbd = kbd_hint_html("⌘K")
    assert 'class="platform-kbd-hint"' in kbd
    assert 'aria-hidden="true"' in kbd
    assert "⌘K" in kbd

    row = badge_row_html([{"label": "Governed", "variant": "info", "icon": "book"}])
    assert 'class="platform-badge-row"' in row
    assert "Governed" in row

    card = build_brand_preview_card_html(
        "Org <Name>",
        DEFAULT_LIGHT_TOKENS,
        mode_label="Light",
        sample_text="Preview copy",
        cta_label="Open",
        card_class="admin-brand-sample",
    )
    assert 'class="admin-brand-sample"' in card
    assert "--sample-paper:" in card
    assert "Org &lt;Name&gt;" in card
    assert "Preview copy" in card and "Open" in card


def test_ported_state_helpers(monkeypatch, tmp_path) -> None:
    import asyncio
    from types import SimpleNamespace

    import streamlit as st
    from platform_core.outbox import SnapshotOutOfDate
    from platform_ui import state as ui_state

    async def _sample_coro() -> int:
        return 42

    assert ui_state.run_async(_sample_coro()) == 42

    async def _nested() -> int:
        return ui_state.run_async(_sample_coro())

    assert asyncio.run(_nested()) == 42

    fake_session: dict[str, object] = {}
    fake_qp: dict[str, str] = {"tab": "SEARCH", "q": "budget", "bad": "ignored"}
    fake_toasts: list[tuple[str, str | None]] = []

    monkeypatch.setattr(st, "session_state", fake_session)
    monkeypatch.setattr(st, "query_params", fake_qp)
    monkeypatch.setattr(st, "toast", lambda msg, icon=None: fake_toasts.append((msg, icon)))

    hydrated = ui_state.hydrate_query_params(
        {
            "tab": {"state_keys": ("portal_tab",), "allowed": ("overview", "search"), "lower": True},
            "q": {"state_keys": ("portal_search_query", "portal_pending_search_query")},
            "bad": {"state_keys": ("bad_target",), "allowed": ("only_valid",)},
        },
        guard_key="_test_qp_guard",
    )
    assert hydrated == {"tab": "search", "q": "budget"}
    assert fake_session["portal_tab"] == "search"
    assert fake_session["portal_search_query"] == "budget"
    assert fake_session["portal_pending_search_query"] == "budget"
    assert "bad_target" not in fake_session
    assert ui_state.hydrate_query_params({"tab": {"state_keys": ("other",)}}, guard_key="_test_qp_guard") == {}

    ui_state.sync_query_param("tab", "overview", allowed=("overview", "search"))
    assert fake_qp["tab"] == "overview"
    ui_state.sync_query_param("tab", "invalid", allowed=("overview", "search"))
    assert fake_qp["tab"] == "overview"

    ui_state.push_toast("Saved", icon="check")
    ui_state.flush_toast()
    assert fake_toasts == [("Saved", "check")]
    assert fake_session["_platform_toast"] is None

    snap = tmp_path / "snap.db"
    snap.write_text("ok", encoding="utf-8")
    swapped: list[object] = []

    class _FakeRODB:
        def swap_snapshot(self, path) -> None:
            swapped.append(path)

    fake_rt = SimpleNamespace(outbox=object(), ro_db=_FakeRODB(), snapshot_path=snap)
    attempts = {"load": 0}
    saved: list[str] = []

    class _FakePrefStore:
        def __init__(self, outbox, ro_db, *, principal_id: str) -> None:
            self.principal_id = principal_id

        def load(self) -> str | None:
            attempts["load"] += 1
            if attempts["load"] == 1:
                raise SnapshotOutOfDate("stale")
            return "dark"

        def save(self, mode: str) -> None:
            saved.append(mode)

    monkeypatch.setattr(ui_state, "ThemePreferenceStore", _FakePrefStore)
    prefs = ui_state.ResilientThemePreferences(lambda: fake_rt, principal_id="user-1")
    assert prefs.load() == "dark"
    assert swapped == [snap]
    prefs.save("light")
    assert saved == ["light"]


def test_equal_height_selector_and_non_clipping_suggestion_chips(monkeypatch) -> None:
    from contextlib import nullcontext

    import platform_ui
    import streamlit as st
    from platform_ui.theme import DEFAULT_BRAND_PROFILE, build_theme_css

    css = build_theme_css(DEFAULT_BRAND_PROFILE, theme_mode="system", airgapped=True)
    assert len(css.encode("utf-8")) <= 30_000
    assert "st-key-platform_selector_grid_" in css
    assert "st-key-platform_chip_grid_" in css
    assert "min-width:0;max-width:100%" in css
    assert "white-space:normal" in css

    assert hasattr(platform_ui, "render_suggestion_chips")

    container_keys: list[str | None] = []
    button_calls: list[tuple[str, dict[str, object]]] = []

    def _fake_container(**kwargs):
        container_keys.append(kwargs.get("key"))
        return nullcontext()

    def _fake_columns(n, **_kwargs):
        return [nullcontext() for _ in range(n)]

    def _fake_button(label, **kwargs):
        button_calls.append((label, kwargs))
        return kwargs.get("key") == "chip_2"

    monkeypatch.setattr(st, "container", _fake_container)
    monkeypatch.setattr(st, "columns", _fake_columns)
    monkeypatch.setattr(st, "button", _fake_button)

    picked = platform_ui.render_selector_grid(
        [
            {"id": "a", "label": "Short", "help": "Desc A"},
            {"id": "b", "label": "Two line label", "help": "Desc B"},
        ],
        selected="a",
        key_prefix="ex_grid_",
        columns=2,
        container_key="outer_sel",
    )
    assert picked is None
    assert "outer_sel" in container_keys
    assert "platform_selector_grid_ex_grid" in container_keys

    chosen: list[str] = []

    def _pick(val: str) -> None:
        chosen.append(val)

    chip_val = platform_ui.render_suggestion_chips(
        ["First long prompt suggestion", "Second long prompt suggestion"],
        key_prefix="chip_",
        columns=2,
        icon="tag",
        on_select=_pick,
        container_key="outer_chips",
    )
    assert chip_val == "Second long prompt suggestion"
    assert "outer_chips" in container_keys
    assert "platform_chip_grid_chip" in container_keys
    chip_calls = [(lbl, kw) for lbl, kw in button_calls if str(kw.get("key", "")).startswith("chip_")]
    assert len(chip_calls) == 2
    assert all(kw.get("help") == lbl for lbl, kw in chip_calls)
    assert all(kw.get("width") == "stretch" for _lbl, kw in chip_calls)
    assert all(kw.get("on_click") is _pick for _lbl, kw in chip_calls)


def test_toggle_and_checkbox_contrast_rules() -> None:
    import re
    from platform_ui.theme import DEFAULT_BRAND_PROFILE, audit_theme_css_wcag, build_theme_css

    for mode in ("light", "dark", "system"):
        css = build_theme_css(DEFAULT_BRAND_PROFILE, theme_mode=mode, airgapped=True)
        assert len(css.encode("utf-8")) <= 30_000
        assert audit_theme_css_wcag(css, required_widgets=["toggle", "checkbox"]) == []
        assert '[data-testid="stCheckbox"] label[data-baseweb="checkbox"]>div:first-child{background:var(--paper-ink)' in css
        assert '[data-testid="stCheckbox"] label[data-baseweb="checkbox"]>div:first-child>div{background:var(--ink)}' in css
        assert '[data-testid="stCheckbox"] label[data-baseweb="checkbox"]:has(input:checked)>div:first-child{background:var(--accent)' in css
        assert '[data-testid="stCheckbox"] label[data-baseweb="checkbox"]>span:first-of-type{background:var(--paper)' in css

    stripped_toggle = re.sub(
        r"[^\n]*label\[data-baseweb=\"checkbox\"\][^\n]*\n",
        "",
        build_theme_css(DEFAULT_BRAND_PROFILE, theme_mode="light", airgapped=True),
    )
    violations = audit_theme_css_wcag(stripped_toggle, required_widgets=["toggle"])
    assert any("toggle" in v for v in violations)


def test_consistent_brand_titles_and_cross_app_theme_following(monkeypatch) -> None:
    from types import SimpleNamespace

    import streamlit as st
    from platform_ui.chrome import build_header_observer_js, format_brand_title
    from platform_ui.theme import DEFAULT_BRAND_PROFILE, build_theme_css, get_theme_mode, set_theme_mode

    assert format_brand_title("Data Portal", {"company_name": "Data Platform"}) == "Data Portal"
    assert format_brand_title("Data Portal", {"company_name": "Acme Corp"}) == "Acme Corp · Data Portal"
    assert format_brand_title("Data Portal", {"company_name": "Acme Data Portal"}) == "Acme Data Portal"
    assert format_brand_title("Data Dictionary", None) == "Data Dictionary"

    css = build_theme_css(DEFAULT_BRAND_PROFILE, theme_mode="system", airgapped=True)
    assert len(css.encode("utf-8")) <= 30_000
    assert "font:500 22px/1.1 var(--font-display);letter-spacing:-.01em" in css

    guarded_js = build_header_observer_js("light", persist_cookie=False)
    assert "platform_theme_mode=" not in guarded_js
    persisted_js = build_header_observer_js("dark", persist_cookie=True)
    assert "platform_theme_mode=dark" in persisted_js
    assert 'localStorage.setItem("platform_theme_mode", "dark")' in persisted_js
    assert "__platformThemeSyncBound" in persisted_js
    assert "visibilitychange" in persisted_js
    assert '"storage"' in persisted_js
    dual_css = build_theme_css(DEFAULT_BRAND_PROFILE, theme_mode="light", airgapped=True)
    assert ':root[data-theme="light"]' in dual_css
    assert ':root[data-theme="dark"]' in dual_css
    assert "prefers-color-scheme" not in dual_css

    fake_session: dict[str, object] = {}
    fake_qp: dict[str, str] = {"theme": "light"}
    fake_cookies: dict[str, str] = {"platform_theme_mode": "dark"}

    class _MemPrefs:
        def __init__(self, saved: str | None) -> None:
            self.saved = saved

        def load(self) -> str | None:
            return self.saved

        def save(self, mode: str) -> None:
            self.saved = mode

    monkeypatch.setattr(st, "session_state", fake_session)
    monkeypatch.setattr(st, "query_params", fake_qp)
    monkeypatch.setattr(st, "context", SimpleNamespace(cookies=fake_cookies), raising=False)

    prefs = _MemPrefs("dark")
    # The stored choice wins even when a follow-up render has no preference store.
    assert get_theme_mode("system", preferences=prefs) == "dark"
    assert get_theme_mode("system") == "dark"
    assert prefs.saved == "dark"

    # 2. Explicit click after ?theme= updates query param cleanly instead of snapping back
    assert set_theme_mode("dark", preferences=prefs) == "dark"
    assert fake_qp["theme"] == "dark"
    assert get_theme_mode("system", preferences=prefs) == "dark"

    # A stale browser cookie never overwrites a choice saved in another app.
    fake_session.clear()
    fake_qp.clear()
    prefs2 = _MemPrefs("dark")
    fake_cookies["platform_theme_mode"] = "light"
    assert get_theme_mode("system", preferences=prefs2) == "dark"
    assert prefs2.saved == "dark"

    # 4. Saved DB preference with no browser cookie flags cookie sync for companion apps
    fake_session.clear()
    fake_qp.clear()
    fake_cookies.clear()
    prefs3 = _MemPrefs("dark")
    assert get_theme_mode("system", preferences=prefs3) == "dark"
    assert fake_session.get("_platform_theme_sync_cookie") is True


def test_shared_theme_preference_is_current_across_sessions_and_scoped_to_the_account(monkeypatch) -> None:
    from types import SimpleNamespace

    import streamlit as st
    from platform_core.preferences import SharedThemePreferences
    from platform_core.redis_client import InMemoryRedisClient
    from platform_ui.theme import get_theme_mode, set_theme_mode

    redis = InMemoryRedisClient()
    monkeypatch.setenv("ENVIRONMENT", "development")
    first = SharedThemePreferences(redis, tenant_id="demo-tenant", principal_id="mock-oid-admin", demo=True)
    second = SharedThemePreferences(redis, tenant_id="", principal_id="mock-oid-admin", demo=True)
    other_user = SharedThemePreferences(redis, tenant_id="", principal_id="mock-oid-finance", demo=True)
    other_tenant = SharedThemePreferences(redis, tenant_id="tenant-b", principal_id="mock-oid-admin")
    first_session = {}
    monkeypatch.setattr(st, "session_state", first_session)
    monkeypatch.setattr(st, "query_params", {"theme": "light"})
    monkeypatch.setattr(st, "context", SimpleNamespace(cookies={"platform_theme_mode": "light"}))

    set_theme_mode("dark", preferences=first)
    monkeypatch.setattr(st, "session_state", {})
    assert get_theme_mode(preferences=second) == "dark"
    set_theme_mode("system", preferences=second)

    monkeypatch.setattr(st, "session_state", first_session)
    assert get_theme_mode(preferences=first) == "system"
    assert other_user.load() is None
    assert other_tenant.load() is None
