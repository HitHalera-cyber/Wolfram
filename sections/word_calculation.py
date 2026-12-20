"""Write the equations actually used by the selected calculation modes."""

import re

from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml import OxmlElement
from docx.shared import Pt, Twips
from docx.text.paragraph import Paragraph

from .config import DEFAULT_NEAR_WALL_PROFILE
from .word_contents import W


MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
SCRIPTED = re.compile(r"([^\s{}_^])(?:_\{([^{}]+)\})?(?:\^\{([^{}]+)\})?")
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _math_run(text):
    run = OxmlElement("m:r")
    content = OxmlElement("m:t")
    content.set(XML_SPACE, "preserve")
    content.text = text
    run.append(content)
    return run


def _math(text):
    equation = OxmlElement("m:oMath")
    offset = 0
    for match in SCRIPTED.finditer(text):
        base, subscript, superscript = match.groups()
        if subscript is None and superscript is None:
            continue
        if offset < match.start():
            equation.append(_math_run(text[offset:match.start()]))
        wrapper = OxmlElement("m:sSubSup" if subscript and superscript else "m:sSub" if subscript else "m:sSup")
        for tag, value in (("e", base), ("sub", subscript), ("sup", superscript)):
            if value is not None:
                element = OxmlElement("m:" + tag)
                element.append(_math_run(value))
                wrapper.append(element)
        equation.append(wrapper)
        offset = match.end()
    if offset < len(text):
        equation.append(_math_run(text[offset:]))
    return equation


class CalculationText:
    def __init__(self, body):
        self.body = body
        self.template = tuple(body)
        self.number = 0
        section = body.find(W + "sectPr")
        margins = section.find(W + "pgMar")
        self.width = Twips(int(section.find(W + "pgSz").get(W + "w"))
                           - int(margins.get(W + "left")) - int(margins.get(W + "right")))

    def replace(self, start, stop, *parts):
        self.insert(self.template[start], *parts)
        for node in self.template[start:stop]:
            self.body.remove(node)

    def insert(self, anchor, *parts):
        for part in parts:
            node = OxmlElement("w:p")
            anchor.addprevious(node)
            paragraph = Paragraph(node, None)
            if isinstance(part, str):
                paragraph.add_run(part)
            else:
                kind, text = part
                if kind == "heading":
                    properties = node.get_or_add_pPr()
                    style = OxmlElement("w:pStyle")
                    style.set(W + "val", "2")
                    properties.append(style)
                    paragraph.add_run(text)
                    continue
                self.number += 1
                layout = paragraph.paragraph_format
                layout.left_indent = layout.right_indent = layout.first_line_indent = Pt(0)
                layout.line_spacing = 1.5
                layout.space_before = layout.space_after = Pt(6)
                layout.keep_together = True
                layout.tab_stops.add_tab_stop(Twips(self.width.twips / 2), WD_TAB_ALIGNMENT.CENTER)
                layout.tab_stops.add_tab_stop(self.width, WD_TAB_ALIGNMENT.RIGHT)
                paragraph.add_run("\t")
                node.append(_math(text))
                paragraph.add_run(f"\t({self.number})")


def eq(text):
    return "equation", text


def _number(value, decimals=2):
    return f"{value:.{decimals}f}".replace(".", ",")


def _geometry(passage):
    common = [eq("D_{ср} = D + 2δ_{ст} + h")]
    if passage == "annular":
        return common + [eq("A_{охл} = πD_{ср}h,   d_{г} = 2h"),
                         "h — высота кольцевого зазора."]
    common += [
        eq("n_{кр} = 2⌊πD_{ср,кр}/(2t_{min})⌋,   t = πD_{ср}/n"),
        "n — число рёбер, t — шаг рёбер, tₘᵢₙ — минимальный шаг в горле. "
        "При достижении предельного шага число рёбер удваивается.",
        eq("D_{переход} = nt_{max}/π − 2δ_{ст} − h"),
    ]
    if passage == "corrugated":
        return common + [
            eq("a = h/tan(γ),   b = t − a,   l = √[(h − δ_{р})² + a²]"),
            eq("A_{1} = th − δ_{р}(l + b),   A_{охл} = nA_{1},   d_{г} = 4A_{1}/[2(t + l)]"),
            "γ — угол наклона стенки гофра, δр — толщина листа, l — длина наклонной стороны.",
        ]
    return common + [
        eq("b = t − δ_{р},   A_{охл} = nhb,   d_{г} = 2hb/(h + b)"),
        "b — ширина канала, δр — толщина ребра, h — высота канала.",
    ]


