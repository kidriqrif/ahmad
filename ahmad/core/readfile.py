"""Turns one PDF, Word or Excel file into text, in a child process that core starts for that file and that is
killed when it takes too long (ahmad.agents). A stranger can have made the file. One JSON line goes out on
stdout; what the file says goes nowhere else.

A file is read whole or refused with the reason: half a contract reads as a whole one."""

from __future__ import annotations

import base64
import csv
import io
import json
import posixpath
import re
import sys
import zipfile
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from xml.etree import ElementTree

MAX_CHARS = 150_000  # of one file
MAX_UNPACKED = 60_000_000  # bytes of all that a Word or Excel file unpacks to
MAX_PAGES = 500
MAX_PICTURES = 20  # pages of one file that are looked at as pictures
LONG = "it is too long to read in one go"
LOCKED = "it is locked. Open it, print it to a new PDF, and give me that one"
BROKEN = "it seems damaged, or it isn't really that kind of file"


class Unreadable(Exception):
    """Why, as the end of "I couldn't read it: ..."."""


def _drawn(page) -> tuple[bool, bool]:
    """Whether the page holds pictures, and whether it is drawn at length: letters can be drawn as lines.
    Both can also be in a form: a part of a page that is kept by itself, and can hold more of them."""
    parts, seen, picture, size = [(page, page.get_contents())], {}, False, 0
    while parts:
        part, drawing = parts.pop()
        data = drawing.get_data() if drawing is not None else b""
        size += len(data)
        picture |= bool(re.search(rb"\bBI\b.{1,500}?\bID\b", data, re.S))  # one written in the page itself
        resources = part.get("/Resources")
        held = resources.get_object().get("/XObject") if resources is not None else None
        for x in held.get_object().values() if held is not None else ():
            x = x.get_object()
            if x.get("/Subtype") != "/Form":
                picture = True
            elif id(x) not in seen:
                seen[id(x)] = x
                parts.append((x, x))
    return picture, size > 2000


def _filled_in(page) -> str:
    """What was typed or ticked in a form, and notes put on the page: none of it is in the page's own text."""
    out = []
    notes = page["/Annots"] if "/Annots" in page else ()  # unlike .get(), this follows a reference
    for note in notes if isinstance(notes, list) else ():
        note = note.get_object()
        if not isinstance(note, dict):  # one that was deleted
            continue
        if note.get("/Subtype") != "/Widget":
            if note.get("/Subtype") == "/FileAttachment":
                out.append("(a file is attached here, which is not read)")
            if note.get("/Contents"):
                out.append(f"note: {note['/Contents']}")
            continue
        found, field = {}, note
        for _ in range(20):  # a field can have its name and value from the ones above it
            for key in ("/V", "/T", "/TU", "/FT", "/Opt"):
                if key in field:
                    found.setdefault(key, field[key])
            if "/Parent" not in field:
                break
            field = field["/Parent"].get_object()
        value = found.get("/V")
        if found.get("/FT") == "/Btn":
            # a button need not say how it looks: then the field says what was chosen
            chosen, names = str(note.get("/AS", value or "/Off")).lstrip("/"), found.get("/Opt")
            value = None if chosen == "Off" else f"ticked ({chosen})"  # which one of a group it is
            if value and names is not None and chosen.isdecimal() and int(chosen) < len(names.get_object()):
                value = f"ticked ({names.get_object()[int(chosen)]})"
        elif isinstance(value, dict):
            value = "signed" if found.get("/FT") == "/Sig" else value.get_data().decode("utf-8", "replace")
        elif isinstance(value, list):
            value = ", ".join(map(str, value))
        if value not in (None, ""):
            out.append(f"{found.get('/TU') or found.get('/T') or 'field'}: {value}")
    return "\n".join(out)


