"""The look of the owner's window: a deep blue head-up display around a luminous core, matching ttk styles,
and the widgets the window needs (a titled section, the core itself, and a stage for one thing at a time).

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

BG, PANEL = "#030817", "#071430"  # the night behind everything, and a section on it
CYAN, MID, BORDER = "#35dcff", "#35dcff", "#1f55a8"  # bright light, the line colour, faint edges
TEXT, BRIGHT, MUTED, SELECT = "#d3e4ff", "#f5faff", "#8fb0e0", "#0f3270"
GREEN, AMBER, RED, GREY = "#6fe8b0", "#ffb648", "#ff7480", "#93a2bd"  # running, warning, halted, not set up
BLUE, BEAM = "#2f7dff", "#1748d8"  # the lines and the light of the scenery; no text is in these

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
    # the tabs are a menu down the left side, under the name
    st.configure(
        "HUD.TNotebook", background=BG, borderwidth=0, tabposition="wn", tabmargins=(12, 64, 8, 0), **flat
    )
    st.configure("Bare.TNotebook", background=BG, borderwidth=0, tabmargins=0, **flat)
    st.layout("Bare.TNotebook.Tab", [])  # the same notebook with no menu, while a stage fills the window
    st.configure(
        "HUD.TNotebook.Tab",
        background=BG,
        foreground=MUTED,
        font=font(11),
        padding=(14, 7),
        width=11,
        focuscolor=CYAN,  # the dotted ring when the tabs have the keyboard focus
        **flat,
    )
    st.map(
        "HUD.TNotebook.Tab",
        background=[("selected", SELECT)],
        foreground=[("selected", CYAN)],
        **{k: [("selected", CYAN)] for k in flat},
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
    """A section with a faint edge and, if given, a title in sentence case. Put content in `body`."""

    def __init__(self, parent, title: str = "", bg: str = PANEL):
        super().__init__(parent, bg=bg, highlightthickness=1, highlightbackground=BORDER)
        if title:
            tk.Label(self, text=title, bg=bg, fg=CYAN, font=font(11, True)).pack(
                anchor="w", padx=10, pady=(4, 0)
            )
        self.body = tk.Frame(self, bg=bg)
        self.body.pack(fill="both", expand=True, padx=10, pady=(0, 6))


def brackets(p: gdip.Picture, w: int, h: int) -> None:
    """A bright corner at each corner of the page."""
    for x, dx in ((14, 26), (w - 15, -26)):
        for y, dy in ((14, 26), (h - 15, -26)):
            p.line(x, y, x + dx, y, CYAN, 0.8, 2)
            p.line(x, y, x, y + dy, CYAN, 0.8, 2)


class Stage(tk.Canvas):
    """A whole page for one thing: a small line, a large one, more lines under it, and rows of a list, over a
    beam of blue light. Text that is long gets smaller, and in the end is cut. `show` takes what to say;
    `upto` is how many of `lines` are out already, and the rest keep their place."""

    SCALES = (1, 0.84, 0.7, 0.58, 0.48, 0.4)

    def __init__(self, parent):
        super().__init__(parent, bg=BG, width=360, height=340, highlightthickness=0, bd=0)
        self.shown = {"kicker": "", "title": "", "lines": [], "rows": [], "upto": None, "colour": BRIGHT}
        self.draw_id = self.light = None
        self.lit = (0, 0)  # the size the light was drawn for
        self.part = 0.0
        self.bind("<Configure>", lambda _e: self.redraw_soon())
        self.bind("<Destroy>", lambda _e: self.stop())

    def show(self, **what) -> None:
        if any(self.shown[k] != v for k, v in what.items()):
            self.shown.update(what)
            self.redraw_soon()

    def redraw_soon(self) -> None:
        if not self.draw_id:
            self.draw_id = self.after_idle(self.redraw)

    def stop(self) -> None:
        if self.draw_id:
            self.after_cancel(self.draw_id)
            self.draw_id = None

    def progress(self, part: float) -> None:
        """How much of its time the page has had, as a line along the top."""
        self.part = max(0.0, min(part, 1.0))
        self.coords("time", 0, 0, self.winfo_width() * self.part, 3)

    def backdrop(self, w: int, h: int) -> tk.PhotoImage:
        p = gdip.Picture(w, h, BG)
        for i in range(9):  # overlapping pools of light along a slant make one soft beam
            t = i / 8
            p.glow(w * (0.62 - 0.24 * t), h * (1.05 * t - 0.05), h * 0.46, BEAM, 0.24 - 0.14 * t)
        brackets(p, w, h)
        return tk.PhotoImage(master=self, data=p.ppm(), format="PPM")

    def words(self, w: int, scale: float, cut: int | None) -> int:
        """Lay everything out from the top down and return where it ends."""
        s, y, wide = self.shown, 0, int(w * 0.78)

        def put(text, size, colour, gap, out=True):
            nonlocal y
            if text:
                item = self.create_text(
                    w // 2, y, text=text, anchor="n", justify="center", width=wide, fill=colour, tags="words"
                )
                self.itemconfigure(item, font=font(max(9, round(size * scale)), light=size > 20))
                y = self.bbox(item)[3] + round(gap * scale)
                if not out:  # it keeps its place; only now, because hidden text has no size
                    self.itemconfigure(item, state="hidden")

        def short(text):
            return text if cut is None or len(text) <= cut else text[:cut].rstrip() + "\u2026"

        put(short(s["kicker"]), 14, MUTED, 18)
        put(short(s["title"]), 44, s["colour"], 26)
        for i, line in enumerate(s["lines"]):
            put(short(line), 22, TEXT, 12, out=s["upto"] is None or i < s["upto"])
        if s["rows"]:
            face = font(max(9, round(15 * scale)))
            measure, tall, half = (
                tkfont.Font(root=self, font=face),
                round(46 * scale),
                min(int(w * 0.33), 420),
            )
            for left, right, colour in s["rows"]:
                x1, x2 = w // 2 - half, w // 2 + half
                self.create_rectangle(x1, y, x2, y + tall, fill=PANEL, outline=BORDER, tags="words")
                self.create_line(x1, y, x1, y + tall, fill=colour, width=3, tags="words")
                end = self.create_text(x2 - 16, y + tall // 2, text=right, anchor="e", fill=colour, font=face,
                                       tags="words")  # fmt: skip
                room = self.bbox(end)[0] - x1 - 34
                self.create_text(x1 + 18, y + tall // 2, text=fit(left, room, measure), anchor="w",
                                 fill=BRIGHT, font=face, tags="words")  # fmt: skip
                y += tall + round(10 * scale)
        return y

    def redraw(self) -> None:
        self.draw_id = None
        w, h = max(self.winfo_width(), 360), max(self.winfo_height(), 340)
        self.delete("all")
        if self.lit != (w, h):
            self.light, self.lit = self.backdrop(w, h), (w, h)
        self.create_image(0, 0, image=self.light, anchor="nw")
        room, cut = int(h * 0.76), None
        for scale in self.SCALES:
            self.delete("words")
            if (tall := self.words(w, scale, cut)) <= room:
                break
        longest = max(map(len, (self.shown["title"], *self.shown["lines"])))
        while tall > room and longest > 40:  # the whole text is in the chat as well
            cut = longest = longest * 4 // 5
            self.delete("words")
            tall = self.words(w, scale, cut)
        self.move("words", 0, max(int(h * 0.12), (h - tall) // 2))
        self.create_rectangle(0, 0, 0, 3, fill=CYAN, outline="", tags="time")
        self.progress(self.part)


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
    """The core: a ball of light in rings, over a floor of lines, with no words or figures; its colour is
    the state. `draw` takes what to show. The inner ring turns and the ball breathes only while on screen."""

    FRAME_MS = 165  # six frames a second, to stay under 3% of one CPU core
    FRAMES = 24  # one breath; the dashes move on by one dash every third of it
    TICKS, DASHES = 90, 48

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
        return w, h, w // 2, h // 2, int(min(w, h) * 0.40)

    def scenery(self, p: gdip.Picture, w: int, h: int, cx: int, cy: int, r: int) -> None:
        """What stands still behind the rings: light, a floor that runs to the horizon, and circuit lines."""
        p.glow(cx, cy, r * 2.3, BEAM, 0.62)
        far, near = h * 0.72, h + 2  # the horizon, and the edge of the page
        for i in range(-22, 23):
            p.line(cx + i * w * 0.030, far, cx + i * w * 0.115, near, BLUE, 0.48)
        for i in range(1, 9):
            y = far + (near - far) * (i / 8) ** 2
            p.line(0, y, w, y, BLUE, 0.20 + 0.05 * i)
        p.line(0, far, w, far, BLUE, 0.18)
        for side in (-1, 1):  # circuit lines, the same on both sides
            for y, inner, step in ((0.16, 1.02, 0.07), (0.30, 1.28, -0.06), (0.60, 1.30, 0.05)):
                x1, x2, x3 = cx + side * r * inner, cx + side * r * (inner + 0.16), cx + side * w / 2
                p.line(x1, h * y, x2, h * (y + step), BLUE, 0.6, 1.3)
                p.line(x2, h * (y + step), x3, h * (y + step), BLUE, 0.6, 1.3)
                p.dot(x1, h * y, 3, CYAN, 0.9)
        brackets(p, w, h)

    def paint(self, p: gdip.Picture, cx: int, cy: int, r: int, frame: int) -> None:
        """Every mark, as it stands in animation frame `frame`."""
        s, c = self.state, self.state["colour"]
        breath = (1 - math.cos(2 * math.pi * frame / self.FRAMES)) / 2
        self.scenery(p, *self.size()[:2], cx, cy, r)

        def spoke(a, r1, r2, colour, alpha, width=1.0):
            a = math.radians(a - 90)
            p.line(cx + r1 * math.cos(a), cy + r1 * math.sin(a), cx + r2 * math.cos(a),
                   cy + r2 * math.sin(a), colour, alpha, width)  # fmt: skip

        for i in range(72):  # a wide faint ring that the page cuts off
            spoke(i * 5, r * 1.30, r * 1.35, BLUE, 0.55, 1.5)
        for start in (200, 292, 20):
            p.arc(cx, cy, r * 1.22, start, 46, BLUE, 0.8, 1.6)
        for i in range(96):  # a 24 hour dial in quarter hours, midnight at the top
            long = i % 12 == 0
            spoke(i * 3.75, r * 1.06, r * (1.11 if long else 1.08), c, 0.9 if long else 0.4, 1.4)
        for hour in s["hours"]:  # a reminder due in the next 24 hours, at its time of day
            spoke(hour * 15, r * 1.02, r * 1.14, BRIGHT, 1, 3)
        # the thick ring of ticks: lit as far as today's uploads go, and never quite dark
        lit = max(self.TICKS // 12, round(self.TICKS * min(s["upload"], 1)))
        for i in range(self.TICKS):
            spoke(i * 360 / self.TICKS, r * 0.93, r * 0.99, c, 1 if i < lit else 0.42, 2.4)
        # the bright broken arc: its last part is amber and red for what was refused and failed today
        total, refused, failed = s["activity"]
        p.arc(cx, cy, r * 0.84, 0, 360, BLUE, 0.7, 1.2)
        at, span = 140.0, 250.0
        parts = [(max(total - refused - failed, 0), BRIGHT), (refused, AMBER), (failed, RED)]
        sizes = [(max(n / total, 0.03), colour) for n, colour in parts if n] if total else [(1, BRIGHT)]
        for share, colour in sizes:
            sweep = span * share / sum(x for x, _ in sizes)
            p.arc(cx, cy, r * 0.84, at, sweep, colour, 0.25, 9)
            p.arc(cx, cy, r * 0.84, at, sweep, colour, 0.95, 3.2)
            at += sweep
        p.arc(cx, cy, r * 0.70, 0, 360, c, 0.18, 9)
        p.arc(cx, cy, r * 0.70, 0, 360, c, 0.85, 1.8)
        p.glow(cx, cy, r * 0.60, c, 0.80 + 0.20 * breath)
        turn = frame % (self.FRAMES // 3) * (360 / self.DASHES) / (self.FRAMES // 3)
        for i in range(self.DASHES):
            spoke(turn + i * 360 / self.DASHES, r * 0.50, r * 0.55, c, 0.9, 2)
        p.arc(cx, cy, r * 0.455, 0, 360, c, 0.35, 5)
        p.dot(cx, cy, r * 0.44, c, 0.62)
        p.glow(cx, cy, r * 0.44, c, 0.85 + 0.15 * breath)
        p.glow(cx, cy, r * (0.24 + 0.05 * breath), BRIGHT, 0.95)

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
