"""Interpolate SI data from GRD.pdf, Appendix A, tables A.1.2–A.10.2.

The helium units were checked against the printed cooling-capacity column.
The first five liquids use temperature tables with no pressure coordinate.
"""

import csv
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from scipy.interpolate import RegularGridInterpolator


PROPERTY_KEYS = (
    "density_kg_m3", "specific_heat_j_kg_k", "viscosity_pa_s", "conductivity_w_m_k",
)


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


def appendix_properties(name, temperature_k, pressure_pa):
    table = _load_tables()[name]
    coordinates = (temperature_k, pressure_pa)[:len(table.grid)]
    try:
        values = table([coordinates])[0]
    except ValueError as error:
        ranges = [f"T={table.grid[0][0]:g}–{table.grid[0][-1]:g} К"]
        if len(table.grid) == 2:
            ranges.append(f"p={table.grid[1][0] / 1e6:g}–{table.grid[1][-1] / 1e6:g} МПа")
        raise ValueError(f"{name}: T={temperature_k:.2f} К, p={pressure_pa / 1e6:.3f} МПа "
                         f"вне диапазона приложения А ({', '.join(ranges)}).") from error
    return dict(zip(PROPERTY_KEYS, map(float, values)))
