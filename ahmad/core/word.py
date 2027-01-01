"""A written piece (Markdown) as a Word file, standard library only: what does not fit in one text message is
sent to the owner as a file they can open and pass on."""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from ahmad.brains import hide_keys

_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_TYPES = (
    f'{_HEAD}<Types xmlns="{_PACKAGE}/content-types">'
    f'<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    f'<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument'
    f'.wordprocessingml.document.main+xml"/></Types>'
)
_RELS = (
    f'{_HEAD}<Relationships xmlns="{_PACKAGE}/relationships"><Relationship Id="r1" Type="http://schemas'
    f'.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
    f"</Relationships>"
)
_BORDER = "".join(
    f'<w:{side} w:val="single" w:sz="4" w:color="999999"/>'
    for side in ("top", "left", "bottom", "right", "insideH", "insideV")
)
_SIZES = {1: 36, 2: 28, 3: 24}  # half points
_LINK = re.compile(r"\[([^\[\]]+)\]\((https?://[^)\s]{1,2000})\)")  # bounded: many a "[" is no link
_NO_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def _runs(text: str, bold: bool = False, size: int = 0) -> str:
    code = re.findall(r"`([^`]+)`", text)
    # code is set aside first, so that a star in it is no bold. docx() took every \0 out of the piece
    text = re.sub(r"`[^`]+`", "\0", text)
    parts = re.split(r"\*\*(.+?)\*\*", _LINK.sub(r"\1 (\2)", text))
    parts = [re.sub("\0", lambda _: code.pop(0), part) for part in parts]
    shown = "".join(parts)
    if (safe := hide_keys(shown)) != shown:  # a key can be whole only once the marks in it are gone
        parts = [safe]
    out = []
    for i, part in enumerate(parts):
        if part:
            style = ("<w:b/>" if bold or i % 2 else "") + (f'<w:sz w:val="{size}"/>' if size else "")
            out.append(f'<w:r><w:rPr>{style}</w:rPr><w:t xml:space="preserve">{escape(part)}</w:t></w:r>')
    return "".join(out)


def _paragraph(text: str, indent: int = 0, **style) -> str:
    left = f'<w:ind w:left="{indent}" w:hanging="280"/>' if indent else ""
    return f'<w:p><w:pPr><w:spacing w:after="120"/>{left}</w:pPr>{_runs(text, **style)}</w:p>'


def _table(rows: list[str]) -> str:
    cells = [
        [
            c.strip().replace(r"\|", "|")
            for c in re.split(r"(?<!\\)\|", re.sub(r"^\||(?<!\\)\|$", "", r.strip()))
        ]
        for r in rows
    ]
    if len(cells) > 1 and all(re.fullmatch(r":?-+:?", c) for c in cells[1]):  # the line under the head
        del cells[1]
    wide = max(map(len, cells), default=0)
    body = "".join(
        # what a short row lacks is counted, not filled up: one wide row would make millions of empty cells
        f'<w:tr><w:trPr><w:gridAfter w:val="{wide - len(r)}"/></w:trPr>'
        + "".join(f"<w:tc><w:p>{_runs(c, bold=not i)}</w:p></w:tc>" for c in r)
        + "</w:tr>"
        for i, r in enumerate(cells)
    )
    # Word wants a paragraph between a table and what follows
    look = f"<w:tblPr><w:tblBorders>{_BORDER}</w:tblBorders></w:tblPr>"
    grid = f"<w:tblGrid>{'<w:gridCol/>' * wide}</w:tblGrid>"
    return f"<w:tbl>{look}{grid}{body}</w:tbl><w:p/>" if wide else ""


def file_name(piece: str) -> str:
    """After its title, as a file can be called anywhere."""
    piece = _NO_XML.sub("", piece).strip()  # first: some of these signs end a line, or split a key
    title = piece.splitlines()[0].lstrip("# ") if piece else ""
    title = hide_keys(re.sub(r"[*`]", "", _LINK.sub(r"\1", title)))  # marks can split a key too
    return f"{' '.join(re.sub(r'[^\w -]', ' ', title).split())[:60].strip() or 'Piece'}.docx"


def docx(piece: str) -> bytes:
    body, rows, code = [], [], False
    for line in [*hide_keys(_NO_XML.sub("", piece)).splitlines(), ""]:
        if rows and not line.lstrip().startswith("|"):
            body.append(_table(rows))
            rows = []
        if line.lstrip().startswith("```"):
            code = not code
            continue
        if code:  # as it is: spaces, stars and all
            font = '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas"/>'
            words = f'<w:t xml:space="preserve">{escape(line.expandtabs(4))}</w:t>'
            body.append(f"<w:p><w:r><w:rPr>{font}</w:rPr>{words}</w:r></w:p>")
            continue
        if line.lstrip().startswith("|"):
            rows.append(line)
            continue
        if m := re.match(r"(#{1,6})\s+(.+)", line):
            body.append(_paragraph(m[2], bold=True, size=_SIZES.get(len(m[1]), 22)))
        elif m := re.match(r"(\s*)([-*]|\d+[.)])\s+(.+)", line):
            mark = "\u2022" if m[2] in "-*" else m[2]
            body.append(_paragraph(f"{mark} {m[3]}", indent=360 + 180 * len(m[1])))
        elif line.strip():
            body.append(_paragraph(line.strip()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _TYPES)
        z.writestr("_rels/.rels", _RELS)
        z.writestr(
            "word/document.xml", f"{_HEAD}<w:document {_NS}><w:body>{''.join(body)}</w:body></w:document>"
        )
    return out.getvalue()