def _convection(config):
    cooling = config.get("cooling", {})
    layer = cooling.get("near_wall_layer")
    thermal = cooling.get("thermal")
    if thermal is None:
        return ["В этом варианте конвективный теплообмен не рассчитывается."]
    if layer is None:
        return [
            "Заданный коэффициент теплоотдачи используют совместно с температурой восстановления.",
            eq("T_{восст} = T + r(T_{0} − T),   q_{к} = α_{г}(T_{восст} − T_{ст,г})"),
            eq("q_{к} = (T_{восст} − T_{охл})/(1/α_{г} + δ_{ст}/λ_{ст} + 1/α_{эфф})"),
        ]
    profile = layer.get("profile", DEFAULT_NEAR_WALL_PROFILE)
    reference = "T_{0}" if profile == DEFAULT_NEAR_WALL_PROFILE else "T_{ог}"
    parts = [
        eq("β = u/√[2kR_{0}T_{0}/(k − 1)],   T_{отн} = T_{ст,г}/" + reference),
        eq("λ_{пр} = β√[(k + 1)/(k − 1)]"),
        eq("c_{p,ср} = (c_{p,г} + c_{p,ст})/2"),
        eq("S = 2,065μ_{г}^{0,15}c_{p,ср}(T_{ог} − T_{ст,г})/(R_{ог}T_{ог})^{0,425}"),
        eq("S_{г} = S/[(1 + T_{отн})^{0,595}(3 + T_{отн})^{0,15}]"),
        eq("q_{к} = BS_{г}(εp_{к})^{0,85} Φ/(D_{отн}^{1,82}d_{кр}^{0,15}Pr^{0,58})"),
    ]
    if thermal.get("convection_model") == "4.2":
        parts += [
            eq("a = 1 − β²/[2(1 + T_{отн})],   b = 1 − 9β²/[4(3 + T_{отн})]"),
            eq("φ_{1} = (1 − β²)/(a^{0,82}b^{0,18})"),
            eq("φ_{3} = (1 − β²)/(D_{отн}^{0,2}a^{1,52}b^{0,18})"),
            eq("I_{i+1} = I_{i} + (φ_{3,i} + φ_{3,i+1}) Δx_{i}/(2d_{кр})"),
            eq("Φ = φ_{1}/I^{0,15}"),
            "В интегральной модели (4.2) интеграл уточняется по пересчитанным температурам стенки.",
        ]
        if thermal.get("convection_inlet_integral", 0) == 0:
            parts.append("У головки нулевой интеграл заменяют значением в ближайшем внутреннем узле. "
                         "Первый участок интегрируется с учётом особенности теплоотдачи.")
    else:
        parts.append(eq("Φ = 1 − β²"))
    parts.append("B задан в варианте." if layer.get("b_coefficient") is not None
                 else "B интерполируется по оцифрованному рис. 4.4 по показателю адиабаты и относительной температуре.")
    if profile != "layer_to_exit":
        parts += [
            eq("w = f²(3 − 2f),   T_{ог} = (1 − w)T_{прист} + wT_{газ}"),
            "f — относительная координата перехода к ядру, ограниченная интервалом от 0 до 1.",
        ]
    else:
        parts.append("Заданная температура пристенка применяется до среза.")
    parts.append("cₚ,ст определена RocketCEA по температуре стенки." if layer.get("equilibrium_wall_cp")
                 else "cₚ,ст задана в исходных данных.")
    return parts


