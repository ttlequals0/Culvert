#!/usr/bin/env python3
"""Generate the Culvert workflow diagrams as paired light and dark SVGs in docs/images.

Palette and shapes follow the MinusPod workflow diagrams. Standard library only. The output is
deterministic, so a rerun leaves the files byte-identical.
"""

from collections.abc import Callable
from pathlib import Path

Theme = dict[str, str]

FONT = "Roboto, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
OUT_DIR = Path(__file__).resolve().parent.parent / "docs" / "images"

LIGHT: Theme = {
    "bg": "#F0F2F4",
    "card": "#FFFFFF",
    "cardFg": "#272B30",
    "mutedFg": "#6D7378",
    "border": "#D3D9DE",
    "primary": "#279BBE",
    "destructive": "#EA312E",
    "success": "#00A63E",
    "warning": "#E17100",
    "tintBase": "#FFFFFF",
}
DARK: Theme = {
    "bg": "#272B30",
    "card": "#3B4045",
    "cardFg": "#FFFFFF",
    "mutedFg": "#999999",
    "border": "#34383D",
    "primary": "#5ABFDD",
    "destructive": "#EF5F5D",
    "success": "#05DF73",
    "warning": "#FFB900",
    "tintBase": "#3B4045",
}


def tint(hexc: str, base: str, alpha: float = 0.20) -> str:
    """The accent at `alpha` over the surface colour."""

    def mix(i: int) -> int:
        return round(alpha * int(hexc[i : i + 2], 16) + (1 - alpha) * int(base[i : i + 2], 16))

    return f"#{mix(1):02X}{mix(3):02X}{mix(5):02X}"


class Canvas:
    def __init__(self, t: Theme, w: int, h: int, title: str) -> None:
        self.t = t
        self.w = w
        self.h = h
        self.title = title
        self.o: list[str] = []

    @staticmethod
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def text(
        self,
        x: float,
        y: float,
        s: str,
        size: int = 14,
        fill: str | None = None,
        weight: int = 400,
        anchor: str = "start",
        spacing: str | None = None,
    ) -> None:
        extra = f' letter-spacing="{spacing}"' if spacing else ""
        self.o.append(
            f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" '
            f'font-weight="{weight}" fill="{fill or self.t["cardFg"]}" '
            f'text-anchor="{anchor}"{extra}>{self.esc(s)}</text>'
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
        dash: str | None = None,
    ) -> None:
        d = f' stroke-dasharray="{dash}"' if dash else ""
        self.o.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" '
            f'fill="{fill or self.t["card"]}" stroke="{stroke or self.t["border"]}" '
            f'stroke-width="1"{d}/>'
        )

    def badge(self, x: float, y: float, label: str, accent: str, w: float) -> None:
        """Small label with a 20 percent tint fill."""
        self.o.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="20" rx="4" '
            f'fill="{tint(accent, self.t["tintBase"])}"/>'
        )
        self.text(x + w / 2, y + 14, label, 11, fill=accent, weight=500, anchor="middle")

    def arrow(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        color: str | None = None,
        dash: str | None = None,
    ) -> None:
        color = color or self.t["mutedFg"]
        d = f' stroke-dasharray="{dash}"' if dash else ""
        m = "arp" if color == self.t["primary"] else "ar"
        self.o.append(
            f'<path d="M {x1} {y1} L {x2} {y2}" stroke="{color}" stroke-width="1.5" '
            f'fill="none" marker-end="url(#{m})"{d}/>'
        )

    def vcurve(self, x1: float, y1: float, x2: float, y2: float) -> None:
        my = (y1 + y2) / 2
        self.o.append(
            f'<path d="M {x1} {y1} C {x1} {my}, {x2} {my}, {x2} {y2}" '
            f'stroke="{self.t["mutedFg"]}" stroke-width="1.5" fill="none" marker-end="url(#ar)"/>'
        )

    def render(self) -> str:
        t = self.t
        marks = "".join(
            f'<marker id="{i}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" '
            f'markerHeight="6" orient="auto-start-reverse">'
            f'<path d="M 0 1 L 9 5 L 0 9 z" fill="{t[k]}"/></marker>'
            for i, k in (("ar", "mutedFg"), ("arp", "primary"))
        )
        title = self.esc(self.title)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {self.w} {self.h}" '
            f'width="{self.w}" height="{self.h}" role="img" aria-label="{title}">'
            f"<title>{title}</title><defs>{marks}</defs>"
            f'<rect width="{self.w}" height="{self.h}" fill="{t["bg"]}"/>'
            + "".join(self.o)
            + "</svg>"
        )


