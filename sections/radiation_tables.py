"""Look up base gas emissivities from the digitized charts in figure 4.7."""

import csv
import math
from bisect import bisect_left
from functools import lru_cache
from pathlib import Path


CO2_EMISSIVITY_MAX_TEMPERATURE_K = 3800.0


@lru_cache(maxsize=2)
def _load_table(filename):
    with Path(__file__).with_name(filename).open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        _, *headings = next(reader)
        records = list(reader)
    order = sorted(range(len(headings)), key=lambda index: float(headings[index]))
    parameters = [float(headings[index]) for index in order]
    temperatures = [float(record[0]) for record in records]
    values = [
        [float(record[index + 1]) if record[index + 1] else None for index in order]
        for record in records
    ]
    return parameters, temperatures, values


def _bracket(axis, value, label):
    if not math.isfinite(value) or not axis[0] <= value <= axis[-1]:
        raise ValueError(f"{label}={value:g} вне диапазона таблицы [{axis[0]:g}, {axis[-1]:g}].")
    upper = bisect_left(axis, value)
    lower = upper if axis[upper] == value else upper - 1
    return lower, upper


def _interpolate(filename, temperature, optical_parameter, label):
    parameters, temperatures, values = _load_table(filename)
    p0, p1 = _bracket(parameters, optical_parameter, label)
    t0, t1 = _bracket(temperatures, temperature, "T, К")
    result = []
    for column in (p0, p1):
        low, high = values[t0][column], values[t1][column]
        if low is None or high is None:
            raise ValueError(f"В таблице для {label}={parameters[column]:g} нет участка при T={temperature:g} К.")
        if t0 == t1:
            result.append(low)
        else:
            fraction = (temperature - temperatures[t0]) / (temperatures[t1] - temperatures[t0])
            result.append(low + fraction * (high - low))
    if p0 == p1:
        return result[0]
    fraction = math.log(optical_parameter / parameters[p0]) / math.log(parameters[p1] / parameters[p0])
    return result[0] + fraction * (result[1] - result[0])


def h2o_base_emissivity(temperature_k, density_path_kg_m2):
    """Figure 4.7a, uncorrected water-vapor emissivity from the direct ε scale."""
    return _interpolate("figure_4_7a_h2o.csv", temperature_k, density_path_kg_m2, "ρH₂O·l, кг/м²")


def co2_emissivity(temperature_k, pressure_path_mpa_m):
    """Figure 4.7b, using the last temperature row above 3800 K."""
    if math.isfinite(temperature_k):
        temperature_k = min(temperature_k, CO2_EMISSIVITY_MAX_TEMPERATURE_K)
    log_emissivity = _interpolate("figure_4_7b_co2.csv", temperature_k, pressure_path_mpa_m, "pCO₂·l, МПа·м")
    return 10**log_emissivity


@lru_cache(maxsize=1)
def _load_beta_table():
    with Path(__file__).with_name("figure_4_7c_h2o_beta.csv").open(newline="", encoding="utf-8") as stream:
        reader = csv.reader(stream)
        _, *headings = next(reader)
        curves = {tuple(map(float, name.split(":"))): [] for name in headings}
        axis = []
        for coordinate, *values in reader:
            axis.append(float(coordinate))
            for curve, value in zip(curves.values(), values):
                curve.append(float(value) if value else None)
    return axis, curves


def h2o_pressure_correction(temperature_k, density_kg_m3, density_path_kg_m2, *, extrapolate_high=False):
    """Figure 4.7c, with reciprocal density interpolation to the infinite-density limit."""
    if not math.isfinite(density_path_kg_m2) or density_path_kg_m2 <= 0:
        raise ValueError("Для рис. 4.7в произведение ρH₂O·l должно быть положительным.")
    axis, curves = _load_beta_table()
    temperatures = sorted({t for _, t in curves})
    inverse_densities = sorted({1 / density for density, _ in curves})
    if not density_kg_m3 > 0:
        raise ValueError("Для рис. 4.7в нужна положительная плотность H₂O.")
    coordinate = math.log10(density_path_kg_m2)
    inverse_density = 1 / density_kg_m3
    x0, x1 = _bracket(axis, coordinate, "lg(ρH₂O·l)")
    if extrapolate_high and math.isfinite(temperature_k) and temperature_k > temperatures[-1]:
        t0, t1 = len(temperatures) - 2, len(temperatures) - 1
    else:
        t0, t1 = _bracket(temperatures, temperature_k, "T для рис. 4.7в, К")
    d0, d1 = _bracket(inverse_densities, inverse_density, "1/ρH₂O, м³/кг")

    def blend(lo, hi, fraction):
        return lo + fraction * (hi - lo)

    by_density = []
    for index in (d0, d1):
        density = 1 / inverse_densities[index] if inverse_densities[index] else math.inf
        by_temperature = []
        for t in (t0, t1):
            curve = curves[density, temperatures[t]]
            lo, hi = curve[x0], curve[x1]
            if lo is None or hi is None:
                raise ValueError(
                    f"На рис. 4.7в нет данных при lg(ρH₂O·l)={coordinate:g} "
                    f"для кривой ρ={density:g}, T={temperatures[t]:g} К."
                )
            by_temperature.append(lo if x0 == x1 else blend(lo, hi, (coordinate - axis[x0]) / (axis[x1] - axis[x0])))
        by_density.append(by_temperature[0] if t0 == t1 else blend(
            *by_temperature, (temperature_k - temperatures[t0]) / (temperatures[t1] - temperatures[t0])
        ))
    beta = by_density[0] if d0 == d1 else blend(
        *by_density, (inverse_density - inverse_densities[d0]) / (inverse_densities[d1] - inverse_densities[d0])
    )
    if beta <= 0:
        raise ValueError("Экстраполяция рис. 4.7в дала неположительную поправку H₂O.")
    return beta
