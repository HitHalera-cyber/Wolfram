"""Resolve Word page references using an installed document layout engine."""

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree

DOCUMENT_XML = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

DESTINATION = re.compile(r'^\s*(\d+)\s+\[.*\]\s+"(?:5F|_)Toc(\d+)"\s*$')
WORD_LAYOUT = r"""
$ErrorActionPreference = 'Stop'
if (-not (Test-Path 'Registry::HKEY_CLASSES_ROOT\Word.Application\CLSID')) { exit 2 }
$word = $null
$document = $null
try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $word.AutomationSecurity = 3
    $document = $word.Documents.Open($env:QCOLD_WORD_PATH, $false, $true, $false)
    $document.Bookmarks.ShowHidden = $true
    $document.Repaginate()
    foreach ($bookmark in $document.Bookmarks) {
        if ($bookmark.Name -match '^_Toc\d+$') {
            $range = $bookmark.Range
            $range.Collapse(1)
            Write-Output ($bookmark.Name + ' ' + $range.Information(1))
        }
    }
} finally {
    if ($document) { $document.Close(0) }
    if ($word) { $word.Quit(0) }
}
"""


def _word_pages(path):
    if sys.platform != "win32":
        return {}
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Word.Application\CLSID"):
            pass
    except OSError:
        return {}

    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell /= "System32/WindowsPowerShell/v1.0/powershell.exe"
    output = subprocess.check_output(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", WORD_LAYOUT],
        env={**os.environ, "QCOLD_WORD_PATH": str(path)}, text=True, timeout=90,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return dict(re.findall(r"^(_Toc\d+)\s+([1-9]\d*)\s*$", output, re.MULTILINE))


def _libreoffice_pages(path, work):
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    pdfinfo = shutil.which("pdfinfo")
    if not soffice or not pdfinfo:
        return {}
    export = 'pdf:writer_pdf_Export:{"ExportBookmarksToPDFDestination":{"type":"boolean","value":"true"}}'
    subprocess.run(
        [soffice, f"-env:UserInstallation={(work / 'profile').as_uri()}", "--headless",
         "--convert-to", export, "--outdir", str(work), str(path)],
        check=True, timeout=90, capture_output=True,
    )
    output = subprocess.check_output([pdfinfo, "-dests", str(work / path.with_suffix(".pdf").name)],
                                     text=True, timeout=15)
    return {"_Toc" + match[2]: match[1] for line in output.splitlines()
            if (match := DESTINATION.fullmatch(line))}


def cache_pages(path, *, required=False):
    """Fill cached page references, preserving the original DOCX and its native fields."""
    path = Path(path).resolve()
    with TemporaryDirectory(prefix="qcold-word-", dir=path.parent) as directory:
        work = Path(directory)
        replacement = work / path.name
        with ZipFile(path) as original:
            document = etree.fromstring(original.read(DOCUMENT_XML))
            fields = {}
            for field in document.iter(W + "fldSimple"):
                parts = field.get(W + "instr", "").split()
                if len(parts) == 2 and parts[0] == "PAGEREF":
                    fields[parts[1]] = field.find(f"{W}r/{W}t")
            pages = {}
            for layout in (_word_pages, lambda source: _libreoffice_pages(source, work)):
                try:
                    pages = layout(path)
                except (OSError, subprocess.SubprocessError):
                    continue
                if fields and fields.keys() <= pages.keys():
                    break
            else:
                if required:
                    raise RuntimeError(f"Could not resolve Word page numbers: {sorted(fields.keys() - pages.keys())}")
                return False
            for anchor, field in fields.items():
                field.text = pages[anchor]
            updated = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
            with ZipFile(replacement, "w", compression=ZIP_DEFLATED) as output:
                for name in original.namelist():
                    output.writestr(name, updated if name == DOCUMENT_XML else original.read(name))
        replacement.replace(path)
    return True


def has_page_numbers(path):
    with ZipFile(path) as report:
        document = etree.fromstring(report.read(DOCUMENT_XML))
    numbers = [field.findtext(f"{W}r/{W}t", default="") for field in document.iter(W + "fldSimple")
               if field.get(W + "instr", "").strip().startswith("PAGEREF ")]
    return bool(numbers) and all(number.isdecimal() and int(number) > 0 for number in numbers)
