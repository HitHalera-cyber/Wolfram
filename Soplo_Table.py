import csv
import math
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Tuple, Union

# ==========================================================
# 1. НАСТРОЙКА ПУТИ К ФАЙЛУ И ВХОДНЫХ ПАРАМЕТРОВ
# ==========================================================
# Папка, в которой лежит файл Soplo_Table.csv:
# По умолчанию — та же папка, где находится сам скрипт.
DATA_DIR = Path(__file__).resolve().parent
# Для подпапки рядом со скриптом:
# DATA_DIR = Path(__file__).resolve().parent / "data"
# Для произвольного пути:
# DATA_DIR = Path(r"C:\path\to\folder")

TABLE_FILENAME = "Soplo_Table.csv"

# Входные параметры сопла:
K_INPUT = 1.15          # Показатель адиабаты k (1.10 ... 1.25)
D_A_INPUT = 1.6544      # Относительный диаметр среза сопла D_a = d_a / d_кр
TWO_BETA_A_INPUT = 16   # Угол конусности на срезе 2*beta_a, град (0 ... 26)


# ==========================================================
# 2. ЗАГРУЗКА ТАБЛИЦЫ И ИНТЕРПОЛЯЦИЯ
# ==========================================================
@lru_cache(maxsize=4)
def load_nozzle_tables(
    filepath: Union[str, Path],
) -> Dict[float, Dict[float, List[Tuple[float, float, float]]]]:
    """
    Считывает CSV-файл со столбцами (k, 2beta_a, beta_m, x, D).
    Возвращает словарь:
        data[k][two_beta_a] = [(D, beta_m, x), ...]
    отсортированный по возрастанию D.
    """
    path = Path(filepath).expanduser().resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Файл с таблицами не найден: {path}")

    data: Dict[float, Dict[float, List[Tuple[float, float, float]]]] = {}

    with path.open(mode="r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            raise ValueError("CSV-файл пуст или не содержит заголовков.")

        clean_fields = [name.strip() for name in reader.fieldnames]
        reader.fieldnames = clean_fields

        required = {"k", "2beta_a", "beta_m", "x", "D"}
        if not required.issubset(set(clean_fields)):
            raise ValueError(
                f"Неверный формат заголовка CSV. Ожидались столбцы: {sorted(required)}"
            )

        for row in reader:
            k_val = float(row["k"])
            angle = float(row["2beta_a"])
            beta_m = float(row["beta_m"])
            x_val = float(row["x"])
            d_val = float(row["D"])
            data.setdefault(k_val, {}).setdefault(angle, []).append(
                (d_val, beta_m, x_val)
            )

    for k_dict in data.values():
        for angle in k_dict:
            k_dict[angle].sort(key=lambda item: item[0])

    return data


def _find_bracket(values: List[float], target: float, name: str) -> Tuple[float, float]:
    """Находит ближайшие табличные границы v1 <= target <= v2."""
    eps = 1e-12
    if target < values[0] - eps or target > values[-1] + eps:
        raise ValueError(
            f"Параметр {name}={target} выходит за пределы таблицы "
            f"[{values[0]}, {values[-1]}]."
        )

    target = max(values[0], min(values[-1], target))

    for i in range(len(values) - 1):
        v1, v2 = values[i], values[i + 1]
        if abs(target - v1) <= eps:
            return v1, v1
        if abs(target - v2) <= eps:
            return v2, v2
        if v1 < target < v2:
            return v1, v2

    return values[-1], values[-1]


def _interp_by_D(
    points: List[Tuple[float, float, float]],
    D_a: float,
    k_val: float,
    angle: float,
) -> Tuple[float, float]:
    """Линейная интерполяция beta_m и x_a по D_a при фиксированных k и 2*beta_a."""
    eps = 1e-12
    d_min, d_max = points[0][0], points[-1][0]
    if D_a < d_min - eps or D_a > d_max + eps:
        raise ValueError(
            f"D_a={D_a} выходит за пределы таблицы для k={k_val}, "
            f"2*beta_a={angle:g}° (допустимый диапазон: [{d_min}, {d_max}])."
        )

    D_a = max(d_min, min(d_max, D_a))

    for i in range(len(points) - 1):
        d1, bm1, x1 = points[i]
        d2, bm2, x2 = points[i + 1]
        if d1 <= D_a <= d2:
            if abs(d2 - d1) <= eps:
                return bm1, x1
            t = (D_a - d1) / (d2 - d1)
            return bm1 + t * (bm2 - bm1), x1 + t * (x2 - x1)

    _, bm_last, x_last = points[-1]
    return bm_last, x_last


def _interp_for_k(
    k_table: Dict[float, List[Tuple[float, float, float]]],
    D_a: float,
    two_beta_a: float,
    k_val: float,
) -> Tuple[float, float]:
    """Линейная интерполяция по углу 2*beta_a при фиксированном k."""
    angles = sorted(k_table.keys())
    a1, a2 = _find_bracket(angles, two_beta_a, "2*beta_a")

    if a1 == a2:
        return _interp_by_D(k_table[a1], D_a, k_val, a1)

    bm1, x1 = _interp_by_D(k_table[a1], D_a, k_val, a1)
    bm2, x2 = _interp_by_D(k_table[a2], D_a, k_val, a2)
    t = (two_beta_a - a1) / (a2 - a1)
    return bm1 + t * (bm2 - bm1), x1 + t * (x2 - x1)


def find_nozzle_params(
    k: float,
    D_a: float,
    two_beta_a: float,
    folder: Union[str, Path] = DATA_DIR,
    filename: str = TABLE_FILENAME,
    *,
    extrapolate_k: bool = False,
) -> Tuple[float, float]:
    """
    Находит (beta_m, x_a) с тройной линейной интерполяцией по D_a, 2*beta_a и k.

    Аргументы:
      - k          : показатель адиабаты (1.10 ... 1.25)
      - D_a        : относительный диаметр среза сопла (d_a / d_кр)
      - two_beta_a : угол конусности на срезе 2*beta_a, град (0 ... 26)
      - folder     : папка с CSV-файлом
      - filename   : имя CSV-файла
      - extrapolate_k : разрешает продолжить две крайние строки по k

    Возвращает:
      - beta_m     : угол наклона вектора скорости в точке M, рад
      - x_a        : относительная длина сверхзвуковой части сопла
    """
    filepath = Path(folder) / filename
    tables = load_nozzle_tables(filepath)

    k_values = sorted(tables.keys())
    if not math.isfinite(k) or k <= 1:
        raise ValueError("Для построения сопла нужен конечный показатель адиабаты k > 1.")
    if extrapolate_k and len(k_values) > 1 and k < k_values[0]:
        k1, k2 = k_values[:2]
    elif extrapolate_k and len(k_values) > 1 and k > k_values[-1]:
        k1, k2 = k_values[-2:]
    else:
        k1, k2 = _find_bracket(k_values, k, "k")

    if k1 == k2:
        return _interp_for_k(tables[k1], D_a, two_beta_a, k1)

    bm1, x1 = _interp_for_k(tables[k1], D_a, two_beta_a, k1)
    bm2, x2 = _interp_for_k(tables[k2], D_a, two_beta_a, k2)
    t = (k - k1) / (k2 - k1)
    return bm1 + t * (bm2 - bm1), x1 + t * (x2 - x1)