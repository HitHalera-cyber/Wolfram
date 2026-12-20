"""Read the run configuration and identify missing or mistyped input fields."""

import math
import tomllib

from .custom_components import component_card
from .film import uses_grd_film


DEFAULT_NEAR_WALL_PROFILE = "core_at_throat"
NEAR_WALL_PROFILES = {
    DEFAULT_NEAR_WALL_PROFILE: "Переход к ядру в сужении",
    "layer_at_throat": "До горла, переход за горлом",
    "layer_to_exit": "До среза сопла",
}
FILM_FIELDS = ("film_section", "film_propellant_percent")
LEGACY_FILM_FIELDS = ("film_mass_flow_kg_s", "film_destruction_temperature_k",
                      "film_enthalpy_rise_j_kg", "film_stability", "film_recovery_length_m")
GRD_FILM_PARAMETERS = ("film_layer_percent", "film_mixing_coefficient", "film_layer_thickness_m")


def _fields(table, path, *, numbers="", strings="", integers="", booleans="", arrays="",
            optional_strings="", optional_numbers="", optional_booleans=""):
    groups = (
        (numbers, (int, float), "конечным числом", True),
        (strings, (str,), "непустой строкой", True),
        (integers, (int,), "целым числом", True),
        (booleans, (bool,), "значением true или false", True),
        (arrays, (list,), "массивом", True),
        (optional_strings, (str,), "строкой", False),
        (optional_numbers, (int, float), "конечным числом", False),
        (optional_booleans, (bool,), "значением true или false", False),
    )
    for keys, types, description, required in groups:
        for key in keys.split():
            field = f"{path}.{key}"
            if key not in table:
                if required:
                    raise ValueError(f"В конфигурации отсутствует поле {field}.")
                continue
            value = table[key]
            if (type(value) not in types
                    or (type(value) is float and not math.isfinite(value))
                    or (required and type(value) is str and not value.strip())):
                raise ValueError(f"Поле {field} должно быть {description}.")


def read_config(path):
    with path.open("rb") as stream:
        return validate_config(tomllib.load(stream))


