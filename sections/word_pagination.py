"""Split report tables using the pages reported by an installed layout engine.

Only inspect throwaway, bookmarked copies with Word or LibreOffice. The final
DOCX is edited directly, so the template's embedded equations and fields are
 preserved. Without a layout engine, conservatively bounded table parts
 are kept together on their pages instead of silently omitting continuations.
"""

from base64 import b64encode
from copy import deepcopy
import os
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import warnings
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree


DOCUMENT = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
PREFIX = "QColdLayout"
CAPTION = re.compile(r"^(Продолжение таблицы|Таблица)\s+(\d+)(?:\s|$)")
DESTINATION = re.compile(r'^\s*(\d+)\s+\[.*\]\s+"(' + PREFIX + r'\w+)"\s*$')
EXPORT = 'pdf:writer_pdf_Export:{"ExportBookmarksToPDFDestination":{"type":"boolean","value":"true"}}'
WORD_VBS = r"""
Option Explicit
Dim word, doc, owned, failure, detail
Set word = Nothing
Set doc = Nothing
owned = False
On Error Resume Next
Call Measure
failure = Err.Number
detail = Err.Description
Err.Clear
If Not (doc Is Nothing) Then doc.Close 0
If owned Then word.Quit 0
If failure <> 0 Then
    WScript.StdErr.WriteLine "Word pagination: " & failure & " " & detail
    WScript.Quit 1
End If

Sub Measure()
    Dim mark, span, page
    Set word = CreateObject("Word.Application")
    ' Do not close or change the settings of an existing editing session.
    owned = (word.Documents.Count = 0 And Not word.Visible)
    If owned Then
        word.DisplayAlerts = 0
        word.AutomationSecurity = 3
    End If
    ' Open only an expendable read-only probe, with Visible=False.
    Set doc = word.Documents.Open(WScript.Arguments(0), False, True, False, , , , , , , , False)
    doc.Repaginate
    For Each mark In doc.Bookmarks
        If Left(mark.Name, 11) = "QColdLayout" Then
            Set span = mark.Range.Duplicate
            span.Collapse 1
            ' Native VBScript late binding supports Word's indexed property.
            page = span.Information(3)
            WScript.Echo mark.Name & " " & CStr(page)
        End If
    Next
End Sub
"""
WORD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$word = $null
$doc = $null
$owned = $false
try {
    $word = New-Object -ComObject Word.Application
    $owned = ($word.Documents.Count -eq 0 -and -not $word.Visible)
    if ($owned) {
        $word.DisplayAlerts = 0
        $word.AutomationSecurity = 3
    }
    $missing = [Type]::Missing
    $doc = $word.Documents.Open($env:QCOLD_LAYOUT_PATH, $false, $true, $false,
        $missing, $missing, $missing, $missing, $missing, $missing, $missing, $false)
    $doc.Repaginate()
    foreach ($bookmark in $doc.Bookmarks) {
        if ($bookmark.Name.StartsWith('QColdLayout')) {
            $range = $bookmark.Range.Duplicate
            $range.Collapse(1)
            try { $page = $range.get_Information(3) }
            catch {
                try { $page = $range.Information(3) }
                catch {
                    $page = $range.GetType().InvokeMember('Information',
                        [Reflection.BindingFlags]::GetProperty, $null, $range, @([int]3))
                }
            }
            Write-Output ("{0} {1}" -f $bookmark.Name, $page)
        }
    }
} finally {
    if ($null -ne $doc) { $doc.Close(0) }
    if ($owned -and $null -ne $word) { $word.Quit(0) }
}
"""


def _text(element):
    return "".join(node.text or "" for node in element.iter(W + "t")).strip()


def _tables(document):
    """Return physical table data and logical caption number in document order."""
    for table in document.find(W + "body").findall(W + "tbl"):
        caption = table.getprevious()
        match = CAPTION.match(_text(caption)) if caption is not None and caption.tag == W + "p" else None
        if not match:
            continue
        rows = table.findall(W + "tr")
        headers = 0
        for row in rows:
            flag = row.find(f"{W}trPr/{W}tblHeader")
            if flag is None or flag.get(W + "val") in ("0", "false", "off"):
                break
            headers += 1
        if headers == 0:
            raise RuntimeError(f"Table {match[2]} has no repeatable header.")
        yield table, caption, int(match[2]), headers


def _write_document(source, destination, document):
    xml = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
    with ZipFile(source) as original, ZipFile(destination, "w", compression=ZIP_DEFLATED) as output:
        for name in original.namelist():
            output.writestr(name, xml if name == DOCUMENT else original.read(name))


def _with_probes(document):
    """Add temporary bookmarks around captions and each row's first paragraph."""
    probe = deepcopy(document)
    bookmark_id = 1 + max((int(node.get(W + "id")) for node in probe.iter(W + "bookmarkStart")), default=0)

    def bookmark(paragraph, name):
        nonlocal bookmark_id
        identifier = str(bookmark_id)
        bookmark_id += 1
        start = etree.Element(W + "bookmarkStart", {W + "id": identifier, W + "name": name})
        end = etree.Element(W + "bookmarkEnd", {W + "id": identifier})
        paragraph.insert(1 if paragraph.find(W + "pPr") is not None else 0, start)
        paragraph.append(end)

    expected = []
    for index, (table, caption, _, headers) in enumerate(_tables(probe)):
        name = f"{PREFIX}T{index}C"
        bookmark(caption, name)
        expected.append(name)
        for row_index, row in enumerate(table.findall(W + "tr")[headers:], headers):
            name = f"{PREFIX}T{index}R{row_index}"
            bookmark(row.find(f"{W}tc/{W}p"), name)
            expected.append(name)
    return probe, expected


