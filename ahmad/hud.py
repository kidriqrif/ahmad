"""The look of the owner's window: a dark head-up display around a luminous core, matching ttk styles,
and the two widgets the window needs (a titled section and the core itself).

Tk, ttk and Windows' GDI+ (ahmad/gdip.py) only. Nothing here talks to core. No image files are shipped. The
only motion is slow, on the core, and only while it is on screen. See spec/SPEC-window.md.
"""

from __future__ import annotations

import ctypes
import math
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from ahmad import gdip

BG = PANEL = "#04090c"  # one ground: nothing is a box
CYAN, MID, BORDER = "#3fd6e8", "#3fd6e8", "#2a6f80"  # bright light, the line colour, faint edges
TEXT, BRIGHT, MUTED, SELECT = "#cdeaf0", "#f2fdff", "#74a3ae", "#10333c"
GREEN, AMBER, RED, GREY = "#7fe0b4", "#ffb648", "#ff6b76", "#8b97a1"  # running, warning, halted, not set up

_text = _semi = _light = "Segoe UI"


def setup(root: tk.Misc) -> None:
    """Pick the fonts and restyle ttk. `clam` is needed: the native Windows theme ignores table colours."""
    global _text, _semi, _light
    have = set(tkfont.families(root))
    base = "Segoe UI"
    if base not in have:
        base = tkfont.nametofont("TkDefaultFont", root=root).actual()["family"]

    def pick(*names):
        return next((n for n in names if n in have), base)

    _text = pick("Bahnschrift SemiLight SemiConde", "Bahnschrift SemiLight", "Bahnschrift")
    _semi = pick("Bahnschrift SemiCondensed", "Bahnschrift")
    _light = pick("Bahnschrift Light SemiCondensed", "Bahnschrift Light", "Bahnschrift")
    st = ttk.Style(root)
    st.theme_use("clam")
    flat = {"bordercolor": BG, "lightcolor": BG, "darkcolor": BG}  # clam edges everything; hide the edges
    st.configure("HUD.TNotebook", background=BG, borderwidth=0, tabmargins=(16, 8, 0, 0), **flat)
    st.configure(
        "HUD.TNotebook.Tab",
        background=BG,
        foreground=MUTED,
        font=font(10),
        padding=(14, 4),
        focuscolor=CYAN,  # the dotted ring when the tabs have the keyboard focus
        **flat,
    )
    st.map(
        "HUD.TNotebook.Tab",
        background=[("selected", BG)],
        foreground=[("selected", CYAN)],
        **{k: [("selected", BG)] for k in flat},
        expand=[("selected", (0, 0, 0, 0))],
    )
    edges = {"bordercolor": PANEL, "lightcolor": PANEL, "darkcolor": PANEL}
    st.configure(
        "HUD.Treeview",
        background=PANEL,
        fieldbackground=PANEL,
        foreground=TEXT,
        font=font(9),
        rowheight=tkfont.Font(root=root, font=font(9)).metrics("linespace") + 5,
        borderwidth=1,
        **edges,
    )
    st.map(
        "HUD.Treeview",
        background=[("selected", SELECT)],
        foreground=[("selected", BRIGHT)],
        **{k: [("focus", CYAN)] for k in edges},  # a table with the keyboard focus gets an accent edge
    )
    st.configure(
        "HUD.Treeview.Heading",
        background=PANEL,
        foreground=MUTED,
        font=font(8),
        relief="flat",
        padding=(4, 3),
        **edges,
    )
    st.map("HUD.Treeview.Heading", background=[("active", SELECT)], foreground=[("active", BRIGHT)])
    st.configure(
        "HUD.Vertical.TScrollbar",
        background=BORDER,
        troughcolor=PANEL,
        gripcount=0,
        arrowsize=8,
        **{**edges, "lightcolor": BORDER, "darkcolor": BORDER},
    )
    st.layout(  # a bare thumb in a trough: no arrow buttons
        "HUD.Vertical.TScrollbar",
        [
            (
                "Vertical.Scrollbar.trough",
                {"sticky": "ns", "children": [("Vertical.Scrollbar.thumb", {"expand": "1"})]},
            )
        ],
    )
    st.map("HUD.Vertical.TScrollbar", background=[("active", MUTED)])


