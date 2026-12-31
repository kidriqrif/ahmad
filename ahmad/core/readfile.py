"""Turns one PDF, Word or Excel file into text, in a child process that core starts for that file and that is
killed when it takes too long (ahmad.agents). A stranger can have made the file. One JSON line goes out on
stdout; what the file says goes nowhere else.

A file is read whole or refused with the reason: half a contract reads as a whole one."""

from __future__ import annotations

import base64
import csv
import html
import io
import json
import re
import sys
import zipfile
from datetime import date, datetime
from pathlib import Path

MAX_CHARS = 150_000  # of one file
MAX_UNPACKED = 60_000_000  # bytes of all that a Word or Excel file unpacks to
MAX_PAGES = 500
MAX_PICTURES = 20  # pages of one file that are looked at as pictures
LONG = "it is too long to read in one go"
LOCKED = "it is locked. Open it, print it to a new PDF, and give me that one"
BROKEN = "it seems damaged, or it isn't really that kind of file"


class Unreadable(Exception):
    """Why, as the end of "I couldn't read it: ..."."""


def _is_picture(page, text: str) -> bool:
    """Whether what the page says can be in a picture. A scan often has a line of real text stamped on it."""
    if len(text) >= 200:
        return False
    resources = page.get("/Resources")
    held = resources.get_object().get("/XObject") if resources is not None else None
    if held is not None and held.get_object():
        return True
    contents = page.get_contents()  # letters drawn as lines, or a picture in the page itself
    return len(text) < 20 and contents is not None and len(contents.get_data()) > 2000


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
        text = page.extract_text().strip()
        size += len(text)
        if size > MAX_CHARS:
            raise Unreadable(LONG)
        if _is_picture(page, text):
            pictures.add_page(page)
            text = f"(a picture: page {len(pictures.pages)} of the attached scan)\n{text}"
        out.append(f"[page {i}]\n{text}")
    if (count := len(pictures.pages)) > MAX_PICTURES:
        raise Unreadable(f"{count} of its pages are pictures, and I can look at {MAX_PICTURES} at most")
    scan = io.BytesIO()
    if count:
        pictures.write(scan)
    return {"text": "\n\n".join(out), "scan": base64.b64encode(scan.getvalue()).decode()}


def _unzip(path: Path) -> zipfile.ZipFile:
    z = zipfile.ZipFile(path)
    if sum(x.file_size for x in z.infolist()) > MAX_UNPACKED:  # zipfile gives no more than it says here
        raise Unreadable(LONG)
    return z


_WORD = re.compile(r"<w:t(?: [^>]*)?>([^<]*)</w:t>|<w:(tab|br)\b[^>]*/>|</w:(p|tc|tr)>")
_TWICE = re.compile(r"<mc:Fallback>.*?</mc:Fallback>", re.S)  # a text box again, for old versions of Word


def docx(path: Path) -> dict:
    out, pictures = [], 0
    with _unzip(path) as z:
        for part in ("document", "footnotes", "endnotes"):
            if f"word/{part}.xml" not in z.namelist() and part != "document":
                continue
            xml = _TWICE.sub("", z.read(f"word/{part}.xml").decode("utf-8", "replace"))
            pictures += len(re.findall(r"<a:blip\b|<v:imagedata\b", xml))
            for m in _WORD.finditer(xml):
                if m[2]:
                    out.append(" " if m[2] == "tab" else "\n")
                else:
                    out.append({"p": "\n", "tc": " | ", "tr": "\n"}[m[3]] if m[3] else html.unescape(m[1]))
    text = re.sub(r"\n+ \| ", " | ", "".join(out)).strip()
    if not re.search(r"\w", text):
        raise Unreadable("I find no text in it. If it holds pictures, save it as a PDF")
    if len(text) > MAX_CHARS:
        raise Unreadable(LONG)
    missing = "Not in this text: the numbers that Word gives to paragraphs by itself"
    if pictures:
        missing += f", and what is in its {pictures} picture{'s' * (pictures > 1)}"
    return {"text": f"({missing}.)\n{text}"}


def xlsx(path: Path) -> dict:
    """{"sheets": {name: CSV}}, with what each formula came to when the file was last saved."""
    from openpyxl import load_workbook

    def cell(v: object) -> object:
        if isinstance(v, datetime) and v.time() == datetime.min.time():
            v = v.date()
        return v.isoformat() if isinstance(v, date) else "" if v is None else v

    _unzip(path).close()
    values, formulas = (load_workbook(path, read_only=True, data_only=x) for x in (True, False))
    sheets, size, asked, known = {}, 0, 0, 0
    for sheet, written in zip(values.worksheets, formulas.worksheets, strict=True):
        rows = []
        for s in (sheet, written):
            s.reset_dimensions()  # some programs write a size that is too small, and the rest would be lost
        for row, source in zip(
            sheet.iter_rows(values_only=True), written.iter_rows(values_only=True), strict=True
        ):
            for v, f in zip(row, source, strict=True):
                if isinstance(f, str) and f.startswith("="):
                    asked += 1
                    known += v is not None
            line = [cell(v) for v in row]
            while line and line[-1] == "":
                line.pop()
            if line:
                rows.append(line)
                size += sum(len(str(v)) + 1 for v in line)
            if size > MAX_CHARS:
                raise Unreadable(LONG)
        if rows:
            wide = max(map(len, rows))
            if (size := size + sum(wide - len(r) for r in rows)) > MAX_CHARS:
                raise Unreadable(LONG)
            out = io.StringIO()
            csv.writer(out, lineterminator="\n").writerows(r + [""] * (wide - len(r)) for r in rows)
            sheets[sheet.title] = out.getvalue()
    if asked and not known:  # made by a program that works nothing out
        raise Unreadable("its formulas were never worked out. Open it in Excel, save it, and try again")
    if not sheets:
        raise Unreadable("I find nothing in its cells")
    return {"sheets": sheets}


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
