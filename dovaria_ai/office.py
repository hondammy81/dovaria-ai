"""Office documents and self-contained HTML apps for Dovaria AI.

Stdlib only. Writers emit real OOXML packages (xlsx / pptx / docx) built
by hand as zip archives of XML parts. The reader extracts text from those
three formats through zip + XML with hard caps against zip bombs, and
``extract_pdf_text`` pulls text out of simple PDFs (FlateDecode or plain
content streams, literal / hex strings, Tj / TJ operators).

Nothing here executes document content: XML with a DOCTYPE is refused,
formulas are written as plain text, and HTML output escapes everything.
"""
from __future__ import annotations

import html
import io
import json
import math
import posixpath
import re
import unicodedata
import zipfile
import zlib
from datetime import datetime, timezone
from hashlib import sha256
from typing import Any, Iterable, Sequence
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as _xml_escape

__all__ = [
    "make_xlsx", "make_pptx", "make_docx",
    "read_office", "extract_pdf_text", "make_html_app",
    "MAX_OFFICE_BYTES", "MAX_ZIP_ENTRIES", "MAX_UNCOMPRESSED_BYTES",
    "MAX_ENTRY_BYTES", "MAX_PDF_BYTES",
]

# --- Safety caps (read path) -------------------------------------------------
MAX_OFFICE_BYTES = 20_000_000        # compressed upload size
MAX_ZIP_ENTRIES = 1_000              # parts in the package
MAX_UNCOMPRESSED_BYTES = 64_000_000  # declared total, all parts
MAX_ENTRY_BYTES = 32_000_000         # declared size of any single part
MAX_XML_BYTES = 32_000_000           # bytes fed to the XML parser
MAX_PDF_BYTES = 20_000_000
MAX_PDF_STREAM_BYTES = 16_000_000    # decompressed, per stream
MAX_PDF_TOTAL_STREAM_BYTES = 32_000_000
MAX_TEXT_CHARS = 2_000_000

_XML_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_NS = {
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ct": "http://schemas.openxmlformats.org/package/2006/content-types",
    "dc": "http://purl.org/dc/elements/1.1/",
    "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
    "dcterms": "http://purl.org/dc/terms/",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance",
}
_REL = {
    "officeDocument": _NS["r"] + "/officeDocument",
    "core": "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties",
    "extended": _NS["r"] + "/extended-properties",
    "worksheet": _NS["r"] + "/worksheet",
    "styles": _NS["r"] + "/styles",
    "slide": _NS["r"] + "/slide",
    "slideMaster": _NS["r"] + "/slideMaster",
    "slideLayout": _NS["r"] + "/slideLayout",
    "theme": _NS["r"] + "/theme",
}
_CT = "application/vnd.openxmlformats-officedocument."
_CT_CORE = "application/vnd.openxmlformats-package.core-properties+xml"


# --- Small helpers -----------------------------------------------------------

def _clean(value: Any) -> str:
    """Stringify and drop characters XML 1.0 cannot carry."""
    text = "" if value is None else str(value)
    text = text.encode("utf-8", "replace").decode("utf-8")
    return "".join(
        ch for ch in text
        if ch in "\t\n\r" or (ord(ch) >= 0x20 and ord(ch) != 0x7F)
    )


def _esc(value: Any) -> str:
    return _xml_escape(_clean(value), {'"': "&quot;"})


def _zip(parts: Sequence[tuple[str, str]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in parts:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, text.encode("utf-8"))
    return buf.getvalue()


def _content_types(overrides: Sequence[tuple[str, str]]) -> str:
    items = "".join(
        f'<Override PartName="/{name}" ContentType="{ctype}"/>'
        for name, ctype in overrides
    )
    return (
        _XML_DECL
        + f'<Types xmlns="{_NS["ct"]}">'
        + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        + '<Default Extension="xml" ContentType="application/xml"/>'
        + items + "</Types>"
    )


def _rels(items: Sequence[tuple[str, str, str]]) -> str:
    body = "".join(
        f'<Relationship Id="{rid}" Type="{rtype}" Target="{_esc(target)}"/>'
        for rid, rtype, target in items
    )
    return _XML_DECL + f'<Relationships xmlns="{_NS["rel"]}">{body}</Relationships>'


def _root_rels(main_part: str) -> str:
    return _rels([
        ("rId1", _REL["officeDocument"], main_part),
        ("rId2", _REL["core"], "docProps/core.xml"),
        ("rId3", _REL["extended"], "docProps/app.xml"),
    ])


def _core_props(title: str) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        _XML_DECL
        + f'<cp:coreProperties xmlns:cp="{_NS["cp"]}" xmlns:dc="{_NS["dc"]}" '
        + f'xmlns:dcterms="{_NS["dcterms"]}" xmlns:xsi="{_NS["xsi"]}">'
        + f"<dc:title>{_esc(title)}</dc:title>"
        + "<dc:creator>Dovaria AI</dc:creator>"
        + "<cp:lastModifiedBy>Dovaria AI</cp:lastModifiedBy>"
        + f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
        + f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
        + "</cp:coreProperties>"
    )


def _app_props(application: str, extra: str = "") -> str:
    return (
        _XML_DECL
        + '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        + 'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        + f"<Application>{_esc(application)}</Application>{extra}</Properties>"
    )


# --- XLSX --------------------------------------------------------------------

def _sheet_name(title: str) -> str:
    name = re.sub(r"[\[\]:*?/\\]", " ", _clean(title)).strip().strip("'")
    return (name[:31].strip() or "Sheet1")


