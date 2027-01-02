#!/usr/bin/env python3
"""Generate the Culvert workflow diagrams as paired light and dark SVGs in docs/images.

Tokens, shapes, and contrast floors follow the MinusPod Slate palette and UI-CONTRACT.md.
Standard library only. Output is deterministic, so a rerun leaves every file byte-identical.
"""

import colorsys
import re
from collections.abc import Callable
from pathlib import Path

Theme = dict[str, str]

FONT = "Roboto, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
OUT_DIR = Path(__file__).resolve().parent.parent / "docs" / "images"
W = 960
M = 24
INNER = W - 2 * M

# Slate light and dark HSL tokens matching MinusPod's frontend/src/index.css.
_LIGHT_HSL: dict[str, str] = {
    "background": "210 17% 95%",
    "foreground": "213 10% 17%",
    "card": "0 0% 100%",
    "card-foreground": "213 10% 17%",
    "muted": "210 10% 90%",
    "muted-foreground": "210 5% 32%",
    "secondary": "210 10% 90%",
    "secondary-foreground": "213 10% 17%",
    "border": "210 15% 85%",
    "primary": "194 66% 32.1%",
    "primary-on-tint": "194 66% 23.4%",
    "destructive": "1 82% 46.3%",
    "destructive-on-tint": "1 82% 29.7%",
    "success": "142.3 100% 23.5%",
    "success-on-tint": "142.3 100% 16.7%",
    "warning": "30.1 100% 31.7%",
    "warning-on-tint": "30.1 100% 22.8%",
    "c-purple": "271.5 81.3% 55.9%",
    "c-purple-on-tint": "271.5 81.3% 38.5%",
    "c-blue": "221.2 83.2% 53.3%",
    "c-blue-on-tint": "221.2 83.2% 37.5%",
    "c-teal": "175.3 77.4% 26.1%",
    "c-teal-on-tint": "175.3 77.4% 18.5%",
}

_DARK_HSL: dict[str, str] = {
    "background": "213 10% 17%",
    "foreground": "0 0% 98.1%",
    "card": "210 8% 25%",
    "card-foreground": "0 0% 100%",
    "muted": "210 6% 34%",
    "muted-foreground": "0 0% 83.2%",
    "secondary": "210 6% 34%",
    "secondary-foreground": "0 0% 80%",
    "border": "210 8% 22%",
    "primary": "194 66% 61%",
    "primary-on-tint": "194 66% 89.5%",
    "destructive": "1 82% 76%",
    "destructive-on-tint": "1 82% 93.7%",
    "success": "150.1 95.6% 44.8%",
    "success-on-tint": "150.1 95.6% 89.5%",
    "warning": "43.6 100% 50%",
    "warning-on-tint": "43.6 100% 93%",
    "c-purple": "270 95.2% 75.3%",
    "c-purple-on-tint": "270 95.2% 93%",
    "c-blue": "213.1 93.9% 67.8%",
    "c-blue-on-tint": "213.1 93.9% 91%",
    "c-teal": "172.5 66% 50.4%",
    "c-teal-on-tint": "172.5 66% 92%",
}


def _hsl_to_hex(expr: str) -> str:
    h, s, lightness = (float(v) for v in re.findall(r"[\d.]+", expr)[:3])
    r, g, b = colorsys.hls_to_rgb(h / 360.0, lightness / 100.0, s / 100.0)
    return f"#{round(r * 255):02X}{round(g * 255):02X}{round(b * 255):02X}"


def _hex_to_rgb(hx: str) -> tuple[int, int, int]:
    return int(hx[1:3], 16), int(hx[3:5], 16), int(hx[5:7], 16)


def tint(hexc: str, base: str, alpha: float = 0.20) -> str:
    """Alpha-blend a hex accent over a base hex surface."""
    r, g, b = _hex_to_rgb(hexc)
    br, bg, bb = _hex_to_rgb(base)

    def mix(c: int, d: int) -> int:
        return round(alpha * c + (1 - alpha) * d)

    return f"#{mix(r, br):02X}{mix(g, bg):02X}{mix(b, bb):02X}"


