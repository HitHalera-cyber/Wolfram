"""Write the calculated cooling tables from §5.2 as an Excel workbook."""

from numbers import Integral, Real

from openpyxl import Workbook
from openpyxl.chart import Reference, ScatterChart, Series
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


def _write_sheet(book, title, headers, records):
    sheet = book.create_sheet(title)
    sheet.append(headers)
    for record in records:
        sheet.append([
            None if value == "" else
            int(value) if isinstance(value, Integral) else
            float(value) if isinstance(value, Real) else value
            for value in record
        ])
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
            elif isinstance(cell.value, float):
                cell.number_format = "0.0000" if abs(cell.value) >= 0.001 else "0.0000E+00"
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


def _write_profiles(book, rows, flow, boundaries):
    inlet_pressure = flow[0]["coolant_pressure_pa"]
    segments = {
        min(a["i"], b["i"]): (
            (a["x_m"] + b["x_m"]) / 2,
            a["coolant_friction_dp_to_next_pa"] / 1000,
        )
        for a, b in zip(flow, flow[1:])
    }
    sheet = _write_sheet(
        book, "Профили по тракту",
        ("Сечение", "x, м", "Зона", "T горячей стенки, К", "Накопленные потери, МПа",
         "x середины отрезка, м", "Потери на отрезке, кПа"),
        (
            (row["i"], row["x_m"], row["cooling_section"], row.get("wall_gas_side_T_K"),
             (inlet_pressure - row["coolant_pressure_pa"]) / 1e6,
             *segments.get(row["i"], (None, None)))
            for row in rows
        ),
    )
    throat = min(rows, key=lambda row: row["D_m"])
    markers = [("Горло", throat["x_m"])]
    markers.extend((f"Начало секции: {name}", x) for x, name in boundaries[1:])
    profiles = [
        ("Накопленные потери по ходу охладителя", "МПа", 2, 5, len(rows)),
        ("Потери на отрезках", "кПа", 6, 7, len(segments)),
    ]
    if "wall_gas_side_T_K" in rows[0]:
        profiles.insert(0, ("Температура горячей стенки", "К", 2, 4, len(rows)))

    marker_row = len(rows) + 4
    for index, (title, units, x_column, y_column, count) in enumerate(profiles):
        if not count:
            continue
        chart = ScatterChart()
        chart.title = title
        chart.x_axis.title = "x, м"
        chart.y_axis.title = units
        chart.width, chart.height = 24, 11
        x_values = Reference(sheet, min_col=x_column, min_row=2, max_row=count + 1)
        y_values = Reference(sheet, min_col=y_column, min_row=2, max_row=count + 1)
        series = Series(y_values, x_values, title=title)
        if x_column == 6:
            series.marker.symbol = "circle"
            series.marker.size = 3
            series.graphicalProperties.line.noFill = True
        else:
            series.graphicalProperties.line.solidFill = "22649A"
        chart.series.append(series)

        values = [sheet.cell(row, y_column).value for row in range(2, count + 2)]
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
        sheet.add_chart(chart, f"I{2 + 23 * index}")


def write_cooling_workbook(path, rows, chamber_pressure_pa, *, checks=(), boundaries=()):
    if "coolant_pressure_pa" not in rows[0]:
        raise ValueError("Для отчёта Excel нужен расчёт охладителя из блока cooling.flow.")
    book = Workbook()
    book.remove(book.active)
    flow = sorted(rows, key=lambda row: row["coolant_flow_order"])
    section_labels = ("Сечение", "x, м", "Зона")
    transfer_columns = (
        ("T охладителя, К", "coolant_T_K"),
        ("Сходимость cp участка, %", "coolant_segment_cp_change_percent"),
        ("cp в сечении, Дж/(кг·К)", "coolant_cp_j_kg_k"),
        ("cp до следующего x, Дж/(кг·К)", "coolant_segment_cp_j_kg_k"),
        ("ρu, кг/(м²·с)", "coolant_mass_flux_kg_m2_s"),
        ("u, м/с", "coolant_speed_m_s"),
        ("K охладителя, СИ", "coolant_cooling_capacity"),
        ("α охладителя, Вт/(м²·К)", "coolant_alpha_W_m2_K"),
        ("КПД ребра E", "coolant_rib_efficiency"),
    )
    _write_sheet(
        book, "5.5 Теплоотдача", section_labels + tuple(name for name, _ in transfer_columns) +
        ("Эффективность оребрения η", "α с рёбрами, Вт/(м²·К)"),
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
                              "T средняя стенки, К"),
            (
                (row["i"], row["x_m"], row["cooling_section"], row.get("convection_S"),
                 row["convective_heat_flux_W_m2"] / 1e6,
                 row["radiative_heat_flux_W_m2"] / 1e6 if "radiative_heat_flux_W_m2" in row else None,
                 row.get("total_heat_flux_W_m2", row["convective_heat_flux_W_m2"]) / 1e6, row["coolant_T_K"],
                 row["wall_gas_side_T_K"], row["wall_coolant_side_T_K"],
                 (row["wall_gas_side_T_K"] + row["wall_coolant_side_T_K"]) / 2)
                for row in rows
            ),
        )

    hydraulic = _write_sheet(
        book, "5.7 Потери давления",
        ("Отрезок по потоку", "Сечение входа", "Сечение выхода", "Re отрезка",
         "Относительная шероховатость", "Предельный Re", "Коэффициент трения ξ",
         "Длина, м", "Потери на трение, кПа", "Давление на входе, МПа", "Давление на выходе, МПа"),
        (
            (a["coolant_flow_order"], a["i"], b["i"], a["coolant_segment_Re"],
             a["coolant_segment_relative_roughness"], a["coolant_segment_Re_limit"],
             a["coolant_segment_friction_factor"], min((a, b), key=lambda row: row["i"])["ds_to_next_m"],
             a["coolant_friction_dp_to_next_pa"] / 1000, a["coolant_pressure_pa"] / 1e6,
             b["coolant_pressure_pa"] / 1e6)
            for a, b in zip(flow, flow[1:])
        ),
    )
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
             "Первое превышение по потоку", "x превышения, м", "Результат"),
            (
                (check.name, check.unit, check.maximum, check.limit,
                 check.maximum_section["i"], check.maximum_section["x_m"],
                 check.first_exceeded["i"] if check.first_exceeded is not None else None,
                 check.first_exceeded["x_m"] if check.first_exceeded is not None else None,
                 "Превышено" if check.first_exceeded is not None else "В пределах")
                for check in checks
            ),
        )
        control.column_dimensions["A"].width = 45
        for cell, check in zip(list(control.columns)[-1][1:], checks):
            cell.fill = PatternFill(
                fill_type="solid", fgColor="FCE8E6" if check.first_exceeded is not None else "E3F3E9",
            )
    _write_profiles(book, rows, flow, boundaries)
    book.save(path)
