"""Write an editable calculation report in the structure of the coursework template."""

from io import BytesIO
from numbers import Integral, Real

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from matplotlib.figure import Figure

from .cooling import coolant_paths
from .excel_report import variant_inputs
from .mesh_plot import build_mesh_figure
from .passage_plot import build_passage_figure


def _document(template):
    document = Document(template)
    if template is not None:
        # Keep the Word template's styles, theme and final page settings.
        document._element.body.clear_content()
        body_assets = {RELATIONSHIP_TYPE.IMAGE, RELATIONSHIP_TYPE.CHART, RELATIONSHIP_TYPE.HYPERLINK,
                       RELATIONSHIP_TYPE.OLE_OBJECT, RELATIONSHIP_TYPE.PACKAGE}
        for key, relationship in tuple(document.part.rels.items()):
            if relationship.reltype in body_assets:
                document.part.drop_rel(key)
    else:
        section = document.sections[0]
        section.page_width = Cm(21)
        section.page_height = Cm(29.7)
        section.left_margin = Cm(2.5)
        section.right_margin = Cm(1.5)
        normal = document.styles["Normal"]
        normal.font.name = "Times New Roman"
        normal.font.size = Pt(11)
        normal.paragraph_format.space_after = Pt(5)
    document.add_heading("Содержание", level=0)
    return document, document.add_page_break()



def _value(value):
    if value is None:
        return "—"
    if isinstance(value, Integral):
        return str(value)
    if isinstance(value, Real):
        return f"{value:.6g}".replace(".", ",")
    return str(value)


class _Report:
    def __init__(self, document, contents_end):
        self.document = document
        self.contents_end = contents_end
        self.heading_count = 0
        self.table_number = 0
        self.figure_number = 0

    def heading(self, text, level=1):
        heading = self.document.add_heading(text, level=level)
        # Some templates carry list numbering in Heading 1/2. Our text already includes it.
        heading._p.get_or_add_pPr().get_or_add_numPr().get_or_add_numId().val = 0
        self.heading_count += 1
        identifier = str(self.heading_count)
        anchor = f"WolframSection{identifier}"
        start = OxmlElement("w:bookmarkStart")
        start.set(qn("w:id"), identifier)
        start.set(qn("w:name"), anchor)
        heading._p[0].addnext(start)
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), identifier)
        heading._p.append(end)

        entry = self.contents_end.insert_paragraph_before()
        entry.paragraph_format.left_indent = Cm(0.6 if level == 2 else 0)
        entry.paragraph_format.first_line_indent = Cm(0)
        entry.paragraph_format.space_after = Pt(3)
        link = OxmlElement("w:hyperlink")
        link.set(qn("w:anchor"), anchor)
        entry._p.append(link)
        link.append(entry.add_run(text)._r)

    def paragraph(self, text):
        self.document.add_paragraph(text)

    def table(self, title, headers, records):
        self.table_number += 1
        self.document.add_paragraph(f"Таблица {self.table_number} – {title}", style="Caption")
        table = self.document.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        table.autofit = False
        section = self.document.sections[-1]
        width = section.page_width - section.left_margin - section.right_margin
        weights = (1.15, 2.5, 0.9, 0.95, 1.15) if headers[:2] == ("Раздел", "Параметр") else (1,) * len(headers)
        for column, weight in zip(table.columns, weights):
            column.width = int(width * weight / sum(weights))
        header = table.rows[0]
        header._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for cell, label in zip(header.cells, headers):
            cell.text = label
            for run in cell.paragraphs[0].runs:
                run.bold = True
        for record in records:
            for cell, value in zip(table.add_row().cells, record):
                cell.text = _value(value)
        for row in table.rows:
            row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
            for column, cell in zip(table.columns, row.cells):
                cell.width = column.width
                paragraph = cell.paragraphs[0]
                layout = paragraph.paragraph_format
                layout.left_indent = layout.right_indent = layout.first_line_indent = Cm(0)
                layout.space_before = Pt(0)
                layout.space_after = Pt(2)
                layout.line_spacing = 1.0
                paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
                for run in paragraph.runs:
                    run.font.size = Pt(9.5)

    def figure(self, title, figure):
        self.figure_number += 1
        data = BytesIO()
        figure.savefig(data, format="png", dpi=165, facecolor="white")
        data.seek(0)
        section = self.document.sections[-1]
        width = section.page_width - section.left_margin - section.right_margin
        picture = self.document.add_paragraph()
        picture.paragraph_format.keep_with_next = True
        picture.add_run().add_picture(data, width=int(width * 0.96))
        caption = self.document.add_paragraph(f"Рисунок {self.figure_number} – {title}", style="Caption")
        for paragraph in (picture, caption):
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            layout = paragraph.paragraph_format
            layout.left_indent = layout.right_indent = layout.first_line_indent = Cm(0)


