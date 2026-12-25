"""Desktop form for editing a Q.cold variant and running the calculation."""

import argparse
import copy
import math
import os
import subprocess
import sys
import tempfile
import tkinter as tk
import traceback
from collections.abc import MutableMapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event
from tkinter import filedialog, messagebox, ttk

import tomlkit

from sections.config import DEFAULT_NEAR_WALL_PROFILE, FILM_FIELDS, NEAR_WALL_PROFILES, validate_config
from sections.custom_components import component_card

DEFAULT_CONFIG = Path(__file__).with_name("variant.toml").resolve()
from horizon_ui import (BG, PANEL, EDGE, INK, MUTED, SELECTION,
                        ThermalSilk, Toast, TomlPresentation, configure_styles, set_icon,
                        style_preview_figure)
FONT = "Segoe UI" if sys.platform == "win32" else "DejaVu Sans"

DUAL_FEED_FLAG = "cooling.inlet.dual_feed"
SECOND_FEED_FIELDS = ("chamber_flow_share", "second_temperature_k", "second_pressure_pa")
COOLANT_LIMIT_FLAG = "cooling.limits.use_coolant_limit"
COOLANT_LIMIT_FIELD = "cooling.limits.coolant_max_k"
MANUAL_FIELDS = ("operating.mixture_ratio", "geometry.cylindrical_length_m")
NEAR_WALL_PATH = "cooling.near_wall_layer"
WALL_CP_FLAG = f"{NEAR_WALL_PATH}.equilibrium_wall_cp"
WALL_CP_FIELD = f"{NEAR_WALL_PATH}.cp_at_wall_j_kg_k"
FILM_FLAG = f"{NEAR_WALL_PATH}.film_enabled"
NEAR_WALL_OUTPUTS = {
    "mixture_ratio", "excess_oxidizer", "cp_gas_j_kg_k", "gas_constant_j_kg_k", "viscosity_pa_s",
}
NEAR_WALL_EXCESS = {"Горючее": "fuel", "Окислитель": "oxidizer"}

PASSAGES = {
    "Прямоугольные рёбра": "rectangular",
    "Гофрированная проставка": "corrugated",
    "Гладкий кольцевой тракт": "annular",
}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: type = float
    choices: dict | None = None
    default: str | bool = ""
    required: bool = True
    scale: float = 1.0

    def display(self, value):
        if self.kind is bool:
            return value
        if self.choices:
            return next((caption for caption, stored in self.choices.items() if stored == value), value)
        if self.scale != 1.0:
            return str(value / self.scale)
        return str(value)

    def parse(self, text):
        if self.kind is bool:
            return text
        value = text.strip()
        if self.choices:
            if value not in self.choices:
                raise ValueError("Выбери значение из списка.")
            return self.choices[value]
        if self.kind is str:
            if self.required and not value:
                raise ValueError(f"Заполни поле «{self.label}».")
            return value
        if not value and not self.required:
            return None
        try:
            number = self.kind(value.replace(",", "."))
            if self.scale != 1.0:
                number *= self.scale
            if math.isfinite(number):
                return number
        except (ValueError, OverflowError):
            pass
        expected = "целое число" if self.kind is int else "число"
        raise ValueError(f"В поле «{self.label}» требуется {expected}.")


FORM = (
    ("Двигатель", (
        ("Основные данные", "operating", (
            Field("fuel", "Горючее", str),
            Field("oxidizer", "Окислитель", str),
            Field("vacuum_thrust_n", "Тяга в пустоте P_п, Н"),
            Field("chamber_pressure_pa", "Давление в камере p_кс, МПа", scale=1e6),
            Field("exit_pressure_pa", "Давление на срезе pₐ, МПа", scale=1e6),
            Field("mixture_ratio", "Фиксированное K_m (по желанию)", required=False),
        )),
    )),
    ("Камера и сетка", (
        ("Геометрия камеры", "geometry", (
            Field("chamber_area_ratio", "Отношение площадей F_кс/F_кр"),
            Field("characteristic_length_m", "Характеристическая длина L*, м", required=False),
            Field("cylindrical_length_m", "Длина цилиндрического участка без сужения, м", required=False),
            Field("chamber_rounding_ratio", "Радиус скругления R_вх/r_кс"),
            Field("throat_rounding_ratio", "Радиус скругления R_кр/r_кр"),
            Field("conical_contraction", "Коническая вставка", choices={"Да": True, "Нет": False}),
            Field("contraction_angle_deg", "Угол входа β_вх, °"),
            Field("exit_angle_deg", "Угол выхода βₐ, °"),
        )),
        ("Сгущение сетки", "mesh", (
            Field("base_step_m", "Базовый шаг Δx, м"),
            Field("growth_ratio", "Коэффициент роста шага сетки"),
            Field("throat_layers", "Число шагов сгущения", int),
        )),
    )),
    ("Охлаждение", (
        ("Геометрия тракта", "cooling", (
            Field("passage_type", "Тип тракта", choices=PASSAGES, default="Прямоугольные рёбра"),
            Field("wall_mm", "Толщина огневой стенки δ_ст, мм"),
            Field("outer_wall_mm", "Толщина наружной стенки, мм", required=False),
            Field("channel_height_mm", "Высота канала или зазора h, мм"),
            Field("rib_thickness_mm", "Толщина ребра или листа δ_р, мм"),
            Field("throat_min_pitch_mm", "Шаг в критическом сечении t_N,min, мм"),
            Field("max_pitch_mm", "Предельный шаг t_N,max, мм"),
            Field("corrugation_angle_deg", "Поперечный угол гофра γ_гоф, °"),
        )),
        ("Подача охладителя", "cooling.inlet", (
            Field("dual_feed", "Двойная подача · головка и начало сужения", bool, default=False),
            Field("at", "Место одиночной подачи", choices={"Срез · противоток": "срез", "Головка · прямоток": "головка"}),
            Field("temperature_k", "Температура подачи T_охл,вх, К"),
            Field("pressure_pa", "Давление подачи p_охл,вх, МПа", scale=1e6),
            Field("chamber_flow_share", "Доля расхода в камеру", default="0.3"),
            Field("second_temperature_k", "Температура второй подачи, К", required=False),
            Field("second_pressure_pa", "Давление второй подачи, МПа", scale=1e6, required=False),
        )),
        ("Охладитель", "cooling.flow", (
            Field("component", "Компонент", choices={"Горючее": "fuel", "Окислитель": "oxidizer"}, default="Горючее"),
            Field("component_flow_fraction", "Доля расхода ṁ_охл/ṁ_комп", default="1.0"),
            Field("coolant_mass_flow_kg_s", "Расход охладителя, кг/с", required=False),
            Field("properties_source", "Источник свойств",
                  choices={"Приложение А": "appendix_a", "Постоянные значения": "constant", "CoolProp": "coolprop"},
                  default="Постоянные значения"),
            Field("rib_conductivity_w_m_k", "Теплопроводность рёбер λ_р, Вт/(м·К)"),
            Field("roughness_mm", "Абсолютная шероховатость Δ, мм"),
        )),
    )),
    ("Теплообмен", (
        ("Стенка", "cooling.thermal", (
            Field("convection_model", "Формула конвекции",
                  choices={"(4.4) · местная": "4.4", "(4.2) · интегральная": "4.2"}, default="(4.4) · местная"),
            Field("wall_conductivity_w_m_k", "Теплопроводность стенки λ_ст, Вт/(м·К)"),
        )),
        ("Пристеночный слой", NEAR_WALL_PATH, (
            Field("profile", "Модель пристенка", str,
                  choices={label: key for key, label in NEAR_WALL_PROFILES.items()},
                  default=NEAR_WALL_PROFILES[DEFAULT_NEAR_WALL_PROFILE]),
            Field("temperature_k", "Температура торможения T_0г, К"),
            Field("prandtl", "Число Прандтля Pr"),
            Field("nonisobaric_factor", "Коэффициент неизобаричности ε_неиз"),
            Field("equilibrium_wall_cp", "Равновесная теплоёмкость у стенки · RocketCEA", bool, default=False),
            Field("cp_at_wall_j_kg_k", "Теплоёмкость у стенки c_p,г.ст, Дж/(кг·К)", required=False),
            Field("mixture_ratio", "Массовое отношение K_m,ст"),
            Field("excess_oxidizer", "Коэффициент избытка α_ок,ст"),
            Field("cp_gas_j_kg_k", "Теплоёмкость газа c_p,г, Дж/(кг·К)"),
            Field("gas_constant_j_kg_k", "Газовая постоянная R_г, Дж/(кг·К)"),
            Field("viscosity_pa_s", "Динамическая вязкость μ_г, Па·с"),
        )),
        ("Жидкая завеса", NEAR_WALL_PATH, (
            Field("film_enabled", "Включить завесу", bool, default=False),
            Field("film_section", "Номер сечения ввода · пусто для автовыбора", int, required=False),
            Field("film_propellant_percent", "Расход на завесу, % от общего расхода", required=False),
        )),
        ("Излучение", "radiation", (
            Field("wall_emissivity", "Степень черноты стенки ε_ст"),
            Field("equivalent_path_m", "Эквивалентная длина луча l_э, м"),
            Field("layer_transmission", "Ослабление излучения слоем φ"),
            Field("head_transition_m", "Координата конца перехода x, м"),
        )),
    )),
    ("Пределы и файлы", (
        ("Допустимые значения", "cooling.limits", (
            Field("wall_gas_max_k", "Предел горячей стенки T_ст.г.доп, К"),
            Field("wall_coolant_max_k", "Предел холодной стенки T_ст.охл.доп, К"),
            Field("use_coolant_limit", "Использовать заданный предел охладителя", bool, default=False),
            Field("coolant_max_k", "Предел охладителя T_охл.доп, К", required=False),
            Field("pressure_loss_max_percent", "Допустимые потери Δp_доп, %"),
        )),
        ("Имена отчётов", "files", (
            Field("output", "Таблица сечений · CSV", str),
            Field("excel_report", "Отчёт · XLSX", str, required=False),
            Field("mesh_plot", "График сетки · PNG", str, required=False),
        )),
    )),
)


