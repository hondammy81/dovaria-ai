"""Tests for dovaria_ai.office. Unittest-compatible (pytest runs them too)."""
import io
import re
import sys
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dovaria_ai import office
from dovaria_ai.office import (extract_pdf_text, make_docx, make_html_app,
                               make_pptx, make_xlsx, read_office)


def package_parts(body):
    with zipfile.ZipFile(io.BytesIO(body)) as zf:
        assert zf.testzip() is None
        return {info.filename: zf.read(info.filename)
                for info in zf.infolist()}


def assert_valid_package(case, body, main_part):
    parts = package_parts(body)
    case.assertIn("[Content_Types].xml", parts)
    case.assertIn("_rels/.rels", parts)
    case.assertIn("docProps/core.xml", parts)
    case.assertIn(main_part, parts)
    # Every XML / rels part must be well-formed.
    for name, raw in parts.items():
        if name.endswith((".xml", ".rels")):
            ET.fromstring(raw)
    # Every content-type override must point at a part that exists.
    types = ET.fromstring(parts["[Content_Types].xml"])
    for override in types:
        if override.tag.endswith("Override"):
            case.assertIn(override.get("PartName").lstrip("/"), parts)
    # The root relationship must point at the main part.
    rels = ET.fromstring(parts["_rels/.rels"])
    targets = [rel.get("Target") for rel in rels]
    case.assertIn(main_part, targets)
    return parts


class XlsxTests(unittest.TestCase):
    def test_valid_package_and_roundtrip(self):
        body = make_xlsx("Budget: 2026/Q1", [
            ["Item", "Cost", "Paid"],
            ["Rent & <bills>", 1200, True],
            ["Café ☕", 3.5, False],
            [None, "=SUM(A1:A2)", None],
        ])
        parts = assert_valid_package(self, body, "xl/workbook.xml")
        self.assertIn("xl/worksheets/sheet1.xml", parts)
        self.assertIn("xl/styles.xml", parts)
        sheet_xml = parts["xl/worksheets/sheet1.xml"].decode()
        self.assertIn("Rent &amp; &lt;bills&gt;", sheet_xml)
        self.assertNotIn("<f>", sheet_xml)  # "=SUM..." stayed text
        workbook = parts["xl/workbook.xml"].decode()
        name = re.search(r'<sheet name="([^"]+)"', workbook).group(1)
        self.assertLessEqual(len(name), 31)
        self.assertFalse(set(name) & set("[]:*?/\\"))

        text = read_office("budget.xlsx", body)
        self.assertIn("Item\tCost\tPaid", text)
        self.assertIn("Rent & <bills>\t1200\tTRUE", text)
        self.assertIn("Café ☕\t3.5\tFALSE", text)
        self.assertIn("\t=SUM(A1:A2)", text)

    def test_empty_rows(self):
        text = read_office("empty.xlsx", make_xlsx("Empty", []))
        self.assertIn("[Sheet: Empty]", text)

    def test_reads_shared_strings_and_gaps(self):
        # A package shaped like one Excel itself writes: shared strings,
        # a sparse row, and a cached formula value.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/workbook.xml",
                        '<workbook xmlns="http://schemas.openxmlformats.org/'
                        'spreadsheetml/2006/main" xmlns:r="http://schemas.'
                        'openxmlformats.org/officeDocument/2006/relationships">'
                        '<sheets><sheet name="Data" sheetId="1" r:id="rId1"/>'
                        "</sheets></workbook>")
            zf.writestr("xl/_rels/workbook.xml.rels",
                        '<Relationships xmlns="http://schemas.openxmlformats'
                        '.org/package/2006/relationships"><Relationship '
                        'Id="rId1" Type="x" Target="worksheets/sheet1.xml"/>'
                        "</Relationships>")
            zf.writestr("xl/sharedStrings.xml",
                        '<sst xmlns="http://schemas.openxmlformats.org/'
                        'spreadsheetml/2006/main" count="2" uniqueCount="2">'
                        "<si><t>Name</t></si><si><r><t>A</t></r><r><t>da</t>"
                        "</r></si></sst>")
            zf.writestr("xl/worksheets/sheet1.xml",
                        '<worksheet xmlns="http://schemas.openxmlformats.org/'
                        'spreadsheetml/2006/main"><sheetData>'
                        '<row r="1"><c r="A1" t="s"><v>0</v></c>'
                        '<c r="C1"><v>42</v></c></row>'
                        '<row r="2"><c r="A2" t="s"><v>1</v></c>'
                        '<c r="B2"><f>SUM(C1:C1)</f><v>42</v></c></row>'
                        "</sheetData></worksheet>")
        text = read_office("data.xlsx", buf.getvalue())
        self.assertIn("[Sheet: Data]", text)
        self.assertIn("Name\t\t42", text)
        self.assertIn("Ada\t42", text)


