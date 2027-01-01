"""Files that others made, read in a child process, and the Word files Ahmad makes himself."""

import base64
import io
import time
import zipfile
from datetime import datetime

import pytest
from openpyxl import Workbook
from openpyxl.chart import BarChart
from openpyxl.comments import Comment
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NullObject,
    NumberObject,
    TextStringObject,
)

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
            z.writestr(f"word/{name}.xml", f"<x xmlns:w='w' xmlns:a='a' xmlns:mc='m'>{xml}</x>")
    return path


def test_a_pdf_with_text_is_read_as_text(tmp_path):
    got = readfile.read(make_pdf(tmp_path / "a.pdf", (CLAUSE, True), (CLAUSE, False)))
    assert got["scan"] == "" and got["text"].count("847 dollars") == 6 and "[page 2]" in got["text"]


def test_only_the_pages_that_are_pictures_are_looked_at(tmp_path):
    pages = [(CLAUSE, False)] * 30 + [("Envelope ID: 5F2A-11", True)]  # a stamp does not make a scan readable
    got = readfile.read(make_pdf(tmp_path / "a.pdf", *pages))
    assert len(PdfReader(io.BytesIO(base64.b64decode(got["scan"]))).pages) == 1
    assert "[page 31]\n(a picture: page 1 of the attached scan)" in got["text"]


@pytest.mark.parametrize("picture", [True, False])
def test_a_picture_counts_also_when_it_is_deep_in_forms(tmp_path, picture):
    make_pdf(tmp_path / "a.pdf", ("Short.", picture))
    w = PdfWriter(clone_from=tmp_path / "a.pdf")
    page, name = w.pages[0], NameObject
    for _ in range(2):  # the page becomes a form in a form
        form = DecodedStreamObject()
        form.set_data(b"q Q")
        form[name("/Subtype")], form[name("/Resources")] = name("/Form"), page["/Resources"]
        forms = DictionaryObject({name("/Fm1"): w._add_object(form)})
        page[name("/Resources")] = DictionaryObject({name("/XObject"): forms})
        form.get(name("/Resources")).get_object().get("/XObject", {}).update(
            {name("/Me"): w._add_object(form)}
        )
    w.write(tmp_path / "a.pdf")
    assert bool(readfile.read(tmp_path / "a.pdf")["scan"]) is picture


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


def test_a_note_in_a_word_file_says_what_it_belongs_to(tmp_path):
    xml = (
        "<w:p><w:t>Rent</w:t><w:footnoteReference w:id='2'/></w:p>"
        "<w:p><w:t>Deposit</w:t><w:footnoteReference w:id='1'/><w:commentReference w:id='0'/></w:p>"
    )
    notes = (
        "<w:footnote w:type='separator' w:id='-1'/>"
        "<w:footnote w:id='1'><w:p><w:t>900</w:t></w:p></w:footnote>"
        "<w:footnote w:id='2'><w:p><w:t>400</w:t></w:p></w:footnote>"
    )
    said = "<w:comment w:id='0'><w:p><w:t>Too much</w:t></w:p></w:comment>"
    text = readfile.read(zipped(tmp_path / "a.docx", document=xml, footnotes=notes, comments=said))["text"]
    assert "Rent[footnote 2] \nDeposit[footnote 1] [comment 0]\n" in text
    assert "[footnote 1] 900\n[footnote 2] 400" in text and "[comment 0] Too much" in text
    assert "-1" not in text


def test_what_was_deleted_in_a_word_table_is_left_out(tmp_path):
    def row(text, row="", cell=""):
        cell = f"<w:tcPr>{cell}</w:tcPr><w:p><w:t>{text}</w:t></w:p>"
        more = f"<w:tc><w:p><w:t>{text}2</w:t></w:p></w:tc>"
        return f"<w:tr><w:trPr>{row}</w:trPr><w:tc>{cell}</w:tc>{more}</w:tr>"

    xml = row("Rent") + row("Fee", row="<w:del/>") + row("Pets", cell="<w:cellDel/>") + row("Keys")
    text = readfile.read(zipped(tmp_path / "a.docx", document=f"<w:tbl>{xml}</w:tbl>"))["text"]
    assert "what was deleted" in text.split("\n")[0]
    assert text.split("\n")[1:] == ["Rent | Rent2 | ", "Pets2 | ", "Keys | Keys2 |"]


