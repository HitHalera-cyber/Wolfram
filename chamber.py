"""Calculate the chamber state and generate its axial contour."""

import math
from dataclasses import dataclass, field
from typing import Callable

from scipy.integrate import quad
from scipy.interpolate import CubicHermiteSpline
from scipy.optimize import minimize_scalar

from Soplo_Table import DATA_DIR, TABLE_FILENAME, find_nozzle_params, load_nozzle_tables
from sections.cea_support import create_cea, equilibrium_nozzle_sections
from sections.sections import area_ratio


@dataclass(frozen=True)
class ChamberResult:
    mixture_ratio: float
    stoichiometric_ratio: float
    excess_oxidizer: float
    exhaust_velocity_m_s: float
    mass_flow_kg_s: float
    temperature_k: float
    pressure_pa: float
    gamma: float
    gas_constant: float
    contour: list[tuple[float, float, str]]
    h2o_mole_fraction: float = 0.0
    co2_mole_fraction: float = 0.0
    nozzle_note: str | None = None
    section_flow: Callable[[float, bool], tuple[float, float, float, float, float, float]] | None = field(
        default=None, repr=False, compare=False,
    )


def build_contour(throat_radius, exit_radius, exit_length, beta_m, beta_a, geometry):
    chamber_radius = throat_radius * math.sqrt(geometry["chamber_area_ratio"])
    upstream_round = chamber_radius * geometry["chamber_rounding_ratio"]
    throat_round = throat_radius * geometry["throat_rounding_ratio"]
    if not (chamber_radius > throat_radius and min(upstream_round, throat_round) > 0):
        raise ValueError("Проверь отношение площадей камеры и радиусы скруглений.")

    radial_drop = chamber_radius - throat_radius
    total_round = upstream_round + throat_round
    if geometry["conical_contraction"]:
        degrees = geometry["contraction_angle_deg"]
        if not 0 < degrees <= 80:
            raise ValueError("Угол входа должен быть больше 0° и не больше 80°.")
        angle = math.radians(degrees)
        cone_drop = radial_drop - (1 - math.cos(angle)) * total_round
        if cone_drop < 0:
            raise ValueError("Коническая вставка имеет отрицательную длину. Проверь геометрию в variant.toml.")
        cone_length = cone_drop / math.tan(angle)
    else:
        cosine = 1 - radial_drop / total_round
        if not -1 <= cosine <= 1:
            raise ValueError("Заданные дуги сужения не стыкуются.")
        angle = math.acos(cosine)
        if not 50 <= math.degrees(angle) <= 80:
            raise ValueError("Угол стыка дуг должен быть в пределах 50–80°.")
        cone_length = 0.0

    first_end = upstream_round * math.sin(angle)
    cone_end = first_end + cone_length
    throat_x_local = cone_end + throat_round * math.sin(angle)
    first_end_radius = chamber_radius - upstream_round * (1 - math.cos(angle))

    def chamber_arc(x):
        return chamber_radius - x**2 / (upstream_round + math.sqrt(upstream_round**2 - x**2))

    def cone(x):
        return first_end_radius - (x - first_end) * math.tan(angle)

    def throat_arc(x):
        return throat_radius + x**2 / (throat_round + math.sqrt(throat_round**2 - x**2))

    def contraction_arc(x):
        return throat_arc(x - throat_x_local)

    contraction = [(0.0, first_end, chamber_arc, "начало сужения")]
    if cone_length > 0:
        contraction.append((first_end, cone_end, cone, "начало конической вставки"))
    contraction.append((cone_end, throat_x_local, contraction_arc, "начало дуги горла"))
    chamber_length = geometry.get("cylindrical_length_m")
    if chamber_length is None:
        characteristic_length = geometry["characteristic_length_m"]
        if not math.isfinite(characteristic_length) or characteristic_length <= 0:
            raise ValueError("Характеристическая длина L* должна быть больше нуля.")
        contraction_volume = sum(
            quad(lambda x: math.pi * radius(x)**2, a, b)[0]
            for a, b, radius, _ in contraction
        )
        chamber_length = (
            characteristic_length * math.pi * throat_radius**2 - contraction_volume
        ) / (math.pi * chamber_radius**2)
        if chamber_length <= 0:
            raise ValueError("При заданной приведённой длине цилиндрическая часть не помещается.")
    elif not math.isfinite(chamber_length) or chamber_length <= 0:
        raise ValueError("Длина цилиндрического участка должна быть больше нуля.")

    # Continue the throat arc to the table's initial expansion angle.
    # Interpret the table length as the total distance from throat to exit.
    x_m = throat_round * math.sin(beta_m)
    if not 0 < x_m < exit_length:
        raise ValueError("Табличная длина сопла несовместима с дугой горловины.")
    radius_m = throat_arc(x_m)
    if radius_m >= exit_radius:
        raise ValueError("Точка M должна иметь радиус меньше радиуса среза.")
    tail = CubicHermiteSpline(
        [x_m, exit_length], [radius_m, exit_radius], [math.tan(beta_m), math.tan(beta_a)]
    )
    curvature_extrema = tail.derivative(2).roots(extrapolate=False)
    if any(tail.derivative()(x) < -1e-10 for x in (x_m, *curvature_extrema, exit_length)):
        raise ValueError("При заданной геометрии закритический профиль перестаёт расширяться.")

    points = [(0.0, chamber_radius, "головка")]
    for a, b, radius, label in contraction:
        for i in range(32):
            x = a + (b - a) * i / 32
            points.append((chamber_length + x, radius(x), label if i == 0 else ""))

    throat_x = chamber_length + throat_x_local
    for a, b, radius, label in (
        (0.0, x_m, throat_arc, "критическое сечение"),
        (x_m, exit_length, tail, "точка M"),
    ):
        for i in range(64):
            x = a + (b - a) * i / 64
            points.append((throat_x + x, float(radius(x)), label if i == 0 else ""))
    points.append((throat_x + exit_length, exit_radius, "срез"))
    return points


