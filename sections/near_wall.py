"""Convection from the prescribed near-wall gas layer, equations (4.3)–(4.4)."""

import math

from scipy.optimize import brentq


def add_layer_balance(rows, mode, layer, chamber, mass_flow, heat_capacity):
    temperature, cp_gas, cp_wall, gas_constant, viscosity, prandtl, nonisobaric, conductivity = (
        layer["temperature_k"], layer["cp_gas_j_kg_k"], layer["cp_at_wall_j_kg_k"],
        layer["gas_constant_j_kg_k"], layer["viscosity_pa_s"], layer["prandtl"],
        layer["nonisobaric_factor"], mode["wall_conductivity_w_m_k"],
    )
    if not all(math.isfinite(value) and value > 0 for value in (
        temperature, cp_gas, cp_wall, gas_constant, viscosity, prandtl, nonisobaric, conductivity,
        layer["mixture_ratio"], layer["excess_oxidizer"], mass_flow, heat_capacity,
    )):
        raise ValueError("Параметры пристеночного слоя, расход и теплоёмкость должны быть положительными.")
    constant_b = layer.get("b_coefficient")
    if constant_b is not None and (not math.isfinite(constant_b) or constant_b <= 0):
        raise ValueError("b_coefficient должен быть положительным.")
    if constant_b is None and not math.isclose(chamber.gamma, 1.2):
        raise ValueError("Для k, отличного от 1,2, задай b_coefficient по рис. 4.4.")

    diameter_throat = min(row["D_m"] for row in rows)
    cp_mean = (cp_gas + cp_wall) / 2
    s_factor = 2.065 * cp_mean * viscosity**0.15 / (gas_constant * temperature)**0.425
    q_factor = (nonisobaric * chamber.pressure_pa)**0.85 / (diameter_throat**0.15 * prandtl**0.58)

    def evaluate(row, wall_temperature):
        relative_wall_temperature = wall_temperature / temperature
        b = constant_b if constant_b is not None else (
            8.3605 + 0.46072 * relative_wall_temperature + 0.3452 * relative_wall_temperature**2
        ) * 1e-3
        s = s_factor * (temperature - wall_temperature) / (
            (1 + relative_wall_temperature)**0.595 * (3 + relative_wall_temperature)**0.15
        )
        q = b * (1 - row["beta"]**2) / row["D_over_D_throat"]**1.82 * q_factor * s
        return s, q

    flow = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    capacity_rate = mass_flow * heat_capacity
    inlet = flow[0]["coolant_inlet_T_K"]
    previous_row = None
    previous_flux = total_heat = 0.0
    coolant_temperature = inlet

    for row in flow:
        coolant_alpha = row["coolant_effective_alpha_W_m2_K"]
        wall_resistance = row["hot_wall_thickness_m"] / conductivity
        resistance = wall_resistance + 1 / coolant_alpha
        factor = 0.0
        if previous_row is not None:
            axial_first = previous_row if previous_row["i"] < row["i"] else row
            factor = axial_first["wall_area_to_next_m2"] / (2 * capacity_rate)
        base_temperature = coolant_temperature + factor * previous_flux

        # Substitute the trapezoidal coolant energy balance into the wall heat balance.
        def residual(wall_temperature):
            _, flux = evaluate(row, wall_temperature)
            return wall_temperature - base_temperature - (resistance + factor) * flux

        if base_temperature <= 0:
            raise ValueError("Тепловой баланс вышел за пределы положительных температур.")
        low, high = sorted((base_temperature, temperature))
        wall = brentq(residual, low, high)
        s, flux = evaluate(row, wall)
        rise = factor * (previous_flux + flux)
        if previous_row is not None:
            heat = capacity_rate * rise
            previous_row["coolant_heat_to_next_W"] = heat
            total_heat += heat
        coolant_temperature += rise
        row.update(
            near_wall_layer_T_K=temperature, convection_S=s, coolant_T_K=coolant_temperature,
            convective_heat_flux_W_m2=flux, wall_gas_side_T_K=wall,
            wall_coolant_side_T_K=coolant_temperature + flux / coolant_alpha,
            coolant_heat_to_next_W="",
        )
        previous_row, previous_flux = row, flux
    return inlet, coolant_temperature, total_heat