def _luminance(hx: str) -> float:
    def ch(v: float) -> float:
        v /= 255.0
        return v / 12.92 if v <= 0.03928 else float(((v + 0.055) / 1.055) ** 2.4)

    r, g, b = _hex_to_rgb(hx)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast_ratio(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    if la < lb:
        la, lb = lb, la
    return (la + 0.05) / (lb + 0.05)


def _build_theme(mode: str, raw_hsl: dict[str, str]) -> Theme:
    raw = {k: _hsl_to_hex(v) for k, v in raw_hsl.items()}
    bg = raw["background"]
    card = raw["card"]
    muted = raw["muted"]
    muted_fg = raw["muted-foreground"]
    sub_card = tint(muted, card, 0.40) if mode == "light" else tint(bg, card, 0.42)
    group_bg = tint(muted, bg, 0.35) if mode == "light" else tint(card, bg, 0.42)
    inner_border = raw["border"] if mode == "light" else tint(muted_fg, card, 0.20)
    lifeline = tint(muted_fg, bg, 0.32) if mode == "light" else tint(muted_fg, bg, 0.35)
    theme: Theme = {
        "mode": mode,
        "bg": bg,
        "card": card,
        "subCard": sub_card,
        "groupBg": group_bg,
        "fg": raw["foreground"],
        "cardFg": raw["card-foreground"],
        "muted": muted,
        "mutedFg": muted_fg,
        "secondary": raw["secondary"],
        "secondaryFg": raw["secondary-foreground"],
        "border": inner_border,
        "outerBorder": raw["border"],
        "lifeline": lifeline,
        "primary": raw["primary"],
        "primaryOnTint": raw["primary-on-tint"],
        "destructive": raw["destructive"],
        "destructiveOnTint": raw["destructive-on-tint"],
        "success": raw["success"],
        "successOnTint": raw["success-on-tint"],
        "warning": raw["warning"],
        "warningOnTint": raw["warning-on-tint"],
        "purple": raw["c-purple"],
        "purpleOnTint": raw["c-purple-on-tint"],
        "blue": raw["c-blue"],
        "blueOnTint": raw["c-blue-on-tint"],
        "teal": raw["c-teal"],
        "tealOnTint": raw["c-teal-on-tint"],
    }
    _verify_tokens(theme)
    return theme


def _verify_tokens(t: Theme) -> None:
    """Fail fast if any core or on-tint text pairing drops below UI-CONTRACT floors."""
    assert contrast_ratio(t["fg"], t["bg"]) >= 9.5, f"{t['mode']} fg/bg"
    assert contrast_ratio(t["cardFg"], t["card"]) >= 9.5, f"{t['mode']} cardFg/card"
    assert contrast_ratio(t["mutedFg"], t["card"]) >= 7.0, f"{t['mode']} mutedFg/card"
    assert contrast_ratio(t["mutedFg"], t["bg"]) >= 7.0, f"{t['mode']} mutedFg/bg"
    assert contrast_ratio(t["secondaryFg"], t["muted"]) >= 4.5, f"{t['mode']} neutral badge"
    for tone in ("primary", "destructive", "success", "warning", "purple", "blue", "teal"):
        ont = t[f"{tone}OnTint"]
        for alpha in (0.10, 0.12, 0.20):
            surface = tint(t[tone], t["card"], alpha)
            ratio = contrast_ratio(ont, surface)
            assert ratio >= 4.5, f"{t['mode']} {tone} on {alpha}: {ratio:.2f}"


LIGHT: Theme = _build_theme("light", _LIGHT_HSL)
DARK: Theme = _build_theme("dark", _DARK_HSL)


def text_w(s: str, size: float = 12, weight: int = 400) -> float:
    """Estimate sans-serif pixel width for badge and pill sizing."""
    total = 0.0
    for ch in s:
        if ch in " ilI1.,:;!'|()[]":
            total += 0.31
        elif ch in "ftjr-/":
            total += 0.38
        elif ch in "mwMW@%&":
            total += 0.86
        elif ch.isupper():
            total += 0.70
        elif ch.isdigit():
            total += 0.58
        else:
            total += 0.56
    scale = 1.05 if weight >= 500 else 1.0
    return total * size * scale


def tone_colors(t: Theme, tone: str) -> tuple[str, str, str]:
    """Return (accent, on_tint_text, badge_fill) for a semantic or neutral tone."""
    if tone == "neutral":
        return t["mutedFg"], t["secondaryFg"], t["muted"]
    acc = t[tone]
    return acc, t[f"{tone}OnTint"], tint(acc, t["card"], 0.20)


class Canvas:
    def __init__(self, t: Theme, w: int, h: int, title: str) -> None:
        self.t = t
        self.w = w
        self.h = h
        self.title = title
        self.o: list[str] = []
        self.defs: list[str] = []
        self._clip_id = 0

    def _next_clip(self, x: float, y: float, w: float, h: float, r: int) -> str:
        self._clip_id += 1
        cid = f"c{self._clip_id}"
        self.defs.append(
            f'<clipPath id="{cid}">'
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}"/></clipPath>'
        )
        return cid

    @staticmethod
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def text(
        self,
        x: float,
        y: float,
        s: str,
        size: float = 12.5,
        fill: str | None = None,
        weight: int = 400,
        anchor: str = "start",
        spacing: str | None = None,
        upper: bool = False,
    ) -> None:
        fill = fill or self.t["cardFg"]
        s = s.upper() if upper else s
        extra = f' letter-spacing="{spacing}"' if spacing else ""
        self.o.append(
            f'<text x="{x:.1f}" y="{y:.1f}" font-family="{FONT}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill}" text-anchor="{anchor}"{extra}>'
            f"{self.esc(s)}</text>"
        )

    def eyebrow(
        self,
        x: float,
        y: float,
        s: str,
        anchor: str = "start",
        tone: str | None = None,
    ) -> None:
        fill = self.t[f"{tone}OnTint"] if tone else self.t["mutedFg"]
        self.text(
            x,
            y,
            s,
            size=12,
            fill=fill,
            weight=600,
            anchor=anchor,
            spacing="0.06em",
            upper=True,
        )

    def card(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fill: str | None = None,
        stroke: str | None = None,
        r: int = 8,
        accent: str | None = None,
    ) -> None:
        t = self.t
        fill = fill or t["card"]
        stroke = stroke or t["border"]
        self.o.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
            f'fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
        )
        if accent:
            acc = t[accent] if accent in t else accent
            cid = self._next_clip(x, y, w, h, r)
            self.o.append(
                f'<rect x="{x}" y="{y}" width="4" height="{h}" '
                f'fill="{acc}" clip-path="url(#{cid})"/>'
            )

    def tinted_card(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        tone: str,
        alpha: float = 0.10,
        r: int = 8,
    ) -> None:
        t = self.t
        acc = t[tone]
        self.card(x, y, w, h, fill=tint(acc, t["card"], alpha), stroke=acc, r=r)

    def badge(
        self,
        x: float,
        y: float,
        label: str,
        tone: str = "neutral",
        align: str = "left",
        min_w: int = 0,
    ) -> int:
        """UI-CONTRACT badgeBase: 12px medium sentence case, 4px radius, 20% tint."""
        _, fg, bg = tone_colors(self.t, tone)
        cw = max(min_w, round(text_w(label, 12, 500) + 18))
        bx = x - cw if align == "right" else x
        self.o.append(
            f'<rect x="{bx:.1f}" y="{y:.1f}" width="{cw}" height="22" rx="4" fill="{bg}"/>'
        )
        self.text(bx + cw / 2, y + 15.2, label, size=12, fill=fg, weight=500, anchor="middle")
        return cw

    def step_chip(self, x: float, y: float, num: str, tone: str = "neutral") -> None:
        _, fg, bg = tone_colors(self.t, tone)
        self.o.append(f'<rect x="{x}" y="{y}" width="26" height="22" rx="4" fill="{bg}"/>')
        self.text(x + 13, y + 15.2, num, size=12, fill=fg, weight=600, anchor="middle")

    def callout(
        self,
        x: float,
        y: float,
        w: float,
        lines: list[str],
        tone: str = "neutral",
        badge: str | None = None,
        min_h: float = 0,
    ) -> float:
        """Structured note card: quiet subCard for neutral info, tinted card for semantic notes."""
        t = self.t
        lh = 18
        top_pad = 50 if badge else 24
        h = max(min_h, top_pad + lh * (len(lines) - 1) + 14)
        if tone == "neutral":
            self.card(x, y, w, h, fill=t["subCard"], stroke=t["border"], r=8)
        else:
            acc = t[tone]
            self.card(x, y, w, h, fill=tint(acc, t["card"], 0.10), stroke=acc, r=8)
        if badge:
            self.badge(x + 14, y + 12, badge, tone=tone)
        for i, ln in enumerate(lines):
            self.text(x + 14, y + top_pad + lh * i, ln, size=12.5, fill=t["cardFg"])
        return h

    def rule(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float | None = None,
        color: str | None = None,
        sw: float = 1,
        dash: str | None = None,
    ) -> None:
        end_y = y1 if y2 is None else y2
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.o.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{end_y:.1f}" '
            f'stroke="{color or self.t["border"]}" stroke-width="{sw}"{d}/>'
        )

    def path(
        self,
        d: str,
        tone: str = "muted",
        dash: str | None = None,
        arrow_end: bool = False,
        sw: float = 1.5,
    ) -> None:
        color = self.t["mutedFg"] if tone == "muted" else self.t[tone]
        ds = f' stroke-dasharray="{dash}"' if dash else ""
        mk = f' marker-end="url(#ar-{tone})"' if arrow_end else ""
        self.o.append(
            f'<path d="{d}" stroke="{color}" stroke-width="{sw}" '
            f'fill="none" stroke-linecap="round" stroke-linejoin="round"{ds}{mk}/>'
        )

    def arrow(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        tone: str = "muted",
        dash: str | None = None,
    ) -> None:
        self.path(f"M {x1} {y1} L {x2} {y2}", tone=tone, dash=dash, arrow_end=True)

    def pill_label(
        self,
        x: float,
        y: float,
        s: str,
        tone: str = "muted",
        bg: str | None = None,
    ) -> None:
        """Connector label on a surface-colored pill so lines never cross glyphs."""
        bg = bg or self.t["bg"]
        fill = self.t["mutedFg"] if tone == "muted" else self.t[f"{tone}OnTint"]
        pw = round(text_w(s, 12, 500) + 12)
        self.o.append(
            f'<rect x="{x - pw / 2:.1f}" y="{y - 12:.1f}" width="{pw}" height="18" '
            f'rx="4" fill="{bg}"/>'
        )
        self.text(x, y + 1, s, size=12, fill=fill, weight=500, anchor="middle")

    def render(self) -> str:
        t = self.t
        marker_tones = {
            "muted": t["mutedFg"],
            "primary": t["primary"],
            "success": t["success"],
            "warning": t["warning"],
            "destructive": t["destructive"],
            "purple": t["purple"],
            "blue": t["blue"],
            "teal": t["teal"],
        }
        markers = "".join(
            f'<marker id="ar-{k}" viewBox="0 0 10 10" refX="8.5" refY="5" '
            f'markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">'
            f'<path d="M 0 1.2 L 9 5 L 0 8.8 z" fill="{col}"/></marker>'
            for k, col in marker_tones.items()
        )
        defs = markers + "".join(self.defs)
        title = self.esc(self.title)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}" role="img" aria-label="{title}">'
            f"<title>{title}</title><defs>{defs}</defs>"
            f'<rect width="{self.w}" height="{self.h}" fill="{t["bg"]}"/>'
            + "".join(self.o)
            + "</svg>"
        )


