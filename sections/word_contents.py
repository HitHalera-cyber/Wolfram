"""Build a plain, updatable native Word table of contents."""

from lxml import etree

DOCUMENT_XML = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _field_char(paragraph, kind, *, dirty=False):
    run = etree.SubElement(paragraph, W + "r")
    properties = {W + "fldCharType": kind}
    if dirty:
        properties[W + "dirty"] = "true"
    return etree.SubElement(run, W + "fldChar", properties).getparent()


def rebuild_contents(body):
    headings = {
        mark.get(W + "name"): paragraph
        for paragraph in body.findall(W + "p")
        for mark in paragraph.iter(W + "bookmarkStart")
    }
    settings = body.find(W + "sectPr")
    margins = settings.find(W + "pgMar")
    width = int(settings.find(W + "pgSz").get(W + "w"))
    page_width = width - int(margins.get(W + "left")) - int(margins.get(W + "right"))
    entries = []
    for paragraph in body.findall(W + "p"):
        link = paragraph.find(W + "hyperlink")
        if link is None:
            continue
        anchor = link.get(W + "anchor", "")
        if not anchor.startswith("_Toc"):
            continue
        if anchor not in headings:
            body.remove(paragraph)
            continue
        tabs = paragraph.find(f"{W}pPr/{W}tabs")
        if tabs is not None:
            for tab in tabs:
                if tab.get(W + "val") == "right":
                    tab.set(W + "pos", str(page_width))
        for child in list(paragraph):
            if child.tag not in (W + "pPr", W + "hyperlink"):
                paragraph.remove(child)
        runs = [run for run in link if run.find(f"{W}rPr/{W}webHidden") is None]
        visible = [node for run in runs for node in run.iter(W + "t")]
        if visible:
            visible[-1].text = "".join(node.text or "" for node in headings[anchor].iter(W + "t"))
        for run in runs:
            props = run.find(W + "rPr")
            if props is not None:
                for prop in list(props):
                    if prop.tag in (W + "rStyle", W + "color", W + "u"):
                        props.remove(prop)
            paragraph.append(run)
        paragraph.remove(link)
        style = paragraph.find(f"{W}pPr/{W}pStyle")
        level = 2 if style is not None and style.get(W + "val") == "21" else 1
        title = " ".join((node.text or "").strip() for node in visible).replace('"', '«').strip()
        entry = etree.SubElement(headings[anchor], W + "fldSimple", {
            W + "instr": f' TC "{title}" \\f Q \\l {level} ',
        })
        props = etree.SubElement(etree.SubElement(entry, W + "r"), W + "rPr")
        etree.SubElement(props, W + "vanish")
        etree.SubElement(etree.SubElement(paragraph, W + "r"), W + "tab")
        field = etree.SubElement(paragraph, W + "fldSimple", {W + "instr": f" PAGEREF {anchor} "})
        etree.SubElement(etree.SubElement(field, W + "r"), W + "t")
        entries.append(paragraph)
    if not entries:
        return
    first = entries[0]
    opening = _field_char(first, "begin", dirty=True)
    instruction = etree.SubElement(etree.SubElement(first, W + "r"), W + "instrText")
    instruction.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instruction.text = r' TOC \f Q \l "1-2" '
    separator = _field_char(first, "separate")
    start = int(first.find(W + "pPr") is not None)
    for position, field in enumerate((opening, instruction.getparent(), separator), start):
        first.insert(position, field)
    _field_char(entries[-1], "end")