def font(size: int, bold: bool = False, light: bool = False) -> tuple:
    return (_light if light else _semi if bold else _text, size)


def fit(text: str, px: int, measure: tkfont.Font) -> str:
    """`text` as it is when it fits in `px` pixels; otherwise cut short and ended with an ellipsis, so a long
    table cell shows that it goes on instead of stopping in the middle of a letter."""
    if measure.measure(text) <= px:
        return text
    n = len(text)
    while n and measure.measure(text[:n].rstrip() + "\u2026") > px:
        n -= 1
    return text[:n].rstrip() + "\u2026"


class Panel(tk.Frame):
    """A section with no border and, if given, a title in sentence case. Put content in `body`."""

    def __init__(self, parent, title: str = "", bg: str = BG):
        super().__init__(parent, bg=bg)
        if title:
            tk.Label(self, text=title, bg=bg, fg=TEXT, font=font(12, True)).pack(anchor="w")
        self.body = tk.Frame(self, bg=bg)
        self.body.pack(fill="both", expand=True, pady=(2, 0))


def mark(size: int) -> bytes:
    """The small still core beside the chat entry, as PPM bytes."""
    p, m = gdip.Picture(size, size, BG), size / 2
    p.glow(m, m, m * 0.7, CYAN, 0.7)
    p.arc(m, m, m - 2, 0, 360, CYAN, 0.25)
    for start in (-80, 40, 160):
        p.arc(m, m, m * 0.66, start, 80, CYAN, 0.9, 1.8)
    p.dot(m, m, m * 0.17, BRIGHT)
    return p.ppm()


def animations_on() -> bool:
    """Windows' "show animations" setting (SPI_GETCLIENTAREAANIMATION)."""
    on = ctypes.c_int(1)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
    return bool(on.value)


