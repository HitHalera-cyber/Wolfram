"""Save the axial mesh on the upper half of the chamber contour."""


def save_mesh_plot(path, contour, rows):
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
    detail.set_title("Окрестность критического сечения")
    detail.set_xlim(max(locations[0], locations[throat] - margin),
                    min(locations[-1], locations[throat] + margin))
    figure.savefig(path, dpi=160)
