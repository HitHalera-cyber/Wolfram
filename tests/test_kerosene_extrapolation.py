"""Regression tests for the diagnostic, bounded Appendix A extrapolation."""

import math
from types import SimpleNamespace
import unittest

from sections.coolant_flow import solve_coolant
from sections.coolant_properties import (
    PROPERTY_KEYS, appendix_properties, appendix_temperature_range,
)


class KeroseneExtrapolationTests(unittest.TestCase):
    def test_linear_extension_and_unchanged_in_range(self):
        low, high = appendix_temperature_range("Kerosene")
        self.assertEqual((low, high), (223, 533))
        pressure = 1e6
        for temperature in (low, 450, high):
            self.assertEqual(appendix_properties("Kerosene", temperature, pressure),
                             appendix_properties("Kerosene", temperature, pressure, extrapolate_kerosene=True))
        with self.assertRaises(ValueError):
            appendix_properties("Kerosene", 533.23, pressure)
        a = appendix_properties("Kerosene", 473, pressure)
        b = appendix_properties("Kerosene", high, pressure)
        c = appendix_properties("Kerosene", 533.23, pressure, extrapolate_kerosene=True)
        for key in PROPERTY_KEYS:
            self.assertAlmostEqual(c[key], b[key] + (533.23 - high) / (high - 473) * (b[key] - a[key]))
            self.assertTrue(math.isfinite(c[key]) and c[key] > 0)

    def test_extrapolation_is_bounded_and_only_for_kerosene(self):
        pressure = 1e6
        self.assertEqual(appendix_temperature_range("Kerosene", extrapolate_kerosene=True), (223, 673))
        for temperature in (222, 674):
            with self.assertRaises(ValueError):
                appendix_properties("Kerosene", temperature, pressure, extrapolate_kerosene=True)
        other_range = appendix_temperature_range("H2O")
        self.assertEqual(appendix_temperature_range("H2O", extrapolate_kerosene=True), other_range)
        with self.assertRaises(ValueError):
            appendix_properties("H2O", other_range[1] + 1, pressure, extrapolate_kerosene=True)

    def solve_fixture(self, outlet_temperature, *, legacy_flag=True):
        # A two-cell synthetic hydraulic/thermal fixture, not an engine model.
        geometry = {"coolant_flow_area_m2": 1e-3, "coolant_hydraulic_D_m": 0.02}
        rows = [dict(geometry, i=index, x_m=index * 0.1, D_m=0.1,
                     coolant_flow_order=index, coolant_inlet_p_Pa=1e6,
                     ds_to_next_m=0.1) for index in (1, 2)]
        passage = SimpleNamespace(geometry_at=lambda _: geometry)
        settings = {"roughness_mm": 0.1, "properties_source": "appendix_a",
                    "extrapolate_kerosene": legacy_flag}
        notices = []

        def thermal(_):
            rows[0]["coolant_T_K"] = 293.0
            rows[1]["coolant_T_K"] = outlet_temperature
            return (293.0, outlet_temperature, 0.0)

        loss, result = solve_coolant(rows, passage, None, settings, 0.1, "Kerosene",
                                    {"temperature_k": 293.0, "pressure_pa": 1e6}, thermal,
                                    on_kerosene_extrapolation=notices.append)
        return rows, loss, result, notices

    def test_solver_converges_above_table_and_marks_result(self):
        rows, loss, result, notices = self.solve_fixture(533.23, legacy_flag=False)
        self.assertEqual(len(notices), 1)
        self.assertIn("533", notices[0])
        self.assertEqual(result[1], 533.23)
        self.assertGreater(loss, 0)
        self.assertFalse(rows[0]["coolant_properties_extrapolated"])
        self.assertTrue(rows[1]["coolant_properties_extrapolated"])
        self.assertAlmostEqual(rows[1]["coolant_cp_j_kg_k"], appendix_properties(
            "Kerosene", 533.23, 1e6, extrapolate_kerosene=True)["specific_heat_j_kg_k"])

    def test_no_warning_at_table_limit(self):
        rows, _, _, notices = self.solve_fixture(533.0)
        self.assertEqual(notices, [])
        self.assertFalse(any(row["coolant_properties_extrapolated"] for row in rows))

    def test_critical_temperature_limit(self):
        with self.assertRaisesRegex(ValueError, "673"):
            self.solve_fixture(674)


if __name__ == "__main__":
    unittest.main()
