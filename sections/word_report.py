"""Populate the original Word report in place, retaining its layout and tables."""

from copy import deepcopy
from io import BytesIO
from numbers import Real
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.shared import Cm, Pt
from docx.text.paragraph import Paragraph
from lxml import etree
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter, MaxNLocator
import numpy as np
from PIL import Image
from scipy.interpolate import PchipInterpolator

from .config import DEFAULT_NEAR_WALL_PROFILE, NEAR_WALL_PROFILES
from .cooling import coolant_paths
from .mesh_plot import build_mesh_figure
from .passage_plot import build_passage_figure
from .word_calculation import MATH, _math, _math_run, replace_calculation_text
from .word_contents import (DOCUMENT_XML, HEADING_LEVELS, STYLES_XML, W,
                            format_contents_styles, rebuild_contents)
from .word_pagination import paginate_word_report


TEMPLATE = Path(__file__).with_name("word_template.docx")
SECTION_COUNT = 20
SLOT = re.compile(r"\{\{([a-z_0-9]+)\}\}")
PASSAGE_NAMES = {
    "rectangular": "прямоугольные рёбра",
    "corrugated": "гофрированная проставка",
    "annular": "гладкий кольцевой тракт",
}
HEAT = (
    ("radiative_heat_flux_W_m2", "qл", "#5b9bd5"),
    ("convective_heat_flux_W_m2", "q", "#ed7d31"),
    ("total_heat_flux_W_m2", "qΣ", "#a5a5a5"),
)
TEMPERATURE = (
    ("coolant_T_K", "T(охл)", "#5b9bd5"),
    ("wall_gas_side_T_K", "T(ст, г)", "#ed7d31"),
    ("wall_coolant_side_T_K", "T(ст, охл)", "#a5a5a5"),
)


def _value(value):
    if value in ("", None):
        return "—"
    if isinstance(value, float):
        return f"{value:.5g}".replace(".", ",")
    return str(value)


def _scale(value, factor):
    return value * factor if value not in ("", None) else None


def _table_value(value, decimals):
    """Fixed decimal places for physical quantities, without scientific notation."""
    if decimals is not None and isinstance(value, Real) and not isinstance(value, bool):
        return f"{value:.{decimals}f}".replace(".", ",")
    return _value(value)


def _fill_table(table, first, records, value_columns=None, *, decimals=None):
    rows = table.findall(W + "tr")[first:]
    for row, record in zip(rows, records, strict=False):
        cells = row.findall(W + "tc")
        columns = range(len(cells)) if value_columns is None else value_columns
        for column, value in zip(columns, record, strict=True):
            paragraph = cells[column].find(W + "p")
            texts = list(paragraph.iter(W + "t"))
            if not texts:
                texts = [etree.SubElement(etree.SubElement(paragraph, W + "r"), W + "t")]
            places = decimals.get(column) if isinstance(decimals, dict) else decimals
            texts[0].text = _table_value(value, places)
            for text in texts[1:]:
                text.text = ""
    for row in rows[len(records):]:
        table.remove(row)


def _table_cell(table, row, column):
    return table.findall(W + "tr")[row].findall(W + "tc")[column]


def _set_cell_text(cell, text, *, first_only=False):
    """Keep the original run formatting (including superscript unit exponents)."""
    texts = list(cell.iter(W + "t"))
    texts[0].text = text
    if not first_only:
        for node in texts[1:]:
            node.text = ""


def _set_cell_math(cell, equation):
    # Replace the template's MathType OLE object with an editable Word equation.
    paragraph = cell.find(W + "p")
    for child in list(paragraph):
        if child.tag != W + "pPr":
            paragraph.remove(child)
    paragraph.append(equation)


def _set_report_table_headers(tables):
    _set_cell_text(_table_cell(tables[0], 4, 1), "Тяга двигателя")
    _set_cell_math(_table_cell(tables[0], 4, 2), _math("P"))
    _set_cell_text(_table_cell(tables[0], 21, 3), "мкН", first_only=True)
    for table_index, columns in ((1, (1, 2, 6, 7)), (3, (6,)), (4, (1,)),
                                 (6, (1,)), (7, (1,)), (8, (5,))):
        for column in columns:
            _set_cell_text(_table_cell(tables[table_index], 1, column), "мм")
    for table_index, columns in ((4, (6, 7, 8)), (7, (3, 4))):
        for column in columns:
            _set_cell_text(_table_cell(tables[table_index], 1, column), "МВт", first_only=True)
    _set_cell_text(_table_cell(tables[8], 1, 6), "кПа")

    # Keep every coolant characteristic in a single table. Use native Word
    # equations for the coolant subscripts and the scaled heat-capacity change.
    coolant = tables[5]
    for column, equation in (
        (1, "T_{охл}"), (2, "Δc_{p} · 10^{−3}"), (3, "c_{p,охл}"),
        (4, "λ_{охл}"), (5, "μ_{охл}"), (6, "K_{охл}"),
        (7, "u_{охл}"), (8, "α_{охл}"), (9, "E"), (10, "η_{p}"),
    ):
        _set_cell_math(_table_cell(coolant, 0, column), _math(equation))
    # Preserve the units used by the former split table, including the
    # existing MathType unit for K (column 6).
    for column, unit in ((0, "—"), (1, "К"), (2, "%"), (3, "Дж/(кг·К)"),
                         (4, "Вт/(м·К)"), (5, "мкПа·с"), (7, "м/с"),
                         (8, "кВт/(м²·К)"), (9, "—"), (10, "—")):
        paragraph = _table_cell(coolant, 1, column).find(W + "p")
        for child in list(paragraph):
            if child.tag != W + "pPr":
                paragraph.remove(child)
        Paragraph(paragraph, None).add_run(unit)

    # The multiplier in each heading restores the original dimensionless
    # quantity from the displayed value (e.g. 2,100 × 10⁵ = 210000).
    hydraulic = tables[8]
    _set_cell_math(_table_cell(hydraulic, 0, 1), _math("Re · 10^{5}"))
    roughness = _math(" · 10^{−3}")
    overbar = OxmlElement("m:bar")
    properties = OxmlElement("m:barPr")
    position = OxmlElement("m:pos")
    position.set(MATH + "val", "top")
    properties.append(position)
    overbar.append(properties)
    base = OxmlElement("m:e")
    base.append(_math_run("Δ"))
    overbar.append(base)
    roughness.insert(0, overbar)
    _set_cell_math(_table_cell(hydraulic, 0, 2), roughness)
    _set_cell_math(_table_cell(hydraulic, 0, 3), _math("Re_{гр} · 10^{5}"))
    _set_cell_math(_table_cell(hydraulic, 0, 4), _math("ζ · 10^{−3}"))