class Reactor(tk.Canvas):
    """The core: heavy blocks, arcs and dashes with no words or figures; its colour is the state. `draw` takes
    what to show. The dashed ring turns and the centre breathes only while the canvas is on screen."""

    FRAME_MS = 165  # six frames a second, to stay under 3% of one CPU core
    FRAMES = 24  # one breath; the dashes move on by one dash every third of it
    BLOCKS, DASHES = 10, 30

    def __init__(self, parent):
        super().__init__(parent, bg=BG, width=360, height=340, highlightthickness=0, bd=0)
        self.state = {"colour": GREY, "upload": 0.0, "activity": (0, 0, 0), "hours": []}
        self.frames: dict[int, tk.PhotoImage] = {}  # the moving middle, each made when first needed
        self.tick_id = self.draw_id = self.inner = None
        self.frame = 0
        self.moving = animations_on()
        self.bind("<Configure>", lambda _e: self.redraw_soon())
        self.bind("<Map>", lambda _e: self.start())
        self.winfo_toplevel().bind("<Map>", lambda _e: self.start(), add="+")  # back from minimized
        self.bind("<Destroy>", lambda _e: self.stop())

    def draw(self, **state) -> None:
        if any(self.state[k] != v for k, v in state.items()):  # every refresh calls this: redraw on change
            self.state.update(state)
            self.redraw_soon()

    def redraw_soon(self) -> None:
        if not self.draw_id:
            self.draw_id = self.after_idle(self.redraw)

    def stop(self) -> None:
        for pending in (self.tick_id, self.draw_id):
            if pending:
                self.after_cancel(pending)
        self.tick_id = self.draw_id = None

    def start(self) -> None:
        if self.moving and not self.tick_id and self.winfo_exists():
            self.tick_id = self.after(self.FRAME_MS, self.tick)

    def tick(self) -> None:
        self.tick_id = None
        if not self.winfo_viewable():  # another tab, or minimized: <Map> starts it again
            return
        self.frame += 1
        if self.inner:
            self.itemconfigure(self.inner, image=self.middle(self.frame % self.FRAMES))
        self.start()

    def size(self) -> tuple[int, int, int, int, int]:
        w, h = max(self.winfo_width(), 360), max(self.winfo_height(), 340)
        return w, h, w // 2, h // 2, int(min(w, h) / 2 - 16)

    def paint(self, p: gdip.Picture, cx: int, cy: int, r: int, frame: int) -> None:
        """Every mark, as it stands in animation frame `frame`."""
        s, c = self.state, self.state["colour"]
        breath = (1 - math.cos(2 * math.pi * frame / self.FRAMES)) / 2

        def spoke(a, r1, r2, colour, alpha, width=1.0):
            a = math.radians(a - 90)
            p.line(cx + r1 * math.cos(a), cy + r1 * math.sin(a), cx + r2 * math.cos(a),
                   cy + r2 * math.sin(a), colour, alpha, width)  # fmt: skip

        p.glow(cx, cy, r * 0.70, c, 0.12 + 0.06 * breath)
        for i in range(96):  # a 24 hour dial in quarter hours, midnight at the top
            long = i % 12 == 0
            spoke(i * 3.75, r - (8 if long else 3), r + 2, c, 0.7 if long else 0.3)
        for hour in s["hours"]:  # a reminder due in the next 24 hours, at its time of day
            spoke(hour * 15, r - 11, r + 6, BRIGHT, 1, 2.5)
        # the blocks: one lit for each third of today's uploads, and always one so it never looks switched off
        lit = [6, 1, 3][: max(1, math.ceil(min(s["upload"], 1) * 3 - 0.01))]
        step, wide = 360 / self.BLOCKS, r * 0.13
        for i in range(self.BLOCKS):
            if i in lit:
                p.arc(cx, cy, r * 0.83, i * step - 90, step - 5, c, 0.22, wide + 10)
            p.arc(cx, cy, r * 0.83, i * step - 90, step - 5, c, 1 if i in lit else 0.36, wide)
        # the bright partial arc: its last part is amber and red for what was refused and failed today
        total, refused, failed = s["activity"]
        p.arc(cx, cy, r * 0.70, 0, 360, c, 0.10)
        at, span = 140.0, 250.0
        parts = [(max(total - refused - failed, 0), c), (refused, AMBER), (failed, RED)]
        sizes = [(max(n / total, 0.03), colour) for n, colour in parts if n] if total else [(1, c)]
        for share, colour in sizes:
            sweep = span * share / sum(x for x, _ in sizes)
            p.arc(cx, cy, r * 0.70, at, sweep, colour, 0.95, 3)
            at += sweep
        turn = frame % (self.FRAMES // 3) * (360 / self.DASHES) / (self.FRAMES // 3)
        for i in range(self.DASHES):
            p.arc(cx, cy, r * 0.55, turn + i * 360 / self.DASHES, 7, c, 0.85, r * 0.055)
        p.glow(cx, cy, r * 0.45, c, 0.45 + 0.35 * breath)
        p.glow(cx, cy, r * 0.20, BRIGHT, 0.18 + 0.20 * breath)
        p.arc(cx, cy, r * 0.43, 0, 360, c, 0.20, 11)
        p.arc(cx, cy, r * 0.43, 0, 360, c, 1, 3.5)
        p.arc(cx, cy, r * 0.37, 0, 360, c, 0.30, 1.5)

    def middle(self, frame: int) -> tk.PhotoImage:
        """The square that holds the moving parts, in animation frame `frame`."""
        if frame not in self.frames:
            _w, _h, cx, cy, r = self.size()
            half = int(r * 0.60)
            q = gdip.Picture(2 * half, 2 * half, BG, cx - half, cy - half)
            self.paint(q, cx, cy, r, frame)
            self.frames[frame] = tk.PhotoImage(master=self, data=q.ppm(), format="PPM")
        return self.frames[frame]

    def redraw(self) -> None:
        self.draw_id = None
        w, h, cx, cy, r = self.size()
        p = gdip.Picture(w, h, BG)
        self.paint(p, cx, cy, r, 0)
        self.delete("all")
        self.still = tk.PhotoImage(master=self, data=p.ppm(), format="PPM")
        self.create_image(0, 0, image=self.still, anchor="nw")
        self.frames = {}
        half = int(r * 0.60)
        self.inner = None
        if self.moving:
            image = self.middle(self.frame % self.FRAMES)
            self.inner = self.create_image(cx - half, cy - half, anchor="nw", image=image)
        self.start()
