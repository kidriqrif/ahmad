"""`ahmad-window`: the owner's chat window. Type to Ahmad, read the answers, and see reminders arrive.
A second tab, Dashboard, shows core's live status, read-only. It runs as the owner and talks to core only
through the pipe, like the voice frontend. Both tabs wear the plain dark look from ahmad/hud.py.
See spec/SPEC-window.md."""

from __future__ import annotations

import asyncio
import queue
import sys
import threading
import tkinter as tk
import traceback
import webbrowser
from datetime import date, datetime
from tkinter import font as tkfont
from tkinter import ttk

from ahmad import hud
from ahmad.core.logfile import log_to
from ahmad.hud import AMBER, GREEN, GREY, RED  # status colours (grey: not reachable, or not set up)
from ahmad.voice.client import CoreClient

RETRY = 5  # seconds between tries to reach core, which may start after the window does
MAX_TEXT = 2000  # core cuts a line off here (server.py), so a longer one is refused instead of half-sent
TITLE = "AHMAD"
DASH_EVERY = 5  # seconds between dashboard refreshes, while the Dashboard tab is showing
NOT_UNDERSTOOD = "Dashboard data not understood"  # core answered, but the window cannot draw it (amber)
WAITING = "Waiting for Ahmad..."  # shown until core has answered the dashboard for the first time
ON, OFF = "\u25cf", "\u25cb"  # a filled dot for a service that is set up, an empty one for one that is not
PAD = 10
LINKS = (
    ("telegram", "Telegram"),
    ("calendar", "Calendar"),
    ("youtube", "YouTube"),
    ("ringer", "Phone ring"),
    ("nvidia", "Image maker"),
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


class Dashboard:
    """The read-only status tab. Main thread only: `fill` takes the dict core sent, or None when core did not
    answer (odd: core did answer, but the window could not draw it). Until the first answer it says it is
    waiting. It has no buttons; the one click is a double click on a video that opens its link."""

    def __init__(self, parent: tk.Frame):
        parent.configure(bg=hud.BG)
        self.links: dict[str, str] = {}  # video row -> link, opened on a double click
        self.v: dict[str, tk.Label] = {}  # the value labels, by their caption
        self.cell_font = tkfont.Font(root=parent, font=hud.font(9))  # measures a cell; Tk drops it if unheld
        head = hud.Panel(parent)
        head.pack(fill="x", padx=PAD, pady=(PAD, 0))
        words = tk.Frame(head.body, bg=hud.PANEL)  # the dot and the status share row 0, so they line up
        words.pack(side="left")
        self.dot = self.label(words, 20, fg=hud.GREY, text=ON)
        self.dot.grid(row=0, column=0)
        self.status = self.label(words, 16, bold=True, wraplength=560)  # wide enough for the longest status
        self.status.grid(row=0, column=1, sticky="w", padx=PAD)
        self.uptime = self.label(words, 10, fg=hud.MUTED)
        self.uptime.grid(row=1, column=1, sticky="w", padx=PAD)
        self.chips = {key: self.label(head.body, 9, fg=hud.GREY, text=name) for key, name in LINKS}
        for chip in reversed(self.chips.values()):  # packed from the right, so the first service is leftmost
            chip.pack(side="right", padx=6)
        self.label(head.body, 8, fg=hud.MUTED, text="SET UP").pack(side="right", padx=(PAD, 4))
        grid = tk.Frame(parent, bg=hud.BG)
        grid.pack(fill="both", expand=True, padx=PAD, pady=PAD)
        for col, weight in enumerate((5, 7, 8)):
            grid.columnconfigure(col, weight=weight, uniform="cards")
        grid.rowconfigure(0, weight=1)
        left = tk.Frame(grid, bg=hud.BG)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        approvals = hud.Panel(left, "Approvals")
        approvals.pack(fill="x")
        self.stats(approvals.body, ("Waiting", "Urgent", "Oldest waiting"), (28, 28, 15))
        reminders = hud.Panel(left, "Reminders")
        reminders.pack(fill="both", expand=True, pady=(8, 0))
        self.reminders = self.label(reminders.body, 9, wraplength=240)
        self.reminders.pack(anchor="nw")
        videos = hud.Panel(grid, "Videos")
        videos.grid(row=0, column=1, sticky="nsew", padx=4)
        self.v["Uploaded today"] = self.label(videos.body, 16, bold=True, fg=hud.CYAN)
        self.v["Uploaded today"].pack(anchor="w", pady=(0, PAD))
        for caption in ("Privacy", "Counts"):
            tk.Label(videos.body, text=caption.upper(), bg=hud.PANEL, fg=hud.MUTED, font=hud.font(8)).pack(
                anchor="w"
            )
            self.v[caption] = self.label(videos.body, 10, wraplength=380)
            self.v[caption].pack(anchor="w", pady=(0, 6))
        self.posts = self.label(videos.body, 9)  # shown only when there are any, above the table
        self.videos = self.table(
            videos.body, ("id", "state", "title", "when"), (30, 72, 160, 100), 6, stretch=2
        )
        self.videos.hint = self.hint(self.videos, "No videos yet")
        self.hint(self.videos, "Double-click a video to open it.").pack(anchor="w", pady=(6, 0))
        self.videos.bind("<Double-1>", self.open_link)
        activity = hud.Panel(grid, "Activity, last 24 h")
        activity.grid(row=0, column=2, sticky="nsew", padx=(4, 0))
        self.stats(activity.body, ("Total", "Refused", "Failed"), (28, 28, 28))
        self.activity = self.table(
            activity.body, ("time", "who", "kind", "decision"), (98, 56, 124, 150), 12, stretch=3
        )
        self.activity.hint = self.hint(self.activity, "No activity in the last 24 hours")
        self.loading()

    @staticmethod
    def label(parent, size, bold=False, **kw) -> tk.Label:
        """A label in the HUD font on the panel colour; it reads left to right and keeps to the left."""
        kw = {"fg": hud.TEXT, "justify": "left", "anchor": "w", **kw}
        return tk.Label(parent, bg=hud.PANEL, font=hud.font(size, bold), **kw)

    def stats(self, box, captions, sizes) -> None:
        """Big numerals side by side, bottom-aligned, each with a small muted caption under it."""
        row = tk.Frame(box, bg=hud.PANEL)
        row.pack(fill="x")
        for i, (caption, size) in enumerate(zip(captions, sizes, strict=True)):
            row.columnconfigure(i, weight=1)
            self.v[caption] = self.label(row, size, bold=True, fg=hud.CYAN, anchor="s")
            self.v[caption].grid(row=0, column=i, sticky="s")
            tk.Label(row, text=caption.upper(), bg=hud.PANEL, fg=hud.MUTED, font=hud.font(8)).grid(
                row=1, column=i
            )

    def table(self, box, columns, widths, height, stretch) -> ttk.Treeview:
        tree = ttk.Treeview(
            box, columns=columns, show="headings", height=height, style="HUD.Treeview", selectmode="browse"
        )
        for i, (name, width) in enumerate(zip(columns, widths, strict=True)):
            tree.heading(name, text=name.upper(), anchor="w")
            tree.column(name, width=width, anchor="w", stretch=i == stretch)
        tree.tag_configure("odd", background=hud.ZEBRA)  # stripes stand in for row lines, which ttk lacks
        tree.tag_configure("warn", foreground=hud.AMBER)
        tree.tag_configure("bad", foreground=hud.RED)
        tree.pack(fill="both", expand=True, pady=(PAD, 0))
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
    def hint(tree, text) -> tk.Label:
        """A dim line over the empty rows of a table, for when there is nothing to list."""
        return tk.Label(tree.master, text=text, bg=hud.PANEL, fg=hud.MUTED, font=hud.font(9))

    def add_row(self, tree, values, tone="") -> str:
        """One table row, striped on every second line, in amber or red for a refused or failed one."""
        odd = "odd" if len(tree.get_children()) % 2 else ""
        row = tree.insert("", "end", values=values, tags=tuple(t for t in (odd, tone) if t))
        tree.full[row] = tuple(values)
        return row

    def fit_rows(self, tree) -> None:
        """Show every cell cut to its column, ending in an ellipsis where text does not fit."""
        if not tree.winfo_exists():  # an idle call can arrive after the window was closed
            return
        widths = [tree.column(c, "width") - 12 for c in tree["columns"]]  # a cell keeps a little padding
        for row in tree.get_children():
            tree.item(
                row,
                values=[
                    hud.fit(str(v), w, self.cell_font) for v, w in zip(tree.full[row], widths, strict=True)
                ],
            )

    def open_link(self, event) -> None:
        link = self.links.get(self.videos.identify_row(event.y), "")
        if link.startswith("https://"):  # core builds these, but only ever open a secure web address
            webbrowser.open(link)

    def show(self, caption: str, text: str, colour: str = hud.CYAN) -> None:
        self.v[caption].configure(text=text, fg=colour)

    def loading(self) -> None:
        """Before core has answered even once: blanks, and a dim wait instead of a verdict."""
        self.fill(None)
        self.status.configure(text=WAITING, fg=hud.MUTED)

    def fill(self, data: dict | None, odd: bool = False) -> None:
        colour, words = (AMBER, NOT_UNDERSTOOD) if odd else status_of(data)
        self.dot.configure(fg=colour)
        self.status.configure(text=words, fg=colour)
        links = data["links"] if data else {}
        for key, name in LINKS:
            on = bool(links.get(key))
            self.chips[key].configure(text=f"{ON if on else OFF} {name}", fg=hud.GREEN if on else hud.GREY)
        self.links.clear()
        for tree in (self.videos, self.activity):
            tree.delete(*tree.get_children())
            tree.full.clear()
            tree.hint.place_forget()
        if data is None:  # nothing known: show blanks, not the last numbers as if they were live
            self.uptime.configure(text="")
            self.reminders.configure(text="-", fg=hud.GREY)
            self.posts.pack_forget()
            for caption in self.v:
                self.show(caption, "-", hud.GREY)
            return
        self.uptime.configure(text=fmt_uptime(data["core"]["uptime_s"]))
        ap, vd, act = data["approvals"], data["videos"], data["activity"]
        self.show("Waiting", str(ap["waiting"]))
        self.show("Urgent", str(ap["urgent"]), hud.AMBER if ap["urgent"] else hud.CYAN)
        self.show("Oldest waiting", fmt_age(ap["oldest_s"]))
        self.reminders.configure(
            text="\n".join(f"{local_when(r['due'])}  {clip(r['text'])}" for r in data["reminders"])
            or "Nothing scheduled",
            fg=hud.TEXT,
        )
        if vd["configured"]:
            self.show("Privacy", clip(vd["privacy"]), hud.TEXT)
        else:
            self.show("Privacy", "YouTube not set up", hud.GREY)
        full = vd["cap"] > 0 and vd["today"] >= vd["cap"]  # today's quota is used up
        self.show("Uploaded today", f"{vd['today']} of {vd['cap']} today", hud.AMBER if full else hud.CYAN)
        self.show("Counts", ", ".join(f"{k} {n}" for k, n in vd["counts"].items()), hud.TEXT)
        if posts := fmt_posts(vd.get("posts")):  # an older core sends none
            self.posts.configure(text=posts)
            self.posts.pack(anchor="w", pady=(0, PAD), before=self.videos)
        else:
            self.posts.pack_forget()
        for v in vd.get("recent", []):
            row = self.add_row(
                self.videos,
                (v["id"], clip(v["state"]), clip(v["title"]), local_when(v["at"])),
                "bad" if v["state"] == "failed" else "",
            )
            self.links[row] = v.get("link", "")
        day = act["day"]
        self.show("Total", str(day["total"]))
        self.show("Refused", str(day["refused"]), hud.AMBER if day["refused"] else hud.CYAN)
        self.show("Failed", str(day["failed"]), hud.RED if day["failed"] else hud.CYAN)
        for a in act.get("recent", []):
            decision = str(a["decision"])  # core's own words: "refused..." or "...failed"
            tone = "warn" if decision.startswith("refused") else "bad" if decision.endswith("failed") else ""
            values = (local_when(a["ts"]), clip(a["actor"]), clip(a["kind"]), clip(decision))
            self.add_row(self.activity, values, tone)
        for tree in (self.videos, self.activity):
            self.fit_rows(tree)
            if not tree.get_children():
                tree.hint.place(in_=tree, x=10, y=34)


class Chat:
    """The Tk widgets live on the main thread; the pipe client lives on its own asyncio loop in a second
    thread. They meet in `inbox` (loop to window) and `run_coroutine_threadsafe` (window to loop)."""

    def __init__(self, root: tk.Tk, core: CoreClient | None = None):
        self.root, self.core = root, core or CoreClient()
        # (kind, text), or ("dash", the dashboard dict, or None when core did not answer)
        self.inbox: queue.Queue[tuple[str, str | dict | None]] = queue.Queue()
        # a voice turn is shown here as it happens: what was heard, then what Ahmad said
        self.core.on_heard = lambda who, text: self.inbox.put(("say" if who == "ahmad" else "heard", text))
        # core can ask the window to show a part of itself ("show the dashboard"): ("show", what)
        self.core.on_show = lambda what: self.inbox.put(("show", what))
        root.title(TITLE)
        hud.setup(root)  # once, before any widget is built: the fonts and the ttk styles come from it
        root.configure(bg=hud.BG)
        self.tabs = ttk.Notebook(root, style="HUD.TNotebook")
        chat_tab, self.dash_tab = tk.Frame(self.tabs, bg=hud.BG), tk.Frame(self.tabs, bg=hud.BG)
        self.tabs.add(chat_tab, text="Chat")
        self.tabs.add(self.dash_tab, text="Dashboard")
        self.tabs.pack(fill="both", expand=True)
        self.tabs.enable_traversal()  # Ctrl+Tab and Ctrl+Shift+Tab from anywhere; Left and Right on the tabs
        self.build_chat(chat_tab)
        self.dash = Dashboard(self.dash_tab)
        self.fit_to_screen()
        self.dash_asked, self.closed = False, False  # one dashboard request at a time
        self.dash_again = False  # a "show the dashboard" arrived while a request was out: ask once more
        self.traced = False  # a dashboard traceback is printed once per run, not on every refresh
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.watcher = asyncio.run_coroutine_threadsafe(self.watch(), self.loop)
        self.tabs.bind("<<NotebookTabChanged>>", self.on_tab)
        self.topmost_id = None  # the timer that lets go of "on top" after a summon
        self.pump_id = root.after(100, self.pump)
        self.tick_id = root.after(round(DASH_EVERY * 1000), self.dash_tick)

    def build_chat(self, tab: tk.Frame) -> None:
        """The transcript in a panel and, under it, the entry, which has a cyan edge while it has focus."""
        card = hud.Panel(tab)
        card.pack(fill="both", expand=True, padx=PAD, pady=(PAD, 4))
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
            highlightthickness=1,  # the same cyan edge as a table with the focus, and no edge without it
            highlightbackground=hud.PANEL,
            highlightcolor=hud.CYAN,
            padx=6,
            pady=4,
            font=hud.font(11),
            spacing1=2,
            spacing3=4,
            selectbackground=hud.SELECT,
            selectforeground=hud.BRIGHT,
        )
        self.log.bind("<Shift-Tab>", self.leave_log_backwards)
        self.log.tag_configure("who", font=hud.font(11, True))
        self.log.tag_configure("you", foreground=hud.CYAN)
        self.log.tag_configure("ahmad", foreground=hud.BRIGHT)
        self.log.tag_configure("note", foreground=hud.MUTED)
        scroll = ttk.Scrollbar(
            card.body, orient="vertical", command=self.log.yview, style="HUD.Vertical.TScrollbar"
        )
        self.log.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="both", expand=True)
        bar = tk.Frame(tab, bg=hud.BG)
        bar.pack(fill="x", padx=PAD, pady=(0, PAD))
        # Tab goes in stacking order: lowering the bar puts the entry before the transcript, as on screen
        bar.lower(card)
        self.entry = tk.Entry(
            bar,
            bg=hud.PANEL,
            fg=hud.TEXT,
            insertbackground=hud.CYAN,
            selectbackground=hud.SELECT,
            selectforeground=hud.BRIGHT,
            relief="flat",
            bd=6,  # room between the edge and the text
            highlightthickness=1,
            highlightbackground=hud.BORDER,
            highlightcolor=hud.CYAN,
            font=hud.font(12),
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=7)
        self.entry.bind("<Return>", self.on_enter)
        self.entry.focus_set()

    def fit_to_screen(self) -> None:
        """A default size that fits the screen, and a minimum that keeps every panel whole."""
        w, h = min(1180, self.root.winfo_screenwidth() - 40), min(760, self.root.winfo_screenheight() - 90)
        self.root.geometry(f"{w}x{h}")
        self.root.update_idletasks()
        self.root.minsize(min(self.root.winfo_reqwidth(), w), min(self.root.winfo_reqheight(), h))

    def close(self) -> None:
        self.closed = True  # stops the timers; the ones already waiting are cancelled too
        for pending in (self.pump_id, self.tick_id, self.topmost_id):
            if pending:
                self.root.after_cancel(pending)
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

    def show(self, who: str, text: str) -> None:
        kind = "you" if who.startswith("you") else who  # "you (voice)" reads like "you"
        self.log.configure(state="normal")
        self.log.insert("end", f"{who}: ", ("who", kind))
        self.log.insert("end", f"{text}\n", (kind,))
        self.log.configure(state="disabled")
        self.log.see("end")

    def pump(self) -> None:
        """Move what the loop thread queued into the window. An alert also brings the window forward."""
        while True:
            try:
                kind, text = self.inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "dash":
                self.show_dash(text)
                continue
            if kind == "show":  # core asked for a part of the window; only the dashboard is known
                if text == "dashboard":
                    self.open_dash()
                continue
            self.show({"say": "ahmad", "alert": "ahmad", "heard": "you (voice)"}.get(kind, "note"), text)
            if kind == "alert":
                self.tabs.select(0)  # the text went to the Chat tab, so show that tab, not the Dashboard
                self.summon()
        if not self.closed:
            self.pump_id = self.root.after(100, self.pump)

    def on_tab(self, _event=None) -> None:
        """The chat tab keeps the typing focus; the dashboard tab refreshes as soon as it is shown."""
        if self.tabs.select() == str(self.dash_tab):
            self.refresh_dash()
        else:
            self.entry.focus_set()

    def dash_showing(self) -> bool:
        """The Dashboard tab is selected and on screen (not minimized)."""
        return self.tabs.select() == str(self.dash_tab) and bool(self.dash_tab.winfo_viewable())

    def leave_log_backwards(self, _event) -> str:
        """Shift+Tab out of the transcript. Tk's Text class binds it to a bare `break` (so that Tab inserts no
        tab), which would keep the focus here; this moves it to the previous widget, the entry."""
        self.log.tk_focusPrev().focus_set()
        return "break"

    def dash_tick(self) -> None:
        if self.closed:
            return
        if self.dash_showing():
            self.refresh_dash()
        self.tick_id = self.root.after(round(DASH_EVERY * 1000), self.dash_tick)

    def open_dash(self) -> None:
        """The owner said "show the dashboard": select its tab, refresh it, raise the window quietly."""
        self.tabs.select(self.dash_tab)
        self.dash_again = self.dash_asked  # the request already out may predate this: ask again when it lands
        self.refresh_dash()
        self.summon(bell=False)

    def refresh_dash(self) -> None:
        if not self.dash_asked:
            self.dash_asked = True
            asyncio.run_coroutine_threadsafe(self.fetch_dash(), self.loop)

    def show_dash(self, data: dict | None) -> None:
        self.dash_asked = False
        try:
            self.dash.fill(data)
        except Exception:  # anything else would end the pump, and the chat with it
            if not self.traced:  # window.log never rotates and this would repeat every few seconds
                self.traced = True
                traceback.print_exc()
            self.dash.fill(None, odd=True)
        if self.dash_again and not self.closed:
            self.dash_again = False
            self.refresh_dash()

    def summon(self, bell: bool = True) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)  # raised above other windows, then released
        if self.topmost_id:
            self.root.after_cancel(self.topmost_id)
        self.topmost_id = self.root.after(2000, lambda: self.root.attributes("-topmost", False))
        if bell:
            self.root.bell()

    async def ask(self, text: str) -> None:
        if not self.core.connected:
            self.inbox.put(("note", "I couldn't reach Ahmad's background service. Is it running?"))
            return
        try:
            async for line in self.core.ask(text):
                self.inbox.put(("say", line))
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
        while True:
            try:
                await self.core.connect(alerts=True)
                said = False
                self.inbox.put(("note", "Connected to Ahmad."))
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
            await asyncio.sleep(RETRY)


def main() -> None:
    if sys.stderr is None:  # started at sign-in with no console
        from ahmad.voice.cli import APP_DIR

        log_to(APP_DIR / "window.log")
    root = tk.Tk()
    chat = Chat(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (chat.close(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()
