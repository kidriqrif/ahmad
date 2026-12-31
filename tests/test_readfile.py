"""Files that others made, read in a child process, and the Word files Ahmad makes himself."""

import base64
import io
import zipfile
from datetime import datetime

import pytest
from openpyxl import Workbook
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from ahmad.core import readfile, word

CLAUSE = "The tenant pays 847 dollars on the first day of each month and gives notice of ninety days. " * 3


def make_pdf(path, *pages, lock=""):
    """Each page is (text, whether it holds a picture)."""
    w = PdfWriter()
    font = w._add_object(
        DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
    )
    for text, picture in pages:
        page = w.add_blank_page(600, 800)
        held = {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        if picture:
            image = DecodedStreamObject()
            image.set_data(b"\xff\x00\x00")
            image.update(
                {
                    NameObject("/Type"): NameObject("/XObject"),
                    NameObject("/Subtype"): NameObject("/Image"),
                    NameObject("/Width"): NumberObject(1),
                    NameObject("/Height"): NumberObject(1),
                    NameObject("/BitsPerComponent"): NumberObject(8),
                    NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                }
            )
            images = DictionaryObject({NameObject("/Im1"): w._add_object(image)})
            held[NameObject("/XObject")] = w._add_object(images)
        body = DecodedStreamObject()
        body.set_data(f"BT /F1 6 Tf 10 700 Td ({text}) Tj ET".encode())
        page[NameObject("/Resources")] = w._add_object(DictionaryObject(held))  # as most programs write it
        page[NameObject("/Contents")] = w._add_object(body)
    if lock:
        w.encrypt(lock, algorithm="RC4-128")
    w.write(path)
    return path


def zipped(path, **parts):
    with zipfile.ZipFile(path, "w") as z:
        for name, xml in parts.items():
            z.writestr(f"word/{name}.xml", xml)
    return path


def test_a_pdf_with_text_is_read_as_text(tmp_path):
    got = readfile.read(make_pdf(tmp_path / "a.pdf", (CLAUSE, True), (CLAUSE, False)))
    assert got["scan"] == "" and got["text"].count("847 dollars") == 6 and "[page 2]" in got["text"]


def test_only_the_pages_that_are_pictures_are_looked_at(tmp_path):
    pages = [(CLAUSE, False)] * 30 + [("Envelope ID: 5F2A-11", True)]  # a stamp does not make a scan readable
    got = readfile.read(make_pdf(tmp_path / "a.pdf", *pages))
    assert len(PdfReader(io.BytesIO(base64.b64decode(got["scan"]))).pages) == 1
    assert "[page 31]\n(a picture: page 1 of the attached scan)" in got["text"]


def test_a_scan_that_is_too_long_is_refused_whole(tmp_path):
    assert (
        "21 of its pages are pictures"
        in readfile.read(make_pdf(tmp_path / "a.pdf", *[("", True)] * 21))["error"]
    )


def test_locked_broken_and_huge_files_are_refused(tmp_path):
    assert readfile.read(make_pdf(tmp_path / "a.pdf", (CLAUSE, False), lock="x"))["error"] == readfile.LOCKED
    for name in ("b.pdf", "b.docx", "b.xlsx"):
        (tmp_path / name).write_bytes(b"not one")
        assert readfile.read(tmp_path / name) == {"error": readfile.BROKEN}
    long = zipped(tmp_path / "c.docx", document=f"<w:t>{'a' * 150_001}</w:t>")
    assert readfile.read(long) == {"error": readfile.LONG}
    with zipfile.ZipFile(tmp_path / "d.xlsx", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/sharedStrings.xml", bytes(readfile.MAX_UNPACKED + 1))
    assert readfile.read(tmp_path / "d.xlsx") == {"error": readfile.LONG}


def test_a_word_file_says_what_is_left_out(tmp_path):
    xml = (
        "<w:p><w:r><w:t>Rent &amp; bills</w:t></w:r></w:p><a:blip/>"
        "<mc:Fallback><w:t>Rent twice</w:t></mc:Fallback><w:p><w:del><w:delText>old</w:delText></w:del></w:p>"
    )
    text = readfile.read(zipped(tmp_path / "a.docx", document=xml, endnotes="<w:t>Note 1</w:t>"))["text"]
    assert "Rent & bills" in text and "Note 1" in text and "its 1 picture." in text
    assert "twice" not in text and "old" not in text
    assert "no text" in readfile.read(zipped(tmp_path / "b.docx", document="<w:p><a:blip/></w:p>"))["error"]


def test_an_excel_file_becomes_csv(tmp_path):
    book = Workbook()
    book.active.title = "Sales"
    for row in (["Day", "Total"], [datetime(2027, 1, 4), 12.5], [None, None], [datetime(2027, 1, 5)]):
        book.active.append(row)
    book.create_sheet("Empty")
    book.save(tmp_path / "a.xlsx")
    assert readfile.read(tmp_path / "a.xlsx") == {
        "sheets": {"Sales": "Day,Total\n2027-01-04,12.5\n2027-01-05,\n"}
    }
    book.active["B5"] = "=SUM(B2:B4)"  # openpyxl works nothing out, so the total would be missing unseen
    book.save(tmp_path / "a.xlsx")
    assert "never worked out" in readfile.read(tmp_path / "a.xlsx")["error"]


def test_a_piece_becomes_a_word_file(tmp_path):
    table = "| Who | Pays |\n|---|---|\n| A\\|B | <5> |"
    piece = f"# My lease: 2027\n\n**Rent** is 900.\n- one\n1. two\n\n{table}\nEnd\x00"
    (tmp_path / "a.docx").write_bytes(word.docx(piece))
    text = readfile.read(tmp_path / "a.docx")["text"]
    for part in ("My lease: 2027", "Rent is 900.", "\u2022 one", "1. two", "Who | Pays", "A|B | <5>", "End"):
        assert part in text
    assert word.file_name(piece) == "My lease 2027.docx" and word.file_name("") == "Piece.docx"


@pytest.mark.parametrize("name", ["a.PDF", "a.pdf"])
def test_the_ending_counts_in_any_case(tmp_path, name):
    assert "text" in readfile.read(make_pdf(tmp_path / name, (CLAUSE, False)))
