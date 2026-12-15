"""Geometry of smooth and ribbed cooling passages."""

import math
from bisect import bisect_right
from dataclasses import dataclass


@dataclass(frozen=True)
class RectangularRibs:
    wall_m: float
    height_m: float
    rib_m: float
    max_pitch_m: float
    throat_count: int

    @classmethod
    def from_config(cls, config, throat_diameter):
        wall, height, rib, min_pitch, max_pitch = (
            config[name] / 1000 for name in (
                "wall_mm", "channel_height_mm", "rib_thickness_mm",
                "throat_min_pitch_mm", "max_pitch_mm",
            )
        )
        if not all(math.isfinite(value) and value > 0 for value in (wall, height, rib, min_pitch, max_pitch)):
            raise ValueError("Размеры стенки, каналов, рёбер и шага должны быть положительными.")
        if not rib < min_pitch < max_pitch:
            raise ValueError("Толщина ребра должна быть меньше минимального шага, а тот — меньше максимального.")
        circumference = math.pi * (throat_diameter + 2 * wall + height)
        # Round down to an even count for paired milling without violating the minimum throat pitch.
        count = 2 * math.floor(circumference / (2 * min_pitch))
        if count < 2 or circumference / count >= max_pitch:
            raise ValueError("Заданные ограничения шага несовместимы с парным оребрением в горле.")
        return cls(wall, height, rib, max_pitch, count)

    @property
    def rib_height_m(self):
        return self.height_m

    def geometry_at(self, diameter):
        mean_diameter = diameter + 2 * self.wall_m + self.height_m
        circumference = math.pi * mean_diameter
        count = self.throat_count
        while circumference / count >= self.max_pitch_m * (1 - 1e-12):
            count *= 2
        pitch = circumference / count
        width = pitch - self.rib_m
        if width <= 0:
            raise ValueError("Рёбра перекрывают канал. Проверь толщину ребра и шаг.")
        channel_area = self.height_m * width
        return {
            "coolant_mean_D_m": mean_diameter,
            "rib_count": count,
            "rib_pitch_m": pitch,
            "channel_width_m": width,
            "coolant_flow_area_m2": channel_area * count,
            "coolant_hydraulic_D_m": 2 * channel_area / (width + self.height_m),
            "hot_wall_thickness_m": self.wall_m,
        }

    def mark_pitch_transitions(self, contour):
        points = list(contour)
        count = self.throat_count
        max_diameter = 2 * max(point[1] for point in contour)
        while True:
            diameter = count * self.max_pitch_m / math.pi - 2 * self.wall_m - self.height_m
            if diameter > max_diameter:
                break
            target = diameter / 2
            # At exact contour knots, retain their radius and combine the labels.
            for index, (x, radius, label) in enumerate(contour):
                if math.isclose(radius, target, rel_tol=1e-12):
                    points.append((x, radius, "смена числа рёбер"))
                if index + 1 == len(contour):
                    break
                next_x, next_radius, _ = contour[index + 1]
                if (radius - target) * (next_radius - target) < 0:
                    if any(math.isclose(value, target, rel_tol=1e-12) for value in (radius, next_radius)):
                        continue
                    crossing = x + (next_x - x) * ((target - radius) / (next_radius - radius))
                    points.append((crossing, target, "смена числа рёбер"))
            count *= 2

        merged = {}
        for x, radius, label in points:
            previous = merged.get(x)
            labels = " / ".join(name for name in ((previous[1] if previous else ""), label) if name)
            merged[x] = radius, labels
        return [(x, radius, label) for x, (radius, label) in sorted(merged.items())]


@dataclass(frozen=True)
class CorrugatedInsert(RectangularRibs):
    flank_angle_rad: float

    @classmethod
    def from_config(cls, config, throat_diameter):
        base = RectangularRibs.from_config(config, throat_diameter)
        angle = config["corrugation_angle_deg"]
        if not math.isfinite(angle) or not 0 < angle < 90:
            raise ValueError("В cooling.corrugation_angle_deg нужен угол больше 0 и меньше 90°.")
        if base.rib_m >= base.height_m:
            raise ValueError("Для гофра cooling.rib_thickness_mm должна быть меньше cooling.channel_height_mm.")
        insert = cls(base.wall_m, base.height_m, base.rib_m, base.max_pitch_m, base.throat_count,
                     math.radians(angle))
        insert.geometry_at(throat_diameter)
        return insert

    @property
    def rib_height_m(self):
        return (self.height_m - self.rib_m) / math.sin(self.flank_angle_rad)

    def geometry_at(self, diameter):
        geometry = super().geometry_at(diameter)
        # Longitudinal channels: the circumferential half-wave pitch is normal to the ribs.
        pitch = geometry["rib_pitch_m"]
        projection = self.height_m / math.tan(self.flank_angle_rad)
        flat_width = pitch - projection
        if flat_width < 0:
            raise ValueError("Площадка гофра имеет отрицательную ширину. Проверь угол, высоту и шаг гофра.")
        flank = math.hypot(self.height_m - self.rib_m, projection)
        # §5.2, pp. 48–49: area and wetted perimeter of one half-wave channel.
        area = pitch * self.height_m - self.rib_m * (flank + flat_width)
        if area <= 0:
            raise ValueError("Проходная площадь канала гофра должна быть положительной.")
        perimeter = 2 * (pitch + flank)
        geometry.update(
            coolant_flow_area_m2=area * geometry["rib_count"],
            coolant_hydraulic_D_m=4 * area / perimeter,
            # Use an equal-area rectangular width only for the friction shape correction.
            channel_width_m=area / self.height_m,
            corrugation_wave_pitch_m=2 * pitch,
            corrugation_flat_width_m=flat_width,
            corrugation_rib_height_m=self.rib_height_m,
        )
        return geometry

