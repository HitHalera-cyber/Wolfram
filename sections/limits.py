"""Check the prescribed cooling limits from table 5.1."""

import math
from dataclasses import dataclass
from operator import ge, gt

from .coolant_flow import COOLANT_NAMES
from .cooling import coolant_paths
from .coolant_properties import CRITICAL_TEMPERATURE_K


@dataclass(frozen=True)
class LimitCheck:
    name: str
    unit: str
    maximum: float
    limit: float
    maximum_section: dict
    first_exceeded: dict | None


def check_cooling_limits(rows, limits, chamber_pressure_pa):
    paths = coolant_paths(rows)
    flow = [row for path in paths for row in path]
    pressure_loss = [
        100 * (path[0]["coolant_pressure_pa"] - row["coolant_pressure_pa"]) / chamber_pressure_pa
        for path in paths for row in path
    ]
    metrics = (
        ("Температура охладителя", "К", "coolant_max_k",
         [row["coolant_T_K"] for row in flow]),
        ("Температура стенки со стороны газа", "К", "wall_gas_max_k",
         [row["wall_gas_side_T_K"] for row in flow]),
        ("Температура стенки со стороны охладителя", "К", "wall_coolant_max_k",
         [row["wall_coolant_side_T_K"] for row in flow]),
        ("Накопленные потери от давления в камере", "%", "pressure_loss_max_percent",
         pressure_loss),
    )
    checks = []
    for name, unit, key, values in metrics:
        if key == "coolant_max_k" and not limits.get("use_coolant_limit"):
            continue
        limit = limits[key]
        if not math.isfinite(limit) or limit <= 0:
            raise ValueError(f"В cooling.limits.{key} нужен положительный предел.")
        maximum, maximum_section = max(zip(values, flow), key=lambda pair: pair[0])
        violates = ge if key == "pressure_loss_max_percent" else gt
        first_exceeded = next((row for value, row in zip(values, flow) if violates(value, limit)), None)
        checks.append(LimitCheck(name, unit, maximum, limit, maximum_section, first_exceeded))
    return checks


def check_outlet_critical_temperature(rows):
    outlet = max((path[-1] for path in coolant_paths(rows)), key=lambda row: row["coolant_T_K"])
    coolant = COOLANT_NAMES[outlet["coolant_name"].casefold()]
    critical = CRITICAL_TEMPERATURE_K[coolant]
    temperature = outlet["coolant_T_K"]
    return LimitCheck(
        "Температура охладителя на выходе (Tкр)", "К", temperature, critical, outlet,
        outlet if temperature > critical else None,
    )
