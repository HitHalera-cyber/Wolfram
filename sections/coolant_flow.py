"""Heat transfer and pressure loss along the coolant passage."""

import math
import warnings
from bisect import bisect_right

from .coolant_properties import (
    PROPERTY_KEYS, appendix_minimum_pressure, appendix_properties, appendix_temperature_range,
)

# GRD.pdf, Appendix A. Aliases refer to the same substance, not to different grades.
APPENDIX_COOLANTS = {
    "UDMH": ("UDMH",),
    "A50": ("A50",),
    "Ethanol": ("Ethanol",),
    "H2O": ("H2O",),
    "Kerosene": ("Kerosene",),
    "He": ("He",),
    "NH3": ("NH3",),
    "LOX": ("LOX", "O2", "LO2", "LO2_NASA", "GOX", "GO2"),
    "LH2": ("LH2", "H2", "LH2_NASA", "GH2"),
    "CH4": ("CH4", "LCH4_NASA", "GCH4"),
}
COOLANT_NAMES = {
    name.casefold(): coolant
    for coolant, names in APPENDIX_COOLANTS.items()
    for name in names
}

COOLPROP_FLUIDS = {
    "Ethanol": "Ethanol", "H2O": "Water", "He": "Helium", "NH3": "Ammonia",
    "LOX": "Oxygen", "LH2": "Hydrogen", "CH4": "Methane",
}


def coolprop_fluid(name, custom_components):
    if name in custom_components:
        return None
    return COOLPROP_FLUIDS.get(COOLANT_NAMES.get(name.strip().casefold()))


def coolprop_properties(fluid):
    try:
        from CoolProp import CoolProp as cp
    except ImportError as error:
        raise ValueError("Для источника CoolProp установи пакет CoolProp.") from error

    state = cp.AbstractState("HEOS", fluid)
    temperature_range = state.Tmin(), state.Tmax()
    maximum_pressure = state.pmax()

    def sample(temperature, pressure):
        try:
            if not temperature_range[0] <= temperature <= temperature_range[1] or not 0 < pressure <= maximum_pressure:
                raise ValueError("Параметры вне диапазона модели.")
            state.update(cp.PT_INPUTS, pressure, temperature)
            if state.phase() == cp.iphase_twophase:
                raise ValueError("Модель охлаждения требует однофазного потока.")
            values = state.rhomass(), state.cpmass(), state.viscosity(), state.conductivity()
            if not all(math.isfinite(value) and value > 0 for value in values):
                raise ValueError("Получены недопустимые свойства.")
        except (ValueError, RuntimeError) as error:
            raise ValueError(f"CoolProp {fluid}: T={temperature:.2f} К, p={pressure / 1e6:.3f} МПа. {error}") from error
        return dict(zip(PROPERTY_KEYS, values))

    return sample, temperature_range


# Rectangular-channel form factor on page 55.
SHAPE_FACTORS = (
    (0.05, 1.50), (0.10, 1.32), (0.20, 1.25), (0.30, 1.10),
    (0.40, 1.03), (0.50, 0.97), (0.70, 0.91), (1.00, 0.90),
)


def friction_factor(reynolds, relative_roughness, aspect):
    if aspect is None:
        shape = 1.5  # Annular channel, p. 55.
    else:
        if not SHAPE_FACTORS[0][0] <= aspect <= 1:
            raise ValueError("Отношение сторон канала вне диапазона таблицы на стр. 55.")
        index = min(bisect_right(SHAPE_FACTORS, (aspect, math.inf)), len(SHAPE_FACTORS) - 1)
        (a, fa), (b, fb) = SHAPE_FACTORS[index - 1:index + 1]
        shape = fa + (fb - fa) * (aspect - a) / (b - a)
    if reynolds < 3500:
        return 64 * shape / reynolds
    if not 0.0001 <= relative_roughness <= 0.6001:
        raise ValueError("Относительная шероховатость вне диапазона формул на стр. 55.")
    if reynolds >= 560 / relative_roughness:
        return shape / (2 * math.log10(3.7 / relative_roughness))**2
    if relative_roughness >= 0.01:
        return 0.1 * (1.46 * relative_roughness + 100 / reynolds)**0.25 * shape
    return 1.42 * shape / math.log10(reynolds / relative_roughness)**2


def constant_coolant_properties(config, name, custom, *, legacy_fuel=False):
    catalog = config.get("properties")
    if catalog is None:
        catalog = {config["fuel"]: config} if legacy_fuel and "fuel" in config else {}
    by_name = {key.casefold(): values for key, values in catalog.items()}
    key = name.casefold()
    coolant = COOLANT_NAMES.get(key)
    properties = by_name.get(key)
    if properties is None and coolant is not None and not custom:
        properties = by_name.get(coolant.casefold())
    if isinstance(properties, dict) and all(
        type(properties.get(key)) in (int, float)
        and math.isfinite(properties[key]) and properties[key] > 0
        for key in PROPERTY_KEYS
    ):
        return properties
    return None


