"""Preliminary convection-only heat balance for a single-layer wall."""

import math
from numbers import Real


def add_thermal_balance(rows, mode, mass_flow, heat_capacity, stagnation_temperature):
    gas_alpha = mode["gas_convection_w_m2_k"]
    wall_conductivity = mode["wall_conductivity_w_m_k"]
    recovery = mode["gas_recovery_factor"]
    if not all(
        isinstance(value, Real) and not isinstance(value, bool) and math.isfinite(value) and value > 0
        for value in (gas_alpha, wall_conductivity, mass_flow, heat_capacity)
    ) or not 0 <= recovery <= 1:
        raise ValueError("Проверь положительные коэффициенты и расход. Коэффициент восстановления должен быть от 0 до 1.")

    flow_rows = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    conductances = []
    for row in flow_rows:
        gas_temperature = row["T_K"]
        recovery_temperature = gas_temperature + recovery * (stagnation_temperature - gas_temperature)
        coolant_alpha = row["coolant_effective_alpha_W_m2_K"]
        wall_resistance = row["hot_wall_thickness_m"] / wall_conductivity
        conductance = 1 / (1 / gas_alpha + wall_resistance + 1 / coolant_alpha)
        conductances.append(conductance)
        row["gas_recovery_T_K"] = recovery_temperature
        row["coolant_heat_to_next_W"] = ""

    coolant_temperature = flow_rows[0]["coolant_inlet_T_K"]
    inlet_temperature = coolant_temperature
    total_heat = 0.0
    for index, (row, conductance) in enumerate(zip(flow_rows, conductances)):
        gas_temperature = row["gas_recovery_T_K"]
        flux = conductance * (gas_temperature - coolant_temperature)
        row.update(
            coolant_T_K=coolant_temperature,
            convective_heat_flux_W_m2=flux,
            wall_gas_side_T_K=gas_temperature - flux / gas_alpha,
            wall_coolant_side_T_K=coolant_temperature + flux / row["coolant_effective_alpha_W_m2_K"],
        )
        if index + 1 == len(flow_rows):
            break

        following = flow_rows[index + 1]
        axial_first = row if row["i"] < following["i"] else following
        capacity_rate = mass_flow * axial_first.get("coolant_segment_cp_j_kg_k", heat_capacity)
        half_area = axial_first["wall_area_to_next_m2"] / 2
        if half_area * conductance > capacity_rate:
            raise ValueError("Слишком крупный шаг для теплового баланса. Увеличь mesh.sections.")
        next_conductance = conductances[index + 1]
        next_gas_temperature = following["gas_recovery_T_K"]
        # Trapezoidal mean of the fluxes, solving implicitly for the outlet temperature.
        rise = half_area * (flux + next_conductance * (next_gas_temperature - coolant_temperature)) / (
            capacity_rate + half_area * next_conductance
        )
        heat = capacity_rate * rise
        row["coolant_heat_to_next_W"] = heat
        total_heat += heat
        coolant_temperature += rise
    return inlet_temperature, coolant_temperature, total_heat