def calculate_chamber(operating, geometry, *, include_radiation=False):
    pressure = operating["chamber_pressure_pa"]
    exit_pressure = operating["exit_pressure_pa"]
    thrust = operating["vacuum_thrust_n"]
    if not all(math.isfinite(value) for value in (pressure, exit_pressure, thrust)) or not (
        pressure > exit_pressure > 0 and thrust > 0
    ):
        raise ValueError("Проверь давления и тягу.")

    try:
        cea = create_cea(
            oxName=operating["oxidizer"], fuelName=operating["fuel"],
            custom_components=operating.get("custom_components"),
            pressure_units="Pa", temperature_units="K", isp_units="m/s", cstar_units="m/s",
        )
    except ImportError as error:
        raise ValueError(
            "RocketCEA не загрузился. Установи зависимости: "
            "python -m pip install -r sections/requirements.txt."
        ) from error

    def cea_expansion_ratio(ratio):
        return cea.get_eps_at_PcOvPe(Pc=pressure, MR=ratio, PcOvPe=pressure / exit_pressure)

    def negative_impulse(ratio):
        return -cea.get_Isp(Pc=pressure, MR=ratio, eps=cea_expansion_ratio(ratio))

    core = operating.get("core") if operating.get("use_directive_core", True) else None
    if core is None:
        ratio = operating.get("mixture_ratio")
        if ratio is None:
            optimum = minimize_scalar(
                negative_impulse, bounds=(0.5, 10.0), method="bounded", options={"xatol": 1e-4}
            )
            if not optimum.success:
                raise ValueError("Не удалось подобрать соотношение компонентов в заданном диапазоне.")
            ratio = float(optimum.x)
    else:
        ratio, stoichiometric, excess, given_temperature, given_gamma, given_flow = (
            core[key] for key in ("mixture_ratio", "stoichiometric_ratio", "excess_oxidizer",
                                  "temperature_k", "gamma", "mass_flow_kg_s")
        )
        if not all(math.isfinite(value) and value > 0 for value in (
            ratio, stoichiometric, excess, given_temperature, given_gamma, given_flow,
        )) or given_gamma <= 1:
            raise ValueError("Проверь положительные исходные данные ядра и k > 1.")
        if not math.isclose(ratio / stoichiometric, excess, rel_tol=0.01):
            raise ValueError("В operating.core должно выполняться α = Km / Km_стех.")
    cea_eps = cea_expansion_ratio(ratio)
    velocity, cstar, temperature, molar_mass, gamma = cea.get_IvacCstrTc_ChmMwGam(
        Pc=pressure, MR=ratio, eps=cea_eps,
    )
    if not (cea_eps > 1 and gamma > 1 and all(
        math.isfinite(value) and value > 0 for value in (velocity, cstar, temperature, molar_mass, gamma)
    )):
        raise ValueError("RocketCEA вернул некорректные термодинамические параметры.")
    if core is None:
        equivalence_ratio = cea.get_eqratio(Pc=pressure, MR=ratio, eps=cea_eps)[1]
        if not math.isfinite(equivalence_ratio) or equivalence_ratio <= 0:
            raise ValueError("RocketCEA вернул некорректный коэффициент состава смеси.")
        excess = 1 / equivalence_ratio
        stoichiometric = ratio * equivalence_ratio
        mass_flow = thrust / velocity
    else:
        temperature, gamma, mass_flow = given_temperature, given_gamma, given_flow
    gas_constant = 8314.46261815324 / molar_mass
    section_flow = None
    contour_gamma = gamma
    if core is None:
        exit_area_ratio, contour_gamma, section_flow = equilibrium_nozzle_sections(
            cea, pressure, ratio, exit_pressure,
        )
        diameter_ratio = math.sqrt(exit_area_ratio)
        throat_radius = math.sqrt(mass_flow * cstar / (pressure * math.pi))
    else:
        # Match the area and sonic mass flux to the isentropic section model.
        exit_mach_squared = 2 * math.expm1((gamma - 1) / gamma * math.log(pressure / exit_pressure)) / (gamma - 1)
        if exit_mach_squared <= 1:
            raise ValueError("Для сверхзвукового среза заданное давление должно быть ниже критического.")
        diameter_ratio = math.sqrt(area_ratio(math.sqrt(exit_mach_squared), gamma))
        throat_temperature = temperature * 2 / (gamma + 1)
        throat_pressure = pressure * (throat_temperature / temperature)**(gamma / (gamma - 1))
        throat_density = throat_pressure / (gas_constant * throat_temperature)
        throat_velocity = math.sqrt(gamma * gas_constant * throat_temperature)
        throat_radius = math.sqrt(mass_flow / (math.pi * throat_density * throat_velocity))
    beta_a_deg = geometry["exit_angle_deg"]
    beta_m, relative_exit_length = find_nozzle_params(
        contour_gamma, diameter_ratio, 2 * beta_a_deg, extrapolate_k=True,
    )
    tabulated_gamma = load_nozzle_tables(DATA_DIR / TABLE_FILENAME)
    nozzle_note = None
    if contour_gamma < min(tabulated_gamma) or contour_gamma > max(tabulated_gamma):
        nozzle_note = f"Геометрия сопла: линейная экстраполяция таблицы при k = {contour_gamma:.4f}."
    contour = build_contour(
        throat_radius, throat_radius * diameter_ratio, relative_exit_length * throat_radius,
        beta_m, math.radians(beta_a_deg), geometry,
    )
    fractions = {}
    if include_radiation:
        _, fractions = cea.get_SpeciesMoleFractions(Pc=pressure, MR=ratio, eps=cea_eps)
        # CEA prefixes reference species such as CO2 with an asterisk.
        fractions = {name.lstrip("*"): values for name, values in fractions.items()}
    return ChamberResult(
        ratio, stoichiometric, excess, velocity, mass_flow, temperature, pressure, gamma,
        gas_constant, contour,
        float(fractions.get("H2O", (0.0, 0.0))[1]),
        float(fractions.get("CO2", (0.0, 0.0))[1]),
        nozzle_note, section_flow,
    )
