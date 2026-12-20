"""Estimate equilibrium near-wall gas properties at chamber pressure."""

import math
from dataclasses import dataclass
from functools import lru_cache

import numpy as np
from scipy.optimize import brentq

from .cea_support import _creation_lock, create_cea


@dataclass(frozen=True)
class FrozenGas:
    temperature_k: float
    viscosity_pa_s: float
    gas_constant: float
    condensed_mass_fraction: float
    breakpoints_k: tuple
    cp_coefficients: tuple

    def heat_capacity(self, temperature_k):
        middle, upper = self.breakpoints_k
        interval = int(temperature_k > middle) + int(temperature_k > upper)
        return sum(coefficient * temperature_k**power
                   for coefficient, power in zip(self.cp_coefficients[interval], range(-2, 5)))


def frozen_wall_gas(operating):
    """Freeze chamber product abundances and sample their NASA Cp polynomials."""
    from rocketcea import py_cea

    pressure = operating["chamber_pressure_pa"]
    cea = create_cea(fuelName=operating["fuel"], oxName=operating["oxidizer"],
                     custom_components=operating.get("custom_components"), pressure_units="Pa",
                     temperature_units="K", viscosity_units="poise")

    @lru_cache(maxsize=2048)
    def state(ratio):
        # RocketCEA 1.2.3 exposes the product coefficients and abundances through
        # the Fortran common blocks. Copy the weighted coefficients before another solve.
        with _creation_lock:
            _, viscosity, _, _ = cea.get_Chamber_Transport(Pc=pressure, MR=ratio, frozen=1)
            index = cea.cea_obj.i_chm
            gas_count, count = map(int, (py_cea.indx.ng, py_cea.indx.ngc))
            amounts = py_cea.comp.en[:count, index]
            weights = py_cea.therm.mw[:count]
            total_mass = float(amounts @ weights)
            if not 0.999 <= total_mass <= 1.001 or gas_count <= 0:
                raise ValueError(f"RocketCEA не определила состав продуктов завесы при O/F = {ratio:g}.")
            coefficients = 8314.51 * np.einsum("s,sik->ki", amounts[:gas_count],
                                               py_cea.therm.coef[:gas_count, :7, :])
            result = FrozenGas(
                float(py_cea.prtout.ttt[index]), float(viscosity * 0.1),
                float(8314.51 * np.sum(amounts[:gas_count]) / total_mass),
                float(amounts[gas_count:] @ weights[gas_count:] / total_mass),
                tuple(map(float, py_cea.therm.tg[1:3])),
                tuple(tuple(map(float, values / total_mass)) for values in coefficients),
            )
        if not all(math.isfinite(value) and value > 0 for value in (
            result.temperature_k, result.viscosity_pa_s, result.gas_constant,
            result.heat_capacity(result.temperature_k),
        )):
            raise ValueError(f"RocketCEA вернула некорректные свойства газа завесы при O/F = {ratio:g}.")
        return result

    return state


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

    cp, viscosity, _, _ = cea.get_Chamber_Transport(Pc=pressure, MR=ratio, frozen=0)
    molar_mass, _ = cea.get_Chamber_MolWt_gamma(Pc=pressure, MR=ratio)
    if not all(math.isfinite(value) and value > 0 for value in (cp, viscosity, molar_mass)):
        raise ValueError("RocketCEA вернула некорректные свойства пристеночного газа.")

    return {
        "mixture_ratio": float(ratio),
        "excess_oxidizer": float(ratio / stoich),
        "cp_gas_j_kg_k": cp,
        "gas_constant_j_kg_k": 8314.46261815324 / molar_mass,
        "viscosity_pa_s": viscosity * 0.1,  # 1 poise = 0.1 Pa·s.
    }
