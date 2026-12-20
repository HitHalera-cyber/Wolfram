"""Liquid fuel film cooling, including the two-zone method of GRD §4.3."""

from bisect import bisect_left
from dataclasses import dataclass
import math

FIGURE_7 = (
    (0, 1.0), (250, .968), (500, .908), (750, .837), (1000, .779),
    (1250, .735), (1500, .697), (1750, .666), (2000, .642), (2500, .601),
    (3000, .565), (3500, .541), (4000, .525), (4500, .510), (5000, .505),
)
# GRD Table A.5.2, saturation pressure in MPa for T-1 kerosene.
KEROSENE_SATURATION = (
    (.0001, 233), (.0002, 253), (.0003, 273), (.0004, 293), (.001, 313),
    (.002, 333), (.027, 353), (.041, 373), (.057, 393), (.078, 413),
    (.104, 433), (.139, 453), (.185, 473), (.22, 533),
)


def uses_grd_film(layer):
    return "film_propellant_percent" in layer or "film_mass_flow_kg_s" not in layer


@dataclass(frozen=True)
class FilmResult:
    mass_flow_kg_s: float
    propellant_percent: float
    coolant_percent: float
    remaining_flow_kg_s: float
    injection_section: int
    injection_x_m: float
    liquid_length_m: float
    stability: float | None = None
    film_reynolds: float | None = None
    layer_percent: float | None = None
    mixing_coefficient: float | None = None
    layer_thickness_m: float | None = None
    mixed_ratio: float | None = None
    property_temperature_note: str = ""
    liquid_end_section: int | None = None
    gas_start_section: int | None = None

    @property
    def stability_range_note(self):
        max_reynolds, edge_stability = FIGURE_7[-1]
        if self.film_reynolds is not None and self.film_reynolds > max_reynolds:
            stability = f"{edge_stability:.3f}".replace(".", ",")
            return (f"При расчётном Re = {self.film_reynolds:.0f} коэффициент устойчивости "
                    f"принят по верхней точке рис. 7 (Re = {max_reynolds}, ηз = {stability}).")
        return ""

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


def film_injection(rows, layer, limits):
    if "film_section" in layer:
        section = layer["film_section"]
        if not 2 <= section < len(rows):
            raise ValueError(f"Ввод завесы возможен во внутренних сечениях от № 2 до № {len(rows) - 1}.")
        return rows[section - 1]
    if "film_x_m" in layer:
        return next(row for row in rows if row["x_m"] == layer["film_x_m"])
    if limits is None:
        raise ValueError("Для автоматического выбора сечения завесы задай предел огневой стенки.")
    first = next((index for index, row in enumerate(rows)
                  if row["wall_gas_side_T_K"] > limits["wall_gas_max_k"]), None)
    if first is None:
        raise ValueError("Без завесы огневая стенка в пределах. Для пробного расчёта задай координату ввода.")
    if first < 2:
        raise ValueError("Перегрев начинается у головки. В тракте нет предшествующего сечения для отбора.")
    return rows[first - 1]


def stability_from_figure_7(reynolds):
    if not math.isfinite(reynolds) or reynolds < 0:
        raise ValueError("Число Рейнольдса плёнки должно быть конечным и неотрицательным.")
    if reynolds >= FIGURE_7[-1][0]:
        return FIGURE_7[-1][1]
    for (lo, eta_lo), (hi, eta_hi) in zip(FIGURE_7, FIGURE_7[1:]):
        if reynolds <= hi:
            return eta_lo + (eta_hi - eta_lo) * (reynolds - lo) / (hi - lo)


