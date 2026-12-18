"""Populate the original Word report in place, retaining its layout and MathType objects."""

from copy import deepcopy
from io import BytesIO
import logging
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZIP_DEFLATED

from docx import Document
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

from .cooling import coolant_paths
from .mesh_plot import build_mesh_figure
from .passage_plot import build_passage_figure
from .word_contents import DOCUMENT_XML, STYLES_XML, W, format_contents_styles, rebuild_contents


from .word_gost import format_page_layout
from .word_layout import fit_numeric_cells, format_equations, mark_table_rows, split_coolant_columns
from .word_pagination import cache_pages
from .word_compact import compact_report

TEMPLATE = Path(__file__).with_name("word_template.docx")
SECTION_COUNT = 12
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
            if decimals is not None and isinstance(value, float):
                texts[0].text = f"{value:.{decimals}f}".rstrip("0").rstrip(".").replace(".", ",")
            else:
                texts[0].text = _value(value)
    for row in rows[len(records):]:
        table.remove(row)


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
        (r["i"], r["x_m"], r["D_m"], r["D_over_D_throat"], r["F_m2"], r["F_over_F_throat"],
         r["dx_to_next_m"], r["ds_to_next_m"], r["wall_area_to_next_m2"],
         r["i"] if r["ds_to_next_m"] not in ("", None) else None)
        for r in selected
    ], decimals=5)
    _fill_table(tables[3], 2, [
        (r["i"], r.get("rib_count"), _scale(r.get("rib_pitch_m"), 1000),
         _scale(r.get("rib_pitch_m"), 1000), r.get("coolant_flow_area_m2"),
         _scale(r.get("coolant_hydraulic_D_m"), 1000), r.get("coolant_mean_D_m"),
         r["rib_count"] // throat["rib_count"] if "rib_count" in r else None)
        for r in selected
    ])
    _fill_table(tables[4], 2, [
        (r["i"], r["x_m"], None, r["beta"], r.get("convection_S"),
         _scale(r.get("wall_gas_side_T_K"), 1 / result.chamber.temperature_k),
         r.get("convective_heat_flux_W_m2"), r.get("radiative_heat_flux_W_m2"),
         r.get("total_heat_flux_W_m2", r.get("convective_heat_flux_W_m2")))
        for r in selected
    ])
    _fill_table(tables[5], 2, [
        (r["i"], r.get("coolant_T_K"), r.get("coolant_segment_cp_change_percent"),
         r.get("coolant_cp_j_kg_k"), r.get("coolant_conductivity_w_m_k"),
         _scale(r.get("coolant_viscosity_pa_s"), 1e6), r.get("coolant_cooling_capacity"),
         r.get("coolant_speed_m_s"), _scale(r.get("coolant_alpha_W_m2_K"), 1e-3),
         r.get("coolant_rib_efficiency"),
         r["coolant_effective_alpha_W_m2_K"] / r["coolant_alpha_W_m2_K"] if result.coolant else None)
        for r in selected
    ])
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
        (r["i"], r["x_m"], r.get("wall_gas_side_T_K"), r.get("near_wall_layer_T_K", layer_temperature))
        for r in selected
    ])
    _fill_table(tables[7], 2, [
        (r["i"], r["x_m"], r.get("convection_S"), r.get("convective_heat_flux_W_m2"),
         r.get("total_heat_flux_W_m2", r.get("convective_heat_flux_W_m2")), r.get("coolant_T_K"),
         r.get("wall_gas_side_T_K"), r.get("wall_coolant_side_T_K"))
        for r in selected
    ])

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
        (index, r["coolant_segment_Re"], r["coolant_segment_relative_roughness"],
         r["coolant_segment_Re_limit"], r["coolant_segment_friction_factor"], length,
         r["coolant_friction_dp_to_next_pa"] / 1e6)
        for index in sorted(keep)
        for r, length in (segments[index],)
    ])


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
                  if r["zone"] == "цилиндрическая часть" and "near_wall_cp_at_wall_J_kg_K" in r]
        wall_cp = f"{_value(min(values))}–{_value(max(values))}" if values else None
    values = (
        operating.get("engine_type"), operating["oxidizer"], operating["fuel"],
        f"{_value(operating['vacuum_thrust_n'] / 1000)}/—", chamber.pressure_pa / 1e6,
        operating["exit_pressure_pa"] / 1e6, chamber.stoichiometric_ratio,
        chamber.excess_oxidizer, chamber.mixture_ratio, chamber.mass_flow_kg_s,
        chamber.mass_flow_kg_s / (1 + chamber.mixture_ratio),
        result.coolant.mass_flow_kg_s if result.coolant else None, chamber.temperature_k, chamber.gamma,
        layer.get("excess_oxidizer"), layer.get("mixture_ratio"), layer.get("temperature_k"),
        _scale(layer.get("cp_gas_j_kg_k"), 1e-3), wall_cp,
        _scale(layer.get("gas_constant_j_kg_k"), 1e-3), layer.get("viscosity_pa_s"),
        None, result.coolant_temperature_limit_k, limits.get("wall_gas_max_k"),
        limits.get("wall_coolant_max_k"),
        _scale(limits.get("pressure_loss_max_percent"), chamber.pressure_pa / inlet_pressure)
        if inlet_pressure is not None else None,
    )
    _fill_table(tables[0], 1, [(v,) for v in values], (4,))
    input_rows = tables[0].findall(W + "tr")
    previous = input_rows[21]
    for label, symbol, value in (
        ("Число Прандтля пристеночного газа", "Pr", layer.get("prandtl")),
        ("Коэффициент неизобаричности", "ε", layer.get("nonisobaric_factor")),
    ):
        row = deepcopy(input_rows[1])
        for item in row.iter():
            for attribute in tuple(item.attrib):
                if etree.QName(attribute).localname in {"paraId", "textId"}:
                    del item.attrib[attribute]
        for cell, content in zip(row.findall(W + "tc"), ("", label, symbol, "—", _value(value)), strict=True):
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
        "radiation_co2": result.rows[0].get("radiation_co2_emissivity"),
        "radiation_h2o": result.rows[0].get("radiation_h2o_base_emissivity"),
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
        (304, ""),
        (310, "Итоговый расчёт температуры огневой стенки"),
        (314, "Результаты приведены в таблице"),
    ):
        texts = body[position].iter(W + "t")
        next(texts).text = title
        if position in (300, 310):
            for text in texts:
                text.text = ""
    next(n for n in body[306].iter(W + "t") if n.text and n.text.startswith(" – ")).text = (
        " — Температура огневой стенки и пристеночного газа"
    )


