"""Convection from the prescribed near-wall gas layer, equations (4.2)–(4.4)."""

import math
from pathlib import Path

import numpy as np
from scipy.optimize import brentq

from .config import DEFAULT_NEAR_WALL_PROFILE

CHART_GAMMA = (1.10, 1.15, 1.20, 1.25)


def load_b_curve(gamma):
    if not math.isfinite(gamma) or gamma <= 1:
        raise ValueError("Для расчёта B показатель адиабаты должен быть больше 1.")
    path = Path(__file__).with_name("figure_4_4_b.csv")
    samples = np.loadtxt(path, delimiter=",", skiprows=1)
    index = min(max(int(np.searchsorted(CHART_GAMMA, gamma)), 1), len(CHART_GAMMA) - 1)
    low, high = CHART_GAMMA[index - 1:index + 1]
    fraction = (gamma - low) / (high - low)
    temperatures = samples[:, 0]
    curve = (samples[:, index] + fraction * (samples[:, index + 1] - samples[:, index])) * 1e-3

    def coefficient(relative_temperature):
        if not 0 <= relative_temperature <= 1:
            raise ValueError("Относительная температура стенки вне диапазона рис. 4.4 (0–1).")
        result = float(np.interp(relative_temperature, temperatures, curve))
        if result <= 0:
            raise ValueError("Экстраполяция рис. 4.4 дала неположительный B. Проверь k или задай b_coefficient.")
        return result

    return coefficient


