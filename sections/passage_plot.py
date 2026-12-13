"""Draw a local cross-section of the coolant passage."""

from math import cos, radians, sin


def build_passage_figure(config, row):
    from matplotlib.figure import Figure
    from matplotlib.patches import Polygon, Rectangle

    figure = Figure(figsize=(5.4, 2.8), layout="constrained")
    axes = figure.add_subplot()
    height = config["channel_height_mm"]
    wall = row["hot_wall_thickness_m"] * 1000
    kind = config.get("passage_type", "rectangular")
    pitch = row.get("rib_pitch_m", height / 1000) * 1000
    width = 3 * pitch
    metal, liquid = "#75879b", "#d9effa"
    axes.add_patch(Rectangle((0, -wall), width, wall, color=metal))
    axes.add_patch(Rectangle((0, 0), width, height, color=liquid))
    axes.plot((0, width), (height, height), color=metal, lw=2)
    axes.annotate(f"Огневая стенка · {wall:g} мм", (width / 2, -wall), xytext=(0, -8),
                  textcoords="offset points", ha="center", va="top", fontsize=8)

    if kind == "rectangular":
        rib = config["rib_thickness_mm"]
        for index in range(3):
            axes.add_patch(Rectangle((index * pitch, 0), rib, height, color=metal))
        axes.set_title("Прямоугольные рёбра")
    elif kind == "corrugated":
        angle = radians(config["corrugation_angle_deg"])
        thickness = config["rib_thickness_mm"]
        rise = height - thickness
        flank = height * cos(angle) / sin(angle)
        flat = row["corrugation_flat_width_m"] * 1000
        points = [(0, 0)]
        for index in range(3):
            offset = index * pitch
            bottom, top = (0, rise) if index % 2 == 0 else (rise, 0)
            points += [(offset, bottom), (offset + flat, bottom), (offset + flat + flank, top)]
        axes.add_patch(Polygon(points + [(x, y + thickness) for x, y in reversed(points)],
                               closed=True, color=metal, linewidth=0))
        axes.set_title("Продольная гофрированная проставка")
    else:
        axes.set_title("Развёртка кольцевого зазора")

    def dimension(start, end, value, offset):
        axes.annotate("", end, start, arrowprops={"arrowstyle": "<->", "color": "#22394f"})
        x, y = ((a + b) / 2 for a, b in zip(start, end))
        axes.annotate(value, (x, y), xytext=offset, textcoords="offset points", color="#22394f",
                      ha="center", va="center", fontsize=9)

    dimension((width + 0.25 * pitch, 0), (width + 0.25 * pitch, height),
              f"h = {height:g} мм", (28, 0))
    if kind != "annular":
        dimension((0, height + 0.30 * height), (pitch, height + 0.30 * height),
                  f"t = {pitch:.2f} мм", (0, 10))
    axes.set_xlim(-0.15 * pitch, width + 1.8 * pitch)
    axes.set_ylim(-wall - 0.45 * height, 1.75 * height)
    axes.set_aspect("equal")
    axes.axis("off")
    return figure