def test_numbers_in_an_equation_or_raised_are_not_run_together(tmp_path):
    over = "<w:f><w:num><w:r><w:t>100</w:t></w:r></w:num><w:den><w:r><w:t>4</w:t></w:r></w:den></w:f>"
    xml = (
        f"<w:p><w:r><w:t>Ratio: </w:t></w:r><w:oMath>{over}</w:oMath></w:p>"
        "<w:p><w:oMath><w:r><w:t>a=5</w:t></w:r></w:oMath></w:p><w:p><w:r><w:t>10</w:t></w:r>"
        "<w:r><w:rPr><w:vertAlign w:val='superscript'/></w:rPr><w:t>1</w:t></w:r>"
        "<w:r><w:rPr><w:vertAlign w:val='superscript'/></w:rPr><w:t>2</w:t></w:r>"
        "<w:r><w:t> m</w:t></w:r></w:p>"
    )
    text = readfile.read(zipped(tmp_path / "a.docx", document=xml))["text"]
    assert text.endswith("Ratio: (an equation, which is not read)\na=5\n10^(12) m")


def test_an_excel_file_becomes_csv(tmp_path):
    book = Workbook()
    book.active.title = "Sales"
    for row in (["Day", "Total"], [datetime(2027, 1, 4), 12.5], [None, None], [datetime(2027, 1, 5)]):
        book.active.append(row)
    book.create_sheet("Empty")
    book.save(tmp_path / "a.xlsx")
    assert readfile.read(tmp_path / "a.xlsx") == {
        "sheets": {"Sales": "Day,Total\n2027-01-04,12.5\n\n2027-01-05,\n"},
        "notes": "",
    }
    book.active["B5"] = "=SUM(B2:B4)"  # openpyxl works nothing out, so the total would be missing unseen
    book.save(tmp_path / "a.xlsx")
    assert "no result yet" in readfile.read(tmp_path / "a.xlsx")["error"]


def test_a_piece_becomes_a_word_file(tmp_path):
    table = "| Who | Pays |\n|---|---|\n| A\\|B | <5> |\n| C | last\\|"
    piece = f"# My lease: 2027\n\n**Rent** is 900.\n- one\n1. two\n\n{table}\nEnd\x00"
    (tmp_path / "a.docx").write_bytes(word.docx(piece))
    text = readfile.read(tmp_path / "a.docx")["text"]
    for part in (
        "My lease: 2027",
        "Rent is 900.",
        "\u2022 one",
        "1. two",
        "Who | Pays",
        "A|B | <5>",
        "C | last|",
        "End",
    ):
        assert part in text
    assert word.file_name(piece) == "My lease 2027.docx" and word.file_name("") == "Piece.docx"
    for split in (
        "sk-abcdefgh**ijklmnopqrstuvwx**",
        "sk-abcdefgh`ijklmnopqrstuvwx`",
        "sk-\x01abcdefg\x1chijklmnopqrstuv",
    ):
        assert word.file_name(f"# Use {split}") == "Use key hidden.docx"
        (tmp_path / "b.docx").write_bytes(word.docx(f"# Use {split}"))
        assert readfile.read(tmp_path / "b.docx")["text"].endswith("Use [key hidden]")


def test_one_wide_row_does_not_make_a_table_huge(tmp_path):
    (tmp_path / "a.docx").write_bytes(word.docx("|" + "x|" * 1000 + "\n" + "|y|\n" * 1000))
    with zipfile.ZipFile(tmp_path / "a.docx") as z:
        xml = z.read("word/document.xml").decode()
    assert xml.count("<w:tc>") == 2000 and xml.count('<w:gridAfter w:val="999"/>') == 1000


