"""Shared editorial HTML/Streamlit components for Data Platform apps."""

from __future__ import annotations

import html as _html
from typing import Any, Callable, Mapping, Sequence

import streamlit as st
from platform_core.auth import safe_external_href

from platform_ui.i18n import format_number_locale
from platform_ui.icons import inline_icon_svg, material_icon

_BADGE_VARIANTS = frozenset({"default", "granted", "restricted", "info", "accent"})


def badge_html(label: str, *, variant: str = "default", icon: str | None = None) -> str:
    """Return escaped HTML for an editorial status or category badge."""
    safe_variant = variant if variant in _BADGE_VARIANTS else "default"
    icon_svg = inline_icon_svg(icon, size=11) if icon else ""
    return (
        f'<span class="platform-badge platform-badge-{safe_variant}">'
        f"{icon_svg}<span>{_html.escape(str(label))}</span></span>"
    )


def eyebrow_html(text: str, *, icon: str | None = None) -> str:
    """Return escaped HTML for a mono/uppercase editorial eyebrow label."""
    icon_svg = inline_icon_svg(icon, size=12) if icon else ""
    return f'<div class="platform-eyebrow">{icon_svg}<span>{_html.escape(str(text))}</span></div>'


def render_eyebrow(text: str, *, icon: str | None = None) -> None:
    """Render an editorial eyebrow label via ``st.html``."""
    st.html(eyebrow_html(text, icon=icon))


def render_section_header(
    title: str,
    *,
    eyebrow: str | None = None,
    subtitle: str | None = None,
    level: int = 2,
) -> None:
    """Render an editorial section header with optional eyebrow, subtitle, and bottom ink rule."""
    safe_level = level if level in (1, 2, 3, 4) else 2
    eyebrow_block = eyebrow_html(eyebrow) if eyebrow else ""
    subtitle_block = f'<p class="platform-section-subtitle">{_html.escape(subtitle)}</p>' if subtitle else ""
    st.html(
        f'<div class="platform-section-header">'
        f"{eyebrow_block}"
        f'<h{safe_level} class="platform-section-title">{_html.escape(title)}</h{safe_level}>'
        f"{subtitle_block}"
        f"</div>"
    )


def render_kpi_strip(items: Sequence[Mapping[str, Any]]) -> None:
    """Render a responsive editorial KPI strip from ``[{eyebrow, value, suffix?, meta?}]``."""
    if not items:
        return
    cells: list[str] = []
    for item in items:
        eb = _html.escape(str(item.get("eyebrow") or ""))
        val = _html.escape(str(item.get("value") or ""))
        suffix = str(item.get("suffix") or "")
        meta = str(item.get("meta") or "")
        suffix_html = f'<span class="platform-kpi-suffix">{_html.escape(suffix)}</span>' if suffix else ""
        meta_html = f'<div class="platform-kpi-meta">{_html.escape(meta)}</div>' if meta else ""
        cells.append(
            f'<div class="platform-kpi-cell">'
            f'<div class="platform-eyebrow">{eb}</div>'
            f'<div class="platform-kpi-value">{val}{suffix_html}</div>'
            f"{meta_html}"
            f"</div>"
        )
    st.html(f'<div class="platform-kpi-strip">{"".join(cells)}</div>')


def render_bar_list(items: Sequence[Mapping[str, Any]], *, aria_label: str = "") -> None:
    """Render editorial horizontal bar breakdowns from ``[{label, summary, value, max_value? | pct?}]``."""
    if not items:
        return
    max_val = max(
        1.0,
        max((float(item.get("max_value") or item.get("value") or 0) for item in items), default=1.0),
    )
    rows_html: list[str] = []
    for item in items:
        label = _html.escape(str(item.get("label") or ""))
        summary = _html.escape(str(item.get("summary") or ""))
        if "pct" in item and item["pct"] is not None:
            pct = max(0, min(100, int(round(float(item["pct"])))))
        else:
            val = float(item.get("value") or 0)
            pct = max(0, min(100, int(round((val / max_val) * 100))))
        rows_html.append(
            f'<div class="platform-bar-row">'
            f'<div class="platform-bar-head"><strong>{label}</strong>'
            f'<span class="platform-bar-summary">{summary}</span></div>'
            f'<div class="platform-bar-track" role="progressbar" aria-valuenow="{pct}" '
            f'aria-valuemin="0" aria-valuemax="100" aria-label="{label}: {summary}">'
            f'<div class="platform-bar-fill" style="width:{pct}%;"></div></div>'
            f"</div>"
        )
    aria_attr = f' aria-label="{_html.escape(aria_label, quote=True)}"' if aria_label else ""
    st.html(f'<div class="platform-bar-list"{aria_attr}>{"".join(rows_html)}</div>')


