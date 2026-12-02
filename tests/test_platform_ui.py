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
