# -*- mode: python ; coding: utf-8 -*-
import sys
import subprocess
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH).parent
icon = root / "packaging" / "horizon.ico"
subprocess.check_call([sys.executable, str(root / "horizon_ui.py"), str(icon)])
datas = [(str(root / name), ".") for name in ("Soplo_Table.csv", "variant.toml")]
datas.extend((str(table), "sections") for table in sorted((root / "sections").glob("*.csv"))
             if table.name == "appendix_a_properties.csv" or table.name.startswith("figure_"))
# RocketCEA reads _version.py from disk during import.
datas.extend(collect_data_files(
    "rocketcea", include_py_files=True,
    includes=["_version.py", "f.inp", "f.out", "temp.dat", "thermo.lib", "trans.lib"],
))

datas.append((str(root / "sections" / "word_template.docx"), "sections"))

analysis = Analysis(
    [str(root / "desktop.py")],
    pathex=[str(root)],
    datas=datas,
    hiddenimports=["PIL._tkinter_finder", "PIL._imagingtk"],
    hooksconfig={"matplotlib": {"backends": ["Agg", "TkAgg"]}},
)
if sys.platform == "win32":
    # Windows 10 and 11 supply their own UCRT. Keep the separately redistributable
    # MSVC runtime, but avoid shipping the build host's OS runtime DLLs.
    analysis.binaries = [
        item for item in analysis.binaries
        if Path(item[0]).name.lower() != "ucrtbase.dll"
        and not Path(item[0]).name.lower().startswith("api-ms-win-crt-")
    ]
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [], exclude_binaries=True, name="Q.cold",
    console=False, upx=False, icon=str(icon),
)
app = COLLECT(exe, analysis.binaries, analysis.datas, name="Q.cold", upx=False)