def _add_equation_results(body, row, paths):
    results = {
        116: ("D/Dкр", row["D_over_D_throat"], ""),
        118: ("F", row["F_m2"], "м²"),
        120: ("F/Fкр", row["F_over_F_throat"], ""),
        122: ("Δx", row["dx_to_next_m"], "м"),
        125: ("ΔS", row["wall_area_to_next_m2"], "м²"),
        139: ("D₀,₅h", row.get("coolant_mean_D_m"), "м"),
        184: ("β", row["beta"], ""),
        195: ("S", row.get("convection_S"), ""),
        198: ("q конвекции", _scale(row.get("convective_heat_flux_W_m2"), 1e-6), "МВт/м²"),
        303: ("T огневой стенки из теплового баланса", row.get("wall_gas_side_T_K"), "К"),
        319: ("T стенки со стороны охладителя", row.get("wall_coolant_side_T_K"), "К"),
    }
    for position, (label, value, units) in reversed(results.items()):
        if value in ("", None):
            continue
        equation = Paragraph(body[position], None)
        equation.paragraph_format.keep_with_next = True
        answer = OxmlElement("w:p")
        equation._p.addnext(answer)
        amount = f"{_value(value)} {units}".strip()
        Paragraph(answer, None).add_run(
            f"Сечение {row['i']}. {label} = {amount}."
        )
    if paths:
        # Match the inlet-pressure equation by its order after the last table.
        last_table = body.findall(W + "tbl")[-1]
        equation = next(p for p in last_table.itersiblings(W + "p") if p.find(".//" + W + "object") is not None)
        answers = ", ".join(
            f"{path[0].get('coolant_circuit', 'Вход')} — {_value(path[0]['coolant_pressure_pa'] / 1e6)} МПа"
            for path in paths
        )
        answer = OxmlElement("w:p")
        equation.addnext(answer)
        Paragraph(answer, None).add_run(f"Давление на входе. {answers}.")


