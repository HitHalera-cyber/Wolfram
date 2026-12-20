"""Page-boundary regression tests for generated Word table continuations."""

from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from lxml import etree

from sections import word_pagination as paging


class PaginationTests(unittest.TestCase):
    def make_document(self, path):
        doc = Document()
        doc.add_paragraph("Таблица 1 – Проверка", style="Caption")
        table = doc.add_table(rows=42, cols=2)
        for index, row in enumerate(table.rows):
            if index < 2:
                row._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for column, cell in enumerate(row.cells):
                cell.text = f"Шапка {index}/{column}" if index < 2 else f"{index} " + "текст " * 15
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.keep_with_next = index < 2
        doc.save(path)

    def test_split_preserves_rows_and_caption(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.docx"
            self.make_document(path)
            with ZipFile(path) as archive:
                document = etree.fromstring(archive.read(paging.DOCUMENT))
            original, caption, number, headers = next(paging._tables(document))
            rows = original.findall(paging.W + "tr")
            texts = [paging._text(row) for row in rows[headers:]]
            expected_headers = [paging._text(row) for row in rows[:headers]]
            paging._split(document, original, caption, number, headers, 12)
            parts = list(paging._tables(document))
            self.assertEqual(len(parts), 2)
            self.assertEqual(paging._text(parts[1][1]), "Продолжение таблицы 1")
            self.assertTrue(paging._has_page_break(parts[1][1]))
            self.assertEqual([paging._text(row) for table, _, _, h in parts
                              for row in table.findall(paging.W + "tr")[h:]], texts)
            for table, _, _, h in parts:
                self.assertEqual([paging._text(row) for row in table.findall(paging.W + "tr")[:h]], expected_headers)

    def test_missing_or_failed_renderer_creates_continuations(self):
        def broken_backend(path, work):
            raise RuntimeError("Word unavailable")

        for backends in ([], [broken_backend]):
            with self.subTest(backends=backends), TemporaryDirectory() as directory:
                path = Path(directory) / "report.docx"
                self.make_document(path)
                original = Document(path)
                data = [row.cells[0].text for row in original.tables[0].rows[2:]]
                with patch.object(paging, "_available_backends", return_value=backends):
                    if backends:
                        with self.assertWarns(RuntimeWarning):
                            self.assertFalse(paging.paginate_word_report(path))
                    else:
                        self.assertFalse(paging.paginate_word_report(path))
                result = Document(path)
                self.assertGreater(len(result.tables), 1)
                self.assertEqual([row.cells[0].text for table in result.tables for row in table.rows[2:]], data)
                with ZipFile(path) as archive:
                    document = etree.fromstring(archive.read(paging.DOCUMENT))
                for index, (table, caption, number, headers) in enumerate(paging._tables(document)):
                    self.assertEqual(number, 1)
                    if index:
                        self.assertEqual(paging._text(caption), "Продолжение таблицы 1")
                        self.assertTrue(paging._has_page_break(caption))
                    rows = table.findall(paging.W + "tr")
                    for row_index, row in enumerate(rows):
                        for paragraph in row.iter(paging.W + "p"):
                            self.assertEqual(paragraph.find(f"{paging.W}pPr/{paging.W}keepNext").get(paging.W + "val"),
                                             "1" if row_index < len(rows) - 1 else "0")
                    self.assertEqual([paging._text(row) for row in rows[:headers]],
                                     ["".join(c.text for c in row.cells) for row in original.tables[0].rows[:headers]])

    @unittest.skipUnless(shutil.which("soffice") and shutil.which("pdfinfo"), "LibreOffice and Poppler not installed")
    def test_real_page_boundaries(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.docx"
            self.make_document(path)
            original = Document(path)
            data = [row.cells[0].text for row in original.tables[0].rows[2:]]
            self.assertTrue(paging.paginate_word_report(path, strict=True))
            result = Document(path)
            self.assertGreater(len(result.tables), 1)
            self.assertEqual([row.cells[0].text for table in result.tables for row in table.rows[2:]], data)
            for table in result.tables:
                self.assertEqual([[cell.text for cell in row.cells] for row in table.rows[:2]],
                                 [[cell.text for cell in row.cells] for row in original.tables[0].rows[:2]])
            with ZipFile(path) as archive:
                self.assertIsNone(archive.testzip())
                document = etree.fromstring(archive.read(paging.DOCUMENT))
            self.assertFalse(any(node.get(paging.W + "name", "").startswith(paging.PREFIX)
                                 for node in document.iter(paging.W + "bookmarkStart")))
            probe, expected = paging._with_probes(document)
            work = Path(directory)
            probe_path = work / "probe.docx"
            paging._write_document(path, probe_path, probe)
            pages = paging._libreoffice_pages(probe_path, work)
            self.assertTrue(set(expected) <= set(pages))
            # No continuation crosses another page after the final layout pass.
            self.assertFalse(paging._advance(document, pages))
            part_pages = [pages[f"{paging.PREFIX}T{index}C"] for index in range(len(result.tables))]
            self.assertEqual(part_pages, list(range(part_pages[0], part_pages[0] + len(part_pages))))


if __name__ == "__main__":
    unittest.main()