def _powershell():
    command = shutil.which("powershell.exe")
    if command:
        return command
    system_root = os.environ.get("SystemRoot")
    if system_root:
        candidate = Path(system_root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _cscript():
    command = shutil.which("cscript.exe")
    if command:
        return command
    system_root = os.environ.get("SystemRoot")
    if system_root:
        candidate = Path(system_root) / "System32" / "cscript.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _read_word_pages(completed):
    if completed.returncode:
        raise RuntimeError(completed.stderr.strip() or completed.stdout.strip()
                           or f"Word layout process exited with {completed.returncode}.")
    return {match[1]: int(match[2]) for line in completed.stdout.splitlines()
            if (match := re.fullmatch(r"(" + PREFIX + r"\w+)\s+(\d+)", line.strip()))}


def _word_vbs_pages(path, work):
    script = work / "layout.vbs"
    script.write_text(WORD_VBS, encoding="ascii")
    completed = subprocess.run(
        [_cscript(), "//Nologo", "//B", str(script), str(path)],
        capture_output=True, text=True, errors="replace", timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return _read_word_pages(completed)


def _word_pages(path, work):
    env = dict(os.environ, QCOLD_LAYOUT_PATH=str(path))
    command = b64encode(WORD_SCRIPT.encode("utf-16le")).decode("ascii")
    completed = subprocess.run(
        [_powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        env=env, capture_output=True, text=True, errors="replace", timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return _read_word_pages(completed)


def _libreoffice_pages(path, work):
    pdf = work / path.with_suffix(".pdf").name
    pdf.unlink(missing_ok=True)
    subprocess.run(
        ["soffice", f"-env:UserInstallation={(work / 'profile').as_uri()}", "--headless",
         "--convert-to", EXPORT, "--outdir", str(work), str(path)],
        capture_output=True, check=True, timeout=60,
    )
    output = subprocess.check_output(["pdfinfo", "-dests", str(pdf)], text=True, timeout=15)
    return {match[2]: int(match[1]) for line in output.splitlines() if (match := DESTINATION.fullmatch(line))}


def _available_backends():
    if os.name == "nt":
        # Try COM directly, without depending on a particular registry view
        # (32-bit Office on 64-bit Windows, Click-to-Run, etc.). VBScript has
        # reliable access to Range.Information; PowerShell is the alternative.
        if _cscript():
            yield _word_vbs_pages
        if _powershell():
            yield _word_pages
    if shutil.which("soffice") and shutil.which("pdfinfo"):
        yield _libreoffice_pages


def _page_break_before(paragraph):
    properties = paragraph.find(W + "pPr")
    if properties is None:
        properties = etree.Element(W + "pPr")
        paragraph.insert(0, properties)
    flag = properties.find(W + "pageBreakBefore")
    if flag is None:
        flag = etree.Element(W + "pageBreakBefore")
        index = 0
        while index < len(properties) and properties[index].tag in (W + "pStyle", W + "keepNext", W + "keepLines"):
            index += 1
        properties.insert(index, flag)
    flag.set(W + "val", "1")
    spacing = properties.find(W + "spacing")
    if spacing is not None:
        spacing.set(W + "before", "0")


def _has_page_break(paragraph):
    flag = paragraph.find(f"{W}pPr/{W}pageBreakBefore")
    return flag is not None and flag.get(W + "val") not in ("0", "false", "off")


def _continuation_caption(caption, number):
    paragraph = etree.Element(W + "p")
    properties = caption.find(W + "pPr")
    if properties is not None:
        paragraph.append(deepcopy(properties))
    run = etree.SubElement(paragraph, W + "r")
    original_run = caption.find(W + "r")
    if original_run is not None and original_run.find(W + "rPr") is not None:
        run.append(deepcopy(original_run.find(W + "rPr")))
    etree.SubElement(run, W + "t").text = f"Продолжение таблицы {number}"
    _page_break_before(paragraph)
    return paragraph


def _unique_header_objects(document, header):
    """Give cloned MathType previews new shape/object identities."""
    namespaces = {"v": "urn:schemas-microsoft-com:vml", "o": "urn:schemas-microsoft-com:office:office"}
    shapes = document.xpath(".//v:shape/@id", namespaces=namespaces)
    ids = document.xpath(".//o:OLEObject/@ObjectID", namespaces=namespaces)
    shape_id = max((int(value[8:]) for value in shapes if re.fullmatch(r"_x0000_i\d+", value)), default=1024)
    object_id = max((int(value[1:]) for value in ids if re.fullmatch(r"_\d+", value)), default=1000000000)
    replacements = {}
    for shape in header.xpath(".//v:shape", namespaces=namespaces):
        shape_id += 1
        old = shape.get("id")
        new = f"_x0000_i{shape_id}"
        shape.set("id", new)
        if old is not None:
            replacements[old] = new
    for obj in header.xpath(".//o:OLEObject", namespaces=namespaces):
        old = obj.get("ShapeID")
        if old in replacements:
            obj.set("ShapeID", replacements[old])
        object_id += 1
        obj.set("ObjectID", f"_{object_id}")
    for node in list(header.iter()):
        for attr in tuple(node.attrib):
            if etree.QName(attr).localname in {"paraId", "textId", "anchorId"}:
                del node.attrib[attr]
        if node.tag in {W + "bookmarkStart", W + "bookmarkEnd"}:
            node.getparent().remove(node)


def _split(document, table, caption, number, headers, split_index):
    rows = table.findall(W + "tr")
    if not headers < split_index < len(rows):
        raise RuntimeError("Cannot create a continuation without data on both pages.")
    continuation = deepcopy(table)
    for row in continuation.findall(W + "tr")[headers:]:
        continuation.remove(row)
    next_caption = _continuation_caption(caption, number)
    table.addnext(next_caption)
    next_caption.addnext(continuation)
    for row in continuation.findall(W + "tr"):
        _unique_header_objects(document, row)
    # Move, rather than clone, all data rows to avoid duplicating values/IDs.
    for row in rows[split_index:]:
        continuation.append(row)


def _advance(document, pages):
    """Resolve the first crossing only, since it can shift subsequent pages."""
    for index, (table, caption, number, headers) in enumerate(_tables(document)):
        rows = table.findall(W + "tr")
        if len(rows) <= headers:
            continue
        caption_page = pages[f"{PREFIX}T{index}C"]
        initial = pages[f"{PREFIX}T{index}R{headers}"]
        if initial != caption_page:
            if _has_page_break(caption):
                raise RuntimeError(f"Table {number} header and first row cannot fit on a page.")
            previous = caption.getprevious()
            if previous is not None and previous.tag == W + "p" and not _text(previous) and not any(
                node.tag in {W + "br", W + "drawing", W + "object", W + "sectPr"} for node in previous.iter()
            ):
                previous.getparent().remove(previous)
            _page_break_before(caption)
            return True
        for row_index in range(headers + 1, len(rows)):
            if pages[f"{PREFIX}T{index}R{row_index}"] != initial:
                _split(document, table, caption, number, headers, row_index)
                return True
    return False


def _keep_with_next(paragraph, enabled):
    properties = paragraph.find(W + "pPr")
    if properties is None:
        properties = etree.Element(W + "pPr")
        paragraph.insert(0, properties)
    flag = properties.find(W + "keepNext")
    if flag is None:
        flag = etree.Element(W + "keepNext")
        properties.insert(1 if properties.find(W + "pStyle") is not None else 0, flag)
    flag.set(W + "val", "1" if enabled else "0")


def _keep_table_parts(document):
    """Keep each caption and its physical table together after pagination.

    This also protects against small layout changes when Word updates fields,
    changes the printer, or uses slightly different font metrics.
    """
    for table, caption, _, _ in _tables(document):
        _keep_with_next(caption, True)
        rows = table.findall(W + "tr")
        for index, row in enumerate(rows):
            for paragraph in row.iter(W + "p"):
                _keep_with_next(paragraph, index < len(rows) - 1)


def _page_size(document):
    section = document.find(f"{W}body/{W}sectPr")
    size = section.find(W + "pgSz") if section is not None else None
    margins = section.find(W + "pgMar") if section is not None else None

    def dimension(axis, first, second, default):
        total = int(size.get(W + axis, default)) if size is not None else default
        used = sum(int(margins.get(W + name, "1440")) for name in (first, second)) if margins is not None else 2880
        return max(120, (total - used) / 20)

    return dimension("w", "left", "right", 11906), dimension("h", "top", "bottom", 16838)


def _row_height(row, column_widths):
    """Conservative height estimate in points for a 12 pt report table."""
    height = row.find(f"{W}trPr/{W}trHeight")
    minimum = int(height.get(W + "val", "0")) / 20 if height is not None else 0
    if height is not None and height.get(W + "hRule") == "exact":
        return max(minimum, 1)
    maximum = 0
    offset = 0
    for cell in row.findall(W + "tc"):
        span = cell.find(f"{W}tcPr/{W}gridSpan")
        count = int(span.get(W + "val", "1")) if span is not None else 1
        width = max(12, sum(column_widths[offset:offset + count]) - 9)
        offset += count
        cell_height = 0
        for paragraph in cell.findall(W + "p"):
            font = paragraph.find(f"{W}pPr/{W}rPr/{W}sz")
            points = float(font.get(W + "val", "24")) / 2 if font is not None else 12
            content = "".join(node.text or "" for node in paragraph.iter()
                              if etree.QName(node).localname == "t")
            # Digits and punctuation use narrower glyphs than ordinary text.
            estimate = sum(points * (0.28 if char in " .,·" else 0.53 if char.isdigit() else 0.62)
                           for char in content)
            lines = max(1, math.ceil(estimate / width))
            spacing = paragraph.find(f"{W}pPr/{W}spacing")
            gap = sum(int(spacing.get(W + name, "0")) / 20 for name in ("before", "after")) if spacing is not None else 0
            visual = points * 1.4 * lines
            for shape in paragraph.xpath('.//*[local-name()="shape"]'):
                match = re.search(r"height:([\d.]+)pt", shape.get("style", ""))
                if match is not None:
                    visual = max(visual, float(match[1]) + 3)
            cell_height += visual + gap
        maximum = max(maximum, cell_height)
    return max(minimum, maximum + 2, 16)


def _fallback_paginate(document):
    """Guarantee explicit, bounded continuations even without Word/LO.

    The first part reserves about half a page for the preceding report text;
    subsequent parts may use most of their explicitly started pages. Keep the
    caption and all rows together so the layout application moves a whole
    part, rather than producing an unlabelled automatic continuation. This
    is deliberately conservative; measured pagination is always preferred.
    """
    width, height = _page_size(document)
    for table, caption, number, headers in list(_tables(document)):
        grid = table.findall(f"{W}tblGrid/{W}gridCol")
        weights = [max(1, int(col.get(W + "w", "1"))) for col in grid]
        columns = [width * value / sum(weights) for value in weights] if weights else [width]
        part = table
        label = caption
        first = not _text(label).startswith("Продолжение таблицы")
        while True:
            rows = part.findall(W + "tr")
            if len(rows) <= headers:
                break
            # The first portion may share a page with equations and prose.
            # A conservative cap also ensures even the shorter, compact
            # 20-section tables get their explicit continuation on Windows
            # when the actual layout engine is unavailable.
            budget = height * (0.47 if first else 0.85) - 32
            used = sum(_row_height(row, columns) for row in rows[:headers])
            split_index = headers
            for row in rows[headers:]:
                row_height = _row_height(row, columns)
                if split_index > headers and (used + row_height > budget or
                                               (first and split_index - headers >= 16)):
                    break
                used += row_height
                split_index += 1
            if split_index >= len(rows):
                break
            _split(document, part, label, number, headers, split_index)
            label = part.getnext()
            part = label.getnext()
            first = False
    _keep_table_parts(document)


def paginate_word_report(path, *, strict=False):
    """Split at measured page boundaries and preserve the original on failure.

    Returns True when a layout engine verified every table part fits its page;
    False when conservative table continuations were produced without a renderer.
    """
    path = Path(path).resolve()
    backends = list(_available_backends())
    with ZipFile(path) as original:
        original_xml = original.read(DOCUMENT)
    for backend in backends:
        try:
            document = etree.fromstring(original_xml)
            with TemporaryDirectory(prefix="qcold-layout-", dir=path.parent) as directory:
                work = Path(directory)
                probe_path = work / "probe.docx"
                # Repaginate after each split; adding the caption consumes space
                # on the following page and may shift later tables.
                for _ in range(40):
                    probe, expected = _with_probes(document)
                    _write_document(path, probe_path, probe)
                    pages = backend(probe_path, work)
                    if any(name not in pages or pages[name] < 1 for name in expected):
                        raise RuntimeError("The layout engine did not locate all table rows.")
                    if not _advance(document, pages):
                        _keep_table_parts(document)
                        finished = work / "finished.docx"
                        _write_document(path, finished, document)
                        finished.replace(path)
                        return True
                raise RuntimeError("Page layout did not converge after 40 passes.")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            warnings.warn(f"Word pagination failed ({backend.__name__}): {error}", RuntimeWarning)
    if strict:
        raise RuntimeError("Could not verify report pagination with the installed layout engines.")
    # Never leave the original, unlabelled multi-page tables as the fallback.
    # Work from the pristine source, not a partially paginated failed probe.
    document = etree.fromstring(original_xml)
    _fallback_paginate(document)
    with TemporaryDirectory(prefix="qcold-fallback-", dir=path.parent) as directory:
        finished = Path(directory) / "finished.docx"
        _write_document(path, finished, document)
        finished.replace(path)
    return False


if __name__ == "__main__":
    paginate_word_report(Path(sys.argv[1]), strict=True)
