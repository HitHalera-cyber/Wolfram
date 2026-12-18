"""Layout of a draft research report following GOST 7.32-2017."""

from datetime import date

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph

from .word_contents import W


def add_front_matter(body, result, config):
    table_count = len(body.findall(W + "tbl"))
    figure_count = sum(
        "".join(t.text or "" for t in p.iter(W + "t")).startswith("Рисунок ")
        for p in body.findall(W + "p")
    )
    contents = body.find(W + "p")

    def add(text, *, center=False, bold=False, before=0, new_page=False):
        element = OxmlElement("w:p")
        contents.addprevious(element)
        paragraph = Paragraph(element, None)
        layout = paragraph.paragraph_format
        layout.page_break_before = new_page
        layout.space_before = Pt(before)
        layout.first_line_indent = Cm(0 if center else 1.25)
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.JUSTIFY
        paragraph.add_run(text).bold = bold
        return paragraph

    add("[Наименование организации]", center=True)
    add("УДК [указать]", before=20)
    add("УТВЕРЖДАЮ", before=24).alignment = WD_ALIGN_PARAGRAPH.RIGHT
    add("[Должность, подпись, И. О. Фамилия, дата]").alignment = WD_ALIGN_PARAGRAPH.RIGHT
    add("ОТЧЁТ", bold=True, center=True, before=72)
    add("О НАУЧНО-ИССЛЕДОВАТЕЛЬСКОЙ РАБОТЕ", bold=True, center=True)
    add("Расчёт регенеративного охлаждения камеры", bold=True, center=True, before=18)
    add("[Вид отчёта и шифр НИР]", center=True)
    add("Руководитель НИР __________________ [И. О. Фамилия]", before=72)
    add(f"[Город] {date.today().year}", center=True, before=70)
    add("РЕФЕРАТ", bold=True, center=True, new_page=True)
    add(f"Таблиц — {table_count}, рисунков — {figure_count}.")
    add("РЕГЕНЕРАТИВНОЕ ОХЛАЖДЕНИЕ, ТЕПЛООБМЕН, ТЕМПЕРАТУРА СТЕНКИ, ПОТЕРИ ДАВЛЕНИЯ, РАСЧЁТНАЯ СЕТКА.")
    add("Объект исследования — камера с трактом регенеративного охлаждения. "
        "Цель работы — расчёт теплового состояния стенки и параметров охладителя "
        "при заданных исходных данных.")
    source = config.get("cooling", {}).get("flow", {}).get("properties_source", "constant")
    source_label = {"constant": "постоянные значения", "appendix_a": "таблицы приложения А",
                    "coolprop": "CoolProp"}.get(source, source)
    add(f"Численный расчёт выполнен по {len(result.rows)} сечениям. Источник свойств охладителя — {source_label}.")
    if result.thermal is not None:
        temperature = f"{result.thermal.outlet_temperature_k:.2f}".replace(".", ",")
        add(f"Расчётная температура охладителя на выходе — {temperature} К.")


def format_page_layout(path):
    report = Document(path)
    normal = report.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(14)
    normal.font.color.rgb = RGBColor(0, 0, 0)
    layout = normal.paragraph_format
    layout.line_spacing = 1.5
    layout.first_line_indent = Cm(1.25)
    layout.space_before = layout.space_after = Pt(0)
    layout.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    for section in report.sections:
        section.page_width, section.page_height = Cm(21), Cm(29.7)
        section.left_margin, section.right_margin = Cm(3), Cm(1.5)
        section.top_margin = section.bottom_margin = Cm(2)
        section.footer_distance = Cm(1.1)
        section.different_first_page_header_footer = True
        footer = section.footer.paragraphs[0]
        footer.clear()
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        footer.paragraph_format.first_line_indent = Cm(0)
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), " PAGE ")
        field.append(OxmlElement("w:r"))
        footer._p.append(field)
    settings = report.settings.element
    update = settings.find(qn("w:updateFields"))
    if update is None:
        update = OxmlElement("w:updateFields")
        settings.append(update)
    update.set(qn("w:val"), "true")
    report.save(path)