def pdf(path: Path) -> dict:
    """{"text": ..., "scan": a PDF of the pages that are pictures, in base64, or ""}"""
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(""):
        raise Unreadable(LOCKED)
    if len(reader.pages) > MAX_PAGES:
        raise Unreadable(LONG)
    out, size, pictures = [], 0, PdfWriter()
    for i, page in enumerate(reader.pages, 1):
        text, filled = page.extract_text().strip(), _filled_in(page)
        size += len(text) + len(filled)
        if size > MAX_CHARS:
            raise Unreadable(LONG)
        held, drawn = _drawn(page)
        # a scan often has a line of real text stamped on it
        if (held and len(text) < 200) or (drawn and len(text) < 20):
            pictures.add_page(page)
            text = f"(a picture: page {len(pictures.pages)} of the attached scan)\n{text}"
        elif held:
            text += "\n(This page also has a picture. If it holds words, they are not in this text.)"
        if filled:
            text += f"\n(Filled in or noted on this page:)\n{filled}"
        out.append(f"[page {i}]\n{text}")
    if (count := len(pictures.pages)) > MAX_PICTURES:
        raise Unreadable(f"{count} of its pages are pictures, and I can look at {MAX_PICTURES} at most")
    names = reader.trailer["/Root"].get("/Names")
    if names is not None and "/EmbeddedFiles" in names.get_object():
        out.append("(Not in this text: files that are attached to this PDF.)")
    scan = io.BytesIO()
    if count:
        pictures.write(scan)
    return {"text": "\n\n".join(out), "scan": base64.b64encode(scan.getvalue()).decode()}


def _unzip(path: Path) -> zipfile.ZipFile:
    z = zipfile.ZipFile(path)
    if sum(x.file_size for x in z.infolist()) > MAX_UNPACKED:  # zipfile gives no more than it says here
        raise Unreadable(LONG)
    return z


def _walk(z: zipfile.ZipFile, name: str) -> Iterator[tuple[str, str, ElementTree.Element]]:
    """("start" or "end", the name without its namespace, the element) of all in one part of the file."""
    with z.open(name) as f:
        for event, e in ElementTree.iterparse(f, ("start", "end")):  # noqa: S314  (expat stops entity bombs)
            yield event, e.tag.rpartition("}")[2], e


_PART = re.compile(
    r"word/(?:(document|header|footer|footnotes|endnotes|comments)|diagrams/(data)|charts/(chart))\d*\.xml",
    re.I,
)
UP, DOWN = "\x1c", "\x1d"  # around raised text, which can be in several pieces. Not in any XML either
ROW = "\x1e"  # not in any XML, so the end of a row is not taken for the end of a line in a cell
_WRITES = {"p": "\n", "tr": ROW, "tc": " | ", "tab": " ", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}
# Fallback: a text box again, for old versions of Word. moveFrom: where moved text was before
_SKIPPED = ("Fallback", "moveFrom", "del")
_NOTES = ("footnote", "endnote", "comment")  # each has a number, which is also where the text refers to it


# boxes that are drawn with a letter of a font of signs
_SIGNS = {
    "Wingdings": {"FE": "[x]", "FD": "[x]", "FC": "[x]", "A8": "[ ]", "6F": "[ ]"},
    "Wingdings 2": {"52": "[x]", "54": "[x]", "A3": "[ ]"},
}


def _value(e: ElementTree.Element, name: str = "val", without: str = "1") -> str:
    return next((v for k, v in e.attrib.items() if k.rpartition("}")[2] == name), without)


def _chosen(tag: str, e: ElementTree.Element) -> str:
    """What an old form field or a sign says: Word keeps that beside the text, not in it."""
    if tag == "sym":
        return _SIGNS.get(_value(e, "font"), {}).get(_value(e, "char").upper()[-2:], "(a sign)") + " "
    held = {}
    for x in e:
        held.setdefault(x.tag.rpartition("}")[2], []).append(_value(x))
    if tag == "checkBox":
        on = (held.get("checked") or held.get("default") or ["0"])[0]
        return "[ ] " if on in ("0", "false", "off") else "[x] "
    entries, at = held.get("listEntry", []), int((held.get("result") or held.get("default") or ["0"])[0])
    return f"{entries[at]} " if at < len(entries) else ""


