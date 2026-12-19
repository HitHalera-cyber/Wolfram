"""First approximation of a liquid film with empirical recovery after gasification."""

from bisect import bisect_left
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class FilmResult:
    mass_flow_kg_s: float
    propellant_percent: float
    coolant_percent: float
    remaining_flow_kg_s: float
    injection_x_m: float
    liquid_length_m: float

    def summary(self):
        return (f"{self.mass_flow_kg_s:.2f} кг/с на завесу "
                f"({self.propellant_percent:.2f}% общего расхода, "
                f"{self.coolant_percent:.2f}% расхода охладителя). "
                f"После отбора в тракте {self.remaining_flow_kg_s:.2f} кг/с.")


def insert_film_station(contour, injection_x):
    axes = [x for x, _, _ in contour]
    if not axes[0] <= injection_x < axes[-1]:
        raise ValueError("Координата ввода завесы должна находиться между головкой и срезом.")
    index = bisect_left(axes, injection_x)
    if index < len(axes) and axes[index] == injection_x and contour[index][2]:
        return contour
    if index < len(axes) and axes[index] == injection_x:
        radius = contour[index][1]
        return [*contour[:index], (injection_x, radius, "ввод завесы"), *contour[index + 1:]]
    left, right = contour[index - 1:index + 1]
    radius = left[1] + (right[1] - left[1]) * (injection_x - left[0]) / (right[0] - left[0])
    return [*contour[:index], (injection_x, radius, "ввод завесы"), *contour[index:]]


def apply_liquid_film(rows, layer, coolant_flow, total_flow):
    """Set one mass takeoff in coolant order and one film profile in gas order."""
    injection_x = layer["film_x_m"]
    injection = next(row for row in rows if row["x_m"] == injection_x)
    film_flow = layer["film_mass_flow_kg_s"]
    remaining_flow = coolant_flow - film_flow
    if remaining_flow <= 0:
        raise ValueError("Расход на завесу должен быть меньше расхода охладителя в тракте.")
    source = min(rows, key=lambda row: row["coolant_flow_order"])
    if injection is source or injection["coolant_flow_order"] == len(rows):
        raise ValueError("Отбор на завесу должен находиться внутри охлаждающего тракта, между подачей и выходом.")
    destruction_temperature = layer["film_destruction_temperature_k"]
    if destruction_temperature <= injection["coolant_T_K"]:
        raise ValueError("Температура охладителя в точке отбора должна быть ниже температуры разрушения плёнки.")
    heat_flux = injection["gas_alpha_W_m2_K"] * (injection["near_wall_layer_T_K"] - destruction_temperature)
    if heat_flux <= 0 or not math.isfinite(heat_flux):
        raise ValueError("В точке ввода расчётный нагрев плёнки должен быть положительным.")
    # GRD §4.3: heat picked up by the film per unit length is πD times q.
    # The supplied enthalpy rise covers heating from the actual takeoff state
    # and any destruction enthalpy included by the user.
    liquid_length = layer["film_stability"] * film_flow * layer["film_enthalpy_rise_j_kg"] / (
        math.pi * injection["D_m"] * heat_flux
    )
    if not math.isfinite(liquid_length) or liquid_length <= 0:
        raise ValueError("Не удалось определить длину жидкой плёнки.")
    liquid_end = injection_x + liquid_length
    recovery_length = layer["film_recovery_length_m"]
    for row in rows:
        row["coolant_mass_flow_kg_s"] = (
            remaining_flow if row["coolant_flow_order"] >= injection["coolant_flow_order"] else coolant_flow
        )
        row["film_convective_factor"] = (
            min(1.0, max(0.0, (row["x_m"] - liquid_end) / recovery_length))
            if row["x_m"] >= injection_x else 1.0
        )
    return FilmResult(film_flow, 100 * film_flow / total_flow, 100 * film_flow / coolant_flow,
                      remaining_flow, injection_x, liquid_length)
