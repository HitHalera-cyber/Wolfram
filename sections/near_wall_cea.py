"""Estimate equilibrium near-wall gas properties at chamber pressure."""

import math

import numpy as np
from scipy.optimize import brentq

from .cea_support import create_cea


def calculate_near_wall_properties(operating, temperature, excess_component):
    pressure = operating["chamber_pressure_pa"]
    if not all(math.isfinite(value) and value > 0 for value in (pressure, temperature)):
        raise ValueError("Для расчёта пристеночного слоя нужны положительные давление и температура.")
    if excess_component not in ("fuel", "oxidizer"):
        raise ValueError("Выбери компонент в избытке.")

    cea = create_cea(
        fuelName=operating["fuel"],
        oxName=operating["oxidizer"],
        custom_components=operating.get("custom_components"),
        pressure_units="Pa",
        temperature_units="K",
        specific_heat_units="J/kg-K",
        viscosity_units="poise",
    )
    stoich = cea.getMRforER(ERphi=1.0)
    if not math.isfinite(stoich) or stoich <= 0:
        raise ValueError("RocketCEA не определила стехиометрическое O/F для этой пары.")

    # Scan from the composition nearest stoichiometry towards larger excess.
    limit = 0.1 if excess_component == "fuel" else 10.0
    start = 1 - 1e-6 if excess_component == "fuel" else 1 + 1e-6
    ratios = np.geomspace(stoich * start, stoich * limit, num=101)

    def residual(ratio):
        gas_temperature = cea.get_Tcomb(Pc=pressure, MR=ratio)
        if not math.isfinite(gas_temperature) or gas_temperature <= 0:
            raise ValueError(f"RocketCEA вернула некорректную температуру при O/F = {ratio:.6g}.")
        return gas_temperature - temperature

    previous = ratios[0]
    previous_error = residual(previous)
    ratio = previous if abs(previous_error) < 0.01 else None
    if ratio is None:
        for current in ratios[1:]:
            error = residual(current)
            if error * previous_error < 0:
                ratio = brentq(residual, *sorted((previous, current)))
                break
            if abs(error) < 0.01:
                ratio = current
                break
            previous, previous_error = current, error

    if ratio is None:
        lower, upper = sorted((ratios[0], ratios[-1]))
        raise ValueError(f"Целевая температура не найдена в диапазоне O/F от {lower:.6g} до {upper:.6g}.")
    if abs(residual(ratio)) >= 0.05:
        raise ValueError("RocketCEA не удалось подобрать состав с заданной температурой.")

    cp, viscosity, _, prandtl = cea.get_Chamber_Transport(Pc=pressure, MR=ratio, frozen=0)
    molar_mass, _ = cea.get_Chamber_MolWt_gamma(Pc=pressure, MR=ratio)
    if not all(math.isfinite(value) and value > 0 for value in (cp, viscosity, prandtl, molar_mass)):
        raise ValueError("RocketCEA вернула некорректные свойства пристеночного газа.")

    return {
        "mixture_ratio": float(ratio),
        "excess_oxidizer": float(ratio / stoich),
        "cp_gas_j_kg_k": cp,
        "gas_constant_j_kg_k": 8314.46261815324 / molar_mass,
        "viscosity_pa_s": viscosity * 0.1,  # 1 poise = 0.1 Pa·s.
        "prandtl": prandtl,
    }