def docx(path: Path) -> dict:
    parts, pictures, files, deleted = {}, 0, False, False
    with _unzip(path) as z:
        z.getinfo("word/document.xml")
        for name in z.namelist():
            if not (m := _PART.fullmatch(name)):
                continue
            out, skip, cut, raised, equation = [], 0, [], False, 0
            for event, tag, e in _walk(z, name):
                files |= tag == "OLEObject"  # not counted: it can be there again for old versions of Word
                if tag in ("tr", "tc"):  # a row or cell that was deleted still has its text
                    if event == "start":
                        cut.append(False)
                    elif cut.pop():
                        skip -= 1
                        continue
                elif tag in ("trPr", "tcPr") and event == "end" and cut and not cut[-1]:
                    cut[-1] = any(x.tag.rpartition("}")[2] in ("del", "cellDel") for x in e)
                    skip += cut[-1]
                deleted |= tag in ("del", "cellDel")
                if tag in _SKIPPED:
                    skip += 1 if event == "start" else -1
                elif tag == "altChunk":
                    raise Unreadable(
                        "part of it is another file put inside. Open it in Word, save it and try again"
                    )
                elif event == "start" and not skip and tag.removesuffix("Reference") in _NOTES:
                    if not _value(e, "type", ""):  # the line above the notes is called a note too
                        out.append(f"[{tag.removesuffix('Reference')} {_value(e, 'id')}] ")
                elif event == "start" and tag == "oMath":
                    equation = len(out)
                elif event == "end" and not skip:
                    pictures += tag in ("blip", "imagedata")
                    if tag == "vertAlign":
                        raised = _value(e) == "superscript"
                    elif tag == "r":
                        raised = False
                    words = (e.text or "") if tag == "t" else _WRITES.get(tag, "")
                    out.append(f"{UP}{words}{DOWN}" if tag == "t" and raised else words)
                    if tag == "oMath" and any(x.tag.rpartition("}")[2] != "r" for x in e):
                        out[equation:] = ["(an equation, which is not read)"]  # 100 over 4 would be 1004
                    if tag in ("sym", "checkBox", "ddList"):
                        out.append(_chosen(tag, e))
                    if tag == "v" and m[3]:  # a name or a number in a chart
                        out.append(f"{e.text} ")
            text = re.sub(r"\n+ \| ", " | ", "".join(out)).replace(ROW, "\n").strip()
            text = (
                text.replace(DOWN + UP, "").replace(UP, "^(").replace(DOWN, ")")
            )  # 10 to the 3rd is not 103
            if re.search(r"\w", text):
                parts.setdefault(text, m[m.lastindex].lower())  # most files have the same header a few times
    if not parts:
        raise Unreadable("I find no text in it. If it holds pictures, save it as a PDF")
    text = "\n\n".join(text if of == "document" else f"[{of}]\n{text}" for text, of in parts.items())
    if len(text) > MAX_CHARS:
        raise Unreadable(LONG)
    missing = "Not in this text: the numbers that Word gives to paragraphs by itself"
    if files:
        missing += ", what is in any other file put inside it"
    if deleted:
        missing += ", what was deleted while Word kept track of changes"
    if pictures:
        missing += f", and what is in its {pictures} picture{'s' * (pictures > 1)}"
    return {"text": f"({missing}.)\n{text}"}


def _worked_out(z: zipfile.ZipFile, part: str) -> bool:
    """Whether every formula of a sheet has a result. openpyxl gives None both for one without and for an
    empty one."""
    for event, tag, e in _walk(z, part):
        if event == "end" and tag == "c":
            held = {x.tag.rpartition("}")[2]: x.text for x in e}
            if "f" in held and not held.get("v") and ("v" not in held or e.get("t") != "str"):
                return False
            e.clear()
    return True


