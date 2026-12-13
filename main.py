"""Calculate the chamber and gas properties along its contour in one run."""

import argparse
import tomllib
from pathlib import Path

from calculation import CalculationResult, run_calculation
from sections.config import read_config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).resolve().with_name("variant.toml"),
        help="Файл настроек. По умолчанию variant.toml рядом с main.py.",
    )
    args = parser.parse_args()
    try:
        config = read_config(args.config)
        result = run_calculation(config, output_dir=args.config.parent, config_path=args.config)
    except ImportError as error:
        parser.error(f"Установи зависимости: python -m pip install -r sections/requirements.txt. {error}")
    except tomllib.TOMLDecodeError as error:
        parser.error(f"Ошибка формата TOML в {args.config}: {error}")
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    _print_result(result)


def _print_result(result: CalculationResult):
    chamber = result.chamber
    rows = result.rows
    inlet = result.inlet
    throat = min(rows, key=lambda row: row["D_m"])
    print(f"Массовое отношение O/F: {chamber.mixture_ratio:.4f}")
    print(f"Коэффициент избытка окислителя: {chamber.excess_oxidizer:.4f}")
    print(f"Пустотный удельный импульс: {chamber.exhaust_velocity_m_s:.2f} м/с")
    print(f"Номинальный расход: {chamber.mass_flow_kg_s:.2f} кг/с")
    print(f"Ядро потока: T₀={chamber.temperature_k:.2f} К, k={chamber.gamma:.4f}, "
          f"R={chamber.gas_constant:.2f} Дж/(кг·К)")
    print(f"Диаметры горла и среза: {throat['D_m']:.4f} м и {rows[-1]['D_m']:.4f} м")
    if chamber.nozzle_note:
        print(chamber.nozzle_note)
    print(f"Записано сечений: {len(rows)}")
    if result.passage_type is not None:
        if result.passage_type == "corrugated":
            print("Тракт с продольной гофрированной проставкой. "
                  "Поправка на форму канала для трения приближённая.")
        if result.passage_type == "annular":
            print(f"Гладкий кольцевой тракт. Секций охлаждения: {len(result.boundaries)}.")
        else:
            print(f"Секций охлаждения: {len(result.boundaries)}; рёбер в горле: {throat['rib_count']}")
    if inlet is not None and not result.cooling_circuits:
        direction = "к срезу" if inlet["at"] == "головка" else "к головке"
        print(f"Подача охладителя: {inlet['at']} → {direction}; "
              f"{inlet['temperature_k']:.2f} К, {inlet['pressure_pa'] / 1e6:.3f} МПа")
    if result.coolant is not None:
        coolant = result.coolant
        print(f"Охладитель: {coolant.name}, расход {coolant.mass_flow_kg_s:.2f} кг/с")
        if coolant.uses_appendix_properties:
            print("Свойства охладителя: приложение А, по температуре и табличному давлению.")
        for circuit in result.cooling_circuits:
            temperatures = (f", T={circuit.thermal.inlet_temperature_k:.2f} → "
                            f"{circuit.thermal.outlet_temperature_k:.2f} К" if circuit.thermal else "")
            print(f"{circuit.name}: {circuit.mass_flow_kg_s:.2f} кг/с, "
                  f"p={circuit.inlet_pressure_pa / 1e6:.3f} → {circuit.outlet_pressure_pa / 1e6:.3f} МПа"
                  f"{temperatures}")
        if not result.cooling_circuits:
            print(f"Потери на трение: {coolant.friction_loss_pa / 1e6:.3f} МПа "
                  f"({100 * coolant.friction_loss_pa / chamber.pressure_pa:.2f}% от давления в камере, "
                  f"{100 * coolant.friction_loss_pa / inlet['pressure_pa']:.2f}% от давления подачи)")
        if result.coolant_supply_insufficient:
            print("Заданного давления подачи недостаточно для расчётного расхода.")
    if result.thermal is not None:
        thermal = result.thermal
        heating = "с излучением" if result.chamber_radiative_flux_w_m2 is not None else "от конвекции"
        if result.cooling_circuits:
            print(f"Суммарная тепловая мощность {heating}: {thermal.heat_w / 1e6:.3f} МВт")
        else:
            print(f"Пробный подогрев охладителя {heating}: {thermal.inlet_temperature_k:.2f} → "
                  f"{thermal.outlet_temperature_k:.2f} К, тепловая мощность {thermal.heat_w / 1e6:.3f} МВт")
        if rows[0].get("convection_B_extrapolated"):
            print(f"Коэффициент B: линейная экстраполяция рис. 4.4 для k={chamber.gamma:.4f}.")
    if result.head_note is not None:
        print(result.head_note)
    if result.chamber_radiative_flux_w_m2 is not None:
        print(f"Базовый лучистый поток в камере: {result.chamber_radiative_flux_w_m2 / 1e6:.3f} МВт/м²")
        if rows[0]["radiation_h2o_beta_extrapolated"]:
            print(f"Поправка H₂O: {rows[0]['radiation_h2o_beta']:.4f}, "
                  f"линейная экстраполяция до {chamber.temperature_k:.0f} К.")
    for check in result.checks:
        if check is result.critical_check:
            status = "выше Tкр" if check.first_exceeded is not None else "не выше Tкр"
            print(f"Температура охладителя на выходе: {check.maximum:.2f} К, "
                  f"Tкр={check.limit:g} К ({status}).")
            continue
        if check.first_exceeded is not None:
            row = check.first_exceeded
            print(f"{check.name}: {check.maximum:.2f} {check.unit}. Предел "
                  f"{check.limit:g} {check.unit} не соблюдён. Первое нарушение по ходу охладителя "
                  f"в сечении {row['i']} (x={row['x_m']:.4f} м).")
    print(f"Таблица: {result.csv_path}")
    if result.word_path is not None:
        print(f"Отчёт Word: {result.word_path}")
    if result.excel_path is not None:
        print(f"Отчёт Excel: {result.excel_path}")
    if result.mesh_plot_path is not None:
        print(f"График сетки: {result.mesh_plot_path}")


if __name__ == "__main__":
    main()
