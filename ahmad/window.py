"""`ahmad-window`: the owner's chat window. Type to Ahmad, read the answers, and see reminders arrive.
It fills the screen. Home greets, and has what comes next and a few figures. Chat is the second permanent
page. Others open when Ahmad has something to tell, and close by themselves. What is said aloud is not
written out here. It runs as the owner and talks to core only through the pipe, like the voice frontend. The
look is in ahmad/hud.py. See spec/SPEC-window.md."""

from __future__ import annotations

import asyncio
import ctypes
import queue
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from datetime import date, datetime
from tkinter import font as tkfont
from tkinter import ttk

from ahmad import hud, tray
from ahmad.core import win32
from ahmad.core.logfile import log_to
from ahmad.hud import AMBER, GREEN, GREY, RED, px  # status colours (grey: not reachable, or not set up)
from ahmad.pill import Pill
from ahmad.voice.client import CoreClient

RETRY = 5  # seconds between tries to reach core, which may start after the window does
MAX_TEXT = 2000  # core cuts a line off here (server.py), so a longer one is refused instead of half-sent
TITLE = "AHMAD"
NEXT = 3  # the most reminders Home lists
DASH_EVERY = 5  # seconds between asks for the dashboard, while the window is open
SEEN_FOR = 30  # seconds a message or video tab stays in front of the owner, or a list open, before it closes
DOWN_FOR = 120  # seconds without core before the owner is told: a restart takes less
KEPT = 5  # the most messages, or videos, one tab holds
EVENTS = 8  # the most lines of activity Details lists: with more, a full page is taller than a small screen
PLATFORMS = 3  # the most crossposting lines Details can show, for measuring the smallest window
NOT_UNDERSTOOD = "Dashboard data not understood"  # core answered, but the window cannot draw it (amber)
STOPPED = "Ahmad's background service has stopped. No reminders or calls until it runs again."
WAITING = "Waiting for Ahmad..."  # shown until core has answered the dashboard for the first time
ON, OFF = "\u25cf", "\u25cb"  # a filled dot for a service that is set up, an empty one for one that is not
PAD = 10
GUTTER = 24  # the space that separates sections, in place of borders
# Readable words for the audit codes the activity list shows; a code not listed here is shown as it is.
WORDS = {
    "core": "Ahmad",
    "brain.answer": "Answer",
    "brain.route": "Model choice",
    "brain.laptop": "Laptop or talk",
    "core.halt": "Stop everything",
    "core.error": "Internal error",
    "message.owner": "Message to you",
    "message.contact": "Message to contact",
    "self.reminder": "Reminder",
    "self.note": "Note",
    "self.calendar": "Your calendar",
    "policy.rule": "Rule change",
    "policy.learn": "Learning offer",
    "read.email": "Read email",
    "read.calendar": "Read calendar",
    "read.web": "Read the web",
    "read.news": "Read the news",
    "read.weather": "Weather",
    "video.make": "Make video",
    "video.upload": "Video upload",
    "video.post": "Video post",
    "video.learn": "Video results",
    "computer.lesson": "Laptop lesson",
    "read": "Read",
    "ran": "Done",
    "done": "Done",
    "needs_approval": "Needs your okay",
    "needs_owner": "Needs you",
    "refused_halt": "Refused: halted",
    "refused_unverified": "Refused: not confirmed as you",
    "refused_private": "Refused: private",
    "refused_secret": "Refused: secret",
    "refused_floored": "Refused: not allowed",
    "refused_malformed": "Refused: malformed",
    "failed": "Failed",
    "approved": "Approved",
    "rejected": "Rejected",
    "expired": "Expired",
    "cancelled": "Cancelled",
    "cut off": "Cut off",
    "answered": "Answered",
    "routed": "Routed",
    "uploaded": "Uploaded",
    "posted": "Posted",
    "saved": "Saved",
    "core.start": "Ahmad started",
    "telegram.turn": "Telegram message",
    "delivered": "Delivered",
    "rang": "Rang you",
    "started": "Started",
}
LINKS = (
    ("telegram", "Telegram"),
    ("calendar", "Calendar"),
    ("youtube", "YouTube"),
    ("ringer", "Phone ring"),
    ("nvidia", "Image maker"),
)

HABITS = (  # what he does unasked, as he calls it when he is told to turn it on or off
    ("brief", "Morning brief"),
    ("checkin", "Evening check-in"),
    ("plan", "Weekly plan for Laree"),
    ("warnings", "Battery and drive warnings"),
    ("video", "Video making"),
    ("dim", "Screens dimmed at night"),
)