Refusal = tuple[str, str, str]


def _refusal_card(
    c: Canvas,
    x: float,
    y: float,
    w: float,
    rows: list[Refusal],
    min_h: float = 0,
    marker_x_offset: float = 68,
    cause_x_offset: float = 180,
) -> float:
    """Refusal panel: status badge, X-Culvert header value, and cause."""
    t = c.t
    row_h = 26
    h = max(min_h, 16 + row_h * len(rows))
    top = (h - row_h * len(rows)) / 2
    c.card(x, y, w, h, fill=tint(t["warning"], t["card"], 0.08), stroke=t["warning"])
    for i, (status, marker, cause) in enumerate(rows):
        ry = y + top + row_h * i
        tone = "destructive" if status.startswith("5") else "warning"
        c.badge(x + 14, ry + 2, status, tone=tone, min_w=42)
        marker_fill = t["cardFg"] if marker != "none" else t["mutedFg"]
        c.text(x + marker_x_offset, ry + 17, marker, size=12, fill=marker_fill)
        c.text(x + cause_x_offset, ry + 17, cause, size=12, fill=t["cardFg"])
    return h


def _step_row(
    c: Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    num: str,
    title: str,
    sub: str,
    tone: str = "neutral",
    tag: str | None = None,
    tag_tone: str = "neutral",
) -> None:
    """Compact horizontal stage card with a step chip, title, subtitle, and optional tag."""
    t = c.t
    stripe = t["mutedFg"] if tone == "neutral" else t[tone]
    c.card(x, y, w, h, accent=stripe)
    c.step_chip(x + 14, y + 10, num, tone=tone)
    title_fill = t[f"{tone}OnTint"] if tone != "neutral" else t["cardFg"]
    c.text(x + 48, y + 25.5, title, size=14, fill=title_fill, weight=600)
    if tag:
        c.badge(x + w - 12, y + 10, tag, tone=tag_tone, align="right")
    c.text(x + 14, y + 48, sub, size=12, fill=t["mutedFg"])