def select_coolant(config, operating, total_flow, mixture_ratio):
    component = config.get("component", "fuel")
    propellant = component in ("fuel", "oxidizer")
    name = (operating[component] if propellant else component).strip()
    definitions = operating.get("custom_components", {})
    custom = name in definitions
    source = config.get("properties_source", "constant")
    if source not in ("constant", "appendix_a", "coolprop"):
        raise ValueError('В cooling.flow.properties_source укажи "constant", "appendix_a" или "coolprop".')
    if source == "coolprop" and coolprop_fluid(name, definitions) is None:
        raise ValueError(f"CoolProp недоступен для охладителя «{name}».")
    if source == "appendix_a" and (custom or name.casefold() not in COOLANT_NAMES):
        raise ValueError(f"Для охладителя «{name}» нет свойств в приложении А.")

    properties = None
    if source == "constant":
        properties = constant_coolant_properties(config, name, custom, legacy_fuel=component == "fuel")
        if properties is None:
            raise ValueError(f'В cooling.flow.properties."{name}" задай положительные плотность, вязкость, '
                             "удельную теплоёмкость и теплопроводность охладителя. "
                             "В программе открой «Охлаждение → Задать постоянные свойства…».")

    if not propellant:
        mass_flow = config.get("coolant_mass_flow_kg_s")
        if type(mass_flow) not in (int, float) or not math.isfinite(mass_flow) or mass_flow <= 0:
            raise ValueError("Для отдельного охладителя укажи положительный расход в кг/с.")
        return name, mass_flow, properties

    fraction = config.get("component_flow_fraction", config.get("fuel_flow_fraction", 1.0))
    if type(fraction) not in (int, float) or not math.isfinite(fraction) or not 0 < fraction <= 1:
        raise ValueError("Доля расхода охладителя должна быть больше 0 и не больше 1.")
    component_flow = total_flow / (1 + mixture_ratio)
    if component == "oxidizer":
        component_flow *= mixture_ratio
    return name, component_flow * fraction, properties


def solve_coolant(rows, passage, properties, settings, mass_flow, name, inlet, solve_thermal,
                  *, temperature_limit_k=None, on_kerosene_extrapolation=None):
    if properties is not None:
        loss = add_coolant_flow(rows, passage, lambda _a, _b=None: properties, settings, mass_flow)
        return loss, solve_thermal(properties["specific_heat_j_kg_k"])

    coolant = COOLANT_NAMES[name.casefold()]
    inlet_state = inlet["temperature_k"], inlet["pressure_pa"]
    states = [inlet_state] * len(rows)
    use_coolprop = settings.get("properties_source") == "coolprop"
    extrapolate_kerosene = not use_coolprop and coolant == "Kerosene"
    table_temperature_range = None
    if use_coolprop:
        properties_at, temperature_range = coolprop_properties(COOLPROP_FLUIDS[coolant])
        minimum_pressure = None
    else:
        minimum_pressure = appendix_minimum_pressure(coolant)
        table_temperature_range = appendix_temperature_range(coolant)
        temperature_range = appendix_temperature_range(coolant, extrapolate_kerosene=extrapolate_kerosene)
        warned = False

        def properties_at(temperature, pressure):
            nonlocal warned
            if (extrapolate_kerosene and not warned
                    and table_temperature_range[1] < temperature <= temperature_range[1]):
                message = (
                    f"Температура керосина вышла за предел таблицы приложения А "
                    f"({table_temperature_range[1]:g} К). Расчёт продолжится с линейной "
                    "экстраполяцией свойств. Результат оценочный."
                )
                if on_kerosene_extrapolation is None:
                    warnings.warn(message, stacklevel=2)
                else:
                    on_kerosene_extrapolation(message)
                warned = True
            return appendix_properties(coolant, temperature, pressure,
                                       extrapolate_kerosene=extrapolate_kerosene)

    inlet_cp = properties_at(*inlet_state)["specific_heat_j_kg_k"]
    min_temperature, max_temperature = temperature_range
    outlet_index = len(rows) - 1 if rows[0]["coolant_flow_order"] == 1 else 0
    previous_cp = None

    first_section = rows[0]["i"]

    def sample(a, b=None):
        state = states[a["i"] - first_section]
        if b is not None:
            state = tuple((x + y) / 2 for x, y in zip(state, states[b["i"] - first_section]))
        return properties_at(*state)

    for _ in range(60):
        loss = add_coolant_flow(rows, passage, sample, settings, mass_flow)
        thermal = solve_thermal(inlet_cp)
        new_states = [
            (row.get("coolant_T_K", inlet_state[0]), row["coolant_pressure_pa"]) for row in rows
        ]
        # A provisional temperature profile can overshoot the table and
        # recover on the next iteration. Bounded states are used only for lookups.
        lookup_states = [
            (max(min_temperature, min(max_temperature, temperature)), pressure)
            for temperature, pressure in new_states
        ]
        outside_temperature = lookup_states != new_states
        cp = [row["coolant_segment_cp_j_kg_k"] for row in rows[:-1]]
        outlet_pressure = new_states[outlet_index][1]
        below_table = minimum_pressure is not None and outlet_pressure < minimum_pressure
        if below_table:
            old_pressure = states[outlet_index][1]
            margin = old_pressure - minimum_pressure
            if margin <= 100 and all(abs(a[0] - b[0]) < 0.01 for a, b in zip(states, lookup_states)):
                raise _coolant_pressure_error(name, rows, inlet_state[1], minimum_pressure)
            # Keep the next property lookup inside the pressure grid. Only
            # an unmodified pressure profile can satisfy the convergence test.
            weight = 0.5 * margin / (old_pressure - outlet_pressure)
            states = [(new_t, old_p + weight * (new_p - old_p))
                      for (_, old_p), (new_t, new_p) in zip(states, lookup_states)]
            previous_cp = cp
            continue
        if previous_cp is not None and all(abs(old - new) <= 0.05 * new for old, new in zip(previous_cp, cp)):
            if all(abs(t - new_t) < 0.01 and abs(p - new_p) < 100
                   for (t, p), (new_t, new_p) in zip(states, lookup_states)):
                if outside_temperature:
                    raise _coolant_temperature_error(name, rows, temperature_range, temperature_limit_k,
                                                     use_coolprop, extrapolate_kerosene)
                for row, old, new in zip(rows, previous_cp, cp):
                    row["coolant_segment_cp_change_percent"] = 100 * abs(old - new) / new
                rows[-1]["coolant_segment_cp_change_percent"] = ""
                # Mark only the converged state, not provisional overshoots.
                if extrapolate_kerosene:
                    for row in rows:
                        row["coolant_properties_extrapolated"] = row.get("coolant_T_K", inlet_state[0]) > table_temperature_range[1]
                return loss, thermal
        states, previous_cp = lookup_states, cp
    if below_table:
        raise _coolant_pressure_error(name, rows, inlet_state[1], minimum_pressure)
    if outside_temperature:
        raise _coolant_temperature_error(name, rows, temperature_range, temperature_limit_k,
                                         use_coolprop, extrapolate_kerosene)
    raise ValueError(f"{name}: уточнение свойств охладителя по тракту не сошлось.")