CORE_OUTPUTS = (
    ("temperature_k", "Температура ядра T_кс, К", ".2f"),
    ("stoichiometric_ratio", "Стехиометрическое K_m,стех", ".4f"),
    ("excess_oxidizer", "Коэффициент избытка α_ок", ".4f"),
    ("mixture_ratio", "Массовое отношение K_m (O/F)", ".4f"),
    ("mass_flow_kg_s", "Расход топлива ṁ_т, кг/с", ".2f"),
    ("gamma", "Показатель адиабаты k", ".4f"),
)

def table_at(document, path):
    table = document
    for part in path.split("."):
        if part not in table:
            return None
        table = table[part]
    return table


def run_desktop_calculation(config, *, output_dir, config_path, on_kerosene_extrapolation=None):
    # Load the native calculation libraries only after the window can report failures.
    from calculation import run_calculation

    files = dict(config["files"])
    files.pop("word_report", None)
    return run_calculation(
        dict(config, files=files), output_dir=output_dir, config_path=config_path,
        on_kerosene_extrapolation=on_kerosene_extrapolation,
    )


def write_calculation_error():
    directory = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Q.cold"
    path = directory / "calculation-error.log"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        path.write_text(traceback.format_exc(), encoding="utf-8")
    except OSError:
        return None
    return path


def parse_desktop_variant(text):
    document = tomlkit.parse(text)
    operating = document.get("operating")
    if isinstance(operating, MutableMapping):
        operating.pop("mixture_ratio_bounds", None)
    validate_config(document.unwrap())
    return document


def load_variant(path):
    return parse_desktop_variant(path.read_text(encoding="utf-8-sig"))


def geometry_preview(config):
    from calculation import preview_geometry

    return preview_geometry(config)