def hdr(c: Canvas, x: float, y: float, s: str) -> None:
    c.text(x, y, s.upper(), 11, fill=c.t["mutedFg"], weight=500, spacing="0.1em")


def bw(label: str) -> float:
    return len(label) * 7 + 16


def label(c: Canvas, x: float, y: float, s: str, color: str | None = None) -> None:
    c.text(x, y, s, 11, fill=color or c.t["mutedFg"], anchor="middle")


def note(
    c: Canvas, x: float, y: float, w: float, lines: list[str], badge: str, col: str | None = None
) -> None:
    """Dashed callout with a badge and explanatory lines."""
    t = c.t
    col = col or t["warning"]
    h = 44 + 18 * (len(lines) - 1) + 14
    c.card(x, y, w, h, fill=tint(col, t["tintBase"], 0.10), stroke=col, dash="5 4")
    c.badge(x + 16, y + 12, badge, col, bw(badge))
    for i, ln in enumerate(lines):
        c.text(x + 16, y + 44 + 18 * i, ln, 12)


def step(
    c: Canvas,
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    subs: list[str],
    accent: str | None = None,
) -> None:
    """A titled box with muted sub-lines."""
    t = c.t
    accent = accent or t["mutedFg"]
    c.card(x, y, w, h, fill=tint(accent, t["tintBase"], 0.06) if accent != t["mutedFg"] else None)
    c.text(x + 16, y + 26, title, 14, weight=500, fill=accent if accent != t["mutedFg"] else None)
    for i, s in enumerate(subs):
        c.text(x + 16, y + 46 + 18 * i, s, 12, fill=t["mutedFg"])


Refusal = tuple[str, str, str]


def refusals(
    c: Canvas,
    x: float,
    y: float,
    w: float,
    rows: list[Refusal],
    min_h: float = 0,
) -> None:
    """A card of answers: status badge, X-Culvert value, cause."""
    t = c.t
    h = max(min_h, 12 + 22 * len(rows) + 4)
    top = (h - 22 * len(rows)) / 2
    c.card(x, y, w, h, fill=tint(t["warning"], t["tintBase"], 0.08), stroke=t["warning"])
    for i, (status, marker, cause) in enumerate(rows):
        ry = y + top + 22 * i
        accent = t["destructive"] if status.startswith("5") else t["warning"]
        c.badge(x + 16, ry, status, accent, 40)
        c.text(x + 66, ry + 14, marker, 11, fill=t["mutedFg"])
        c.text(x + 170, ry + 14, cause, 12)


# --------------------------------------------------------------------
# Diagrams
# --------------------------------------------------------------------
def d_overview(t: Theme) -> str:
    c = Canvas(
        t,
        1180,
        376,
        "A podcast app requests a feed from the Worker, which hands the request to the Durable Object. "
        "The object sends it as a req frame down the WebSocket that the MinusPod instance opened and "
        "returns the instance's response.",
    )
    pri, mut = t["primary"], t["mutedFg"]
    hdr(c, 20, 34, "Podcast app")
    hdr(c, 290, 34, "Worker")
    hdr(c, 600, 34, "Durable Object")
    hdr(c, 910, 34, "Instance")
    c.card(20, 46, 150, 212)
    c.text(36, 78, "Podcast app", 14, weight=500)
    c.text(36, 98, "GET and HEAD only", 12, fill=mut)
    for x, title, subs in (
        (290, "Router", ["Checks the path,", "hashes the token,", "reads its D1 row"]),
        (600, "One per instance", ["Holds the socket,", "multiplexes streams,", "enforces limits"]),
    ):
        c.card(x, 46, 190, 212, fill=tint(pri, t["tintBase"], 0.06), stroke=pri)
        c.text(x + 16, 78, title, 15, fill=pri, weight=600)
        for i, s in enumerate(subs):
            c.text(x + 16, 102 + 20 * i, s, 12, fill=mut)
    c.card(910, 46, 250, 212)
    c.text(926, 78, "MinusPod or Audicle", 14, weight=500)
    c.text(926, 102, "Relay client keeps the socket up,", 12, fill=mut)
    c.text(926, 122, "calls the app's feed routes", 12, fill=mut)
    c.text(926, 142, "in process, and streams back", 12, fill=mut)
    c.text(926, 162, "the response.", 12, fill=mut)
    c.arrow(910, 232, 790, 232, color=pri)
    label(c, 850, 208, "1. opens the", pri)
    label(c, 850, 221, "WebSocket", pri)
    c.arrow(170, 130, 290, 130)
    label(c, 230, 106, "2. request for")
    label(c, 230, 119, "/r/<token>/<path>")
    c.arrow(480, 130, 600, 130)
    label(c, 540, 106, "3. hand-off")
    label(c, 540, 119, "by token hash")
    c.arrow(790, 120, 910, 120)
    label(c, 850, 96, "4. req frame")
    label(c, 850, 109, "down the socket")
    c.arrow(910, 156, 790, 156)
    label(c, 850, 174, "5. res and body")
    label(c, 850, 187, "frames")
    c.arrow(600, 236, 480, 236)
    label(c, 540, 224, "response")
    c.arrow(290, 236, 170, 236)
    label(c, 230, 224, "6. response")
    note(
        c,
        20,
        280,
        560,
        [
            "Nothing connects in to the instance. It opens the only connection,",
            "outward. When it is off, the relay has nothing to serve.",
        ],
        "NO OPEN PORT",
        t["success"],
    )
    note(
        c,
        600,
        280,
        560,
        [
            "Unknown, expired, and banned tokens are answered by the Worker",
            "alone. No Durable Object is woken for them.",
        ],
        "ANSWERED EARLY",
        pri,
    )
    return c.render()