def _coolant_temperature_error(name, rows, temperature_range, temperature_limit_k, use_coolprop=False,
                               extrapolate_kerosene=False):
    flow = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    low, high = temperature_range
    first = next(row for row in flow if not low <= row["coolant_T_K"] <= high)
    source = ("CoolProp" if use_coolprop else "экспериментальной модели керосина"
              if extrapolate_kerosene else "приложения А")
    message = (
        f"Расчётная температура {name} выходит за диапазон {source} ({low:g}–{high:g} К). "
        f"В сечении № {first['i']} (x={first['x_m']:.3f} м) расчёт дал "
        f"{first['coolant_T_K']:.2f} К."
    )
    if extrapolate_kerosene and first["coolant_T_K"] > high:
        message += " Экстраполяция за критическую температуру не допускается; нужны проверенные свойства."
    if temperature_limit_k is not None and low <= temperature_limit_k <= high:
        exceeded = next((row for row in flow if row["coolant_T_K"] > temperature_limit_k), None)
        if exceeded is not None:
            message += (f" На этой итерации заданный предел {temperature_limit_k:g} К впервые превышен "
                        f"в сечении № {exceeded['i']} (x={exceeded['x_m']:.3f} м), "
                        f"где получено {exceeded['coolant_T_K']:.2f} К.")
    return ValueError(message)


def _coolant_pressure_error(name, rows, inlet_pressure, minimum_pressure):
    flow = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    first = next(row for row in flow if row["coolant_pressure_pa"] < minimum_pressure)
    if flow[-1]["coolant_pressure_pa"] <= 0:
        reason = "При заданном расходе расчётные потери превышают давление подачи"
    else:
        reason = "При заданном расходе давление по тракту падает ниже диапазона приложения А"
    return ValueError(
        f"{reason} для {name}. Давление подачи {inlet_pressure / 1e6:g} МПа. "
        f"В сечении № {first['i']} (x={first['x_m']:.3f} м) расчётное давление "
        f"{first['coolant_pressure_pa'] / 1e6:.3f} МПа при нижней границе "
        f"{minimum_pressure / 1e6:g} МПа."
    )


