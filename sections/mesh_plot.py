"""Save the axial mesh on the upper half of the chamber contour."""


def build_mesh_figure(contour, rows, *, boundaries=(), inlet=None):
    from matplotlib.figure import Figure

    x, radius, _ = zip(*contour)
    contour_x = [1000 * value for value in x]
    contour_radius = [1000 * value for value in radius]
    locations = [1000 * row["x_m"] for row in rows]
    heights = [500 * row["D_m"] for row in rows]
    throat = min(range(len(rows)), key=heights.__getitem__)
    margin = 4 * max(b - a for a, b in zip(locations, locations[1:]))

    figure = Figure(figsize=(11, 6), layout="constrained")
    overview, detail = figure.subplots(2)
    for axes in (overview, detail):
        axes.plot(contour_x, contour_radius, color="tab:blue")
        axes.vlines(locations, 0, heights, colors="tab:red", linewidth=0.55)
        axes.vlines(locations[throat], 0, heights[throat], colors="darkred", linewidth=1.5)
        axes.set(xlabel="Осевое расстояние, мм", ylabel="Радиус, мм", ylim=(0, None))
        axes.grid(alpha=0.25)
    overview.set_title(f"Расчётная сетка · {len(rows)} сечений")
    for start, name in boundaries:
        index = locations.index(1000 * start)
        overview.vlines(locations[index], 0, heights[index], colors="tab:purple", linewidth=1.6)
        overview.annotate(f"{rows[index]['i']}. {name}", (locations[index], heights[index]),
                          xytext=(4, 17), textcoords="offset points", fontsize=8, rotation=15)
    if boundaries:
        overview.set_ylim(0, 1.12 * max(contour_radius))
    if inlet is not None:
        tail, head = (0.85, 0.15) if inlet["at"] == "срез" else (0.15, 0.85)
        overview.annotate("", (head, 0.10), (tail, 0.10), xycoords="axes fraction",
                          arrowprops={"arrowstyle": "->", "color": "tab:green"})
        overview.text(0.5, 0.04, "Направление течения охладителя", transform=overview.transAxes,
                      color="tab:green", ha="center", fontsize=8)
    detail.set_title("Окрестность критического сечения")
    left = max(locations[0], locations[throat] - margin)
    right = min(locations[-1], locations[throat] + margin)
    detail.set_xlim(left, right)
    detail.set_ylim(0, 1.15 * max(height for x, height in zip(locations, heights) if left <= x <= right))
    return figure


def save_mesh_plot(path, contour, rows, *, boundaries=(), inlet=None):
    figure = build_mesh_figure(contour, rows, boundaries=boundaries, inlet=inlet)
    figure.savefig(path, dpi=160)
