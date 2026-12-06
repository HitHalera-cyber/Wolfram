# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH).parent
datas = [(str(root / name), ".") for name in ("Soplo_Table.csv", "variant.toml")]
datas.extend((str(table), "sections") for table in sorted((root / "sections").glob("*.csv"))
             if table.name == "appendix_a_properties.csv" or table.name.startswith("figure_"))
# RocketCEA reads _version.py from disk during import.
datas.extend(collect_data_files(
    "rocketcea", include_py_files=True,
    includes=["_version.py", "f.inp", "f.out", "temp.dat", "thermo.lib", "trans.lib"],
))

analysis = Analysis(
    [str(root / "desktop.py")],
    pathex=[str(root)],
    datas=datas,
    hooksconfig={"matplotlib": {"backends": ["Agg"]}},
)
pyz = PYZ(analysis.pure)
exe = EXE(
    pyz, analysis.scripts, [], exclude_binaries=True, name="Wolfram",
    console=False, upx=False,
)
app = COLLECT(exe, analysis.binaries, analysis.datas, name="Wolfram", upx=False)