def d_connect(t: Theme) -> str:
    c = Canvas(
        t,
        1180,
        560,
        "An instance connect passes the scheme check, kill switch, header check, secret check, and "
        "limit check. Each stage can refuse with a status and an X-Culvert value before the relay "
        "accepts the socket with 101 and sends ready.",
    )
    pri, ok = t["primary"], t["success"]
    hdr(c, 20, 34, "Connect to /v1/connect")
    hdr(c, 420, 34, "Refusals")
    rows: list[tuple[str, str, list[Refusal]]] = [
        (
            "1. Scheme check",
            "Worker, in production only",
            [("308", "none", "Plain http request. Location is the https address.")],
        ),
        (
            "2. Kill switch",
            "Worker: var first, runtime flag after step 3",
            [("429", "limited", "Kill switch on. Retry-After is a short fixed wait.")],
        ),
        (
            "3. Header check",
            "Worker, before the object is woken",
            [
                ("400", "none", "Header missing or malformed, or not a WebSocket upgrade."),
                ("426", "protocol", "Protocol number not supported."),
            ],
        ),
        (
            "4. Secret check",
            "Object: an unseen token registers here",
            [
                ("401", "secret_rejected", "Secret does not match the registered hash."),
                ("410", "expired", "Token is tombstoned."),
            ],
        ),
        (
            "5. Limit check",
            "Object: ban, daily limits, network limit",
            [
                (
                    "429",
                    "limited",
                    "Banned, over a daily limit, or network at its registration limit.",
                ),
                ("503", "none", "D1 failed, or IP_HASH_SECRET is unset on a first connect."),
            ],
        ),
    ]
    y = 46.0
    for i, (title, sub, rs) in enumerate(rows):
        h = 60
        step(c, 20, y, 360, h, title, [sub])
        refusals(c, 420, y, 740, rs, h)
        c.arrow(380, y + h / 2, 420, y + h / 2)
        if i < len(rows) - 1:
            c.arrow(200, y + h, 200, y + h + 16)
        y += h + 16
    c.arrow(200, y - 16, 200, y + 16, color=ok)
    y += 16
    step(
        c,
        20,
        y,
        360,
        78,
        "101 Accepted",
        ["Closes an earlier socket with 4001,", "then sends ready."],
        ok,
    )
    note(
        c,
        420,
        y,
        740,
        [
            "An unseen token registers on its first authenticated connect: the relay stores",
            "the hash of the secret (trust on first use). Later connects must match it.",
        ],
        "FIRST CONNECT",
        pri,
    )
    return c.render()


