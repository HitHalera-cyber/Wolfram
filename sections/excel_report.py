"""Write the calculated cooling tables from §5.2 as an Excel workbook."""

from numbers import Integral, Real

from openpyxl import Workbook
from openpyxl.chart import Reference, ScatterChart, Series
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .cooling import coolant_paths


def _write_sheet(book, title, headers, records):
    sheet = book.create_sheet(title)
    sheet.append(headers)
    for row_index, record in enumerate(records, 2):
        values = [
            None if value == "" else
            int(value) if isinstance(value, Integral) else
            float(value) if isinstance(value, Real) else value
            for value in record
        ]
        sheet.append(values)
        for column, value in enumerate(values, 1):
            cell = sheet.cell(row_index, column)
            if isinstance(value, str):
                cell.data_type = "s"
            elif isinstance(value, float):
                cell.number_format = "0.0000" if abs(value) >= 0.001 else "0.0000E+00"
    for cell in sheet[1]:
        cell.fill = PatternFill(fill_type="solid", fgColor="19344B")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.row_dimensions[1].height = 32
    for index, name in enumerate(headers, 1):
        sheet.column_dimensions[get_column_letter(index)].width = min(29, max(14, len(name) + 2))
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = sheet.dimensions
    return sheet


def _write_profiles(book, rows, paths, boundaries):
    inlet_pressures = {row["i"]: path[0]["coolant_pressure_pa"] for path in paths for row in path}
    segments = {
        min(a["i"], b["i"]): (
            (a["x_m"] + b["x_m"]) / 2,
            a["coolant_friction_dp_to_next_pa"] / 1000,
        )
        for path in paths for a, b in zip(path, path[1:])
    }
    sheet = _write_sheet(
        book, "Профили по тракту",
        ("Сечение", "x, м", "Зона", "T горячей стенки, К", "Накопленные потери, МПа",
         "x середины отрезка, м", "Потери на отрезке, кПа", "T стенки со стороны охладителя, К",
         "T охладителя, К", "q конвекции, МВт/м²", "q излучения, МВт/м²", "q суммарный, МВт/м²"),
        (
            (row["i"], row["x_m"], row["cooling_section"], row.get("wall_gas_side_T_K"),
             (inlet_pressures[row["i"]] - row["coolant_pressure_pa"]) / 1e6,
             *segments.get(row["i"], (None, None)), row.get("wall_coolant_side_T_K"),
             row.get("coolant_T_K"), *(
                 row[key] / 1e6 if key in row else None
                 for key in ("convective_heat_flux_W_m2", "radiative_heat_flux_W_m2")
             ), row.get("total_heat_flux_W_m2", row.get("convective_heat_flux_W_m2", 0)) / 1e6
             if "convective_heat_flux_W_m2" in row else None)
            for row in rows
        ),
    )
    throat = min(rows, key=lambda row: row["D_m"])
    markers = [("Горло", throat["x_m"])]
    markers.extend((f"Начало секции: {name}", x) for x, name in boundaries[1:])
    profiles = [
        ("Накопленные потери по ходу охладителя", "МПа", 2, (("Накопленные потери", 5),)),
        ("Потери на отрезках", "кПа", 6, (("Потери на отрезке", 7),)),
    ]
    if "wall_gas_side_T_K" in rows[0]:
        heat_fluxes = [("Конвекция", 10), ("Суммарный поток", 12)]
        if "radiative_heat_flux_W_m2" in rows[0]:
            heat_fluxes.insert(1, ("Излучение", 11))
        profiles[:0] = [
            ("Температуры по тракту · рис. 5.5", "К", 2,
             (("Горячая стенка", 4), ("Стенка со стороны охладителя", 8), ("Охладитель", 9))),
            ("Тепловые потоки · рис. 5.6", "МВт/м²", 2, heat_fluxes),
        ]

    marker_row = len(rows) + 4
    for index, (title, units, x_column, series_columns) in enumerate(profiles):
        chart = ScatterChart()
        chart.title = title
        chart.x_axis.title = "x, м"
        chart.y_axis.title = units
        chart.width, chart.height = 24, 11
        values = []
        for path in paths:
            indices = [row["i"] for row in path if x_column != 6 or row["i"] in segments]
            if not indices:
                continue
            start, end = min(indices) + 1, max(indices) + 1
            x_values = Reference(sheet, min_col=x_column, min_row=start, max_row=end)
            for (name, y_column), color in zip(series_columns, ("22649A", "B54F20", "2C7A58")):
                y_values = Reference(sheet, min_col=y_column, min_row=start, max_row=end)
                label = f"{name} · {path[0]['coolant_circuit']}" if len(paths) > 1 else name
                series = Series(y_values, x_values, title=label)
                if x_column == 6:
                    series.marker.symbol = "circle"
                    series.marker.size = 3
                    series.graphicalProperties.line.noFill = True
                else:
                    series.graphicalProperties.line.solidFill = color
                chart.series.append(series)
                values.extend(sheet.cell(row, y_column).value for row in range(start, end + 1))
        if not values:
            continue
        low, high = min(values), max(values)
        if low == high:
            high += 1
        for marker_index, (name, x) in enumerate(markers):
            sheet.cell(marker_row, 2, x)
            sheet.cell(marker_row + 1, 2, x)
            sheet.cell(marker_row, 3, low)
            sheet.cell(marker_row + 1, 3, high)
            marker_x = Reference(sheet, min_col=2, min_row=marker_row, max_row=marker_row + 1)
            marker_y = Reference(sheet, min_col=3, min_row=marker_row, max_row=marker_row + 1)
            marker = Series(marker_y, marker_x, title=name)
            marker.graphicalProperties.line.solidFill = "A34A22" if marker_index == 0 else "777777"
            marker.graphicalProperties.line.prstDash = "dash"
            chart.series.append(marker)
            sheet.row_dimensions[marker_row].hidden = True
            sheet.row_dimensions[marker_row + 1].hidden = True
            marker_row += 2
        chart.visible_cells_only = False
        sheet.add_chart(chart, f"N{2 + 23 * index}")