def _render_table_cell(cell: str | Mapping[str, Any]) -> str:
    if isinstance(cell, str):
        return _html.escape(cell)
    parts: list[str] = []
    badge = cell.get("badge")
    if isinstance(badge, (tuple, list)) and len(badge) >= 2:
        b_label = str(badge[0])
        b_var = str(badge[1])
        b_icon = str(badge[2]) if len(badge) > 2 and badge[2] else None
        parts.append(badge_html(b_label, variant=b_var, icon=b_icon))
    text = cell.get("text")
    if text is not None and str(text) != "":
        safe_text = _html.escape(str(text))
        href = safe_external_href(str(cell.get("href") or ""))
        if href:
            safe_href = _html.escape(href, quote=True)
            ext = inline_icon_svg("external", size=12)
            parts.append(
                f'<a href="{safe_href}" target="_blank" rel="noopener noreferrer" class="platform-table-link">'
                f"{safe_text}{ext}</a>"
            )
        elif cell.get("mono"):
            parts.append(f'<span class="platform-mono">{safe_text}</span>')
        else:
            parts.append(f'<span class="platform-cell-text">{safe_text}</span>')
    subtext = cell.get("subtext")
    if subtext:
        cls = "platform-cell-subtext platform-mono" if cell.get("subtext_mono", True) else "platform-cell-subtext"
        parts.append(f'<div class="{cls}">{_html.escape(str(subtext))}</div>')
    return "".join(parts) if parts else "—"


def render_editorial_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str | Mapping[str, Any]]],
    *,
    caption: str = "",
    right_align_cols: set[int] | None = None,
) -> None:
    """Render an accessible editorial HTML table with escaped cell content."""
    right_cols = right_align_cols or set()
    caption_html = f'<caption class="platform-sr-only">{_html.escape(caption)}</caption>' if caption else ""
    th_cells = "".join(
        f'<th scope="col"{cls}>{_html.escape(h)}</th>'
        for idx, h in enumerate(headers)
        for cls in (' class="platform-num"' if idx in right_cols else "",)
    )
    body_rows: list[str] = []
    for row in rows:
        tds = "".join(
            f"<td{cls}>{_render_table_cell(cell)}</td>"
            for idx, cell in enumerate(row)
            for cls in (' class="platform-num"' if idx in right_cols else "",)
        )
        body_rows.append(f"<tr>{tds}</tr>")
    st.html(
        '<div class="platform-table-wrap">'
        '<table class="platform-editorial-table">'
        f"{caption_html}<thead><tr>{th_cells}</tr></thead>"
        f'<tbody>{"".join(body_rows)}</tbody>'
        "</table></div>"
    )


def render_notice_strip(
    body: str,
    *,
    title: str | None = None,
    badge: str | None = None,
    badge_variant: str = "default",
    icon: str | None = None,
    meta: str | None = None,
) -> None:
    """Render an editorial callout / announcement strip with accent left border."""
    icon_html = inline_icon_svg(icon, size=15, color="var(--accent)") if icon else ""
    badge_part = badge_html(badge, variant=badge_variant) if badge else ""
    meta_part = f'<span class="platform-notice-meta">{_html.escape(meta)}</span>' if meta else ""
    top_line = (
        f'<div class="platform-notice-top">{badge_part}{meta_part}</div>'
        if (badge_part or meta_part)
        else ""
    )
    title_html = f'<strong class="platform-notice-title">{_html.escape(title)}</strong> ' if title else ""
    body_html = f'<span class="platform-notice-body">{_html.escape(body)}</span>'
    st.html(
        f'<div class="platform-notice-strip" role="status">'
        f"{icon_html}"
        f'<div class="platform-notice-content">{top_line}<div>{title_html}{body_html}</div></div>'
        f"</div>"
    )