def add_layer_balance(rows, mode, layer, chamber, mass_flow, heat_capacity, *, wall_cp=None, core_wall_cp=None,
                      film_states=None):
    temperature, cp_gas, gas_constant, viscosity, prandtl, nonisobaric, conductivity = (
        layer["temperature_k"], layer["cp_gas_j_kg_k"],
        layer["gas_constant_j_kg_k"], layer["viscosity_pa_s"], layer["prandtl"],
        layer["nonisobaric_factor"], mode["wall_conductivity_w_m_k"],
    )
    if not all(math.isfinite(value) and value > 0 for value in (
        temperature, cp_gas, gas_constant, viscosity, prandtl, nonisobaric, conductivity,
        layer["mixture_ratio"], layer["excess_oxidizer"], mass_flow, heat_capacity,
    )):
        raise ValueError("Параметры пристеночного слоя, расход и теплоёмкость должны быть положительными.")
    # The RocketCEA gas thermodynamic fits start at 200 K.
    minimum_wall_temperature = 200.0 if wall_cp is not None or film_states else 0.0
    if wall_cp is None:
        cp_wall = layer["cp_at_wall_j_kg_k"]
        if not math.isfinite(cp_wall) or cp_wall <= 0:
            raise ValueError("Теплоёмкость газа у стенки должна быть положительной.")

        def wall_cp(_temperature):
            return cp_wall

    constant_b = layer.get("b_coefficient")
    if constant_b is not None and (not math.isfinite(constant_b) or constant_b <= 0):
        raise ValueError("b_coefficient должен быть положительным.")
    b_curve = load_b_curve(chamber.gamma) if constant_b is None else None

    diameter_throat = 2 * min(radius for _, radius, _ in chamber.contour)
    q_factor = (nonisobaric * chamber.pressure_pa)**0.85 / (diameter_throat**0.15 * prandtl**0.58)
    profile = layer.get("profile", DEFAULT_NEAR_WALL_PROFILE)
    throat_x = min(chamber.contour, key=lambda node: node[1])[0]
    if profile == "layer_at_throat":
        transition_start = throat_x
        transition_end = next(x for x, _, label in chamber.contour if label == "точка M")
    elif profile == DEFAULT_NEAR_WALL_PROFILE:
        transition_start = next(x for x, _, label in chamber.contour if label == "начало сужения")
        transition_end = throat_x
    gas_factors = {}
    film_states = film_states or {}
    for row in rows:
        weight = 0.0
        if profile != "layer_to_exit":
            fraction = (row["x_m"] - transition_start) / (transition_end - transition_start)
            fraction = min(1.0, max(0.0, fraction))
            weight = fraction**2 * (3 - 2 * fraction)
        local_temperature = (1 - weight) * temperature + weight * row["T_K"]
        row["near_wall_layer_T_K"] = local_temperature
        gas_factors[row["i"]] = (
            2.065 * viscosity**0.15 / (gas_constant * local_temperature)**0.425, weight,
        )
        if row["i"] in film_states:
            row["film_gas_T_K"] = film_states[row["i"]].temperature_k

    model = mode.get("convection_model", "4.4")
    if model not in ("4.2", "4.4"):
        raise ValueError('В cooling.thermal.convection_model укажи "4.2" или "4.4".')
    inlet_integral = float(mode.get("convection_inlet_integral", 0.0))
    if not math.isfinite(inlet_integral) or inlet_integral < 0:
        raise ValueError("В cooling.thermal.convection_inlet_integral нужно неотрицательное число.")
    profile_integrals = {}

    def profile_functions(row, relative_wall):
        beta_square = row["beta"]**2
        a = 1 - beta_square / (2 * (1 + relative_wall))
        b = 1 - 9 * beta_square / (4 * (3 + relative_wall))
        numerator = 1 - beta_square
        phi1 = numerator / (a**0.82 * b**0.18)
        phi3 = numerator / (row["D_over_D_throat"]**0.2 * a**1.52 * b**0.18)
        return phi1, phi3

    def relative_temperature(row, wall_temperature):
        reference_temperature = (chamber.temperature_k if profile == DEFAULT_NEAR_WALL_PROFILE
                                 else row["near_wall_layer_T_K"])
        return wall_temperature / reference_temperature

    def evaluate(row, wall_temperature):
        relative_wall_temperature = relative_temperature(row, wall_temperature)
        # A hotter wall can give heat back to the gas. Use the end of the B
        # chart for that case and retain the actual temperature in the balance.
        b_temperature = (relative_wall_temperature if profile == DEFAULT_NEAR_WALL_PROFILE
                         else min(relative_wall_temperature, 1.0))
        b = b_curve(b_temperature) if b_curve is not None else constant_b
        s_factor, core_weight = gas_factors[row["i"]]
        gas = film_states.get(row["i"])
        gas_temperature = row["near_wall_layer_T_K"]
        local_cp_gas = cp_gas
        s_wall_temperature = relative_wall_temperature
        if gas is not None:
            gas_temperature = gas.temperature_k
            cp_at_wall = gas.heat_capacity(wall_temperature)
            local_cp_gas = gas.heat_capacity(gas_temperature)
            s_factor = 2.065 * gas.viscosity_pa_s**0.15 / (gas.gas_constant * gas_temperature)**0.425
            s_wall_temperature = wall_temperature / gas_temperature
        elif core_wall_cp is None or core_weight == 0:
            cp_at_wall = wall_cp(wall_temperature)
        elif core_weight == 1:
            cp_at_wall = core_wall_cp(wall_temperature)
        else:
            cp_at_wall = (
                (1 - core_weight) * wall_cp(wall_temperature) + core_weight * core_wall_cp(wall_temperature)
            )
        cp_mean = (local_cp_gas + cp_at_wall) / 2
        s_per_kelvin = s_factor * cp_mean / (
            (1 + s_wall_temperature)**0.595 * (3 + s_wall_temperature)**0.15
        )
        delta_temperature = gas_temperature - wall_temperature
        velocity_factor = 1 - row["beta"]**2
        if full:
            phi1, _ = profile_functions(row, relative_wall_temperature)
            integral = profile_integrals[row["i"]]
            if integral == 0:
                # The head sample is a proxy for the first segment's singular quadrature.
                integral = profile_integrals[rows[1]["i"]]
            velocity_factor = phi1 / integral**0.15
        alpha = b * velocity_factor * q_factor * s_per_kelvin / row["D_over_D_throat"]**1.82
        film_factor = row.get("film_convective_factor", 1.0)
        convective_flux = alpha * delta_temperature * film_factor
        s_value = s_per_kelvin * delta_temperature
        if "film_mixture_ratio" in row:
            s_value *= film_factor
        return b, s_value, alpha, convective_flux, cp_at_wall

    ramp_section = next((row["film_ramp_reference_section"] for row in rows
                         if row.get("film_ramp_reference_section") is not None), None)
    ramp_anchor = next((row for row in rows if row["i"] == ramp_section), None)

    def march(*, singular_head=False):
        if ramp_anchor is None:
            return _march(rows, evaluate, conductivity, mass_flow, heat_capacity,
                          minimum_wall_temperature, singular_head=singular_head)
        # The linear ramp uses the flux at the first gas section, whose wall
        # temperature is part of the same coolant and wall heat balance.
        for _ in range(50):
            anchor_wall = ramp_anchor["wall_gas_side_T_K"]
            _, _, _, anchor_flux, _ = evaluate(ramp_anchor, anchor_wall)
            result = _march(rows, evaluate, conductivity, mass_flow, heat_capacity,
                            minimum_wall_temperature, singular_head=singular_head, ramp_flux=anchor_flux)
            if abs(ramp_anchor["wall_gas_side_T_K"] - anchor_wall) < 1e-5:
                return result
        raise ValueError("Тепловой баланс переходного участка завесы не сошёлся.")

    # Initialize the wall field using the local profile factor.
    full = False
    result = march()
    for row in rows:
        row["convection_B_extrapolated"] = (
            constant_b is None and not CHART_GAMMA[0] <= chamber.gamma <= CHART_GAMMA[-1]
        )
    if model == "4.4":
        return result
    full = True
    for _ in range(50):
        walls = [row["wall_gas_side_T_K"] for row in rows]
        phi3 = [profile_functions(row, relative_temperature(row, wall))[1] for row, wall in zip(rows, walls)]
        profile_integrals[rows[0]["i"]] = inlet_integral
        for index, (left, right) in enumerate(zip(rows, rows[1:])):
            dx = (right["x_m"] - left["x_m"]) / diameter_throat
            profile_integrals[right["i"]] = profile_integrals[left["i"]] + dx * (phi3[index] + phi3[index + 1]) / 2
        result = march(singular_head=(inlet_integral == 0))
        if max(abs(row["wall_gas_side_T_K"] - wall) for row, wall in zip(rows, walls)) < 0.01:
            for row in rows:
                row["convection_phi3_integral"] = profile_integrals[row["i"]]
            return result
    raise ValueError("Расчёт конвекции по (4.2) не сошёлся.")