def _radiation(result):
    if result.chamber_radiative_flux_w_m2 is None:
        return ["В этом варианте лучистый тепловой поток не рассчитывается."]
    row = result.rows[0]
    parts = ["Эквивалентная длина луча и пропускание слоя заданы в исходных данных."]
    if result.chamber.h2o_mole_fraction > 0:
        parts += [eq("p_{H₂O} = y_{H₂O}p_{к},   ρ_{H₂O} = p_{H₂O}M_{H₂O}/(R_{u}T_{0})"),
                  eq("ε_{H₂O} = β_{H₂O}ε_{H₂O,0}"),
                  "Излучательную способность водяного пара находят по T₀ и ρH₂O·l, поправку — также по ρH₂O (рис. 4.7)."]
        if row.get("radiation_h2o_beta_extrapolated"):
            parts.append("Поправка водяного пара линейно продолжена за пределы температурной оси рис. 4.7в.")
    if result.chamber.co2_mole_fraction > 0:
        parts += [eq("p_{CO₂} = y_{CO₂}p_{к}"),
                  "Излучательную способность CO₂ определяют по T₀ и pCO₂·l (рис. 4.7б). При температуре ядра выше "
                  "3800 К используют строку 3800 К для свойства CO₂."]
    return parts + [
        eq("ε_{г} = ε_{H₂O} + ε_{CO₂} − ε_{H₂O}ε_{CO₂}"),
        eq("q_{л,кс} = φ (ε_{ст} + 1) ε_{г} · 5,67(T_{0}/100)⁴/2"),
        eq("q_{л,i} = f_{i}q_{л,кс}"),
        "В горле и расширяющейся части",
        eq("f_{i} = 0,5/D_{отн}²"),
        "До горла при Dотн < 1,2",
        eq("f_{i} = 1 − 12,5(1,2 − D_{отн})²"),
        "На остальном участке перед горлом",
        eq("f_{i} = 0,25 + 0,75 min(x/L_{гол}, 1)"),
        "x отсчитывается от головки, Lгол — заданная длина участка перехода, y — молярная доля.",
    ]


def _heat_transfer(result, flow):
    if result.coolant is None:
        return ["В этом варианте коэффициент теплоотдачи охладителя не рассчитывается."]
    rows = result.rows
    component_flow = ("K_{m}ṁ_{т}/(1 + K_{m})" if flow.get("component") == "oxidizer"
                      else "ṁ_{т}/(1 + K_{m})")
    parts = [
        "Расход охладителя на подаче равен доле fохл от расхода выбранного компонента топлива.",
        eq("ṁ_{комп} = " + component_flow + ",   ṁ_{охл,вх} = f_{охл}ṁ_{комп}"),
    ]
    if result.cooling_circuits:
        parts += [
            "При двойной подаче f₁ — заданная доля расхода на первый контур.",
            eq("ṁ_{1} = f_{1}ṁ_{охл,вх},   ṁ_{2} = (1 − f_{1})ṁ_{охл,вх}"),
        ]
    parts += [
        eq("u = ṁ_{охл}/(ρA_{охл}),   Re = ρud_{г}/μ,   Pr = c_{p}μ/λ"),
    ]
    if any(row["coolant_Re"] < 3500 for row in rows):
        parts += ["Для сечений с Re < 3500 применяют следующую зависимость.",
                  eq("Nu = 0,33Re^{0,5}Pr^{1/3}")]
    if any(row["coolant_Re"] >= 3500 for row in rows):
        parts += ["Для сечений с Re ≥ 3500 применяют следующую зависимость.",
                  eq("Nu = 0,023Re^{0,8}Pr^{0,4}")]
    return parts + [eq("α_{охл} = Nuλ/d_{г},   K_{охл} = λ^{0,6}(c_{p}/μ)^{0,4}")]


def _friction(result):
    if not result.coolant:
        return ["В этом варианте гидравлические потери не рассчитываются."]
    segments = [row for row in result.rows if row.get("coolant_segment_Re") not in ("", None)]
    parts = [
        eq("Δ = ε_{ш}/d_{г},   Re_{гр} = 560/Δ"),
        "εш — абсолютная шероховатость, ω — поправка на форму канала.",
    ]
    if result.passage_type == "annular":
        parts.append("Для кольцевого тракта ω = 1,5.")
    else:
        parts.append("Поправку ω интерполируют по отношению меньшей стороны канала к большей."
                     if result.passage_type == "rectangular"
                     else "Для поправки ω используют прямоугольник той же проходной площади и высоты, что и канал гофра.")
    if any(row["coolant_segment_Re"] < 3500 for row in segments):
        parts += ["На участках с Re < 3500 применяется формула", eq("ξ = 64ω/Re")]
    if any(row["coolant_segment_Re"] >= max(3500, row["coolant_segment_Re_limit"]) for row in segments):
        parts += ["При Re ≥ 3500 и Re ≥ Reгр применяется формула",
                  eq("ξ = ω/[2lg(3,7/Δ)]²")]
    transition = [row for row in segments if 3500 <= row["coolant_segment_Re"] < row["coolant_segment_Re_limit"]]
    if any(row["coolant_segment_relative_roughness"] >= .01 for row in transition):
        parts += ["В переходном режиме при Δ ≥ 0,01 применяется формула",
                  eq("ξ = 0,1ω(1,46Δ + 100/Re)^{0,25}")]
    if any(row["coolant_segment_relative_roughness"] < .01 for row in transition):
        parts += ["В переходном режиме при Δ < 0,01 применяется формула",
                  eq("ξ = 1,42ω/[lg(Re/Δ)]²")]
    return parts + [
        eq("Δp_{i} = ξ_{i}(Δs_{i}/d_{г,i})ρ_{i}u_{i}²/2"),
        eq("p_{i+1} = p_{i} − Δp_{i},   Δp_{Σ} = ΣΔp_{i}"),
        "Свойства и проходное сечение для потерь определяют в середине участка. "
        "Давление на входе задано в исходных данных.",
    ]


