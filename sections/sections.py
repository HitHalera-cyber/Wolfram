"""Generate axial stations and a first-pass 1D ideal-gas state from a contour CSV."""

import argparse
import csv
import math
import tomllib
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from pathlib import Path

if __package__:
    from .cea_support import create_cea
else:
    from cea_support import create_cea


def load_profile(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        points = [
            (float(row["x_m"]), float(row["r_m"]), (row.get("point") or "").strip())
            for row in csv.DictReader(stream)
        ]
    if len(points) < 3 or any(
        not math.isfinite(x) or not math.isfinite(r) or r <= 0 for x, r, _ in points
    ):
        raise ValueError("Нужны минимум три точки с конечными x и положительными r.")
    if any(b[0] <= a[0] for a, b in zip(points, points[1:])):
        raise ValueError("Координаты x должны строго возрастать.")
    return points


def area_ratio(mach, gamma):
    factor = (2 + (gamma - 1) * mach**2) / (gamma + 1)
    return factor ** ((gamma + 1) / (2 * (gamma - 1))) / mach


def mach_at_section(ratio, gamma, downstream):
    if math.isclose(ratio, 1, rel_tol=0, abs_tol=1e-12):
        return 1.0
    left, right = (1.0, 2.0) if downstream else (0.0, 1.0)
    if downstream:
        while area_ratio(right, gamma) < ratio:
            right *= 2
    for _ in range(60):
        middle = (left + right) / 2
        if (area_ratio(middle, gamma) < ratio) == downstream:
            left = middle
        else:
            right = middle
    return (left + right) / 2


def relative_grid(points, throat, count, throat_fraction, refinement):
    axes = [point[0] for point in points]
    start, end = axes[0], axes[-1]
    throat_x = axes[throat]
    margin = (end - start) * throat_fraction
    fine_start = max(start, throat_x - margin)
    fine_end = min(end, throat_x + margin)
    contraction_start = next(
        index for index in range(throat) if points[index + 1][1] < points[index][1]
    )
    labels = {x: label for x, _, label in points if label}
    boundaries = sorted({
        start, end, throat_x, axes[contraction_start], fine_start, fine_end, *labels
    })
    if count < len(boundaries):
        raise ValueError(f"Для заданных границ нужно минимум {len(boundaries)} сечений.")

    intervals = list(zip(boundaries, boundaries[1:]))
    weights = [
        (right - left) * (refinement if fine_start <= left < fine_end else 1)
        for left, right in intervals
    ]
    remaining = count - len(boundaries)
    total_weight = sum(weights)
    shares = [remaining * weight / total_weight for weight in weights]
    segments = [1 + math.floor(share) for share in shares]
    order = sorted(range(len(shares)), key=lambda index: shares[index] % 1, reverse=True)
    for index in order[:count - 1 - sum(segments)]:
        segments[index] += 1

    stations = []
    for (left, right), parts in zip(intervals, segments):
        for part in range(parts):
            x = left + (right - left) * (part / parts)
            index = bisect_right(axes, x) - 1
            xa, ra, _ = points[index]
            xb, rb, _ = points[index + 1]
            radius = ra + (rb - ra) * ((x - xa) / (xb - xa))
            stations.append((x, radius, labels.get(x, "")))
    stations.append(points[-1])
    return stations


@dataclass(frozen=True)
class GradedMesh:
    base_step_m: float
    growth_ratio: float
    throat_layers: int

    def stations(self, points, throat):
        axes = [point[0] for point in points]
        start, end = axes[0], axes[-1]
        throat_x = axes[throat]
        contraction_x = next(
            left[0] for left, right in zip(points[:throat], points[1:throat + 1])
            if right[1] < left[1]
        )
        labels = {x: label for x, _, label in points if label}
        anchors = sorted({start, contraction_x, throat_x, end, *labels})

        def distance_from_throat(length):
            weights = [self.growth_ratio**-i for i in reversed(range(self.throat_layers))]
            uniform_count = max(0, math.ceil(length / self.base_step_m - sum(weights)))
            weights.extend([1.0] * uniform_count)
            step = length / sum(weights)
            distances = []
            distance = 0.0
            for weight in weights[:-1]:
                distance += step * weight
                distances.append(distance)
            return distances

        candidates = [
            throat_x - d for d in distance_from_throat(throat_x - contraction_x)
        ] + [
            throat_x + d for d in distance_from_throat(end - throat_x)
        ]
        cylinder_length = contraction_x - start
        cylinder_count = math.ceil(cylinder_length / self.base_step_m)
        candidates.extend(start + cylinder_length * i / cylinder_count for i in range(1, cylinder_count))

        # Keep the exact anchors when a mesh point lands on a required section.
        tolerance = 1e-12 * (end - start)
        for x in candidates:
            i = bisect_left(anchors, x)
            if ((i > 0 and x - anchors[i - 1] <= tolerance)
                    or (i < len(anchors) and anchors[i] - x <= tolerance)):
                continue
            anchors.insert(i, x)

        stations = []
        for x in anchors[:-1]:
            i = bisect_right(axes, x) - 1
            xa, ra, _ = points[i]
            xb, rb, _ = points[i + 1]
            radius = ra + (rb - ra) * (x - xa) / (xb - xa)
            stations.append((x, radius, labels.get(x, "")))
        return [*stations, points[-1]]


def make_sections(points, max_step, throat_step, t0, p0, gamma, gas_constant, *, mesh=None, section_flow=None):
    throat = min(range(len(points)), key=lambda index: points[index][1])
    if not 0 < throat < len(points) - 1:
        raise ValueError("Критическое сечение должно находиться внутри контура.")
    if sum(r == points[throat][1] for _, r, _ in points) != 1:
        raise ValueError("Для данной модели нужен единственный минимум радиуса.")
    throat_x, throat_radius, _ = points[throat]
    axes = [x for x, _, _ in points]
    if mesh is None:
        stations = []
        for index, (left, right) in enumerate(zip(points, points[1:])):
            local_step = throat_step if index in (throat - 1, throat) else max_step
            count = math.ceil((right[0] - left[0]) / local_step)
            for part in range(count):
                fraction = part / count
                x = left[0] + fraction * (right[0] - left[0])
                r = left[1] + fraction * (right[1] - left[1])
                stations.append((x, r, left[2] if part == 0 else ""))
        stations.append(points[-1])
    elif isinstance(mesh, GradedMesh):
        stations = mesh.stations(points, throat)
    else:
        stations = relative_grid(points, throat, *mesh)

    rows = []
    for i, (x, radius, label) in enumerate(stations):
        diameter = 2 * radius
        ratio = (radius / throat_radius) ** 2
        if section_flow is None:
            mach = mach_at_section(ratio, gamma, x > throat_x)
            temperature = t0 / (1 + (gamma - 1) * mach**2 / 2)
            pressure = p0 * (temperature / t0) ** (gamma / (gamma - 1))
            density = pressure / (gas_constant * temperature)
            velocity = mach * math.sqrt(gamma * gas_constant * temperature)
            local_gamma = gamma
        else:
            mach, temperature, pressure, density, velocity, local_gamma = section_flow(ratio, x > throat_x)
        dx = ds = wall_area = ""
        if i < len(stations) - 1:
            next_x, next_radius, _ = stations[i + 1]
            dx = next_x - x
            first_knot = bisect_right(axes, x)
            last_knot = bisect_left(axes, next_x)
            vertices = [(x, radius, ""), *points[first_knot:last_knot], (next_x, next_radius, "")]
            ds = wall_area = 0.0
            for (xa, ra, _), (xb, rb, _) in zip(vertices, vertices[1:]):
                length = math.hypot(xb - xa, rb - ra)
                ds += length
                wall_area += math.pi * (ra + rb) * length
        if x == throat_x:
            zone = "критическое сечение"
        elif x > throat_x:
            zone = "закритическая часть"
        else:
            interval = max(0, bisect_right(axes, x) - 1)
            zone = (
                "цилиндрическая часть"
                if points[interval][1] == points[interval + 1][1]
                else "сужающаяся часть"
            )
        rows.append({
            "i": i + 1, "x_m": x, "point": label, "zone": zone,
            "D_m": diameter, "D_over_D_throat": radius / throat_radius,
            "F_m2": math.pi * radius**2, "F_over_F_throat": ratio,
            "dx_to_next_m": dx, "ds_to_next_m": ds,
            "wall_area_to_next_m2": wall_area,
            "Mach": mach, "T_K": temperature, "p_Pa": pressure,
            "rho_kg_m3": density, "u_m_s": velocity, "gamma": local_gamma,
            "beta": velocity / math.sqrt(2 * gamma * gas_constant * t0 / (gamma - 1)),
        })
    return rows


def gas_from_config(gas):
    source = gas.get("source", "manual")
    pressure = gas["p0_pa"]
    if source == "manual":
        return gas["t0_k"], pressure, gas["gamma"], gas["gas_constant_j_kg_k"]
    if source != "rocketcea":
        raise ValueError('gas.source должен быть "rocketcea" или "manual".')

    mixture_ratio = gas["mixture_ratio"]
    if any(not math.isfinite(value) or value <= 0 for value in (pressure, mixture_ratio)):
        raise ValueError("Для RocketCEA нужны положительные давление и отношение O/F.")
    try:
        cea = create_cea(
            oxName=gas["oxidizer"], fuelName=gas["fuel"],
            pressure_units="Pa", temperature_units="K",
        )
    except ImportError as error:
        raise ValueError(
            "RocketCEA не загрузился. Установи его в интерпретатор IDE "
            "командой python -m pip install -r sections/requirements.txt. "
            f"Подробности: {error}"
        ) from error

    _, _, temperature, molar_mass, gamma = cea.get_IvacCstrTc_ChmMwGam(
        Pc=pressure, MR=mixture_ratio,
    )
    if not math.isfinite(molar_mass) or molar_mass <= 0:
        raise ValueError("RocketCEA не вернул положительную молярную массу продуктов сгорания.")
    gas_constant = 8314.46261815324 / molar_mass  # RocketCEA returns kg/kmol.
    return temperature, pressure, gamma, gas_constant


def mesh_from_config(grid):
    method = grid.get("method", "relative")
    if method == "graded":
        step, ratio, layers = grid["base_step_m"], grid["growth_ratio"], grid["throat_layers"]
        if not math.isfinite(step) or step <= 0:
            raise ValueError("В mesh.base_step_m нужен положительный шаг в метрах.")
        if not math.isfinite(ratio) or ratio <= 1:
            raise ValueError("В mesh.growth_ratio нужен коэффициент больше 1.")
        if type(layers) is not int or layers < 1:
            raise ValueError("mesh.throat_layers должно быть положительным целым числом.")
        return GradedMesh(step, ratio, layers)
    if method != "relative":
        raise ValueError('Для mesh.method выбери "graded" или "relative".')
    count = grid["sections"]
    fraction = grid["throat_half_width_fraction"]
    refinement = grid["throat_refinement"]
    if type(count) is not int or count < 3:
        raise ValueError("mesh.sections должно быть целым числом не меньше 3.")
    if not 0 <= fraction <= 1 or not math.isfinite(refinement) or refinement < 1:
        raise ValueError("Доля длины должна быть от 0 до 1, коэффициент сгущения от 1.")
    return count, fraction, refinement


def write_sections(output, rows):
    with output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, help="Файл настроек TOML. По умолчанию variant.toml рядом со скриптом."
    )
    parser.add_argument("profile", type=Path, nargs="?")
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--t0", type=float, help="Температура торможения, К")
    parser.add_argument("--p0", type=float, help="Давление торможения, Па")
    parser.add_argument("--gamma", type=float)
    parser.add_argument("--gas-constant", type=float, help="Дж/(кг·К)")
    parser.add_argument("--step", type=float, help="Максимальный шаг сетки, м")
    parser.add_argument("--throat-step", type=float, help="Шаг рядом с горлом, м")
    args = parser.parse_args()
    if all(value is None for value in vars(args).values()):
        args.config = Path(__file__).resolve().with_name("variant.toml")
    try:
        mesh = None
        if args.config is not None:
            if any(value is not None for key, value in vars(args).items() if key != "config"):
                raise ValueError("С --config достаточно указать только путь к TOML.")
            with args.config.open("rb") as stream:
                config = tomllib.load(stream)
            base = args.config.parent
            args.profile = base / config["files"]["profile"]
            args.output = base / config["files"]["output"]
            mesh = mesh_from_config(config["mesh"])
            args.t0, args.p0, args.gamma, args.gas_constant = gas_from_config(config["gas"])
        else:
            if args.profile is None or args.output is None:
                raise ValueError("Укажи --config или два пути и параметры газа.")
            args.step = 0.03 if args.step is None else args.step
            args.throat_step = 0.01 if args.throat_step is None else args.throat_step
            if not math.isfinite(args.step) or not 0 < args.throat_step <= args.step:
                raise ValueError("Нужны положительные шаги, шаг возле горла не больше основного.")
        values = (args.t0, args.p0, args.gamma, args.gas_constant)
        if any(value is None or not math.isfinite(value) or value <= 0 for value in values):
            raise ValueError("Нужны положительные конечные параметры газа.")
        if args.gamma <= 1:
            raise ValueError("gamma должно быть больше 1.")
        if args.profile.resolve() == args.output.resolve():
            raise ValueError("Для таблицы сечений укажи отдельный выходной файл.")
        if args.config is not None and args.config.resolve() == args.output.resolve():
            raise ValueError("Выходной CSV должен отличаться от файла настроек.")
        points = load_profile(args.profile)
        rows = make_sections(
            points, args.step, args.throat_step, args.t0, args.p0, args.gamma, args.gas_constant,
            mesh=mesh,
        )
        write_sections(args.output, rows)
    except (OSError, KeyError, TypeError, ValueError) as error:
        parser.error(str(error))
    print(f"Ядро потока: T₀={args.t0:.2f} К, k={args.gamma:.4f}, R={args.gas_constant:.2f} Дж/(кг·К)")
    print(f"Записано сечений: {len(rows)}")


if __name__ == "__main__":
    main()
