"""Validate user-defined compositions and encode them for RocketCEA."""

import math
import re
from hashlib import sha256


# Symbols in the atomic-weight table shipped with RocketCEA.
ELEMENTS = frozenset("""
    H D He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu
    Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba
    La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb
    Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf Es
""".split())
ATOM = re.compile(r"([A-Z][a-z]?)([0-9]+(?:\.[0-9]+)?)?")
SUBSCRIPTS = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")


def _composition(formula):
    if not isinstance(formula, str):
        raise ValueError("Химическая формула должна быть строкой.")
    formula = formula.strip().translate(SUBSCRIPTS)
    atoms = {}
    position = 0
    for token in ATOM.finditer(formula):
        if token.start() != position:
            break
        symbol, count = token.groups()
        if symbol not in ELEMENTS:
            raise ValueError(f"Элемент {symbol} отсутствует в таблице RocketCEA.")
        coefficient = float(count) if count else 1.0
        if not math.isfinite(coefficient) or coefficient <= 0:
            raise ValueError("Число атомов должно быть положительным.")
        atoms[symbol] = atoms.get(symbol, 0) + coefficient
        position = token.end()
    if position == 0 or position != len(formula):
        raise ValueError("Введи развёрнутую формулу без скобок, например C10H16.")
    if len(atoms) > 12 or not all(map(math.isfinite, atoms.values())):
        raise ValueError("RocketCEA принимает до 12 различных элементов в компоненте.")
    return " ".join(f"{symbol} {count:.10g}" for symbol, count in sorted(atoms.items()))


def component_card(name, component, role):
    if (not isinstance(name, str) or not name or not name[0].isalnum()
            or name != name.strip() or not name.isprintable()):
        raise ValueError("Название компонента должно начинаться с буквы или цифры.")
    if not isinstance(component, dict):
        raise ValueError(f"Настройки компонента «{name}» должны быть таблицей.")
    composition = _composition(component.get("formula"))
    enthalpy = component.get("enthalpy_kj_mol")
    temperature = component.get("temperature_k", 298.15)
    if type(enthalpy) not in (int, float) or not math.isfinite(enthalpy):
        raise ValueError(f"У компонента «{name}» укажи энтальпию образования в кДж/моль.")
    if type(temperature) not in (int, float) or not math.isfinite(temperature) or temperature <= 0:
        raise ValueError(f"У компонента «{name}» укажи положительную температуру в К.")
    keyword = "fuel" if role == "fuel" else "oxid"
    enthalpy_cal_mol = enthalpy * (1000 / 4.184)
    if not math.isfinite(enthalpy_cal_mol):
        raise ValueError(f"Энтальпия компонента «{name}» вне числового диапазона RocketCEA.")
    state = f"h,cal={enthalpy_cal_mol:.10g} t(k)={temperature:.10g} wt%=100"
    identity = sha256(f"{keyword} {composition}\n{state}".encode("ascii")).hexdigest()
    cea_name = "WLF" + identity[:12]
    header = f"{keyword} {cea_name} {composition}"
    if len(header) > 77 or len(state) > 77:
        raise ValueError(f"Карточка компонента «{name}» слишком длинная для RocketCEA.")
    return cea_name, f"{header}\n{state}"