@dataclass(frozen=True)
class AnnularPassage:
    wall_m: float
    height_m: float

    @classmethod
    def from_config(cls, config):
        for key in ("wall_mm", "channel_height_mm"):
            if not math.isfinite(config[key]) or config[key] <= 0:
                raise ValueError(f"В cooling.{key} нужен положительный размер в миллиметрах.")
        return cls(config["wall_mm"] / 1000, config["channel_height_mm"] / 1000)

    def geometry_at(self, diameter):
        # §5.2, p. 48: the annulus extends from the outer face of the hot wall.
        mean_diameter = diameter + 2 * self.wall_m + self.height_m
        return {
            "coolant_mean_D_m": mean_diameter,
            "annular_gap_m": self.height_m,
            "coolant_flow_area_m2": math.pi * mean_diameter * self.height_m,
            "coolant_hydraulic_D_m": 2 * self.height_m,
            "hot_wall_thickness_m": self.wall_m,
        }


def section_boundaries(contour, config):
    anchors = {label: x for x, _, label in contour if label}
    boundaries = []
    for index, section in enumerate(config, 1):
        start = section["start_at"]
        if start not in anchors:
            raise ValueError(f"В cooling.sections[{index}].start_at неизвестная точка {start!r}. "
                             f"Доступные точки: {', '.join(anchors)}.")
        boundaries.append((anchors[start], section["name"]))
    if not boundaries or boundaries[0][0] != contour[0][0]:
        raise ValueError("Первая секция охлаждения должна начинаться у головки.")
    if any(b[0] <= a[0] for a, b in zip(boundaries, boundaries[1:])) or boundaries[-1][0] >= contour[-1][0]:
        raise ValueError("Начала секций охлаждения должны идти по порядку и находиться до среза.")
    return boundaries


def add_cooling_geometry(rows, passage, boundaries):
    starts = [x for x, _ in boundaries]
    for row in rows:
        index = bisect_right(starts, row["x_m"]) - 1
        row.update(cooling_section=boundaries[index][1], **passage.geometry_at(row["D_m"]))


def add_coolant_inlet(rows, inlet):
    location = inlet["at"]
    temperature = inlet["temperature_k"]
    pressure = inlet["pressure_pa"]
    if location not in ("головка", "срез"):
        raise ValueError('В cooling.inlet.at укажи "головка" или "срез".')
    if not all(
        type(value) in (float, int) and math.isfinite(value) and value > 0
        for value in (temperature, pressure)
    ):
        raise ValueError("Температура и давление подачи должны быть положительными числами в К и Па.")

    flow_rows = rows if location == "головка" else reversed(rows)
    for order, row in enumerate(flow_rows, start=1):
        row["coolant_flow_order"] = order
        row["coolant_inlet_T_K"] = temperature if order == 1 else ""
        row["coolant_inlet_p_Pa"] = pressure if order == 1 else ""


def coolant_paths(rows):
    """Return each circuit in flow order, without connecting separate inlets."""
    circuits = {}
    for row in rows:
        circuits.setdefault(row.get("coolant_circuit", ""), []).append(row)
    return [sorted(path, key=lambda row: row["coolant_flow_order"]) for path in circuits.values()]


def add_split_coolant_inlets(rows, inlet, split_x):
    split = next((index for index, row in enumerate(rows) if row["x_m"] == split_x), None)
    if split is None or not 0 < split < len(rows) - 1:
        raise ValueError("Для двойной подачи нужна точка начала сужения внутри сетки.")
    # Each side of the interface has its own wall and coolant state at the same x.
    upstream_end = dict(rows[split], dx_to_next_m="", ds_to_next_m="", wall_area_to_next_m2="",
                        cooling_section=rows[split - 1]["cooling_section"])
    rows.insert(split, upstream_end)
    second = {
        "at": "головка",
        "temperature_k": inlet.get("second_temperature_k", inlet["temperature_k"]),
        "pressure_pa": inlet.get("second_pressure_pa", inlet["pressure_pa"]),
    }
    for name, path, supply in (
        ("Камера", rows[:split + 1], dict(inlet, at="головка")),
        ("Сужение и сопло", rows[split + 1:], second),
    ):
        add_coolant_inlet(path, supply)
        for row in path:
            row["coolant_circuit"] = name
    for index, row in enumerate(rows, 1):
        row["i"] = index