def _format_body(body):
    figure_number = table_number = 0
    for element in list(body.findall(W + "p")):
        paragraph = Paragraph(element, None)
        texts = list(element.iter(W + "t"))
        text = "".join(node.text or "" for node in texts).strip()
        properties = element.find(W + "pPr")
        style = properties.find(W + "pStyle").get(W + "val") if (
            properties is not None and properties.find(W + "pStyle") is not None
        ) else None
        is_caption = style == "a5" and text.startswith("Рисунок ")
        is_table_caption = style == "a5" and text.startswith("Таблица ")
        is_figure = any(element.find(".//" + W + tag) is not None for tag in ("drawing", "pict"))
        is_equation = element.find(".//" + W + "object") is not None
        if not (text or is_figure or is_equation or style in {"a", "1", "2", "a9"}) and not any(
            node.tag in {W + "fldChar", W + "fldSimple", W + "bookmarkStart", W + "bookmarkEnd", W + "sectPr"}
            for node in element.iter()
        ):
            body.remove(element)
            continue
        layout = paragraph.paragraph_format
        layout.line_spacing = 1.5
        layout.space_before = Pt(0)
        layout.space_after = Pt(0)
        layout.page_break_before = style == "a" and text in {"ВВЕДЕНИЕ", "ЗАКЛЮЧЕНИЕ"}
        for page_break in element.findall(".//" + W + "br"):
            if page_break.get(W + "type") == "page":
                page_break.getparent().remove(page_break)
        if style in {"a", "1", "2"}:
            layout.space_before = Pt(8)
        if style in {"a", "a9"}:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            layout.first_line_indent = Pt(0)
            layout.keep_with_next = True
        elif style in {"1", "2"}:
            paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
            layout.left_indent = Pt(0)
            layout.first_line_indent = Cm(1.25)
            layout.keep_with_next = True
        if is_table_caption:
            table_number += 1
            paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
            layout.first_line_indent = Pt(0)
            field = element.find(W + "fldSimple")
            if field is not None:
                field.find(".//" + W + "t").text = str(table_number)
            for node in texts:
                if node.text and node.text.startswith(" – "):
                    node.text = node.text.replace(" – ", " — ", 1)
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


def _format_table_rows(tables):
    for table, header_count in zip(tables, (1, 2, 1, 2, 2, 2, 2, 2, 2), strict=True):
        for index, row in enumerate(table.tr_lst):
            properties = row.get_or_add_trPr()
            properties.insert_element_before(OxmlElement("w:cantSplit"), "w:trHeight", "w:tblHeader", "w:trPrChange")
            for height in list(properties.findall(W + "trHeight")):
                properties.remove(height)
            for cell in row.tc_lst:
                for element in cell.findall(W + "p"):
                    layout = Paragraph(element, None).paragraph_format
                    layout.line_spacing = 1
                    layout.space_before = layout.space_after = Pt(0)
            if index < header_count:
                properties.insert_element_before(OxmlElement("w:tblHeader"), "w:trPrChange")