class DocxTests(unittest.TestCase):
    def test_valid_package_and_roundtrip(self):
        body = make_docx("Report <script>alert(1)</script>",
                         "# Intro\nHello & welcome.\n\n"
                         "- first point\n- second point\n\n"
                         "## Details\n> a quoted line\nClosing words.")
        parts = assert_valid_package(self, body, "word/document.xml")
        self.assertIn("word/styles.xml", parts)
        document = parts["word/document.xml"].decode()
        self.assertNotIn("<script>", document)
        self.assertIn("&lt;script&gt;", document)
        self.assertIn('w:val="Title"', document)
        self.assertIn('w:val="Heading1"', document)

        text = read_office("report.docx", body)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Report <script>alert(1)</script>")
        self.assertIn("Intro", lines)
        self.assertIn("Hello & welcome.", lines)
        self.assertIn("•  first point", lines)
        self.assertIn("a quoted line", lines)
        self.assertLess(lines.index("Intro"), lines.index("Details"))

    def test_empty_content(self):
        text = read_office("blank.docx", make_docx("Only Title", ""))
        self.assertEqual(text, "Only Title")

    def test_reads_tables(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body>'
                "<w:p><w:r><w:t>Before</w:t></w:r></w:p>"
                "<w:tbl><w:tr>"
                "<w:tc><w:p><w:r><w:t>A1</w:t></w:r></w:p></w:tc>"
                "<w:tc><w:p><w:r><w:t>B1</w:t></w:r></w:p></w:tc>"
                "</w:tr></w:tbl>"
                "<w:p><w:r><w:t>After</w:t></w:r></w:p>"
                "</w:body></w:document>")
        text = read_office("table.docx", buf.getvalue())
        self.assertEqual(text.splitlines(), ["Before", "A1\tB1", "After"])


class PptxTests(unittest.TestCase):
    def test_valid_package_and_roundtrip(self):
        body = make_pptx("Quarterly <Review>", [
            ("Opening", "- alpha\n- beta"),
            ("Numbers & <figures>", "Revenue grew\nCosts fell"),
            ("Close", ""),
        ])
        parts = assert_valid_package(self, body, "ppt/presentation.xml")
        for expected in ("ppt/slideMasters/slideMaster1.xml",
                         "ppt/slideLayouts/slideLayout1.xml",
                         "ppt/theme/theme1.xml",
                         "ppt/slides/slide1.xml",
                         "ppt/slides/slide2.xml",
                         "ppt/slides/slide3.xml",
                         "ppt/slides/_rels/slide1.xml.rels"):
            self.assertIn(expected, parts)
        self.assertNotIn("<figures>", parts["ppt/slides/slide2.xml"].decode())
        presentation = parts["ppt/presentation.xml"].decode()
        self.assertEqual(presentation.count("<p:sldId "), 3)

        text = read_office("deck.pptx", body)
        self.assertIn("[Slide 1]\nOpening\nalpha\nbeta", text)
        self.assertIn("[Slide 2]\nNumbers & <figures>\nRevenue grew", text)
        self.assertIn("[Slide 3]\nClose", text)
        self.assertLess(text.index("Opening"), text.index("Close"))

    def test_empty_deck_gets_title_slide(self):
        text = read_office("deck.pptx", make_pptx("Solo Title", []))
        self.assertIn("[Slide 1]\nSolo Title", text)


class ReadOfficeSafetyTests(unittest.TestCase):
    def test_sniffs_format_over_filename(self):
        body = make_docx("Sniffed", "body text")
        self.assertIn("body text", read_office("wrong.xlsx", body))

    def test_rejects_garbage_and_unknown(self):
        with self.assertRaises(ValueError):
            read_office("x.docx", b"not a zip at all")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("hello.txt", "hi")
        with self.assertRaises(ValueError):
            read_office("x.txt", buf.getvalue())
        with self.assertRaises(ValueError):
            read_office("x.docx", buf.getvalue())

    def test_zip_bomb_caps(self):
        body = make_docx("Bomb", "word " * 500)
        with mock.patch.object(office, "MAX_UNCOMPRESSED_BYTES", 100):
            with self.assertRaises(ValueError):
                read_office("bomb.docx", body)
        with mock.patch.object(office, "MAX_ENTRY_BYTES", 100):
            with self.assertRaises(ValueError):
                read_office("bomb.docx", body)
        with mock.patch.object(office, "MAX_ZIP_ENTRIES", 2):
            with self.assertRaises(ValueError):
                read_office("bomb.docx", body)
        with mock.patch.object(office, "MAX_OFFICE_BYTES", 10):
            with self.assertRaises(ValueError):
                read_office("bomb.docx", body)

    def test_rejects_doctype_entities(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0"?><!DOCTYPE w:document '
                '[<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                'wordprocessingml/2006/main"><w:body><w:p><w:r>'
                "<w:t>&xxe;</w:t></w:r></w:p></w:body></w:document>")
        with self.assertRaises(ValueError):
            read_office("evil.docx", buf.getvalue())