def validate_config(config):
    if not isinstance(config, dict):
        raise ValueError("Настройки расчёта должны быть словарём.")

    def table(name, parent=None, *, required=True):
        container = config if parent is None else parent
        key = name.rsplit(".", 1)[-1]
        if key not in container:
            if required:
                raise ValueError(f"В конфигурации отсутствует блок [{name}].")
            return None
        value = container[key]
        if not isinstance(value, dict):
            raise ValueError(f"В конфигурации [{name}] должен быть таблицей TOML.")
        return value

    _fields(table("files"), "files", strings="output", optional_strings="excel_report mesh_plot word_report")
    operating = table("operating")
    _fields(operating, "operating", strings="fuel oxidizer",
            numbers="vacuum_thrust_n chamber_pressure_pa exit_pressure_pa",
            optional_numbers="mixture_ratio", optional_booleans="use_directive_core")
    if "mixture_ratio" in operating and operating["mixture_ratio"] <= 0:
        raise ValueError("Фиксированное массовое отношение O/F должно быть больше нуля.")
    components = table("operating.custom_components", operating, required=False)
    if components is not None:
        for name, definition in components.items():
            component_card(name, definition, "fuel")
    core = table("operating.core", operating, required=False)
    if core is not None:
        _fields(core, "operating.core",
                numbers="temperature_k mixture_ratio stoichiometric_ratio excess_oxidizer mass_flow_kg_s gamma")

    geometry = table("geometry")
    _fields(geometry, "geometry", booleans="conical_contraction",
            numbers="chamber_area_ratio chamber_rounding_ratio throat_rounding_ratio exit_angle_deg",
            optional_numbers="characteristic_length_m cylindrical_length_m")
    if "cylindrical_length_m" in geometry:
        if geometry["cylindrical_length_m"] <= 0:
            raise ValueError("Длина цилиндрического участка должна быть больше нуля.")
    elif geometry.get("characteristic_length_m", 0) <= 0:
        raise ValueError("Укажи положительную характеристическую длину L* или длину цилиндрического участка.")
    if geometry["conical_contraction"]:
        _fields(geometry, "geometry", numbers="contraction_angle_deg")

    mesh = table("mesh")
    _fields(mesh, "mesh", optional_strings="method")
    if mesh.get("method", "relative") == "relative":
        _fields(mesh, "mesh", integers="sections", numbers="throat_half_width_fraction throat_refinement")
    elif mesh["method"] == "graded":
        _fields(mesh, "mesh", integers="throat_layers", numbers="base_step_m growth_ratio")

    radiation = table("radiation", required=False)
    if radiation is not None:
        _fields(radiation, "radiation", numbers="wall_emissivity equivalent_path_m layer_transmission head_transition_m",
                optional_booleans="extrapolate_h2o_beta_high")
    cooling = table("cooling", required=False)
    if cooling is None:
        return config

    _fields(cooling, "cooling", arrays="sections", numbers="wall_mm channel_height_mm",
            optional_strings="passage_type", optional_numbers="outer_wall_mm")
    if "outer_wall_mm" in cooling and cooling["outer_wall_mm"] <= 0:
        raise ValueError("Толщина наружной стенки должна быть больше нуля.")
    passage_type = cooling.get("passage_type", "rectangular")
    if passage_type not in ("rectangular", "corrugated", "annular"):
        raise ValueError('Для cooling.passage_type выбери "rectangular", "corrugated" или "annular".')
    if passage_type != "annular":
        _fields(cooling, "cooling", numbers="rib_thickness_mm throat_min_pitch_mm max_pitch_mm")
    if passage_type == "corrugated":
        _fields(cooling, "cooling", numbers="corrugation_angle_deg")
    for index, section in enumerate(cooling["sections"], 1):
        field = f"cooling.sections[{index}]"
        if not isinstance(section, dict):
            raise ValueError(f"Элемент {field} должен быть таблицей TOML.")
        _fields(section, field, strings="start_at name")

    inlet = table("cooling.inlet", cooling, required=False)
    if inlet is not None:
        _fields(inlet, "cooling.inlet", strings="at", numbers="temperature_k pressure_pa",
                optional_booleans="dual_feed",
                optional_numbers="chamber_flow_share second_temperature_k second_pressure_pa")
        if inlet.get("dual_feed"):
            if not 0 < inlet.get("chamber_flow_share", 0.3) < 1:
                raise ValueError("В cooling.inlet.chamber_flow_share укажи долю расхода в камеру от 0 до 1.")
            for key in ("second_temperature_k", "second_pressure_pa"):
                if key in inlet and inlet[key] <= 0:
                    raise ValueError(f"В cooling.inlet.{key} нужно положительное значение.")
    flow = table("cooling.flow", cooling, required=False)
    if flow is not None:
        _fields(flow, "cooling.flow", numbers="roughness_mm",
                optional_strings="component properties_source", optional_numbers="component_flow_fraction fuel_flow_fraction",
                optional_booleans="extrapolate_kerosene")
        if passage_type != "annular":
            _fields(flow, "cooling.flow", numbers="rib_conductivity_w_m_k")
        table("cooling.flow.properties", flow, required=False)

    layer = table("cooling.near_wall_layer", cooling, required=False)
    if layer is not None and layer.get("excess_component", "fuel") not in ("fuel", "oxidizer"):
        raise ValueError('В cooling.near_wall_layer.excess_component выбери "fuel" или "oxidizer".')
    if layer is not None:
        profile = layer.get("profile", DEFAULT_NEAR_WALL_PROFILE)
        if not isinstance(profile, str) or profile not in NEAR_WALL_PROFILES:
            choices = ", ".join(NEAR_WALL_PROFILES)
            raise ValueError(f"В cooling.near_wall_layer.profile выбери одно из значений: {choices}.")
        layer_path = "cooling.near_wall_layer"
        _fields(layer, layer_path, optional_booleans="film_enabled",
                optional_numbers=" ".join(("film_x_m", "film_propellant_percent",
                                           *LEGACY_FILM_FIELDS, *GRD_FILM_PARAMETERS)))
        if "film_section" in layer:
            _fields(layer, layer_path, integers="film_section")
            if layer["film_section"] < 2:
                raise ValueError("Для отбора на завесу укажи номер внутреннего сечения, начиная с № 2.")
            if "film_x_m" in layer:
                raise ValueError("Для завесы задай либо номер сечения film_section, либо координату film_x_m.")
        if layer.get("film_enabled"):
            if layer.get("film_x_m", 0) < 0:
                raise ValueError("Координата завесы должна быть неотрицательной.")
            if uses_grd_film(layer):
                _fields(layer, layer_path, numbers="film_propellant_percent")
                if not 0 < layer["film_propellant_percent"] < 100:
                    raise ValueError("Доля расхода на завесу должна быть больше 0 и меньше 100%.")
                if any(layer.get(key, 1) <= 0 for key in GRD_FILM_PARAMETERS):
                    raise ValueError("Параметры перемешивания завесы должны быть положительными.")
                if layer.get("film_layer_percent", 0) >= 100 - layer["film_propellant_percent"]:
                    raise ValueError("Суммарная доля пристенка и завесы должна быть меньше 100%.")
            else:
                _fields(layer, layer_path, numbers=" ".join(LEGACY_FILM_FIELDS))
                if any(layer[key] <= 0 for key in LEGACY_FILM_FIELDS) or layer["film_stability"] > 1:
                    raise ValueError("Параметры прежней модели завесы должны быть положительными, устойчивость — до 1.")
            if not inlet or inlet.get("dual_feed") or flow is None or cooling.get("thermal") is None:
                raise ValueError("Для жидкой завесы нужны тепловой баланс и один контур с подачей охладителя.")
            if flow.get("component", "fuel") != "fuel" or layer.get("excess_component", "fuel") != "fuel":
                raise ValueError("Жидкая завеса в этой модели отбирается из горючего при избытке горючего у стенки.")
    thermal = table("cooling.thermal", cooling, required=False)
    if thermal is not None:
        _fields(thermal, "cooling.thermal", numbers="wall_conductivity_w_m_k", optional_strings="convection_model",
                optional_numbers="convection_inlet_integral")
        if inlet and inlet.get("dual_feed") and layer is not None and thermal.get("convection_model") == "4.2":
            raise ValueError("Для двойной подачи выбери формулу конвекции (4.4). "
                             "Интегральная формула (4.2) требует общего профиля стенки для обоих контуров.")
        if layer is None:
            _fields(thermal, "cooling.thermal", numbers="gas_convection_w_m2_k gas_recovery_factor")
        else:
            _fields(layer, "cooling.near_wall_layer", optional_numbers="b_coefficient cp_at_wall_j_kg_k",
                    optional_booleans="equilibrium_wall_cp", optional_strings="excess_component",
                    numbers="temperature_k cp_gas_j_kg_k gas_constant_j_kg_k viscosity_pa_s "
                            "prandtl nonisobaric_factor mixture_ratio excess_oxidizer")
            if not layer.get("equilibrium_wall_cp"):
                _fields(layer, "cooling.near_wall_layer", numbers="cp_at_wall_j_kg_k")
    limits = table("cooling.limits", cooling, required=False)
    if limits is not None:
        _fields(limits, "cooling.limits",
                numbers="wall_gas_max_k wall_coolant_max_k pressure_loss_max_percent",
                optional_numbers="coolant_max_k", optional_booleans="use_coolant_limit")
        if limits.get("use_coolant_limit"):
            value = limits.get("coolant_max_k")
            if value is None or value <= 0:
                raise ValueError("В cooling.limits.coolant_max_k задай положительный предел охладителя.")
    return config