def add_coolant_flow(rows, passage, sample, settings, mass_flow):
    ribbed = "rib_pitch_m" in rows[0]
    roughness_mm = settings["roughness_mm"]
    if type(roughness_mm) not in (int, float) or not math.isfinite(roughness_mm) or roughness_mm <= 0:
        raise ValueError("В cooling.flow.roughness_mm нужна положительная шероховатость.")
    if ribbed:
        rib_conductivity = settings["rib_conductivity_w_m_k"]
        if (type(rib_conductivity) not in (int, float)
                or not math.isfinite(rib_conductivity) or rib_conductivity <= 0):
            raise ValueError("В cooling.flow.rib_conductivity_w_m_k нужна положительная теплопроводность.")

    def flow_at(geometry, density, viscosity, local_flow):
        speed = local_flow / (density * geometry["coolant_flow_area_m2"])
        diameter = geometry["coolant_hydraulic_D_m"]
        reynolds = density * speed * diameter / viscosity
        return speed, diameter, reynolds

    for row in rows:
        properties = sample(row)
        density, specific_heat, viscosity, conductivity = (properties[key] for key in PROPERTY_KEYS)
        if not all(type(value) in (int, float) and math.isfinite(value) and value > 0
                   for value in (density, specific_heat, viscosity, conductivity)):
            raise ValueError("Свойства охладителя должны быть положительными числами.")
        prandtl = specific_heat * viscosity / conductivity
        speed, diameter, reynolds = flow_at(row, density, viscosity, row.get("coolant_mass_flow_kg_s", mass_flow))
        if reynolds < 3500:
            nusselt = 0.33 * reynolds**0.5 * prandtl**(1 / 3)
        else:
            nusselt = 0.023 * reynolds**0.8 * prandtl**0.4
        alpha = nusselt * conductivity / diameter
        efficiency, rib_factor = None, 1.0
        if ribbed:
            psi = passage.rib_height_m * math.sqrt(2 * alpha / (rib_conductivity * passage.rib_m))
            efficiency = math.tanh(psi) / psi
            pitch = row["rib_pitch_m"]
            rib_factor = 1 + (2 * passage.rib_height_m * efficiency - passage.rib_m) / pitch
        row.update(
            coolant_speed_m_s=speed, coolant_mass_flux_kg_m2_s=density * speed,
            coolant_Re=reynolds, coolant_Pr=prandtl, coolant_Nu=nusselt,
            coolant_cooling_capacity=conductivity**0.6 * (specific_heat / viscosity)**0.4,
            coolant_alpha_W_m2_K=alpha, coolant_rib_efficiency=efficiency,
            coolant_effective_alpha_W_m2_K=alpha * rib_factor,
            coolant_density_kg_m3=density, coolant_cp_j_kg_k=specific_heat,
            coolant_viscosity_pa_s=viscosity, coolant_conductivity_w_m_k=conductivity,
            coolant_friction_dp_to_next_pa="", coolant_pressure_pa="", coolant_segment_cp_j_kg_k="",
            coolant_segment_Re="", coolant_segment_relative_roughness="",
            coolant_segment_Re_limit="", coolant_segment_friction_factor="",
        )

    flow_rows = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    inlet_pressure = flow_rows[0]["coolant_inlet_p_Pa"]
    total_loss = 0.0
    flow_rows[0]["coolant_pressure_pa"] = inlet_pressure
    for current, following in zip(flow_rows, flow_rows[1:]):
        axial_first = min(current, following, key=lambda row: row["i"])
        # Each rib-count change is a mesh boundary. Evaluate within the segment
        # so the channel area on one side of a jump is never averaged with the other.
        geometry = passage.geometry_at((current["D_m"] + following["D_m"]) / 2)
        segment = sample(current, following)
        density = segment["density_kg_m3"]
        local_flow = current.get("coolant_mass_flow_kg_s", mass_flow)
        speed, diameter, reynolds = flow_at(geometry, density, segment["viscosity_pa_s"], local_flow)
        axial_first["coolant_segment_cp_j_kg_k"] = segment["specific_heat_j_kg_k"]
        aspect = None
        if ribbed:
            width = geometry["channel_width_m"]
            aspect = min(width, passage.height_m) / max(width, passage.height_m)
        relative_roughness = roughness_mm / (1000 * diameter)
        xi = friction_factor(reynolds, relative_roughness, aspect)
        current.update(
            coolant_segment_Re=reynolds, coolant_segment_relative_roughness=relative_roughness,
            coolant_segment_Re_limit=560 / relative_roughness, coolant_segment_friction_factor=xi,
        )
        loss = xi * (axial_first["ds_to_next_m"] / diameter) * (density * speed**2 / 2)
        total_loss += loss
        current["coolant_friction_dp_to_next_pa"] = loss
        following["coolant_pressure_pa"] = inlet_pressure - total_loss
    return total_loss
