"""First-pass coolant flow with constant liquid and rib properties."""

import math
from bisect import bisect_right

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

# Rectangular-channel form factor on page 55.
SHAPE_FACTORS = (
    (0.05, 1.50), (0.10, 1.32), (0.20, 1.25), (0.30, 1.10),
    (0.40, 1.03), (0.50, 0.97), (0.70, 0.91), (1.00, 0.90),
)


def friction_factor(reynolds, relative_roughness, aspect):
    if not SHAPE_FACTORS[0][0] <= aspect <= 1:
        raise ValueError("Отношение сторон канала вне диапазона таблицы на стр. 55.")
    index = min(bisect_right(SHAPE_FACTORS, (aspect, math.inf)), len(SHAPE_FACTORS) - 1)
    (a, fa), (b, fb) = SHAPE_FACTORS[index - 1:index + 1]
    shape = fa + (fb - fa) * (aspect - a) / (b - a)
    if reynolds < 3500:
        return 64 * shape / reynolds
    if not 0.0001 <= relative_roughness <= 0.06001:
        raise ValueError("Относительная шероховатость вне диапазона формул на стр. 55.")
    if reynolds >= 560 / relative_roughness:
        return shape / (2 * math.log10(3.7 / relative_roughness))**2
    if relative_roughness >= 0.01:
        return 0.1 * (1.46 * relative_roughness + 100 / reynolds)**0.25 * shape
    return 1.42 * shape / math.log10(reynolds / relative_roughness)**2


def select_coolant(config, operating, total_flow, mixture_ratio):
    component = config.get("component", "fuel")
    if component not in ("fuel", "oxidizer"):
        raise ValueError('В cooling.flow.component выбери "fuel" или "oxidizer".')
    name = operating[component].strip()
    coolant = COOLANT_NAMES.get(name.casefold())
    if coolant is None:
        names = ", ".join(APPENDIX_COOLANTS)
        raise ValueError(f"{name!r} отсутствует в списке охладителей приложения А: {names}.")
    fraction = config.get("component_flow_fraction", config.get("fuel_flow_fraction", 1.0))
    if type(fraction) not in (int, float) or not math.isfinite(fraction) or not 0 < fraction <= 1:
        raise ValueError("Доля расхода охладителя должна быть больше 0 и не больше 1.")

    catalog = config.get("properties")
    if catalog is None:
        # A legacy variant can still contain the original inline fuel properties.
        catalog = {config["fuel"]: config} if "fuel" in config and component == "fuel" else {}
    properties_by_name = {key.casefold(): values for key, values in catalog.items()}
    properties = properties_by_name.get(name.casefold(), properties_by_name.get(coolant.casefold()))
    if properties is None:
        raise ValueError(f'В cooling.flow.properties."{name}" задай свойства выбранного охладителя.')

    component_flow = total_flow / (1 + mixture_ratio)
    if component == "oxidizer":
        component_flow *= mixture_ratio
    return name, component_flow * fraction, properties


def add_coolant_flow(rows, ribs, properties, settings, mass_flow):
    density, viscosity, specific_heat, conductivity = (
        properties[key] for key in (
            "density_kg_m3", "viscosity_pa_s", "specific_heat_j_kg_k", "conductivity_w_m_k",
        )
    )
    rib_conductivity = settings["rib_conductivity_w_m_k"]
    roughness_mm = settings["roughness_mm"]
    if not all(
        type(value) in (int, float) and math.isfinite(value) and value > 0
        for value in (density, viscosity, specific_heat, conductivity, rib_conductivity, roughness_mm)
    ):
        raise ValueError("Свойства охладителя, теплопроводность рёбер и шероховатость должны быть положительными.")
    prandtl = specific_heat * viscosity / conductivity

    def flow_at(geometry):
        speed = mass_flow / (density * geometry["coolant_flow_area_m2"])
        diameter = geometry["coolant_hydraulic_D_m"]
        reynolds = density * speed * diameter / viscosity
        return speed, diameter, reynolds

    for row in rows:
        speed, diameter, reynolds = flow_at(row)
        if reynolds < 3500:
            nusselt = 0.33 * reynolds**0.5 * prandtl**(1 / 3)
        else:
            nusselt = 0.023 * reynolds**0.8 * prandtl**0.4
        alpha = nusselt * conductivity / diameter
        psi = ribs.height_m * math.sqrt(2 * alpha / (rib_conductivity * ribs.rib_m))
        efficiency = math.tanh(psi) / psi
        pitch = row["rib_pitch_m"]
        rib_factor = 1 + (2 * ribs.height_m * efficiency - ribs.rib_m) / pitch
        row.update(
            coolant_speed_m_s=speed, coolant_Re=reynolds, coolant_Pr=prandtl, coolant_Nu=nusselt,
            coolant_alpha_W_m2_K=alpha, coolant_rib_efficiency=efficiency,
            coolant_effective_alpha_W_m2_K=alpha * rib_factor,
            coolant_friction_dp_to_next_pa="", coolant_pressure_pa="",
        )

    flow_rows = rows if rows[0]["coolant_flow_order"] == 1 else rows[::-1]
    inlet_pressure = flow_rows[0]["coolant_inlet_p_Pa"]
    total_loss = 0.0
    flow_rows[0]["coolant_pressure_pa"] = inlet_pressure
    for current, following in zip(flow_rows, flow_rows[1:]):
        axial_first = min(current, following, key=lambda row: row["i"])
        # Each rib-count change is a mesh boundary. Evaluate within the segment
        # so the channel area on one side of a jump is never averaged with the other.
        geometry = ribs.geometry_at((current["D_m"] + following["D_m"]) / 2)
        speed, diameter, reynolds = flow_at(geometry)
        width = geometry["channel_width_m"]
        aspect = min(width, ribs.height_m) / max(width, ribs.height_m)
        relative_roughness = roughness_mm / (1000 * diameter)
        xi = friction_factor(reynolds, relative_roughness, aspect)
        loss = xi * (axial_first["ds_to_next_m"] / diameter) * (density * speed**2 / 2)
        total_loss += loss
        current["coolant_friction_dp_to_next_pa"] = loss
        following["coolant_pressure_pa"] = inlet_pressure - total_loss
    return total_loss