def _film(result):
    film = getattr(result, "film", None)
    if film is None:
        return []
    parts = [
        ("heading", "Завесное охлаждение"),
        f"Ввод в сечении № {film.injection_section} при x = {_number(film.injection_x_m, 4)} м. "
        f"Расход завесы {_number(film.mass_flow_kg_s)} кг/с, "
        f"остаток в тракте {_number(film.remaining_flow_kg_s)} кг/с. "
        f"Длина жидкой плёнки {_number(film.liquid_length_m * 1000, 1)} мм.",
    ]
    if film.stability is not None:
        parts += [eq("ṁ_{з} = ṁ_{т} f_{з}/100")]
    else:
        parts.append("Расход на завесу задан в кг/с в варианте с упрощённой моделью.")
    parts.append(eq("ṁ_{после} = ṁ_{до} − ṁ_{з}"))
    if film.stability is not None:
        parts += [
            eq("T_{ср} = (T_{н} + T_{s})/2,   Re_{з} = ṁ_{з}/(πDμ_{н})"),
            eq("η_{з} = η_{з}(Re_{з})"),
            eq("q_{пл} = α_{г,0}(T_{ог} − T_{s})"),
            eq("l_{ж} = η_{з}ṁ_{з}[c_{p,ср}(T_{s} − T_{н}) + Q]/(πDq_{пл})"),
            "Tн — температура охладителя при отборе, Ts — температура разрушения плёнки, Q — теплота перехода. "
            "αг,0 берётся из расчёта без завесы. Вязкость и теплоёмкость керосина определяются "
            "по приложению А.5 при давлении охладителя в сечении отбора. "
            "Устойчивость интерполируется по рис. 7 методики.",
            f"Число Рейнольдса плёнки {_number(film.film_reynolds, 0)}, коэффициент устойчивости {_number(film.stability, 3)}.",
        ]
        if film.property_temperature_note:
            parts.append(film.property_temperature_note)
        if stability_note := film.stability_range_note:
            parts.append(stability_note)
        if result.rows[film.injection_section - 1]["p_Pa"] > 4.02e6:
            parts.append(eq("T_{s} = 673 К,   Q = 0"))
        else:
            parts.append("Температура насыщения интерполируется в А.5.2, теплота испарения принята 343 кДж/кг.")
    else:
        parts += [
            eq("l_{ж} = η_{з}ṁ_{з}Δh/[πDα_{г,0}(T_{ог} − T_{s})]"),
            "ηз, Δh и Ts заданы в варианте.",
        ]
    parts.append("В пределах жидкой плёнки конвективный поток к стенке равен нулю.")
    parts.append(eq("q_{к,з} = 0,   q_{Σ} = q_{л}" if result.chamber_radiative_flux_w_m2 is not None
                    else "q_{к,з} = 0,   q_{Σ} = 0"))
    if film.gas_start_section is not None:
        gas_start = result.rows[film.gas_start_section - 1]
        alpha_at_start = gas_start["film_mixture_ratio"] / result.chamber.stoichiometric_ratio
        parts += [
            f"Конец жидкой плёнки отнесён к сечению № {film.liquid_end_section}. "
            f"Первое газовое сечение № {film.gas_start_section} при α = {_number(alpha_at_start, 3)}.",
            eq("ṁ_{ст} = ṁ_{т} f_{ст}/100"),
            eq("K′_{m} = K_{m,ст}/[1 + (1 + K_{m,ст})ṁ_{з}/ṁ_{ст}]"),
            eq("M = Kṁ_{ст}/ṁ_{з},   K_{m}(s) = K′_{m}[1 − exp(−M(s/H_{ст})²)]"),
            eq("α = K_{m}(s)/K_{m,стех}"),
            "s отсчитывается вдоль контура от расчётного конца плёнки. Hст — толщина пристенка. "
            "Газовый расчёт начинается в первом сечении при α ≥ 0,15, в котором RocketCEA даёт газ "
            "без конденсированной фазы.",
            eq("q_{к,з} = q_{к,0} S_{г,з}/S_{г,0}"),
            "Индекс 0 соответствует расчёту конвекции без завесы при той же температуре стенки.",
            eq("q_{к,з}(l) = q_{к,газ}l/l_{газ}"),
            "На переходе l отсчитывается от сечения конца жидкой плёнки. lгаз — расстояние от него "
            "до первого газового сечения, qк,газ — конвективный поток в этом сечении.",
        ]
    elif film.stability is None:
        parts += [
            eq("f_{см} = min(1, s/l_{восст}),   q_{к,з} = f_{см}q_{к,0}"),
            "За плёнкой конвекция линейно восстанавливается на заданной длине lвосст. "
            "s — осевое расстояние от конца плёнки.",
        ]
    return parts