def _step_box(
    c: Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    num: str,
    title: str,
    lines: list[str],
    tone: str = "neutral",
    tag: str | None = None,
) -> None:
    """Vertical step card with chip, optional right-aligned badge, title, and body lines."""
    t = c.t
    stripe = t["mutedFg"] if tone == "neutral" else t[tone]
    c.card(x, y, w, h, accent=stripe)
    c.step_chip(x + 14, y + 12, num, tone=tone)
    if tag:
        c.badge(x + w - 12, y + 12, tag, tone=tone, align="right")
    title_fill = t[f"{tone}OnTint"] if tone != "neutral" else t["cardFg"]
    c.text(x + 14, y + 51, title, size=14, fill=title_fill, weight=600)
    for i, ln in enumerate(lines):
        c.text(x + 14, y + 70 + i * 17, ln, size=12, fill=t["mutedFg"])


# --------------------------------------------------------------------
# Diagrams
# --------------------------------------------------------------------
def d_overview(t: Theme) -> str:
    c = Canvas(
        t,
        W,
        412,
        "A podcast app requests a feed from the Worker, which hands the request to the Durable "
        "Object. The object sends it as a req frame down the WebSocket that the MinusPod or "
        "Audicle instance opened and returns the instance's response.",
    )
    mut = t["mutedFg"]
    c.eyebrow(24, 32, "Podcast app")
    c.eyebrow(252, 32, "Worker")
    c.eyebrow(502, 32, "Durable Object")
    c.eyebrow(762, 32, "Instance")

    # Four actor cards with aligned bottom inset panels (y = 166..250)
    c.card(24, 46, 128, 220)
    c.text(38, 74, "Podcast app", size=14, weight=600)
    c.text(38, 98, "GET and HEAD", size=12, fill=mut)
    c.text(38, 116, "only.", size=12, fill=mut)
    c.card(36, 166, 104, 84, fill=t["subCard"], stroke=t["border"], r=6)
    c.text(46, 188, "Relay URL", size=12, weight=600)
    c.text(46, 208, "RSS, audio,", size=12, fill=mut)
    c.text(46, 225, "art, chapters.", size=12, fill=mut)

    c.tinted_card(252, 46, 154, 220, tone="primary", alpha=0.08)
    c.text(266, 74, "Router", size=14.5, fill=t["primaryOnTint"], weight=600)
    for i, ln in enumerate(("Checks the path,", "hashes the token,", "reads a D1 row.")):
        c.text(266, 98 + 18 * i, ln, size=12, fill=mut)
    c.card(264, 166, 130, 84, fill=t["card"], stroke=t["border"], r=6)
    c.text(274, 188, "No D1 write", size=12, fill=t["successOnTint"], weight=600)
    c.text(274, 208, "Rejects invalid", size=12, fill=mut)
    c.text(274, 225, "requests early.", size=12, fill=mut)

    c.tinted_card(502, 46, 164, 220, tone="primary", alpha=0.08)
    c.text(516, 74, "One per instance", size=14.5, fill=t["primaryOnTint"], weight=600)
    for i, ln in enumerate(("Holds the socket,", "multiplexes streams,", "enforces limits.")):
        c.text(516, 98 + 18 * i, ln, size=12, fill=mut)
    c.card(514, 166, 140, 84, fill=t["card"], stroke=t["border"], r=6)
    c.text(524, 188, "Hibernates idle", size=12, fill=t["primaryOnTint"], weight=600)
    c.text(524, 208, "Wakes on traffic", size=12, fill=mut)
    c.text(524, 225, "or alarm only.", size=12, fill=mut)

    c.card(762, 46, 174, 220)
    c.text(776, 74, "MinusPod or Audicle", size=14, weight=600)
    for i, ln in enumerate(
        (
            "Relay client keeps the",
            "socket up and calls",
            "feed routes in process.",
        )
    ):
        c.text(776, 98 + 18 * i, ln, size=12, fill=mut)
    c.card(774, 166, 150, 84, fill=t["subCard"], stroke=t["border"], r=6)
    c.text(784, 188, "Feed routes only", size=12, fill=t["successOnTint"], weight=600)
    c.text(784, 208, "Web UI and API", size=12, fill=mut)
    c.text(784, 225, "remain local.", size=12, fill=mut)

    # Top lane: outbound socket opened by instance
    c.arrow(762, 92, 666, 92, tone="primary")
    c.text(714, 68, "1. Opens", size=12, fill=t["primaryOnTint"], weight=500, anchor="middle")
    c.text(714, 83, "WebSocket", size=12, fill=t["primaryOnTint"], weight=500, anchor="middle")

    # Middle lane: listener request forward
    c.arrow(152, 158, 252, 158)
    c.text(202, 134, "2. Request", size=12, fill=mut, anchor="middle")
    c.text(202, 149, "/r/<token>/...", size=12, fill=mut, anchor="middle")

    c.arrow(406, 158, 502, 158)
    c.text(454, 134, "3. Hand-off", size=12, fill=mut, anchor="middle")
    c.text(454, 149, "by token hash", size=12, fill=mut, anchor="middle")

    c.arrow(666, 158, 762, 158)
    c.text(714, 148, "4. req frame", size=12, fill=mut, anchor="middle")

    # Bottom lane: response return
    c.arrow(762, 228, 666, 228)
    c.text(714, 204, "5. res and", size=12, fill=mut, anchor="middle")
    c.text(714, 219, "body frames", size=12, fill=mut, anchor="middle")

    c.arrow(502, 228, 406, 228)
    c.text(454, 218, "Response", size=12, fill=mut, anchor="middle")

    c.arrow(252, 228, 152, 228)
    c.text(202, 218, "6. Response", size=12, fill=mut, anchor="middle")

    # Bottom callouts
    c.callout(
        M,
        286,
        446,
        [
            "Nothing connects into the instance. It opens the only",
            "connection, outward. When it is offline, the relay has",
            "nothing to serve.",
        ],
        tone="success",
        badge="No open port",
        min_h=102,
    )
    c.callout(
        490,
        286,
        446,
        [
            "Invalid paths, disallowed methods, unknown, expired,",
            "and banned tokens, and the kill switch are rejected by",
            "the Worker alone. No Durable Object is woken.",
        ],
        tone="primary",
        badge="Rejected early",
        min_h=102,
    )
    return c.render()


