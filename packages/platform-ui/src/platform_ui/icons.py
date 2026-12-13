"""Editorial SVG icon library, Material Symbol mappings, wordmark builder, and favicon asset path."""

from __future__ import annotations

import base64
import html as _html
from functools import lru_cache
from pathlib import Path

FAVICON_PATH = Path(__file__).resolve().parent / "assets" / "favicon.png"
LOGO_MARK_PATH = Path(__file__).resolve().parent / "assets" / "logo-mark.svg"

LOGO_MARK_RAW_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">
  <rect x="4.5" y="6.5" width="55" height="51" rx="1" fill="#FAF7F0" stroke="#14110C" stroke-width="1.5"/>
  <line x1="4.5" y1="19" x2="59.5" y2="19" stroke="#14110C" stroke-width="1.25"/>
  <circle cx="11" cy="12.75" r="2.5" fill="#B8362A"/>
  <line x1="10" y1="28" x2="54" y2="28" stroke="#C9C2B4" stroke-width="1.25"/>
  <line x1="10" y1="36" x2="54" y2="36" stroke="#C9C2B4" stroke-width="1.25"/>
  <line x1="10" y1="44" x2="40" y2="44" stroke="#C9C2B4" stroke-width="1.25"/>
</svg>"""

# Stroke-based 24x24 inline SVG bodies matching the React Portal Icon component.
_SVG_PATHS: dict[str, str] = {
    "search": '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    "book": (
        '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/>'
        '<path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/>'
    ),
    "db": (
        '<ellipse cx="12" cy="5" rx="9" ry="3"/>'
        '<path d="M3 5v14a9 3 0 0 0 18 0V5"/>'
        '<path d="M3 12a9 3 0 0 0 18 0"/>'
    ),
    "table": (
        '<path d="M3 3h18v18H3z"/>'
        '<path d="M3 9h18M3 15h18M9 3v18M15 3v18"/>'
    ),
    "check": '<path d="M20 6 9 17l-5-5"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    "arrow": '<path d="M5 12h14M13 5l7 7-7 7"/>',
    "chev": '<path d="m9 6 6 6-6 6"/>',
    "filter": '<path d="M3 4h18l-7 9v5l-4 2v-7z"/>',
    "tag": '<path d="M20 12 12 20 3 11V3h8z"/><circle cx="7.5" cy="7.5" r="1.2" fill="currentColor"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="1"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "link": (
        '<path d="M10 14a5 5 0 0 0 7 0l3-3a5 5 0 0 0-7-7l-1 1"/>'
        '<path d="M14 10a5 5 0 0 0-7 0l-3 3a5 5 0 0 0 7 7l1-1"/>'
    ),
    "pin": (
        '<path d="M12 17v5"/>'
        '<path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76'
        'a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/>'
    ),
    "compass": '<circle cx="12" cy="12" r="9"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/>',
    "shield": '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
    "activity": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "barChart": '<path d="M3 3v18h18"/><path d="M18 17V9M13 17V5M8 17v-3"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "trash": '<path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/>',
    "edit": '<path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/>',
    "refresh": (
        '<path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>'
        '<path d="M3 3v5h5"/>'
        '<path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/>'
        '<path d="M16 16h5v5"/>'
    ),
    "download": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>'
        '<polyline points="7 10 12 15 17 10"/>'
        '<line x1="12" y1="15" x2="12" y2="3"/>'
    ),
    "x": '<path d="M18 6 6 18M6 6l12 12"/>',
    "external": (
        '<path d="M15 3h6v6"/>'
        '<path d="M10 14 21 3"/>'
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'
    ),
}

MATERIAL_ICONS: dict[str, str] = {
    "search": ":material/search:",
    "book": ":material/menu_book:",
    "db": ":material/database:",
    "table": ":material/table_chart:",
    "check": ":material/check:",
    "clock": ":material/schedule:",
    "user": ":material/person:",
    "arrow": ":material/arrow_forward:",
    "chev": ":material/chevron_right:",
    "filter": ":material/filter_list:",
    "tag": ":material/label:",
    "lock": ":material/lock:",
    "link": ":material/link:",
    "pin": ":material/push_pin:",
    "compass": ":material/explore:",
    "shield": ":material/shield:",
    "activity": ":material/monitoring:",
    "barChart": ":material/bar_chart:",
    "plus": ":material/add:",
    "trash": ":material/delete:",
    "edit": ":material/edit:",
    "refresh": ":material/refresh:",
    "download": ":material/download:",
    "x": ":material/close:",
    "external": ":material/open_in_new:",
    "home": ":material/home:",
    "dashboard": ":material/dashboard:",
    "logout": ":material/logout:",
    "login": ":material/login:",
    "sync": ":material/sync:",
    "palette": ":material/palette:",
    "manage_accounts": ":material/manage_accounts:",
}


def svg_to_data_uri(svg: str) -> str:
    """Encode an SVG string as a base64 ``data:image/svg+xml`` URI safe for ``<img>`` and CSS ``mask``."""
    encoded = base64.b64encode(svg.encode("utf-8")).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


@lru_cache(maxsize=1)
def get_favicon_data_uri() -> str:
    """Return a base64 ``data:`` URI for the bundled platform favicon (PNG with SVG fallback)."""
    if FAVICON_PATH.exists():
        encoded = base64.b64encode(FAVICON_PATH.read_bytes()).decode("ascii")
        return f"data:image/png;base64,{encoded}"
    return svg_to_data_uri(LOGO_MARK_RAW_SVG)


def inline_icon_svg(name: str, *, size: int = 16, color: str = "currentColor") -> str:
    """Return a DOMPurify-safe decorative editorial stroke icon using CSS ``mask`` + base64 SVG."""
    body = _SVG_PATHS.get(name)
    if not body:
        return ""
    safe_size = max(8, min(int(size), 64))
    safe_color = _html.escape(color or "currentColor", quote=True)
    safe_name = _html.escape(name, quote=True)
    data_uri = svg_to_data_uri(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{safe_size}" height="{safe_size}" '
        'viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="1.5" '
        f'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    )
    style = (
        f"display:inline-block;width:{safe_size}px;height:{safe_size}px;flex:0 0 auto;"
        f"background-color:{safe_color};"
        f"-webkit-mask:url('{data_uri}') no-repeat center/contain;"
        f"mask:url('{data_uri}') no-repeat center/contain;"
    )
    return f'<span aria-hidden="true" class="platform-icon platform-icon-{safe_name}" style="{style}"></span>'


def material_icon(name: str) -> str | None:
    """Return the Streamlit Material Symbol token (``:material/...:``) for a logical icon name."""
    return MATERIAL_ICONS.get(name)


def build_wordmark_svg(title: str = "Data Portal") -> str:
    """Return a DOMPurify-safe editorial brand wordmark (base64 logo image + Fraunces title + § accent)."""
    clean_title = (title or "Data Portal").strip() or "Data Portal"
    logo_uri = svg_to_data_uri(LOGO_MARK_RAW_SVG)
    safe_title = _html.escape(clean_title, quote=True)
    return (
        f'<div class="platform-wordmark" role="img" aria-label="{safe_title}" '
        'style="display:inline-flex;align-items:center;gap:.65rem;margin-bottom:1rem;">'
        f'<img class="platform-default-logo" src="{logo_uri}" width="44" height="44" alt="" '
        'aria-hidden="true" style="width:44px;height:44px;display:block;flex:0 0 auto;" />'
        '<span style="font:500 clamp(1.45rem,2.4vw,1.9rem)/1.1 var(--font-display);'
        'color:var(--ink);letter-spacing:-.02em;">'
        f'{_html.escape(clean_title)}<span style="color:var(--accent);margin-left:.35rem;">§</span></span>'
        "</div>"
    )


__all__ = [
    "FAVICON_PATH",
    "LOGO_MARK_PATH",
    "LOGO_MARK_RAW_SVG",
    "MATERIAL_ICONS",
    "build_wordmark_svg",
    "get_favicon_data_uri",
    "inline_icon_svg",
    "material_icon",
    "svg_to_data_uri",
]