def variant_inputs(config, chamber, coolant_inlet):
    operating = config["operating"]
    cooling = config.get("cooling", {})
    inlet = cooling.get("inlet", {})
    inlet_pressure_pa = inlet.get("pressure_pa")
    flow = cooling.get("flow", {})
    constant_properties = ()
    if flow.get("properties_source", "constant") == "constant":
        constant_properties = (
            ("Плотность охладителя", "ρ", "кг/м³", coolant_inlet["coolant_density_kg_m3"]),
            ("Вязкость охладителя", "μ", "Па·с", coolant_inlet["coolant_viscosity_pa_s"]),
            ("Теплоёмкость охладителя", "c_p", "Дж/(кг·К)", coolant_inlet["coolant_cp_j_kg_k"]),
            ("Теплопроводность охладителя", "λ", "Вт/(м·К)", coolant_inlet["coolant_conductivity_w_m_k"]),
        )
    passage = cooling.get("passage_type", "rectangular")
    passage_names = {
        "rectangular": "Прямоугольные рёбра",
        "corrugated": "Гофрированная проставка",
        "annular": "Гладкий кольцевой тракт",
    }
    ribbed = passage != "annular"
    layer = cooling.get("near_wall_layer", {})
    limits = cooling.get("limits", {})
    radiation = config.get("radiation", {})
    core_source = "RocketCEA" if chamber.section_flow is not None else "Заданные параметры"
    custom_details = []
    for role, label in (("fuel", "Горючее"), ("oxidizer", "Окислитель")):
        component = operating.get("custom_components", {}).get(operating[role])
        if component is not None:
            custom_details.extend((
                (f"{label} · химическая формула", "", "", component["formula"]),
                (f"{label} · энтальпия образования", "ΔHf", "кДж/моль", component["enthalpy_kj_mol"]),
                (f"{label} · температура для ΔHf", "T", "К", component.get("temperature_k", 298.15)),
            ))
    groups = (
        ("Двигатель", (
            ("Окислитель", "", "", operating["oxidizer"]),
            ("Горючее", "", "", operating["fuel"]),
            ("Тяга в пустоте", "P_п", "кН", operating["vacuum_thrust_n"] / 1000),
            ("Давление в камере", "p_кс", "МПа", chamber.pressure_pa / 1e6),
            ("Давление на срезе", "p_a", "МПа", operating["exit_pressure_pa"] / 1e6),
            *custom_details,
        )),
        ("Ядро · " + core_source, (
            ("Температура ядра", "T_кс", "К", chamber.temperature_k),
            ("Стехиометрическое соотношение", "K_m,стех", "", chamber.stoichiometric_ratio),
            ("Коэффициент избытка окислителя", "α_ок", "", chamber.excess_oxidizer),
            ("Массовое отношение O/F", "K_m", "", chamber.mixture_ratio),
            ("Суммарный расход топлива", "ṁ_т", "кг/с", chamber.mass_flow_kg_s),
            ("Показатель адиабаты", "k", "", chamber.gamma),
        )),
        ("Пристеночный слой", (
            ("Массовое отношение O/F", "K_m,ст", "", layer.get("mixture_ratio")),
            ("Коэффициент избытка окислителя", "α_ок,ст", "", layer.get("excess_oxidizer")),
            ("Температура торможения", "T_0г", "К", layer.get("temperature_k")),
            ("Теплоёмкость газа", "c_p,г", "Дж/(кг·К)", layer.get("cp_gas_j_kg_k")),
            ("Теплоёмкость у стенки", "c_p,г.ст", "Дж/(кг·К)",
             "Равновесие газовой фазы RocketCEA" if layer.get("equilibrium_wall_cp") else layer.get("cp_at_wall_j_kg_k")),
            ("Газовая постоянная", "R_г", "Дж/(кг·К)", layer.get("gas_constant_j_kg_k")),
            ("Динамическая вязкость", "μ_г", "Па·с", layer.get("viscosity_pa_s")),
            ("Число Прандтля", "Pr", "", layer.get("prandtl")),
            ("Коэффициент неизобаричности", "ε_неиз", "", layer.get("nonisobaric_factor")),
        )),
        ("Тракт охлаждения", (
            ("Тип тракта", "", "", passage_names[passage]),
            ("Высота тракта", "h", "мм", cooling.get("channel_height_mm")),
            ("Толщина огневой стенки", "δ_ст", "мм", cooling.get("wall_mm")),
            ("Толщина наружной стенки", "δ_нар", "мм", cooling.get("outer_wall_mm")),
            ("Толщина ребра или листа", "δ_р", "мм", cooling.get("rib_thickness_mm") if ribbed else None),
            ("Минимальный шаг у критики", "t_N,min", "мм", cooling.get("throat_min_pitch_mm") if ribbed else None),
            ("Предельный шаг", "t_N,max", "мм", cooling.get("max_pitch_mm") if ribbed else None),
            ("Поперечный угол гофра", "γ_гоф", "°",
             cooling.get("corrugation_angle_deg") if passage == "corrugated" else None),
            ("Абсолютная шероховатость", "Δ", "мм", flow.get("roughness_mm")),
            ("Место подачи", "", "", "Головка и начало сужения" if inlet.get("dual_feed") else inlet.get("at")),
            ("Температура подачи", "T_охл,вх", "К", inlet.get("temperature_k")),
            ("Давление подачи", "p_охл,вх", "МПа",
             inlet_pressure_pa / 1e6 if inlet_pressure_pa is not None else None),
        )),
        ("Постоянные свойства охладителя", constant_properties),
        ("Излучение", (
            ("Степень черноты стенки", "ε_ст", "", radiation.get("wall_emissivity")),
            ("Эквивалентная длина луча", "l_э", "м", radiation.get("equivalent_path_m")),
            ("Ослабление пристеночным слоем", "φ", "", radiation.get("layer_transmission")),
            ("Координата конца перехода", "x", "м", radiation.get("head_transition_m")),
        )),
        ("Пределы", (
            ("Температура охладителя", "T_охл.доп", "К",
             limits.get("coolant_max_k") if limits.get("use_coolant_limit") else None),
            ("Температура горячей стенки", "T_ст.г.доп", "К", limits.get("wall_gas_max_k")),
            ("Температура холодной стенки", "T_ст.охл.доп", "К", limits.get("wall_coolant_max_k")),
            ("Потери от давления в камере", "Δp_доп", "%", limits.get("pressure_loss_max_percent")),
        )),
    )
    return (
        (group, label, symbol, unit, value)
        for group, parameters in groups for label, symbol, unit, value in parameters
        if value is not None
    )


