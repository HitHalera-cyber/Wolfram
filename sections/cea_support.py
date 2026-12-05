"""Use a RocketCEA data directory that the Fortran extension can read."""

import os
import sys
import tempfile
from pathlib import Path


_temporary_data = None

# Appendix A of GRD.pdf, using stock RocketCEA cards for the two propellant roles.
FUEL_NAMES = ("UDMH", "A50", "Ethanol", "Kerosene", "NH3", "LH2", "CH4")
OXIDIZER_NAMES = ("LOX",)


def _propellant_name(name, choices, label):
    if isinstance(name, str):
        canonical = next((choice for choice in choices if choice.casefold() == name.strip().casefold()), None)
        if canonical is not None:
            return canonical
    names = ", ".join(choices)
    raise ValueError(f"{label} {name!r} не поддерживается в этой роли. Допустимые значения: {names}.")


def _usable_path(path):
    value = os.fspath(path)
    # The Fortran prefix buffer is 196 bytes, including a separator and a space.
    # The first space marks the end of the directory.
    return value.isascii() and len(value) <= 194 and not any(c.isspace() for c in value)


def _temporary_data_dir():
    global _temporary_data
    if _temporary_data is not None:
        return _temporary_data.name

    candidates = [Path(tempfile.gettempdir())]
    if sys.platform == "win32":
        from rocketcea.short_win_path import get_short_path_name

        candidates.extend((
            Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Documents",
            Path(os.environ.get("SystemRoot", r"C:\Windows")) / "Temp",
        ))
        candidates = [
            path if _usable_path(path) or not path.is_dir()
            else Path(get_short_path_name(str(path)))
            for path in candidates
        ]

    for parent in candidates:
        if not parent.is_dir() or not _usable_path(parent / "cea-12345678"):
            continue
        try:
            _temporary_data = tempfile.TemporaryDirectory(prefix="cea-", dir=parent)
        except OSError:
            continue
        return _temporary_data.name

    raise ValueError(
        "RocketCEA нужна доступная для записи временная папка с латинским путём без пробелов. "
        "Укажи такую папку в переменной среды TEMP в конфигурации запуска."
    )


def create_cea(*, fuelName, oxName, **options):
    fuel = _propellant_name(fuelName, FUEL_NAMES, "Горючее")
    oxidizer = _propellant_name(oxName, OXIDIZER_NAMES, "Окислитель")
    import rocketcea.cea_obj as raw_cea
    from rocketcea.cea_obj_w_units import CEA_Obj

    if not _usable_path(raw_cea.get_rocketcea_data_dir()):
        raw_cea.ROCKETCEA_DATA_DIR = _temporary_data_dir()
    return CEA_Obj(fuelName=fuel, oxName=oxidizer, **options)
