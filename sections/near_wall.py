"""Convection from the prescribed near-wall gas layer, equations (4.3)–(4.4)."""

import math
from pathlib import Path

import numpy as np
from scipy.interpolate import RegularGridInterpolator
from scipy.optimize import brentq


def load_b_curve(gamma):
    gamma_values = [1.10, 1.15, 1.20, 1.25]
    if not gamma_values[0] <= gamma <= gamma_values[-1]:
        raise ValueError("Рис. 4.4 охватывает k от 1,10 до 1,25. Вне диапазона задай b_coefficient.")
    path = Path(__file__).with_name("figure_4_4_b.csv")
    samples = np.loadtxt(path, delimiter=",", skiprows=1)
    interpolator = RegularGridInterpolator(
        (samples[:, 0], gamma_values), samples[:, 1:] * 1e-3,
    )

    def coefficient(relative_temperature):
        if not 0 <= relative_temperature <= 1:
            raise ValueError("Относительная температура стенки вне диапазона рис. 4.4 (0–1).")
        return interpolator((relative_temperature, gamma)).item()

    return coefficient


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
    b_curve = load_b_curve(chamber.gamma) if constant_b is None else None

    diameter_throat = min(row["D_m"] for row in rows)
    cp_mean = (cp_gas + cp_wall) / 2
    s_factor = 2.065 * cp_mean * viscosity**0.15 / (gas_constant * temperature)**0.425
    q_factor = (nonisobaric * chamber.pressure_pa)**0.85 / (diameter_throat**0.15 * prandtl**0.58)

    def evaluate(row, wall_temperature):
        relative_wall_temperature = wall_temperature / temperature
        b = b_curve(relative_wall_temperature) if b_curve is not None else constant_b
        s = s_factor * (temperature - wall_temperature) / (
            (1 + relative_wall_temperature)**0.595 * (3 + relative_wall_temperature)**0.15
        )
        q = b * (1 - row["beta"]**2) / row["D_over_D_throat"]**1.82 * q_factor * s
        return b, s, q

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
        radiation = row.get("radiative_heat_flux_W_m2", 0.0)

        # Substitute the trapezoidal coolant energy balance into the wall heat balance.
        def residual(wall_temperature):
            _, _, flux = evaluate(row, wall_temperature)
            return wall_temperature - base_temperature - (resistance + factor) * (flux + radiation)

        if base_temperature <= 0:
            raise ValueError("Тепловой баланс вышел за пределы положительных температур.")
        low, high = sorted((base_temperature + (resistance + factor) * radiation, temperature))
        wall = brentq(residual, low, high)
        b, s, convective_flux = evaluate(row, wall)
        flux = convective_flux + radiation
        rise = factor * (previous_flux + flux)
        if previous_row is not None:
            heat = capacity_rate * rise
            previous_row["coolant_heat_to_next_W"] = heat
            total_heat += heat
        coolant_temperature += rise
        row.update(
            near_wall_layer_T_K=temperature, convection_B=b, convection_S=s,
            coolant_T_K=coolant_temperature,
            convective_heat_flux_W_m2=convective_flux, total_heat_flux_W_m2=flux, wall_gas_side_T_K=wall,
            wall_coolant_side_T_K=coolant_temperature + flux / coolant_alpha,
            coolant_heat_to_next_W="",
        )
        previous_row, previous_flux = row, flux
    return inlet, coolant_temperature, total_heat
