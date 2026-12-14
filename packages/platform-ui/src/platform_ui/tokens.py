"""Editorial Light & Dark design tokens, WCAG 2.1 AA contrast validation, and magic-byte logo checks."""

from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import urlparse

MAX_LOGO_BYTES = 256 * 1024  # 256 KB
ALLOWED_THEME_MODES = ("system", "light", "dark")
THEME_SELECTOR_MODES: tuple[str, ...] = ("light", "dark")

TOKEN_KEYS: tuple[str, ...] = (
    "paper",
    "paper_deep",
    "paper_ink",
    "ink",
    "ink_90",
    "ink_80",
    "ink_60",
    "ink_40",
    "ink_20",
    "ink_10",
    "border_control",
    "accent",
    "accent_ink",
    "accent_wash",
    "forest",
    "forest_wash",
    "ochre",
    "ochre_wash",
    "deepblue",
    "deepblue_wash",
)

DEFAULT_LIGHT_TOKENS: dict[str, str] = {
    "paper": "#FAF7F0",
    "paper_deep": "#F2EDE1",
    "paper_ink": "#E8E1D0",
    "ink": "#14110C",
    "ink_90": "#2A2620",
    "ink_80": "#3D3830",
    "ink_60": "#6B645A",
    "ink_40": "#6E675C",
    "ink_20": "#C9C2B4",
    "ink_10": "#DCD6C8",
    "border_control": "#857D72",
    "accent": "#B8362A",
    "accent_ink": "#8C271E",
    "accent_wash": "#F3DFD9",
    "forest": "#3F5E3A",
    "forest_wash": "#E3E9DE",
    "ochre": "#785210",
    "ochre_wash": "#F0E5CC",
    "deepblue": "#2B4A6B",
    "deepblue_wash": "#DDE4EC",
}

DEFAULT_DARK_TOKENS: dict[str, str] = {
    "paper": "#161412",
    "paper_deep": "#201D19",
    "paper_ink": "#2D2923",
    "ink": "#F5F1E8",
    "ink_90": "#E5DFD3",
    "ink_80": "#D3CBBF",
    "ink_60": "#B2A99B",
    "ink_40": "#9E9587",
    "ink_20": "#474139",
    "ink_10": "#332E28",
    "border_control": "#8A8175",
    "accent": "#E36B5E",
    "accent_ink": "#F08C81",
    "accent_wash": "#3B201D",
    "forest": "#7FB377",
    "forest_wash": "#1F2E1D",
    "ochre": "#E0B256",
    "ochre_wash": "#332917",
    "deepblue": "#7FA6CC",
    "deepblue_wash": "#1D2A38",
}

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _srgb_channel(byte_val: int) -> float:
    c = byte_val / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    """Compute WCAG 2.1 relative luminance for a ``#RRGGBB`` hex color."""
    if not _HEX_COLOR_RE.fullmatch(hex_color or ""):
        raise ValueError(f"Invalid hex color: {hex_color!r}")
    r = _srgb_channel(int(hex_color[1:3], 16))
    g = _srgb_channel(int(hex_color[3:5], 16))
    b = _srgb_channel(int(hex_color[5:7], 16))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg: str, bg: str) -> float:
    """Return WCAG 2.1 contrast ratio (1.0–21.0) between two ``#RRGGBB`` colors."""
    l1 = relative_luminance(fg)
    l2 = relative_luminance(bg)
    lighter, darker = max(l1, l2), min(l1, l2)
    return round((lighter + 0.05) / (darker + 0.05), 2)


def normalize_tokens(
    raw: Mapping[str, Any] | None,
    defaults: Mapping[str, str],
) -> dict[str, str]:
    """Merge candidate token overrides onto ``defaults`` and enforce ``#RRGGBB`` format."""
    merged = dict(defaults)
    if raw:
        unknown = set(raw) - set(TOKEN_KEYS)
        if unknown:
            raise ValueError(f"Unsupported brand token keys: {', '.join(sorted(unknown))}")
        for key, val in raw.items():
            if not isinstance(val, str) or not _HEX_COLOR_RE.fullmatch(val.strip()):
                raise ValueError(f"Token '{key}' must be a 6-digit hex color (#RRGGBB).")
            merged[key] = val.strip().upper()
    return merged


