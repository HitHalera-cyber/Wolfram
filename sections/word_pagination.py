"""Resolve Word page references using an installed document layout engine."""

import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree

from .word_layout import split_tables

DOCUMENT_XML = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

DESTINATION = re.compile(r'^\s*(\d+)\s+\[.*\]\s+"((?:5F|_)Toc\d+|Qc(?:Row|Head)\d+)"\s*$')
WORD_LAYOUT = r"""
$ErrorActionPreference = 'Stop'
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
        if ($bookmark.Name -match '^(_Toc|QcRow|QcHead)\d+$') {
            $range = $bookmark.Range
            $range.Collapse(1)
            try {
                $page = $range.Information(1)
            } catch {
                $page = $range.GetType().InvokeMember('Information', 'GetProperty', $null, $range, @(1))
            }
            Write-Output ($bookmark.Name + ' ' + $page)
        }
    }
} finally {
    if ($document) { $document.Close(0) }
    if ($word) { $word.Quit(0) }
}
"""


def _word_pages(path, timeout):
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
        env={**os.environ, "QCOLD_WORD_PATH": str(path)}, text=True, timeout=timeout, stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    return dict(re.findall(r"^((?:_Toc|QcRow|QcHead)\d+)\s+([1-9]\d*)\s*$", output, re.MULTILINE))


def bundled_writer():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    soffice = Path(sys.executable).parent / "word-layout/program/soffice.com"
    return soffice if soffice.is_file() else None


def _windows_short_path(path):
    if sys.platform != "win32":
        return path
    import ctypes
    from ctypes import wintypes

    short_path = ctypes.WinDLL("kernel32", use_last_error=True).GetShortPathNameW
    short_path.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD)
    short_path.restype = wintypes.DWORD
    size = short_path(str(path), None, 0)
    if size:
        buffer = ctypes.create_unicode_buffer(size)
        if 0 < short_path(str(path), buffer, size) < size:
            return Path(buffer.value)
    return path