def build_pdf(stream, compress=True):
    if compress:
        payload = zlib.compress(stream)
        dictionary = (f"<< /Length {len(payload)} /Filter /FlateDecode >>")
    else:
        payload = stream
        dictionary = f"<< /Length {len(payload)} >>"
    return (b"%PDF-1.4\n"
            b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n"
            b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n"
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /Contents 4 0 R >>\nendobj\n"
            b"4 0 obj\n" + dictionary.encode() + b"\nstream\n" + payload +
            b"\nendstream\nendobj\n%%EOF\n")


class PdfTests(unittest.TestCase):
    STREAM = (b"BT /F1 12 Tf 56 756 Td (Hello \\(PDF\\) world) Tj "
              b"0 -18 Td [(Flate) -250 (Decode) 40 ( text)] TJ "
              b"0 -18 Td <FEFF004800650078> Tj "
              b"(next line) ' ET")

    def test_flate_decode_text(self):
        text = extract_pdf_text(build_pdf(self.STREAM, compress=True))
        self.assertIn("Hello (PDF) world", text)
        self.assertIn("Flate Decode text", text)
        self.assertIn("Hex", text)
        self.assertIn("next line", text)
        self.assertLess(text.index("Hello"), text.index("Flate"))

    def test_plain_stream_text(self):
        text = extract_pdf_text(build_pdf(self.STREAM, compress=False))
        self.assertIn("Hello (PDF) world", text)

    def test_non_pdf_and_oversize(self):
        self.assertEqual(extract_pdf_text(b"plain text, no pdf"), "")
        self.assertEqual(extract_pdf_text(b"%PDF-1.4 with no streams"), "")
        with mock.patch.object(office, "MAX_PDF_BYTES", 10):
            with self.assertRaises(ValueError):
                extract_pdf_text(build_pdf(self.STREAM))


class HtmlAppTests(unittest.TestCase):
    def test_self_contained_interactive_page(self):
        filename, body, ctype = make_html_app(
            "Trip <Plan> & Co",
            "A <b>bold</b> description",
            "Intro paragraph with <script>alert(1)</script> inside.\n\n"
            "## Steps\n"
            "- [ ] Book the flight\n"
            "- Pack </script><script>alert(2)</script>\n"
            "Closing note.")
        self.assertEqual(filename, "trip-plan-co.html")
        self.assertEqual(ctype, "text/html; charset=utf-8")
        page = body.decode()
        # Everything user-supplied is escaped.
        self.assertIn("Trip &lt;Plan&gt; &amp; Co", page)
        self.assertIn("A &lt;b&gt;bold&lt;/b&gt; description", page)
        self.assertNotIn("<script>alert(1)</script>", page)
        self.assertNotIn("</script><script>alert(2)", page)
        self.assertIn("\\u003c/script>", page)
        # Content structure survives.
        self.assertIn("<h2>Steps</h2>", page)
        self.assertIn("Closing note.", page)
        self.assertIn("Book the flight", page)
        # Interactive pieces and persistence.
        for marker in ('id="checklist"', 'id="new-item"', 'id="add-item"',
                       'id="notes"', 'id="reset"',
                       "localStorage.getItem", "localStorage.setItem",
                       "localStorage.removeItem", "addEventListener"):
            self.assertIn(marker, page)
        # Self-contained: no external resources.
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)
        self.assertNotRegex(page, r'<(?:script|link|img)[^>]+(?:src|href)=')

    def test_no_checklist_lines_still_interactive(self):
        filename, body, _ = make_html_app("Notes App", "", "Just prose.")
        page = body.decode()
        self.assertEqual(filename, "notes-app.html")
        self.assertIn("Just prose.", page)
        self.assertIn("DEFAULT_ITEMS = []", page)
        self.assertIn('id="checklist"', page)


if __name__ == "__main__":
    unittest.main()
