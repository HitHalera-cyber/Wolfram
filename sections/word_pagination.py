"""Split report tables using the pages reported by an installed layout engine.

Only inspect throwaway, bookmarked copies with Word or LibreOffice. The final
DOCX is edited directly, so the template's embedded equations and fields are
preserved. If there is no layout engine, native repeat-header rows remain.
"""

from base64 import b64encode
from copy import deepcopy
import os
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
WORD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$word = $null
$doc = $null
$owned = $false
try {
    $word = New-Object -ComObject Word.Application
    if ($word.Documents.Count -ne 0) { throw 'Word returned an existing editing session.' }
    $owned = $true
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $doc = $word.Documents.Open($env:QCOLD_LAYOUT_PATH, $false, $true, $false)
    $doc.Repaginate()
    foreach ($bookmark in $doc.Bookmarks) {
        if ($bookmark.Name.StartsWith('QColdLayout')) {
            $range = $bookmark.Range.Duplicate
            $range.Collapse(1)
            try { $page = $range.Information(3) }
            catch {
                $page = $range.GetType().InvokeMember('Information',
                    [Reflection.BindingFlags]::GetProperty, $null, $range, @([int]3))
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


def _word_available():
    if os.name != "nt":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Word.Application\CLSID"):
            return bool(_powershell())
    except OSError:
        return False


def _word_pages(path, work):
    env = dict(os.environ, QCOLD_LAYOUT_PATH=str(path))
    command = b64encode(WORD_SCRIPT.encode("utf-16le")).decode("ascii")
    completed = subprocess.run(
        [_powershell(), "-NoProfile", "-NonInteractive", "-EncodedCommand", command],
        env=env, capture_output=True, text=True, errors="replace", timeout=60, check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {match[1]: int(match[2]) for line in completed.stdout.splitlines()
            if (match := re.fullmatch(r"(" + PREFIX + r"\w+)\s+(\d+)", line.strip()))}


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
    if _word_available():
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


def paginate_word_report(path, *, strict=False):
    """Split at measured page boundaries and preserve the original on failure.

    Returns True when a layout engine verified every table part fits its page;
    False when only native repeated headers are available.
    """
    path = Path(path).resolve()
    backends = list(_available_backends())
    if not backends:
        if strict:
            raise RuntimeError("No Word/LibreOffice layout engine is installed.")
        return False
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
                        finished = work / "finished.docx"
                        _write_document(path, finished, document)
                        finished.replace(path)
                        return True
                raise RuntimeError("Page layout did not converge after 40 passes.")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            warnings.warn(f"Word pagination failed ({backend.__name__}): {error}", RuntimeWarning)
    if strict:
        raise RuntimeError("Could not verify report pagination with the installed layout engines.")
    return False


if __name__ == "__main__":
    paginate_word_report(Path(sys.argv[1]), strict=True)