def save_variant(document, path):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(tomlkit.dumps(document))
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class DesktopApp:
    def __init__(self, root, source_path=DEFAULT_CONFIG):
        self.root = root
        self.source_path = source_path.resolve()
        self.document = load_variant(self.source_path)
        self.saved_text = tomlkit.dumps(self.document)
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.calculation_warnings = SimpleQueue()
        self.warning_acknowledged = Event()
        self.job = None
        self.preview_job = False
        self.propellants = self.load_propellants()
        self.core_values = {key: tk.StringVar(value="—") for key, _, _ in CORE_OUTPUTS}
        self.busy_buttons = []
        self.near_wall_excess = tk.StringVar(value="Горючее")
        self.plot_canvas = None
        self.passage_frame = None
        self.passage_canvas = None
        self.geometry_is_current = False
        self.title = tk.StringVar()
        self.folder = tk.StringVar(value=str(self.source_path.parent))
        self.status = tk.StringVar(value="Готово к расчёту")
        self.result = None
        self.result_cards = {}
        self.report_buttons = {}
        self.word_export_path = None
        self.fields = {}
        self.form_tabs = []
        root.title("Q.cold — охлаждение камеры")
        root.geometry("1100x760")
        root.minsize(890, 620)
        root.configure(background=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.configure_styles()
        set_icon(root)
        self.build_window()
        self.populate()

    @staticmethod
    def load_propellants():
        try:
            from rocketcea.input_cards import fuelCards, oxCards
        except ImportError:
            return {}
        return {"operating.fuel": sorted(fuelCards, key=str.casefold),
                "operating.oxidizer": sorted(oxCards, key=str.casefold)}

    def configure_styles(self):
        configure_styles(self.root, FONT)

    def build_window(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)
        self.focus_mode = False
        self.compact_dock = False
        self.ui_running = False
        self.geometry_panes = None
        self.geometry_inputs = None
        self.geometry_sash = None
        self.toast = Toast(self.root, FONT)
        self.header = ttk.Frame(self.root, padding=(20, 12))
        self.header.grid(row=0, column=0, sticky="ew")
        ttk.Label(self.header, image=self.root._horizon_icon).pack(side="left", padx=(0, 9))
        ttk.Label(self.header, text="Q.cold", font=(FONT, 22, "bold")).pack(side="left")
        self.run_button = ttk.Button(self.header, text="Рассчитать", style="Accent.TButton",
                                     command=self.start_calculation)
        self.run_button.pack(side="right")
        ttk.Button(self.header, text="Focus · F11", command=self.toggle_focus).pack(side="right", padx=6)
        ttk.Button(self.header, text="Команды", command=self.open_commands).pack(side="right")
        self.file_commands = (
            ("Открыть вариант…", self.open_variant),
            ("Сохранить вариант как…", self.save_current),
            ("Сохранить параметры последнего расчёта…", self.save_result_variant),
            ("Редактор TOML…", self.edit_toml),
        )
        self.file_button = ttk.Menubutton(self.header, textvariable=self.title, width=24)
        file_menu = tk.Menu(self.file_button, tearoff=False, background=PANEL, foreground=INK,
                            activebackground=SELECTION, activeforeground=INK)
        for label, command in self.file_commands:
            file_menu.add_command(label=label, command=command)
        self.file_button.configure(menu=file_menu)
        self.file_button.pack(side="right", padx=6)

        self.destination = ttk.Frame(self.root, padding=(22, 6))
        self.destination.grid(row=1, column=0, sticky="ew")
        self.destination.grid_remove()
        self.destination_open = False
        ttk.Label(self.destination, text="Папка отчётов").pack(side="left")
        ttk.Entry(self.destination, textvariable=self.folder).pack(side="left", fill="x", expand=True, padx=8)
        ttk.Button(self.destination, text="Выбрать…", command=self.choose_folder).pack(side="right")

        self.workspace = ttk.Frame(self.root)
        self.workspace.grid(row=2, column=0, sticky="nsew", padx=15)
        self.section_title = tk.StringVar(value="Двигатель")
        self.workspace_header = ttk.Label(self.workspace, textvariable=self.section_title,
                                          font=(FONT, 18, "bold"), padding=(12, 8, 12, 2))
        self.workspace_header.pack(anchor="w")
        self.notebook = ttk.Notebook(self.workspace, style="Horizon.TNotebook")
        self.notebook.pack(fill="both", expand=True)
        for label, groups in FORM:
            tab = ttk.Frame(self.notebook)
            self.notebook.add(tab, text=label)
            page = tab
            one_column = label == "Камера и сетка"
            if one_column:
                panes = ttk.Panedwindow(tab, orient="horizontal")
                panes.pack(fill="both", expand=True)
                inputs = ttk.Frame(panes, width=285)
                self.geometry_panes, self.geometry_inputs = panes, inputs
                plot_column = ttk.Frame(panes, padding=(12, 6, 0, 0))
                panes.add(inputs, weight=0)
                panes.add(plot_column, weight=1)
                plot_header = ttk.Frame(plot_column)
                plot_header.pack(fill="x", pady=(1, 10))
                ttk.Label(plot_header, text=label, font=(FONT, 24, "bold")).pack(side="left")
                self.geometry_button = ttk.Button(plot_header, text="Построить геометрию",
                                                  command=self.start_geometry_preview)
                self.geometry_button.pack(side="right")
                self.plot_frame = ttk.Frame(plot_column, style="Plot.TFrame")
                self.plot_frame.pack(fill="both", expand=True)
                ttk.Label(self.plot_frame, text="Продольный вид", style="Plot.TLabel",
                          padding=(12, 8)).pack(anchor="w")
                ttk.Separator(self.plot_frame).pack(fill="x")
                self.plot_controls = tk.Frame(self.plot_frame, name="qcold_plot_toolbar", background=PANEL)
                for resource, color in (("background", PANEL), ("foreground", INK),
                                        ("activeBackground", SELECTION), ("activeForeground", INK),
                                        ("selectColor", SELECTION), ("highlightBackground", EDGE),
                                        ("highlightColor", INK)):
                    self.root.option_add(f"*qcold_plot_toolbar*{resource}", color)
                self.plot_notice = ttk.Label(self.plot_frame, text="Постройте геометрию для предпросмотра",
                                             style="Plot.TLabel", anchor="center")
                tab = inputs
            self.form_tabs.append((page, tab, groups, one_column))
        self.results = ttk.Frame(self.notebook, padding=16)
        self.notebook.add(self.results, text="Результаты")
        self.build_results()

        self.footer = ttk.Frame(self.root, padding=(14, 2, 14, 10))
        self.footer.grid(row=3, column=0, sticky="ew")
        self.indicator = ThermalSilk(self.footer)
        self.status_row = ttk.Frame(self.footer)
        ttk.Label(self.status_row, textvariable=self.status, foreground=MUTED,
                  wraplength=680, anchor="w").pack(side="left", expand=True, fill="x", pady=3)
        self.focus_exit = ttk.Button(self.status_row, text="Выйти из Focus · Esc", command=self.toggle_focus)
        self.reports_button = ttk.Button(self.status_row, text="Папка отчётов",
                                         command=self.toggle_destination)
        self.reports_button.pack(side="right")
        self.dock = ttk.Frame(self.footer, style="Dock.TFrame", padding=5)
        self.dock.pack(anchor="center")
        self.status_row.pack(fill="x")
        self.dock_labels = [label for label, _ in FORM]+["Результаты"]
        self.dock_buttons = []
        for i, label in enumerate(self.dock_labels):
            button = ttk.Button(self.dock, text=label, style="Dock.TButton",
                                command=lambda i=i: self.notebook.select(i))
            button.pack(side="left", padx=2)
            self.dock_buttons.append(button)
        self.notebook.bind("<<NotebookTabChanged>>", self.update_dock)
        self.update_dock()
        self.root.bind("<F11>", self.toggle_focus)
        self.root.bind("<Escape>", self.exit_focus)
        self.root.bind("<Control-k>", self.open_commands)
        self.status.trace_add("write", self.status_notice)

    def update_dock(self, _=None):
        if not self.notebook.select():
            return
        active = self.notebook.index(self.notebook.select())
        self.section_title.set(self.dock_labels[active])
        if active == 1 or self.focus_mode:
            self.workspace_header.pack_forget()
        else:
            self.workspace_header.pack(before=self.notebook, anchor="w")
        self.update_focus_geometry()
        for i, button in enumerate(self.dock_buttons):
            button.configure(style="Selected.Dock.TButton" if i == active else "Dock.TButton")

    def toggle_compact(self):
        self.compact_dock = not self.compact_dock
        for i, button in enumerate(self.dock_buttons):
            button.configure(text=f"{i+1:02d}" if self.compact_dock else self.dock_labels[i])

    def toggle_destination(self):
        self.destination_open = not self.destination_open
        if self.destination_open and self.focus_mode:
            self.toggle_focus()
        if self.destination_open and not self.focus_mode:
            self.destination.grid()
        else:
            self.destination.grid_remove()

    def toggle_focus(self, _=None):
        self.focus_mode = not self.focus_mode
        if self.focus_mode:
            for widget in (self.header, self.destination):
                widget.grid_remove()
            self.dock.pack_forget()
            self.reports_button.pack_forget()
            self.focus_exit.pack(side="right")
        else:
            self.header.grid()
            if self.destination_open:
                self.destination.grid()
            self.focus_exit.pack_forget()
            self.reports_button.pack(side="right")
            self.dock.pack(before=self.status_row, anchor="center")
        self.update_dock()
        return "break"

    def update_focus_geometry(self):
        panes, inputs = self.geometry_panes, self.geometry_inputs
        if panes is None:
            return
        present = str(inputs) in panes.panes()
        should_hide = self.focus_mode and self.notebook.index(self.notebook.select()) == 1
        if should_hide and present:
            self.geometry_sash = panes.sashpos(0)
            panes.forget(inputs)
        elif not should_hide and not present:
            panes.insert(0, inputs, weight=0)
            if self.geometry_sash is not None:
                panes.sashpos(0, self.geometry_sash)

    def exit_focus(self, _=None):
        if self.focus_mode and self.root.grab_current() is None:
            return self.toggle_focus()

    def open_commands(self, _=None):
        if self.root.grab_current() is not None:
            return "break"
        dialog = tk.Toplevel(self.root)
        dialog.title("Команды · Q.cold")
        dialog.transient(self.root)
        dialog.geometry("440x370")
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=14)
        frame.pack(fill="both", expand=True)
        query = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=query)
        entry.pack(fill="x", pady=(0, 9))
        choices = tk.Listbox(frame, bg=PANEL, fg=INK, selectbackground=SELECTION,
                             selectforeground=INK, font=(FONT,10), highlightthickness=0, bd=0)
        choices.pack(fill="both", expand=True)
        commands = list(self.file_commands) if not self.ui_running else []
        commands += [(self.run_button.cget("text"), self.run_button.invoke),
                    ("Папка отчётов", self.toggle_destination),
                    ("Режим Focus", self.toggle_focus),
                    ("Компактный док", self.toggle_compact)]
        commands += [(name, lambda i=i: self.notebook.select(i)) for i,name in enumerate(self.dock_labels)]
        visible = []
        def refresh(*_):
            visible[:] = [item for item in commands if query.get().casefold() in item[0].casefold()]
            choices.delete(0, "end")
            for name, _ in visible:
                choices.insert("end", name)
            if visible:
                choices.selection_set(0)
        def run(_=None):
            selected = choices.curselection()
            if selected:
                callback = visible[selected[0]][1]
                dialog.destroy()
                callback()
        def down(_):
            choices.focus_set()
            return "break"
        query.trace_add("write", refresh)
        entry.bind("<Down>", down)
        entry.bind("<Return>", run)
        choices.bind("<Return>", run)
        choices.bind("<Double-Button-1>", run)
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        refresh()
        entry.focus_set()
        return "break"

    def status_notice(self, *_):
        text = self.status.get()
        if text.startswith(("Сохранён вариант", "Отчёт Word сохранён", "Расчёт завершён", "Настройки TOML применены",
                            "Геометрия построена", "Свойства пристеночного газа рассчитаны")):
            self.toast.show(text)
        elif text.startswith("Открыт вариант"):
            self.toast.show(text, "info")
        elif text.startswith("Давления подачи недостаточно"):
            self.toast.show(text, "warn")

    def build_results(self):
        cards = ttk.Frame(self.results)
        cards.pack(fill="x", pady=(0, 14))
        for index, (key, label) in enumerate((
            ("sections", "Сечения"),
            ("wall", "Макс. температура стенки"),
            ("outlet", "Охладитель на выходе"),
            ("loss", "Потери давления"),
        )):
            card = tk.Frame(cards, background=PANEL, padx=12, pady=9)
            card.grid(row=0, column=index, padx=(0, 8), sticky="nsew")
            cards.columnconfigure(index, weight=1, uniform="cards")
            caption = tk.Label(card, text=label, font=(FONT, 9), bg=PANEL, fg=MUTED)
            caption.pack(anchor="w")
            if key == "outlet":
                self.outlet_caption = caption
            value = tk.StringVar(value="—")
            self.result_cards[key] = value
            tk.Label(card, textvariable=value, font=(FONT, 17, "bold"), bg=PANEL, fg=INK).pack(anchor="w")

        self.circuit_lines = ttk.Label(self.results, justify="left")
        self.extrapolation_details = ttk.Label(self.results, justify="left", foreground="#efadb2")
        self.results.bind("<Configure>", lambda event: self.extrapolation_details.configure(
            wraplength=max(1, event.width - 24)
        ), add="+")
        columns = ("name", "value", "limit", "section", "status")
        self.checks = ttk.Treeview(self.results, columns=columns, show="headings", height=7)
        for column, title, width in zip(columns, (
            "Показатель", "Расчёт", "Предел", "Сечение", "Результат",
        ), (330, 100, 100, 75, 145)):
            self.checks.heading(column, text=title)
            self.checks.column(column, width=width, stretch=(column == "name"), anchor="w")
        self.checks.tag_configure("warn", foreground="#efadb2", background="#3b2328")
        self.checks.pack(fill="both", expand=True)
        actions = ttk.Frame(self.results, padding=(0, 12, 0, 0))
        actions.pack(fill="x")
        self.create_word_button = ttk.Button(actions, text="Создать отчёт Word…", state="disabled",
                                             command=self.create_word_report)
        self.create_word_button.pack(side="left", padx=(0, 8))
        for key, label in (("excel_path", "Открыть Excel"), ("word_path", "Открыть Word"), ("csv_path", "Открыть CSV"),
                           ("mesh_plot_path", "Открыть график сетки")):
            button = ttk.Button(actions, text=label, state="disabled", command=lambda name=key: self.open_report(name))
            button.pack(side="left", padx=(0, 8))
            self.report_buttons[key] = button

    def populate(self):
        self.title.set(self.source_path.name)
        self.fields.clear()
        self.manual_fields = {}
        self.busy_buttons[:] = [self.geometry_button]
        for value in self.core_values.values():
            value.set("—")
        self.reset_geometry_plot()
        self.passage_frame = None
        self.passage_canvas = None
        self.film_readout = None
        for page, tab, groups, one_column in self.form_tabs:
            for child in tab.winfo_children():
                child.destroy()
            canvas = tk.Canvas(tab, background=BG, highlightthickness=0)
            if one_column:
                canvas.configure(width=270)
            scrollbar = ttk.Scrollbar(tab, orient="vertical", command=canvas.yview)
            scrollbar.pack(side="right", fill="y")
            canvas.pack(side="left", fill="both", expand=True)
            canvas.configure(yscrollcommand=scrollbar.set)
            form = ttk.Frame(canvas, padding=(12, 14, 12, 12))
            form.columnconfigure(0 if one_column else (0, 1), weight=1, uniform="groups")
            window = canvas.create_window((0, 0), window=form, anchor="nw")
            form.bind("<Configure>", lambda event, view=canvas: view.configure(scrollregion=view.bbox("all")))
            canvas.bind("<Configure>", lambda event, view=canvas, item=window:
                        view.itemconfigure(item, width=event.width))
            columns = [ttk.Frame(form) for _ in range(1 if one_column else 2)]
            for index, column in enumerate(columns):
                column.grid(row=0, column=index, sticky="new", padx=7)
            column_rows = [0] * len(columns)
            for heading, path, fields in groups:
                table = table_at(self.document, path)
                if table is None or (path == "mesh" and table.get("method") != "graded"):
                    continue
                index = min(range(len(columns)), key=column_rows.__getitem__)
                group = ttk.LabelFrame(columns[index], text=heading, style="Section.TLabelframe", padding=12)
                group.pack(fill="x", pady=(0, 12))
                group.columnconfigure(1, weight=1)
                column_rows[index] += len(fields) + 1
                for row, field in enumerate(fields):
                    value = table.get(field.key)
                    if path == "cooling.flow" and field.key == "component":
                        field = replace(field, choices={**field.choices, **self.coolant_choices(table)})
                    initial = field.display(value) if value is not None else field.default
                    if path == "cooling.flow" and field.key == "component_flow_fraction" and value is None:
                        initial = str(table.get("fuel_flow_fraction", 1.0))
                    variable_type = tk.BooleanVar if field.kind is bool else tk.StringVar
                    variable = variable_type(value=initial)
                    label = ttk.Label(group, text=field.label, style="Form.TLabel",
                                      wraplength=144 if one_column else 205)
                    label.grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
                    key = f"{path}.{field.key}"
                    choices = list(field.choices) if field.choices else None
                    if path == "operating" and field.key in ("fuel", "oxidizer"):
                        choices = self.component_choices(key)
                    if field.kind is bool:
                        widget = ttk.Checkbutton(group, variable=variable, style="Form.TCheckbutton")
                    elif path == NEAR_WALL_PATH and field.key in NEAR_WALL_OUTPUTS:
                        widget = ttk.Label(group, textvariable=variable, style="Form.TLabel")
                    elif choices:
                        widget = ttk.Combobox(group, textvariable=variable, values=choices,
                                              state="readonly", width=8 if one_column else 16)
                    else:
                        widget = ttk.Entry(group, textvariable=variable, width=8 if one_column else 16)
                    widget.grid(row=row, column=1, sticky="ew", pady=4)
                    self.fields[key] = (field, variable, initial, widget, page, label)
                    if key in MANUAL_FIELDS:
                        enabled = tk.BooleanVar(value=value is not None)
                        toggle = ttk.Checkbutton(group, variable=enabled, style="Form.TCheckbutton")
                        toggle.grid(row=row, column=2, padx=(6, 0))
                        self.manual_fields[key] = enabled, toggle
                        enabled.trace_add("write", self.refresh_manual_fields)
                        enabled.trace_add("write", self.invalidate_geometry)
                    if path in ("operating", "geometry", "mesh", "cooling", "cooling.inlet"):
                        variable.trace_add("write", self.invalidate_geometry)
                    if path == "cooling" and field.key == "passage_type":
                        variable.trace_add("write", self.refresh_passage)
                if path == "cooling":
                    button = ttk.Button(group, text="Построить сечение тракта", command=self.start_geometry_preview)
                    button.grid(row=len(fields), columnspan=2, sticky="w", pady=(8, 0))
                    self.busy_buttons.append(button)
                    self.passage_frame = ttk.Frame(group)
                    self.passage_frame.grid(row=len(fields) + 1, columnspan=2, sticky="ew")
                if path == "operating":
                    buttons = ttk.Frame(group)
                    buttons.grid(row=len(fields), columnspan=2, sticky="w", pady=(8, 0))
                    for role, title in (("fuel", "Своё горючее…"), ("oxidizer", "Свой окислитель…")):
                        button = ttk.Button(buttons, text=title, command=lambda role=role: self.edit_component(role))
                        button.pack(side="left", padx=(0, 6))
                        self.busy_buttons.append(button)
                if path == NEAR_WALL_PATH and fields[0].key == "film_enabled":
                    self.film_readout = tk.StringVar()
                    ttk.Label(group, textvariable=self.film_readout, wraplength=310,
                              style="Form.TLabel").grid(row=len(fields), columnspan=2, sticky="w", pady=(8, 0))
                    self.film_reset_location = ttk.Button(group, text="Сбросить координату из TOML",
                                                          command=self.reset_film_location)
                    self.film_reset_location.grid(row=len(fields) + 1, columnspan=2, sticky="w")
                    for key in ("film_enabled", *FILM_FIELDS):
                        self.fields[f"{NEAR_WALL_PATH}.{key}"][1].trace_add("write", self.refresh_film_controls)
                    self.refresh_film_controls()
                elif path == NEAR_WALL_PATH:
                    self.build_near_wall_controls(group, len(fields))
                    self.fields[WALL_CP_FLAG][1].trace_add("write", self.refresh_wall_cp)
                    self.refresh_wall_cp()
                if path == "cooling.flow":
                    button = ttk.Button(group, text="Задать постоянные свойства…",
                                        command=self.edit_coolant_properties)
                    button.grid(row=len(fields), columnspan=2, sticky="w", pady=(8, 0))
                    self.busy_buttons.append(button)
                if path == "cooling.inlet":
                    self.fields[DUAL_FEED_FLAG][1].trace_add("write", self.refresh_dual_feed)
                    self.refresh_dual_feed()
                if path == "cooling.limits":
                    self.fields[COOLANT_LIMIT_FLAG][1].trace_add("write", self.refresh_coolant_limit)
                    self.refresh_coolant_limit()
            if groups[0][1] == "operating":
                self.build_core_readout(columns[1])
        self.refresh_passage()
        self.refresh_manual_fields()
        if "cooling.flow.properties_source" in self.fields:
            for key in ("operating.fuel", "operating.oxidizer", "cooling.flow.component"):
                self.fields[key][1].trace_add("write", self.refresh_property_sources)
            self.refresh_property_sources()

    def coolant_choices(self, flow):
        from sections.coolant_flow import APPENDIX_COOLANTS, COOLANT_NAMES, constant_coolant_properties

        config = flow.unwrap()
        definitions = self.document["operating"].get("custom_components", {})
        names = {name for name in APPENDIX_COOLANTS if name not in definitions}
        names.update(name for name in config.get("properties", {})
                     if constant_coolant_properties(config, name, name in definitions))
        current = config.get("component", "")
        if current.casefold() in COOLANT_NAMES and current not in definitions:
            names.add(current)
        return {f"{name} · отдельный охладитель": name
                for name in sorted(names - {"fuel", "oxidizer"}, key=str.casefold)}

    def selected_coolant(self):
        field, selection, *_ = self.fields["cooling.flow.component"]
        component = field.choices.get(selection.get(), selection.get())
        if component in ("fuel", "oxidizer"):
            return component, self.fields[f"operating.{component}"][1].get().strip()
        return component, component

    def refresh_property_sources(self, *_):
        from sections.coolant_flow import COOLANT_NAMES, constant_coolant_properties, coolprop_fluid

        field, selection, _, widget, *_ = self.fields["cooling.flow.properties_source"]
        component, name = self.selected_coolant()
        propellant = component in ("fuel", "oxidizer")
        for key, visible in (("component_flow_fraction", propellant), ("coolant_mass_flow_kg_s", not propellant)):
            _, _, _, entry, _, label = self.fields[f"cooling.flow.{key}"]
            for element in (entry, label):
                if visible:
                    element.grid()
                else:
                    element.grid_remove()
        definitions = self.document["operating"].get("custom_components", {})
        flow = table_at(self.document, "cooling.flow").unwrap()
        available = {
            "appendix_a": propellant or (name not in definitions and name.casefold() in COOLANT_NAMES),
            "constant": propellant or constant_coolant_properties(flow, name, name in definitions) is not None,
            "coolprop": bool(coolprop_fluid(name, definitions)),
        }
        choices = [label for label, code in field.choices.items() if available[code]]
        widget.configure(values=choices)
        if choices and selection.get() not in choices:
            selection.set("Постоянные значения" if propellant else choices[0])

    def build_near_wall_controls(self, group, row):
        layer = table_at(self.document, NEAR_WALL_PATH)
        excess = layer.get("excess_component", "fuel")
        self.near_wall_excess.set(next(label for label, component in NEAR_WALL_EXCESS.items()
                                       if component == excess))
        ttk.Label(group, text="Компонент в избытке", style="Form.TLabel").grid(
            row=row, column=0, sticky="w", pady=4,
        )
        self.near_wall_choice = ttk.Combobox(
            group, textvariable=self.near_wall_excess, values=list(NEAR_WALL_EXCESS),
            state="readonly", width=16,
        )
        self.near_wall_choice.grid(row=row, column=1, sticky="ew", pady=4)
        button = ttk.Button(group, text="Заполнить из RocketCEA", command=self.start_near_wall_calculation)
        button.grid(row=row + 1, columnspan=2, sticky="w", pady=(8, 0))
        self.busy_buttons.append(button)

    def start_near_wall_calculation(self):
        from sections.near_wall_cea import calculate_near_wall_properties

        keys = (
            "operating.fuel", "operating.oxidizer", "operating.chamber_pressure_pa",
            f"{NEAR_WALL_PATH}.temperature_k",
        )
        try:
            values = [self.fields[key][0].parse(self.fields[key][1].get()) for key in keys]
        except ValueError as error:
            self.show_error(error)
            return
        fuel, oxidizer, pressure, temperature = values
        operating = {
            "fuel": fuel, "oxidizer": oxidizer, "chamber_pressure_pa": pressure,
            "custom_components": self.document["operating"].unwrap().get("custom_components"),
        }
        excess = NEAR_WALL_EXCESS[self.near_wall_excess.get()]
        inputs = [self.fields[key][3] for key in keys]
        inputs.append(self.near_wall_choice)
        states = [(widget, widget.cget("state")) for widget in inputs]
        for widget, _ in states:
            widget.configure(state="disabled")
        self.set_running(True)
        self.status.set("Расчёт свойств пристеночного газа…")
        self.job = self.executor.submit(calculate_near_wall_properties, operating, temperature, excess)
        self.root.after(70, self.poll_near_wall_calculation, states)

    def poll_near_wall_calculation(self, states):
        if not self.job.done():
            self.root.after(70, self.poll_near_wall_calculation, states)
            return
        self.set_running(False)
        for widget, state in states:
            widget.configure(state=state)
        try:
            properties = self.job.result()
        except ImportError as error:
            self.show_error(f"Не загрузилась библиотека расчёта. {error}")
            return
        except Exception as error:
            self.show_error(error)
            return
        for name, value in properties.items():
            field, variable, *_ = self.fields[f"{NEAR_WALL_PATH}.{name}"]
            variable.set(field.display(value))
        self.status.set("Свойства пристеночного газа рассчитаны.")

    def component_choices(self, field_key):
        custom = self.document["operating"].get("custom_components", {})
        return sorted(set(self.propellants.get(field_key, ())) | set(custom), key=str.casefold)

    def edit_coolant_properties(self):
        from sections.coolant_flow import COOLANT_NAMES

        _, name = self.selected_coolant()
        flow = table_at(self.document, "cooling.flow")
        catalog = {key.casefold(): values for key, values in flow.get("properties", {}).items()}
        canonical = COOLANT_NAMES.get(name.casefold(), name)
        current = catalog.get(name.casefold(), catalog.get(canonical.casefold(), {}))
        fields = (
            Field("density_kg_m3", "Плотность, кг/м³"),
            Field("viscosity_pa_s", "Динамическая вязкость, Па·с"),
            Field("specific_heat_j_kg_k", "Удельная теплоёмкость, Дж/(кг·К)"),
            Field("conductivity_w_m_k", "Теплопроводность, Вт/(м·К)"),
        )
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Постоянные свойства · {name}")
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=16)
        form.pack(fill="both", expand=True)
        inputs = {}
        for row, field in enumerate(fields):
            ttk.Label(form, text=field.label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
            value = tk.StringVar(value=str(current.get(field.key, "")))
            ttk.Entry(form, textvariable=value, width=22).grid(row=row, column=1, pady=4)
            inputs[field.key] = value

        def apply(event=None):
            try:
                properties = {}
                for field in fields:
                    value = field.parse(inputs[field.key].get())
                    if value <= 0:
                        raise ValueError(f"Поле «{field.label}» должно быть больше нуля.")
                    properties[field.key] = value
            except ValueError as error:
                messagebox.showerror("Проверь свойства охладителя", str(error), parent=dialog)
                return
            flow.setdefault("properties", {})[name] = properties
            self.refresh_property_sources()
            self.fields["cooling.flow.properties_source"][1].set("Постоянные значения")
            dialog.destroy()

        ttk.Button(form, text="Применить", command=apply).grid(
            row=len(fields), column=1, sticky="e", pady=(12, 0),
        )
        dialog.bind("<Return>", apply)
        dialog.bind("<Escape>", lambda event: dialog.destroy())

    def edit_component(self, role):
        key = f"operating.{role}"
        selection = self.fields[key][1]
        custom = self.document["operating"].get("custom_components", {})
        original = selection.get()
        current = custom.get(original, {})
        fields = (
            Field("name", "Название", str, default=original if current else ""),
            Field("formula", "Химическая формула", str),
            Field("enthalpy_kj_mol", "Энтальпия образования ΔHf, кДж/моль"),
            Field("temperature_k", "Температура для ΔHf, К", default="298.15"),
        )
        dialog = tk.Toplevel(self.root)
        dialog.title("Компонент RocketCEA")
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=16)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        inputs = {}
        first_entry = None
        for row, field in enumerate(fields):
            ttk.Label(form, text=field.label).grid(row=row, column=0, sticky="w", padx=(0, 12), pady=4)
            value = tk.StringVar(value=str(current.get(field.key, field.default)))
            entry = ttk.Entry(form, textvariable=value, width=22)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            inputs[field.key] = value
            if first_entry is None:
                first_entry = entry

        def apply(event=None):
            try:
                definition = {field.key: field.parse(inputs[field.key].get()) for field in fields}
                name = definition.pop("name")
                if any(name.casefold() == known.casefold()
                       for catalog in self.propellants.values() for known in catalog):
                    raise ValueError("Это название уже есть в каталоге RocketCEA.")
                if any(name.casefold() == known.casefold() for known in custom if known != original):
                    raise ValueError("Выбери этот компонент в списке, чтобы изменить его.")
                component_card(name, definition, role)
            except ValueError as error:
                messagebox.showerror("Проверь компонент", str(error), parent=dialog)
                return
            self.document["operating"].setdefault("custom_components", {})[name] = definition
            for component_role in ("fuel", "oxidizer"):
                field_key = f"operating.{component_role}"
                widget = self.fields[field_key][3]
                if isinstance(widget, ttk.Combobox):
                    widget.configure(values=self.component_choices(field_key))
            selection.set(name)
            dialog.destroy()
            self.status.set(f"Выбран компонент «{name}»")

        ttk.Button(form, text="Применить", command=apply).grid(
            row=len(fields), column=1, sticky="e", pady=(12, 0),
        )
        dialog.bind("<Return>", apply)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        first_entry.focus_set()

    def add_preview_button(self, parent, label):
        button = ttk.Button(parent, text=label, command=self.start_geometry_preview)
        button.pack(anchor="w", pady=(8, 0))
        self.busy_buttons.append(button)

    def build_core_readout(self, parent):
        frame = ttk.LabelFrame(parent, text="Параметры ядра · RocketCEA", style="Section.TLabelframe", padding=12)
        frame.pack(fill="x")
        frame.columnconfigure(1, weight=1)
        for row, (key, label, _) in enumerate(CORE_OUTPUTS):
            ttk.Label(frame, text=label, style="Form.TLabel", wraplength=250).grid(
                row=row, column=0, sticky="w", padx=(0, 16), pady=5,
            )
            ttk.Label(frame, textvariable=self.core_values[key], style="Form.TLabel").grid(
                row=row, column=1, sticky="w", pady=5,
            )
        self.add_preview_button(parent, "Рассчитать ядро")

    def refresh_manual_fields(self, *_):
        for key, (enabled, _) in self.manual_fields.items():
            self.fields[key][3].configure(state="normal" if enabled.get() else "disabled")
        length = self.manual_fields.get("geometry.cylindrical_length_m")
        if length is not None:
            self.fields["geometry.characteristic_length_m"][3].configure(
                state="disabled" if length[0].get() else "normal"
            )

    def reset_geometry_plot(self):
        if self.passage_canvas is not None:
            self.passage_canvas.get_tk_widget().destroy()
            self.passage_canvas = None
        if self.plot_canvas is not None:
            self.plot_canvas.get_tk_widget().pack_forget()
            self.plot_controls.pack_forget()
        self.geometry_is_current = False
        self.plot_notice.pack(fill="both", expand=True, padx=12, pady=25)

    def invalidate_geometry(self, *_):
        if self.geometry_is_current:
            self.reset_geometry_plot()
            for value in self.core_values.values():
                value.set("—")
            self.status.set("Исходные данные изменились. Обнови геометрию.")

    def show_geometry(self, geometry):
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
        from sections.mesh_plot import build_mesh_figure

        for key, _, precision in CORE_OUTPUTS:
            self.core_values[key].set(format(getattr(geometry.chamber, key), precision))
        figure = build_mesh_figure(geometry.contour, geometry.rows, detailed=False)
        style_preview_figure(figure)
        self.plot_notice.pack_forget()
        if self.plot_canvas is None:
            figure.set_size_inches(6.4, 4.5)
            self.plot_canvas = FigureCanvasTkAgg(figure, master=self.plot_frame)
            self.plot_toolbar = NavigationToolbar2Tk(self.plot_canvas, self.plot_controls, pack_toolbar=False)
            self.plot_toolbar.pack(fill="x")
        else:
            width, height = self.plot_canvas.figure.get_size_inches()
            figure.set_size_inches(width, height)
            figure.set_dpi(self.plot_canvas.figure.dpi)
            self.plot_canvas.figure = figure
            figure.set_canvas(self.plot_canvas)
            self.plot_toolbar.update()
        self.plot_controls.pack(side="bottom", fill="x")
        self.plot_canvas.get_tk_widget().pack(fill="both", expand=True)
        self.plot_canvas.draw()
        if self.passage_frame is not None and geometry.passage_type is not None:
            from sections.passage_plot import build_passage_figure

            if self.passage_canvas is not None:
                self.passage_canvas.get_tk_widget().destroy()
            throat = min(geometry.rows, key=lambda row: row["D_m"])
            figure = build_passage_figure(self.geometry_config["cooling"], throat)
            figure.set_size_inches(4.0, 2.2)
            self.passage_canvas = FigureCanvasTkAgg(figure, master=self.passage_frame)
            self.passage_canvas.get_tk_widget().pack(fill="x", expand=True)
            self.passage_canvas.draw()
        self.geometry_is_current = True

    def refresh_passage(self, *_):
        item = self.fields.get("cooling.passage_type")
        kind = PASSAGES.get(item[1].get(), "rectangular") if item else None
        for key, visible in (
            ("cooling.rib_thickness_mm", kind != "annular"),
            ("cooling.throat_min_pitch_mm", kind != "annular"),
            ("cooling.max_pitch_mm", kind != "annular"),
            ("cooling.flow.rib_conductivity_w_m_k", kind != "annular"),
            ("cooling.corrugation_angle_deg", kind == "corrugated"),
        ):
            if key in self.fields:
                _, _, _, widget, _, label = self.fields[key]
                for element in (widget, label):
                    if visible:
                        element.grid()
                    else:
                        element.grid_remove()

    def refresh_dual_feed(self, *_):
        enabled = self.fields[DUAL_FEED_FLAG][1].get()
        for name in SECOND_FEED_FIELDS:
            _, _, _, widget, _, label = self.fields[f"cooling.inlet.{name}"]
            for element in (widget, label):
                if enabled:
                    element.grid()
                else:
                    element.grid_remove()
        self.fields["cooling.inlet.at"][3].configure(state="disabled" if enabled else "readonly")

    def refresh_coolant_limit(self, *_):
        enabled = self.fields[COOLANT_LIMIT_FLAG][1].get()
        self.fields[COOLANT_LIMIT_FIELD][3].configure(state="normal" if enabled else "disabled")

    def refresh_wall_cp(self, *_):
        equilibrium = self.fields[WALL_CP_FLAG][1].get()
        self.fields[WALL_CP_FIELD][3].configure(state="disabled" if equilibrium else "normal")

    def refresh_film_controls(self, *_):
        if self.film_readout is None:
            return
        enabled = self.fields[FILM_FLAG][1].get()
        for key in FILM_FIELDS:
            widget = self.fields[f"{NEAR_WALL_PATH}.{key}"][3]
            widget.configure(state="normal" if enabled else "disabled")
        layer = table_at(self.document, NEAR_WALL_PATH)
        section = self.fields[f"{NEAR_WALL_PATH}.film_section"][1].get().strip()
        coordinate = layer.get("film_x_m")
        if enabled and coordinate is not None and not section:
            self.film_reset_location.grid()
            self.film_readout.set(f"В TOML сохранён ввод при x = {coordinate:g} м. "
                                  "Введи номер сечения или сбрось координату для автовыбора.")
        else:
            self.film_reset_location.grid_remove()
            self.film_readout.set("GRD рекомендует 0,5–2%. Расход в кг/с и длина плёнки появятся после расчёта."
                                  if enabled else "")

    def reset_film_location(self):
        table_at(self.document, NEAR_WALL_PATH).pop("film_x_m", None)
        self.refresh_film_controls()

    def draft(self, *, validate=True):
        document = copy.deepcopy(self.document)
        for key, (field, variable, initial, widget, _, _) in self.fields.items():
            text = variable.get()
            path, _, name = key.rpartition(".")
            table = table_at(document, path)
            if key in self.manual_fields:
                if not self.manual_fields[key][0].get():
                    table.pop(name, None)
                    continue
                if not text.strip() and not widget.instate(("disabled",)):
                    raise ValueError(f"{key} — Заполни поле «{field.label}».")
            # Keep original SI precision for existing values. A visible default
            # that is absent from the source variant belongs in the new snapshot.
            if text == initial and (name in table or text == ""):
                continue
            try:
                value = field.parse(text)
            except ValueError as error:
                raise ValueError(f"{key} — {error}") from error
            if value is None:
                table.pop(name, None)
            else:
                table[name] = value
        layer = table_at(document, NEAR_WALL_PATH)
        if layer is not None:
            layer["excess_component"] = NEAR_WALL_EXCESS[self.near_wall_excess.get()]
            if "film_section" in layer:
                layer.pop("film_x_m", None)
        if validate:
            validate_config(document.unwrap())
        return document

    def has_unsaved_changes(self):
        for key, (enabled, _) in self.manual_fields.items():
            path, _, name = key.rpartition(".")
            if enabled.get() != (name in table_at(self.document, path)):
                return True
        layer = table_at(self.document, NEAR_WALL_PATH)
        if layer is not None and NEAR_WALL_EXCESS[self.near_wall_excess.get()] != layer.get("excess_component", "fuel"):
            return True
        return tomlkit.dumps(self.document) != self.saved_text or any(
            variable.get() != initial
            for _, variable, initial, widget, _, _ in self.fields.values()
        )

    def open_variant(self):
        filename = filedialog.askopenfilename(parent=self.root, initialdir=self.source_path.parent,
                                             filetypes=[("Варианты TOML", "*.toml"), ("Все файлы", "*.*")])
        if not filename:
            return
        if self.has_unsaved_changes():
            if not messagebox.askyesno("Несохранённые изменения", "Открыть другой вариант и сбросить изменения?",
                                       parent=self.root):
                return
        path = Path(filename).resolve()
        try:
            document = load_variant(path)
        except (OSError, ValueError, tomlkit.exceptions.ParseError) as error:
            self.show_error(error)
            return
        self.source_path, self.document = path, document
        self.saved_text = tomlkit.dumps(document)
        self.folder.set(str(path.parent))
        self.clear_results()
        self.populate()
        self.notebook.select(0)
        self.status.set(f"Открыт вариант {path.name}")

    def save_current(self):
        try:
            document = self.draft()
            filename = filedialog.asksaveasfilename(parent=self.root, initialdir=self.source_path.parent,
                                                    initialfile=self.source_path.name, defaultextension=".toml",
                                                    filetypes=[("Варианты TOML", "*.toml")])
            if not filename:
                return
            path = Path(filename).resolve()
            if path.suffix.lower() != ".toml":
                raise ValueError("Для варианта нужен файл с расширением .toml.")
            save_variant(document, path)
        except (OSError, ValueError) as error:
            self.show_error(error)
            return
        self.source_path, self.document = path, document
        self.saved_text = tomlkit.dumps(document)
        self.populate()
        self.status.set(f"Сохранён вариант {path.name}")

    def save_result_variant(self, path=None):
        if self.result is None or self.ui_running:
            self.status.set("Сначала выполни расчёт.")
            return
        if path is None:
            filename = filedialog.asksaveasfilename(
                parent=self.root, title="Сохранить параметры последнего расчёта",
                initialdir=self.result.csv_path.parent,
                initialfile=self.result.csv_path.stem + "_variant.toml",
                defaultextension=".toml", filetypes=[("Варианты TOML", "*.toml")],
            )
            if not filename:
                return
            path = Path(filename).resolve()
        try:
            if path.suffix.lower() != ".toml":
                raise ValueError("Для варианта нужен файл с расширением .toml.")
            document = tomlkit.document()
            document.update(copy.deepcopy(self.result_config))
            save_variant(document, path)
        except (OSError, ValueError) as error:
            self.show_error(error)
            return
        self.status.set(f"Сохранены параметры последнего расчёта · {path.name}")

    def edit_toml(self):
        try:
            draft = self.draft(validate=False)
        except ValueError as error:
            self.show_error(error)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Настройки варианта · TOML")
        dialog.geometry("800x640")
        dialog.transient(self.root)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(0, weight=1)
        vertical = ttk.Scrollbar(body, orient="vertical")
        horizontal = ttk.Scrollbar(body, orient="horizontal")
        editor = tk.Text(body, wrap="none", font="TkFixedFont", undo=True,
                         yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        editor.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        vertical.configure(command=editor.yview)
        horizontal.configure(command=editor.xview)
        editor.insert("1.0", tomlkit.dumps(draft))
        presentation = TomlPresentation(editor, body, vertical, horizontal)
        search = ttk.Frame(dialog, padding=(12, 0, 12, 8))
        search.pack(fill="x")
        query = tk.StringVar()
        replacement = tk.StringVar()
        ttk.Label(search, text="Найти").pack(side="left")
        find_entry = ttk.Entry(search, textvariable=query, width=20)
        find_entry.pack(side="left", padx=5)
        ttk.Button(search, text="Далее", command=lambda: presentation.find(query.get())).pack(side="left")
        ttk.Label(search, text="Заменить").pack(side="left", padx=(12, 0))
        ttk.Entry(search, textvariable=replacement, width=20).pack(side="left", padx=5)
        def replace_found():
            ranges = editor.tag_ranges("find")
            if ranges and query.get() and editor.get(*ranges[:2]) == query.get():
                editor.replace(*ranges[:2], replacement.get())
            presentation.find(query.get())
        ttk.Button(search, text="Заменить", command=replace_found).pack(side="left")
        find_entry.bind("<Return>", lambda _: presentation.find(query.get()))
        dialog.bind("<Control-f>", lambda _: find_entry.focus_set())
        editor.focus_set()

        def apply():
            try:
                document = parse_desktop_variant(editor.get("1.0", "end-1c"))
            except (ValueError, tomlkit.exceptions.ParseError) as error:
                messagebox.showerror("Проверь настройки", str(error), parent=dialog)
                return
            self.document = document
            self.populate()
            dialog.destroy()
            self.status.set("Настройки TOML применены")

        ttk.Button(dialog, text="Применить", style="Accent.TButton", command=apply).pack(
            side="right", padx=12, pady=(0, 12))
        ttk.Button(dialog, text="Отмена", command=dialog.destroy).pack(side="right", pady=(0, 12))

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root, initialdir=self.folder.get(), mustexist=True)
        if folder:
            self.folder.set(folder)

    def start_geometry_preview(self):
        try:
            config = self.draft().unwrap()
        except ValueError as error:
            self.show_error(error)
            return
        self.geometry_config = config
        self.preview_job = True
        self.set_running(True)
        self.status.set("Расчёт ядра и построение контура…")
        self.job = self.executor.submit(geometry_preview, config)
        self.root.after(70, self.poll_calculation)

    def start_calculation(self):
        try:
            if not self.folder.get().strip():
                raise ValueError("Укажи папку для отчётов.")
            folder = Path(self.folder.get()).expanduser()
            if not folder.is_dir():
                raise ValueError(f"Папка отчётов недоступна: {folder}")
            config = self.draft().unwrap()
        except (OSError, ValueError) as error:
            self.show_error(error)
            return
        self.clear_results()
        self.geometry_config = config
        self.preview_job = False
        self.set_running(True)
        self.status.set("Выполняется расчёт…")
        self.warning_acknowledged.clear()
        self.job = self.executor.submit(
            run_desktop_calculation, config, output_dir=folder, config_path=self.source_path,
            on_kerosene_extrapolation=self.warn_kerosene_extrapolation,
        )
        self.root.after(70, self.poll_calculation)

    def warn_kerosene_extrapolation(self, message):
        # Tk dialogs must run on the UI thread. Pause the worker until it closes.
        self.calculation_warnings.put(message)
        self.warning_acknowledged.wait()

    def set_running(self, running):
        self.ui_running = running
        if running:
            self.toast.dismiss()
            self.indicator.pack(before=self.status_row, pady=(0, 2))
            self.indicator.start()
        else:
            self.indicator.stop()
            self.indicator.pack_forget()
        self.create_word_button.configure(state="normal" if not running and self.result is not None else "disabled")
        for button in (self.run_button, self.file_button, *self.busy_buttons):
            button.configure(state="disabled" if running else "normal")

    def poll_calculation(self):
        try:
            warning = self.calculation_warnings.get_nowait()
        except Empty:
            pass
        else:
            try:
                messagebox.showwarning("Экстраполяция свойств керосина", warning, parent=self.root)
            finally:
                self.warning_acknowledged.set()
        if not self.job.done():
            self.root.after(70, self.poll_calculation)
            return
        self.set_running(False)
        try:
            result = self.job.result()
            self.show_geometry(result)
        except ImportError as error:
            path = write_calculation_error()
            detail = f" Полный журнал: {path}" if path is not None else f" {error}"
            self.show_error(f"Не загрузилась библиотека расчёта.{detail}")
            return
        except Exception as error:
            self.show_error(error)
            return
        if self.preview_job:
            self.status.set(result.chamber.nozzle_note or f"Геометрия построена · {len(result.rows)} сечений")
            return
        self.result_config = self.geometry_config
        self.show_results(result)
        if result.coolant_supply_insufficient:
            self.status.set("Давления подачи недостаточно для заданного расхода охладителя.")
        elif result.extrapolation_notes:
            self.status.set("Расчёт завершён с экстраполяцией · подробности в результатах")
        else:
            self.status.set(f"Расчёт завершён · {result.csv_path.parent}")
        self.notebook.select(self.results)

    def clear_results(self):
        self.result = None
        self.word_export_path = None
        self.create_word_button.configure(state="disabled")
        self.outlet_caption.configure(text="Охладитель на выходе")
        self.circuit_lines.pack_forget()
        self.extrapolation_details.pack_forget()
        self.refresh_film_controls()
        self.checks.delete(*self.checks.get_children())
        for value in self.result_cards.values():
            value.set("—")
        for button in self.report_buttons.values():
            button.configure(state="disabled")

    def show_results(self, result):
        self.result = result
        if self.film_readout is not None and self.fields[FILM_FLAG][1].get() and result.film is not None:
            film = result.film
            summary = (
                f"Ввод в сечении № {film.injection_section}, x = {film.injection_x_m:.4f} м. "
                f"Плёнка {film.liquid_length_m * 1000:.1f} мм. {film.summary()}"
            )
            self.film_readout.set("\n".join(filter(None, (summary, film.property_temperature_note,
                                                          film.stability_range_note))))
        self.result_cards["sections"].set(str(len(result.rows)))
        temperature = max((row.get("wall_gas_side_T_K", 0) for row in result.rows), default=0)
        self.result_cards["wall"].set(f"{temperature:.1f} К" if result.thermal else "—")
        coolant_limit = result.coolant_temperature_limit_k
        if coolant_limit is not None:
            self.outlet_caption.configure(text="Предел охладителя")
            self.result_cards["outlet"].set(f"{coolant_limit:g} К")
        else:
            caption = "Макс. температура на выходе" if result.cooling_circuits else "Охладитель на выходе"
            self.outlet_caption.configure(text=caption)
            self.result_cards["outlet"].set(f"{result.thermal.outlet_temperature_k:.1f} К" if result.thermal else "—")
        self.result_cards["loss"].set(f"{result.coolant.friction_loss_pa / 1e6:.2f} МПа" if result.coolant else "—")
        if result.cooling_circuits:
            summaries = []
            for circuit in result.cooling_circuits:
                temperature = f" · выход {circuit.thermal.outlet_temperature_k:.1f} К" if circuit.thermal else ""
                summaries.append(f"{circuit.name} · {circuit.mass_flow_kg_s:.2f} кг/с{temperature}"
                                 f" · Δp {circuit.friction_loss_pa / 1e6:.3f} МПа")
            self.circuit_lines.configure(text="\n".join(summaries))
            self.circuit_lines.pack(anchor="w", pady=(0, 9), before=self.checks)
        else:
            self.circuit_lines.pack_forget()
        if result.extrapolation_notes:
            self.extrapolation_details.configure(text="\n".join(
                f"Экстраполяция · {name}. {message}" for name, message in result.extrapolation_notes
            ))
            self.extrapolation_details.pack(fill="x", pady=(0, 9), before=self.checks)
        else:
            self.extrapolation_details.pack_forget()
        self.checks.delete(*self.checks.get_children())
        for check in result.checks:
            warning = check.first_exceeded is not None
            self.checks.insert("", "end", values=(
                check.name, f"{check.maximum:.2f} {check.unit}", f"{check.limit:g} {check.unit}",
                check.maximum_section["i"], "Предел нарушен" if warning else "В пределах",
            ), tags=("warn",) if warning else ())
        self.create_word_button.configure(state="normal")
        for name, button in self.report_buttons.items():
            path = self.word_export_path if name == "word_path" else getattr(result, name)
            button.configure(state="normal" if path else "disabled")

    def create_word_report(self, path=None):
        if self.result is None:
            return
        if path is None:
            filename = filedialog.asksaveasfilename(
                parent=self.root, title="Сохранить отчёт Word",
                initialdir=self.result.csv_path.parent, initialfile="cooling_report.docx",
                defaultextension=".docx", filetypes=[("Документы Word", "*.docx")],
            )
            if not filename:
                return
            path = Path(filename)
        from sections.word_report import write_word_report

        self.set_running(True)
        self.status.set("Формируется отчёт Word…")
        self.word_job = self.executor.submit(write_word_report, path, self.result, self.result_config)
        self.root.after(70, self.poll_word_report)

    def poll_word_report(self):
        if not self.word_job.done():
            self.root.after(70, self.poll_word_report)
            return
        self.set_running(False)
        try:
            self.word_export_path = self.word_job.result()
        except Exception as error:
            self.show_error(error)
            return
        self.report_buttons["word_path"].configure(state="normal")
        self.status.set(f"Отчёт Word сохранён · {self.word_export_path}")

    def open_report(self, name):
        path = self.word_export_path if name == "word_path" else getattr(self.result, name)
        try:
            if sys.platform == "win32":
                os.startfile(path)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])
        except OSError as error:
            self.show_error(error)

    def show_error(self, error):
        message = str(error) or type(error).__name__
        self.status.set(message)
        for key, (_, _, _, widget, tab, _) in self.fields.items():
            if key in message and widget.winfo_manager():
                self.notebook.select(tab)
                widget.focus_set()
                break
        messagebox.showerror("Не удалось выполнить операцию", message, parent=self.root)

    def close(self):
        if self.has_unsaved_changes() and not messagebox.askyesno(
            "Несохранённые изменения", "Закрыть окно без сохранения варианта?", parent=self.root,
        ):
            return
        self.indicator.stop()
        self.toast.dismiss()
        self.warning_acknowledged.set()
        self.executor.shutdown(wait=False)
        self.root.destroy()