@pytest.mark.parametrize("name", ["a.PDF", "a.pdf"])
def test_the_ending_counts_in_any_case(tmp_path, name):
    assert "text" in readfile.read(make_pdf(tmp_path / name, (CLAUSE, False)))


def test_what_was_typed_into_a_form_is_read(tmp_path):
    make_pdf(tmp_path / "a.pdf", (CLAUSE, False))
    w = PdfWriter(clone_from=tmp_path / "a.pdf")
    name, text = NameObject, TextStringObject
    above = w._add_object(DictionaryObject({name("/T"): text("Rent"), name("/V"): text("SGD 4,200")}))
    card = {name("/T"): text("Card"), name("/FT"): name("/Btn"), name("/V"): name("/MasterCard")}
    card[name("/Opt")] = ArrayObject([text("MasterCard"), text("Visa")])
    group = w._add_object(DictionaryObject(card))
    kids = [
        {name("/Subtype"): name("/Widget"), name("/FT"): name("/Tx"), name("/Parent"): above},
        {
            name("/Subtype"): name("/Widget"),
            name("/FT"): name("/Btn"),
            name("/T"): text("Pets"),
            name("/AS"): name("/Yes"),
        },
        {
            name("/Subtype"): name("/Widget"),
            name("/FT"): name("/Btn"),
            name("/T"): text("Smoking"),
            name("/AS"): name("/Off"),
        },
        {name("/Subtype"): name("/Widget"), name("/Parent"): group, name("/AS"): name("/MasterCard")},
        {name("/Subtype"): name("/Widget"), name("/Parent"): group, name("/AS"): name("/1")},
        {name("/Subtype"): name("/Widget"), name("/T"): text("Plan"), name("/Parent"): group},
        {name("/Subtype"): name("/Widget"), name("/FT"): name("/Btn"), name("/T"): text("Print")},
        {name("/Subtype"): name("/FreeText"), name("/Contents"): text("not before May")},
    ]
    notes = ArrayObject([NullObject(), *(w._add_object(DictionaryObject(k)) for k in kids)])
    w.pages[0][name("/Annots")] = w._add_object(notes)  # most programs write a reference
    w.write(tmp_path / "a.pdf")
    got = readfile.read(tmp_path / "a.pdf")["text"]
    assert got.endswith(
        "Rent: SGD 4,200\nPets: ticked (Yes)\nCard: ticked (MasterCard)\n"
        "Card: ticked (Visa)\nPlan: ticked (MasterCard)\nnote: not before May"
    )


def test_a_picture_on_a_page_of_text_is_mentioned(tmp_path):
    assert "also has a picture" in readfile.read(make_pdf(tmp_path / "a.pdf", (CLAUSE, True)))["text"]
    assert "also has a picture" not in readfile.read(make_pdf(tmp_path / "b.pdf", (CLAUSE, False)))["text"]


def test_word_headers_and_footers_count_and_so_does_odd_spacing(tmp_path):
    parts = {
        "document": "<w:p><w:t\n xml:space='preserve'>Rent: 900</w:t></w:p>",
        "header1": "<w:t>Draft</w:t>",
        "header2": "<w:t>Draft</w:t>",
        "footer1": "<w:t>Guarantee: unlimited liability</w:t>",
    }
    text = readfile.read(zipped(tmp_path / "a.docx", **parts))["text"]
    assert "Rent: 900" in text and "[footer]\nGuarantee: unlimited liability" in text
    assert text.count("Draft") == 1


@pytest.mark.parametrize(("cell", "fine"), [("<v>5</v>", True), ("<v></v>", False), ("", False)])
def test_one_formula_without_a_result_is_enough_to_refuse(tmp_path, cell, fine):
    rows = f"<c><f>A1</f><v>3</v></c><c t='str'><f>A2</f><v></v></c><c><f>A3</f>{cell}</c>"
    with zipfile.ZipFile(tmp_path / "a.xlsx", "w") as z:
        z.writestr("s.XML", f"<worksheet><row>{rows}</row></worksheet>")
        assert readfile._worked_out(z, "s.XML") is fine