def d_connect(t: Theme) -> str:
    c = Canvas(
        t,
        W,
        626,
        "An instance connect passes the scheme check, kill switch, header check, secret check, and "
        "limit check. Each stage can reject with a status and an X-Culvert value before the relay "
        "accepts the socket with 101 and sends ready.",
    )
    c.eyebrow(24, 32, "Connect to /v1/connect")
    c.eyebrow(394, 32, "Status")
    c.eyebrow(458, 32, "X-Culvert")
    c.eyebrow(578, 32, "Rejection cause")

    stages: list[tuple[str, str, str, str, str, list[Refusal]]] = [
        (
            "01",
            "Scheme check",
            "In production only",
            "Worker",
            "neutral",
            [("308", "none", "Plain http request. Location is the https address.")],
        ),
        (
            "02",
            "Kill switch",
            "Var first; runtime flag after step 03",
            "Worker",
            "neutral",
            [("429", "limited", "Kill switch enabled. Retry-After is a short fixed wait.")],
        ),
        (
            "03",
            "Header check",
            "Checked before the object is woken",
            "Worker",
            "neutral",
            [
                ("400", "none", "Header missing or malformed, or no WebSocket upgrade."),
                ("426", "protocol", "Protocol number is not supported."),
            ],
        ),
        (
            "04",
            "Secret check",
            "An unseen token registers here",
            "Object",
            "primary",
            [
                ("401", "secret_rejected", "Secret does not match the registered hash."),
                ("410", "expired", "Token is tombstoned."),
            ],
        ),
        (
            "05",
            "Limit check",
            "Ban, daily limits, and network limit",
            "Object",
            "primary",
            [
                ("429", "limited", "Banned, over a daily limit, or at the network limit."),
                ("503", "none", "D1 failed, or IP_HASH_SECRET is unset on first connect."),
            ],
        ),
    ]

    y = 46.0
    gap = 16.0
    for i, (num, title, sub, scope, scope_tone, rs) in enumerate(stages):
        h = 68.0 if len(rs) > 1 else 62.0
        _step_row(
            c, 24, y, 316, h, num, title, sub, tone=scope_tone, tag=scope, tag_tone=scope_tone
        )
        _refusal_card(c, 380, y, 556, rs, min_h=h, marker_x_offset=78, cause_x_offset=198)
        c.arrow(340, y + h / 2, 380, y + h / 2)
        if i < len(stages) - 1:
            c.arrow(182, y + h, 182, y + h + gap)
        else:
            c.arrow(182, y + h, 182, y + h + 24, tone="success")
        y += h + gap

    y += 8.0
    c.card(24, y, 316, 102, fill=tint(t["success"], t["card"], 0.10), stroke=t["success"])
    c.text(40, y + 28, "101 Accepted", size=15, fill=t["successOnTint"], weight=600)
    c.badge(326, y + 12, "Connected", tone="success", align="right")
    c.text(40, y + 54, "Closes any earlier socket with 4001,", size=12.5, fill=t["cardFg"])
    c.text(40, y + 74, "then sends the ready frame.", size=12.5, fill=t["cardFg"])

    c.callout(
        380,
        y,
        556,
        [
            "An unseen token registers on its first authenticated connect:",
            "the relay stores the hash of the secret (trust on first use).",
            "Every later connect must present the same secret.",
        ],
        tone="primary",
        badge="First connect",
        min_h=102,
    )
    return c.render()


