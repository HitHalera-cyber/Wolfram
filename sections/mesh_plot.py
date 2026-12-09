"""Draw the cooling scheme and the axial calculation sections."""

from bisect import bisect_left, bisect_right

from .cooling import coolant_paths


def build_mesh_figure(contour, rows, *, boundaries=(), inlet=None, detailed=True):
    from matplotlib.figure import Figure

    x, radius, _ = zip(*contour)
    contour_x = [1000 * value for value in x]
    contour_radius = [1000 * value for value in radius]
    locations = [1000 * row["x_m"] for row in rows]
    heights = [500 * row["D_m"] for row in rows]
    critical = min(range(len(rows)), key=heights.__getitem__)

    def section_at(x_mm, radius_mm):
        right = min(bisect_left(locations, x_mm), len(locations) - 1)
        left = max(0, right - 1)
        index = min((left, right), key=lambda point: abs(locations[point] - x_mm))
        return f"№ {rows[index]['i']} · x = {locations[index]:.2f} мм · D = {2 * heights[index]:.2f} мм"

    figure = Figure(figsize=(11, 6), layout="constrained")
    axes_list = figure.subplots(2 if detailed else 1, squeeze=False).flatten()
    for axes in axes_list:
        axes.plot(contour_x, contour_radius, color="tab:blue")
        axes.plot(contour_x, [-value for value in contour_radius], color="tab:blue")
        axes.axhline(0, color="0.5", linewidth=0.6)
        axes.vlines(locations, [-value for value in heights], heights, colors="tab:red", linewidth=0.55)
        axes.vlines(locations[critical], -heights[critical], heights[critical], colors="darkred", linewidth=1.5)
        axes.set(xlabel="Осевое расстояние x, мм", ylabel="Радиальная координата, мм")
        axes.grid(alpha=0.22)
        axes.format_coord = section_at

    overview = axes_list[0]
    extent = 1.16 * max(contour_radius)
    overview.set_ylim(-extent, extent)
    if not detailed:
        return figure

    overview.set_title(f"Расчётная схема · {len(rows)} сечений")
    for start, name in boundaries:
        index = locations.index(1000 * start)
        overview.vlines(locations[index], -heights[index], heights[index], colors="tab:purple", linewidth=1.6)
        overview.annotate(f"{rows[index]['i']}. {name}", (locations[index], heights[index]),
                          xytext=(4, 17), textcoords="offset points", fontsize=8, rotation=15)
    overview.annotate(f"{rows[critical]['i']}. Критическое сечение",
                      (locations[critical], -heights[critical]), xytext=(5, -17),
                      textcoords="offset points", fontsize=8, va="top")
    if inlet is not None and inlet.get("dual_feed"):
        for path, vertical in zip(coolant_paths(rows), (0.18 * extent, -0.18 * extent)):
            start, end = (1000 * row["x_m"] for row in (path[0], path[-1]))
            overview.annotate("", (end, vertical), (start, vertical),
                              arrowprops={"arrowstyle": "->", "color": "tab:green", "linewidth": 1.1})
            overview.annotate(path[0]["coolant_circuit"], (start, vertical), xytext=(3, 5),
                              textcoords="offset points", color="darkgreen", fontsize=8)
    elif inlet is not None:
        source, destination = (-1, 0) if inlet["at"] == "срез" else (0, -1)
        for index, label in ((source, "Вход охладителя"), (destination, "Выход охладителя")):
            overview.annotate(label, (locations[index], 0), xytext=(8 if index == 0 else -8, 8),
                              textcoords="offset points", color="darkgreen", fontsize=8,
                              bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.86},
                              ha="left" if index == 0 else "right")
        overview.annotate("", (locations[destination], 0), (locations[source], 0),
                          arrowprops={"arrowstyle": "->", "color": "tab:green", "linewidth": 1.1})
    detail = axes_list[1]
    detail.set_title("Окрестность критического сечения")
    margin = 4 * max(b - a for a, b in zip(locations, locations[1:]))
    left = max(locations[0], locations[critical] - margin)
    right = min(locations[-1], locations[critical] + margin)
    detail.set_xlim(left, right)
    detail_extent = 1.23 * max(height for x, height in zip(locations, heights) if left <= x <= right)
    detail.set_ylim(-detail_extent, detail_extent)

    def number_visible_sections(axes):
        labels = []

        def update(changed_axes):
            for label in labels:
                label.remove()
            labels.clear()
            first, last = sorted(changed_axes.get_xlim())
            start, end = bisect_left(locations, first), bisect_right(locations, last)
            if end - start <= 25:
                for index in range(start, end):
                    labels.append(changed_axes.annotate(
                        str(rows[index]["i"]), (locations[index], heights[index]),
                        xytext=(0, 3), textcoords="offset points", ha="center",
                        rotation=65, fontsize=7,
                    ))

        axes.callbacks.connect("xlim_changed", update)
        update(axes)

    number_visible_sections(overview)
    number_visible_sections(detail)
    return figure


def save_mesh_plot(path, contour, rows, *, boundaries=(), inlet=None):
    figure = build_mesh_figure(contour, rows, boundaries=boundaries, inlet=inlet)
    figure.savefig(path, dpi=160)