def test_code_and_empty_first_cells_stay_as_they_are(tmp_path):
    piece = "# Code\n```js\n  return `**a**`\n```\n|Account|May|\n|---|---|\n||10|"
    (tmp_path / "a.docx").write_bytes(word.docx(piece))
    text = readfile.read(tmp_path / "a.docx")["text"]
    assert "  return `**a**`\n" in text and "Account | May | \n | 10 |" in text


def test_a_text_formula_without_any_result_is_refused(tmp_path):
    with zipfile.ZipFile(tmp_path / "a.xlsx", "w") as z:
        z.writestr("s.xml", "<worksheet><row><c t='str'><f>A1</f></c></row></worksheet>")
        assert not readfile._worked_out(z, "s.xml")


def test_what_is_beside_the_cells_of_a_sheet_is_told(tmp_path):
    book = Workbook()
    book.active.title = "Costs"
    book.active["B2"] = 900
    book.active["B2"].comment = Comment("tax not included", "Sam")
    book.active.add_chart(BarChart(), "D2")
    book.create_sheet("More")["A1"] = 1
    book.save(tmp_path / "a.xlsx")
    got = readfile.read(tmp_path / "a.xlsx")
    assert (
        "Costs, comment at B2: tax not included" in got["notes"]
        and "charts that are not read: 1" in got["notes"]
    )
    assert "tax" not in got["sheets"]["Costs"] and "More" not in got["notes"]


def test_a_text_box_and_an_answer_to_a_comment_are_told(tmp_path):
    link = "<r Type='x/{}' Target='{}'/>"
    links = link.format("drawing", "../d.xml") + link.format("threadedComment", "/xl/t.xml")
    with zipfile.ZipFile(tmp_path / "a.xlsx", "w") as z:
        z.writestr("xl/worksheets/_rels/s.xml.rels", f"<x>{links}</x>")
        z.writestr("xl/d.xml", "<x><sp><p><t>Only</t></p><p><t>until May</t></p></sp></x>")
        z.writestr("xl/t.xml", "<x><threadedComment ref='C3'><text>No.</text></threadedComment></x>")
        assert readfile._beside(z, "xl/worksheets/s.xml") == [
            "text box: Only until May",
            "comment at C3: No.",
        ]


def test_a_file_put_inside_a_word_file_is_refused_and_diagrams_are_read(tmp_path):
    whole = "<w:p><w:t>Rent: 900</w:t></w:p>"
    got = readfile.read(zipped(tmp_path / "a.docx", document=whole + "<w:altChunk/>"))
    assert "another file put inside" in got["error"]
    parts = {
        "document": whole,
        "diagrams/data1": "<a:t>Sign first</a:t>",
        "charts/chart1": "<a:v>May</a:v><a:v>7</a:v>",
    }
    text = readfile.read(zipped(tmp_path / "b.docx", **parts))["text"]
    assert "[data]\nSign first" in text and "[chart]\nMay 7" in text


@pytest.mark.parametrize("end", ["\n```", ""])
def test_a_table_right_before_code_stays_before_it(tmp_path, end):
    (tmp_path / "a.docx").write_bytes(word.docx("| Who |\n|---|\n```\n| code" + end))
    text = readfile.read(tmp_path / "a.docx")["text"]
    assert text.index("Who") < text.index("| code")


@pytest.mark.parametrize(
    "held", ["<w:object><OLEObject/></w:object>", "<mc:Fallback><OLEObject/></mc:Fallback>"]
)
def test_a_file_shown_inside_a_word_file_is_named_as_missing(tmp_path, held):
    whole = f"<w:p><w:t>Rent: 900</w:t></w:p>{held}"
    text = readfile.read(zipped(tmp_path / "a.docx", document=whole))["text"]
    assert "Rent: 900" in text and "any other file put inside it" in text


def test_a_row_of_dashes_is_kept(tmp_path):
    (tmp_path / "a.docx").write_bytes(word.docx("|A|B|\n|---|---|\n|-|-|\n|x|y|"))
    assert "A | B | \n- | - | \nx | y |" in readfile.read(tmp_path / "a.docx")["text"]


