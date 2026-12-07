"""Shared Chrome notification control for same-origin, internal platform apps."""

from __future__ import annotations

import json
from functools import lru_cache
from html import escape
from pathlib import Path
from typing import Mapping, Sequence

import streamlit as st

from platform_ui.i18n import t


@lru_cache(maxsize=1)
def _browser_script() -> str:
    return (Path(__file__).parent / "assets" / "notifications.js").read_text(encoding="utf-8")


def render_browser_notifications(
    *, scope: str, events: Sequence[Mapping[str, str]], query: Mapping[str, str], locale: str,
) -> None:
    """Display authorized events locally with a user-initiated permission prompt."""
    messages = {
        key: t(f"notifications.{key}", locale=locale)
        for key in ("enable", "enabled", "blocked", "unsupported", "storage_unavailable")
    }
    model = escape(json.dumps({"scope": scope, "events": list(events), "query": dict(query), "messages": messages}), quote=True)
    st.html(
        f'<div class="platform-notification-controls" data-notifications="{model}">'
        f'<button type="button" hidden>{escape(messages["enable"])}</button>'
        '<span role="status"></span></div>'
        f'<script>{_browser_script()}</script>',
        unsafe_allow_javascript=True,
    )