def clip(text, n: int = 80) -> str:
    """One line of at most n characters, for a label or a table cell."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "\u2026"


def fmt_uptime(seconds: int) -> str:
    """'up 3h 12m'; days once it is over a day."""
    d, rest = divmod(max(int(seconds), 0) // 60, 1440)
    h, m = divmod(rest, 60)
    return f"up {d}d {h}h" if d else f"up {h}h {m}m" if h else f"up {m}m"


def fmt_age(seconds: int | None) -> str:
    """How long something has waited: '4 min', '2h 5m', '3d 1h'. '-' when nothing waits."""
    if seconds is None:
        return "-"
    d, rest = divmod(max(int(seconds), 0) // 60, 1440)
    h, m = divmod(rest, 60)
    if d:
        return f"{d}d {h}h"
    return f"{h}h {m}m" if h else f"{m} min" if m else "under 1 min"


def local_today() -> date:
    return date.today()


def local_when(iso, today: date | None = None) -> str:
    """An ISO time in the owner's timezone: 'HH:MM' on today, '21 Dec 09:30' on any other day. The raw text
    if it does not parse."""
    try:
        t = datetime.fromisoformat(iso).astimezone()
        return t.strftime("%H:%M" if t.date() == (today or local_today()) else "%d %b %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):  # a bad time must not blank the dashboard
        return clip(iso or "-", 16)


def fmt_posts(posts: dict | None) -> str:
    """One line per crossposting platform the owner switched on; empty text when there are none."""
    return "\n".join(
        f"{name.capitalize()}: " + ", ".join(f"{p.get(k, 0)} {k}" for k in ("posted", "waiting", "failed"))
        for name, p in (posts or {}).items()
    )


def status_of(data: dict | None) -> tuple[str, str]:
    """The ring colour and the words for the header. None means core did not answer."""
    if data is None:
        return GREY, "Ahmad's background service is not reachable"
    if data["core"]["halted"]:  # no cause named: "stop everything" and the hands brake both halt
        return RED, "Halted. Say 'carry on' to resume."
    return GREEN, "Running"


def waiting_words(approvals: dict) -> str:
    n, urgent = approvals["waiting"], approvals["urgent"]
    words = "1 thing needs your okay." if n == 1 else f"{n} things need your okay."
    if urgent:
        words += " Some are urgent." if urgent > 1 else " It is urgent." if n == 1 else " One is urgent."
    return words


def greeting(hour: int) -> str:
    return "Good morning." if 5 <= hour < 12 else "Good afternoon." if 12 <= hour < 18 else "Good evening."


def home_of(data: dict | None, odd: bool = False) -> dict:
    """What Home shows for the dashboard answer `data`: see hud.Home."""
    colour, words = (AMBER, NOT_UNDERSTOOD) if odd else status_of(data)
    home = {"colour": colour, "words": words, "greeting": greeting(datetime.now().hour), "rows": []}
    if data is None:  # nothing known: dashes, not the last figures as if they were live
        names = ("Your okay", "Videos today", "Last 24 hours", "Connections")
        return {**home, "cards": [(name, "-", "", GREY) for name in names]}
    waiting, videos, day = data["approvals"]["waiting"], data["videos"], data["activity"]["day"]
    if not data["core"]["halted"]:
        if waiting:
            home |= {"colour": AMBER, "words": waiting_words(data["approvals"])}
        else:
            home["words"] = "Running. Nothing needs you right now."
    off = [name for key, name in LINKS if not data["links"].get(key)]
    bad = [f"{day[k]} {k}" for k in ("refused", "failed") if day[k]]
    failed = videos["counts"].get("failed", 0)
    home["rows"] = [(reminder_text(r), local_when(r["due"])) for r in data["reminders"][:NEXT]]
    home["cards"] = [
        (
            "Your okay",
            str(waiting),
            "waiting" if waiting else "nothing waiting",
            AMBER if waiting else hud.BRIGHT,
        ),
        (
            "Videos today",
            str(videos["today"]),
            f"{failed} failed in total" if failed else "uploaded",
            hud.BRIGHT,
        ),
        ("Last 24 hours", str(day["total"]), ", ".join(bad) or "all went well", hud.BRIGHT),
        (
            "Connections",
            f"{len(LINKS) - len(off)} of {len(LINKS)}",
            f"Not set up: {', '.join(off)}" if off else "all set up",
            hud.BRIGHT,
        ),
    ]
    return home


def about_of(data: dict | None, odd: bool = False) -> dict:
    """What the Ahmad page shows for the dashboard answer `data`: see hud.Stage.show."""
    colour, words = (AMBER, NOT_UNDERSTOOD) if odd else status_of(data)
    him = (data or {}).get("ahmad") or {}  # a core from before this page sends none
    habits, lessons = him.get("habits", {}), him.get("lessons")

    def state(on: bool | None) -> tuple[str, str]:
        return ("-", GREY) if on is None else ("On", GREEN) if on else ("Off", GREY)

    return {
        "title": "Ahmad is running" if colour == GREEN else words,
        "colour": colour,
        "lines": ['To change one of these, say "turn off the morning brief", for example.'],
        "rows": [
            *((label, *state(habits.get(key))) for key, label in HABITS),
            ("Learnt from laptop jobs", "-" if lessons is None else str(lessons), hud.ACCENT),
        ],
    }


def reminder_text(r: dict) -> str:
    often = r.get("repeat")  # an older core doesn't say
    return clip(r["text"]) + (f" ({often})" if often else "")


def list_for(what: str, data: dict | None) -> list[tuple[str, str, str]]:
    """The rows (left, right, colour) of the owner's "reminders" or "videos"."""
    if data is None:
        return []
    if what == "reminders":
        return [(reminder_text(r), local_when(r["due"]), hud.ACCENT) for r in data["reminders"]]
    tones = {"failed": hud.RED, "uploaded": hud.GREEN}
    return [
        (clip(v["title"]), clip(v["state"]).capitalize(), tones.get(v["state"], hud.ACCENT))
        for v in data["videos"].get("recent", [])[:KEPT]
    ]


