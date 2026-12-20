"""Interpolate SI data from GRD.pdf, Appendix A, tables A.1.2–A.10.2.

The helium units were checked against the printed cooling-capacity column.
The first five liquids use temperature tables with no pressure coordinate.
"""

import csv
import math
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from scipy.interpolate import RegularGridInterpolator


PROPERTY_KEYS = (
    "density_kg_m3", "specific_heat_j_kg_k", "viscosity_pa_s", "conductivity_w_m_k",
)

# GRD.pdf, Appendix A, characteristic-properties tables A.1.1–A.10.1.
CRITICAL_TEMPERATURE_K = {
    "UDMH": 523.0, "A50": 607.2, "Ethanol": 516.6, "H2O": 647.12,
    "Kerosene": 673.0, "He": 5.04, "NH3": 405.4, "LOX": 154.7,
    "LH2": 33.26, "CH4": 190.55,
}


@lru_cache(maxsize=1)
def _load_tables():
    samples = defaultdict(dict)
    path = Path(__file__).with_name("appendix_a_properties.csv")
    with path.open(newline="", encoding="utf-8") as file:
        for record in csv.DictReader(file):
            temperature = float(record["temperature_k"])
            pressure = float(record["pressure_pa"]) if record["pressure_pa"] else None
            samples[record["coolant"]][temperature, pressure] = [
                float(record[key]) for key in PROPERTY_KEYS
            ]
    tables = {}
    for name, points in samples.items():
        temperatures = sorted({t for t, _ in points})
        pressures = sorted({p for _, p in points})
        if pressures == [None]:
            axes = (temperatures,)
            values = [points[t, None] for t in temperatures]
        else:
            axes = (temperatures, pressures)
            values = [[points[t, p] for p in pressures] for t in temperatures]
        tables[name] = RegularGridInterpolator(axes, values)
    return tables


def appendix_properties(name, temperature_k, pressure_pa, *, extrapolate_kerosene=False):
    table = _load_tables()[name]
    coordinates = (temperature_k, pressure_pa)[:len(table.grid)]
    # Appendix A's kerosene table is one-dimensional. Extend only its upper
    # temperature end, using the last measured interval; all other source
    # ranges (including pressure) remain strict. This is diagnostic only.
    temperatures = table.grid[0]
    if (extrapolate_kerosene and name == "Kerosene" and len(table.grid) == 1
            and temperatures[-1] < temperature_k <= CRITICAL_TEMPERATURE_K[name]):
        weight = (temperature_k - temperatures[-1]) / (temperatures[-1] - temperatures[-2])
        values = table.values[-1] + weight * (table.values[-1] - table.values[-2])
        if not all(math.isfinite(value) and value > 0 for value in values):
            raise ValueError(f"{name}: экстраполяция при T={temperature_k:.2f} К дала недопустимые свойства.")
        return dict(zip(PROPERTY_KEYS, map(float, values)))
    try:
        values = table([coordinates])[0]
    except ValueError as error:
        ranges = [f"T={table.grid[0][0]:g}–{table.grid[0][-1]:g} К"]
        if len(table.grid) == 2:
            ranges.append(f"p={table.grid[1][0] / 1e6:g}–{table.grid[1][-1] / 1e6:g} МПа")
        raise ValueError(f"{name}: T={temperature_k:.2f} К, p={pressure_pa / 1e6:.3f} МПа "
                         f"вне диапазона приложения А ({', '.join(ranges)}). "
                         "Для этих условий нужны проверенные свойства охладителя из другого источника.") from error
    return dict(zip(PROPERTY_KEYS, map(float, values)))


def appendix_minimum_pressure(name):
    axes = _load_tables()[name].grid
    return float(axes[1][0]) if len(axes) == 2 else None


def appendix_temperature_range(name, *, extrapolate_kerosene=False):
    temperatures = _load_tables()[name].grid[0]
    high = float(temperatures[-1])
    if extrapolate_kerosene and name == "Kerosene":
        high = max(high, CRITICAL_TEMPERATURE_K[name])
    return float(temperatures[0]), high