def _march(rows, evaluate, conductivity, mass_flow, heat_capacity,
           minimum_wall_temperature, *, singular_head=False, ramp_flux=0.0):
    flow = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    inlet = flow[0]["coolant_inlet_T_K"]
    previous_row = None
    previous_convection = previous_radiation = total_heat = 0.0
    coolant_temperature = inlet

    for row in flow:
        coolant_alpha = row["coolant_effective_alpha_W_m2_K"]
        wall_resistance = row["hot_wall_thickness_m"] / conductivity
        resistance = wall_resistance + 1 / coolant_alpha
        area_per_capacity = 0.0
        prev_weight = weight = 0.5
        if previous_row is not None:
            axial_first = previous_row if previous_row["i"] < row["i"] else row
            segment_flow = previous_row.get("coolant_mass_flow_kg_s", mass_flow)
            capacity_rate = segment_flow * axial_first.get("coolant_segment_cp_j_kg_k", heat_capacity)
            area_per_capacity = axial_first["wall_area_to_next_m2"] / capacity_rate
            if singular_head and axial_first is rows[0]:
                # Integral of the linearly varying regular part times x^-0.15.
                downstream_weight = 1 / 1.85
                head_weight = 1 / 0.85 - downstream_weight
                prev_weight, weight = (
                    (head_weight, downstream_weight) if previous_row is rows[0]
                    else (downstream_weight, head_weight)
                )
        convective_factor = area_per_capacity * weight
        radiation_factor = area_per_capacity / 2
        radiation = row.get("radiative_heat_flux_W_m2", 0.0)
        base_temperature = coolant_temperature + area_per_capacity * prev_weight * previous_convection + (
            radiation_factor * (previous_radiation + radiation) + resistance * radiation
        )

        def residual(wall_temperature):
            _, _, _, flux, _ = evaluate(row, wall_temperature)
            return wall_temperature - base_temperature - (resistance + convective_factor) * flux

        if base_temperature <= 0:
            raise ValueError("Тепловой баланс вышел за пределы положительных температур.")
        if row.get("film_ramp_reference_section") is not None:
            convective_flux = ramp_flux * row["film_convective_factor"]
            wall = base_temperature + (resistance + convective_factor) * convective_flux
            b = s = alpha = cp_at_wall = None
        else:
            gas_temperature = row.get("film_gas_T_K") or row["near_wall_layer_T_K"]
            low, high = sorted((base_temperature, gas_temperature))
            if low < minimum_wall_temperature:
                low = minimum_wall_temperature
                if high < low or residual(low) > 0:
                    raise ValueError(f"В сечении {row['i']} температура стенки ниже диапазона RocketCEA "
                                     f"({minimum_wall_temperature:g} К).")
            wall = brentq(residual, low, high)
            b, s, alpha, convective_flux, cp_at_wall = evaluate(row, wall)
        if abs(wall - base_temperature - (resistance + convective_factor) * convective_flux) > 0.01:
            raise ValueError(f"Тепловой баланс не сошёлся в сечении {row['i']}.")
        flux = convective_flux + radiation
        rise = area_per_capacity * (prev_weight * previous_convection + weight * convective_flux) + (
            radiation_factor * (previous_radiation + radiation)
        )
        if previous_row is not None:
            heat = capacity_rate * rise
            previous_row["coolant_heat_to_next_W"] = heat
            total_heat += heat
        coolant_temperature += rise
        row.update(
            near_wall_cp_at_wall_J_kg_K=cp_at_wall,
            convection_B=b, convection_S=s,
            coolant_T_K=coolant_temperature, gas_alpha_W_m2_K=alpha,
            convective_heat_flux_W_m2=convective_flux, total_heat_flux_W_m2=flux, wall_gas_side_T_K=wall,
            wall_coolant_side_T_K=coolant_temperature + flux / coolant_alpha,
            coolant_heat_to_next_W="",
        )
        previous_row, previous_convection, previous_radiation = row, convective_flux, radiation
    return inlet, coolant_temperature, total_heat