def _profile(paths, series, unit):
    figure = Figure(figsize=(7.1, 3.25), layout="constrained")
    axes = figure.add_subplot()
    for path in paths:
        suffix = f" · {path[0]['coolant_circuit']}" if len(paths) > 1 else ""
        for key, name, scale, color in series:
            values = [(row["x_m"], row[key] * scale) for row in path if key in row and row[key] != ""]
            if values:
                x, y = zip(*values)
                axes.plot(x, y, label=name + suffix, color=color, linestyle="--" if suffix and path is paths[-1] else "-")
    axes.set(xlabel="Осевое расстояние x, м", ylabel=unit)
    axes.grid(alpha=0.25)
    axes.legend(fontsize=8, loc="best")
    return figure


def write_word_report(path, result, config, notes, *, template=None):
    report = _Report(*_document(template))
    rows = result.rows
    throat = min(rows, key=lambda row: row["D_m"])
    paths = coolant_paths(rows) if result.coolant else [rows]
    chosen = {rows[0]["i"], throat["i"], rows[-1]["i"]}
    chosen.update(row["i"] for row in rows if row["point"])
    chosen.update(check.maximum_section["i"] for check in result.checks)
    chosen.update(row["i"] for circuit in paths for row in (circuit[0], circuit[-1]))
    selected = [row for row in rows if row["i"] in chosen]

    def sections(title, columns, data=selected):
        report.table(title, ("№", "x, м", *(label for label, _, _ in columns)),
                     ((row["i"], row["x_m"], *(row[key] * scale if row.get(key) not in ("", None)
                                             else None for _, key, scale in columns)) for row in data))

    report.heading("Введение")
    report.paragraph("Расчёт наружного проточного охлаждения камеры. По сечениям определяются геометрия, "
                     "тепловые потоки, температура стенки и потери давления охладителя.")
    report.heading("Основные условные обозначения")
    report.paragraph("x — осевая координата, D — диаметр, F — площадь прохода, T — температура, "
                     "p — давление, q — плотность теплового потока, α — коэффициент теплоотдачи.")
    report.heading("1. Идентификация объекта расчёта")
    report.heading("1.1. Исходные данные, условия и ограничения", 2)
    if result.coolant:
        inputs = variant_inputs(config, result.chamber, paths[0][0])
        report.table("Исходные данные", ("Раздел", "Параметр", "Обозначение", "Ед.", "Значение"), inputs)
    else:
        operating = config["operating"]
        report.table("Исходные данные", ("Параметр", "Ед.", "Значение"), (
            ("Окислитель", "", operating["oxidizer"]), ("Горючее", "", operating["fuel"]),
            ("Давление в камере", "МПа", operating["chamber_pressure_pa"] / 1e6),
            ("Давление на срезе", "МПа", operating["exit_pressure_pa"] / 1e6),
        ))
    report.heading("1.2. Расчётная схема охлаждения", 2)
    report.figure("Контур камеры и расчётные сечения", build_mesh_figure(
        result.contour, rows, boundaries=result.boundaries, inlet=result.inlet,
    ))
    if result.passage_type:
        report.figure("Поперечное сечение тракта в горле", build_passage_figure(config["cooling"], throat))
    report.heading("1.3. Геометрические параметры камеры и тракта", 2)
    report.paragraph("Площадь сечения F = πD²/4. Для прямоугольных каналов проходная площадь равна "
                     "площади одного канала, умноженной на их число. Гидравлический диаметр dₕ = 4F/P.")
    sections("Геометрия характерных сечений", (
        ("D, м", "D_m", 1), ("F/Fкр", "F_over_F_throat", 1), ("Рёбра", "rib_count", 1),
        ("F тракта, м²", "coolant_flow_area_m2", 1), ("dₕ, мм", "coolant_hydraulic_D_m", 1000),
    ))

    heat_fields = (
        ("Конвекция", "convective_heat_flux_W_m2", "#20558a"),
        ("Излучение", "radiative_heat_flux_W_m2", "#b25238"),
        ("Суммарный поток", "total_heat_flux_W_m2", "#3b735e"),
    )
    if any(key in rows[0] for _, key, _ in heat_fields):
        report.heading("2. Расчёт тепловых потоков в камере")
        if "convective_heat_flux_W_m2" in rows[0]:
            report.heading("2.1. Конвективный поток", 2)
            report.paragraph("См. принятую модель конвекции в разделе «Приложение».")
        if "radiative_heat_flux_W_m2" in rows[0]:
            report.heading("2.2. Лучистый поток", 2)
            report.paragraph("Лучистая составляющая прибавляется к конвективной при расчёте потока в стенку.")
        active = [(label, key, color) for label, key, color in heat_fields if key in rows[0]]
        sections("Плотности теплового потока", tuple((f"{label}, МВт/м²", key, 1e-6) for label, key, _ in active))
        report.figure("Распределение плотностей теплового потока",
                      _profile(paths, tuple((key, label, 1e-6, color)
                                            for label, key, color in active), "МВт/м²"))

    if result.coolant:
        report.heading("3. Расчёт теплоотдачи в тракте охлаждения")
        report.heading("3.1. Температура и свойства охладителя", 2)
        report.paragraph("Свойства охладителя взяты из приложения А или заданы в варианте.")
        report.heading("3.2. Коэффициент теплоотдачи и оребрение", 2)
        report.paragraph("Коэффициент теплоотдачи α = Nu·λ/dₕ. Эффективный коэффициент учитывает оребрение.")
        sections("Свойства охладителя и теплоотдача", (
            ("T, К", "coolant_T_K", 1), ("cₚ, Дж/(кг·К)", "coolant_cp_j_kg_k", 1),
            ("Re", "coolant_Re", 1), ("Nu", "coolant_Nu", 1),
            ("α, Вт/(м²·К)", "coolant_alpha_W_m2_K", 1),
            ("α эфф., Вт/(м²·К)", "coolant_effective_alpha_W_m2_K", 1),
        ))

    temperatures = (
        ("T газовой стороны, К", "wall_gas_side_T_K", 1),
        ("T стороны охладителя, К", "wall_coolant_side_T_K", 1),
        ("T охладителя, К", "coolant_T_K", 1),
    )
    if result.thermal:
        report.heading("4. Определение температурного состояния стенки")
        report.paragraph("На каждом сечении решается стационарный тепловой баланс между газом, "
                         "огневой стенкой и охладителем.")
        sections("Температуры в характерных сечениях", temperatures)
        report.figure("Распределение температур", _profile(paths, tuple(
            (key, label.removesuffix(", К"), 1, color) for (label, key, _), color in
            zip(temperatures, ("#b25238", "#3b735e", "#20558a"))
        ), "К"))

    if result.coolant:
        report.heading("5. Расчёт потерь давления охладителя")
        report.paragraph("По отрезкам применяется формула Дарси Δp = ξ·(L/dₕ)·ρu²/2. "
                         "Для независимых контуров перепады определяются отдельно.")
        report.table("Результаты по контурам",
                     ("Контур", "Расход, кг/с", "T выхода, К", "p входа, МПа", "p выхода, МПа", "Δp, МПа"),
                     ((circuit[0].get("coolant_circuit", "Основной"),
                       circuit[0].get("coolant_circuit_mass_flow_kg_s", result.coolant.mass_flow_kg_s),
                       circuit[-1].get("coolant_T_K"), circuit[0]["coolant_pressure_pa"] / 1e6,
                       circuit[-1]["coolant_pressure_pa"] / 1e6,
                       (circuit[0]["coolant_pressure_pa"] - circuit[-1]["coolant_pressure_pa"]) / 1e6)
                      for circuit in paths))
        report.figure("Распределение давления охладителя",
                      _profile(paths, (("coolant_pressure_pa", "Давление охладителя", 1e-6, "#20558a"),), "МПа"))

    report.heading("Выводы")
    if result.checks:
        report.table("Проверка ограничений", ("Показатель", "Ед.", "Расчёт", "Предел", "Итог"), (
            (check.name, check.unit, check.maximum, check.limit,
             "В пределах" if check.first_exceeded is None else "Предел нарушен") for check in result.checks
        ))
    else:
        report.paragraph("Проверка ограничений для данного варианта отсутствует.")
    report.heading("Источники и принятые модели")
    report.paragraph("Учебный отчёт «DZ_otchet» использован для структуры документа. "
                     "Числа в таблицах относятся к текущему варианту Wolfram.")
    report.heading("Приложение. Методика и результаты по всем сечениям")
    for title, description in notes:
        report.paragraph(f"{title} — {description}")
    columns = (("D, м", "D_m", 1), ("p газа, МПа", "p_Pa", 1e-6),
               ("p охладителя, МПа", "coolant_pressure_pa", 1e-6))
    sections("Полная таблица сечений", columns + (temperatures if result.thermal else ()), rows)
    report.document.save(path)
