"""Look up base gas emissivities from the digitized charts in figure 4.7."""

import csv
import math
from bisect import bisect_left
from functools import lru_cache
from pathlib import Path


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
    """Figure 4.7b, carbon-dioxide emissivity after interpolating lg ε."""
    log_emissivity = _interpolate("figure_4_7b_co2.csv", temperature_k, pressure_path_mpa_m, "pCO₂·l, МПа·м")
    return 10**log_emissivity