class Dashboard:
    """Home (in `parent`) and the Details page (`details`, which the window adds as a tab). Main
    thread only: `fill` takes the dict core sent, or None when core did not answer (odd: core did answer, but
    the window could not draw it). Until the first answer the Details page says it is waiting. The one click
    that does something is a double click on a video, which opens its link."""

    def __init__(self, parent: tk.Frame, on_talk, on_close):
        self.links: dict[str, str] = {}  # video row -> link, opened on a double click
        self.v: dict[str, tk.Label] = {}  # the value labels, by their caption
        self.cell_font = tkfont.Font(root=parent, font=hud.font(9))  # measures a cell; Tk drops it if unheld
        self.details = tk.Frame(parent.master, bg=hud.BG)  # everything else, one key away
        self.home = hud.Home(parent, on_talk)
        self.home.pack(fill="both", expand=True)
        page = hud.Sheet(self.details).body
        head = tk.Frame(page, bg=hud.PANEL)
        head.pack(fill="x", padx=px(6), pady=(px(2), 0))
        self.close_details = self.button(head, "Close", on_close)
        self.close_details.grid(row=0, column=9, sticky="e")
        head.columnconfigure(8, weight=1)
        self.dot = self.label(head, 11, fg=hud.GREY, text=ON)  # the dot and the status share a row
        self.dot.grid(row=0, column=0)
        self.status = self.label(head, 11)
        self.status.grid(row=0, column=1, sticky="w", padx=(px(6), 0))
        self.uptime = self.label(head, 11, fg=hud.MUTED)
        self.uptime.grid(row=0, column=2, sticky="w", padx=(px(GUTTER), 0))
        self.chips = {key: self.label(head, 10, fg=hud.GREY, text=name) for key, name in LINKS}
        for i, chip in enumerate(self.chips.values()):
            chip.grid(row=0, column=3 + i, padx=(px(GUTTER if i == 0 else 14), 0))
        grid = tk.Frame(page, bg=hud.PANEL)
        grid.pack(fill="both", expand=True, padx=px(6))
        grid.columnconfigure(0, weight=1, uniform="cols")
        grid.columnconfigure(1, weight=1, uniform="cols")
        left = tk.Frame(grid, bg=hud.PANEL)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(GUTTER)))
        right = tk.Frame(grid, bg=hud.PANEL)
        right.grid(row=0, column=1, sticky="nsew")
        approvals = hud.Panel(left, "Approvals")
        approvals.pack(fill="x", pady=(px(6), 0))
        self.stats(approvals.body, ("Waiting", "Urgent", "Oldest waiting"), (18, 18, 18))
        videos = hud.Panel(left, "Videos")
        videos.pack(fill="x", pady=(px(14), 0))
        self.v["Uploaded today"] = self.label(videos.body, 16)
        self.v["Uploaded today"].pack(anchor="w")
        facts = tk.Frame(videos.body, bg=hud.PANEL)
        facts.pack(fill="x")
        for i, caption in enumerate(("Privacy", "Counts")):
            self.label(facts, 9, fg=hud.MUTED, text=caption).grid(
                row=i, column=0, sticky="w", padx=(0, px(8))
            )
            self.v[caption] = self.label(facts, 9)
            self.v[caption].grid(row=i, column=1, sticky="w")
        self.posts = self.label(videos.body, 9, fg=hud.MUTED)  # shown only when there are any
        self.videos = self.table(
            videos.body, ("id", "state", "title", "when"), (44, 72, 110, 88), 6, stretch=2
        )
        self.videos.hint = self.hint(self.videos, "No videos yet")
        self.hint(self.videos, "Double-click a video, or press Enter on it, to open it.").pack(
            anchor="w", pady=(px(2), 0)
        )
        self.videos.bind("<Double-1>", lambda e: self.open_link(self.videos.identify_row(e.y)))
        self.videos.bind("<Return>", lambda _e: self.open_link(self.videos.focus()))
        self.videos.bind("<FocusIn>", self.pick_video)  # the arrow keys move only from a chosen row
        activity = hud.Panel(right, "Last 24 hours")
        activity.pack(fill="x", pady=(px(6), 0))
        self.stats(activity.body, ("Total", "Refused", "Failed"), (18, 18, 18))
        self.activity = self.table(
            activity.body, ("time", "who", "kind", "decision"), (88, 60, 100, 98), EVENTS, stretch=3
        )
        self.activity.hint = self.hint(self.activity, "No activity in the last 24 hours")
        reminders = hud.Panel(right, "Reminders")
        reminders.pack(fill="x", pady=(px(14), 0))
        self.reminders = self.label(reminders.body, 10)
        self.reminders.pack(fill="x")
        for event in ("<Configure>", "<Map>"):  # the size can be set before the page is ever shown
            self.reminders.bind(
                event, lambda _e: self.reminders.configure(wraplength=self.reminders.winfo_width())
            )
        self.loading()

    @staticmethod
    def button(parent, text: str, command) -> tk.Button:
        """A small quiet control: flat, with an edge only while it has the keyboard focus."""
        b = tk.Button(
            parent, text=text, command=command, font=hud.font(10), relief="flat", bd=0, padx=px(8),
            pady=px(2), bg=hud.PANEL, fg=hud.TEXT, activebackground=hud.SELECT, activeforeground=hud.BRIGHT,
            highlightthickness=1, highlightbackground=hud.PANEL, highlightcolor=hud.ACCENT,
        )  # fmt: skip
        b.bind("<Return>", lambda _e: b.invoke())
        return b

    @staticmethod
    def label(parent, size, bold=False, **kw) -> tk.Label:
        """A label on its parent's colour; it reads left to right and keeps to the left."""
        kw = {"fg": hud.TEXT, "justify": "left", "anchor": "w", "bd": 0, **kw}
        return tk.Label(parent, bg=parent.cget("bg"), font=hud.font(size, bold), **kw)

    def stats(self, box, captions, sizes) -> None:
        """Light numerals in one line, each followed by a muted word."""
        row = tk.Frame(box, bg=hud.PANEL)
        row.pack(fill="x")
        for caption, size in zip(captions, sizes, strict=True):
            self.v[caption] = self.label(row, size)
            self.v[caption].pack(side="left", padx=(0, px(5)))
            word = "entries" if caption == "Total" else caption.lower()
            self.label(row, 9, fg=hud.MUTED, text=word).pack(side="left", padx=(0, px(16)))

    def table(self, box, columns, widths, height, stretch) -> ttk.Treeview:
        tree = ttk.Treeview(
            box, columns=columns, show="headings", height=height, style="HUD.Treeview", selectmode="browse"
        )
        for i, (name, width) in enumerate(zip(columns, widths, strict=True)):
            tree.heading(name, text="ID" if name == "id" else name.capitalize(), anchor="w")
            tree.column(name, width=px(width), anchor="w", stretch=i == stretch)
        tree.tag_configure("warn", foreground=hud.AMBER)
        tree.tag_configure("bad", foreground=hud.RED)
        tree.pack(fill="x", pady=(px(PAD), 0))
        tree.most = height
        tree.full = {}  # row -> its whole cells: the table shows them cut to fit
        tree.fit_id = None  # the idle fit still waiting to run, if any
        # the columns get their final widths only when the table is laid out, or when a separator is dragged
        # (which sends no <Configure>, so the end of the drag counts)
        tree.bind("<Configure>", lambda _e: self.fit_soon(tree))
        tree.bind("<ButtonRelease-1>", lambda _e: self.fit_soon(tree), add="+")
        tree.bind("<Destroy>", lambda _e: self.fit_cancel(tree), add="+")  # an idle call must not outlive it
        return tree

    def fit_soon(self, tree) -> None:
        """Cut the cells when Tk is idle. A burst of resizes or drags waits for one fit, not one each."""
        self.fit_cancel(tree)
        tree.fit_id = tree.after_idle(self.fit_rows, tree)

    @staticmethod
    def fit_cancel(tree) -> None:
        if tree.fit_id:
            tree.after_cancel(tree.fit_id)
            tree.fit_id = None

    @staticmethod
    def hint(tree, text, bg=hud.PANEL) -> tk.Label:
        """A dim line over the empty rows of a table, for when there is nothing to list."""
        return tk.Label(tree.master, text=text, bg=bg, fg=hud.MUTED, font=hud.font(9))

    def add_row(self, tree, values, tone="") -> str:
        """One table row, in amber or red for a refused or failed one."""
        row = tree.insert("", "end", values=values, tags=(tone,) if tone else ())
        tree.full[row] = tuple(values)
        return row

    def fit_rows(self, tree) -> None:
        """Show every cell cut to its column, ending in an ellipsis where text does not fit."""
        if not tree.winfo_exists():  # an idle call can arrive after the window was closed
            return
        widths = [tree.column(c, "width") - px(12) for c in tree["columns"]]  # a cell keeps a little padding
        for row in tree.get_children():
            tree.item(
                row,
                values=[
                    hud.fit(str(v), w, self.cell_font) for v, w in zip(tree.full[row], widths, strict=True)
                ],
            )

    def pick_video(self, _event=None) -> None:
        if not self.videos.focus() and (rows := self.videos.get_children()):
            self.videos.focus(rows[0])
            self.videos.selection_set(rows[0])

    def open_link(self, row: str) -> None:
        link = self.links.get(row, "")
        if link.startswith("https://"):  # core builds these, but only ever open a secure web address
            webbrowser.open(link)

    def show(self, caption: str, text: str, colour: str = hud.TEXT) -> None:
        self.v[caption].configure(text=text, fg=colour)

    def count(self, caption: str, n: int, colour: str = hud.TEXT) -> None:
        self.show(caption, str(n), colour if n else hud.MUTED)  # a zero stays quiet

    def loading(self) -> None:
        """Before core has answered even once: blanks, and a dim wait instead of a verdict."""
        self.fill(None)
        self.status.configure(text=WAITING, fg=hud.MUTED)
        self.home.draw(words=WAITING, colour=GREY)

    def fill(self, data: dict | None, odd: bool = False) -> None:
        colour, words = (AMBER, NOT_UNDERSTOOD) if odd else status_of(data)
        self.dot.configure(fg=colour)
        self.status.configure(text=words, fg=colour)
        self.home.draw(**home_of(data, odd))
        links = data["links"] if data else {}
        for key, name in LINKS:
            on = bool(links.get(key))
            self.chips[key].configure(text=f"{ON if on else OFF} {name}", fg=hud.GREEN if on else hud.GREY)
        self.links.clear()
        chosen = self.videos.full.get(self.videos.focus(), [None])[0]  # its rows are made anew below
        for tree in (self.videos, self.activity):
            tree.delete(*tree.get_children())
            tree.full.clear()
            tree.hint.place_forget()
            tree.configure(height=1)
        if data is None:  # nothing known: show blanks, not the last numbers as if they were live
            self.uptime.configure(text="")
            self.reminders.configure(text="-", fg=hud.GREY)
            self.posts.pack_forget()
            for caption in self.v:
                self.show(caption, "-", hud.GREY)
            return
        self.uptime.configure(text=fmt_uptime(data["core"]["uptime_s"]))
        ap, vd, act = data["approvals"], data["videos"], data["activity"]
        self.count("Waiting", ap["waiting"])
        self.count("Urgent", ap["urgent"], hud.AMBER)
        self.show("Oldest waiting", fmt_age(ap["oldest_s"]), hud.TEXT if ap["waiting"] else hud.MUTED)
        self.reminders.configure(
            text="\n".join(f"{local_when(r['due'])}  {reminder_text(r)}" for r in data["reminders"])
            or "Nothing scheduled",
            fg=hud.TEXT,
        )
        if vd["configured"]:
            self.show("Privacy", clip(vd["privacy"]), hud.TEXT)
        else:
            self.show("Privacy", "YouTube not set up", hud.GREY)
        self.show("Uploaded today", f"{vd['today']} today", hud.TEXT)
        self.show("Counts", ", ".join(f"{k} {n}" for k, n in vd["counts"].items()), hud.TEXT)
        if posts := fmt_posts(vd.get("posts")):  # an older core sends none
            self.posts.configure(text=posts)
            self.posts.pack(anchor="w", before=self.videos)
        else:
            self.posts.pack_forget()
        for v in vd.get("recent", []):
            row = self.add_row(
                self.videos,
                (v["id"], clip(v["state"]), clip(v["title"]), local_when(v["at"])),
                "bad" if v["state"] == "failed" else "",
            )
            self.links[row] = v.get("link", "")
            if v["id"] == chosen:
                self.videos.focus(row)
                self.videos.selection_set(row)
        if str(self.videos.tk.call("focus")) == str(self.videos):  # the keyboard is here: Enter needs a row
            self.pick_video()
        day = act["day"]
        self.count("Total", day["total"])
        self.count("Refused", day["refused"], hud.AMBER)
        self.count("Failed", day["failed"], hud.RED)
        for a in act.get("recent", [])[:EVENTS]:
            decision = str(a["decision"])  # core's own words: "refused..." or "...failed"
            tone = "warn" if decision.startswith("refused") else "bad" if decision.endswith("failed") else ""
            values = [WORDS.get(str(a[k]), clip(a[k])) for k in ("actor", "kind", "decision")]
            values.insert(0, local_when(a["ts"]))
            self.add_row(self.activity, values, tone)
        for tree in (self.videos, self.activity):
            self.fit_rows(tree)
            tree.configure(height=max(len(tree.get_children()), 1))  # an empty list stays small
            if not tree.get_children():
                tree.hint.place(in_=tree, x=px(10), y=px(22))


