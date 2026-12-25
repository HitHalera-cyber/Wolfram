"""Run the calculation from a validated set of inputs and generate its reports."""

import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from Soplo_Table import DATA_DIR, TABLE_FILENAME
from sections.config import DEFAULT_NEAR_WALL_PROFILE, NEAR_WALL_PROFILES, validate_config
from sections.coolant_flow import select_coolant, solve_coolant
from sections.coolant_properties import appendix_temperature_range
from sections.film import FilmResult, apply_grd_film, apply_liquid_film, insert_film_station, uses_grd_film
from sections.cooling import (
    AnnularPassage, CorrugatedInsert, RectangularRibs,
    add_coolant_inlet, add_cooling_geometry, add_split_coolant_inlets, coolant_paths, section_boundaries,
)
from sections.mesh_plot import save_mesh_plot
from sections.limits import LimitCheck, check_cooling_limits, check_outlet_critical_temperature
from sections.sections import make_sections, mesh_from_config, write_sections
from sections.radiation import add_radiation
from sections.radiation_tables import CO2_EMISSIVITY_MAX_TEMPERATURE_K
from sections.thermal import add_thermal_balance


if TYPE_CHECKING:
    from chamber import ChamberResult


@dataclass(frozen=True)
class CoolantResult:
    name: str
    mass_flow_kg_s: float
    friction_loss_pa: float
    uses_appendix_properties: bool


@dataclass(frozen=True)
class ThermalResult:
    inlet_temperature_k: float
    outlet_temperature_k: float
    heat_w: float


@dataclass(frozen=True)
class CoolingCircuitResult:
    name: str
    mass_flow_kg_s: float
    inlet_pressure_pa: float
    friction_loss_pa: float
    thermal: ThermalResult | None

    @property
    def outlet_pressure_pa(self):
        return self.inlet_pressure_pa - self.friction_loss_pa


@dataclass(frozen=True)
class CalculationGeometry:
    chamber: "ChamberResult"
    contour: list[tuple[float, float, str]]
    rows: list[dict]
    boundaries: list[tuple[float, str]]
    passage_type: str | None
    inlet: dict | None


@dataclass(frozen=True)
class CalculationResult(CalculationGeometry):
    coolant: CoolantResult | None
    thermal: ThermalResult | None
    chamber_radiative_flux_w_m2: float | None
    head_note: str | None
    checks: list[LimitCheck]
    critical_check: LimitCheck | None
    csv_path: Path
    excel_path: Path | None
    mesh_plot_path: Path | None
    coolant_temperature_limit_k: float | None = None
    cooling_circuits: tuple[CoolingCircuitResult, ...] = ()
    word_path: Path | None = None
    method_notes: tuple[tuple[str, str], ...] = ()
    film: FilmResult | None = None
    extrapolation_notes: tuple[tuple[str, str], ...] = ()

    @property
    def coolant_supply_insufficient(self):
        if self.cooling_circuits:
            return any(circuit.outlet_pressure_pa <= 0 for circuit in self.cooling_circuits)
        return (self.coolant is not None
                and self.coolant.friction_loss_pa >= self.inlet["pressure_pa"])


def _calculate_geometry(config, *, include_radiation=False):
    mesh = mesh_from_config(config["mesh"])

    from chamber import calculate_chamber

    chamber = calculate_chamber(
        config["operating"], config["geometry"], include_radiation=include_radiation,
    )
    contour = chamber.contour
    boundaries = []
    passage = None
    passage_type = None
    cooling = config.get("cooling")
    inlet = cooling.get("inlet") if cooling is not None else None
    if cooling is not None:
        boundaries = section_boundaries(contour, cooling["sections"])
        throat_diameter = 2 * min(radius for _, radius, _ in contour)
        passage_type = cooling.get("passage_type", "rectangular")
        if passage_type == "annular":
            passage = AnnularPassage.from_config(cooling)
        else:
            passage_class = CorrugatedInsert if passage_type == "corrugated" else RectangularRibs
            passage = passage_class.from_config(cooling, throat_diameter)
            contour = passage.mark_pitch_transitions(contour)
        layer = cooling.get("near_wall_layer", {})
        if layer.get("film_enabled") and "film_x_m" in layer:
            contour = insert_film_station(contour, layer["film_x_m"])
    rows = make_sections(
        contour, None, None, chamber.temperature_k, chamber.pressure_pa,
        chamber.gamma, chamber.gas_constant, mesh=mesh, section_flow=chamber.section_flow,
    )
    if cooling is not None:
        add_cooling_geometry(rows, passage, boundaries)
    if inlet is not None:
        if inlet.get("dual_feed"):
            split_x = next(x for x, _, label in chamber.contour if label == "начало сужения")
            add_split_coolant_inlets(rows, inlet, split_x)
        else:
            add_coolant_inlet(rows, inlet)
    return CalculationGeometry(chamber, contour, rows, boundaries, passage_type, inlet), passage