def _kerosene_destruction(pressure_pa):
    from .coolant_properties import CRITICAL_TEMPERATURE_K

    pressure_mpa = pressure_pa / 1e6
    if pressure_mpa > 4.02:
        return CRITICAL_TEMPERATURE_K["Kerosene"], 0.0
    if not KEROSENE_SATURATION[0][0] <= pressure_mpa <= KEROSENE_SATURATION[-1][0]:
        raise ValueError(f"Для докритического давления {pressure_mpa:g} МПа в табл. А.5.2 "
                         "нет температуры насыщения керосина Т-1.")
    for (lo, t_lo), (hi, t_hi) in zip(KEROSENE_SATURATION, KEROSENE_SATURATION[1:]):
        if pressure_mpa <= hi:
            return t_lo + (t_hi - t_lo) * (pressure_mpa - lo) / (hi - lo), 343e3


def _gas_mixing(rows, injection, liquid_length, layer, operating, chamber, film_flow):
    from .near_wall_cea import frozen_wall_gas

    thrust_tonnes_force = operating["vacuum_thrust_n"] / 9806.65
    default_layer_percent = 3.5 if thrust_tonnes_force > 10 else 7.5 if thrust_tonnes_force >= .16 else 12.5
    layer_percent = layer.get("film_layer_percent", default_layer_percent)
    mixing_k = layer.get("film_mixing_coefficient", .00125)
    thickness = layer.get("film_layer_thickness_m", .0175)
    layer_flow = chamber.mass_flow_kg_s * layer_percent / 100
    strength = mixing_k * layer_flow / film_flow
    initial_ratio = layer["mixture_ratio"]
    mixed_ratio = initial_ratio / (1 + (1 + initial_ratio) * film_flow / layer_flow)
    distance = 0.0
    stations = []
    for row in rows[injection["i"] - 1:]:
        stations.append((row, distance - liquid_length))
        distance += row["ds_to_next_m"] or 0

    mixed_stations = [(row, s) for row, s in stations if s > 0]
    film_end, film_end_distance = next((row, s) for row, s in reversed(stations) if s <= 0)
    for row, s in stations:
        if s <= 0:
            row["film_convective_factor"] = 0.0
            row["film_mixture_ratio"] = 0.0
    mixing = (layer_percent, mixing_k, thickness, mixed_ratio)
    if not mixed_stations:
        return {}, mixing, film_end["i"], None

    gas = frozen_wall_gas(operating)
    minimum_ratio = .15 * chamber.stoichiometric_ratio
    condensed_limit = 5e-6
    if mixed_ratio <= minimum_ratio:
        raise ValueError(f"Завеса по §4.3: предельное O/F = {mixed_ratio:.4f}. "
                         f"Оно не достигает нижней границы α = 0,15 (O/F = {minimum_ratio:.4f}).")

    states = {}
    ramp = []
    gas_start = None
    for row, s in mixed_stations:
        ratio = -mixed_ratio * math.expm1(-strength * (s / thickness)**2)
        row["film_mixture_ratio"] = ratio
        properties = gas(ratio) if ratio >= minimum_ratio else None
        if properties is None or properties.condensed_mass_fraction > condensed_limit:
            if gas_start is not None:
                raise ValueError(f"Завеса по §4.3: RocketCEA обнаружила конденсированную фазу "
                                 f"в сечении № {row['i']} при O/F = {ratio:.4f}.")
            ramp.append((row, s))
            continue
        if gas_start is None:
            gas_start = row["i"]
            for ramp_row, ramp_distance in ramp:
                ramp_row["film_convective_factor"] = (ramp_distance - film_end_distance) / (s - film_end_distance)
                ramp_row["film_ramp_reference_section"] = gas_start
        states[row["i"]] = properties

    if gas_start is None:
        condensed = gas(mixed_ratio).condensed_mass_fraction
        if condensed > condensed_limit:
            raise ValueError(f"Завеса по §4.3: при предельном O/F = {mixed_ratio:.4f} "
                             f"RocketCEA даёт {100 * condensed:.3g}% конденсированной фазы по массе. "
                             "Однофазный участок за плёнкой не найден.")
        raise ValueError("Завеса по §4.3: до среза нет расчётного сечения, "
                         "где одновременно достигнуто α ≥ 0,15 и отсутствует конденсированная фаза.")
    return states, mixing, film_end["i"], gas_start


