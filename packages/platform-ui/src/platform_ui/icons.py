"""Editorial SVG icon library, Material Symbol mappings, wordmark builder, and favicon asset path."""

from __future__ import annotations

import html as _html
from pathlib import Path

FAVICON_PATH = Path(__file__).resolve().parent / "assets" / "favicon.png"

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


def inline_icon_svg(name: str, *, size: int = 16, color: str = "currentColor") -> str:
    """Return a decorative inline SVG icon matching the editorial stroke icon set."""
    body = _SVG_PATHS.get(name)
    if not body:
        return ""
    safe_size = max(8, min(int(size), 64))
    safe_color = _html.escape(color or "currentColor", quote=True)
    return (
        f'<svg width="{safe_size}" height="{safe_size}" viewBox="0 0 24 24" fill="none" '
        f'stroke="{safe_color}" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" '
        f'aria-hidden="true" focusable="false" class="platform-icon platform-icon-{_html.escape(name, quote=True)}">'
        f"{body}</svg>"
    )


def material_icon(name: str) -> str | None:
    """Return the Streamlit Material Symbol token (``:material/...:``) for a logical icon name."""
    return MATERIAL_ICONS.get(name)


def build_wordmark_svg(title: str = "Data Portal") -> str:
    """Return an editorial theme-aware SVG wordmark (framed card mark + Fraunces title + § accent)."""
    clean_title = (title or "Data Portal").strip() or "Data Portal"
    width = max(300, min(560, 125 + len(clean_title) * 18))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} 76" fill="none" '
        f'class="platform-wordmark-svg" role="img" aria-label="{_html.escape(clean_title, quote=True)}">'
        '<g transform="translate(4,12)">'
        '<rect x="0.5" y="0.5" width="51" height="51" rx="1" fill="var(--paper)" stroke="var(--ink)" stroke-width="1.25"/>'
        '<line x1="0.5" y1="13" x2="51.5" y2="13" stroke="var(--ink)" stroke-width="1"/>'
        '<circle cx="7" cy="6.5" r="2.2" fill="var(--accent)"/>'
        '<line x1="6" y1="22" x2="46" y2="22" stroke="var(--ink-20)" stroke-width="1"/>'
        '<line x1="6" y1="30" x2="46" y2="30" stroke="var(--ink-20)" stroke-width="1"/>'
        '<line x1="6" y1="38" x2="36" y2="38" stroke="var(--ink-20)" stroke-width="1"/>'
        "</g>"
        '<text x="72" y="46" font-family="var(--font-display)" font-size="32" font-weight="500" '
        'fill="var(--ink)" letter-spacing="-0.5">'
        f'{_html.escape(clean_title)}<tspan fill="var(--accent)" dx="10">§</tspan></text>'
        "</svg>"
    )


__all__ = [
    "FAVICON_PATH",
    "MATERIAL_ICONS",
    "build_wordmark_svg",
    "inline_icon_svg",
    "material_icon",
]
