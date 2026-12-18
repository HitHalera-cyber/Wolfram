"""Word layout helpers for numbered equations and table continuations."""

from copy import deepcopy
import re

from lxml import etree

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
OFFICE = "{urn:schemas-microsoft-com:office:office}"
DISPLAY_TAIL = re.compile(r"[\s.,;]*(?:(?:мм|м|Па|МПа|кг/м|кДж/кг\*К|Вт/м)[²³23]?)?[\s.,;]*$")


def set_report_font(run):
    properties = run.find(W + "rPr")
    if properties is None:
        properties = etree.Element(W + "rPr")
        run.insert(0, properties)
    for name in ("rFonts", "sz", "szCs"):
        old = properties.find(W + name)
        if old is not None:
            properties.remove(old)
    properties.insert(0, etree.Element(W + "rFonts", {
        W + script: "Times New Roman" for script in ("ascii", "hAnsi", "eastAsia", "cs")
    }))
    for name in ("sz", "szCs"):
        size = etree.Element(W + name, {W + "val": "28"})
        tail = next((child for child in properties if etree.QName(child).localname in
                     {"highlight", "u", "effect", "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "lang",
                      "eastAsianLayout", "specVanish", "oMath", "rPrChange"}), None)
        if tail is None:
            properties.append(size)
        else:
            tail.addprevious(size)


def split_coolant_columns(table):
    """Repeat the section number when the coolant metrics span two table parts."""
    continuation = deepcopy(table)
    for part, indices in ((table, set(range(6))), (continuation, {0, *range(6, 11)})):
        grid = part.find(W + "tblGrid")
        for index, column in enumerate(list(grid)):
            if index not in indices:
                grid.remove(column)
        for row in part.findall(W + "tr"):
            for index, cell in enumerate(row.findall(W + "tc")):
                if index not in indices:
                    row.remove(cell)
    caption = etree.Element(W + "p")
    props = etree.SubElement(caption, W + "pPr")
    etree.SubElement(props, W + "keepNext")
    etree.SubElement(props, W + "ind", {W + "firstLine": "0"})
    etree.SubElement(props, W + "jc", {W + "val": "left"})
    run = etree.SubElement(caption, W + "r")
    etree.SubElement(run, W + "t").text = "Продолжение таблицы 6"
    set_report_font(run)
    table.addnext(caption)
    caption.addnext(continuation)
    return continuation


def fit_numeric_cells(tables):
    numeric = re.compile(r"[+−-]?(?:\d+(?:[,.]\d*)?|[,.]\d+)(?:[eE][+−-]?\d+)?")
    for table in tables:
        for cell in table.iter(W + "tc"):
            paragraphs = cell.findall(W + "p")
            if len(paragraphs) != 1:
                continue
            paragraph = paragraphs[0]
            text_nodes = list(paragraph.iter(W + "t"))
            value = "".join(node.text or "" for node in text_nodes).strip()
            if not numeric.fullmatch(value):
                continue
            properties = cell.get_or_add_tcPr()
            width = properties.find(W + "tcW")
            if width is None or width.get(W + "type") != "dxa":
                continue
            available = int(width.get(W + "w")) - 240
            if available <= 0:
                continue
            if properties.find(W + "noWrap") is None:
                properties.insert_element_before(etree.Element(W + "noWrap"), "w:tcMar", "w:vAlign")
            run = text_nodes[0].getparent()
            run_props = run.get_or_add_rPr()
            # Times New Roman digits at 14 pt are 7 pt wide. Condense only
            # where the fixed grid cannot accommodate the value.
            text_width = sum(140 if char.isdigit() else 92 for char in value)
            if text_width > available:
                for name in ("spacing", "fitText"):
                    old = run_props.find(W + name)
                    if old is not None:
                        run_props.remove(old)
                spacing = (available - text_width) // max(1, len(value) - 1)
                run_props.insert_element_before(etree.Element(W + "spacing", {W + "val": str(spacing)}),
                                                "w:w", "w:sz", "w:szCs")
                fit = etree.Element(W + "fitText", {W + "val": str(available)})
                run_props.insert_element_before(fit, "w:vertAlign", "w:rtl", "w:lang")