def write_cooling_workbook(path, rows, chamber_pressure_pa, *, checks=(), boundaries=(), method_notes=(),
                           config=None, chamber=None, circuits=()):
    if "coolant_pressure_pa" not in rows[0]:
        raise ValueError("Для отчёта Excel нужен расчёт охладителя из блока cooling.flow.")
    book = Workbook()
    book.remove(book.active)
    paths = coolant_paths(rows)
    flow = paths[0]
    section_labels = ("Сечение", "x, м", "Зона")
    if config is not None and chamber is not None:
        inputs = _write_sheet(
            book, "Исходные данные", ("Раздел", "Параметр", "Обозначение", "Ед.", "Значение"),
            variant_inputs(config, chamber, flow[0]),
        )
        inputs.column_dimensions["A"].width = 28
        inputs.column_dimensions["B"].width = 37
        inputs.column_dimensions["E"].width = 25
    if method_notes:
        notes = _write_sheet(book, "Методика", ("Пункт", "Принятая модель и условия"), method_notes)
        notes.column_dimensions["A"].width = 28
        notes.column_dimensions["B"].width = 105
        for row in notes.iter_rows(min_row=2):
            row[1].alignment = Alignment(wrap_text=True, vertical="center")
            notes.row_dimensions[row[1].row].height = 42
    if "film_mixture_ratio" in rows[0]:
        _write_sheet(book, "Завеса по GRD", section_labels + ("O/F смеси", "T газа, К", "Доля восстановления",
                     "Расход в тракте, кг/с", "Конвективный поток, Вт/м²"),
                     ((row["i"], row["x_m"], row["cooling_section"], row["film_mixture_ratio"],
                       row["film_gas_T_K"], row["film_convective_factor"], row["coolant_mass_flow_kg_s"],
                       row["convective_heat_flux_W_m2"]) for row in rows))

    annular = "annular_gap_m" in rows[0]
    corrugated = "corrugation_wave_pitch_m" in rows[0]
    passage_columns = (
        ("Площадь прохода, м²", "coolant_flow_area_m2"),
        ("Гидравлический диаметр, м", "coolant_hydraulic_D_m"),
    )
    if annular:
        passage_columns = (
            ("Высота кольцевого зазора, м", "annular_gap_m"),
            ("Средний диаметр тракта, м", "coolant_mean_D_m"),
        ) + passage_columns
    else:
        width_label = "Эквив. ширина канала, м" if corrugated else "Ширина канала, м"
        passage_columns = (
            ("Число рёбер", "rib_count"), ("Шаг по окружности, м", "rib_pitch_m"),
            ("Шаг по нормали, м", "rib_pitch_m"),
        ) + passage_columns + ((width_label, "channel_width_m"),)
        if corrugated:
            passage_columns += (
                ("Шаг волны гофра, м", "corrugation_wave_pitch_m"),
                ("Ширина площадки гофра, м", "corrugation_flat_width_m"),
                ("Высота ребра гофра, м", "corrugation_rib_height_m"),
            )

    for title, columns in (
        ("5.2 Геометрия камеры", (
            ("D, м", "D_m"), ("D/Dкр", "D_over_D_throat"), ("F, м²", "F_m2"),
            ("F/Fкр", "F_over_F_throat"), ("Δx, м", "dx_to_next_m"),
            ("Δs, м", "ds_to_next_m"), ("ΔF стенки, м²", "wall_area_to_next_m2"),
        )),
        ("Газ по сечениям", (
            ("k", "gamma"), ("Мах", "Mach"), ("T газа, К", "T_K"), ("p газа, Па", "p_Pa"),
            ("ρ газа, кг/м³", "rho_kg_m3"), ("Скорость газа, м/с", "u_m_s"),
        )),
        ("5.3 Лучистый поток", (("q излучения, Вт/м²", "radiative_heat_flux_W_m2"),)),
        ("5.4 Геометрия тракта", passage_columns),
    ):
        if columns[0][1] in rows[0]:
            _write_sheet(book, title, section_labels + ("Точка контура",) + tuple(label for label, _ in columns),
                         ((row["i"], row["x_m"], row["cooling_section"], row["point"],
                           *(row[key] for _, key in columns)) for row in rows))

    transfer_columns = (
        ("T охладителя, К", "coolant_T_K"),
        ("Сходимость cp участка, %", "coolant_segment_cp_change_percent"),
        ("cp в сечении, Дж/(кг·К)", "coolant_cp_j_kg_k"),
        ("cp до следующего x, Дж/(кг·К)", "coolant_segment_cp_j_kg_k"),
        ("ρu, кг/(м²·с)", "coolant_mass_flux_kg_m2_s"),
        ("u, м/с", "coolant_speed_m_s"),
        ("ρ, кг/м³", "coolant_density_kg_m3"),
        ("μ, Па·с", "coolant_viscosity_pa_s"),
        ("λ, Вт/(м·К)", "coolant_conductivity_w_m_k"),
        ("K охладителя, СИ", "coolant_cooling_capacity"),
        ("α охладителя, Вт/(м²·К)", "coolant_alpha_W_m2_K"),
    )
    if not annular:
        transfer_columns += (("КПД ребра E", "coolant_rib_efficiency"),)
    effective_label = "α эффективное, Вт/(м²·К)" if annular else "α с рёбрами, Вт/(м²·К)"
    _write_sheet(
        book, "5.5 Теплоотдача", section_labels + tuple(name for name, _ in transfer_columns) +
        ("Эффективность оребрения η", effective_label),
        (
            (row["i"], row["x_m"], row["cooling_section"],
             *(row.get(key) for _, key in transfer_columns),
             row["coolant_effective_alpha_W_m2_K"] / row["coolant_alpha_W_m2_K"],
             row["coolant_effective_alpha_W_m2_K"])
            for row in rows
        ),
    )
    if "wall_gas_side_T_K" in rows[0]:
        _write_sheet(
            book, "5.6 Температуры",
            section_labels + ("S", "q конвекции, МВт/м²", "q излучения, МВт/м²",
                              "q суммарный, МВт/м²", "T охладителя, К",
                              "T стенки со стороны газа, К", "T стенки со стороны охладителя, К",
                              "T средняя стенки, К", "c_p газа у стенки, Дж/(кг·К)"),
            (
                (row["i"], row["x_m"], row["cooling_section"], row.get("convection_S"),
                 row["convective_heat_flux_W_m2"] / 1e6,
                 row["radiative_heat_flux_W_m2"] / 1e6 if "radiative_heat_flux_W_m2" in row else None,
                 row.get("total_heat_flux_W_m2", row["convective_heat_flux_W_m2"]) / 1e6, row["coolant_T_K"],
                 row["wall_gas_side_T_K"], row["wall_coolant_side_T_K"],
                 (row["wall_gas_side_T_K"] + row["wall_coolant_side_T_K"]) / 2,
                 row.get("near_wall_cp_at_wall_J_kg_K"))
                for row in rows
            ),
        )

    if circuits:
        _write_sheet(
            book, "Контуры охлаждения",
            ("Контур", "Расход, кг/с", "T входа, К", "T выхода, К", "p входа, МПа", "p выхода, МПа",
             "Потери на трение, МПа", "Потери от давления в камере, %", "Тепловая мощность, МВт"),
            (
                (circuit.name, circuit.mass_flow_kg_s,
                 circuit.thermal.inlet_temperature_k if circuit.thermal else None,
                 circuit.thermal.outlet_temperature_k if circuit.thermal else None,
                 circuit.inlet_pressure_pa / 1e6, circuit.outlet_pressure_pa / 1e6,
                 circuit.friction_loss_pa / 1e6, 100 * circuit.friction_loss_pa / chamber_pressure_pa,
                 circuit.thermal.heat_w / 1e6 if circuit.thermal else None)
                for circuit in circuits
            ),
        )

    hydraulic = _write_sheet(
        book, "5.7 Потери давления",
        ("Отрезок по потоку", "Сечение входа", "Сечение выхода", "Re отрезка",
         "Относительная шероховатость", "Предельный Re", "Коэффициент трения ξ",
         "Длина, м", "Потери на трение, кПа", "Давление на входе, МПа", "Давление на выходе, МПа")
        + (("Контур",) if circuits else ()),
        (
            (a["coolant_flow_order"], a["i"], b["i"], a["coolant_segment_Re"],
             a["coolant_segment_relative_roughness"], a["coolant_segment_Re_limit"],
             a["coolant_segment_friction_factor"], min((a, b), key=lambda row: row["i"])["ds_to_next_m"],
             a["coolant_friction_dp_to_next_pa"] / 1000, a["coolant_pressure_pa"] / 1e6,
             b["coolant_pressure_pa"] / 1e6) + ((a["coolant_circuit"],) if circuits else ())
            for path in paths for a, b in zip(path, path[1:])
        ),
    )
    if not circuits:
        total_loss = flow[0]["coolant_pressure_pa"] - flow[-1]["coolant_pressure_pa"]
        first = hydraulic.max_row + 2
        for offset, (label, value) in enumerate((
            ("Суммарные потери, МПа", total_loss / 1e6),
            ("Потери от давления в камере, %", 100 * total_loss / chamber_pressure_pa),
            ("Потери от давления подачи, %", 100 * total_loss / flow[0]["coolant_pressure_pa"]),
        )):
            row = first + offset
            hydraulic.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
            hydraulic.cell(row, 1, label).font = Font(bold=True)
            hydraulic.cell(row, 5, float(value)).number_format = "0.0000"
    if checks:
        control = _write_sheet(
            book, "Контроль",
            ("Показатель", "Ед.", "Расчётное значение", "Предел", "Расчётное сечение", "x, м",
             "Первое нарушение по потоку", "x нарушения, м", "Результат"),
            (
                (check.name, check.unit, check.maximum, check.limit,
                 check.maximum_section["i"], check.maximum_section["x_m"],
                 check.first_exceeded["i"] if check.first_exceeded is not None else None,
                 check.first_exceeded["x_m"] if check.first_exceeded is not None else None,
                 "В пределах" if check.first_exceeded is None else
                 "Предел достигнут" if check.maximum == check.limit else "Превышено")
                for check in checks
            ),
        )
        control.column_dimensions["A"].width = 45
        for cell, check in zip(list(control.columns)[-1][1:], checks):
            cell.fill = PatternFill(
                fill_type="solid", fgColor="FCE8E6" if check.first_exceeded is not None else "E3F3E9",
            )
    _write_profiles(book, rows, paths, boundaries)
    book.save(path)