def render_pillar_header_html(index_label: str, title: str, description: str) -> str:
    """Return escaped HTML for an editorial 3-pillar card header & description."""
    return (
        '<div class="platform-pillar-body">'
        f'<div class="platform-pillar-index">{_html.escape(index_label)}</div>'
        f'<h3 class="platform-pillar-title">{_html.escape(title)}</h3>'
        f'<p class="platform-pillar-desc">{_html.escape(description)}</p>'
        "</div>"
    )


def render_editorial_card_body(
    *,
    eyebrow: str,
    title: str,
    description: str = "",
    badge: tuple[str, str, str | None] | None = None,
    meta_lines: Sequence[str] = (),
) -> None:
    """Render a compact magazine-style card body (eyebrow + badge row, Manrope title, meta, description)."""
    badge_part = ""
    if badge is not None:
        b_label, b_variant, b_icon = badge
        badge_part = badge_html(b_label, variant=b_variant, icon=b_icon)
    meta_html = "".join(
        f'<div class="platform-card-meta">{_html.escape(line)}</div>'
        for line in meta_lines
        if str(line).strip()
    )
    desc_html = (
        f'<p class="platform-card-desc">{_html.escape(description)}</p>'
        if str(description).strip()
        else ""
    )
    st.html(
        '<div class="platform-card-body">'
        f'<div class="platform-card-top"><span class="platform-eyebrow">{_html.escape(eyebrow)}</span>{badge_part}</div>'
        f'<h3 class="platform-card-title">{_html.escape(title)}</h3>'
        f"{meta_html}"
        f"{desc_html}"
        "</div>"
    )


def drawer_header_html(
    title: str,
    *,
    icon: str | None = None,
    count: int | None = None,
    count_variant: str = "accent",
    locale: str = "en",
) -> str:
    """Return escaped HTML for an editorial drawer/shelf header with optional icon and count badge."""
    icon_block = (
        f'<span class="platform-drawer-icon">{inline_icon_svg(icon, size=14)}</span>'
        if icon
        else ""
    )
    count_block = (
        badge_html(format_number_locale(count, locale=locale), variant=count_variant)
        if count is not None
        else ""
    )
    return (
        '<div class="platform-drawer-head">'
        f'<span class="platform-drawer-title">{icon_block}{_html.escape(str(title))}</span>'
        f"{count_block}</div>"
    )


def render_drawer_header(
    title: str,
    *,
    icon: str | None = None,
    count: int | None = None,
    count_variant: str = "accent",
    locale: str = "en",
) -> None:
    """Render an editorial drawer/shelf header via ``st.html``."""
    st.html(
        drawer_header_html(
            title,
            icon=icon,
            count=count,
            count_variant=count_variant,
            locale=locale,
        )
    )


def kbd_hint_html(keys: str, *, aria_hidden: bool = True) -> str:
    """Return escaped HTML for a compact keyboard shortcut pill (e.g. ``⌘K``)."""
    aria_attr = ' aria-hidden="true"' if aria_hidden else ""
    return f'<span class="platform-kbd-hint"{aria_attr}>{_html.escape(str(keys))}</span>'


def render_kbd_hint(keys: str, *, align: str = "right", aria_hidden: bool = True) -> None:
    """Render a keyboard shortcut pill inside a flex container via ``st.html``."""
    justify = {"left": "flex-start", "center": "center", "right": "flex-end"}.get(align, "flex-end")
    st.html(f'<div style="display:flex;justify-content:{justify};">{kbd_hint_html(keys, aria_hidden=aria_hidden)}</div>')


def badge_row_html(
    badges: Sequence[str | Mapping[str, Any]],
    *,
    margin_top: str = "8px",
) -> str:
    """Return escaped HTML for a horizontal wrapping strip of badges."""
    rendered: list[str] = []
    for item in badges:
        if isinstance(item, str):
            rendered.append(item)
        else:
            rendered.append(
                badge_html(
                    str(item.get("label") or ""),
                    variant=str(item.get("variant") or "default"),
                    icon=item.get("icon"),
                )
            )
    safe_margin = _html.escape(str(margin_top), quote=True)
    return f'<div class="platform-badge-row" style="margin-top:{safe_margin};">{"".join(rendered)}</div>'


def render_badge_row(
    badges: Sequence[str | Mapping[str, Any]],
    *,
    margin_top: str = "8px",
) -> None:
    """Render a horizontal wrapping strip of badges via ``st.html``."""
    if badges:
        st.html(badge_row_html(badges, margin_top=margin_top))