def _fit_coolant_table(body, table):
    section = body.find(W + "sectPr")
    margin = section.find(W + "pgMar")
    width = int(section.find(W + "pgSz").get(W + "w"))
    available = width - int(margin.get(W + "left")) - int(margin.get(W + "right"))
    columns = table.findall(f"{W}tblGrid/{W}gridCol")
    widths = [int(column.get(W + "w")) for column in columns]
    target = [width * available // sum(widths) for width in widths]
    for column, width in zip(columns, target, strict=True):
        column.set(W + "w", str(width))
    properties = table.tblPr
    properties.find(W + "tblW").set(W + "w", str(sum(target)))
    properties.get_or_add_jc().val = WD_TABLE_ALIGNMENT.CENTER
    properties.get_or_add_tblLayout().type = "fixed"
    for row in table.findall(W + "tr"):
        for cell, width in zip(row.findall(W + "tc"), target, strict=True):
            cell.find(f"{W}tcPr/{W}tcW").set(W + "w", str(width))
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
            _fill_inputs(tables, result, config, throat)
            _fill_section_tables(tables, result, config, selected, throat, paths)
            _fill_paragraphs(body, result, config, throat)
            unused_notes = [body[96], body[309]]
            first_section_caption = body[129]
            _add_equation_results(body, rows[0], paths)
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
            draft_labels = {
                "Содержание": "СОДЕРЖАНИЕ",
                "Введение": "ВВЕДЕНИЕ",
                "Основные условные обозначения": "ОБОЗНАЧЕНИЯ И СОКРАЩЕНИЯ",
                "Выводы": "ЗАКЛЮЧЕНИЕ",
                "Список использованных источников": "СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ",
            }
            for element in body.findall(W + "p"):
                texts = list(element.iter(W + "t"))
                text = "".join(node.text or "" for node in texts).strip()
                replacement = draft_labels.get(text)
                if text.startswith("Данное домашнее задание"):
                    replacement = ("В работе применён расчётный подход с эмпирическими зависимостями. "
                                   "Результаты относятся к заданному варианту и принятым допущениям.")
                elif text.startswith("В результате выполнения домашнего задания"):
                    replacement = text.replace(
                        "В результате выполнения домашнего задания была спроектирована",
                        "В работе рассчитана", 1,
                    )
                elif text.startswith("Дополнительно к системе наружного проточного охлаждения"):
                    replacement = ("Эффект пристеночного слоя учитывается в расчётной модели."
                                   if config.get("cooling", {}).get("near_wall_layer") else "")
                if replacement is not None:
                    texts[0].text = replacement
                    for node in texts[1:]:
                        node.text = ""
            index_heading = next(
                element for element in body.findall(W + "p")
                if "".join(node.text or "" for node in element.iter(W + "t")).strip() == "Индексы"
            )
            for element in [index_heading, *index_heading.itersiblings()]:
                style = element.find(f"{W}pPr/{W}pStyle")
                if style is not None and style.get(W + "val") == "1":
                    break
                body.remove(element)
            rebuild_contents(body)
            _format_body(body)
            _format_table_rows(tables)
            coolant_continuation = split_coolant_columns(tables[5])
            for part in (tables[5], coolant_continuation):
                _fit_coolant_table(body, part)
            fit_numeric_cells([*tables, coolant_continuation])
            format_equations(body)
            for field in body.iter(W + "fldChar"):
                field.attrib.pop(W + "dirty", None)
            mark_table_rows(body)
            styles = parse_xml(template.read(STYLES_XML))
            format_contents_styles(styles)
            replacements[STYLES_XML] = etree.tostring(
                styles, encoding="UTF-8", xml_declaration=True, standalone=True,
            )
            replacements[DOCUMENT_XML] = etree.tostring(
                document, encoding="UTF-8", xml_declaration=True, standalone=True,
            )
            relationships = "word/_rels/document.xml.rels"
            rels = etree.fromstring(template.read(relationships))
            for rel in list(rels):
                if rel.get("Type", "").endswith("/oleObject"):
                    rels.remove(rel)
            replacements[relationships] = etree.tostring(rels, encoding="UTF-8", xml_declaration=True)
            for name in template.namelist():
                if not name.startswith("word/embeddings/"):
                    report.writestr(name, replacements[name] if name in replacements else template.read(name))
        compact = Document(temporary)
        compact_report(compact)
        compact.save(temporary)
        format_page_layout(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    # The report is usable as soon as the DOCX has been written.
    # Pagination enriches it in a separate atomic step.
    try:
        cache_pages(path)
    except Exception:
        logging.getLogger(__name__).exception("Word pagination failed after saving the DOCX")
    return path