def _col_letters(index: int) -> str:
    letters = ""
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def make_xlsx(title: str, rows: Iterable[Iterable[Any]]) -> bytes:
    """A one-sheet workbook. ``title`` names the sheet; first row is bold.

    Cells may be str / int / float / bool / None; anything else is written
    as its text. Strings starting with ``=`` stay text, never formulas.
    """
    title = _clean(title) or "Workbook"
    data = [list(row) if not isinstance(row, (str, bytes)) else [row]
            for row in (rows or [])]
    width = max((len(row) for row in data), default=0)

    widths = []
    for col in range(width):
        longest = max((len(_clean(row[col])) for row in data if col < len(row)),
                      default=0)
        widths.append(min(42, max(10, longest + 2)))
    cols = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(widths)
    )

    row_xml = []
    for r, row in enumerate(data, start=1):
        cells = []
        for c, value in enumerate(row):
            ref = f"{_col_letters(c)}{r}"
            style = ' s="1"' if r == 1 else ""
            if value is None or value == "":
                continue
            if isinstance(value, bool):
                cells.append(f'<c r="{ref}"{style} t="b"><v>{1 if value else 0}</v></c>')
            elif isinstance(value, (int, float)) and math.isfinite(float(value)):
                num = repr(value) if isinstance(value, float) else str(value)
                cells.append(f'<c r="{ref}"{style}><v>{num}</v></c>')
            else:
                cells.append(
                    f'<c r="{ref}"{style} t="inlineStr"><is>'
                    f'<t xml:space="preserve">{_esc(value)}</t></is></c>'
                )
        row_xml.append(f'<row r="{r}">{"".join(cells)}</row>')

    last = f"{_col_letters(width - 1)}{len(data)}" if width and data else "A1"
    sheet = (
        _XML_DECL
        + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        + f'xmlns:r="{_NS["r"]}">'
        + f'<dimension ref="A1:{last}"/>'
        + '<sheetViews><sheetView workbookViewId="0">'
        + '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        + '<selection pane="bottomLeft" activeCell="A2" sqref="A2"/>'
        + "</sheetView></sheetViews>"
        + '<sheetFormatPr defaultRowHeight="15"/>'
        + (f"<cols>{cols}</cols>" if cols else "")
        + f'<sheetData>{"".join(row_xml)}</sheetData>'
        + '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" '
        + 'header="0.3" footer="0.3"/></worksheet>'
    )
    workbook = (
        _XML_DECL
        + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        + f'xmlns:r="{_NS["r"]}">'
        + '<workbookPr/><bookViews><workbookView xWindow="0" yWindow="0" '
        + 'windowWidth="16384" windowHeight="8192"/></bookViews>'
        + f'<sheets><sheet name="{_esc(_sheet_name(title))}" sheetId="1" r:id="rId1"/></sheets>'
        + '<calcPr calcId="124519"/></workbook>'
    )
    styles = (
        _XML_DECL
        + '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        + '<fonts count="2">'
        + '<font><sz val="11"/><color theme="1"/><name val="Calibri"/><family val="2"/></font>'
        + '<font><b/><sz val="11"/><color theme="1"/><name val="Calibri"/><family val="2"/></font>'
        + "</fonts>"
        + '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        + '<fill><patternFill patternType="gray125"/></fill></fills>'
        + '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        + '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        + '<cellXfs count="2">'
        + '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        + '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1">'
        + '<alignment wrapText="1" vertical="center"/></xf></cellXfs>'
        + '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
        + "</styleSheet>"
    )
    return _zip([
        ("[Content_Types].xml", _content_types([
            ("xl/workbook.xml", _CT + "spreadsheetml.sheet.main+xml"),
            ("xl/worksheets/sheet1.xml", _CT + "spreadsheetml.worksheet+xml"),
            ("xl/styles.xml", _CT + "spreadsheetml.styles+xml"),
            ("docProps/core.xml", _CT_CORE),
            ("docProps/app.xml", _CT + "extended-properties+xml"),
        ])),
        ("_rels/.rels", _root_rels("xl/workbook.xml")),
        ("docProps/core.xml", _core_props(title)),
        ("docProps/app.xml", _app_props("Dovaria AI")),
        ("xl/workbook.xml", workbook),
        ("xl/_rels/workbook.xml.rels", _rels([
            ("rId1", _REL["worksheet"], "worksheets/sheet1.xml"),
            ("rId2", _REL["styles"], "styles.xml"),
        ])),
        ("xl/worksheets/sheet1.xml", sheet),
        ("xl/styles.xml", styles),
    ])


# --- DOCX --------------------------------------------------------------------

def _docx_paragraph(text: str, style: str | None = None) -> str:
    ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
    runs = []
    for i, line in enumerate(_clean(text).split("\n")):
        if i:
            runs.append("<w:r><w:br/></w:r>")
        if line:
            runs.append(
                f'<w:r><w:t xml:space="preserve">{_esc(line)}</w:t></w:r>')
    return f"<w:p>{ppr}{''.join(runs)}</w:p>"


def make_docx(title: str, content: str) -> bytes:
    """A Word document: title, then content paragraphs.

    Lines starting ``# `` / ``## `` / ``### `` become headings, ``> `` a
    quote, and ``- `` / ``* `` a bulleted line. Blank lines separate
    paragraphs.
    """
    title = _clean(title) or "Untitled"
    if isinstance(content, (list, tuple)):
        content = "\n\n".join(_clean(part) for part in content)
    paras = [_docx_paragraph(title, "Title")]
    for block in re.split(r"\n\s*\n", _clean(content)):
        block = block.strip("\n")
        if not block.strip():
            continue
        for line in block.split("\n"):
            line = line.rstrip()
            if not line.strip():
                continue
            if line.startswith("### "):
                paras.append(_docx_paragraph(line[4:], "Heading3"))
            elif line.startswith("## "):
                paras.append(_docx_paragraph(line[3:], "Heading2"))
            elif line.startswith("# "):
                paras.append(_docx_paragraph(line[2:], "Heading1"))
            elif line.startswith("> "):
                paras.append(_docx_paragraph(line[2:], "Quote"))
            elif re.match(r"^\s*[-*]\s+", line):
                text = re.sub(r"^\s*[-*]\s+", "", line)
                paras.append(_docx_paragraph(f"•  {text}"))
            else:
                paras.append(_docx_paragraph(line))

    document = (
        _XML_DECL
        + '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        + f'xmlns:r="{_NS["r"]}"><w:body>'
        + "".join(paras)
        + "<w:sectPr><w:pgSz w:w=\"12240\" w:h=\"15840\"/>"
        + '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        + 'w:header="720" w:footer="720" w:gutter="0"/>'
        + '<w:cols w:space="720"/><w:docGrid w:linePitch="360"/></w:sectPr>'
        + "</w:body></w:document>"
    )

    def style(style_id: str, name: str, size: int, bold: bool = False,
              color: str | None = None, italic: bool = False,
              before: int = 0, after: int = 160, based: str | None = "Normal",
              default: bool = False) -> str:
        rpr = '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/>'
        if bold:
            rpr += "<w:b/>"
        if italic:
            rpr += "<w:i/>"
        if color:
            rpr += f'<w:color w:val="{color}"/>'
        rpr += f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>'
        attrs = f'w:type="paragraph" w:styleId="{style_id}"'
        if default:
            attrs += ' w:default="1"'
        based_xml = f'<w:basedOn w:val="{based}"/>' if based else ""
        return (
            f"<w:style {attrs}><w:name w:val=\"{name}\"/>{based_xml}"
            + '<w:next w:val="Normal"/><w:qFormat/>'
            + f'<w:pPr><w:spacing w:before="{before}" w:after="{after}" '
            + 'w:line="276" w:lineRule="auto"/></w:pPr>'
            + f"<w:rPr>{rpr}</w:rPr></w:style>"
        )

    styles = (
        _XML_DECL
        + '<w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        + "<w:docDefaults><w:rPrDefault><w:rPr>"
        + '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Calibri"/>'
        + '<w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US"/>'
        + "</w:rPr></w:rPrDefault>"
        + '<w:pPrDefault><w:pPr><w:spacing w:after="160" w:line="276" '
        + 'w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
        + style("Normal", "Normal", 22, based=None, default=True)
        + style("Title", "Title", 56, bold=True, color="1F3864", after=240)
        + style("Heading1", "heading 1", 32, bold=True, color="1F3864",
                before=320, after=120)
        + style("Heading2", "heading 2", 26, bold=True, color="2E5496",
                before=240, after=100)
        + style("Heading3", "heading 3", 24, bold=True, color="2E5496",
                before=200, after=80)
        + style("Quote", "Quote", 22, italic=True, color="404040")
        + "</w:styles>"
    )
    return _zip([
        ("[Content_Types].xml", _content_types([
            ("word/document.xml", _CT + "wordprocessingml.document.main+xml"),
            ("word/styles.xml", _CT + "wordprocessingml.styles+xml"),
            ("docProps/core.xml", _CT_CORE),
            ("docProps/app.xml", _CT + "extended-properties+xml"),
        ])),
        ("_rels/.rels", _root_rels("word/document.xml")),
        ("docProps/core.xml", _core_props(title)),
        ("docProps/app.xml", _app_props("Dovaria AI")),
        ("word/document.xml", document),
        ("word/_rels/document.xml.rels", _rels([
            ("rId1", _REL["styles"], "styles.xml"),
        ])),
        ("word/styles.xml", styles),
    ])