def build_brand_preview_card_html(
    company_name: str,
    tokens: Mapping[str, str],
    *,
    mode_label: str,
    sample_text: str = "",
    cta_label: str = "",
    logo_html: str | None = None,
    card_class: str = "platform-brand-preview-card",
) -> str:
    """Return escaped HTML for a live light/dark brand token preview card."""
    paper = _html.escape(str(tokens.get("paper") or "#FAF7F0"), quote=True)
    paper_deep = _html.escape(str(tokens.get("paper_deep") or "#F2ECE0"), quote=True)
    ink = _html.escape(str(tokens.get("ink") or "#14110C"), quote=True)
    ink_60 = _html.escape(str(tokens.get("ink_60") or "#5C5447"), quote=True)
    accent = _html.escape(str(tokens.get("accent") or "#B8362A"), quote=True)
    border = _html.escape(str(tokens.get("border_control") or "#BFB7A6"), quote=True)
    safe_name = _html.escape(str(company_name))
    safe_mode = _html.escape(str(mode_label))
    safe_class = _html.escape(str(card_class or "platform-brand-preview-card"), quote=True)

    header_block = (
        f'<div class="platform-brand">{logo_html}<strong>{safe_name}</strong></div>'
        if logo_html
        else f'<div style="font:600 1.2rem/1.2 var(--font-display);margin:.3rem 0 .45rem;color:{ink};">{safe_name}</div>'
    )
    footer_block = ""
    if sample_text or cta_label:
        cta_part = (
            f'<span style="background:{accent};color:{paper};padding:.22rem .55rem;font-size:.72rem;font-weight:600;border-radius:2px;">'
            f"{_html.escape(str(cta_label))}</span>"
            if cta_label
            else ""
        )
        footer_block = (
            f'<div style="background:{paper_deep};padding:.5rem .65rem;border:1px solid {border};'
            f'display:flex;justify-content:space-between;align-items:center;gap:.5rem;">'
            f'<span style="font-size:.76rem;color:{ink_60};">{_html.escape(str(sample_text))}</span>'
            f"{cta_part}</div>"
        )

    return (
        f'<div class="{safe_class}" style="--sample-paper:{paper};--sample-ink:{ink};--sample-accent:{accent};'
        f'background:{paper};color:{ink};border:1px solid {border};border-top:3px solid {accent};">'
        f'<div style="font:600 .7rem/1.2 var(--font-mono);letter-spacing:.1em;text-transform:uppercase;color:{ink_60};">'
        f"{safe_mode}</div>"
        f"{header_block}"
        f"{footer_block}</div>"
    )


def render_brand_preview_cards(
    company_name: str,
    light_tokens: Mapping[str, str],
    dark_tokens: Mapping[str, str],
    *,
    light_label: str = "Light",
    dark_label: str = "Dark",
    sample_text: str = "",
    cta_label: str = "",
    logo_html: str | None = None,
) -> None:
    """Render side-by-side light and dark brand token preview cards via ``st.html``."""
    cards = [
        build_brand_preview_card_html(
            company_name,
            tokens,
            mode_label=mode_label,
            sample_text=sample_text,
            cta_label=cta_label,
            logo_html=logo_html,
        )
        for mode_label, tokens in ((light_label, light_tokens), (dark_label, dark_tokens))
    ]
    st.html(f'<div class="platform-brand-preview-grid">{"".join(cards)}</div>')