def d_listener(t: Theme) -> str:
    c = Canvas(
        t,
        1180,
        742,
        "The Worker checks a listener request for path and token hash and hands it to the Durable "
        "Object, which sends it to the instance as a req frame. The instance answers with a res frame "
        "and body frames, and the response returns to the podcast app. The diagram lists the "
        "refusals each stage can give.",
    )
    pri, mut = t["primary"], t["mutedFg"]
    bands = (
        (46, 200, "Worker: these answers wake no object"),
        (276, 190, "Durable Object"),
        (496, 130, "Instance"),
    )
    for by, bh, name in bands:
        c.card(20, by, 1140, bh, fill=tint(pri, t["tintBase"], 0.04))
        hdr(c, 36, by + 24, name)
    a, b, i, H = 126, 356, 536, 72
    step(c, 36, a, 200, H, "1. Path check", ["shape and method only"])
    step(c, 266, a, 200, H, "2. Token lookup", ["sha256, one D1 read"])
    step(c, 496, a, 200, H, "3. Hand-off", ["to the object by hash"], pri)
    c.arrow(236, a + H / 2, 266, a + H / 2)
    c.arrow(466, a + H / 2, 496, a + H / 2)
    refusals(
        c,
        720,
        86,
        440,
        [
            ("404", "none", "Bad path, not /r/<64 hex>/<more>"),
            ("405", "none", "Method other than GET or HEAD"),
            ("404", "unknown_token", "Token has no row"),
            ("410", "expired", "Token is tombstoned"),
            ("429", "limited", "Token banned, or kill switch on"),
            ("503", "none", "D1 read failed, Retry-After 30"),
        ],
    )
    c.vcurve(596, a + H, 136, b)
    step(c, 36, b, 200, H, "4. Open stream", ["limits and socket check"])
    step(c, 266, b, 200, H, "5. Send req frame", ["over the WebSocket"], pri)
    step(c, 496, b, 200, H, "8. Respond to app", ["head, then body;", "acks as bytes drain"])
    c.arrow(236, b + H / 2, 266, b + H / 2)
    refusals(
        c,
        720,
        316,
        440,
        [
            ("429", "limited", "Banned, over limit, or stream cap"),
            ("503", "offline", "No socket, or socket silent"),
            ("400", "none", "Serialized req exceeds 65536 bytes"),
            ("504", "timeout", "No res within 30 s"),
            ("502", "origin_error", "App sent err before res"),
        ],
    )
    step(c, 266, i, 200, H, "6. App answers", ["in-process feed call;", "res frame"])
    step(c, 496, i, 200, H, "7. Body frames, end", ["binary chunks, then end"])
    c.arrow(366, b + H, 366, i, color=pri)
    label(c, 392, 480, "req", pri)
    c.arrow(466, i + H / 2, 496, i + H / 2)
    c.arrow(560, i, 560, b + H, color=pri)
    label(c, 524, 480, "head, body", pri)
    c.arrow(640, b + H, 640, i, dash="4 4")
    c.text(648, 480, "ack", 11, fill=mut)
    note(
        c,
        720,
        516,
        440,
        [
            "Text frames are JSON. A binary frame is a 4-byte",
            "big-endian stream ID, then the payload.",
        ],
        "FRAMES",
    )
    note(
        c,
        20,
        646,
        1140,
        [
            "A listener request makes one primary-key D1 read and no write.",
            "Counters remain in the object and are flushed later.",
        ],
        "NO WRITE",
        t["success"],
    )
    return c.render()


