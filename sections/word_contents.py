"""Rebuild the template's native Word table of contents from its headings."""

from copy import deepcopy

from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt
from docx.styles.style import ParagraphStyle
from lxml import etree

DOCUMENT_XML = "word/document.xml"
STYLES_XML = "word/styles.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
HEADING_LEVELS = {"a": 1, "1": 1, "2": 2}


def format_contents_styles(styles):
    for style_id, indent in (("11", Cm(0)), ("21", Cm(0.5))):
        style = ParagraphStyle(styles.find(f"{W}style[@{W}styleId='{style_id}']"))
        style.font.size = Pt(12)
        layout = style.paragraph_format
        layout.alignment = WD_ALIGN_PARAGRAPH.LEFT
        layout.left_indent = indent
        layout.first_line_indent = Pt(0)
        layout.space_after = Pt(0)
        layout.line_spacing = 1.5


def _field_char(paragraph, kind, *, dirty=False):
    run = etree.SubElement(paragraph, W + "r")
    properties = {W + "fldCharType": kind}
    if dirty:
        properties[W + "dirty"] = "true"
    etree.SubElement(run, W + "fldChar", properties)
    return run


def rebuild_contents(body):
    paragraphs = body.findall(W + "p")
    styles = {}
    for paragraph in paragraphs:
        style = paragraph.find(f"{W}pPr/{W}pStyle")
        styles[paragraph] = style.get(W + "val") if style is not None else None

    contents_title = next(p for p in paragraphs if styles[p] == "a9")
    layout = contents_title.get_or_add_pPr()
    layout.get_or_add_pageBreakBefore().val = True
    first_heading = next(p for p in paragraphs if styles[p] in HEADING_LEVELS)
    templates = {
        style: next(p.find(W + "pPr") for p in paragraphs if styles[p] == style)
        for style in ("11", "21")
    }

    # The original TOC ends inside the introduction heading, after its cached entries.
    for field in first_heading.findall(f"{W}r/{W}fldChar"):
        if field.get(W + "fldCharType") == "end":
            field.getparent().remove(field)
    for paragraph in paragraphs[paragraphs.index(contents_title) + 1:paragraphs.index(first_heading)]:
        body.remove(paragraph)

    section = body.find(W + "sectPr")
    margins = section.find(W + "pgMar")
    width = int(section.find(W + "pgSz").get(W + "w"))
    page_width = width - int(margins.get(W + "left")) - int(margins.get(W + "right"))
    bookmark_id = 1 + max((int(mark.get(W + "id")) for mark in body.iter(W + "bookmarkStart")), default=0)
    chapter = subsection = 0
    entries = []
    for heading in paragraphs:
        style = styles[heading]
        level = HEADING_LEVELS.get(style)
        if level is None:
            continue
        title = "".join(node.text or "" for node in heading.iter(W + "t")).strip()
        if not title:
            continue

        mark = next(
            (mark for mark in heading.findall(W + "bookmarkStart") if mark.get(W + "name", "").startswith("_Toc")),
            None,
        )
        if mark is None:
            anchor = f"_Toc{bookmark_id}"
            heading.insert(1, etree.Element(W + "bookmarkStart", {W + "id": str(bookmark_id), W + "name": anchor}))
            etree.SubElement(heading, W + "bookmarkEnd", {W + "id": str(bookmark_id)})
            bookmark_id += 1
        else:
            anchor = mark.get(W + "name")

        layout = heading.get_or_add_pPr()
        layout.get_or_add_outlineLvl().val = level - 1
        if style == "1":
            chapter += 1
            subsection = 0
            title = f"{chapter} {title}"
        elif style == "2":
            subsection += 1
            title = f"{chapter}.{subsection} {title}"

        entry = etree.Element(W + "p")
        properties = deepcopy(templates[str(level) + "1"])
        entry.append(properties)
        for tab in properties.findall(f"{W}tabs/{W}tab"):
            if tab.get(W + "val") == "right":
                tab.set(W + "pos", str(page_width))
        link = etree.SubElement(entry, W + "hyperlink", {W + "anchor": anchor})
        etree.SubElement(etree.SubElement(link, W + "r"), W + "t").text = title
        etree.SubElement(etree.SubElement(entry, W + "r"), W + "tab")
        field = etree.SubElement(entry, W + "fldSimple", {W + "instr": f" PAGEREF {anchor} "})
        etree.SubElement(etree.SubElement(field, W + "r"), W + "t")
        first_heading.addprevious(entry)
        entries.append(entry)

    first = entries[0]
    opening = _field_char(first, "begin", dirty=True)
    instruction = etree.SubElement(etree.SubElement(first, W + "r"), W + "instrText")
    instruction.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instruction.text = r' TOC \u \h \z '
    separator = _field_char(first, "separate")
    for position, field in enumerate((opening, instruction.getparent(), separator), 1):
        first.insert(position, field)
    _field_char(entries[-1], "end")