def render_selector_grid(
    options: Sequence[Mapping[str, Any]],
    *,
    selected: str,
    key_prefix: str,
    columns: int = 2,
    gap: str = "small",
    stretch: bool = True,
    equal_height: bool = True,
    container_key: str | None = None,
) -> str | None:
    """Render an editorial grid or horizontal strip of toggle buttons; return clicked option ID or ``None``."""
    clicked_id: str | None = None

    def _draw_button(opt: Mapping[str, Any]) -> None:
        nonlocal clicked_id
        opt_id = str(opt["id"])
        btn_kwargs: dict[str, Any] = {
            "key": str(opt.get("key") or f"{key_prefix}{opt_id}"),
            "type": "primary" if selected == opt_id else "secondary",
        }
        if opt.get("help"):
            btn_kwargs["help"] = str(opt["help"])
        if opt.get("icon"):
            btn_kwargs["icon"] = material_icon(str(opt["icon"]))
        if stretch:
            btn_kwargs["width"] = "stretch"
        if st.button(str(opt["label"]), **btn_kwargs):
            clicked_id = opt_id

    if columns <= 0:
        ctx_kwargs: dict[str, Any] = {"horizontal": True, "gap": gap}
        if container_key:
            ctx_kwargs["key"] = container_key
        with st.container(**ctx_kwargs):
            for opt in options:
                _draw_button(opt)
        return clicked_id

    def _draw_grid() -> None:
        for idx in range(0, len(options), columns):
            row_cols = st.columns(columns, gap=gap)
            for col, opt in zip(row_cols, options[idx : idx + columns]):
                with col:
                    _draw_button(opt)

    clean_prefix = key_prefix.strip("_") or "items"
    grid_key = (
        container_key
        if (container_key and container_key.startswith("platform_selector_grid_"))
        else (f"platform_selector_grid_{clean_prefix}" if equal_height else container_key)
    )
    if container_key and grid_key != container_key:
        with st.container(key=container_key):
            with st.container(key=grid_key):
                _draw_grid()
    elif grid_key:
        with st.container(key=grid_key):
            _draw_grid()
    else:
        _draw_grid()
    return clicked_id


def render_suggestion_chips(
    items: Sequence[str | Mapping[str, Any]],
    *,
    key_prefix: str,
    columns: int = 2,
    icon: str | None = "tag",
    gap: str = "small",
    on_select: Callable[[str], None] | None = None,
    container_key: str | None = None,
) -> str | None:
    """Render non-clipping editorial prompt/filter suggestion chips in an equal-height grid."""
    clicked_value: str | None = None
    clean_prefix = key_prefix.strip("_") or "chips"
    chip_grid_key = (
        container_key
        if (container_key and container_key.startswith("platform_chip_grid_"))
        else f"platform_chip_grid_{clean_prefix}"
    )

    def _draw_chip(idx: int, raw: str | Mapping[str, Any]) -> None:
        nonlocal clicked_value
        if isinstance(raw, str):
            label = raw
            value = raw
            item_key = f"{key_prefix}{idx + 1}"
            item_help = raw
            item_icon = icon
        else:
            label = str(raw.get("label") or raw.get("value") or "")
            value = str(raw.get("value") if raw.get("value") is not None else label)
            item_key = str(raw.get("key") or f"{key_prefix}{idx + 1}")
            item_help = str(raw.get("help") or label)
            item_icon = raw.get("icon", icon)
        btn_kwargs: dict[str, Any] = {"key": item_key, "help": item_help}
        if item_icon:
            btn_kwargs["icon"] = material_icon(str(item_icon))
        if columns > 0:
            btn_kwargs["width"] = "stretch"
        if on_select is not None:
            btn_kwargs["on_click"] = on_select
            btn_kwargs["args"] = (value,)
        if st.button(label, **btn_kwargs):
            clicked_value = value

    def _draw_chips() -> None:
        if columns <= 0:
            with st.container(key=chip_grid_key, horizontal=True, gap=gap):
                for idx, item in enumerate(items):
                    _draw_chip(idx, item)
            return
        with st.container(key=chip_grid_key):
            for row_start in range(0, len(items), columns):
                row_cols = st.columns(columns, gap=gap)
                for offset, (col, item) in enumerate(zip(row_cols, items[row_start : row_start + columns])):
                    with col:
                        _draw_chip(row_start + offset, item)

    if container_key and chip_grid_key != container_key:
        with st.container(key=container_key):
            _draw_chips()
    else:
        _draw_chips()
    return clicked_value


__all__ = [
    "badge_html",
    "badge_row_html",
    "build_brand_preview_card_html",
    "drawer_header_html",
    "eyebrow_html",
    "kbd_hint_html",
    "render_badge_row",
    "render_bar_list",
    "render_brand_preview_cards",
    "render_drawer_header",
    "render_editorial_card_body",
    "render_editorial_table",
    "render_eyebrow",
    "render_kbd_hint",
    "render_kpi_strip",
    "render_notice_strip",
    "render_pillar_header_html",
    "render_section_header",
    "render_selector_grid",
    "render_suggestion_chips",
]