def replace_calculation_text(body, result, config):
    text = CalculationText(body)
    cooling = config.get("cooling", {})
    limits = cooling.get("limits", {})
    operating = config["operating"]
    row = result.rows[0]
    text.replace(33, 34, "В отчёте приведены зависимости для выбранного варианта расчёта.")
    text.replace(37, 62,
                 "T — температура, К; p — давление, Па; ρ — плотность, кг/м³; u — скорость, м/с.",
                 "cₚ — удельная теплоёмкость, Дж/(кг·К); μ — динамическая вязкость, Па·с; "
                 "λ — теплопроводность, Вт/(м·К); α — коэффициент теплоотдачи, Вт/(м²·К).",
                 "q — плотность теплового потока, Вт/м²; ṁ — массовый расход, кг/с; R — газовая постоянная, Дж/(кг·К).",
                 "Re — число Рейнольдса; Pr — число Прандтля; Nu — число Нуссельта.")
    wall_limit = limits.get("wall_gas_max_k")
    text.replace(98, 99, f"Допустимая температура огневой стенки со стороны газа составляет {_number(wall_limit)} К."
                 if wall_limit is not None else "Предел температуры огневой стенки со стороны газа не задан.")
    pressure_limit = limits.get("pressure_loss_max_percent")
    text.replace(100, 101, f"Предел потерь давления составляет {_number(pressure_limit)} % от давления камеры."
                 if pressure_limit is not None else "Предел потерь давления в исходных данных не задан.")
    if operating.get("use_directive_core", True) and operating.get("core") is not None:
        text.insert(text.template[96], "Массовый расход топлива взят из заданных параметров ядра.")
    else:
        text.insert(text.template[96],
                    "Суммарный расход топлива определяют по тяге в пустоте и удельному импульсу RocketCEA в м/с.",
                    eq("ṁ_{т} = P_{п}/I_{уд,п}"))
    text.replace(113, 127,
                 "Размеры сечений определяются по контуру камеры. Суммы берутся по отрезкам контура внутри участка.",
                 eq("D_{отн} = D/d_{кр},   F = πD²/4,   F_{отн} = F/F_{кр}"),
                 eq("Δx_{i} = x_{i+1} − x_{i}"),
                 eq("Δs_{i} = Σ√[(x_{b} − x_{a})² + (r_{b} − r_{a})²]"),
                 eq("ΔA_{i} = Σπ(r_{a} + r_{b})√[(x_{b} − x_{a})² + (r_{b} − r_{a})²]"),
                 f"Сечение № {row['i']}. D/Dкр = {_number(row['D_over_D_throat'], 4)}, "
                 f"F = {_number(row['F_m2'], 5)} м².")
    text.replace(132, 133, "Тип охлаждающего тракта и его размеры заданы в исходных данных.")
    if result.passage_type:
        text.replace(138, 160, *_geometry(result.passage_type))
    else:
        text.replace(138, 160, "В этом варианте геометрия охлаждающего тракта не задана.")
    text.replace(173, 199, *_convection(config))
    text.replace(169, 170, "Плотность теплового потока на стенку определяют по конвективной и лучистой составляющим.")
    text.replace(203, 240, *_radiation(result))
    text.insert(text.template[246], *_film(result))
    text.replace(248, 249, "Теплоотдача и нагрев охладителя рассчитываются по сечениям охлаждающего тракта.")
    if result.thermal is None:
        text.replace(252, 263, "В этом варианте нагрев охладителя не рассчитывается.")
    else:
        parts = [
            "Индексы в формулах подогрева следуют за движением охладителя. "
            "Площадь участка определяется по контуру камеры.",
            eq("Q_{i} = ΔA_{i}(q_{Σ,i} + q_{Σ,i+1})/2"),
            eq("T_{охл,i+1} = T_{охл,i} + Q_{i}/(ṁ_{охл,i}c_{p,i})"),
        ]
        if row.get("convection_phi3_integral") == 0:
            parts += [
                "На первом участке у головки конвекцию интегрируют с весами для особенности x⁻⁰·¹⁵.",
                eq("w_{2} = 1/1,85,   w_{1} = 1/0,85 − w_{2}"),
                eq("Q_{1} = ΔA_{1}[w_{1}q_{к,1} + w_{2}q_{к,2} + (q_{л,1} + q_{л,2})/2]"
                   if result.chamber_radiative_flux_w_m2 is not None
                   else "Q_{1} = ΔA_{1}(w_{1}q_{к,1} + w_{2}q_{к,2})"),
            ]
        source = cooling.get("flow", {}).get("properties_source", "constant")
        if source == "constant":
            parts.append("Свойства охладителя заданы постоянными.")
        else:
            parts += [
                eq("T_{ср,i} = (T_{охл,i} + T_{охл,i+1})/2,   p_{ср,i} = (p_{i} + p_{i+1})/2"),
                "Свойства уточняются по температуре и, где применимо, по давлению "
                + ("библиотекой CoolProp." if source == "coolprop" else "по таблицам приложения А."),
                "В таблице 6 показано относительное изменение теплоёмкости между двумя последними итерациями.",
                eq("Δc_{p} = 100 |c_{p,пред} − c_{p,тек}|/c_{p,тек}"),
            ]
        text.replace(252, 263, *parts)
    text.replace(266, 271, *_heat_transfer(result, cooling.get("flow", {})))
    if result.coolant is not None and result.passage_type in {"rectangular", "corrugated"}:
        parts = ["Для коэффициента оребрения используют теплопроводность материала ребра λр."]
        if result.passage_type == "corrugated":
            parts.append(eq("h_{р} = (h − δ_{р})/sin(γ)"))
        else:
            parts.append("Для прямоугольного ребра hр равна высоте канала.")
        parts += [
            eq("ψ = h_{р}√[2α_{охл}/(λ_{р}δ_{р})],   E = tanh(ψ)/ψ"),
            eq("η_{р} = 1 + (2h_{р}E − δ_{р})/t,   α_{эфф} = η_{р}α_{охл}"),
        ]
        text.replace(274, 287, *parts)
    elif result.coolant is not None:
        text.replace(274, 287, "В гладком кольцевом тракте ηр = 1.", eq("α_{эфф} = α_{охл}"))
    else:
        text.replace(274, 287, "Коэффициент оребрения в этом варианте не рассчитывается.")
    if result.thermal is None:
        text.replace(297, 299, "В этом варианте температурный баланс стенки не рассчитывается.")
        text.replace(302, 305)
        text.replace(312, 315)
        text.replace(318, 320)
    else:
        text.replace(297, 299,
                     eq("q_{Σ} = q_{к} + q_{л}" if result.chamber_radiative_flux_w_m2 is not None else "q_{Σ} = q_{к}"),
                     eq("q_{Σ} = (T_{ст,г} − T_{охл})/(δ_{ст}/λ_{ст} + 1/α_{эфф})"))
        text.replace(302, 305, "Температуру огневой стенки определяют из теплового баланса. "
                     "Значения по основным сечениям приведены в таблице 7.")
        text.replace(312, 315, "Расчётные температуры охладителя и тепловые потоки приведены в таблице 8.")
        text.replace(318, 320, eq("T_{ст,охл} = T_{охл} + q_{Σ}/α_{эфф}"))
    text.replace(333, 342, *_friction(result))
    if result.coolant is not None:
        parts = [eq("δp_{вх} = 100Δp_{Σ}/p_{охл,вх}")]
        if any(check.unit == "%" for check in result.checks):
            parts += ["При проверке заданного предела используют давление камеры.",
                      eq("δp_{к} = 100Δp_{Σ}/p_{к}")]
        text.replace(347, 350, *parts)
    else:
        text.replace(347, 351)