def _beside(z: zipfile.ZipFile, part: str) -> list[str]:
    """What a sheet holds that is in no cell: comments, text boxes, and that there are pictures or charts."""
    folder, name = posixpath.split(part)
    links = f"{folder}/_rels/{name}.rels"
    if links not in z.namelist():
        return []
    out = []
    for event, _, link in list(_walk(z, links)):
        kind = link.get("Type", "").rpartition("/")[2]
        if event == "end" and kind in ("oleObject", "package"):
            out.append("not read: another file that is put inside it")
        if event == "start" or kind not in ("comments", "threadedComment", "drawing"):
            continue
        said, unseen = [], 0
        for on, tag, e in _walk(z, posixpath.normpath(posixpath.join("/", folder, link.get("Target")))[1:]):
            if on == "start":
                continue
            unseen += tag in ("blip", "chart")
            if tag in ("t", "text") and e.text:
                said.append(e.text)
            if tag in ("comment", "threadedComment", "sp") and (text := " ".join("".join(said).split())):
                out.append(f"{f'comment at {e.get("ref")}' if tag != 'sp' else 'text box'}: {text}")
            if tag in ("comment", "threadedComment", "sp"):
                said = []
            elif tag == "p":
                said.append(" ")
        if unseen:
            out.append(f"pictures or charts that are not read: {unseen}")
    return out


def xlsx(path: Path) -> dict:
    """{"sheets": {name: CSV}, "notes": what is written beside the cells, or ""}. A formula counts as what it
    came to when the file was last saved."""
    from openpyxl import load_workbook

    def cell(v: object) -> object:
        if isinstance(v, datetime) and v.time() == datetime.min.time():
            v = v.date()
        return v.isoformat() if isinstance(v, date) else "" if v is None else v

    z = _unzip(path)
    book, sheets, size, notes = load_workbook(path, read_only=True, data_only=True), {}, 0, []
    for sheet in book.worksheets:
        part = sheet._worksheet_path  # where the file itself says that this sheet is
        if not _worked_out(z, part):  # made or changed by a program that works nothing out
            raise Unreadable("some formulas have no result yet. Open it in Excel, save it, and try again")
        notes += [f"{sheet.title}, {note}" for note in _beside(z, part)]
        sheet.reset_dimensions()  # some programs write a size that is too small, and the rest would be lost
        rows, empty = [], 0
        for row in sheet.iter_rows(values_only=True):
            line = [cell(v) for v in row]
            while line and line[-1] == "":
                line.pop()
            if line:
                # an empty row stays an empty line, so that line 3 is row 3, as a comment calls it
                size += empty + sum(len(str(v)) + 1 for v in line)
                rows += [[] for _ in range(empty if size <= MAX_CHARS else 0)]
                rows.append(line)
                empty = 0
            else:
                empty += 1
            if size > MAX_CHARS:
                raise Unreadable(LONG)
        if rows:
            wide = max(map(len, rows))
            if (size := size + sum(wide - len(r) for r in rows if r)) > MAX_CHARS:
                raise Unreadable(LONG)
            out = io.StringIO()
            csv.writer(out, lineterminator="\n").writerows(r and r + [""] * (wide - len(r)) for r in rows)
            sheets[sheet.title] = out.getvalue()
    # openpyxl gives only the sheets with cells
    aside = ("xl/chartsheets/", "xl/dialogsheets/", "xl/macrosheets/")
    if more := sum(x.lower().startswith(aside) and x.lower().endswith(".xml") for x in z.namelist()):
        notes.append(f"sheets without cells, such as a chart, that are not read: {more}")
    if not sheets and not notes:
        raise Unreadable("I find nothing in its cells")
    if size + sum(map(len, notes)) > MAX_CHARS:
        raise Unreadable(LONG)
    return {"sheets": sheets, "notes": "\n".join(notes)}


READERS = {".pdf": pdf, ".docx": docx, ".xlsx": xlsx}


def read(path: Path) -> dict:
    """What a reader above gives, or {"error": why}."""
    try:
        return READERS[path.suffix.lower()](path)
    except Unreadable as e:
        return {"error": str(e)}
    except Exception as e:  # anything a stranger can put in a file; never its words
        # pypdf names it so when a lock needs a library that is not here
        return {"error": LOCKED if type(e).__name__ == "DependencyError" else BROKEN}


if __name__ == "__main__":
    json.dump(read(Path(sys.argv[1])), sys.stdout)
