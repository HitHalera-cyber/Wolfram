"""Word page references and their optional cache from a paginated copy."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree


DOCUMENT_XML = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DESTINATION = re.compile(r'^\s*(\d+)\s+\[.*\]\s+"(?:5F|_)Toc(\d+)"\s*$')
_WORD_PAGE = re.compile(r"^(_Toc\d+)\s+(\d+)$")
_WORD_PAGINATION = """
$ErrorActionPreference = 'Stop'
$word = $null
$doc = $null
try {
    $word = New-Object -ComObject Word.Application
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $doc = $word.Documents.Open($env:QCOLD_REPORT_PATH, $false, $true, $false)
    $doc.Repaginate()
    $doc.Bookmarks.ShowHidden = $true
    foreach ($bookmark in $doc.Bookmarks) {
        if ($bookmark.Name -match '^_Toc[0-9]+$') {
            $range = $bookmark.Range
            $range.Collapse(1)
            Write-Output ("{0} {1}" -f $bookmark.Name, $range.Information(1))
        }
    }
}
finally {
    if ($null -ne $doc) { $doc.Close(0) }
    if ($null -ne $word) { $word.Quit(0) }
}
"""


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
        visible = []
        for run in list(link):
            if run.find(f"{W}rPr/{W}webHidden") is not None:
                link.remove(run)
            else:
                visible.extend(run.iter(W + "t"))
        if visible:
            visible[-1].text = "".join(node.text or "" for node in headings[anchor].iter(W + "t"))
        etree.SubElement(etree.SubElement(paragraph, W + "r"), W + "tab")
        field = etree.SubElement(paragraph, W + "fldSimple", {
            W + "instr": f" PAGEREF {anchor} \\h ", W + "dirty": "true",
        })
        etree.SubElement(etree.SubElement(field, W + "r"), W + "t")


def _pages_from_word(path):
    if sys.platform != "win32":
        return {}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Word.Application\CLSID"):
            pass
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _WORD_PAGINATION],
            env={**os.environ, "QCOLD_REPORT_PATH": str(path)}, check=True, capture_output=True,
            text=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, KeyError, subprocess.SubprocessError):
        return {}
    return {
        match[1]: match[2] for line in result.stdout.splitlines()
        if (match := _WORD_PAGE.fullmatch(line.strip()))
    }


def _pages_from_libreoffice(path):
    soffice, pdfinfo = shutil.which("soffice"), shutil.which("pdfinfo")
    if not soffice or not pdfinfo:
        return {}

    export = 'pdf:writer_pdf_Export:{"ExportBookmarksToPDFDestination":{"type":"boolean","value":"true"}}'
    with TemporaryDirectory(prefix="qcold-word-") as directory:
        work = Path(directory)
        try:
            subprocess.run(
                [soffice, f"-env:UserInstallation={(work / 'profile').as_uri()}", "--headless",
                 "--convert-to", export, "--outdir", directory, str(path)],
                check=True, capture_output=True, timeout=30,
            )
            destinations = subprocess.run(
                [pdfinfo, "-dests", str(work / path.with_suffix(".pdf").name)],
                check=True, capture_output=True, text=True, timeout=10,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return {}
    return {
        "_Toc" + match[2]: match[1]
        for line in destinations.splitlines()
        if (match := _DESTINATION.fullmatch(line))
    }


def refresh_contents_pages(path):
    # Read page numbers from a renderer without resaving the MathType objects.
    path = Path(path).resolve()
    pages = _pages_from_word(path) or _pages_from_libreoffice(path)
    if not pages:
        return False
    # Write beside the report so replacement remains atomic.
    with TemporaryDirectory(prefix=".qcold-word-", dir=path.parent) as directory:
        replacement = Path(directory) / path.name
        with ZipFile(path) as original:
            document = etree.fromstring(original.read(DOCUMENT_XML))
            for field in document.iter(W + "fldSimple"):
                instruction = field.get(W + "instr", "").split()
                if len(instruction) >= 2 and instruction[0] == "PAGEREF" and instruction[1] in pages:
                    field.find(f"{W}r/{W}t").text = pages[instruction[1]]
            updated = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
            with ZipFile(replacement, "w", compression=ZIP_DEFLATED) as output:
                for name in original.namelist():
                    output.writestr(name, updated if name == DOCUMENT_XML else original.read(name))
        replacement.replace(path)
    return True


if __name__ == "__main__":
    import sys

    if not refresh_contents_pages(sys.argv[1]):
        raise SystemExit("Unable to paginate the Word report.")
