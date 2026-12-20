"""Regression tests for the Word report's display units and precision."""

from copy import deepcopy
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from docx import Document
from docx.oxml import parse_xml
from PIL import Image

from sections import word_report as report


def cell(table, row, column):
    return report._table_cell(table, row, column)


def text(table, row, column):
    return "".join(node.text or "" for node in cell(table, row, column).iter(report.W + "t"))


def values(table, row):
    return [text(table, row, column) for column in range(len(table.findall(report.W + "tr")[row].findall(report.W + "tc")))]


class WordTableTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "i": 1, "point": "", "x_m": 1.234567, "D_m": 0.123456, "D_over_D_throat": 1.2,
            "F_m2": 0.012345, "F_over_F_throat": 1.44, "dx_to_next_m": 0.0123456,
            "ds_to_next_m": 0.0234567, "wall_area_to_next_m2": 0.0123456,
            "rib_count": 60, "rib_pitch_m": 0.0045678, "coolant_flow_area_m2": 0.00123456,
            "coolant_hydraulic_D_m": 0.0023456, "coolant_mean_D_m": 0.1345678,
            "beta": 0.2, "convection_S": 1.23456, "wall_gas_side_T_K": 700,
            "convective_heat_flux_W_m2": 1234567, "radiative_heat_flux_W_m2": 500000,
            "total_heat_flux_W_m2": 1734567, "coolant_T_K": 300,
            "coolant_segment_cp_change_percent": 1.23456, "coolant_cp_j_kg_k": 2500,
            "coolant_conductivity_w_m_k": 0.12345, "coolant_viscosity_pa_s": 0.000012345,
            "coolant_cooling_capacity": 1.23456, "coolant_speed_m_s": 10,
            "coolant_alpha_W_m2_K": 5000, "coolant_rib_efficiency": 0.7,
            "coolant_effective_alpha_W_m2_K": 4000, "near_wall_layer_T_K": 1200,
            "wall_coolant_side_T_K": 500, "coolant_segment_Re": 234567,
            "coolant_segment_relative_roughness": 0.00123456, "coolant_segment_Re_limit": 456789,
            "coolant_segment_friction_factor": 0.0123456, "coolant_friction_dp_to_next_pa": 12345,
            "coolant_flow_order": 1,
        }
        self.end = dict(self.row, i=2, x_m=1.3, dx_to_next_m=None, ds_to_next_m=None,
                        wall_area_to_next_m2=None, coolant_flow_order=2)
        self.rows = [self.row, self.end]
        self.result = SimpleNamespace(
            chamber=SimpleNamespace(gamma=1.2, temperature_k=3500, pressure_pa=1e6,
                                    stoichiometric_ratio=2, excess_oxidizer=1, mixture_ratio=2,
                                    mass_flow_kg_s=30),
            rows=self.rows, coolant=SimpleNamespace(mass_flow_kg_s=10), cooling_circuits=(),
            inlet={"pressure_pa": 2e6}, film=None, coolant_temperature_limit_k=500,
            passage_type="rectangular",
        )
        self.config = {
            "operating": {"engine_type": "ЖРД", "oxidizer": "О", "fuel": "Г",
                          "vacuum_thrust_n": 100000, "exit_pressure_pa": 100000},
            "cooling": {"near_wall_layer": {"viscosity_pa_s": 0.000045678, "temperature_k": 1200,
                                          "prandtl": 1, "cp_at_wall_j_kg_k": 3000},
                        "limits": {"wall_gas_max_k": 1000}},
        }
        with ZipFile(report.TEMPLATE) as template:
            self.document = parse_xml(template.read(report.DOCUMENT_XML))
        self.tables = self.document.find(report.W + "body").findall(report.W + "tbl")

    def test_values_units_and_equations(self):
        original = deepcopy(self.rows)
        report._set_report_table_headers(self.tables)
        report._fill_inputs(self.tables, self.result, self.config, self.row)
        report._fill_section_tables(self.tables, self.result, self.config, self.rows,
                                    self.row, [self.rows])
        t = self.tables
        self.assertEqual(text(t[0], 4, 1), "Тяга двигателя")
        self.assertEqual(text(t[0], 4, 4), "100,000")
        self.assertEqual(text(t[0], 21, 3), "мкН⸱с/м2")
        self.assertEqual(text(t[0], 21, 4), "45,678")
        self.assertEqual(text(t[0], 13, 4), "3500,000")
        self.assertEqual(text(t[0], 22, 4), "1,000")
        self.assertEqual(values(t[1], 2), ["1", "1234,567", "123,456", "1,200", "0,012",
                         "1,440", "12,346", "23,457", "0,01235", "1"])
        for column in (1, 2, 6, 7):
            self.assertEqual(text(t[1], 1, column), "мм")
        self.assertEqual(values(t[1], 3)[6:10], ["—", "—", "—", "—"])
        self.assertEqual(values(t[3], 2), ["1", "60", "4,568", "4,568", "0,00123",
                         "2,346", "134,568", "1"])
        self.assertEqual(text(t[3], 1, 6), "мм")
        unit = cell(t[3], 1, 4)
        self.assertEqual(text(t[3], 1, 4), "м2")
        self.assertEqual(unit.find(f".//{report.W}r[{report.W}t='2']/{report.W}rPr/{report.W}vertAlign").get(report.W + "val"), "superscript")
        self.assertEqual(values(t[4], 2)[1:], ["1234,567", "0,663", "0,200", "1,235",
                         "0,200", "1,235", "0,500", "1,735"])
        self.assertEqual(values(t[5], 2)[1:], ["300,000", "1234,560", "2500,000", "0,123",
                         "12,345", "1,235", "10,000", "5,000", "0,700", "0,800"])
        self.assertEqual(values(t[6], 2)[1:], ["1234,567", "700,000", "1200,000"])
        self.assertEqual(values(t[7], 2)[1:], ["1234,567", "1,235", "1,235", "1,735",
                         "300,000", "700,000", "500,000"])
        self.assertEqual(values(t[8], 2), ["1", "2,346", "1,235", "4,568", "12,346",
                         "23,457", "12,345"])
        for table_index, columns in ((4, (6, 7, 8)), (7, (3, 4))):
            self.assertEqual(text(t[table_index], 1, 1), "мм")
            for column in columns:
                self.assertEqual(text(t[table_index], 1, column), "МВт/м2")
        self.assertEqual(text(t[6], 1, 1), "мм")
        self.assertEqual(text(t[8], 1, 5), "мм")
        self.assertEqual(text(t[8], 1, 6), "кПа")
        for column, exponent in ((1, "5"), (2, "−3"), (3, "5"), (4, "−3")):
            equation = cell(t[8], 0, column).find(".//" + report.MATH + "oMath")
            self.assertIsNotNone(equation)
            self.assertEqual(equation.find(".//" + report.MATH + "sup").find(".//" + report.MATH + "t").text, exponent)
            self.assertIsNone(cell(t[8], 0, column).find(".//" + report.W + "object"))
        self.assertIsNotNone(cell(t[8], 0, 2).find(".//" + report.MATH + "bar"))
        self.assertEqual(self.rows, original)

    def test_missing_cp_change_and_header_font_size(self):
        self.row["coolant_segment_cp_change_percent"] = None
        report._set_report_table_headers(self.tables)
        report._fill_inputs(self.tables, self.result, self.config, self.row)
        report._fill_section_tables(self.tables, self.result, self.config, self.rows,
                                    self.row, [self.rows])
        table = self.tables[5]
        self.assertEqual(text(table, 2, 2), "—")
        header_paragraph = cell(table, 1, 3).find(report.W + "p")
        report._format_table_rows(self.tables)
        self.assertEqual(header_paragraph.find(f"{report.W}pPr/{report.W}rPr/{report.W}sz").get(report.W + "val"), "24")
        for run in header_paragraph.iter(report.W + "r"):
            self.assertEqual(run.find(f"{report.W}rPr/{report.W}sz").get(report.W + "val"), "24")

    def test_exported_docx_preserves_table_values(self):
        png = BytesIO()
        Image.new("RGB", (10, 10), "white").save(png, format="PNG")
        with TemporaryDirectory() as directory:
            target = Path(directory) / "report.docx"
            # Isolate table export from unrelated graph and calculation prose generation.
            with (
                patch.object(report, "coolant_paths", return_value=[self.rows]),
                patch.object(report, "_selected_sections", return_value=self.rows),
                patch.object(report, "_scheme", return_value=png.getvalue()),
                patch.object(report, "_profile", return_value=png.getvalue()),
                patch.object(report, "_fill_paragraphs"),
                patch.object(report, "replace_calculation_text"),
                patch.object(report, "paginate_word_report", return_value=False),
            ):
                report.write_word_report(target, self.result, self.config)
            with ZipFile(target) as exported:
                self.assertIsNone(exported.testzip())
                doc = parse_xml(exported.read(report.DOCUMENT_XML))
                tables = doc.find(report.W + "body").findall(report.W + "tbl")
            self.assertEqual(len(Document(target).tables), 9)
            self.assertEqual(len(tables[5].find(report.W + "tblGrid")), 11)
            self.assertEqual(len(values(tables[5], 2)), 11)
            self.assertEqual(text(tables[5], 2, 1), "300,000")
            self.assertEqual(text(tables[5], 2, 2), "1234,560")
            self.assertEqual(text(tables[5], 2, 7), "10,000")
            self.assertNotIn("Продолжение таблицы 6", report._paragraph_text(doc))
            for table, header_count in zip(tables, (1, 2, 1, 2, 2, 2, 2, 2, 2), strict=True):
                for row in table.findall(report.W + "tr"):
                    for paragraph in row.iter(report.W + "p"):
                        self.assertEqual(paragraph.find(f"{report.W}pPr/{report.W}rPr/{report.W}sz").get(report.W + "val"), "24")
                        for run in list(paragraph.iter(report.W + "r")) + list(paragraph.iter(report.MATH + "r")):
                            for tag in ("sz", "szCs"):
                                self.assertEqual(run.find(f"{report.W}rPr/{report.W}{tag}").get(report.W + "val"), "24")
            for column, subscript in ((1, "охл"), (3, "p,охл"), (4, "охл"), (5, "охл"),
                                      (6, "охл"), (7, "охл"), (8, "охл")):
                equation = cell(tables[5], 0, column).find(".//" + report.MATH + "oMath")
                sub = equation.find(".//" + report.MATH + "sub")
                self.assertEqual("".join(n.text or "" for n in sub.iter(report.MATH + "t")), subscript)
            equation = cell(tables[5], 0, 2).find(".//" + report.MATH + "oMath")
            self.assertEqual(equation.find(".//" + report.MATH + "sup").find(".//" + report.MATH + "t").text, "−3")
            self.assertEqual(text(tables[5], 1, 2), "%")
            self.assertEqual(text(tables[5], 1, 5), "мкПа·с")
            body = doc.find(report.W + "body")
            section = body.find(report.W + "sectPr")
            margin = section.find(report.W + "pgMar")
            available = int(section.find(report.W + "pgSz").get(report.W + "w")) - sum(
                int(margin.get(report.W + side)) for side in ("left", "right"))
            self.assertEqual(sum(int(c.get(report.W + "w")) for c in tables[5].find(report.W + "tblGrid")), available)
            def assert_blank(node):
                self.assertIsNotNone(node)
                self.assertEqual(node.tag, report.W + "p")
                self.assertEqual(report._paragraph_text(node), "")
                self.assertIsNone(node.find(".//" + report.W + "drawing"))
                self.assertIsNone(node.find(".//" + report.W + "br"))
            def assert_gap_or_heading(node):
                style = node.find(f"{report.W}pPr/{report.W}pStyle") if node is not None else None
                if style is not None and style.get(report.W + "val") in report.HEADING_LEVELS:
                    # Heading space replaces a literal blank so a heading at
                    # the top of a page cannot carry that blank onto the page.
                    return
                assert_blank(node)
            for table in tables:
                caption = table.getprevious()
                self.assertTrue(report._paragraph_text(caption).startswith("Таблица "))
                self.assertEqual(caption.find(f"{report.W}pPr/{report.W}jc").get(report.W + "val"), "left")
                assert_blank(caption.getprevious())
                assert_gap_or_heading(table.getnext())
            for paragraph in body.findall(report.W + "p"):
                if paragraph.find(".//" + report.W + "drawing") is not None:
                    caption = paragraph.getnext()
                    self.assertTrue(report._paragraph_text(caption).startswith("Рисунок "))
                    assert_blank(paragraph.getprevious())
                    assert_gap_or_heading(caption.getnext())
                style = paragraph.find(f"{report.W}pPr/{report.W}pStyle")
                if style is not None and style.get(report.W + "val") in report.HEADING_LEVELS:
                    self.assertFalse(report._is_empty_line(paragraph.getprevious()))
                    layout = report.Paragraph(paragraph, None).paragraph_format
                    self.assertEqual(layout.space_before.pt, 0 if layout.page_break_before else 21)
                    if report._paragraph_text(paragraph) in ("Введение", "Выводы", "Список использованных источников"):
                        self.assertTrue(layout.page_break_before)
            for table in tables:
                preferred = table.find(f"{report.W}tblPr/{report.W}tblW")
                self.assertEqual(preferred.get(report.W + "type"), "pct")
                self.assertEqual(preferred.get(report.W + "w"), "5000")
                self.assertEqual(table.find(f"{report.W}tblPr/{report.W}tblLayout").get(report.W + "type"), "autofit")

            self.assertEqual(values(tables[-1], 2), ["1", "2,346", "1,235", "4,568",
                             "12,346", "23,457", "12,345"])

    def test_table_4_continuation_when_word_is_unavailable(self):
        from sections import word_pagination as paging

        png = BytesIO()
        Image.new("RGB", (10, 10), "white").save(png, format="PNG")
        self.rows[:] = [dict(self.row, i=index, x_m=index * 0.1, coolant_flow_order=index)
                        for index in range(1, 21)]
        self.rows[-1].update(dx_to_next_m=None, ds_to_next_m=None, wall_area_to_next_m2=None)
        with TemporaryDirectory() as directory:
            target = Path(directory) / "report.docx"
            with (
                patch.object(report, "coolant_paths", return_value=[self.rows]),
                patch.object(report, "_selected_sections", return_value=self.rows),
                patch.object(report, "_scheme", return_value=png.getvalue()),
                patch.object(report, "_profile", return_value=png.getvalue()),
                patch.object(report, "_fill_paragraphs"),
                patch.object(report, "replace_calculation_text"),
                patch.object(paging, "_available_backends", return_value=[]),
            ):
                report.write_word_report(target, self.result, self.config)
            with ZipFile(target) as exported:
                self.assertIsNone(exported.testzip())
                doc = parse_xml(exported.read(report.DOCUMENT_XML))
            parts = [(table, caption, headers) for table, caption, number, headers in paging._tables(doc) if number == 4]
            self.assertGreater(len(parts), 1)
            sections = []
            for index, (table, caption, headers) in enumerate(parts):
                self.assertEqual(headers, 2)
                if index:
                    self.assertEqual(paging._text(caption), "Продолжение таблицы 4")
                    self.assertTrue(paging._has_page_break(caption))
                preferred = table.find(f"{report.W}tblPr/{report.W}tblW")
                self.assertEqual(preferred.get(report.W + "type"), "pct")
                self.assertEqual(preferred.get(report.W + "w"), "5000")
                self.assertEqual(text(table, 1, 4), "м2")
                exponent = cell(table, 1, 4).find(f".//{report.W}r[{report.W}t='2']/{report.W}rPr/{report.W}vertAlign")
                self.assertEqual(exponent.get(report.W + "val"), "superscript")
                sections.extend(text(table, row, 0) for row in range(headers, len(table.findall(report.W + "tr"))))
            self.assertEqual(sections, [str(index) for index in range(1, 21)])


if __name__ == "__main__":
    unittest.main()