def startup_variant():
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        return DEFAULT_CONFIG
    # Retain the existing saved startup variant across the product rename.
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home())
    documents = local / "Q.cold" / "Variants"
    legacy = local / "Wolfram" / "Variants" / DEFAULT_CONFIG.name
    documents.mkdir(parents=True, exist_ok=True)
    path = documents / DEFAULT_CONFIG.name
    if not path.exists():
        save_variant(load_variant(legacy if legacy.is_file() else DEFAULT_CONFIG), path)
    return path


def verify_packaged_app(directory):
    directory.mkdir(parents=True, exist_ok=True)
    log = directory / "smoke-test.log"
    root = None
    try:
        log.write_text("Starting Q.cold smoke test\n", encoding="utf-8")
        root = tk.Tk()
        root.withdraw()
        source = directory / "Вариант.toml"
        save_variant(load_variant(DEFAULT_CONFIG), source)
        app = DesktopApp(root, source)
        from sections.coolant_flow import coolprop_properties

        for fluid in ("Hydrogen", "Oxygen", "Methane", "Helium", "Ammonia", "Ethanol", "Water"):
            coolprop_properties(fluid)
        hydrogen, _ = coolprop_properties("Hydrogen")
        for temperature in (52, 75, 100, 150, 200, 300):
            properties = hydrogen(temperature, 41e6)
            with log.open("a", encoding="utf-8") as stream:
                stream.write(f"CoolProp Hydrogen {temperature} K 41 MPa {properties}\n")
        source_widget = app.fields["cooling.flow.properties_source"][3]
        if "CoolProp" in source_widget.cget("values"):
            raise RuntimeError("CoolProp must be hidden for the bundled kerosene.")
        fuel = app.fields["operating.fuel"][1]
        initial_fuel = fuel.get()
        fuel.set("LH2")
        if "CoolProp" not in source_widget.cget("values"):
            raise RuntimeError("CoolProp is missing for LH2.")
        app.fields["cooling.flow.properties_source"][1].set("CoolProp")
        fuel.set(initial_fuel)
        app.fields["cooling.flow.properties_source"][1].set(
            app.fields["cooling.flow.properties_source"][2]
        )
        _, profile, initial_profile, widget, *_ = app.fields[f"{NEAR_WALL_PATH}.profile"]
        if tuple(widget.cget("values")) != tuple(NEAR_WALL_PROFILES.values()):
            raise RuntimeError("The near-wall profile selector is missing choices.")
        for key, label in NEAR_WALL_PROFILES.items():
            profile.set(label)
            if table_at(app.draft(), NEAR_WALL_PATH)["profile"] != key:
                raise RuntimeError("The near-wall profile was not saved to the draft TOML.")
        profile.set(initial_profile)
        for key, text, expected in (("geometry.cylindrical_length_m", "0,28", 0.28),
                                    ("operating.mixture_ratio", "2,86", 2.86)):
            enabled, toggle = app.manual_fields[key]
            _, variable, initial, entry, *_ = app.fields[key]
            path, _, name = key.rpartition(".")
            if not entry.instate(("disabled",)):
                raise RuntimeError(f"{key} must start disabled.")
            toggle.invoke()
            variable.set(text)
            if entry.instate(("disabled",)) or table_at(app.draft(), path)[name] != expected:
                raise RuntimeError(f"{key} did not accept its manual value.")
            toggle.invoke()
            if enabled.get() or name in table_at(app.draft(), path):
                raise RuntimeError(f"{key} was retained after disabling it.")
            variable.set(initial)
        # Presentation smoke checks; the hidden window must not animate.
        if len(app.dock_buttons) != len(app.notebook.tabs()) or len(app.dock_buttons) != 6:
            raise RuntimeError("Horizon dock does not expose all pages.")
        app.notebook.select(1)
        app.toggle_focus()
        if str(app.geometry_inputs) in app.geometry_panes.panes():
            raise RuntimeError("Horizon Focus did not hide the geometry inputs.")
        app.toggle_focus()
        if str(app.geometry_inputs) not in app.geometry_panes.panes():
            raise RuntimeError("Horizon Focus did not restore the geometry inputs.")
        app.notebook.select(0)
        app.toggle_compact()
        app.toggle_compact()
        app.set_running(True)
        app.set_running(False)
        if app.indicator.timer is not None:
            raise RuntimeError("Horizon indicator left a timer running.")
        app.fields[WALL_CP_FLAG][1].set(True)
        app.fields[f"{NEAR_WALL_PATH}.temperature_k"][1].set("1500")
        app.geometry_config = app.draft().unwrap()
        result = run_desktop_calculation(app.geometry_config, output_dir=directory, config_path=source)
        wall_cp = {row["near_wall_cp_at_wall_J_kg_K"] for row in result.rows}
        if len(wall_cp) < 2 or not all(math.isfinite(cp) and cp > 0 for cp in wall_cp):
            raise RuntimeError("The equilibrium wall heat capacity did not vary across the sections.")
        app.show_geometry(result)
        if app.passage_canvas is None:
            raise RuntimeError("The cooling passage diagram was not constructed.")
        app.result_config = app.geometry_config
        app.show_results(result)
        word_path = directory / "cooling_report.docx"
        if result.word_path is not None:
            raise RuntimeError("The desktop calculation exported Word before the export command.")
        app.create_word_report(word_path)
        app.word_job.result(timeout=90)
        app.poll_word_report()
        if app.word_export_path != word_path:
            raise RuntimeError("The Word report could not be exported from the results.")
        from docx import Document
        from docx.oxml.ns import qn

        word_report = Document(word_path)
        if any("{{" in paragraph.text for paragraph in word_report.paragraphs):
            raise RuntimeError("The Word report contains an unfilled template field.")
        # Treat physical continuation tables as parts of the same logical
        # report table; verify that no row or header disappeared during layout.
        from types import SimpleNamespace
        from sections.word_pagination import CAPTION

        grouped = {}
        header_counts = (1, 2, 1, 2, 2, 2, 2, 2, 2)
        for part in word_report.tables:
            caption = part._tbl.getprevious()
            label = "".join(caption.xpath(".//w:t/text()")) if caption is not None else ""
            match = CAPTION.match(label.strip())
            if not match:
                raise RuntimeError("A Word table is missing its caption.")
            number = int(match[2])
            if not 1 <= number <= len(header_counts):
                raise RuntimeError("Unexpected report table number.")
            headers = header_counts[number - 1]
            if match[1] == "Таблица":
                if number in grouped:
                    raise RuntimeError("A logical report table was duplicated.")
                grouped[number] = SimpleNamespace(rows=list(part.rows), columns=part.columns)
            else:
                first = grouped.get(number)
                if (first is None or len(first.columns) != len(part.columns)
                        or [[cell.text for cell in row.cells] for row in first.rows[:headers]]
                        != [[cell.text for cell in row.cells] for row in part.rows[:headers]]):
                    raise RuntimeError("A Word continuation is missing its original headers.")
                first.rows.extend(part.rows[headers:])
        if list(grouped) != list(range(1, 10)):
            raise RuntimeError("The nine logical report tables were lost.")
        report_tables = list(grouped.values())
        if len(report_tables[1].rows) < 22:
            raise RuntimeError("The shortened section list was lost.")
        coolant = report_tables[5]
        if (len(coolant.columns) != 11
                or any(len(row.cells) != 11 for row in coolant.rows)
                or [row.cells[0].text for row in coolant.rows[2:]]
                != [row.cells[0].text for row in report_tables[1].rows[2:]]):
            raise RuntimeError("The unified coolant table is missing columns or sections.")
        titles = {paragraph.text.strip(): paragraph for paragraph in word_report.paragraphs}
        conclusion = titles["Выводы"]
        if ("Индексы" in titles or not conclusion.paragraph_format.page_break_before
                or conclusion.paragraph_format.space_before.pt != 0):
            raise RuntimeError("The report indices or conclusion layout is incorrect.")
        if any(row.cells[2].text in ("", "—") for row in report_tables[4].rows[2:]):
            raise RuntimeError("Table 5 is missing reduced gas velocity.")
        if report_tables[2].rows[-2].cells[-1].text != "4":
            raise RuntimeError("The Word report omitted the outer wall thickness.")
        content_fields = [
            field for field in word_report._element.iter(qn("w:fldSimple"))
            if field.get(qn("w:instr"), "").strip().startswith("PAGEREF ")
        ]
        contents = [node.text for node in word_report._element.iter(qn("w:instrText"))
                    if node.text and node.text.strip().startswith("TOC ")]
        bookmarks = {
            node.get(qn("w:name")) for node in word_report._element.iter(qn("w:bookmarkStart"))
        }
        targets = {field.get(qn("w:instr")).split()[1] for field in content_fields}
        if len(targets) < 15 or not targets <= bookmarks or len(contents) != 1 or r"\u" not in contents[0].split():
            raise RuntimeError("The Word contents lack updatable page references.")
        if not any(node.get(qn("w:dirty")) == "true" for node in word_report._element.iter(qn("w:fldChar"))):
            raise RuntimeError("The Word contents are not marked for update.")
        section = word_report.sections[-1]
        table_width = sum(column.width for column in report_tables[5].columns)
        if table_width > section.page_width - section.left_margin - section.right_margin:
            raise RuntimeError("The coolant table exceeds the Word page width.")
        temperature_rows = report_tables[6].rows[2:]
        if not temperature_rows or any(
            not all(cell.text and cell.text != "—" for cell in row.cells[2:]) for row in temperature_rows
        ):
            raise RuntimeError("The Word report omitted the wall or near-wall gas temperature.")
        figure_captions = [
            text for paragraph in word_report.paragraphs
            if (text := "".join(paragraph._p.xpath(".//w:t/text()"))).startswith("Рисунок ")
        ]
        if len(figure_captions) != 4 or any(
            not text.startswith(f"Рисунок {number} — ") for number, text in enumerate(figure_captions, 1)
        ):
            raise RuntimeError("The Word report omitted a numbered figure caption.")
        section_numbers = {int(row.cells[0].text) for row in report_tables[1].rows[2:]}
        throat = min(result.rows, key=lambda row: row["D_m"])
        if not (result.rows[0]["near_wall_layer_T_K"] == app.geometry_config["cooling"]["near_wall_layer"]["temperature_k"]
                and throat["near_wall_layer_T_K"] == throat["T_K"]
                and result.rows[-1]["near_wall_layer_T_K"] == result.rows[-1]["T_K"]):
            raise RuntimeError("The exhaust gas temperature does not follow the core downstream of the chamber.")
        if not {result.rows[0]["i"], throat["i"], result.rows[-1]["i"]} <= section_numbers:
            raise RuntimeError("The Word report did not include both ends and the throat.")
        from numpy import __version__ as numpy_version
        from numpy._core._multiarray_umath import __cpu_baseline__

        if sys.platform == "win32" and set(__cpu_baseline__) - {"SSE", "SSE2", "SSE3"}:
            raise RuntimeError(f"NumPy requires a newer CPU baseline: {__cpu_baseline__}")
        for report in (result.csv_path, result.excel_path, result.mesh_plot_path, word_path):
            if report is None or not report.is_file() or report.stat().st_size == 0:
                raise RuntimeError(f"Missing report: {report}")
        if result.thermal is None or len(result.checks) != 4:
            raise RuntimeError("The bundled sample did not return the expected sections and checks.")
        exit_pressure = app.document["operating"]["exit_pressure_pa"]
        if not math.isclose(result.rows[-1]["p_Pa"], exit_pressure, rel_tol=2e-6):
            raise RuntimeError("The calculated nozzle exit pressure differs from the variant.")
        if len({row["gamma"] for row in result.rows}) < 2:
            raise RuntimeError("The equilibrium CEA gamma did not vary across the nozzle.")
        if not all(math.isclose(row["rho_kg_m3"] * row["u_m_s"] * row["F_m2"],
                                result.chamber.mass_flow_kg_s, rel_tol=1e-4) for row in result.rows):
            raise RuntimeError("The gas mass flow is inconsistent across the nozzle sections.")
        app.fields[DUAL_FEED_FLAG][3].invoke()
        app.fields[WALL_CP_FLAG][1].set(False)
        app.fields["cooling.inlet.second_temperature_k"][1].set("290")
        split_output = directory / "dual-feed"
        split_output.mkdir(exist_ok=True)
        app.fields[DUAL_FEED_FLAG][3].invoke()
        dormant = app.draft().unwrap()["cooling"]["inlet"]
        if dormant["dual_feed"] or dormant.get("second_temperature_k") != 290:
            raise RuntimeError("The form lost a changed input when it became hidden.")
        app.fields[DUAL_FEED_FLAG][3].invoke()
        app.near_wall_excess.set("Окислитель")
        split_config = app.draft().unwrap()
        split_result = run_desktop_calculation(split_config, output_dir=split_output, config_path=source)
        if len(split_result.cooling_circuits) != 2 or len(split_result.rows) != len(result.rows) + 1:
            raise RuntimeError("The dual-feed variant did not create two circuits with a shared boundary.")
        first, second = split_result.cooling_circuits
        if not (math.isclose(first.mass_flow_kg_s + second.mass_flow_kg_s,
                             split_result.coolant.mass_flow_kg_s, rel_tol=1e-12)
                and second.thermal.inlet_temperature_k == 290):
            raise RuntimeError("The dual-feed variant did not preserve the feed conditions.")
        app.result_config = split_config
        app.show_results(split_result)
        app.fields["cooling.inlet.second_temperature_k"][1].set("300")
        snapshot = split_output / "saved-calculation.toml"
        app.save_result_variant(snapshot)
        restored = load_variant(snapshot)
        if restored.unwrap() != split_config:
            raise RuntimeError("The saved calculation does not match the inputs used by the solver.")
        app.document = restored
        app.populate()
        reopened = app.draft().unwrap()
        app.saved_text = tomlkit.dumps(restored)
        if reopened != split_config or app.near_wall_excess.get() != "Окислитель" or app.has_unsaved_changes():
            raise RuntimeError("Reopening a saved calculation changed the form inputs.")
        replay_dir = directory / "replay"
        replay_dir.mkdir(exist_ok=True)
        replay = run_desktop_calculation(reopened, output_dir=replay_dir, config_path=snapshot)
        if replay.rows != split_result.rows or replay.thermal != split_result.thermal:
            raise RuntimeError("The reopened variant did not reproduce the calculation.")
        with log.open("a", encoding="utf-8") as stream:
            stream.write(
            f"PASS: {len(result.rows)} sections, CSV, XLSX, DOCX and PNG generated.\n"
            f"PASS: dual feed with {len(split_result.cooling_circuits)} independent circuits.\n"
            "PASS: saved TOML reopened and reproduced all calculated sections.\n"
            f"NumPy {numpy_version}, CPU baseline: {', '.join(__cpu_baseline__)}\n",
            )
        return 0
    except Exception:
        log.write_text(traceback.format_exc(), encoding="utf-8")
        return 1
    finally:
        if root is not None:
            root.destroy()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", metavar="OUTPUT_DIR", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.self_test is not None:
        return verify_packaged_app(args.self_test)

    root = tk.Tk()
    try:
        DesktopApp(root, startup_variant())
    except (OSError, ValueError, tomlkit.exceptions.ParseError) as error:
        messagebox.showerror("Не удалось открыть исходный вариант", str(error), parent=root)
        root.destroy()
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