def d_listener(t: Theme) -> str:
    c = Canvas(
        t,
        W,
        826,
        "The Worker checks a listener request for path and token hash and hands it to the Durable "
        "Object, which sends it to the instance as a req frame. The instance responds with a res "
        "frame and body frames, and the response returns to the podcast app. The diagram lists "
        "the rejections each stage can return.",
    )
    # Band 1: Worker
    b1y, b1h = 20, 236
    c.card(M, b1y, INNER, b1h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(40, b1y + 24, "Worker (these responses wake no object)")
    c.eyebrow(434, b1y + 24, "Status")
    c.eyebrow(498, b1y + 24, "X-Culvert")
    c.eyebrow(610, b1y + 24, "Rejection cause")

    worker_steps = (
        ("01", "Path check", "GET or HEAD, /r/<64 hex>/<more>", "neutral"),
        ("02", "Token lookup", "sha256, one D1 read, and kill switch", "neutral"),
        ("03", "Hand-off", "Forwards to the object by token hash", "primary"),
    )
    sy = b1y + 38
    for i, (num, title, sub, tone) in enumerate(worker_steps):
        _step_row(c, 40, sy, 344, 54, num, title, sub, tone=tone)
        if i < 2:
            c.arrow(212, sy + 54, 212, sy + 64)
        sy += 64

    # Orthogonal collector rail from steps 01 and 02 into Worker rejections
    rail_x = 400
    y01, y02 = b1y + 65, b1y + 129
    c.path(f"M 384 {y01} L {rail_x} {y01} L {rail_x} {y02} L 384 {y02}", tone="muted")
    c.arrow(rail_x, (y01 + y02) / 2, 420, (y01 + y02) / 2)

    _refusal_card(
        c,
        420,
        b1y + 38,
        500,
        [
            ("404", "none", "Invalid path (not /r/<64 hex>/<more>)"),
            ("405", "none", "Method other than GET or HEAD"),
            ("404", "unknown_token", "Token has no D1 row"),
            ("410", "expired", "Token is tombstoned"),
            ("429", "limited", "Token banned or kill switch enabled"),
            ("503", "none", "D1 read failed (Retry-After: 30)"),
        ],
        min_h=182,
        marker_x_offset=78,
        cause_x_offset=190,
    )

    # Band 2: Durable Object
    b2y, b2h = 294, 226
    c.card(M, b2y, INNER, b2h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(40, b2y + 24, "Durable Object")
    c.eyebrow(434, b2y + 24, "Status")
    c.eyebrow(498, b2y + 24, "X-Culvert")
    c.eyebrow(610, b2y + 24, "Rejection cause")

    _step_row(
        c, 40, b2y + 38, 344, 56, "04", "Open stream", "Checks limits, ban, and socket health"
    )
    c.arrow(122, b2y + 94, 122, b2y + 112)

    _step_box(
        c,
        40,
        b2y + 112,
        164,
        100,
        "05",
        "Send req",
        ["Sends req frame", "over WebSocket"],
        tone="primary",
    )
    _step_box(
        c,
        220,
        b2y + 112,
        164,
        100,
        "08",
        "Respond to app",
        ["Head, then body;", "acks as bytes drain"],
        tone="success",
    )

    # Straight hand-off arrow drawn over Band 2 card so arrowhead is unobstructed
    c.arrow(212, b1y + 220, 212, b2y + 38, tone="primary")
    c.pill_label(212, (b1y + b1h + b2y) / 2, "Token hash", tone="primary")

    # Orthogonal collector rail from step 04 and stream row into Object rejections
    y04, y08 = b2y + 66, b2y + 162
    c.path(f"M 384 {y04} L {rail_x} {y04} L {rail_x} {y08} L 384 {y08}", tone="muted")
    c.arrow(rail_x, (y04 + y08) / 2, 420, (y04 + y08) / 2)

    _refusal_card(
        c,
        420,
        b2y + 38,
        500,
        [
            ("429", "limited", "Banned, over limit, or stream cap"),
            ("503", "offline", "No socket or socket silent"),
            ("400", "none", "Serialized req exceeds 65536 bytes"),
            ("504", "timeout", "No res within 30 s"),
            ("502", "origin_error", "App sent err before res"),
        ],
        min_h=174,
        marker_x_offset=78,
        cause_x_offset=190,
    )

    # Band 3: Instance
    b3y, b3h = 564, 152
    c.card(M, b3y, INNER, b3h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(40, b3y + 24, "Instance")

    _step_box(
        c,
        40,
        b3y + 38,
        164,
        100,
        "06",
        "App responds",
        ["In-process feed call;", "sends res frame"],
    )
    c.arrow(204, b3y + 88, 220, b3y + 88)
    _step_box(
        c,
        220,
        b3y + 38,
        164,
        100,
        "07",
        "Body and end",
        ["Binary chunks,", "then end frame"],
    )

    # Vertical WebSocket frame arrows between Band 2 and Band 3
    mid_gutter = (b2y + b2h + b3y) / 2
    c.arrow(122, b2y + 212, 122, b3y + 38, tone="primary")
    c.pill_label(122, mid_gutter, "req", tone="primary")

    c.arrow(274, b3y + 38, 274, b2y + 212, tone="primary")
    c.pill_label(274, mid_gutter, "res, body", tone="primary")

    c.arrow(352, b2y + 212, 352, b3y + 38, tone="muted", dash="4 4")
    c.pill_label(352, mid_gutter, "ack", tone="muted")

    c.callout(
        420,
        b3y + 38,
        500,
        [
            "Text frames are JSON. A binary frame is a 4-byte",
            "big-endian stream ID, followed by the payload.",
        ],
        tone="neutral",
        badge="Frames",
        min_h=100,
    )

    c.callout(
        M,
        734,
        INNER,
        [
            "A listener request makes a single primary-key D1 read and no write.",
            "Usage counters remain in the object and are flushed later.",
        ],
        tone="success",
        badge="No D1 write",
        min_h=72,
    )
    return c.render()


def d_slow(t: Theme) -> str:
    c = Canvas(
        t,
        W,
        844,
        "The Worker holds the listener's connection for a body of unknown length or above 1 MiB "
        "and pipes it through a stream of its own. A second request to the Durable Object is "
        "answered when the stream ends, and the Worker cuts the body only if the ending failed.",
    )
    lanes = (
        (126, "Podcast app", "Reads the response", "neutral"),
        (362, "Worker", "Holds the listener", "primary"),
        (598, "Durable Object", "One per instance", "primary"),
        (834, "Instance", "MinusPod or Audicle", "neutral"),
    )
    lifeline_end = 592
    for cx, title, sub, tone in lanes:
        c.rule(cx, 84, cx, lifeline_end, color=t["lifeline"], sw=1.5, dash="4 5")
        if tone == "primary":
            c.tinted_card(cx - 102, 22, 204, 62, tone="primary", alpha=0.10)
            title_fill = t["primaryOnTint"]
        else:
            c.card(cx - 102, 22, 204, 62)
            title_fill = t["cardFg"]
        c.text(cx, 48, title, size=14, fill=title_fill, weight=600, anchor="middle")
        c.text(cx, 69, sub, size=12, fill=t["mutedFg"], anchor="middle")

    app, wrk, obj, ins = (lane[0] for lane in lanes)
    steps: list[tuple[int, int, int, list[str], str, str | None]] = [
        (app, wrk, 130, ["1. Listen request"], "muted", None),
        (wrk, obj, 182, ["2. Listen request,", "by token hash"], "muted", None),
        (obj, ins, 232, ["3. req frame"], "muted", None),
        (ins, obj, 284, ["4. res frame, then", "body frames"], "muted", None),
        (
            obj,
            wrk,
            340,
            ["5. Response (> 1 MiB or unknown", "length) with identity header"],
            "primary",
            None,
        ),
        (
            wrk,
            app,
            396,
            ["6. Response piped via", "Worker's own stream"],
            "muted",
            None,
        ),
        (wrk, obj, 452, ["7. Second request,", "with identity header"], "primary", None),
        (
            obj,
            wrk,
            508,
            ["8. Response on stream end:", "empty or error class"],
            "primary",
            None,
        ),
        (
            wrk,
            app,
            564,
            ["9. Failed ending only:", "Worker cuts the body"],
            "warning",
            "5 4",
        ),
    ]
    for x1, x2, y, lines, tone, dash in steps:
        c.arrow(x1, y, x2, y, tone=tone, dash=dash)
        mid = (x1 + x2) / 2
        text_fill = t["mutedFg"] if tone == "muted" else t[f"{tone}OnTint"]
        weight = 500 if tone != "muted" else 400
        for k, ln in enumerate(lines):
            c.text(
                mid,
                y - 8 - 15 * (len(lines) - 1 - k),
                ln,
                size=12,
                fill=text_fill,
                weight=weight,
                anchor="middle",
            )

    # Hibernation outcome anchored on the Durable Object lifeline right after step 8
    c.card(
        obj - 102,
        530,
        204,
        62,
        fill=tint(t["success"], t["card"], 0.10),
        stroke=t["success"],
    )
    c.text(
        obj, 556, "Request closes", size=14, fill=t["successOnTint"], weight=600, anchor="middle"
    )
    c.text(obj, 576, "The object can hibernate", size=12, fill=t["cardFg"], anchor="middle")

    c.callout(
        M,
        614,
        INNER,
        [
            "A stream that ends as stalled, idle, lifetime, socket closed, or listener gone is a failed ending.",
            "The Worker cuts the body, and the object's request closes, so the object can hibernate. The Worker",
            "still holds a stalled listener until the cut. If the listener left, no body remains to cut.",
        ],
        tone="warning",
        badge="Failed ending",
        min_h=100,
    )
    c.callout(
        M,
        728,
        446,
        [
            "These responses remain on the single-request path:",
            "HEAD, 204, 205, 304, any response with no body,",
            "and a body of known length at or below 1 MiB.",
        ],
        tone="success",
        badge="Not watched",
        min_h=96,
    )
    c.callout(
        490,
        728,
        446,
        [
            "A watched response costs one extra Durable Object",
            "request, the second request in step 7. It is counted",
            "as a request in usage.",
        ],
        tone="primary",
        badge="Cost",
        min_h=96,
    )
    return c.render()


def d_endings(t: Theme) -> str:
    c = Canvas(
        t,
        W,
        722,
        "A table of eight ways a stream ends, with what the listener and the instance see for "
        "each: complete, listener gone, stalled, idle, lifetime cap, socket lost, over limit, "
        "and kill switch.",
    )
    # Column header strip
    c.card(M, 20, INNER, 32, fill=t["subCard"], stroke=t["border"], r=6)
    for x, name in (
        (42, "Ending"),
        (182, "Cause"),
        (490, "Listener sees"),
        (722, "Instance sees"),
    ):
        c.eyebrow(x, 40, name)

    rows: list[tuple[str, str, list[str], list[str], list[str]]] = [
        (
            "Complete",
            "success",
            ["The app sends end and buffered bytes", "drain to the listener."],
            ["The full response, then", "the body closes."],
            ["Nothing more.", "The slot is freed."],
        ),
        (
            "Listener gone",
            "neutral",
            ["The podcast app disconnects mid-stream."],
            ["Nothing: the listener has left."],
            ["A cancel frame for that", "stream only."],
        ),
        (
            "Stalled",
            "warning",
            ["Bytes wait, and the listener drains fewer", "than 65536 B in a 60 s window."],
            ["The response is aborted."],
            ["A cancel frame for that", "stream."],
        ),
        (
            "Idle",
            "warning",
            ["The app sends nothing for 60 s with", "nothing waiting for the listener."],
            ["The response is aborted."],
            ["A cancel frame for that", "stream."],
        ),
        (
            "Lifetime cap",
            "warning",
            ["The stream is older than 21600 s,", "however fast it drains."],
            ["The response is aborted."],
            ["A cancel frame for that", "stream."],
        ),
        (
            "Socket lost",
            "warning",
            ["The socket drops, is replaced (4001),", "or is silent for over 60 s (4005)."],
            ["503 offline before res;", "the response is aborted after it."],
            ["Close 4001, 4005, or none.", "Reconnects with backoff."],
        ),
        (
            "Over limit",
            "destructive",
            [
                "Daily bytes exceed the limit, or the last",
                "open stream ends over the request limit.",
            ],
            ["Streams are cut on byte limit.", "Later requests: 429 limited."],
            ["Close code 4002. A connect", "receives 429 limited."],
        ),
        (
            "Kill switch",
            "destructive",
            ["The operator enables the KILL_SWITCH", "var or runtime flag."],
            ["New requests: 429 limited from", "the Worker. No object is woken."],
            ["The socket remains open (flag).", "A connect receives 429 limited."],
        ),
    ]

    y = 62
    row_h = 62
    for name, tone, cause, listener, instance in rows:
        stripe = t["mutedFg"] if tone == "neutral" else t[tone]
        c.card(M, y, INNER, row_h, accent=stripe)
        name_fill = t["cardFg"] if tone == "neutral" else t[f"{tone}OnTint"]
        c.text(42, y + 35.5, name, size=13.5, fill=name_fill, weight=600)
        for div_x in (170, 478, 710):
            c.rule(div_x, y + 10, div_x, y + row_h - 10)
        for x, lines in ((182, cause), (490, listener), (722, instance)):
            for k, ln in enumerate(lines):
                cy = y + (35.5 if len(lines) == 1 else 26.5 + 18 * k)
                c.text(x, cy, ln, size=12, fill=t["cardFg"])
        y += row_h + 8

    c.callout(
        M,
        y + 4,
        INNER,
        [
            "Stalled, idle, and lifetime are logged as error classes and counted in errorsToday.",
            "A stream that ends frees its slot, and the app sends nothing more for it.",
        ],
        tone="primary",
        badge="Error classes",
        min_h=80,
    )
    return c.render()


def d_usage(t: Theme) -> str:
    c = Canvas(
        t,
        W,
        560,
        "Each Durable Object retains usage counters and flushes them to D1 from its alarm. An "
        "hourly Worker cron sums the day's rows, compares them with the daily caps, and sends "
        "signed webhook notices.",
    )
    cw, ch, gap = 242, 122, 77
    cols = (40, 40 + cw + gap, 40 + 2 * (cw + gap))

    # Group 1: Per-instance collection
    g1y, g1h = 20, 176
    c.card(M, g1y, INNER, g1h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(40, g1y + 24, "1. Per-instance collection (Durable Object to D1)")

    r1 = g1y + 38
    _step_box(
        c,
        cols[0],
        r1,
        cw,
        ch,
        "01",
        "Object counters",
        [
            "Requests, bytes, active seconds,",
            "peak streams, and error counts.",
            "Saved when each stream ends.",
        ],
        tone="neutral",
        tag="Per stream",
    )
    _step_box(
        c,
        cols[1],
        r1,
        cw,
        ch,
        "02",
        "Flush alarm",
        [
            "FLUSH_INTERVAL_S (3600 s)",
            "after the first traffic since the",
            "last flush. None with no traffic.",
        ],
        tone="primary",
        tag="Alarm",
    )
    _step_box(
        c,
        cols[2],
        r1,
        cw,
        ch,
        "03",
        "D1 usage table",
        [
            "One row per instance per day;",
            "errors go to relay_counters.",
            "Retries after ALARM_RETRY_S.",
        ],
        tone="neutral",
        tag="D1",
    )
    c.arrow(cols[0] + cw, r1 + ch / 2, cols[1], r1 + ch / 2)
    c.text(
        cols[0] + cw + gap / 2,
        r1 + ch / 2 - 10,
        "Alarm due",
        size=12,
        fill=t["mutedFg"],
        anchor="middle",
    )
    c.arrow(cols[1] + cw, r1 + ch / 2, cols[2], r1 + ch / 2)
    c.text(
        cols[1] + cw + gap / 2,
        r1 + ch / 2 - 10,
        "D1 batch",
        size=12,
        fill=t["mutedFg"],
        anchor="middle",
    )

    # Group 2: Hourly aggregation and alerts
    g2y, g2h = 236, 176
    c.card(M, g2y, INNER, g2h, fill=t["groupBg"], stroke=t["border"])
    c.eyebrow(40, g2y + 24, "2. Hourly aggregation and alerts (Worker cron)")

    # Vertical connector from 03 down to 04
    cx_right = cols[2] + cw / 2
    r2 = g2y + 38
    c.arrow(cx_right, r1 + ch, cx_right, r2, tone="primary")
    c.pill_label(cx_right, (g1y + g1h + g2y) / 2, "Read hourly", tone="primary")

    _step_box(
        c,
        cols[2],
        r2,
        cw,
        ch,
        "04",
        "Hourly Worker cron",
        [
            "Purges usage and relay_counters",
            "older than 30 days, then sums",
            "today's usage rows.",
        ],
        tone="primary",
        tag="Minute 7",
    )
    _step_box(
        c,
        cols[1],
        r2,
        cw,
        ch,
        "05",
        "Compare with caps",
        [
            "Checks DO requests, duration,",
            "D1 writes, and Worker requests;",
            "also spikes and over-limit counts.",
        ],
        tone="warning",
        tag="CAP_*",
    )
    _step_box(
        c,
        cols[0],
        r2,
        cw,
        ch,
        "06",
        "Webhook",
        [
            "Cap warning (80%), cap reached",
            "(100%), spike, or over-limit",
            "notice if WEBHOOK_URL is set.",
        ],
        tone="success",
        tag="Signed POST",
    )
    c.arrow(cols[2], r2 + ch / 2, cols[1] + cw, r2 + ch / 2)
    c.text(
        cols[1] + cw + gap / 2,
        r2 + ch / 2 - 10,
        "Daily sums",
        size=12,
        fill=t["mutedFg"],
        anchor="middle",
    )
    c.arrow(cols[1], r2 + ch / 2, cols[0] + cw, r2 + ch / 2)
    c.text(
        cols[0] + cw + gap / 2,
        r2 + ch / 2 - 10,
        "Threshold",
        size=12,
        fill=t["mutedFg"],
        anchor="middle",
    )

    # Bottom callouts
    c.callout(
        M,
        430,
        446,
        [
            "Each cap level and each spike goes out once per UTC day.",
            "At most 5 per event name per hour, then one Notifications",
            "Suppressed notice. A failing receiver receives two attempts.",
        ],
        tone="warning",
        badge="Delivery",
        min_h=106,
    )
    c.callout(
        490,
        430,
        446,
        [
            "Totals are estimates from flushed usage, so a notice can",
            "lag by up to an hour. Payloads contain counts and",
            "percentages only, never tokens, hashes, or addresses.",
        ],
        tone="primary",
        badge="Content and timing",
        min_h=106,
    )
    return c.render()


DIAGRAMS: list[tuple[str, Callable[[Theme], str]]] = [
    ("wf-overview", d_overview),
    ("wf-connect", d_connect),
    ("wf-listener", d_listener),
    ("wf-slow-listener", d_slow),
    ("wf-endings", d_endings),
    ("wf-usage", d_usage),
]


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, fn in DIAGRAMS:
        for suffix, theme in (("light", LIGHT), ("dark", DARK)):
            path = OUT_DIR / f"{name}-{suffix}.svg"
            path.write_text(fn(theme), encoding="utf-8")
            print(path.relative_to(OUT_DIR.parent.parent))


if __name__ == "__main__":
    main()