def preview_geometry(config) -> CalculationGeometry:
    """Calculate the chamber and all mesh sections without writing reports."""
    validate_config(config)
    geometry, _ = _calculate_geometry(config)
    return geometry


def run_calculation(config, *, output_dir, config_path=None, on_kerosene_extrapolation=None) -> CalculationResult:
    """Calculate from a settings dictionary and write the configured CSV, XLSX and PNG.

    Relative report filenames are resolved under output_dir. Pass config_path
    when the settings came from a file, so a report cannot overwrite it.
    Input, dependency and file errors propagate to the caller.
    The optional callback receives a warning before the first kerosene extrapolation.
    """
    kerosene_extrapolation_used = False

    def warn_kerosene_extrapolation(message):
        nonlocal kerosene_extrapolation_used
        if kerosene_extrapolation_used:
            return
        kerosene_extrapolation_used = True
        if on_kerosene_extrapolation is None:
            warnings.warn(message, stacklevel=2)
        else:
            on_kerosene_extrapolation(message)

    validate_config(config)
    output_dir = Path(output_dir).resolve()
    output = output_dir / config["files"]["output"]
    inputs = {(DATA_DIR / TABLE_FILENAME).resolve()}
    if config_path is not None:
        inputs.add(Path(config_path).resolve())
    if output.suffix.lower() != ".csv" or output.resolve() in inputs:
        raise ValueError("Для таблицы сечений укажи отдельный выходной файл .csv.")
    plot_name = config["files"].get("mesh_plot")
    plot = output_dir / plot_name if plot_name else None
    if plot is not None and (plot.suffix.lower() != ".png" or plot.resolve() in inputs | {output.resolve()}):
        raise ValueError("Для графика сетки укажи отдельный выходной файл .png.")
    excel_name = config["files"].get("excel_report")
    excel = output_dir / excel_name if excel_name else None
    if excel is not None and (excel.suffix.lower() != ".xlsx" or excel.resolve() in inputs | {output.resolve()}):
        raise ValueError("Для отчёта Excel укажи отдельный выходной файл .xlsx.")
    word_name = config["files"].get("word_report")
    word = output_dir / word_name if word_name else None
    if word is not None and (word.suffix.lower() != ".docx" or word.resolve() in inputs):
        raise ValueError("Для отчёта Word укажи отдельный выходной файл .docx.")
    radiation = config.get("radiation")
    coolant_result = None
    thermal_summary = None
    circuits = ()
    chamber_radiative_flux = None
    film = None
    film_states = None
    cooling = config.get("cooling")
    inlet = cooling.get("inlet") if cooling is not None else None
    flow_settings = cooling.get("flow") if cooling is not None else None
    thermal = cooling.get("thermal") if cooling is not None else None
    layer = cooling.get("near_wall_layer") if cooling is not None else None
    limits = cooling.get("limits") if cooling is not None else None
    coolant_limit = limits["coolant_max_k"] if limits and limits.get("use_coolant_limit") else None
    if flow_settings is not None and inlet is None:
        raise ValueError("Для расчёта течения задай условия в cooling.inlet.")
    if excel is not None and flow_settings is None:
        raise ValueError("Для отчёта Excel нужен расчёт охладителя из блока cooling.flow.")
    if thermal is not None and flow_settings is None:
        raise ValueError("Для теплового баланса задай свойства охладителя в cooling.flow.")
    if radiation is not None and thermal is not None and layer is None:
        raise ValueError("Для совместного расчёта излучения и конвекции задай cooling.near_wall_layer.")
    geometry, passage = _calculate_geometry(config, include_radiation=radiation is not None)
    chamber, contour, rows = geometry.chamber, geometry.contour, geometry.rows
    boundaries, passage_type, inlet = geometry.boundaries, geometry.passage_type, geometry.inlet
    if radiation is not None:
        chamber_radiative_flux = add_radiation(rows, radiation, chamber)
    if flow_settings is not None:
        coolant_name, coolant_flow, coolant_properties = select_coolant(
            flow_settings, config["operating"], chamber.mass_flow_kg_s, chamber.mixture_ratio,
        )

        wall_cp = core_wall_cp = None
        if thermal is not None and layer is not None and layer.get("equilibrium_wall_cp"):
            from sections.cea_support import equilibrium_heat_capacity

            wall_cp = equilibrium_heat_capacity(config["operating"], layer["mixture_ratio"])
            core_wall_cp = equilibrium_heat_capacity(config["operating"], chamber.mixture_ratio)

        def solve_circuit(path, mass_flow):
            source = min(path, key=lambda row: row["coolant_flow_order"])
            supply = {
                "temperature_k": source["coolant_inlet_T_K"],
                "pressure_pa": source["coolant_inlet_p_Pa"],
            }

            def solve_thermal(heat_capacity):
                if thermal is None:
                    return None
                if layer is not None:
                    from sections.near_wall import add_layer_balance

                    return add_layer_balance(path, thermal, layer, chamber, mass_flow, heat_capacity,
                                             wall_cp=wall_cp, core_wall_cp=core_wall_cp, film_states=film_states)
                return add_thermal_balance(path, thermal, mass_flow, heat_capacity, chamber.temperature_k)

            name = source.get("coolant_circuit", "")
            if name:
                for row in path:
                    row["coolant_circuit_mass_flow_kg_s"] = mass_flow
            try:
                loss, result = solve_coolant(
                    path, passage, coolant_properties, flow_settings, mass_flow, coolant_name, supply,
                    solve_thermal, temperature_limit_k=coolant_limit,
                    on_kerosene_extrapolation=warn_kerosene_extrapolation,
                )
            except ValueError as error:
                if name:
                    raise ValueError(f"{name} · {error}") from error
                raise
            return CoolingCircuitResult(
                name, mass_flow, supply["pressure_pa"], loss, ThermalResult(*result) if result else None,
            )

        if inlet.get("dual_feed"):
            paths = coolant_paths(rows)
            share = inlet.get("chamber_flow_share", 0.3)
            feeds = (coolant_flow * share, coolant_flow * (1 - share))
            circuits = tuple(solve_circuit(path, mass_flow) for path, mass_flow in zip(paths, feeds))
            coolant_loss = max(circuit.friction_loss_pa for circuit in circuits)
            if thermal is not None:
                hottest = max((circuit.thermal for circuit in circuits), key=lambda state: state.outlet_temperature_k)
                thermal_summary = ThermalResult(hottest.inlet_temperature_k, hottest.outlet_temperature_k,
                                                sum(circuit.thermal.heat_w for circuit in circuits))
        else:
            circuit = solve_circuit(rows, coolant_flow)
            if layer is not None and layer.get("film_enabled"):
                if uses_grd_film(layer):
                    film, film_states = apply_grd_film(rows, layer, coolant_flow, coolant_name,
                                                        config["operating"], chamber, limits)
                else:
                    film = apply_liquid_film(rows, layer, coolant_flow, chamber.mass_flow_kg_s, limits)
                circuit = solve_circuit(rows, coolant_flow)
                injection = rows[film.injection_section - 1]
                if injection["coolant_pressure_pa"] <= injection["p_Pa"]:
                    raise ValueError("Давление охладителя в сечении ввода завесы должно быть выше давления газа.")
            coolant_loss = circuit.friction_loss_pa
            thermal_summary = circuit.thermal
        for row in rows:
            row["coolant_name"] = coolant_name
        coolant_result = CoolantResult(coolant_name, coolant_flow, coolant_loss,
                                       flow_settings.get("properties_source") == "appendix_a")
    checks = []
    critical_check = None
    if limits is not None:
        if thermal is None:
            raise ValueError("Для проверки ограничений задай охлаждение и тепловой баланс.")
        checks = check_cooling_limits(rows, limits, chamber.pressure_pa)
    custom_coolant = (coolant_result is not None
                      and coolant_result.name in config["operating"].get("custom_components", {}))
    if thermal is not None and coolant_limit is None and not custom_coolant:
        critical_check = check_outlet_critical_temperature(rows)
        checks.append(critical_check)
    extrapolated = [row for path in coolant_paths(rows) for row in path
                    if row.get("coolant_properties_extrapolated")] if coolant_result is not None else []
    extrapolation_note = None
    if extrapolated:
        low, high = appendix_temperature_range("Kerosene")
        hottest = max(extrapolated, key=lambda row: row["coolant_T_K"])
        checks.append(LimitCheck("Граница табличных свойств керосина", "К", hottest["coolant_T_K"],
                                 high, hottest, extrapolated[0]))
        extrapolation_note = (
            f"Диапазон исходных данных: {low:g}–{high:g} К. В {len(extrapolated)} сечениях "
            f"(до {hottest['coolant_T_K']:.2f} К) свойства получены линейной экстраполяцией "
            "по двум последним строкам приложения А. Результат оценочный, не подтверждает "
            "работоспособность или безопасность; нужны проверенные свойства для этих температур."
        )
    elif kerosene_extrapolation_used:
        extrapolation_note = "Свойства керосина экстраполировались на промежуточных итерациях."
    extrapolation_notes = []
    method_notes = [
        ("Газовый тракт", "Равновесный расчёт RocketCEA по сечениям с местным k."),
        ("Гидравлика", "§5.2 учитывает трение. Предел табл. 5.1 относится к давлению в камере."),
    ]
    if extrapolation_note:
        extrapolation_notes.append(("Свойства керосина", extrapolation_note))
    if chamber.nozzle_note:
        extrapolation_notes.append(("Профиль сопла", chamber.nozzle_note))
    if custom_coolant and thermal is not None and coolant_limit is None:
        method_notes.append((
            "Критическая температура охладителя",
            "Критическая температура Tкр пользовательского вещества не задана.",
        ))
    if circuits:
        method_notes.append((
            "Двойная подача",
            "Два независимых прямоточных контура. Граница на начале сужения. "
            "Потери и температура выхода проверяются по каждому контуру.",
        ))
    supply_insufficient = (any(circuit.outlet_pressure_pa <= 0 for circuit in circuits) if circuits else
                           coolant_result is not None and coolant_result.friction_loss_pa >= inlet["pressure_pa"])
    if supply_insufficient:
        method_notes.append((
            "Давление подачи",
            "Расчётные потери на трение исчерпывают давление подачи. Заданный расход недостижим.",
        ))
    if cooling is not None and passage_type == "corrugated":
        method_notes.extend((
            ("Гофрированная проставка", "Продольные каналы. Шаг ребра равен половине шага волны. "
             "Поперечный угол гофра задаёт форму плеча. Для наружной стенки принято ξр = 1."),
            ("Гидравлика гофра", "Для поправки на форму канала используется прямоугольник той же площади "
             "и высоты. Проходная площадь и гидравлический диаметр взяты из геометрии гофра."),
        ))
    if cooling is not None and passage_type == "annular":
        method_notes.append((
            "Гладкий кольцевой тракт",
            "Геометрия по стр. 48, коэффициент оребрения ηр = 1. "
            "Коэффициент формы канала для расчёта трения ω = 1,5 по стр. 55.",
        ))
    if thermal is not None:
        property_note = (
            "Свойства охладителя рассчитываются в CoolProp по местным температуре и давлению."
            if flow_settings.get("properties_source") == "coolprop" else
            "Свойства охладителя уточняются по расчётной температуре и табличному давлению."
            if coolant_properties is None else "Свойства охладителя заданы постоянными."
        )
        method_notes.append((
            "Тепловой баланс",
            f"Для однослойной стенки напрямую решается равенство потоков. {property_note}",
        ))
    head_note = None
    if "convection_phi3_integral" in rows[0]:
        inlet_integral = rows[0]["convection_phi3_integral"]
        if inlet_integral == 0:
            head_note = (
                "Формула (4.2) с нулевым начальным интегралом имеет особенность у головки. "
                "Расчётная температура и результат проверки предела вблизи головки зависят от сетки."
            )
        else:
            head_note = f"Формула (4.2) использует заданный начальный интеграл Φ₃ = {inlet_integral:g}."
        method_notes.append(("Конвекция", head_note))
    elif thermal is not None and layer is not None:
        method_notes.append(("Конвекция", "Используется местная модель по формуле (4.4)."))
    if thermal is not None and layer is not None:
        profile = layer.get("profile", DEFAULT_NEAR_WALL_PROFILE)
        method_notes.append(("Модель пристенка", NEAR_WALL_PROFILES[profile]))
    if film is not None and film.stability is not None:
        method_notes.append(("Жидкая завеса · GRD §4.3",
                             f"Ввод в сечении № {film.injection_section}, x = {film.injection_x_m:g} м. "
                             f"Длина плёнки {film.liquid_length_m:.4f} м, "
                             f"Re = {film.film_reynolds:.0f}, устойчивость {film.stability:.3f}. "
                             "После плёнки состав рассчитывается по GRD, свойства газа — RocketCEA."))
        method_notes.append(("Параметры перемешивания",
                             f"Доля пристенка {film.layer_percent:g}%, K = {film.mixing_coefficient:g}, "
                             f"толщина слоя {film.layer_thickness_m * 1000:g} мм, O/F после перемешивания "
                             f"{film.mixed_ratio:.4f}. {film.summary()}"))
        if film.gas_start_section is not None:
            method_notes.append(("Переход от плёнки к газу",
                                 f"Конец плёнки в сечении № {film.liquid_end_section}. "
                                 f"До газового сечения № {film.gas_start_section} поток растёт линейно. "
                                 "Далее свойства берутся из RocketCEA при местном составе."))
        if film.property_temperature_note:
            method_notes.append(("Свойства плёнки по приложению А", film.property_temperature_note))
        if stability_note := film.stability_range_note:
            method_notes.append(("Устойчивость плёнки по рис. 7", stability_note))
        if not 0.5 <= film.propellant_percent <= 2:
            method_notes.append(("Расход завесы",
                                 "Вариант вне рекомендуемого в §4.3 диапазона 0,5–2% общего расхода."))
    elif film is not None:
        method_notes.append(("Жидкая завеса · теплообмен",
                             f"Ввод в сечении № {film.injection_section}, x = {film.injection_x_m:g} м. "
                             f"Длина плёнки {film.liquid_length_m:.4f} м. "
                             "На плёнке сохраняется излучение. За плёнкой конвекция восстанавливается "
                             "линейно на заданной длине. Термохимия перемешивания не рассчитывается."))
    if rows[0].get("convection_B_extrapolated"):
        extrapolation_notes.append(("Конвекция · рис. 4.4", f"Коэффициент B экстраполирован при k = {chamber.gamma:g}."))
    if radiation is not None:
        method_notes.append(("Излучение", "Формулы (4.5)–(4.6). "
                             f"Длина луча {radiation['equivalent_path_m']:g} м и "
                             f"пропускание слоя {radiation['layer_transmission']:g} заданы в конфигурации."))
        if rows[0]["radiation_co2_emissivity"] > 0 and chamber.temperature_k > CO2_EMISSIVITY_MAX_TEMPERATURE_K:
            method_notes.append(("Рис. 4.7б", f"При температуре ядра {chamber.temperature_k:g} К "
                                 "излучательная способность CO₂ взята по строке "
                                 f"{CO2_EMISSIVITY_MAX_TEMPERATURE_K:g} К."))
        if rows[0]["radiation_h2o_beta_extrapolated"]:
            extrapolation_notes.append((
                "Излучение · рис. 4.7в",
                f"Поправка H₂O линейно экстраполирована с 2000 и 3000 К до {chamber.temperature_k:g} К.",
            ))
    method_notes.extend((f"Экстраполяция · {name}", message) for name, message in extrapolation_notes)
    write_sections(output, rows)
    if excel is not None:
        from sections.excel_report import write_cooling_workbook

        write_cooling_workbook(
            excel, rows, chamber.pressure_pa, checks=checks, boundaries=boundaries,
            method_notes=method_notes, config=config, chamber=chamber, circuits=circuits,
        )
    if plot is not None:
        save_mesh_plot(plot, contour, rows, boundaries=boundaries, inlet=inlet)

    result = CalculationResult(
        chamber=chamber, contour=contour, rows=rows, boundaries=boundaries, passage_type=passage_type,
        inlet=inlet.copy() if inlet is not None else None, coolant=coolant_result, thermal=thermal_summary,
        chamber_radiative_flux_w_m2=chamber_radiative_flux, head_note=head_note,
        checks=checks, critical_check=critical_check, csv_path=output.resolve(),
        excel_path=excel.resolve() if excel is not None else None,
        mesh_plot_path=plot.resolve() if plot is not None else None,
        coolant_temperature_limit_k=coolant_limit, cooling_circuits=circuits,
        word_path=word.resolve() if word is not None else None, method_notes=tuple(method_notes), film=film,
        extrapolation_notes=tuple(extrapolation_notes),
    )
    if word is not None:
        from sections.word_report import write_word_report

        write_word_report(result.word_path, result, config)
    return result
