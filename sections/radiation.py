"""Chamber radiation and its axial distribution, equations (4.5)–(4.6)."""

import math

from .radiation_tables import co2_emissivity, h2o_base_emissivity, h2o_pressure_correction


def add_radiation(rows, config, chamber):
    length = config["equivalent_path_m"]
    shielding = config["layer_transmission"]
    wall_emissivity = config["wall_emissivity"]
    ramp = config["head_transition_m"]
    if not (math.isfinite(length) and length > 0 and 0 <= shielding <= 1
            and 0 < wall_emissivity <= 1 and 0.05 <= ramp <= 0.1):
        raise ValueError("Проверь длину луча, коэффициенты излучения и участок у головки (50–100 мм).")

    temperature = chamber.temperature_k
    p_h2o = chamber.pressure_pa * chamber.h2o_mole_fraction
    density = p_h2o * 18.01528 / (8314.46261815324 * temperature)
    p_co2 = chamber.pressure_pa * chamber.co2_mole_fraction
    epsilon_h2o = base_h2o = 0.0
    beta_h2o = None
    extrapolate_high = config.get("extrapolate_h2o_beta_high", False)
    if type(extrapolate_high) is not bool:
        raise ValueError("radiation.extrapolate_h2o_beta_high должно быть true или false.")
    if density > 0:
        beta_h2o = h2o_pressure_correction(
            temperature, density, density * length, extrapolate_high=extrapolate_high,
        )
        base_h2o = h2o_base_emissivity(temperature, density * length)
        epsilon_h2o = base_h2o * beta_h2o
    epsilon_co2 = co2_emissivity(temperature, p_co2 * length / 1e6) if p_co2 > 0 else 0.0
    if not (0 <= epsilon_h2o <= 1 and 0 <= epsilon_co2 <= 1):
        raise ValueError("По рис. 4.7 получена излучательная способность вне диапазона 0–1.")
    gas_emissivity = epsilon_h2o + epsilon_co2 - epsilon_h2o * epsilon_co2
    chamber_flux = shielding * (wall_emissivity + 1) / 2 * gas_emissivity * 5.67 * (temperature / 100)**4
    throat_x = min(rows, key=lambda row: row["D_m"])["x_m"]
    for row in rows:
        x = row["x_m"] - rows[0]["x_m"]
        diameter = row["D_over_D_throat"]
        if row["x_m"] >= throat_x:
            fraction = 0.5 / diameter**2
        elif diameter < 1.2:
            fraction = 1 - 12.5 * (1.2 - diameter)**2
        else:
            fraction = 0.25 + 0.75 * min(x / ramp, 1)
        row["radiative_heat_flux_W_m2"] = chamber_flux * fraction
        row["radiation_co2_emissivity"] = epsilon_co2
        row["radiation_h2o_base_emissivity"] = base_h2o
        row["radiation_h2o_beta"] = beta_h2o
        row["radiation_h2o_beta_extrapolated"] = beta_h2o is not None and temperature > 3000
    return chamber_flux