class Chat:
    """The Tk widgets live on the main thread; the pipe client lives on its own asyncio loop in a second
    thread. They meet in `inbox` (loop to window) and `run_coroutine_threadsafe` (window to loop)."""

    def __init__(self, root: tk.Tk, core: CoreClient | None = None):
        self.root, self.core = root, core or CoreClient()
        # (kind, text), or ("dash", the dashboard dict, or None when core did not answer)
        self.inbox: queue.Queue[tuple[str, str | dict | None]] = queue.Queue()
        # core can ask the window to show a part of itself ("show the dashboard"): ("show", what)
        self.core.on_show = lambda what: self.inbox.put(("show", what))
        root.title(TITLE)
        hud.setup(root)  # once, before any widget is built: the fonts and the ttk styles come from it
        root.configure(bg=hud.BG)
        self.tabs = ttk.Notebook(root, style="Bare.TNotebook", takefocus=False)  # the menu takes it
        self.dash_tab, self.chat_tab = (tk.Frame(self.tabs, bg=hud.BG) for _ in range(2))
        self.tabs.add(self.dash_tab, text="Home")
        self.tabs.add(self.chat_tab, text="Chat")
        self.tabs.pack(fill="both", expand=True)
        self.menu = hud.Menu(self.tabs, "Ahmad", self.pick)
        self.full = False
        self.tabs.enable_traversal()  # Ctrl+Tab and Ctrl+Shift+Tab from anywhere
        self.build_chat(self.chat_tab)
        self.dash = Dashboard(
            self.dash_tab,
            lambda: self.tabs.select(self.chat_tab),
            lambda: self.close_tab(self.dash.details),
        )
        self.build_pages()
        self.history = [str(self.dash_tab)]  # the tabs in the order they were last selected
        root.bind("<F2>", lambda _e: self.open_details(), add="+")
        root.bind("<F11>", lambda _e: self.full_screen(not self.full), add="+")
        root.bind("<Escape>", lambda _e: self.back(), add="+")
        root.bind("<Control-w>", self.close_current, add="+")
        self.fit_to_screen()
        self.dash_tab.focus_set()
        self.lay_menu()
        self.waiting, self.stopped_by = 0, None  # what was last told, so only something new opens a tab
        self.last: dict | None = None  # the last dashboard answer that could be drawn
        self.videos_seen: dict | None = None  # video id -> state; None until core has first sent them
        self.reached = False  # core is not asked before the first try to connect has ended
        self.seen, self.looked = 0.0, time.monotonic()
        self.listed_at = 0.0  # when the list on show was asked for
        self.dash_asked, self.closed = False, False  # one dashboard request at a time
        self.dash_again = False  # a "show the dashboard" arrived while a request was out: ask once more
        self.traced = False  # a dashboard traceback is printed once per run, not on every refresh
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.watcher = asyncio.run_coroutine_threadsafe(self.watch(), self.loop)
        self.tabs.bind("<<NotebookTabChanged>>", self.on_tab)
        self.pill = Pill(root, self.on_pill)
        self.topmost_id = None  # the timer that lets go of "on top" after a summon
        self.pump_id = root.after(100, self.pump)
        self.tick_id = root.after(round(DASH_EVERY * 1000), self.dash_tick)

    def build_chat(self, tab: tk.Frame) -> None:
        """The transcript in a panel and, under it, the entry, which has an accent edge while it has focus."""
        page = hud.Sheet(tab).body
        card = hud.Panel(page)
        card.configure(highlightthickness=0)
        card.pack(fill="both", expand=True)
        self.answer: object = None  # the one in the last line of the transcript, if it can go on
        self.log = tk.Text(
            card.body,
            state="disabled",
            wrap="word",
            width=60,
            height=10,
            bg=hud.PANEL,
            fg=hud.TEXT,
            relief="flat",
            bd=0,
            takefocus=True,  # Tab reaches it, so keys can scroll it; a disabled Text is skipped otherwise
            highlightthickness=1,  # the same accent edge as a table with the focus, and no edge without it
            highlightbackground=hud.PANEL,
            highlightcolor=hud.ACCENT,
            padx=px(16),
            pady=px(10),
            font=hud.font(11),
            spacing1=px(4),
            spacing2=px(2),
            spacing3=px(8),
            selectbackground=hud.SELECT,
            selectforeground=hud.BRIGHT,
        )
        self.log.bind("<Shift-Tab>", self.leave_log_backwards)
        self.log.tag_configure("who", font=hud.font(10, True))
        self.log.tag_configure("you", foreground=hud.ACCENT)
        self.log.tag_configure("ahmad", foreground=hud.BRIGHT)
        self.log.tag_configure("note", foreground=hud.MUTED, font=hud.font(9))
        scroll = ttk.Scrollbar(
            card.body, orient="vertical", command=self.log.yview, style="HUD.Vertical.TScrollbar"
        )

        def scrolled(first, last):  # the bar is there only when there is something to scroll
            scroll.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                scroll.pack_forget()
            else:
                scroll.pack(side="right", fill="y", before=self.log)

        self.log.configure(yscrollcommand=scrolled)
        self.log.pack(side="left", fill="both", expand=True)
        bar = tk.Frame(page, bg=hud.PANEL)
        bar.pack(fill="x", padx=px(GUTTER), pady=(px(4), px(12)))
        # Tab goes in stacking order: lowering the bar puts the entry before the transcript, as on screen
        bar.lower(card)
        self.entry = tk.Entry(
            bar,
            bg=hud.PANEL,
            fg=hud.TEXT,
            insertbackground=hud.ACCENT,
            selectbackground=hud.SELECT,
            selectforeground=hud.BRIGHT,
            relief="flat",
            bd=px(8),  # room between the edge and the text
            highlightthickness=1,
            highlightbackground=hud.BORDER,
            highlightcolor=hud.ACCENT,
            font=hud.font(12),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=px(3))
        self.entry.bind("<Return>", self.on_enter)
        self.entry.focus_set()

    def build_pages(self) -> None:
        """The pages of the tabs that come and go. Each is made once, then added and forgotten."""
        self.listing, self.message, self.video = (hud.Stage(self.tabs) for _ in range(3))
        self.okay, self.stopped, self.about = (hud.Stage(self.tabs, whole=False) for _ in range(3))
        self.titles = {
            str(self.dash_tab): "Home",
            str(self.chat_tab): "Chat",
            str(self.listing): "List",
            str(self.okay): "Your okay",
            str(self.message): "Message",
            str(self.video): "Video",
            str(self.stopped): "Stopped",
            str(self.about): "Ahmad",
            str(self.dash.details): "Details",
        }
        self.whole = {str(p) for p in (self.listing, self.message, self.video)}  # these hide the menu
        self.close_buttons = {str(self.dash.details): self.dash.close_details}
        for page in (self.listing, self.okay, self.message, self.video, self.stopped, self.about):
            button = Dashboard.button(page, "Close", lambda p=page: self.close_tab(p))
            button.place(relx=1, x=-px(28), y=px(24), anchor="ne")
            self.close_buttons[str(page)] = button
        self.okay.show(lines=["Ask me what's waiting."])
        self.about.show(**{**about_of(None), "title": WAITING})
        self.messages: list[str] = []  # newest first
        self.films: list[tuple[str, str, bool]] = []  # (title, link or "", failed), newest first
        self.film_box = tk.Frame(self.video, bg=hud.PANEL)  # a button for each one that can be opened
        self.film_box.place(relx=0.5, rely=0.95, anchor="s")

    def is_open(self, page) -> bool:
        return str(page) in self.tabs.tabs()

    def typing(self) -> bool:
        """The owner is in the chat entry, with a draft or about to answer: no tab may take the screen."""
        here = self.tabs.select() == str(self.chat_tab) and self.root.focus_lastfor() == self.entry
        return here and (bool(self.entry.get()) or self.focused())

    def open_tab(self, page) -> None:
        """Something new: add the tab and select it; while the owner types, only mark it."""
        title, busy = self.titles[str(page)], self.typing() and self.tabs.select() != str(page)
        self.tabs.add(page, text=f"{ON} {title}" if busy else title)
        if not busy:
            self.tabs.select(page)
        self.lay_menu()

    def close_tab(self, page) -> None:
        """Forget a tab that is not permanent. From the selected one, go back to the one before it."""
        name = str(page)
        if not self.is_open(name) or name in (str(self.dash_tab), str(self.chat_tab)):
            return
        if self.tabs.select() == name:
            back = [t for t in self.history if t != name and self.is_open(t)]
            self.tabs.select(back[-1] if back else self.dash_tab)
        self.tabs.forget(name)
        if name == str(self.message):
            self.messages.clear()
        elif name == str(self.video):
            self.films.clear()
        self.lay_menu()

    def close_current(self, _event=None) -> None:
        self.close_tab(self.tabs.select())

    def open_details(self) -> None:
        self.open_asked(self.dash.details)

    def open_asked(self, page) -> None:
        self.open_tab(page)
        self.tabs.select(page)  # the owner asked, typing or not

    def full_screen(self, on: bool) -> None:
        self.full = on
        self.root.attributes("-fullscreen", on)
        self.lay_menu()

    def lay_menu(self) -> None:
        """The menu as things are: the pages, those that have come up by themselves under them, and full
        screen at the foot. A page that fills the window has none."""
        here = self.tabs.select()
        if here in self.whole:
            self.menu.place_forget()
        else:
            edge = hud.EDGE
            self.menu.place(x=edge, y=edge, relheight=1, height=-2 * edge)
            tk.Misc.lift(self.menu)  # a page added later lies over it (Canvas.lift is about its items)
        fixed = (str(self.dash_tab), str(self.chat_tab), str(self.dash.details), str(self.about))
        items = [
            (fixed[0], self.tabs.tab(fixed[0], "text")),
            (fixed[1], self.tabs.tab(fixed[1], "text")),
            (fixed[3], "Ahmad"),
            ("reminders", "Reminders"),
            ("videos", "Videos"),
            (fixed[2], "Details"),
            *((t, self.tabs.tab(t, "text")) for t in self.tabs.tabs() if t not in fixed),
        ]
        self.menu.show(items, ("full", "Exit full screen" if self.full else "Full screen"), here)

    def pick(self, key: str) -> None:
        """An item of the menu."""
        if key == "full":
            self.full_screen(not self.full)
        elif key == str(self.dash.details):
            self.open_details()
        elif key == str(self.about):
            self.open_asked(self.about)
        elif key in ("reminders", "videos"):
            self.show_page(key)
        else:
            self.tabs.select(key)

    def back(self) -> None:
        """Escape: close the page in front if it can be closed, otherwise leave full screen."""
        if self.tabs.select() in (str(self.dash_tab), str(self.chat_tab)):
            self.full_screen(False)
        else:
            self.close_current()

    def add_message(self, text: str) -> None:
        self.messages[:] = [text, *self.messages][:KEPT]
        self.message.show(title=self.messages[0], lines=self.messages[1:])
        self.seen = 0.0
        self.open_tab(self.message)

    def add_films(self, videos: list) -> None:
        new = []
        for v in videos:
            link = str(v.get("link", ""))
            new.append(
                (clip(v["title"]), link if link.startswith("https://") else "", v["state"] == "failed")
            )
        self.films[:] = [*new, *self.films][:KEPT]
        self.video.show(
            title="Your video didn't work" if self.films[0][2] else "Your video is up",
            rows=[
                (t, "Failed" if bad else "Uploaded", hud.RED if bad else hud.GREEN)
                for t, _, bad in self.films
            ],
        )
        for old in self.film_box.winfo_children():
            old.destroy()
        for title, link, _failed in self.films:
            if link:
                button = Dashboard.button(
                    self.film_box, f"Open {clip(title, 24)}", lambda u=link: webbrowser.open(u)
                )
                button.configure(fg=hud.ACCENT, highlightbackground=hud.BORDER)
                button.pack(side="left", padx=px(6))
        self.seen = 0.0
        self.open_tab(self.video)

    def notify(self, data: dict | None, odd: bool = False) -> None:
        """Open, update and close the tabs that follow the dashboard answer. Only something new opens one."""
        if data is None or odd:  # nothing known about approvals: close, but remember what was told
            if self.is_open(self.okay):  # closed by us, not by the owner: the same count opens it again
                self.close_tab(self.okay)
                self.waiting = 0
        else:
            waiting = data["approvals"]["waiting"]
            if waiting:
                self.okay.show(title=waiting_words(data["approvals"]))
                if waiting > self.waiting:
                    self.open_tab(self.okay)
            else:
                self.close_tab(self.okay)
            self.waiting = waiting
            recent = data["videos"].get("recent", [])
            if self.videos_seen is not None:
                done = [v for v in recent if v["state"] in ("uploaded", "failed")]
                if fresh := [v for v in done if self.videos_seen.get(v["id"]) != v["state"]]:
                    self.add_films(fresh)
            self.videos_seen = {**(self.videos_seen or {}), **{v["id"]: v["state"] for v in recent}}
        colour, words = (AMBER, NOT_UNDERSTOOD) if odd else status_of(data)
        stopped = None if colour == GREEN else words
        if stopped is None:
            self.close_tab(self.stopped)
        else:  # last, so that it ends up in front of anything else the same answer opened
            self.stopped.show(title=words, colour=colour)
            if stopped != self.stopped_by:
                self.open_tab(self.stopped)
        self.stopped_by = stopped

    def focused(self) -> bool:
        # Tk can still name a widget as focused when its window has gone to the tray
        return bool(self.root.winfo_viewable()) and self.root.focus_get() is not None

    def age_tabs(self) -> None:
        """A message or video closes once it has been in front, in the focused window, for SEEN_FOR. A list
        closes that long after it was asked for, seen or not: its rows are not kept up to date."""
        now = time.monotonic()
        step, self.looked = min(now - self.looked, 1), now  # a laptop waking up is not time spent looking
        if now - self.listed_at >= SEEN_FOR:
            self.close_tab(self.listing)
        current = self.tabs.select()
        if current in (str(self.message), str(self.video)) and self.focused():
            self.seen += step
            if self.seen >= SEEN_FOR:
                self.close_tab(current)

    def on_pill(self, name: str) -> None:
        """The owner clicked the pill: open the window on what it showed."""
        if name == "alert":
            self.open_asked(self.message)
        self.summon()
        self.root.focus_force()

    def fit_to_screen(self) -> None:
        """A default size that fits the screen, and a minimum that keeps every panel whole."""
        w = min(px(1180), self.root.winfo_screenwidth() - px(40))
        h = min(px(760), self.root.winfo_screenheight() - px(90))
        self.root.geometry(f"{w}x{h}")
        # measure with the Details page in, its growing parts at their fullest
        self.tabs.add(self.dash.details, text="Details")
        self.dash.reminders.configure(text="\n".join(["00:00  " + "word " * 15] * 5))
        self.dash.posts.configure(text="\n" * (PLATFORMS - 1))
        self.dash.posts.pack(anchor="w", before=self.dash.videos)
        for tree in (self.dash.videos, self.dash.activity):
            tree.configure(height=tree.most)
        self.root.update_idletasks()
        self.root.minsize(min(self.root.winfo_reqwidth(), w), min(self.root.winfo_reqheight(), h))
        self.tabs.forget(self.dash.details)
        self.dash.loading()

    def close(self) -> None:
        self.closed = True  # stops the timers; the ones already waiting are cancelled too
        for pending in (self.pump_id, self.tick_id, self.topmost_id):
            if pending:
                self.root.after_cancel(pending)
        self.dash.home.stop()
        self.watcher.cancel()
        asyncio.run_coroutine_threadsafe(self.core.close(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)

    def on_enter(self, _event=None) -> None:
        text = self.entry.get().strip()
        if len(text) > MAX_TEXT:
            self.show("note", f"That is {len(text)} characters; the limit is {MAX_TEXT}. Shorten it.")
            return  # the draft stays in the entry
        if text:
            self.entry.delete(0, "end")
            self.show("you", text)
            asyncio.run_coroutine_threadsafe(self.ask(text), self.loop)

    def show(self, who: str, text: str, answer: object = None) -> None:
        self.log.configure(state="normal")
        if answer and self.answer is answer:  # it goes on in the same paragraph
            self.log.delete("end-2c")
            self.log.insert("end", f" {text}\n", (who,))
        else:
            self.log.insert("end", f"{who}: ", ("who", who))
            self.log.insert("end", f"{text}\n", (who,))
        self.answer = answer
        self.log.configure(state="disabled")
        self.log.see("end")

    def pump(self) -> None:
        """Move what the loop thread queued into the window. An alert also rings, on the pill
        when the window is not in front."""
        while True:
            try:
                kind, text = self.inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "ready":  # the first try to connect has ended, well or not
                self.reached = True
                self.refresh_dash()
                continue
            if kind == "dash":
                self.show_dash(text)
                continue
            if kind == "tray":  # its icon was used
                if text == "quit":
                    self.close()
                    self.root.destroy()
                    return
                self.summon()
                continue
            if kind == "show":  # core asked for a part of the window
                self.show_page(text)
                continue
            if kind == "back":  # core runs again: what the alert said is over
                self.take_back(STOPPED)
                continue
            answer, text = text if isinstance(text, tuple) else (None, text)
            self.show("ahmad" if kind in ("say", "alert") else "note", text, answer)
            if kind == "alert":
                self.add_message(text)
                if not self.focused():
                    self.pill.alerts.append(text)
                self.root.bell()
        self.age_tabs()
        # nothing is counted down that cannot come: he is stopped, or not reachable
        self.pill.update(None if self.stopped_by else self.last, self.focused())
        if not self.closed:
            self.pump_id = self.root.after(100, self.pump)

    def take_back(self, text: str) -> None:
        self.pill.alerts[:] = [a for a in self.pill.alerts if a != text]
        if text in self.messages:
            self.messages[:] = [m for m in self.messages if m != text]
            if self.messages:
                self.message.show(title=self.messages[0], lines=self.messages[1:])
            else:
                self.close_tab(self.message)

    def on_tab(self, _event=None) -> None:
        """Remember the order, drop the mark, and give the focus to something on the page that is showing."""
        name = self.tabs.select()
        self.history = [t for t in self.history if t != name] + [name]
        self.tabs.tab(name, text=self.titles[name])
        self.seen = 0.0
        self.lay_menu()
        if name == str(self.chat_tab):
            self.entry.focus_set()
        elif name == str(self.dash_tab):
            self.dash_tab.focus_set()
            self.refresh_dash()
        else:
            self.close_buttons[name].focus_set()

    def leave_log_backwards(self, _event) -> str:
        """Shift+Tab out of the transcript. Tk's Text class binds it to a bare `break` (so that Tab inserts no
        tab), which would keep the focus here; this moves it to the previous widget, the entry. Not by
        tk_focusPrev: Tcl loads that from a file at first use, and if that fails once, it never retries."""
        self.entry.focus_set()
        return "break"

    def dash_tick(self) -> None:
        if self.closed:
            return
        self.refresh_dash()
        self.tick_id = self.root.after(round(DASH_EVERY * 1000), self.dash_tick)

    def show_page(self, what: str) -> None:
        """The owner asked for a part of the window (intents.PAGES). One it does not know is ignored."""
        if what == "dashboard":
            self.open_dash()
            return
        if what == "chat":
            self.tabs.select(self.chat_tab)
        elif what == "details":
            self.open_details()
        elif what == "ahmad":
            self.open_asked(self.about)
        elif what in ("reminders", "videos"):
            rows = list_for(what, self.last)
            none = "Nothing to show yet."
            if self.last is None:  # not known, which is not the same as none
                none = status_of(None)[1] if self.reached else WAITING
            self.listing.show(title=f"Your {what}", lines=[] if rows else [none], rows=rows)
            self.listed_at = time.monotonic()
            self.open_asked(self.listing)
        else:
            return
        self.summon()

    def open_dash(self) -> None:
        """The owner said "show the dashboard": select Home, refresh it, raise the window quietly."""
        self.tabs.select(self.dash_tab)
        self.dash_again = self.dash_asked  # the request already out may predate this: ask again when it lands
        self.refresh_dash()
        self.summon()

    def refresh_dash(self) -> None:
        if self.reached and not self.dash_asked:
            self.dash_asked = True
            asyncio.run_coroutine_threadsafe(self.fetch_dash(), self.loop)

    def show_dash(self, data: dict | None) -> None:
        self.dash_asked = False
        try:
            self.dash.fill(data)
            self.about.show(**about_of(data))
            self.notify(data)
            self.last = data
        except Exception:  # anything else would end the pump, and the chat with it
            if not self.traced:  # window.log never rotates and this would repeat every few seconds
                self.traced = True
                traceback.print_exc()
            self.dash.fill(None, odd=True)
            self.about.show(**about_of(None, odd=True))
            self.notify(None, odd=True)
        if self.dash_again and not self.closed:
            self.dash_again = False
            self.refresh_dash()

    def summon(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)  # raised above other windows, then released
        if self.topmost_id:
            self.root.after_cancel(self.topmost_id)
        self.topmost_id = self.root.after(2000, lambda: self.root.attributes("-topmost", False))

    async def ask(self, text: str) -> None:
        if not self.core.connected:
            self.inbox.put(("note", "I couldn't reach Ahmad's background service. Is it running?"))
            return
        try:
            answer = object()  # it comes a sentence at a time, and another one can come in between
            async for line in self.core.ask(text):
                self.inbox.put(("say", (answer, line)))
        except OSError:
            self.inbox.put(("note", "I couldn't reach Ahmad's background service. Is it running?"))

    async def fetch_dash(self) -> None:
        data = None  # stays None if core does not answer, which the dashboard shows as not reachable
        try:
            data = await self.core.dash()
        finally:
            self.inbox.put(("dash", data))

    async def watch(self) -> None:
        """Stay subscribed to reminders for as long as the window lives, reconnecting if core restarts."""
        said = False  # one "not running" note per outage, not one every RETRY seconds
        first = True
        away, told = 0.0, False  # seconds awake without core, and whether the owner was told
        while True:
            try:
                await self.core.connect(alerts=True)
                if told:
                    self.inbox.put(("back", ""))
                said, away, told = False, 0.0, False
                self.inbox.put(("note", "Connected to Ahmad."))
                if first:
                    first = False
                    self.inbox.put(("ready", ""))
                while self.core.connected:
                    try:
                        self.inbox.put(("alert", await asyncio.wait_for(self.core.alerts.get(), 1)))
                    except TimeoutError:
                        pass
                self.inbox.put(("note", "Lost the connection to Ahmad's background service."))
                said = True
            except OSError:  # core is not up yet, or the pipe was not made by its account
                if not said:
                    self.inbox.put(
                        ("note", "Ahmad's background service is not reachable yet. I will keep trying.")
                    )
                    said = True
            if first:
                first = False
                self.inbox.put(("ready", ""))
            if not told and away >= DOWN_FOR:
                told = True
                self.inbox.put(("alert", STOPPED))
            since = win32.awake()
            await asyncio.sleep(RETRY)
            away += min(win32.awake() - since, RETRY)  # a light sleep may count as awake: at most the wait


def main() -> None:
    if sys.stderr is None:  # started at sign-in with no console
        from ahmad.voice.cli import APP_DIR

        log_to(APP_DIR / "window.log")
    if tray.wake():  # he is running already, perhaps out of sight: that window opens instead of a second one
        return
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW(None, False, "Ahmad.Window")  # Windows lets go of it when this program ends
    if ctypes.get_last_error() == 183:  # it exists: another start, a moment ago, has no tray icon to wake yet
        return
    # its own name for the taskbar, which would otherwise take it for Python and show Python's icon
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Ahmad.Window")
    hud.sharp()
    root = tk.Tk()
    root.iconbitmap(default=str(hud.ICON))
    chat = Chat(root)
    chat.full_screen(True)
    icon = tray.Tray("Ahmad", lambda what: chat.inbox.put(("tray", what)))
    # closing hides him in the tray (owner, 2026-12-24); with no icon there, he must stay on the taskbar
    root.protocol("WM_DELETE_WINDOW", lambda: root.withdraw() if icon.shown else root.iconify())
    root.mainloop()
    icon.stop()


if __name__ == "__main__":
    main()
