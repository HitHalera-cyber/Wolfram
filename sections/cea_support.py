"""Use a RocketCEA data directory that the Fortran extension can read."""

import os
import sys
import tempfile
from functools import lru_cache
from math import isclose, isfinite
from pathlib import Path
from textwrap import wrap
from threading import Lock
from types import SimpleNamespace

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


def equilibrium_heat_capacity(operating, mixture_ratio):
    """Return a calculator of equilibrium Cp at chamber pressure and specified temperature."""
    import rocketcea.cea_obj as raw_cea

    cea = create_cea(
        fuelName=operating["fuel"],
        oxName=operating["oxidizer"],
        custom_components=operating.get("custom_components"),
    ).cea_obj
    pressure_bar = operating["chamber_pressure_pa"] / 100_000
    if not all(isfinite(value) and value > 0 for value in (pressure_bar, mixture_ratio)):
        raise ValueError("Для равновесной теплоёмкости нужны положительные давление и O/F пристенка.")
    reactants = tuple(
        line for card in cea.cea_deck for line in ((card,) if isinstance(card, str) else card)
    )
    engine = raw_cea.py_cea
    wall_case = SimpleNamespace(desc=None)

    def solve(temperature, exclusions=()):
        # RocketCEA 1.2.3 exposes TP through its Fortran input deck, without a Python wrapper.
        cards = (*reactants, f"prob tp p,bar={pressure_bar:.12g} t,k={temperature:.12g}",
                 f"o/f={mixture_ratio:.12g}", *exclusions, "output siunits short", "end")
        line_count = max(len(cards), raw_cea._NLines_Max_ever)
        if line_count > len(engine.cet_inp.inplines):
            raise ValueError("Список фаз для расчёта теплоёмкости превышает размер входных данных RocketCEA.")
        raw_cea._NLines_Max_ever = line_count
        for index in range(line_count):
            raw_cea.set_py_cea_line(index + 1, cards[index] if index < len(cards) else "")
        engine.prtout.ttt[0] = engine.prtout.cpr[0] = 0.0
        # Reuse the species library only within this wall case. The separate
        # marker makes ordinary RocketCEA runs reload their full species list.
        read_data = int(not exclusions or raw_cea._last_called is not wall_case)
        raw_cea._last_called = wall_case if exclusions else None
        engine.py_cea(cea.pathPrefix, "f.inp ", 0, read_data)
        solved_temperature = float(engine.prtout.ttt[0])
        cp = float(engine.prtout.cpr[0]) * 8314.51  # CEA stores Cp divided by its universal gas constant.
        if not (isclose(solved_temperature, temperature, rel_tol=1e-8) and isfinite(cp) and cp > 0):
            raise ValueError(f"RocketCEA не получила равновесную теплоёмкость при {temperature:.2f} К.")
        return cp

    # Wall Cp is a property of the gas. Get the condensed species for these
    # reactants from CEA's product table and exclude them from TP wall runs.
    with _creation_lock:
        solve(2000.0)
        condensed = tuple(dict.fromkeys(
            name.decode("ascii").strip()
            for name in engine.cdata.prod[int(engine.indx.ng) + 1:int(engine.indx.ngc) + 1]
            if name.strip()
        ))
    exclusions = wrap("omit " + " ".join(condensed), width=100, subsequent_indent=" ",
                      break_long_words=False, break_on_hyphens=False) if condensed else ()

    @lru_cache(maxsize=4096)
    def heat_capacity(temperature):
        with _creation_lock:
            return solve(temperature, exclusions)

    return heat_capacity