def apply_grd_film(rows, layer, coolant_flow, coolant_name, operating, chamber, limits):
    from .coolant_properties import appendix_properties, appendix_temperature_range

    if coolant_name.strip().casefold() != "kerosene" or coolant_name in operating.get("custom_components", {}):
        raise ValueError("Завеса по GRD сейчас использует свойства керосина Т-1 из приложения А.5.")
    injection = film_injection(rows, layer, limits)
    if not 1 < injection["coolant_flow_order"] < len(rows):
        raise ValueError("Отбор на завесу должен быть внутри тракта, между подачей и выходом.")
    film_flow = chamber.mass_flow_kg_s * layer["film_propellant_percent"] / 100
    remaining = coolant_flow - film_flow
    if remaining <= 0:
        raise ValueError("Расход на завесу должен быть меньше расхода охладителя в тракте.")
    initial_temperature = injection["coolant_T_K"]
    destruction_temperature, latent_heat = _kerosene_destruction(injection["p_Pa"])
    mean_temperature = (initial_temperature + destruction_temperature) / 2
    pressure = injection["coolant_pressure_pa"]
    _, max_table_temperature = appendix_temperature_range("Kerosene")
    try:
        cp = appendix_properties(
            "Kerosene", min(mean_temperature, max_table_temperature), pressure,
        )["specific_heat_j_kg_k"]
        viscosity = appendix_properties(
            "Kerosene", min(initial_temperature, max_table_temperature), pressure,
        )["viscosity_pa_s"]
    except ValueError as error:
        raise ValueError(f"Свойства плёнки по GRD · {error}") from error
    perimeter = math.pi * injection["D_m"]
    reynolds = film_flow / (perimeter * viscosity)
    stability = stability_from_figure_7(reynolds)
    q_film = injection["gas_alpha_W_m2_K"] * (injection["near_wall_layer_T_K"] - destruction_temperature)
    if q_film <= 0 or initial_temperature >= destruction_temperature:
        raise ValueError("В выбранном сечении нет условий для расчёта длины жидкой плёнки по GRD.")
    enthalpy_rise = cp * (destruction_temperature - initial_temperature) + latent_heat
    length = stability * film_flow * enthalpy_rise / (perimeter * q_film)
    for row in rows:
        row["film_convective_factor"] = 1.0
        row["film_ramp_reference_section"] = None
        row["film_mixture_ratio"] = ""
        row["film_gas_T_K"] = ""
        row["coolant_mass_flow_kg_s"] = (
            remaining if row["coolant_flow_order"] >= injection["coolant_flow_order"] else coolant_flow
        )
    states, mixing, liquid_end, gas_start = _gas_mixing(rows, injection, length, layer, operating, chamber, film_flow)
    capped_properties = [
        f"{label} при {format(temperature, '.2f').replace('.', ',')} К"
        for label, temperature in (("теплоёмкости", mean_temperature), ("вязкости", initial_temperature))
        if temperature > max_table_temperature
    ]
    property_temperature_note = ""
    if capped_properties:
        property_temperature_note = (
            f"Для {' и '.join(capped_properties)} взяты значения из верхней точки "
            f"приложения А ({max_table_temperature:g} К)."
        )
    result = FilmResult(film_flow, layer["film_propellant_percent"], 100 * film_flow / coolant_flow,
                        remaining, injection["i"], injection["x_m"], length, stability, reynolds, *mixing,
                        property_temperature_note=property_temperature_note,
                        liquid_end_section=liquid_end, gas_start_section=gas_start)
    return result, states


def apply_liquid_film(rows, layer, coolant_flow, total_flow, limits):
    """Set one mass takeoff in coolant order and one film profile in gas order."""
    injection = film_injection(rows, layer, limits)
    injection_x = injection["x_m"]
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
                      remaining_flow, injection["i"], injection_x, liquid_length)