def d_slow(t: Theme) -> str:
    c = Canvas(
        t,
        1180,
        904,
        "The Worker holds the listener's connection for a body of unknown length or above 1 MiB "
        "and pipes it through a stream of its own. A second request to the Durable Object is answered "
        "when the stream ends, and the Worker cuts the body only if the ending failed.",
    )
    pri, ok, war = t["primary"], t["success"], t["warning"]
    lanes = (
        (160, "Podcast app", "Reads the response", None),
        (450, "Worker", "Holds the listener", pri),
        (740, "Durable Object", "One per instance", pri),
        (1030, "Instance", "MinusPod or Audicle", None),
    )
    end = 656
    for x, title, sub, accent in lanes:
        step(c, x - 110, 46, 220, 64, title, [sub], accent)
        c.o.append(
            f'<path d="M {x} 110 L {x} {end}" stroke="{t["border"]}" stroke-width="1.5" '
            f'fill="none" stroke-dasharray="3 5"/>'
        )
    app, wrk, obj, ins = (lane[0] for lane in lanes)
    rows: list[tuple[int, int, int, list[str], str | None, str | None]] = [
        (app, wrk, 160, ["1. listen request"], None, None),
        (wrk, obj, 216, ["2. listen request,", "by token hash"], None, None),
        (obj, ins, 272, ["3. req frame"], None, None),
        (ins, obj, 328, ["4. res frame, then", "body frames"], None, None),
        (
            obj,
            wrk,
            384,
            ["5. response, body of unknown length", "or above 1 MiB, identity header added"],
            pri,
            None,
        ),
        (
            wrk,
            app,
            440,
            ["6. response, body piped through", "a stream of the Worker's own"],
            None,
            None,
        ),
        (wrk, obj, 496, ["7. second request,", "with the identity header"], pri, None),
        (
            obj,
            wrk,
            552,
            ["8. answer when the stream ends:", "empty if normal, else the error class"],
            pri,
            None,
        ),
        (wrk, app, 608, ["9. failed ending only:", "the Worker cuts the body"], war, "4 4"),
    ]
    for x1, x2, y, lines, color, dash in rows:
        if color == war:  # no warning marker exists; draw the head so it matches the line
            c.o.append(
                f'<path d="M {x1} {y} L {x2 + 8} {y}" stroke="{color}" stroke-width="1.5" '
                f'fill="none" stroke-dasharray="{dash}"/>'
                f'<path d="M {x2 + 8.1} {y - 3.6} L {x2} {y} L {x2 + 8.1} {y + 3.6} z" fill="{color}"/>'
            )
        else:
            c.arrow(x1, y, x2, y, color=color, dash=dash)
        mid = (x1 + x2) / 2
        for k, ln in enumerate(lines):
            label(c, mid, y - 7 - 13 * (len(lines) - 1 - k), ln, color)
    step(c, obj - 110, 580, 220, 64, "Request closes", ["The object can hibernate"], ok)
    note(
        c,
        20,
        676,
        1140,
        [
            "A stream that ends as stalled, idle, lifetime, socket closed, or listener gone is a failed ending.",
            "The Worker cuts the body, and the object's request closes, so the object can hibernate. The Worker",
            "still holds a stalled listener until the cut. If the listener left, no body remains to cut.",
        ],
        "FAILED ENDING",
        war,
    )
    note(
        c,
        20,
        790,
        560,
        [
            "These responses remain on the single-request path:",
            "HEAD, 304, any response with no body, and a body of",
            "known length at or below 1 MiB.",
        ],
        "NOT WATCHED",
        ok,
    )
    note(
        c,
        600,
        790,
        560,
        [
            "A watched response costs one extra Durable Object",
            "request, the second request in step 7. It is counted",
            "as a request in usage.",
        ],
        "COST",
        pri,
    )
    return c.render()


def d_endings(t: Theme) -> str:
    c = Canvas(
        t,
        1180,
        712,
        "A table of eight ways a stream ends, with what the listener and the instance see for each: "
        "complete, listener gone, stalled, idle, lifetime cap, socket lost, over limit, and kill switch.",
    )
    ok, mut, war, bad = t["success"], t["mutedFg"], t["warning"], t["destructive"]
    for x, name in ((40, "Ending"), (200, "Cause"), (600, "Listener sees"), (900, "Instance sees")):
        hdr(c, x, 34, name)
    rows: list[tuple[str, str, list[str], list[str], list[str]]] = [
        (
            "Complete",
            ok,
            ["The app sends end and the buffered bytes", "drain to the listener."],
            ["The full response, then the body closes."],
            ["Nothing more. The slot is freed."],
        ),
        (
            "Listener gone",
            mut,
            ["The podcast app disconnects mid-stream."],
            ["Nothing: the listener has left."],
            ["A cancel frame for that stream only."],
        ),
        (
            "Stalled",
            war,
            ["Bytes wait, and the listener drains less than", "65536 B in a 60 s window."],
            ["The response is aborted."],
            ["A cancel frame for that stream."],
        ),
        (
            "Idle",
            war,
            ["The app sends nothing for 60 s and nothing", "waits for the listener."],
            ["The response is aborted."],
            ["A cancel frame for that stream."],
        ),
        (
            "Lifetime cap",
            war,
            ["The stream is older than 21600 s,", "however fast it drains."],
            ["The response is aborted."],
            ["A cancel frame for that stream."],
        ),
        (
            "Socket lost",
            war,
            ["The socket drops, is replaced (4001), or is", "silent for more than 60 s (4005)."],
            ["503 offline before the res frame;", "the response is aborted after it."],
            ["Close code 4001 or 4005, or none.", "Reconnects with backoff."],
        ),
        (
            "Over limit",
            bad,
            [
                "Daily bytes exceed the limit mid-stream, or the",
                "last open stream ends over the request limit.",
            ],
            ["Streams are cut when bytes exceed the limit.", "Later requests: 429 limited."],
            ["Close code 4002.", "A connect then receives 429 limited."],
        ),
        (
            "Kill switch",
            bad,
            ["The operator turns the var or flag on."],
            ["New requests: 429 limited, answered by", "the Worker. No object is woken."],
            ["The socket remains open. A connect", "receives 429 limited."],
        ),
    ]
    y = 46
    for name, accent, cause, listener, instance in rows:
        c.card(20, y, 1140, 60)
        c.o.append(f'<rect x="20" y="{y + 1}" width="4" height="58" rx="2" fill="{accent}"/>')
        c.text(40, y + 35, name, 14, weight=500)
        for x, lines in ((200, cause), (600, listener), (900, instance)):
            for k, ln in enumerate(lines):
                c.text(x, y + (35 if len(lines) == 1 else 26 + 18 * k), ln, 12)
        y += 70
    note(
        c,
        20,
        y + 6,
        1140,
        [
            "Stalled, idle, and lifetime are logged as error classes and counted in errorsToday.",
            "A stream that ends frees its slot, and the app sends nothing more for it.",
        ],
        "ERROR CLASSES",
        t["primary"],
    )
    return c.render()


