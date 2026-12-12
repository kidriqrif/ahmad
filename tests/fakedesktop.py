"""A stand-in for the Windows desktop: tests never reach the real one."""

import threading
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Window:
    handle: int
    title: str
    program: str


@dataclass
class Element:
    role: str
    name: str
    auto_id: str = ""
    value: str = ""
    password: bool = False
    where: str = ""
    can: tuple = ()


class FakeDesktop:
    def __init__(self):
        self.shown = [
            Window(1, "Untitled - Notepad", r"C:\Windows\System32\notepad.exe"),
            Window(2, "Ahmad", r"C:\venv\Scripts\pythonw.exe"),
        ]
        self.screen: dict[int, list[Element]] = {
            1: [
                Element("edit", "Text editor", value="hello", can=("value",)),
                Element("button", "Save", can=("invoke",)),
                Element("button", "Send", can=("invoke",)),
                Element("button", "Pay now", can=("invoke",)),
                Element("edit", "Password", value="hunter2", password=True, can=("value",)),
                Element("text", "Some page text"),
            ],
        }
        self.known = {"notepad": (r"C:\Windows\notepad.exe", "notepad")}
        self.log: list[tuple] = []
        self.clipboard = "copied text"
        self.watching = None
        self.watched = 0
        self.unwatchable = False
        self.output = (0, "ok")
        self.run_blocks = False
        self.started = threading.Event()
        self.ended = threading.Event()  # a blocked run() came back
        self.saw_stop = False
        self.threads = 0

    # the worker thread
    def start_thread(self):
        self.threads += 1

    def watch(self, on_input):
        if self.unwatchable:
            raise OSError("no raw input")
        self.watched += 1
        self.watching = on_input
        return lambda: None

    def windows(self):
        return list(self.shown)

    def front(self):
        return 1

    def elements(self, handle, skip):
        return [e for e in self.screen.get(handle, []) if not skip(e.role, e.name, e.value)]

    def click(self, element):
        self.log.append(("click", element.name))

    def set_value(self, element, text):
        self.log.append(("set_value", element.name, text))

    def focus(self, handle):
        self.log.append(("focus", handle))

    def close(self, handle):
        self.log.append(("close", handle))

    def resolve(self, said):
        if said in self.known:
            return self.known[said]
        if said.startswith(("http://", "https://", "chrome://", "edge://")):
            return said, said
        return None

    def open(self, target):
        self.log.append(("open", target))

    def clipboard_read(self):
        return self.clipboard

    def clipboard_write(self, text):
        self.clipboard = text
        self.log.append(("clipboard", text))

    def recycle(self, path: Path):
        self.log.append(("recycle", str(path)))
        if path.exists():  # moved aside, as the real one does: it is no longer where it was
            path.rename(path.with_name(f"{path.name}.recycled{len(self.log)}"))

    def run(self, argv, cwd, seconds, stop):
        self.log.append(("run", argv))
        self.started.set()
        if self.run_blocks:
            self.saw_stop = stop.wait(5)
            self.ended.set()
            return None, ""
        return self.output