# --- PPTX --------------------------------------------------------------------

_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _pptx_text_body(lines: Sequence[str], size: int, bold: bool,
                    bullets: bool) -> str:
    paras = []
    for line in lines or [""]:
        indent = len(line) - len(line.lstrip(" "))
        level = min(4, indent // 2)
        text = line.strip()
        if bullets:
            text = re.sub(r"^[-*•]\s+", "", text)
        ppr = f'<a:pPr lvl="{level}"><a:spcAft><a:spcPts val="600"/></a:spcAft>'
        if bullets and text:
            ppr += '<a:buChar char="•"/>'
        elif bullets:
            ppr += "<a:buNone/>"
        bold_attr = ' b="1"' if bold else ""
        ppr += f'<a:defRPr sz="{size}"{bold_attr}/></a:pPr>'
        run = ""
        if text:
            run = (f'<a:r><a:rPr lang="en-US" sz="{size}"'
                   f'{bold_attr} dirty="0">'
                   '<a:solidFill><a:srgbClr val="1A1A2E"/></a:solidFill>'
                   '<a:latin typeface="Calibri"/></a:rPr>'
                   f"<a:t>{_esc(text)}</a:t></a:r>")
        paras.append(f"<a:p>{ppr}{run}<a:endParaRPr lang=\"en-US\" sz=\"{size}\"/></a:p>")
    return ('<p:txBody><a:bodyPr wrap="square"><a:normAutofit/></a:bodyPr>'
            f'<a:lstStyle/>{"".join(paras)}</p:txBody>')


def _pptx_shape(shape_id: int, name: str, ph_type: str, idx: int | None,
                x: int, y: int, cx: int, cy: int, body: str) -> str:
    idx_attr = f' idx="{idx}"' if idx is not None else ""
    return (
        "<p:sp><p:nvSpPr>"
        f'<p:cNvPr id="{shape_id}" name="{_esc(name)}"/>'
        "<p:cNvSpPr><a:spLocks noGrp=\"1\"/></p:cNvSpPr>"
        f'<p:nvPr><p:ph type="{ph_type}"{idx_attr}/></p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f"{body}</p:sp>"
    )


def _pptx_sp_tree(shapes: str) -> str:
    return (
        "<p:spTree><p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/>"
        "<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>"
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f"{shapes}</p:spTree>"
    )


def _pptx_placeholders() -> str:
    empty_title = _pptx_text_body([""], 3200, True, False)
    empty_body = _pptx_text_body([""], 1800, False, True)
    return (
        _pptx_shape(2, "Title Placeholder", "title", None,
                    457200, 274638, 11277600, 1143000, empty_title)
        + _pptx_shape(3, "Content Placeholder", "body", 1,
                      457200, 1600200, 11277600, 4521200, empty_body)
    )


def _pptx_theme() -> str:
    return (
        _XML_DECL
        + f'<a:theme xmlns:a="{_A_NS}" name="Dovaria"><a:themeElements>'
        + '<a:clrScheme name="Dovaria">'
        + '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
        + '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
        + '<a:dk2><a:srgbClr val="1F3864"/></a:dk2>'
        + '<a:lt2><a:srgbClr val="D9E2F3"/></a:lt2>'
        + '<a:accent1><a:srgbClr val="2E75B6"/></a:accent1>'
        + '<a:accent2><a:srgbClr val="ED7D31"/></a:accent2>'
        + '<a:accent3><a:srgbClr val="A5A5A5"/></a:accent3>'
        + '<a:accent4><a:srgbClr val="FFC000"/></a:accent4>'
        + '<a:accent5><a:srgbClr val="5B9BD5"/></a:accent5>'
        + '<a:accent6><a:srgbClr val="70AD47"/></a:accent6>'
        + '<a:hlink><a:srgbClr val="0563C1"/></a:hlink>'
        + '<a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme>'
        + '<a:fontScheme name="Dovaria">'
        + '<a:majorFont><a:latin typeface="Calibri Light"/><a:ea typeface=""/>'
        + '<a:cs typeface=""/></a:majorFont>'
        + '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/>'
        + '<a:cs typeface=""/></a:minorFont></a:fontScheme>'
        + "<a:fmtScheme name=\"Dovaria\">"
        + "<a:fillStyleLst>"
        + '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        + '<a:solidFill><a:schemeClr val="phClr"><a:tint val="80000"/></a:schemeClr></a:solidFill>'
        + '<a:solidFill><a:schemeClr val="phClr"><a:shade val="80000"/></a:schemeClr></a:solidFill>'
        + "</a:fillStyleLst><a:lnStyleLst>"
        + '<a:ln w="9525" cap="flat" cmpd="sng" algn="ctr"><a:solidFill>'
        + '<a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
        + '<a:ln w="25400" cap="flat" cmpd="sng" algn="ctr"><a:solidFill>'
        + '<a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
        + '<a:ln w="38100" cap="flat" cmpd="sng" algn="ctr"><a:solidFill>'
        + '<a:schemeClr val="phClr"/></a:solidFill><a:prstDash val="solid"/></a:ln>'
        + "</a:lnStyleLst><a:effectStyleLst>"
        + "<a:effectStyle><a:effectLst/></a:effectStyle>"
        + "<a:effectStyle><a:effectLst/></a:effectStyle>"
        + "<a:effectStyle><a:effectLst/></a:effectStyle>"
        + "</a:effectStyleLst><a:bgFillStyleLst>"
        + '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        + '<a:solidFill><a:schemeClr val="phClr"><a:tint val="95000"/></a:schemeClr></a:solidFill>'
        + '<a:solidFill><a:schemeClr val="phClr"><a:tint val="90000"/></a:schemeClr></a:solidFill>'
        + "</a:bgFillStyleLst></a:fmtScheme>"
        + "</a:themeElements></a:theme>"
    )


def _pptx_master() -> str:
    tx_styles = ""
    for tag, size in (("titleStyle", 3200), ("bodyStyle", 1800),
                      ("otherStyle", 1800)):
        tx_styles += (
            f"<p:{tag}><a:lvl1pPr algn=\"l\"><a:defRPr sz=\"{size}\">"
            '<a:solidFill><a:schemeClr val="tx1"/></a:solidFill>'
            '<a:latin typeface="+mn-lt"/></a:defRPr></a:lvl1pPr>'
            f"</p:{tag}>"
        )
    return (
        _XML_DECL
        + f'<p:sldMaster xmlns:p="{_P_NS}" xmlns:a="{_A_NS}" xmlns:r="{_NS["r"]}">'
        + '<p:cSld name="Dovaria Master"><p:bg><p:bgPr>'
        + '<a:solidFill><a:schemeClr val="bg1"/></a:solidFill><a:effectLst/>'
        + "</p:bgPr></p:bg>"
        + _pptx_sp_tree(_pptx_placeholders())
        + "</p:cSld>"
        + '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" '
        + 'accent2="accent2" accent3="accent3" accent4="accent4" '
        + 'accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        + '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        + f"<p:txStyles>{tx_styles}</p:txStyles></p:sldMaster>"
    )


def _pptx_layout() -> str:
    return (
        _XML_DECL
        + f'<p:sldLayout xmlns:p="{_P_NS}" xmlns:a="{_A_NS}" xmlns:r="{_NS["r"]}" '
        + 'type="obj" preserve="1">'
        + '<p:cSld name="Title and Content">'
        + _pptx_sp_tree(_pptx_placeholders())
        + "</p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"
    )


def _pptx_slide(slide_title: str, body: str) -> str:
    body_lines = _clean(body).split("\n") if _clean(body) else [""]
    shapes = (
        _pptx_shape(2, "Title", "title", None, 457200, 274638, 11277600,
                    1143000, _pptx_text_body([_clean(slide_title)], 3200, True, False))
        + _pptx_shape(3, "Content", "body", 1, 457200, 1600200, 11277600,
                      4521200, _pptx_text_body(body_lines, 1800, False, True))
    )
    return (
        _XML_DECL
        + f'<p:sld xmlns:p="{_P_NS}" xmlns:a="{_A_NS}" xmlns:r="{_NS["r"]}">'
        + f"<p:cSld>{_pptx_sp_tree(shapes)}</p:cSld>"
        + "<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
    )


def make_pptx(title: str, slides: Iterable[Any]) -> bytes:
    """A 16:9 deck. ``slides`` is a list of ``(slide_title, body)`` pairs;
    body lines become bullets. An empty list yields one title slide."""
    title = _clean(title) or "Presentation"
    deck: list[tuple[str, str]] = []
    for slide in slides or []:
        if isinstance(slide, dict):
            deck.append((_clean(slide.get("title", "")),
                         _clean(slide.get("body", slide.get("content", "")))))
        elif isinstance(slide, (list, tuple)):
            head = slide[0] if len(slide) > 0 else ""
            rest = slide[1] if len(slide) > 1 else ""
            if isinstance(rest, (list, tuple)):
                rest = "\n".join(_clean(item) for item in rest)
            deck.append((_clean(head), _clean(rest)))
        else:
            deck.append((_clean(slide), ""))
    if not deck:
        deck = [(title, "")]

    slide_ids = "".join(
        f'<p:sldId id="{256 + i}" r:id="rId{2 + i}"/>'
        for i in range(len(deck))
    )
    presentation = (
        _XML_DECL
        + f'<p:presentation xmlns:p="{_P_NS}" xmlns:a="{_A_NS}" xmlns:r="{_NS["r"]}" '
        + 'saveSubsetFonts="1">'
        + '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        + f"<p:sldIdLst>{slide_ids}</p:sldIdLst>"
        + '<p:sldSz cx="12192000" cy="6858000" type="screen16x9"/>'
        + '<p:notesSz cx="6858000" cy="9144000"/>'
        + '<p:defaultTextStyle><a:lvl1pPr algn="l"><a:defRPr sz="1800">'
        + '<a:solidFill><a:schemeClr val="tx1"/></a:solidFill>'
        + '<a:latin typeface="+mn-lt"/></a:defRPr></a:lvl1pPr></p:defaultTextStyle>'
        + "</p:presentation>"
    )

    overrides = [
        ("ppt/presentation.xml", _CT + "presentationml.presentation.main+xml"),
        ("ppt/slideMasters/slideMaster1.xml",
         _CT + "presentationml.slideMaster+xml"),
        ("ppt/slideLayouts/slideLayout1.xml",
         _CT + "presentationml.slideLayout+xml"),
        ("ppt/theme/theme1.xml", _CT + "theme+xml"),
        ("docProps/core.xml", _CT_CORE),
        ("docProps/app.xml", _CT + "extended-properties+xml"),
    ] + [
        (f"ppt/slides/slide{i + 1}.xml", _CT + "presentationml.slide+xml")
        for i in range(len(deck))
    ]

    pres_rels = [("rId1", _REL["slideMaster"], "slideMasters/slideMaster1.xml")]
    pres_rels += [
        (f"rId{2 + i}", _REL["slide"], f"slides/slide{i + 1}.xml")
        for i in range(len(deck))
    ]
    pres_rels.append((f"rId{2 + len(deck)}", _REL["theme"], "theme/theme1.xml"))

    parts: list[tuple[str, str]] = [
        ("[Content_Types].xml", _content_types(overrides)),
        ("_rels/.rels", _root_rels("ppt/presentation.xml")),
        ("docProps/core.xml", _core_props(title)),
        ("docProps/app.xml", _app_props(
            "Dovaria AI", f"<Slides>{len(deck)}</Slides>")),
        ("ppt/presentation.xml", presentation),
        ("ppt/_rels/presentation.xml.rels", _rels(pres_rels)),
        ("ppt/slideMasters/slideMaster1.xml", _pptx_master()),
        ("ppt/slideMasters/_rels/slideMaster1.xml.rels", _rels([
            ("rId1", _REL["slideLayout"], "../slideLayouts/slideLayout1.xml"),
            ("rId2", _REL["theme"], "../theme/theme1.xml"),
        ])),
        ("ppt/slideLayouts/slideLayout1.xml", _pptx_layout()),
        ("ppt/slideLayouts/_rels/slideLayout1.xml.rels", _rels([
            ("rId1", _REL["slideMaster"], "../slideMasters/slideMaster1.xml"),
        ])),
        ("ppt/theme/theme1.xml", _pptx_theme()),
    ]
    for i, (slide_title, body) in enumerate(deck, start=1):
        parts.append((f"ppt/slides/slide{i}.xml",
                      _pptx_slide(slide_title, body)))
        parts.append((f"ppt/slides/_rels/slide{i}.xml.rels", _rels([
            ("rId1", _REL["slideLayout"], "../slideLayouts/slideLayout1.xml"),
        ])))
    return _zip(parts)


# --- Reading Office packages -------------------------------------------------

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _children(elem: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in elem if _local(child.tag) == name]


def _descendants(elem: ET.Element, name: str) -> list[ET.Element]:
    return [node for node in elem.iter() if _local(node.tag) == name]


def _attr(elem: ET.Element, name: str) -> str | None:
    for key, value in elem.attrib.items():
        if _local(key) == name:
            return value
    return None


class _Package:
    """A zip package opened under zip-bomb caps."""

    def __init__(self, body: bytes):
        if len(body) > MAX_OFFICE_BYTES:
            raise ValueError(
                f"That file is too large to read ({MAX_OFFICE_BYTES // 1_000_000} MB max).")
        try:
            self.zf = zipfile.ZipFile(io.BytesIO(body))
        except zipfile.BadZipFile as exc:
            raise ValueError("That file is not a valid Office document.") from exc
        infos = self.zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise ValueError("That document has too many parts to read safely.")
        total = 0
        self.names: set[str] = set()
        for info in infos:
            if info.flag_bits & 0x1:
                raise ValueError("That document is encrypted; I cannot read it.")
            if info.file_size > MAX_ENTRY_BYTES:
                raise ValueError("A part of that document is too large to read safely.")
            total += info.file_size
            if total > MAX_UNCOMPRESSED_BYTES:
                raise ValueError("That document expands too large to read safely.")
            self.names.add(info.filename)

    def read(self, name: str) -> bytes:
        """Read one part, enforcing the cap on actual bytes, not just headers."""
        chunks, size = [], 0
        with self.zf.open(name) as handle:
            while True:
                chunk = handle.read(65_536)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_ENTRY_BYTES:
                    raise ValueError("A part of that document is too large to read safely.")
                chunks.append(chunk)
        return b"".join(chunks)

    def xml(self, name: str) -> ET.Element:
        raw = self.read(name)
        if len(raw) > MAX_XML_BYTES:
            raise ValueError("A part of that document is too large to read safely.")
        lowered = raw[:4096].lower()
        if b"<!doctype" in lowered or b"<!entity" in raw.lower():
            raise ValueError("That document uses XML entities; I will not parse it.")
        try:
            return ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ValueError("That document's XML is damaged.") from exc

    def rels(self, part: str) -> dict[str, str]:
        """Relationship id -> resolved target part name, for ``part``."""
        folder, _, base = part.rpartition("/")
        rels_name = f"{folder}/_rels/{base}.rels" if folder else f"_rels/{base}.rels"
        if rels_name not in self.names:
            return {}
        out: dict[str, str] = {}
        for rel in _descendants(self.xml(rels_name), "Relationship"):
            rid, target = rel.get("Id"), rel.get("Target") or ""
            if not rid or rel.get("TargetMode") == "External":
                continue
            if target.startswith("/"):
                resolved = posixpath.normpath(target.lstrip("/"))
            else:
                resolved = posixpath.normpath(posixpath.join(folder, target))
            if resolved.startswith("../") or resolved == "..":
                continue
            out[rid] = resolved
        return out


def _natural_key(name: str) -> list[Any]:
    return [int(part) if part.isdigit() else part
            for part in re.split(r"(\d+)", name)]


def _read_xlsx(pkg: _Package) -> str:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in pkg.names:
        root = pkg.xml("xl/sharedStrings.xml")
        for si in _children(root, "si"):
            shared.append("".join(t.text or "" for t in _descendants(si, "t")))

    sheets: list[tuple[str, str]] = []  # (display name, part)
    if "xl/workbook.xml" in pkg.names:
        workbook = pkg.xml("xl/workbook.xml")
        rels = pkg.rels("xl/workbook.xml")
        for sheet in _descendants(workbook, "sheet"):
            target = rels.get(_attr(sheet, "id") or "")
            if target and target in pkg.names:
                sheets.append((sheet.get("name") or "Sheet", target))
    if not sheets:
        parts = sorted(
            (n for n in pkg.names
             if re.fullmatch(r"xl/worksheets/[^/]+\.xml", n)),
            key=_natural_key)
        sheets = [(f"Sheet {i + 1}", part) for i, part in enumerate(parts)]
    if not sheets:
        raise ValueError("That spreadsheet has no sheets I can read.")

    out: list[str] = []
    for sheet_name, part in sheets:
        root = pkg.xml(part)
        lines = [f"[Sheet: {sheet_name}]"]
        for row in _descendants(root, "row"):
            cells: dict[int, str] = {}
            next_col = 0
            for cell in _children(row, "c"):
                ref = cell.get("r") or ""
                match = re.match(r"([A-Z]+)", ref)
                if match:
                    col = 0
                    for ch in match.group(1):
                        col = col * 26 + (ord(ch) - 64)
                    col -= 1
                else:
                    col = next_col
                next_col = col + 1
                kind = cell.get("t")
                value = ""
                if kind == "inlineStr":
                    value = "".join(t.text or ""
                                    for t in _descendants(cell, "t"))
                else:
                    v = _children(cell, "v")
                    raw = (v[0].text or "") if v else ""
                    if kind == "s" and raw.strip().isdigit():
                        idx = int(raw)
                        value = shared[idx] if 0 <= idx < len(shared) else ""
                    elif kind == "b":
                        value = "TRUE" if raw in ("1", "true") else "FALSE"
                    elif kind == "str" or kind == "e":
                        value = raw
                    else:
                        value = raw
                        if not value:
                            f = _children(cell, "f")
                            value = f"={f[0].text}" if f and f[0].text else ""
                cells[col] = value
            if cells:
                last = max(cells)
                lines.append("\t".join(cells.get(i, "") for i in range(last + 1)))
        out.append("\n".join(lines))
    return "\n\n".join(out)


def _docx_paragraph_text(para: ET.Element) -> str:
    pieces: list[str] = []
    for node in para.iter():
        name = _local(node.tag)
        if name == "t":
            pieces.append(node.text or "")
        elif name == "tab":
            pieces.append("\t")
        elif name in ("br", "cr"):
            pieces.append("\n")
    return "".join(pieces)


def _docx_blocks(elem: ET.Element, lines: list[str]) -> None:
    for child in elem:
        name = _local(child.tag)
        if name == "p":
            text = _docx_paragraph_text(child)
            if text.strip():
                lines.append(text)
        elif name == "tbl":
            for row in _children(child, "tr"):
                cells = []
                for cell in _children(row, "tc"):
                    cell_lines: list[str] = []
                    _docx_blocks(cell, cell_lines)
                    cells.append(" ".join(cell_lines))
                if any(cells):
                    lines.append("\t".join(cells))
        elif name in ("sdt", "sdtContent", "smartTag", "ins"):
            _docx_blocks(child, lines)


def _read_docx(pkg: _Package) -> str:
    if "word/document.xml" not in pkg.names:
        raise ValueError("That document has no readable body.")
    lines: list[str] = []
    root = pkg.xml("word/document.xml")
    bodies = _children(root, "body")
    _docx_blocks(bodies[0] if bodies else root, lines)
    extras = sorted(
        n for n in pkg.names
        if re.fullmatch(r"word/(header|footer)\d*\.xml", n))
    for part in extras:
        extra_lines: list[str] = []
        _docx_blocks(pkg.xml(part), extra_lines)
        lines.extend(extra_lines)
    return "\n".join(lines)


def _read_pptx(pkg: _Package) -> str:
    parts: list[str] = []
    if "ppt/presentation.xml" in pkg.names:
        pres = pkg.xml("ppt/presentation.xml")
        rels = pkg.rels("ppt/presentation.xml")
        for sld_id in _descendants(pres, "sldId"):
            target = rels.get(_attr(sld_id, "id") or "")
            if target and target in pkg.names:
                parts.append(target)
    if not parts:
        parts = sorted(
            (n for n in pkg.names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
            key=_natural_key)
    if not parts:
        raise ValueError("That presentation has no slides I can read.")

    slides: list[str] = []
    for number, part in enumerate(parts, start=1):
        root = pkg.xml(part)
        lines = [f"[Slide {number}]"]
        for para in _descendants(root, "p"):
            pieces: list[str] = []
            for node in para.iter():
                name = _local(node.tag)
                if name == "t":
                    pieces.append(node.text or "")
                elif name == "br":
                    pieces.append("\n")
            text = "".join(pieces).strip()
            if text:
                lines.append(text)
        slides.append("\n".join(lines))
    return "\n\n---\n\n".join(slides)


def read_office(name: str, body: bytes) -> str:
    """Extract text from an .xlsx / .docx / .pptx upload.

    The format is sniffed from the package parts (the filename extension
    is only a fallback), and zip-bomb caps apply before any XML is parsed.
    Raises ``ValueError`` with a plain message on anything unreadable.
    """
    if not isinstance(body, (bytes, bytearray)):
        raise ValueError("That file could not be read.")
    pkg = _Package(bytes(body))
    if "word/document.xml" in pkg.names:
        text = _read_docx(pkg)
    elif "ppt/presentation.xml" in pkg.names or any(
            n.startswith("ppt/slides/") for n in pkg.names):
        text = _read_pptx(pkg)
    elif "xl/workbook.xml" in pkg.names or any(
            n.startswith("xl/worksheets/") for n in pkg.names):
        text = _read_xlsx(pkg)
    else:
        ext = (name or "").lower().rsplit(".", 1)[-1]
        if ext in ("xlsx", "docx", "pptx"):
            raise ValueError(
                f"That .{ext} file is missing the parts a real one has.")
        raise ValueError(
            "I can read .xlsx, .docx, and .pptx files; that is not one of them.")
    return text[:MAX_TEXT_CHARS]


# --- PDF text extraction -----------------------------------------------------

def _pdf_decode(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", "replace")
    if len(raw) >= 4 and raw[0:1] == b"\x00" and raw[2:3] == b"\x00":
        return raw.decode("utf-16-be", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", "replace")


def _pdf_literal(data: bytes, start: int) -> tuple[bytes, int]:
    """Parse a ( ... ) literal string starting at ``start`` (the paren)."""
    out = bytearray()
    depth, i = 1, start + 1
    while i < len(data) and depth:
        ch = data[i]
        if ch == 0x5C:  # backslash
            nxt = data[i + 1:i + 2]
            simple = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b",
                      b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}
            if nxt in simple:
                out += simple[nxt]
                i += 2
            elif nxt.isdigit():
                j = i + 1
                while j < min(i + 4, len(data)) and data[j:j + 1].isdigit():
                    j += 1
                out.append(int(data[i + 1:j], 8) & 0xFF)
                i = j
            elif nxt in (b"\n", b"\r"):
                i += 2
                if nxt == b"\r" and data[i:i + 1] == b"\n":
                    i += 1
            else:
                out += nxt
                i += 2
        elif ch == 0x28:
            depth += 1
            out.append(ch)
            i += 1
        elif ch == 0x29:
            depth -= 1
            if depth:
                out.append(ch)
            i += 1
        else:
            out.append(ch)
            i += 1
    return bytes(out), i


def _pdf_hex(data: bytes, start: int) -> tuple[bytes, int]:
    end = data.find(b">", start)
    if end == -1:
        return b"", len(data)
    digits = re.sub(rb"[^0-9A-Fa-f]", b"", data[start + 1:end])
    if len(digits) % 2:
        digits += b"0"
    try:
        return bytes.fromhex(digits.decode("ascii")), end + 1
    except ValueError:
        return b"", end + 1


def _pdf_array(data: bytes, start: int) -> tuple[list[Any], int]:
    items: list[Any] = []
    i = start + 1
    while i < len(data):
        ch = data[i:i + 1]
        if ch == b"]":
            return items, i + 1
        if ch == b"(":
            raw, i = _pdf_literal(data, i)
            items.append(("str", raw))
        elif ch == b"<" and data[i + 1:i + 2] != b"<":
            raw, i = _pdf_hex(data, i)
            items.append(("str", raw))
        elif ch.isspace():
            i += 1
        else:
            match = re.match(rb"[+-]?\d+(?:\.\d+)?", data[i:])
            if match:
                items.append(("num", float(match.group(0))))
                i += match.end()
            else:
                i += 1
    return items, i


def _pdf_stream_text(data: bytes) -> str:
    pieces: list[str] = []
    stack: list[Any] = []
    i = 0

    def newline() -> None:
        if pieces and not pieces[-1].endswith("\n"):
            pieces.append("\n")

    while i < len(data):
        ch = data[i:i + 1]
        if ch.isspace():
            i += 1
        elif ch == b"%":
            end = data.find(b"\n", i)
            i = len(data) if end == -1 else end + 1
        elif ch == b"(":
            raw, i = _pdf_literal(data, i)
            stack.append(("str", raw))
        elif ch == b"<" and data[i + 1:i + 2] != b"<":
            raw, i = _pdf_hex(data, i)
            stack.append(("str", raw))
        elif ch == b"[":
            array, i = _pdf_array(data, i)
            stack.append(("arr", array))
        elif ch == b"/":
            match = re.match(rb"/[^\s<>\[\]{}/%()]+", data[i:])
            stack.append(("name", match.group(0) if match else b"/"))
            i += match.end() if match else 1
        else:
            match = re.match(rb"[+-]?(?:\d+\.?\d*|\.\d+)", data[i:])
            if match and (ch.isdigit() or ch in b"+-."):
                stack.append(("num", float(match.group(0))))
                i += match.end()
                continue
            match = re.match(rb"[A-Za-z'\"*]+", data[i:])
            if not match:
                i += 1
                continue
            op = match.group(0).decode("ascii")
            i += match.end()
            strings = [item[1] for item in stack if item[0] == "str"]
            if op == "Tj" and strings:
                pieces.append(_pdf_decode(strings[-1]))
            elif op in ("'", '"') and strings:
                newline()
                pieces.append(_pdf_decode(strings[-1]))
            elif op == "TJ":
                arrays = [item[1] for item in stack if item[0] == "arr"]
                if arrays:
                    for kind, value in arrays[-1]:
                        if kind == "str":
                            pieces.append(_pdf_decode(value))
                        elif kind == "num" and value <= -120:
                            pieces.append(" ")
            elif op in ("Td", "TD", "T*", "Tm", "ET"):
                newline()
            stack = []
    return "".join(pieces)


def extract_pdf_text(body: bytes) -> str:
    """Text from a simple PDF: FlateDecode or plain content streams.

    Handles Tj / TJ / ' / \" with literal and hex strings. PDFs whose
    glyphs need a ToUnicode map, or scanned-image PDFs, yield little or
    nothing; that returns an empty string rather than an error. Oversize
    input or a stream that expands past the caps raises ``ValueError``.
    """
    if not isinstance(body, (bytes, bytearray)):
        raise ValueError("That file could not be read.")
    body = bytes(body)
    if len(body) > MAX_PDF_BYTES:
        raise ValueError(
            f"That PDF is too large to read ({MAX_PDF_BYTES // 1_000_000} MB max).")
    if b"%PDF-" not in body[:1024]:
        return ""

    texts: list[str] = []
    total_stream = 0
    pos = 0
    while True:
        start = body.find(b"stream", pos)
        if start == -1:
            break
        if body[max(0, start - 3):start] == b"end":
            pos = start + 6
            continue
        data_start = start + 6
        if body[data_start:data_start + 2] == b"\r\n":
            data_start += 2
        elif body[data_start:data_start + 1] in (b"\n", b"\r"):
            data_start += 1
        end = body.find(b"endstream", data_start)
        if end == -1:
            break
        raw = body[data_start:end].rstrip(b"\r\n")
        dictionary = body[max(0, start - 4096):start]
        dictionary = dictionary[dictionary.rfind(b"endobj") + 6:]
        pos = end + 9

        if b"/FlateDecode" in dictionary or re.search(rb"/Fl(?![A-Za-z])", dictionary):
            try:
                inflater = zlib.decompressobj()
                data = inflater.decompress(raw, MAX_PDF_STREAM_BYTES + 1)
            except zlib.error:
                try:
                    inflater = zlib.decompressobj(-zlib.MAX_WBITS)
                    data = inflater.decompress(raw, MAX_PDF_STREAM_BYTES + 1)
                except zlib.error:
                    continue
            if len(data) > MAX_PDF_STREAM_BYTES:
                raise ValueError("A stream in that PDF expands too large to read safely.")
        else:
            data = raw
            if len(data) > MAX_PDF_STREAM_BYTES:
                raise ValueError("A stream in that PDF is too large to read safely.")
        total_stream += len(data)
        if total_stream > MAX_PDF_TOTAL_STREAM_BYTES:
            raise ValueError("That PDF expands too large to read safely.")
        if b"Tj" in data or b"TJ" in data:
            text = _pdf_stream_text(data)
            if text.strip():
                texts.append(text)

    joined = "\n".join(texts)
    joined = re.sub(r"[ \t]+\n", "\n", joined)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()[:MAX_TEXT_CHARS]


# --- Self-contained HTML app -------------------------------------------------

def _slug(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode(
        "ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")
    return slug[:60].strip("-") or "dovaria-app"


def make_html_app(title: str, description: str,
                  content: str) -> tuple[str, bytes, str]:
    """A single self-contained interactive page: (filename, body, ctype).

    Title, description, and content are escaped. Bullet / checkbox lines
    in ``content`` become a checklist; the checklist (with items the
    reader adds) and a notes box persist in ``localStorage``. No external
    resources are referenced.
    """
    title = _clean(title) or "Dovaria App"
    description = _clean(description)
    content = _clean(content)

    checklist: list[str] = []
    blocks: list[str] = []
    para: list[str] = []

    def flush_para() -> None:
        if para:
            blocks.append(f"<p>{html.escape(' '.join(para))}</p>")
            para.clear()

    for line in content.split("\n"):
        stripped = line.strip()
        item = re.match(r"^(?:[-*•]\s*)?\[[ xX]\]\s+(.*)$", stripped) or \
            re.match(r"^[-*•]\s+(.*)$", stripped)
        if item:
            flush_para()
            checklist.append(item.group(1).strip())
        elif stripped.startswith("### "):
            flush_para()
            blocks.append(f"<h3>{html.escape(stripped[4:])}</h3>")
        elif stripped.startswith("## "):
            flush_para()
            blocks.append(f"<h2>{html.escape(stripped[3:])}</h2>")
        elif stripped.startswith("# "):
            flush_para()
            blocks.append(f"<h2>{html.escape(stripped[2:])}</h2>")
        elif stripped:
            para.append(stripped)
        else:
            flush_para()
    flush_para()

    storage_key = "dovaria-app:" + sha256(
        f"{title}\n{description}\n{content}".encode("utf-8")).hexdigest()[:16]
    defaults_json = json.dumps(checklist, ensure_ascii=False).replace(
        "<", "\\u003c")
    key_json = json.dumps(storage_key)

    description_html = (
        f'<p class="description">{html.escape(description)}</p>'
        if description else "")
    content_html = (
        f'<section class="content">{"".join(blocks)}</section>'
        if blocks else "")

    # Placeholders are NUL-wrapped: _clean strips NUL from user text, so a
    # title or content line can never collide with a placeholder.
    page = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
<title>\x00TITLE\x00</title>
<style>
:root{color-scheme:light dark}
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;margin:0;padding:32px 18px 64px;line-height:1.55;background:#f6f7f9;color:#17202a}
main{max-width:720px;margin:0 auto}
h1{font-size:2rem;margin:0 0 8px}
.description{color:#4a5568;margin:0 0 24px}
section{background:#fff;border:1px solid #dfe3e8;border-radius:14px;padding:20px 22px;margin:0 0 18px}
h2{margin:4px 0 12px;font-size:1.2rem}
.content p{margin:0 0 12px}
.progress{height:8px;background:#e6e9ee;border-radius:99px;overflow:hidden;margin:0 0 14px}
.progress div{height:100%;width:0;background:#2e75b6;transition:width .25s}
ul#checklist{list-style:none;margin:0;padding:0}
ul#checklist li{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid #eef1f4}
ul#checklist li:last-child{border-bottom:0}
ul#checklist label{flex:1;cursor:pointer}
ul#checklist li.done label{text-decoration:line-through;color:#7a8699}
ul#checklist input[type=checkbox]{width:18px;height:18px;accent-color:#2e75b6}
button{font:inherit;border:1px solid #c9d2dc;background:#fff;color:#17202a;border-radius:9px;padding:7px 14px;cursor:pointer}
button:hover{background:#eef3f8}
button.remove{border:0;color:#98a4b3;padding:2px 8px;font-size:1.05rem}
.add-row{display:flex;gap:8px;margin-top:14px}
.add-row input{flex:1;font:inherit;padding:8px 12px;border:1px solid #c9d2dc;border-radius:9px;background:#fff;color:#17202a}
textarea{width:100%;min-height:130px;font:inherit;padding:12px;border:1px solid #c9d2dc;border-radius:9px;background:#fff;color:#17202a;resize:vertical}
.meta{display:flex;justify-content:space-between;align-items:center;gap:12px}
.meta p{margin:0;color:#4a5568}
@media (prefers-color-scheme:dark){
body{background:#12161c;color:#e8edf3}
section{background:#1b212b;border-color:#2c3542}
.description,.meta p{color:#a7b3c2}
.progress{background:#2c3542}
ul#checklist li{border-color:#262f3c}
button,.add-row input,textarea{background:#232b37;color:#e8edf3;border-color:#39465a}
button:hover{background:#2a3442}
}
</style>
</head>
<body>
<main>
<h1>\x00TITLE\x00</h1>
\x00DESCRIPTION\x00
\x00CONTENT\x00
<section aria-labelledby="checklist-heading">
<div class="meta"><h2 id="checklist-heading">Checklist</h2><p id="progress-text"></p></div>
<div class="progress" aria-hidden="true"><div id="progress-bar"></div></div>
<ul id="checklist"></ul>
<div class="add-row">
<input id="new-item" type="text" placeholder="Add an item" aria-label="New checklist item">
<button id="add-item" type="button">Add</button>
</div>
</section>
<section aria-labelledby="notes-heading">
<h2 id="notes-heading">Notes</h2>
<textarea id="notes" placeholder="Write notes here. They stay on this device." aria-label="Notes"></textarea>
</section>
<div class="meta"><p>Your checklist and notes are saved in this browser.</p>
<button id="reset" type="button">Reset</button></div>
</main>
<script>
"use strict";
var STORAGE_KEY = \x00KEY\x00;
var DEFAULT_ITEMS = \x00DEFAULTS\x00;
function freshState() {
  return {
    items: DEFAULT_ITEMS.map(function (text, i) {
      return { id: "default-" + i, text: text, done: false };
    }),
    notes: ""
  };
}
function loadState() {
  try {
    var raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return freshState();
    var parsed = JSON.parse(raw);
    if (!parsed || !Array.isArray(parsed.items)) return freshState();
    return { items: parsed.items, notes: String(parsed.notes || "") };
  } catch (e) { return freshState(); }
}
var state = loadState();
var listEl = document.getElementById("checklist");
var notesEl = document.getElementById("notes");
var inputEl = document.getElementById("new-item");
function save() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch (e) {}
}
function render() {
  listEl.textContent = "";
  state.items.forEach(function (item) {
    var li = document.createElement("li");
    if (item.done) li.className = "done";
    var box = document.createElement("input");
    box.type = "checkbox";
    box.checked = !!item.done;
    box.setAttribute("aria-label", item.text);
    box.addEventListener("change", function () {
      item.done = box.checked; save(); render();
    });
    var label = document.createElement("label");
    label.textContent = item.text;
    label.addEventListener("click", function () {
      item.done = !item.done; save(); render();
    });
    var remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove";
    remove.textContent = "\\u00d7";
    remove.setAttribute("aria-label", "Remove " + item.text);
    remove.addEventListener("click", function () {
      state.items = state.items.filter(function (other) { return other !== item; });
      save(); render();
    });
    li.appendChild(box); li.appendChild(label); li.appendChild(remove);
    listEl.appendChild(li);
  });
  var done = state.items.filter(function (item) { return item.done; }).length;
  var total = state.items.length;
  document.getElementById("progress-text").textContent =
    total ? done + " of " + total + " done" : "No items yet";
  document.getElementById("progress-bar").style.width =
    (total ? Math.round(done * 100 / total) : 0) + "%";
}
function addItem() {
  var text = inputEl.value.trim();
  if (!text) return;
  state.items.push({ id: "item-" + Date.now(), text: text, done: false });
  inputEl.value = "";
  save(); render(); inputEl.focus();
}
document.getElementById("add-item").addEventListener("click", addItem);
inputEl.addEventListener("keydown", function (event) {
  if (event.key === "Enter") addItem();
});
notesEl.value = state.notes;
notesEl.addEventListener("input", function () {
  state.notes = notesEl.value; save();
});
document.getElementById("reset").addEventListener("click", function () {
  state = freshState();
  notesEl.value = "";
  try { localStorage.removeItem(STORAGE_KEY); } catch (e) {}
  save(); render();
});
render();
</script>
</body>
</html>
"""
    page = (page.replace("\x00TITLE\x00", html.escape(title))
            .replace("\x00DESCRIPTION\x00", description_html)
            .replace("\x00CONTENT\x00", content_html)
            .replace("\x00KEY\x00", key_json)
            .replace("\x00DEFAULTS\x00", defaults_json))
    return (f"{_slug(title)}.html", page.encode("utf-8"),
            "text/html; charset=utf-8")