def format_equations(body):
    """Keep vector previews of the legacy equations without activating MathType."""
    section = body.find(W + "sectPr")
    margins = section.find(W + "pgMar")
    width = int(section.find(W + "pgSz").get(W + "w"))
    width -= int(margins.get(W + "left")) + int(margins.get(W + "right"))
    number = 0
    for paragraph in body.findall(W + "p"):
        objects = paragraph.findall(".//" + W + "object")
        text = "".join(node.text or "" for node in paragraph.iter(W + "t"))
        if len(objects) != 1 or not DISPLAY_TAIL.fullmatch(text):
            continue
        number += 1
        for inline in list(paragraph.iter(W + "tab")) + list(paragraph.iter(W + "br")):
            if inline.getparent().tag == W + "r":
                inline.getparent().remove(inline)
        for shape in objects[0].xpath('.//*[local-name()="shape"]'):
            shape_style = shape.get("style", "")
            horizontal = re.search(r"width:([\d.]+)pt", shape_style)
            vertical = re.search(r"height:([\d.]+)pt", shape_style)
            if horizontal and vertical:
                current = float(horizontal[1])
                maximum = width / 20 - 125
                if current > maximum > 0:
                    height = float(vertical[1]) * maximum / current
                    shape_style = shape_style.replace(horizontal[0], f"width:{maximum:.2f}pt", 1)
                    shape.set("style", shape_style.replace(vertical[0], f"height:{height:.2f}pt", 1))
        props = paragraph.get_or_add_pPr()
        layout = props.get_or_add_spacing()
        layout.set(W + "before", "280")
        layout.set(W + "after", "280")
        props.get_or_add_jc().val = 0
        indent = props.get_or_add_ind()
        for attribute in ("left", "right", "firstLine", "hanging"):
            indent.attrib.pop(W + attribute, None)
        indent.set(W + "firstLine", "0")
        tabs = props.get_or_add_tabs()
        tabs.clear()
        etree.SubElement(tabs, W + "tab", {W + "val": "center", W + "pos": str(width // 2)})
        etree.SubElement(tabs, W + "tab", {W + "val": "right", W + "pos": str(width)})
        prefix = etree.Element(W + "r")
        etree.SubElement(prefix, W + "tab")
        paragraph.insert(1, prefix)
        run = etree.SubElement(paragraph, W + "r")
        etree.SubElement(run, W + "tab")
        etree.SubElement(run, W + "t").text = f"({number})"
    for obj in list(body.iter(W + "object")):
        obj.tag = W + "pict"
        obj.attrib.clear()
        for child in list(obj):
            if etree.QName(child).localname == "OLEObject":
                obj.remove(child)
        for shape in obj.xpath('.//*[local-name()="shape"]'):
            shape.attrib.pop(OFFICE + "ole", None)


def mark_table_rows(body):
    """Anchor data rows so the layout engine can identify real page breaks."""
    index = max((int(mark.get(W + "id")) for mark in body.iter(W + "bookmarkStart")), default=0)
    for table in body.findall(W + "tbl"):
        for row in table.findall(W + "tr"):
            if row.find(f"{W}trPr/{W}tblHeader") is not None:
                continue
            paragraph = row.find(f"{W}tc/{W}p")
            if paragraph is None:
                continue
            index += 1
            identity = str(index)
            paragraph.insert(int(paragraph.find(W + "pPr") is not None),
                             etree.Element(W + "bookmarkStart", {W + "id": identity, W + "name": f"QcRow{identity}"}))
            etree.SubElement(paragraph, W + "bookmarkEnd", {W + "id": identity})


def split_tables(body, pages):
    """Start each continuation on its own page, with the original header rows."""
    changed = False
    for table in body.findall(W + "tbl"):
        previous = table.getprevious()
        while previous is not None:
            caption = "".join(node.text or "" for node in previous.iter(W + "t")).strip()
            reference = re.match(r"(?:Таблица|Продолжение таблицы)\s+(\d+)", caption)
            if reference or previous.tag == W + "tbl":
                break
            previous = previous.getprevious()
        if previous is None or not reference:
            continue
        rows = table.findall(W + "tr")
        headers = [row for row in rows if row.find(f"{W}trPr/{W}tblHeader") is not None]
        groups = []
        last_page = None
        for row in rows[len(headers):]:
            mark = next((node for node in row.iter(W + "bookmarkStart")
                         if node.get(W + "name", "").startswith("QcRow")), None)
            if mark is None or mark.get(W + "name") not in pages:
                break
            page = pages[mark.get(W + "name")]
            if page != last_page:
                groups.append([])
                last_page = page
            groups[-1].append(row)
        else:
            if len(groups) < 2:
                continue
            anchor = table
            for group in groups[1:]:
                note = etree.Element(W + "p")
                props = etree.SubElement(note, W + "pPr")
                for name in ("keepNext", "pageBreakBefore"):
                    etree.SubElement(props, W + name)
                etree.SubElement(props, W + "ind", {W + "firstLine": "0"})
                etree.SubElement(props, W + "jc", {W + "val": "left"})
                run = etree.SubElement(note, W + "r")
                etree.SubElement(run, W + "t").text = f"Продолжение таблицы {reference[1]}"
                set_report_font(run)
                continuation = etree.Element(W + "tbl")
                for properties in list(table)[:2]:
                    if properties.tag != W + "tr":
                        continuation.append(deepcopy(properties))
                for row in headers:
                    continuation.append(deepcopy(row))
                for row in group:
                    continuation.append(row)
                anchor.addnext(note)
                note.addnext(continuation)
                anchor = continuation
            changed = True
    return changed