def _selected_sections(result, throat, paths):
    rows = result.rows
    chosen = {rows[0]["i"], throat["i"], rows[-1]["i"]}
    chosen.update(row["i"] for path in paths for row in (path[0], path[-1]))
    chosen.update(check.maximum_section["i"] for check in result.checks)
    if result.critical_check is not None:
        chosen.add(result.critical_check.maximum_section["i"])
    for key in ("total_heat_flux_W_m2", "convective_heat_flux_W_m2"):
        if key in rows[0]:
            chosen.add(max(rows, key=lambda row: row[key])["i"])
            break
    for x, _ in result.boundaries:
        chosen.add(min(rows, key=lambda row: abs(row["x_m"] - x))["i"])
    by_id = {row["i"]: row["x_m"] for row in rows}
    while len(chosen) < min(SECTION_COUNT, len(rows)):
        chosen.add(max(
            (index for index in by_id if index not in chosen),
            key=lambda index: min(abs(by_id[index] - by_id[other]) for other in chosen),
        ))
    return [row for row in rows if row["i"] in chosen]


def _fill_section_tables(tables, result, config, selected, throat, paths):
    _fill_table(tables[1], 2, [
        (r["i"], _scale(r["x_m"], 1000), _scale(r["D_m"], 1000),
         r["D_over_D_throat"], r["F_m2"], r["F_over_F_throat"],
         _scale(r["dx_to_next_m"], 1000), _scale(r["ds_to_next_m"], 1000), r["wall_area_to_next_m2"],
         r["i"] if r["ds_to_next_m"] not in ("", None) else None)
        for r in selected
    ], decimals={1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3, 7: 3, 8: 5})
    _fill_table(tables[3], 2, [
        (r["i"], r.get("rib_count"), _scale(r.get("rib_pitch_m"), 1000),
         _scale(r.get("rib_pitch_m"), 1000), r.get("coolant_flow_area_m2"),
         _scale(r.get("coolant_hydraulic_D_m"), 1000), _scale(r.get("coolant_mean_D_m"), 1000),
         r["rib_count"] // throat["rib_count"] if "rib_count" in r else None)
        for r in selected
    ], decimals={2: 3, 3: 3, 4: 5, 5: 3, 6: 3})
    # The report defines beta = lambda * sqrt((k - 1) / (k + 1)).
    gamma = result.chamber.gamma
    lambda_scale = ((gamma + 1) / (gamma - 1))**0.5
    layer = config.get("cooling", {}).get("near_wall_layer", {})
    uses_core_reference = layer.get("profile", DEFAULT_NEAR_WALL_PROFILE) == DEFAULT_NEAR_WALL_PROFILE
    core_temperature = result.chamber.temperature_k
    _fill_table(tables[4], 2, [
        (r["i"], _scale(r["x_m"], 1000), r["beta"] * lambda_scale, r["beta"], r.get("convection_S"),
         _scale(r.get("wall_gas_side_T_K"), 1 / (
             core_temperature if uses_core_reference else r.get("near_wall_layer_T_K", core_temperature))),
         _scale(r.get("convective_heat_flux_W_m2"), 1e-6),
         _scale(r.get("radiative_heat_flux_W_m2"), 1e-6),
         _scale(r.get("total_heat_flux_W_m2", r.get("convective_heat_flux_W_m2")), 1e-6))
        for r in selected
    ], decimals={column: 3 for column in range(1, 9)})
    _fill_table(tables[5], 2, [
        (r["i"], r.get("coolant_T_K"), _scale(r.get("coolant_segment_cp_change_percent"), 1000),
         r.get("coolant_cp_j_kg_k"), r.get("coolant_conductivity_w_m_k"),
         _scale(r.get("coolant_viscosity_pa_s"), 1e6), r.get("coolant_cooling_capacity"),
         r.get("coolant_speed_m_s"), _scale(r.get("coolant_alpha_W_m2_K"), 1e-3),
         r.get("coolant_rib_efficiency"),
         r["coolant_effective_alpha_W_m2_K"] / r["coolant_alpha_W_m2_K"] if result.coolant else None)
        for r in selected
    ], decimals={column: 3 for column in range(1, 11)})
    temperatures = tables[6]
    layer_temperature = config.get("cooling", {}).get("near_wall_layer", {}).get("temperature_k")
    grid = temperatures.find(W + "tblGrid")
    grid.append(deepcopy(grid[-1]))
    for row_index, row in enumerate(temperatures.findall(W + "tr")):
        cell = deepcopy(row.findall(W + "tc")[1])
        for item in cell.iter():
            for attr in tuple(item.attrib):
                if etree.QName(attr).localname in {"paraId", "textId"}:
                    del item.attrib[attr]
        paragraph = cell.find(W + "p")
        for child in list(paragraph):
            if child.tag != W + "pPr":
                paragraph.remove(child)
        node = etree.SubElement(etree.SubElement(paragraph, W + "r"), W + "t")
        node.text = ("Температура газа", "К")[row_index] if row_index < 2 else ""
        row.append(cell)
    _fill_table(temperatures, 2, [
        (r["i"], _scale(r["x_m"], 1000), r.get("wall_gas_side_T_K"),
         None if r.get("film_ramp_reference_section") is not None
         else r.get("film_gas_T_K") or r.get("near_wall_layer_T_K", layer_temperature))
        for r in selected
    ], decimals={column: 3 for column in range(1, 4)})
    _fill_table(tables[7], 2, [
        (r["i"], _scale(r["x_m"], 1000), r.get("convection_S"),
         _scale(r.get("convective_heat_flux_W_m2"), 1e-6),
         _scale(r.get("total_heat_flux_W_m2", r.get("convective_heat_flux_W_m2")), 1e-6), r.get("coolant_T_K"),
         r.get("wall_gas_side_T_K"), r.get("wall_coolant_side_T_K"))
        for r in selected
    ], decimals={column: 3 for column in range(1, 8)})

    selected_ids = {r["i"] for r in selected}
    segments = {}
    keep = set()
    for path in paths:
        for before, after in zip(path, path[1:]):
            axial_first = min(before, after, key=lambda r: r["i"])
            index = axial_first["i"]
            segments[index] = (before, axial_first["ds_to_next_m"])
            if index in selected_ids:
                keep.add(index)
        peak = max(path[:-1], key=lambda r: r["coolant_friction_dp_to_next_pa"], default=None)
        if peak is not None:
            following = path[peak["coolant_flow_order"]]
            keep.add(min(peak["i"], following["i"]))
    while len(keep) < min(SECTION_COUNT, len(segments)):
        keep.add(max(
            segments.keys() - keep,
            key=lambda index: min(abs(index - other) for other in keep),
        ))
    _fill_table(tables[8], 2, [
        (index, r["coolant_segment_Re"] / 1e5, r["coolant_segment_relative_roughness"] * 1000,
         r["coolant_segment_Re_limit"] / 1e5, r["coolant_segment_friction_factor"] * 1000,
         _scale(length, 1000), r["coolant_friction_dp_to_next_pa"] / 1000)
        for index in sorted(keep)
        for r, length in (segments[index],)
    ], decimals={column: 3 for column in range(1, 7)})


def _fill_inputs(tables, result, config, throat):
    operating = config["operating"]
    cooling = config.get("cooling", {})
    layer = cooling.get("near_wall_layer", {})
    limits = cooling.get("limits", {})
    chamber = result.chamber
    inlet_pressure = result.inlet["pressure_pa"] if result.coolant and not result.cooling_circuits else None
    wall_cp = _scale(layer.get("cp_at_wall_j_kg_k"), 1e-3)
    if layer.get("equilibrium_wall_cp"):
        values = [r["near_wall_cp_at_wall_J_kg_K"] / 1000 for r in result.rows
                  if r["zone"] == "цилиндрическая часть" and r.get("near_wall_cp_at_wall_J_kg_K") is not None]
        wall_cp = f"{_table_value(min(values), 3)}–{_table_value(max(values), 3)}" if values else None
    values = (
        operating.get("engine_type"), operating["oxidizer"], operating["fuel"],
        operating["vacuum_thrust_n"] / 1000, chamber.pressure_pa / 1e6,
        operating["exit_pressure_pa"] / 1e6, chamber.stoichiometric_ratio,
        chamber.excess_oxidizer, chamber.mixture_ratio, chamber.mass_flow_kg_s,
        chamber.mass_flow_kg_s / (1 + chamber.mixture_ratio),
        result.coolant.mass_flow_kg_s if result.coolant else None, chamber.temperature_k, chamber.gamma,
        layer.get("excess_oxidizer"), layer.get("mixture_ratio"), layer.get("temperature_k"),
        _scale(layer.get("cp_gas_j_kg_k"), 1e-3), wall_cp,
        _scale(layer.get("gas_constant_j_kg_k"), 1e-3), _scale(layer.get("viscosity_pa_s"), 1e6),
        None, result.coolant_temperature_limit_k, limits.get("wall_gas_max_k"),
        limits.get("wall_coolant_max_k"),
        _scale(limits.get("pressure_loss_max_percent"), chamber.pressure_pa / inlet_pressure)
        if inlet_pressure is not None else None,
    )
    _fill_table(tables[0], 1, [(v,) for v in values], (4,), decimals=3)
    input_rows = tables[0].findall(W + "tr")
    previous = input_rows[21]
    extra_inputs = [
        ("Число Прандтля пристеночного газа", "Pr", layer.get("prandtl")),
        ("Коэффициент неизобаричности", "ε", layer.get("nonisobaric_factor")),
    ]
    if "profile" in layer:
        extra_inputs.append(("Модель пристенка", "—", NEAR_WALL_PROFILES[layer["profile"]]))
    if result.film is not None:
        film = result.film
        method = "§4.3 GRD" if film.stability is not None else "упрощённая модель"
        extra_inputs.extend((
            ("Жидкая завеса", "—", method),
            ("Сечение ввода завесы", "№", film.injection_section),
            ("Координата ввода завесы, м", "x", film.injection_x_m),
            ("Расход на завесу, кг/с", "ṁ", film.mass_flow_kg_s),
            ("Расход в тракте после отбора, кг/с", "ṁ", film.remaining_flow_kg_s),
            ("Длина жидкой плёнки, м", "l", film.liquid_length_m),
        ))
    for label, symbol, value in extra_inputs:
        row = deepcopy(input_rows[1])
        for item in row.iter():
            for attribute in tuple(item.attrib):
                if etree.QName(attribute).localname in {"paraId", "textId"}:
                    del item.attrib[attribute]
        for cell, content in zip(row.findall(W + "tc"), ("", label, symbol, "—", _table_value(value, 3)), strict=True):
            texts = list(cell.iter(W + "t"))
            texts[0].text = content
            for node in texts[1:]:
                node.text = ""
        previous.addnext(row)
        previous = row
    for index, row in enumerate(tables[0].findall(W + "tr")[1:], 1):
        next(row.find(W + "tc").iter(W + "t")).text = str(index)
    ribbed = "rib_count" in throat
    passage_values = (
        PASSAGE_NAMES.get(result.passage_type), cooling.get("channel_height_mm"), cooling.get("wall_mm"),
        cooling.get("rib_thickness_mm") if ribbed else None, cooling.get("outer_wall_mm"), 0 if ribbed else None,
    )
    _fill_table(tables[2], 1, [(v,) for v in passage_values], (1,))


def _fill_paragraphs(body, result, config, throat):
    operating = config["operating"]
    cooling = config.get("cooling", {})
    layer = cooling.get("near_wall_layer", {})
    radiation = config.get("radiation", {})
    wall_checks = [check for check in result.checks if check.unit == "К" and "стенки" in check.name]
    pressure_check = next((check for check in result.checks if check.unit == "%"), None)
    if result.cooling_circuits:
        worst_circuit = max(result.cooling_circuits, key=lambda item: item.friction_loss_pa / item.inlet_pressure_pa)
        drop_mpa = worst_circuit.friction_loss_pa / 1e6
        drop_pct = _value(100 * worst_circuit.friction_loss_pa / worst_circuit.inlet_pressure_pa) + "%"
    elif result.coolant:
        drop_mpa = result.coolant.friction_loss_pa / 1e6
        drop_pct = _value(100 * result.coolant.friction_loss_pa / result.inlet["pressure_pa"]) + "%"
    else:
        drop_mpa = drop_pct = None
    conductivity = cooling.get("thermal", {}).get("wall_conductivity_w_m_k")
    if result.coolant_temperature_limit_k is not None:
        coolant_temperature = f"Допустимая температура охладителя назначается {_value(result.coolant_temperature_limit_k)} К."
    else:
        outlet = result.thermal.outlet_temperature_k if result.thermal else None
        coolant_temperature = f"Расчётная температура охладителя на выходе составляет {_value(outlet)} К."
    values = {
        "value_note": "",
        "first_approximation": "",
        "coolant_temperature": coolant_temperature,
        "cold_wall_limit": "Допустимая температура огневой стенки со стороны охладителя составляет "
                           f"{_value(cooling.get('limits', {}).get('wall_coolant_max_k'))} К.",
        "passage": PASSAGE_NAMES.get(result.passage_type),
        "wall_choice": f"равной {_value(cooling.get('wall_mm'))} мм",
        "outer_wall_choice": f"равной {_value(cooling.get('outer_wall_mm'))} мм",
        "rib_choice": f"назначаем её {_value(cooling.get('rib_thickness_mm') if 'rib_count' in throat else None)} мм",
        "height_choice": f"назначаем её равной {_value(cooling.get('channel_height_mm'))} мм",
        "angle_choice": "назначаем 0 градусов" if "rib_count" in throat else "не задаём",
        "min_pitch": cooling.get("throat_min_pitch_mm") if "rib_count" in throat else None,
        "rib_count": throat.get("rib_count"),
        "throat_pitch": f"равным {_value(_scale(throat.get('rib_pitch_m'), 1000))}",
        "max_pitch_mm": f"{_value(cooling.get('max_pitch_mm') if 'rib_count' in throat else None)} мм",
        "nonisobaric": f"равной {_value(layer.get('nonisobaric_factor'))}",
        "prandtl": layer.get("prandtl"),
        "radiation_co2": None,
        "radiation_h2o": None,
        "radiation_beta": result.rows[0].get("radiation_h2o_beta"),
        "wall_emissivity": radiation.get("wall_emissivity"),
        "layer_transmission": radiation.get("layer_transmission"),
        "wall_conductivity": f"{_value(conductivity)} Вт/м*К",
        "roughness": cooling.get("flow", {}).get("roughness_mm"),
        "shape_factor": None,
        "pressure_drop_mpa": drop_mpa,
        "pressure_drop_pct": drop_pct,
        "thrust": operating["vacuum_thrust_n"] / 1000,
        "chamber_pressure": result.chamber.pressure_pa / 1e6,
        "chamber_temperature": result.chamber.temperature_k,
        "layer_temperature": layer.get("temperature_k"),
        "wall_status": (
            "недостаточна по заданным ограничениям"
            if any(check.first_exceeded is not None for check in wall_checks)
            else "удовлетворительна" if wall_checks else "не оценивалась по заданным ограничениям"
        ),
        "pressure_status": (
            "превышает заданный предел потерь" if pressure_check.first_exceeded is not None
            else "допустимо по заданному пределу потерь"
        ) if pressure_check else "не сравнивалось с заданным пределом потерь",
    }
    for node in body.iter(W + "t"):
        if node.text and "{{" in node.text:
            node.text = SLOT.sub(lambda match: _value(values[match[1]]), node.text)
    if pressure_check is not None:
        texts = list(body[356].iter(W + "t"))
        verdict = "Предел превышен." if pressure_check.first_exceeded else "Предел соблюдён."
        texts[0].text = (
            f"Максимальные потери давления составили {_value(pressure_check.maximum)}% "
            f"от давления в камере сгорания. Заданный предел — {_value(pressure_check.limit)}%. {verdict}"
        )
        for node in texts[1:]:
            node.text = ""
    for position, title in (
        (300, "Температура пристеночного газа и огневой стенки"),
        (310, "Итоговый расчёт температуры огневой стенки"),
    ):
        texts = body[position].iter(W + "t")
        next(texts).text = title
        for text in texts:
            text.text = ""
    next(n for n in body[306].iter(W + "t") if n.text and n.text.startswith(" – ")).text = (
        " — Температура огневой стенки и пристеночного газа"
    )


def _format_body(body):
    figure_number = 0
    for element in list(body.findall(W + "p")):
        paragraph = Paragraph(element, None)
        texts = list(element.iter(W + "t"))
        text = "".join(node.text or "" for node in texts).strip()
        properties = element.find(W + "pPr")
        style = properties.find(W + "pStyle").get(W + "val") if (
            properties is not None and properties.find(W + "pStyle") is not None
        ) else None
        is_caption = style == "a5" and text.startswith("Рисунок ")
        is_figure = element.find(".//" + W + "drawing") is not None
        if element.find(MATH + "oMath") is not None:
            continue
        is_equation = element.find(".//" + W + "object") is not None
        if not (text or is_figure or is_equation or style) and all(
            child.tag == W + "pPr" or (
                child.tag == W + "r" and all(item.tag == W + "rPr" for item in child)
            ) for child in element
        ) and (properties is None or all(child.tag in {W + "rPr", W + "spacing"} for child in properties)):
            body.remove(element)
            continue
        layout = paragraph.paragraph_format
        layout.line_spacing = 1.5
        layout.space_before = Pt(0)
        layout.space_after = Pt(0)
        if style == "a" and text in {"Введение", "Выводы"}:
            layout.page_break_before = True
        if is_figure or is_caption:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            layout.left_indent = layout.right_indent = layout.first_line_indent = Pt(0)
            layout.keep_with_next = is_figure
            if is_caption:
                figure_number += 1
                field = element.find(W + "fldSimple")
                field.find(".//" + W + "t").text = str(figure_number)
                for node in texts:
                    if node.text and node.text.startswith(" – "):
                        node.text = node.text.replace(" – ", " — ", 1)
        elif text and style is None and not is_equation:
            if paragraph.alignment is None:
                paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            if layout.first_line_indent is None:
                layout.first_line_indent = Cm(1.25)
        elif style in {"a", "1", "2", "a5"}:
            layout.keep_with_next = True


def _set_font_size(paragraph, size):
    # Set both the paragraph default and every run, including newly inserted
    # values, so the template or a table style cannot override their size.
    ppr = paragraph.get_or_add_pPr()
    properties = ppr.find(W + "rPr")
    if properties is None:
        properties = OxmlElement("w:rPr")
        ppr.insert_element_before(properties, "w:sectPr", "w:pPrChange")
    run_properties = [properties, *(run.get_or_add_rPr() for run in paragraph.iter(W + "r"))]
    for run in paragraph.iter(MATH + "r"):
        # Word equations carry their own text-run properties.
        math_properties = run.find(W + "rPr")
        if math_properties is None:
            math_properties = OxmlElement("w:rPr")
            run.insert(1 if run.find(MATH + "rPr") is not None else 0, math_properties)
        run_properties.append(math_properties)
    for properties in run_properties:
        for tag in ("sz", "szCs"):
            element = properties.find(W + tag)
            if element is None:
                element = OxmlElement("w:" + tag)
                successors = ("w:highlight", "w:u", "w:effect", "w:bdr", "w:shd",
                              "w:fitText", "w:vertAlign", "w:rtl", "w:cs", "w:em",
                              "w:lang", "w:eastAsianLayout", "w:specVanish", "w:oMath", "w:rPrChange")
                if tag == "sz":
                    successors = ("w:szCs", *successors)
                properties.insert_element_before(element, *successors)
            element.set(W + "val", str(size * 2))


def _format_table_rows(tables):
    for table, header_count in zip(tables, (1, 2, 1, 2, 2, 2, 2, 2, 2), strict=True):
        for index, row in enumerate(table.tr_lst):
            properties = row.get_or_add_trPr()
            properties.insert_element_before(OxmlElement("w:cantSplit"), "w:trHeight", "w:tblHeader", "w:trPrChange")
            if index < header_count:
                properties.insert_element_before(OxmlElement("w:tblHeader"), "w:trPrChange")
            for paragraph in row.iter(W + "p"):
                _set_font_size(paragraph, 12)
                if index < header_count:
                    # Keep captions and both header rows with the first data row.
                    Paragraph(paragraph, None).paragraph_format.keep_with_next = True


def _paragraph_text(paragraph):
    return "".join(node.text or "" for node in paragraph.iter(W + "t")).strip()


def _is_empty_line(element):
    if element is None or element.tag != W + "p":
        return False
    properties = element.find(W + "pPr")
    # Never discard page/section breaks, numbered paragraphs or field runs.
    if properties is not None and any(properties.find(W + tag) is not None
                                      for tag in ("sectPr", "pageBreakBefore", "numPr", "pStyle")):
        return False
    return all(
        child.tag == W + "pPr" or (
            child.tag == W + "r" and all(
                item.tag == W + "rPr" or (item.tag == W + "t" and not (item.text or "").strip())
                for item in child
            )
        )
        for child in element
    )


def _empty_line(anchor, *, before):
    """Replace adjacent empty paragraphs with one real, ordinary blank line."""
    adjacent = anchor.getprevious if before else anchor.getnext
    while _is_empty_line(adjacent()):
        anchor.getparent().remove(adjacent())
    blank = OxmlElement("w:p")
    if before:
        anchor.addprevious(blank)
    else:
        anchor.addnext(blank)
    layout = Paragraph(blank, None).paragraph_format
    layout.line_spacing = 1.5
    layout.space_before = layout.space_after = Pt(0)
    layout.left_indent = layout.right_indent = layout.first_line_indent = Pt(0)
    layout.keep_with_next = before


def _remove_empty_between(anchor, *, before):
    adjacent = anchor.getprevious if before else anchor.getnext
    neighbor = adjacent()
    while _is_empty_line(neighbor):
        anchor.getparent().remove(neighbor)
        neighbor = adjacent()
    return neighbor


def _format_block_spacing(body):
    """Separate headings and complete captioned objects, not their components."""
    for element in list(body):
        if element.tag == W + "tbl":
            previous = element.getprevious()
            while _is_empty_line(previous):
                previous = previous.getprevious()
            if previous is not None and previous.tag == W + "p" and _paragraph_text(previous).startswith("Таблица "):
                caption = _remove_empty_between(element, before=True)
                caption_paragraph = Paragraph(caption, None)
                caption_paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
                layout = caption_paragraph.paragraph_format
                layout.left_indent = layout.right_indent = layout.first_line_indent = Pt(0)
                layout.keep_with_next = True
            else:
                caption = element
            _empty_line(caption, before=True)
            _empty_line(element, before=False)
        elif element.tag == W + "p" and element.find(".//" + W + "drawing") is not None:
            following = element.getnext()
            while _is_empty_line(following):
                following = following.getnext()
            if following is not None and following.tag == W + "p" and _paragraph_text(following).startswith("Рисунок "):
                caption = _remove_empty_between(element, before=False)
                Paragraph(element, None).paragraph_format.keep_with_next = True
            else:
                caption = element
            _empty_line(element, before=True)
            _empty_line(caption, before=False)

    for paragraph in body.findall(W + "p"):
        style = paragraph.find(f"{W}pPr/{W}pStyle")
        if style is None or style.get(W + "val") not in HEADING_LEVELS or paragraph.getprevious() is None:
            continue
        previous = _remove_empty_between(paragraph, before=True)
        layout = Paragraph(paragraph, None).paragraph_format
        # A standalone hard page break belongs to the heading itself, not to
        # an empty paragraph on the next page.
        if (previous is not None and previous.tag == W + "p"
                and not _paragraph_text(previous)
                and previous.find(".//" + W + "br") is not None
                and all(br.get(W + "type") == "page" for br in previous.iter(W + "br"))
                and all(child.tag == W + "pPr" or (
                    child.tag == W + "r" and all(node.tag in {W + "rPr", W + "br",
                                                            W + "lastRenderedPageBreak"} for node in child)
                ) for child in previous)):
            body.remove(previous)
            _remove_empty_between(paragraph, before=True)
            layout.page_break_before = True
        # Paragraph spacing gives one visual blank line within a page, but
        # Word suppresses space-before at a natural page start. Explicit page
        # breaks need no spacing either.
        layout.space_before = Pt(0 if layout.page_break_before else 21)


def _autofit_table_to_window(table):
    """Word's AutoFit to Window: a preferred width of 100%, auto layout."""
    properties = table.tblPr
    preferred = properties.find(W + "tblW")
    if preferred is None:
        preferred = OxmlElement("w:tblW")
        properties.insert_element_before(preferred, "w:jc", "w:tblLayout", "w:tblLook")
    preferred.set(W + "type", "pct")
    preferred.set(W + "w", "5000")
    properties.get_or_add_tblLayout().type = "autofit"


def _fit_coolant_table(body, table):
    """Fit the single eleven-column table inside the portrait text area."""
    section = body.find(W + "sectPr")
    margin = section.find(W + "pgMar")
    width = int(section.find(W + "pgSz").get(W + "w"))
    available = width - int(margin.get(W + "left")) - int(margin.get(W + "right"))
    columns = table.findall(f"{W}tblGrid/{W}gridCol")
    rows = table.findall(W + "tr")

    # The minimum widths allow for the equations and unit labels. Numeric
    # widths depend on the actual displayed data (12 pt Times New Roman).
    def value_width(cell):
        text = _paragraph_text(cell)
        return sum(60 if char in ",." else 120 for char in text) + 60

    minimum = (540, 760, 1160, 900, 830, 840, 1030, 700, 1000, 620, 620)
    requested = [max([minimum[i], *(value_width(row.findall(W + "tc")[i]) for row in rows[2:])])
                 for i in range(len(columns))]
    # Allocate the full text width; keep integer twips with no overflow.
    target = [item * available // sum(requested) for item in requested]
    target[-1] += available - sum(target)
    for column, width in zip(columns, target, strict=True):
        column.set(W + "w", str(width))
    properties = table.tblPr
    properties.find(W + "tblW").set(W + "w", str(available))
    properties.get_or_add_jc().val = WD_TABLE_ALIGNMENT.CENTER
    properties.get_or_add_tblLayout().type = "fixed"
    margins = properties.find(W + "tblCellMar")
    if margins is None:
        margins = OxmlElement("w:tblCellMar")
        properties.insert_element_before(margins, "w:tblLook", "w:tblCaption", "w:tblDescription", "w:tblPrChange")
    for side in ("left", "right"):
        node = margins.find(W + side)
        if node is None:
            node = OxmlElement("w:" + side)
            margins.append(node)
        node.set(W + "w", "30")
        node.set(W + "type", "dxa")
    for row_index, row in enumerate(rows):
        for cell, width in zip(row.findall(W + "tc"), target, strict=True):
            cell.find(f"{W}tcPr/{W}tcW").set(W + "w", str(width))
            if row_index >= 2 and value_width(cell) > width:
                # A long numeric value may need horizontal fitting, without
                # changing its specified 12 pt size or splitting its digits.
                cell_properties = cell.find(W + "tcPr")
                if cell_properties.find(W + "tcFitText") is None:
                    cell_properties.insert_element_before(OxmlElement("w:tcFitText"), "w:vAlign", "w:hideMark")
            for shape in cell.xpath('.//*[local-name()="shape"]'):
                dimensions = re.fullmatch(r"width:([\d.]+)pt;height:([\d.]+)pt", shape.get("style", ""))
                if dimensions:
                    current, height = map(float, dimensions.groups())
                    maximum = width / 20 - 6
                    if current > maximum:
                        shape.set("style", f"width:{maximum:.2f}pt;height:{height * maximum / current:.2f}pt")


def _save_figure(figure):
    image = BytesIO()
    figure.savefig(image, format="png", dpi=165, facecolor="white")
    return image.getvalue()


def _scheme(result, config, throat, selected):
    mesh = build_mesh_figure(
        result.contour, selected, boundaries=result.boundaries, detailed=False,
    )
    axes = mesh.axes[0]
    for row in selected:
        axes.annotate(str(row["i"]), (1000 * row["x_m"], 500 * row["D_m"]), xytext=(0, 3),
                      textcoords="offset points", ha="center", fontsize=7)
    if result.passage_type is None:
        return _save_figure(mesh)
    passage = build_passage_figure(config["cooling"], throat)
    page = Image.new("RGB", (1433, 794), "white")
    for figure, y, limit in ((passage, 8, (555, 240)), (mesh, 249, (1393, 535))):
        with Image.open(BytesIO(_save_figure(figure))) as graphic:
            graphic.thumbnail(limit, Image.Resampling.LANCZOS)
            page.paste(graphic, ((page.width - graphic.width) // 2, y))
    image = BytesIO()
    page.save(image, format="PNG")
    return image.getvalue()


def _interpolated_profile(points, transitions, half_width):
    x, y = np.asarray(sorted(points)).T
    keep = np.ones(len(x), dtype=bool)
    for transition in transitions:
        if x[0] < transition < x[-1]:
            keep &= np.abs(x - transition) >= half_width
    keep[[0, -1]] = True
    if keep.all():
        return x, y
    samples = np.unique(np.concatenate((x, np.linspace(x[0], x[-1], 1200))))
    return samples, PchipInterpolator(x[keep], y[keep])(samples)


def _profile(rows, paths, series, title, unit, dimensions, *, scale=1):
    figure = Figure(figsize=dimensions, layout="constrained")
    axes = figure.add_subplot()
    changes = {row["x_m"] for row in rows if "смена числа рёбер" in row["point"]}
    half_width = 0.02 * (rows[-1]["x_m"] - rows[0]["x_m"])
    smoothed = {"convective_heat_flux_W_m2", "total_heat_flux_W_m2",
                "wall_gas_side_T_K", "wall_coolant_side_T_K"}
    for number, path in enumerate(paths or [rows]):
        for key, name, color in series:
            points = [(row["x_m"], row[key] * scale) for row in path if row.get(key) not in ("", None)]
            if points:
                if key in smoothed and len(points) > 2:
                    x, y = _interpolated_profile(points, changes, half_width)
                else:
                    x, y = zip(*points)
                axes.plot(x, y, label=name if number == 0 else None, color=color,
                          linestyle="-" if number == 0 else "--", linewidth=1.6)
    if axes.lines:
        for index, x in enumerate(sorted(changes)):
            axes.axvline(x, color="#666666", linestyle=":", linewidth=0.85,
                         label="Смена числа рёбер" if index == 0 else None)
        axes.legend(loc="upper center", bbox_to_anchor=(0.5, -0.15), ncol=len(series) + bool(changes), fontsize=8,
                    frameon=False)
        axes.set_ylim(bottom=min(0, axes.get_ylim()[0]))
    else:
        axes.text(0.5, 0.5, "—", transform=axes.transAxes, ha="center", va="center")
    axes.set(title=title, xlabel="Осевая координата x, м", ylabel=unit)
    axes.xaxis.set_major_locator(MaxNLocator(nbins=10))
    for axis in (axes.xaxis, axes.yaxis):
        axis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}".replace(".", ",")))
    axes.spines[["top", "right"]].set_visible(False)
    axes.grid(color="#bfbfbf", linewidth=0.6)
    return _save_figure(figure)


def write_word_report(path, result, config):
    path = Path(path)
    if path.suffix.lower() != ".docx":
        raise ValueError("Для отчёта Word укажи имя файла с расширением .docx.")
    rows = result.rows
    throat = min(rows, key=lambda row: row["D_m"])
    paths = coolant_paths(rows) if result.coolant else []
    selected = _selected_sections(result, throat, paths)
    images = {
        48: _scheme(result, config, throat, selected),
        141: _profile(rows, paths, HEAT, "Распределение тепловых потоков по длине сопла",
                      "q, МВт/м²", (6.53, 3.94), scale=1e-6),
        188: _profile(rows, paths, HEAT[1:], "Распределение тепловых потоков по длине сопла",
                      "q, МВт/м²", (5.86, 3.74), scale=1e-6),
        189: _profile(rows, paths, TEMPERATURE, "Распределение температур по длине сопла", "T, К", (5.92, 3.92)),
    }
    replacements = {f"word/media/image{index}.png": png for index, png in images.items()}
    with NamedTemporaryFile(dir=path.parent, suffix=".docx", delete=False) as file:
        temporary = Path(file.name)
    try:
        with ZipFile(TEMPLATE) as template, ZipFile(temporary, "w", compression=ZIP_DEFLATED) as report:
            document = parse_xml(template.read(DOCUMENT_XML))
            body = document.find(W + "body")
            tables = body.findall(W + "tbl")
            _set_report_table_headers(tables)
            _fill_inputs(tables, result, config, throat)
            _fill_section_tables(tables, result, config, selected, throat, paths)
            _fill_paragraphs(body, result, config, throat)
            unused_notes = [body[96], body[309]]
            first_section_caption = body[129]
            replace_calculation_text(body, result, config)
            note = OxmlElement("w:p")
            first_section_caption.addprevious(note)
            Paragraph(note, None).add_run(
                f"В таблицах приведены только основные сечения. "
                f"Расчёт выполнен по всем {len(rows)} сечениям."
            )
            if any("смена числа рёбер" in row["point"] for row in rows):
                caption = next(
                    paragraph for paragraph in body.findall(W + "p")
                    if "".join(node.text or "" for node in paragraph.iter(W + "t")).startswith("Рисунок 2")
                )
                note = OxmlElement("w:p")
                caption.addnext(note)
                Paragraph(note, None).add_run(
                    "На графиках линии теплового потока и температуры стенки интерполированы "
                    "в местах смены числа рёбер. В таблицах приведены расчётные значения."
                )
            for paragraph in unused_notes:
                body.remove(paragraph)
            index_heading = next(
                (p for p in body.findall(W + "p")
                 if "".join(node.text or "" for node in p.iter(W + "t")).strip() == "Индексы"),
                None,
            )
            if index_heading is not None:
                for paragraph in [index_heading, *index_heading.itersiblings(W + "p")]:
                    style = paragraph.find(f"{W}pPr/{W}pStyle")
                    if style is not None and style.get(W + "val") == "1":
                        break
                    body.remove(paragraph)
            scale_note = OxmlElement("w:p")
            tables[8].addnext(scale_note)
            Paragraph(scale_note, None).add_run(
                "Множители в заголовках таблиц 6 и 9 показывают, на что нужно умножить "
                "табличное значение для получения исходной безразмерной величины."
            )
            # Keep the previous report layout; only an experimental result
            # needs this additional warning next to the coolant properties.
            extrapolation = next((message for name, message in getattr(result, "method_notes", ())
                                  if name == "Экстраполяция свойств керосина"), None)
            if extrapolation:
                warning = OxmlElement("w:p")
                tables[5].addnext(warning)
                Paragraph(warning, None).add_run("Внимание: " + extrapolation)
            rebuild_contents(body)
            _format_body(body)
            _format_table_rows(tables)
            _autofit_table_to_window(tables[4])
            _fit_coolant_table(body, tables[5])
            _format_block_spacing(body)
            styles = parse_xml(template.read(STYLES_XML))
            format_contents_styles(styles)
            replacements[STYLES_XML] = etree.tostring(
                styles, encoding="UTF-8", xml_declaration=True, standalone=True,
            )
            replacements[DOCUMENT_XML] = etree.tostring(
                document, encoding="UTF-8", xml_declaration=True, standalone=True,
            )
            for name in template.namelist():
                report.writestr(name, replacements[name] if name in replacements else template.read(name))
        paginate_word_report(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path