def d_usage(t: Theme) -> str:
    c = Canvas(
        t,
        1180,
        454,
        "Each Durable Object keeps usage counters and flushes them to D1 from its alarm. An hourly "
        "Worker cron sums the day's rows, compares them with the daily caps, and sends signed "
        "webhook notices.",
    )
    pri = t["primary"]
    w, h, r1, r2 = 320, 100, 46, 196
    cols = (20, 430, 840)
    step(
        c,
        cols[0],
        r1,
        w,
        h,
        "Durable Object counters",
        [
            "requests, bytes, active seconds,",
            "peak streams, error counts",
            "saved as each stream ends",
        ],
    )
    step(
        c,
        cols[1],
        r1,
        w,
        h,
        "Alarm: flush job",
        [
            "FLUSH_INTERVAL_S (3600 s by default)",
            "after the first traffic since the last",
            "flush. None when there is no traffic.",
        ],
        pri,
    )
    step(
        c,
        cols[2],
        r1,
        w,
        h,
        "D1 usage table",
        [
            "one row per instance per day;",
            "error counts go to relay_counters;",
            "a failed write retries after ALARM_RETRY_S",
        ],
    )
    c.arrow(cols[0] + w, r1 + 50, cols[1], r1 + 50)
    label(c, 385, r1 + 40, "alarm due")
    c.arrow(cols[1] + w, r1 + 50, cols[2], r1 + 50)
    label(c, 795, r1 + 40, "one D1 batch")
    step(
        c,
        cols[2],
        r2,
        w,
        h,
        "Hourly Worker cron",
        [
            "minute 7 of every hour; deletes usage",
            "rows older than 30 days, then sums",
            "today's usage rows",
        ],
        pri,
    )
    step(
        c,
        cols[1],
        r2,
        w,
        h,
        "Compare with the caps",
        [
            "DO requests, DO duration, D1 writes,",
            "and Worker requests, against CAP_*;",
            "also registrations and over-limit counts",
        ],
    )
    step(
        c,
        cols[0],
        r2,
        w,
        h,
        "Webhook",
        [
            "Relay Cap Warning at 80 percent,",
            "Relay Cap Reached at 100 percent;",
            "signed POST, only if WEBHOOK_URL is set",
        ],
        t["success"],
    )
    c.arrow(cols[2] + w / 2, r1 + h, cols[2] + w / 2, r2)
    c.text(cols[2] + w / 2 + 10, r1 + h + 28, "read hourly", 11, fill=t["mutedFg"])
    c.arrow(cols[2], r2 + 50, cols[1] + w, r2 + 50)
    label(c, 795, r2 + 40, "today's sums")
    c.arrow(cols[1], r2 + 50, cols[0] + w, r2 + 50)
    label(c, 385, r2 + 40, "crosses a line")
    note(
        c,
        20,
        340,
        560,
        [
            "Each cap level and each spike goes out once per UTC day.",
            "At most 5 per event name per hour, then one Notifications",
            "Suppressed notice. A failing receiver receives two attempts.",
        ],
        "DELIVERY",
    )
    note(
        c,
        600,
        340,
        560,
        [
            "Totals are estimates from flushed usage, so a notice can lag",
            "by up to an hour. A payload holds counts and percentages only,",
            "never a token, token hash, network hash, or address.",
        ],
        "CONTENT AND TIMING",
        pri,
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
