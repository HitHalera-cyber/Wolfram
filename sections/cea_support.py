"""Use a RocketCEA data directory that the Fortran extension can read."""

import os
import sys
import tempfile
from pathlib import Path
from threading import Lock

from .custom_components import component_card


_temporary_data = None
_creation_lock = Lock()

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


def create_cea(*, fuelName, oxName, custom_components=None, **options):
    import rocketcea.cea_obj as raw_cea
    from rocketcea.cea_obj_w_units import CEA_Obj

    definitions = custom_components or {}
    roles = (
        ("fuel", fuelName, raw_cea.fuelCards, raw_cea.add_new_fuel),
        ("oxidizer", oxName, raw_cea.oxCards, raw_cea.add_new_oxidizer),
    )
    with _creation_lock:
        if getattr(sys, "frozen", False) or not _usable_path(raw_cea.get_rocketcea_data_dir()):
            raw_cea.ROCKETCEA_DATA_DIR = _temporary_data_dir()
        selections = []
        added = []
        try:
            for role, name, catalog, register in roles:
                if name in definitions:
                    name, card = component_card(name, definitions[name], role)
                    register(name, card)
                    added.append((catalog, name))
                selections.append(name)
            return CEA_Obj(fuelName=selections[0], oxName=selections[1], **options)
        finally:
            # CEA_Obj copies the card references into its own input deck.
            for catalog, name in added:
                del catalog[name]