def test_a_file_attached_to_a_pdf_is_named_as_missing(tmp_path):
    w = PdfWriter(clone_from=make_pdf(tmp_path / "a.pdf", (CLAUSE, False)))
    w.add_attachment("schedule.txt", b"Fees")
    w.write(tmp_path / "a.pdf")
    assert "files that are attached to this PDF" in readfile.read(tmp_path / "a.pdf")["text"]
    assert "attached" not in readfile.read(make_pdf(tmp_path / "b.pdf", (CLAUSE, False)))["text"]


def test_old_form_fields_and_signs_in_word_are_read(tmp_path):
    def box(inside):
        return f"<w:checkBox>{inside}</w:checkBox>"

    xml = (
        f"<w:p><w:t>One </w:t>{box("<w:default w:val='1'/><w:checked w:val='0'/>")}</w:p>"
        f"<w:p><w:t>Two </w:t>{box('<w:checked/>')}</w:p>"
        f"<w:p><w:t>Three </w:t>{box("<w:default w:val='1'/>")}</w:p>"
        "<w:p><w:t>Four </w:t><w:sym w:font='Wingdings' w:char='F0FE'/></w:p>"
        "<w:p><w:t>Six </w:t><w:sym w:font='Symbol' w:char='F0A8'/></w:p>"
        "<w:p><w:t>Five </w:t><w:ddList><w:result w:val='1'/><w:listEntry w:val='A'/>"
        "<w:listEntry w:val='B'/></w:ddList></w:p>"
    )
    text = readfile.read(zipped(tmp_path / "a.docx", document=xml))["text"]
    assert [x.strip() for x in text.splitlines()[1:]] == [
        "One [ ]",
        "Two [x]",
        "Three [x]",
        "Four [x]",
        "Six (a sign)",
        "Five B",
    ]


def test_a_sheet_that_is_only_a_chart_is_told(tmp_path):
    book = Workbook()
    book.active["A1"] = 1
    book.create_chartsheet("Trend").add_chart(BarChart())
    book.save(tmp_path / "a.xlsx")
    assert "such as a chart, that are not read: 1" in readfile.read(tmp_path / "a.xlsx")["notes"]


def test_stars_in_code_are_no_bold(tmp_path):
    (tmp_path / "a.docx").write_bytes(word.docx("Use `**/*.py` and `**/*.txt`, **not `x`**."))
    assert "Use **/*.py and **/*.txt, not x." in readfile.read(tmp_path / "a.docx")["text"]


def test_many_open_brackets_take_no_time(tmp_path):
    begun = time.perf_counter()
    piece = "[" * 60_000 + "\n\n" + "[a](https://b" * 3000 + "\n\n[law](https://a.b/c)"
    (tmp_path / "a.docx").write_bytes(word.docx(piece))
    assert time.perf_counter() - begun < 2
    assert "law (https://a.b/c)" in readfile.read(tmp_path / "a.docx")["text"]


def test_rows_keep_their_numbers(tmp_path):
    book = Workbook()
    book.active["B3"] = 900
    book.active["B9"].number_format = "0"  # empty, but there
    book.save(tmp_path / "a.xlsx")
    assert readfile.read(tmp_path / "a.xlsx")["sheets"] == {"Sheet": "\n\n,900\n"}
    book.active["A200000"] = 1
    book.save(tmp_path / "a.xlsx")
    assert readfile.read(tmp_path / "a.xlsx") == {"error": readfile.LONG}


@pytest.mark.parametrize("split", ["**sk-**{}", "sk-`{}`", "sk-\x01{}", "| sk-**{}** |", "x`**`**sk-**{}"])
def test_a_key_that_marks_took_apart_is_hidden(tmp_path, split):
    letters = "abcdefghijklmnopqrstuv"
    (tmp_path / "a.docx").write_bytes(word.docx("Use " + split.format(letters)))
    text = readfile.read(tmp_path / "a.docx")["text"]
    assert letters not in text and "[key hidden]" in text
