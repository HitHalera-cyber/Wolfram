"""Layout of a draft research report following GOST 7.32-2017."""

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .word_layout import W, set_report_font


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
        section.different_first_page_header_footer = False
        page_number = section._sectPr.find(qn("w:pgNumType"))
        if page_number is None:
            page_number = OxmlElement("w:pgNumType")
            section._sectPr.insert_element_before(page_number, "w:cols", "w:docGrid")
        page_number.set(qn("w:start"), "2")
        footer = section.footer.paragraphs[0]
        footer.clear()
        footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
        footer.paragraph_format.first_line_indent = Cm(0)
        field = OxmlElement("w:fldSimple")
        field.set(qn("w:instr"), " PAGE ")
        field.append(OxmlElement("w:r"))
        footer._p.append(field)
    for root in (report._element, *(section.footer._element for section in report.sections)):
        for run in root.iter(W + "r"):
            if run.find(W + "t") is not None or any(parent.tag == W + "fldSimple" for parent in run.iterancestors()):
                set_report_font(run)
    settings = report.settings.element
    update = settings.find(qn("w:updateFields"))
    if update is None:
        update = OxmlElement("w:updateFields")
        settings.append(update)
    update.set(qn("w:val"), "false")
    report.save(path)