def validate_palette_contrast(
    light_tokens: Mapping[str, str] = DEFAULT_LIGHT_TOKENS,
    dark_tokens: Mapping[str, str] = DEFAULT_DARK_TOKENS,
) -> tuple[bool, list[dict[str, Any]]]:
    """Verify WCAG 2.1 AA contrast across Editorial Light and Dark palettes."""
    checks: list[dict[str, Any]] = []
    text_fg_keys = ("ink", "ink_90", "ink_80", "ink_60", "ink_40", "accent")
    surfaces = ("paper", "paper_deep")

    for mode, tokens in (("light", light_tokens), ("dark", dark_tokens)):
        for bg_key in surfaces:
            bg = tokens[bg_key]
            for fg_key in text_fg_keys:
                fg = tokens[fg_key]
                ratio = contrast_ratio(fg, bg)
                checks.append(
                    {
                        "mode": mode,
                        "pair": f"{fg_key} on {bg_key}",
                        "fg": fg,
                        "bg": bg,
                        "ratio": ratio,
                        "required": 4.5,
                        "passed": ratio >= 4.5,
                    }
                )
            border_fg = tokens["border_control"]
            border_ratio = contrast_ratio(border_fg, bg)
            checks.append(
                {
                    "mode": mode,
                    "pair": f"border_control on {bg_key}",
                    "fg": border_fg,
                    "bg": bg,
                    "ratio": border_ratio,
                    "required": 3.0,
                    "passed": border_ratio >= 3.0,
                }
            )

    return all(c["passed"] for c in checks), checks


def validate_extended_contrast(
    light_tokens: Mapping[str, str] = DEFAULT_LIGHT_TOKENS,
    dark_tokens: Mapping[str, str] = DEFAULT_DARK_TOKENS,
) -> tuple[bool, list[dict[str, Any]]]:
    """Verify WCAG 2.1 AA (4.5:1) across button, badge, and card/table foreground/background token pairs."""
    pairs = (
        ("paper", "ink"),
        ("paper", "ink_90"),
        ("paper", "accent"),
        ("paper", "accent_ink"),
        ("forest", "forest_wash"),
        ("ochre", "ochre_wash"),
        ("deepblue", "deepblue_wash"),
        ("accent_ink", "accent_wash"),
        ("ink_90", "paper"),
        ("ink_90", "paper_deep"),
        ("ink_60", "paper"),
        ("ink_60", "paper_deep"),
    )
    checks: list[dict[str, Any]] = []
    for mode, tokens in (("light", light_tokens), ("dark", dark_tokens)):
        for fg_key, bg_key in pairs:
            fg, bg = tokens[fg_key], tokens[bg_key]
            ratio = contrast_ratio(fg, bg)
            checks.append(
                {
                    "mode": mode,
                    "pair": f"{fg_key} on {bg_key}",
                    "fg": fg,
                    "bg": bg,
                    "ratio": ratio,
                    "required": 4.5,
                    "passed": ratio >= 4.5,
                }
            )
    return all(c["passed"] for c in checks), checks


def validate_logo_bytes(
    data: bytes,
    *,
    alt_en: str = "",
    alt_fr: str = "",
) -> str:
    """Validate uploaded company logo magic bytes (PNG/JPEG/WEBP <= 256 KB) and bilingual alt text."""
    if not alt_en.strip() or not alt_fr.strip():
        raise ValueError("Both English (alt_en) and French (alt_fr) logo alt texts are required.")
    if not data:
        raise ValueError("Uploaded logo file is empty.")
    if len(data) > MAX_LOGO_BYTES:
        raise ValueError(f"Logo exceeds maximum size of {MAX_LOGO_BYTES // 1024} KB.")

    head = data[:512].lstrip().lower()
    if (
        head.startswith(b"<svg")
        or head.startswith(b"<?xml")
        or head.startswith(b"<!doctype")
        or head.startswith(b"<html")
        or b"<script" in head
    ):
        raise ValueError("SVG and HTML payloads are rejected for uploaded company logos.")

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"

    raise ValueError("Unsupported logo format. Only PNG, JPEG, and WEBP images are allowed.")


def sanitize_logo_url(url: str) -> str:
    """Allow safe relative paths (``/...``) or ``http(s)://`` URLs; reject ``javascript:`` / ``data:``."""
    stripped = (url or "").strip()
    if not stripped or any(ch in stripped for ch in ("\r", "\n", "\x00", "\\")):
        raise ValueError("Logo URL must not be empty or contain control characters.")
    if stripped.startswith("/") and not stripped.startswith("//"):
        return stripped
    parsed = urlparse(stripped)
    if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
        return stripped
    raise ValueError("Logo URL must be a relative path (/...) or http(s):// URL.")


__all__ = [
    "ALLOWED_THEME_MODES",
    "DEFAULT_DARK_TOKENS",
    "DEFAULT_LIGHT_TOKENS",
    "MAX_LOGO_BYTES",
    "THEME_SELECTOR_MODES",
    "TOKEN_KEYS",
    "contrast_ratio",
    "normalize_tokens",
    "relative_luminance",
    "sanitize_logo_url",
    "validate_extended_contrast",
    "validate_logo_bytes",
    "validate_palette_contrast",
]