def _start_writer(command, **kwargs):
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return subprocess.Popen(command, **kwargs)

    # PyInstaller registers its DLL directory with Windows. A separate office
    # installation needs to resolve its own libraries when its process starts.
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    setter = kernel.SetDllDirectoryW
    setter.argtypes = (wintypes.LPCWSTR,)
    setter.restype = wintypes.BOOL
    original = str(sys._MEIPASS)
    if not setter(None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return subprocess.Popen(command, **kwargs)
    finally:
        setter(original)


def _libreoffice_pages(path, work, timeout):
    soffice = bundled_writer() or shutil.which("soffice") or shutil.which("libreoffice")
    pdfinfo = shutil.which("pdfinfo")
    if not soffice and sys.platform == "win32":
        roots = (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"))
        soffice = next((str(exe) for root in roots if root
                        if (exe := Path(root) / "LibreOffice/program/soffice.com").is_file()), None)
    if not soffice:
        return {}
    export = 'pdf:writer_pdf_Export:{"ExportBookmarksToPDFDestination":{"type":"boolean","value":"true"}}'
    pdf = work / path.with_suffix(".pdf").name
    pdf.unlink(missing_ok=True)
    render_dir = _windows_short_path(work)
    if Path(soffice).is_absolute():
        soffice = _windows_short_path(Path(soffice))
    command = [soffice, f"-env:UserInstallation={(render_dir / 'profile').as_uri()}", "--headless",
               "--norestore", "--nodefault", "--nofirststartwizard",
               "--convert-to", export, "--outdir", str(render_dir), path.name]
    with _start_writer(
        command, cwd=render_dir, env={**os.environ, "TEMP": str(render_dir), "TMP": str(render_dir)},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    ) as process:
        try:
            code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if sys.platform == "win32":
                taskkill = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/taskkill.exe"
                try:
                    subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"], timeout=5,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
                except (OSError, subprocess.SubprocessError):
                    pass
            if process.poll() is None:
                process.kill()
            raise
        if code:
            raise subprocess.CalledProcessError(code, command)
    if not pdf.is_file():
        raise FileNotFoundError("LibreOffice did not create the pagination PDF.")
    with ZipFile(path) as report:
        document = etree.fromstring(report.read(DOCUMENT_XML))
    numbering = document.find(f".//{W}sectPr/{W}pgNumType")
    offset = int(numbering.get(W + "start", "1")) - 1 if numbering is not None else 0
    if pdfinfo:
        output = subprocess.check_output([pdfinfo, "-dests", str(pdf)], text=True, timeout=15)
        return {match[2].replace("5FToc", "_Toc"): str(int(match[1]) + offset) for line in output.splitlines()
                if (match := DESTINATION.fullmatch(line))}
    from pypdf import PdfReader

    reader = PdfReader(pdf)
    return {name.removeprefix("/").replace("5FToc", "_Toc"): str(reader.get_destination_page_number(destination) + 1 + offset)
            for name, destination in reader.named_destinations.items()}


def _replace_document(path, replacement, document):
    updated = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
    with ZipFile(path) as original, ZipFile(replacement, "w", compression=ZIP_DEFLATED) as output:
        for name in original.namelist():
            output.writestr(name, updated if name == DOCUMENT_XML else original.read(name))


def cache_pages(path, *, required=False):
    """Split tables at measured page breaks and cache the table of contents."""
    path = Path(path).resolve()
    if has_page_numbers(path):
        return True
    deadline = time.monotonic() + (240 if required else 55)
    with TemporaryDirectory(prefix="qcold-word-", ignore_cleanup_errors=sys.platform == "win32") as directory:
        work = Path(directory)
        candidate = work / "report.docx"
        swap = work / "next.docx"
        shutil.copyfile(path, candidate)
        engines = [("Word", _word_pages, 20),
                   ("LibreOffice", lambda source, timeout: _libreoffice_pages(source, work, timeout), 35)]
        for attempt in range(5):
            with ZipFile(candidate) as original:
                document = etree.fromstring(original.read(DOCUMENT_XML))
            fields = {}
            for field in document.iter(W + "fldSimple"):
                parts = field.get(W + "instr", "").split()
                if len(parts) == 2 and parts[0] == "PAGEREF":
                    fields[parts[1]] = field
            rows = {node.get(W + "name") for node in document.iter(W + "bookmarkStart")
                    if node.get(W + "name", "").startswith("QcRow")}
            targets = fields.keys() | rows
            heading_pages = {}
            missing = targets
            failures = []
            for index, (engine, layout, limit) in enumerate(engines):
                timeout = min(limit, deadline - time.monotonic())
                if timeout <= 0:
                    break
                try:
                    pages = layout(candidate, timeout)
                except subprocess.TimeoutExpired as error:
                    failures.append(f"{engine} не завершил разметку за {error.timeout:g} с")
                    continue
                except (OSError, subprocess.SubprocessError):
                    failures.append(f"{engine} не смог обработать документ")
                    continue
                if len(targets - pages.keys()) < len(missing):
                    missing = targets - pages.keys()
                if fields and fields.keys() <= pages.keys():
                    if targets <= pages.keys():
                        engines.insert(0, engines.pop(index))
                        break
                    heading_pages = pages
            else:
                pages = heading_pages
                if not pages or required:
                    if required:
                        details = ", ".join(failures) or f"без номера осталось {len(missing)} закладок"
                        raise RuntimeError(f"Не удалось оформить оглавление и таблицы: {details}.")
                    return False
            if split_tables(document.find(W + "body"), pages):
                if attempt == 4:
                    if required:
                        raise RuntimeError("Разбивка таблиц не стабилизировалась. Отчёт не заменён.")
                    return False
                _replace_document(candidate, swap, document)
                swap.replace(candidate)
                continue
            for anchor, field in fields.items():
                paragraph = field.getparent()
                run = field.find(W + "r")
                run.find(W + "t").text = pages[anchor]
                paragraph.replace(field, run)
                # End the TOC field here. The resulting lines display in renderers
                # that do not evaluate Word fields, while retaining internal links.
                for child in list(paragraph.findall(W + "r")):
                    if child.find(W + "fldChar") is not None or child.find(W + "instrText") is not None:
                        paragraph.remove(child)
            # The report can be on a different drive from the temporary directory.
            # Replace it only after the complete file is staged on its own drive.
            with NamedTemporaryFile(prefix=".qcold-", suffix=".docx", dir=path.parent, delete=False) as file:
                replacement = Path(file.name)
            try:
                _replace_document(candidate, replacement, document)
                replacement.replace(path)
            finally:
                replacement.unlink(missing_ok=True)
            return True



def has_page_numbers(path):
    with ZipFile(path) as report:
        document = etree.fromstring(report.read(DOCUMENT_XML))
    entries = [paragraph for paragraph in document.findall(f"{W}body/{W}p")
               if paragraph.find(W + "hyperlink") is not None
               and (style := paragraph.find(f"{W}pPr/{W}pStyle")) is not None
               and style.get(W + "val") in ("11", "21")]
    numbers = [paragraph.findall(f"{W}r/{W}t") for paragraph in entries]
    return bool(numbers) and all(texts and (value := texts[-1].text or "").isdecimal()
                                 and int(value) > 0 for texts in numbers)
