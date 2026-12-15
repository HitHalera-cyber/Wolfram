"""Populate the distributed Word example with page numbers from LibreOffice."""

import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

from lxml import etree

DOCUMENT = "word/document.xml"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
DESTINATION = re.compile(r'^\s*(\d+)\s+\[.*\]\s+"(?:5F|_)Toc(\d+)"\s*$')


def cache_pages(path):
    export = 'pdf:writer_pdf_Export:{"ExportBookmarksToPDFDestination":{"type":"boolean","value":"true"}}'
    with TemporaryDirectory(prefix="qcold-word-example-", dir=path.parent) as directory:
        work = Path(directory)
        subprocess.run(
            ["soffice", f"-env:UserInstallation={(work / 'profile').as_uri()}", "--headless",
             "--convert-to", export, "--outdir", directory, str(path)],
            check=True, timeout=60,
        )
        lines = subprocess.check_output(
            ["pdfinfo", "-dests", str(work / path.with_suffix(".pdf").name)], text=True, timeout=10,
        ).splitlines()
        pages = {
            "_Toc" + match[2]: match[1] for line in lines if (match := DESTINATION.fullmatch(line))
        }
        replacement = work / path.name
        with ZipFile(path) as original:
            document = etree.fromstring(original.read(DOCUMENT))
            fields = {}
            for field in document.iter(W + "fldSimple"):
                parts = field.get(W + "instr", "").split()
                if len(parts) == 2 and parts[0] == "PAGEREF":
                    fields[parts[1]] = field.find(f"{W}r/{W}t")
            if not fields or not fields.keys() <= pages.keys():
                raise RuntimeError(f"Missing Word page numbers: {sorted(fields.keys() - pages.keys())}")
            for anchor, field in fields.items():
                field.text = pages[anchor]
            updated = etree.tostring(document, encoding="UTF-8", xml_declaration=True, standalone=True)
            with ZipFile(replacement, "w", compression=ZIP_DEFLATED) as output:
                for name in original.namelist():
                    output.writestr(name, updated if name == DOCUMENT else original.read(name))
        replacement.replace(path)


if __name__ == "__main__":
    cache_pages(Path(sys.argv[1]).resolve())
