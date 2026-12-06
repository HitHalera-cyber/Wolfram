"""Calculate the chamber and gas properties along its contour in one run."""

import argparse
import tomllib
from pathlib import Path

from Soplo_Table import DATA_DIR, TABLE_FILENAME
from sections.config import read_config
from sections.coolant_flow import select_coolant, solve_coolant
from sections.cooling import (
    AnnularPassage, CorrugatedInsert, RectangularRibs, add_coolant_inlet, add_cooling_geometry, section_boundaries,
)
from sections.mesh_plot import save_mesh_plot
from sections.limits import check_cooling_limits, check_outlet_critical_temperature
from sections.sections import make_sections, mesh_from_config, write_sections
from sections.radiation import add_radiation
from sections.thermal import add_thermal_balance


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).resolve().with_name("variant.toml"),
        help="Файл настроек. По умолчанию variant.toml рядом с main.py.",
    )
    args = parser.parse_args()
    try:
        config = read_config(args.config)
        output = args.config.parent / config["files"]["output"]
        inputs = {args.config.resolve(), (DATA_DIR / TABLE_FILENAME).resolve()}
        if output.suffix.lower() != ".csv" or output.resolve() in inputs:
            raise ValueError("Для таблицы сечений укажи отдельный выходной файл .csv.")
        plot_name = config["files"].get("mesh_plot")
        plot = args.config.parent / plot_name if plot_name else None
        if plot is not None and (plot.suffix.lower() != ".png" or plot.resolve() in inputs | {output.resolve()}):
            raise ValueError("Для графика сетки укажи отдельный выходной файл .png.")
        excel_name = config["files"].get("excel_report")
        excel = args.config.parent / excel_name if excel_name else None
        if excel is not None and (excel.suffix.lower() != ".xlsx" or excel.resolve() in inputs | {output.resolve()}):
            raise ValueError("Для отчёта Excel укажи отдельный выходной файл .xlsx.")
        mesh = mesh_from_config(config["mesh"])
        try:
            from chamber import calculate_chamber
        except ImportError as error:
            raise ValueError(f"Установи зависимости: python -m pip install -r sections/requirements.txt. {error}") from error
        radiation = config.get("radiation")
        chamber = calculate_chamber(
            config["operating"], config["geometry"], include_radiation=radiation is not None,
        )
        contour = chamber.contour
        cooling = config.get("cooling")
        inlet = cooling.get("inlet") if cooling is not None else None
        flow_settings = cooling.get("flow") if cooling is not None else None
        thermal = cooling.get("thermal") if cooling is not None else None
        layer = cooling.get("near_wall_layer") if cooling is not None else None
        limits = cooling.get("limits") if cooling is not None else None
        if flow_settings is not None and inlet is None:
            raise ValueError("Для расчёта течения задай условия в cooling.inlet.")
        if excel is not None and flow_settings is None:
            raise ValueError("Для отчёта Excel нужен расчёт охладителя из блока cooling.flow.")
        if thermal is not None and flow_settings is None:
            raise ValueError("Для теплового баланса задай свойства охладителя в cooling.flow.")
        if radiation is not None and thermal is not None and layer is None:
            raise ValueError("Для совместного расчёта излучения и конвекции задай cooling.near_wall_layer.")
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
        rows = make_sections(
            contour, None, None, chamber.temperature_k, chamber.pressure_pa,
            chamber.gamma, chamber.gas_constant, mesh=mesh,
        )
        if radiation is not None:
            chamber_radiative_flux = add_radiation(rows, radiation, chamber)
        if cooling is not None:
            add_cooling_geometry(rows, passage, boundaries)
        if inlet is not None:
            add_coolant_inlet(rows, inlet)
        if flow_settings is not None:
            coolant_name, coolant_flow, coolant_properties = select_coolant(
                flow_settings, config["operating"], chamber.mass_flow_kg_s, chamber.mixture_ratio,
            )

            def solve_thermal(heat_capacity):
                if thermal is None:
                    return None
                if layer is not None:
                    from sections.near_wall import add_layer_balance

                    return add_layer_balance(rows, thermal, layer, chamber, coolant_flow, heat_capacity)
                return add_thermal_balance(rows, thermal, coolant_flow, heat_capacity, chamber.temperature_k)

            coolant_loss, thermal_result = solve_coolant(
                rows, passage, coolant_properties, flow_settings, coolant_flow, coolant_name, inlet, solve_thermal,
            )
            for row in rows:
                row["coolant_name"] = coolant_name
            if thermal_result is not None:
                coolant_inlet_temperature, coolant_outlet_temperature, heat = thermal_result
        checks = []
        if limits is not None:
            if thermal is None:
                raise ValueError("Для проверки ограничений задай охлаждение и тепловой баланс.")
            checks = check_cooling_limits(rows, limits, chamber.pressure_pa)
        if thermal is not None:
            critical_check = check_outlet_critical_temperature(rows)
            checks.append(critical_check)
        method_notes = [
            ("Гидравлика", "§5.2 учитывает трение. Предел табл. 5.1 относится к давлению в камере."),
        ]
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
        if rows[0].get("convection_B_extrapolated"):
            method_notes.append(("Рис. 4.4", f"Коэффициент B экстраполирован при k = {chamber.gamma:g}."))
        if radiation is not None:
            method_notes.append(("Излучение", "Формулы (4.5)–(4.6). "
                                 f"Длина луча {radiation['equivalent_path_m']:g} м и "
                                 f"пропускание слоя {radiation['layer_transmission']:g} заданы в конфигурации."))
            if rows[0]["radiation_h2o_beta_extrapolated"]:
                method_notes.append(("Рис. 4.7в", "Поправка H₂O линейно экстраполирована "
                                     f"с 2000 и 3000 К до {chamber.temperature_k:g} К."))
        write_sections(output, rows)
        if excel is not None:
            from sections.excel_report import write_cooling_workbook

            write_cooling_workbook(
                excel, rows, chamber.pressure_pa, checks=checks, boundaries=boundaries,
                method_notes=method_notes,
            )
        if plot is not None:
            save_mesh_plot(plot, contour, rows, boundaries=boundaries if cooling is not None else (),
                           inlet=inlet)
    except ImportError as error:
        parser.error(f"Установи зависимости: python -m pip install -r sections/requirements.txt. {error}")
    except tomllib.TOMLDecodeError as error:
        parser.error(f"Ошибка формата TOML в {args.config}: {error}")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))

    throat = min(rows, key=lambda row: row["D_m"])
    print(f"Массовое отношение O/F: {chamber.mixture_ratio:.4f}")
    print(f"Коэффициент избытка окислителя: {chamber.excess_oxidizer:.4f}")
    print(f"Пустотный удельный импульс: {chamber.exhaust_velocity_m_s:.2f} м/с")
    print(f"Номинальный расход: {chamber.mass_flow_kg_s:.2f} кг/с")
    print(f"Ядро потока: T₀={chamber.temperature_k:.2f} К, k={chamber.gamma:.4f}, "
          f"R={chamber.gas_constant:.2f} Дж/(кг·К)")
    print(f"Диаметры горла и среза: {throat['D_m']:.4f} м и {rows[-1]['D_m']:.4f} м")
    print(f"Записано сечений: {len(rows)}")
    if cooling is not None:
        if passage_type == "corrugated":
            print("Тракт с продольной гофрированной проставкой. "
                  "Поправка на форму канала для трения приближённая.")
        if passage_type == "annular":
            print(f"Гладкий кольцевой тракт. Секций охлаждения: {len(boundaries)}.")
        else:
            print(f"Секций охлаждения: {len(boundaries)}; рёбер в горле: {throat['rib_count']}")
    if inlet is not None:
        direction = "к срезу" if inlet["at"] == "головка" else "к головке"
        print(f"Подача охладителя: {inlet['at']} → {direction}; "
              f"{inlet['temperature_k']:.2f} К, {inlet['pressure_pa'] / 1e6:.3f} МПа")
    if flow_settings is not None:
        print(f"Охладитель: {coolant_name}, расход {coolant_flow:.2f} кг/с")
        if coolant_properties is None:
            print("Свойства охладителя: приложение А, по температуре и табличному давлению.")
        print(f"Потери на трение: {coolant_loss / 1e6:.3f} МПа "
              f"({100 * coolant_loss / chamber.pressure_pa:.2f}% от давления в камере, "
              f"{100 * coolant_loss / inlet['pressure_pa']:.2f}% от давления подачи)")
        if coolant_loss >= inlet["pressure_pa"]:
            print("Заданного давления подачи недостаточно для расчётного расхода.")
    if thermal is not None:
        heating = "с излучением" if radiation is not None else "от конвекции"
        print(f"Пробный подогрев охладителя {heating}: {coolant_inlet_temperature:.2f} → "
              f"{coolant_outlet_temperature:.2f} К, тепловая мощность {heat / 1e6:.3f} МВт")
        if rows[0].get("convection_B_extrapolated"):
            print(f"Коэффициент B: линейная экстраполяция рис. 4.4 для k={chamber.gamma:.4f}.")
    if head_note is not None:
        print(head_note)
    if radiation is not None:
        print(f"Базовый лучистый поток в камере: {chamber_radiative_flux / 1e6:.3f} МВт/м²")
        if rows[0]["radiation_h2o_beta_extrapolated"]:
            print(f"Поправка H₂O: {rows[0]['radiation_h2o_beta']:.4f}, "
                  f"линейная экстраполяция до {chamber.temperature_k:.0f} К.")
    for check in checks:
        if thermal is not None and check is critical_check:
            status = "выше Tкр" if check.first_exceeded is not None else "не выше Tкр"
            print(f"Температура охладителя на выходе: {check.maximum:.2f} К, "
                  f"Tкр={check.limit:g} К ({status}).")
            continue
        if check.first_exceeded is not None:
            row = check.first_exceeded
            print(f"{check.name}: {check.maximum:.2f} {check.unit}. Предел "
                  f"{check.limit:g} {check.unit} не соблюдён. Первое нарушение по ходу охладителя "
                  f"в сечении {row['i']} (x={row['x_m']:.4f} м).")
    print(f"Таблица: {output.resolve()}")
    if excel is not None:
        print(f"Отчёт Excel: {excel.resolve()}")
    if plot is not None:
        print(f"График сетки: {plot.resolve()}")


if __name__ == "__main__":
    main()
