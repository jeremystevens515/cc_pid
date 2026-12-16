import math
import unittest

from models import PIDConfig


class PIDConfigTests(unittest.TestCase):
    def test_defaults_are_valid_and_compute_deadband_edges(self):
        config = PIDConfig()

        self.assertEqual(config.deadband_high, 70.0)
        self.assertEqual(config.deadband_low, 70.0)

    def test_rejects_non_finite_and_fractional_integer_values(self):
        with self.assertRaisesRegex(ValueError, "finite number"):
            PIDConfig(target_temp=math.nan)
        with self.assertRaisesRegex(ValueError, "must be an integer"):
            PIDConfig(min_duty=20.5)
        with self.assertRaisesRegex(ValueError, "boundaries must be finite"):
            PIDConfig(target_temp=1e308, deadband=1e308)

    def test_rejects_invalid_duty_order_and_filter_size(self):
        with self.assertRaisesRegex(ValueError, "min_duty <= target_duty"):
            PIDConfig(min_duty=60, target_duty=50)
        with self.assertRaisesRegex(ValueError, "at least 1"):
            PIDConfig(d_filter_n=0)

    def test_invalid_update_keeps_previous_values_and_derived_edges(self):
        config = PIDConfig(target_temp=70, deadband=2, deadband_offset=0.5)
        original = (config.target_temp, config.deadband, config.deadband_high, config.deadband_low)

        with self.assertRaisesRegex(ValueError, "within"):
            config.update({"target_temp": 80, "deadband_offset": 3})

        self.assertEqual(
            (config.target_temp, config.deadband, config.deadband_high, config.deadband_low),
            original,
        )

    def test_valid_update_changes_values_and_derived_edges_together(self):
        config = PIDConfig(target_temp=70, deadband=2)

        config.update({"target_temp": 75, "deadband": 3, "deadband_offset": 1})

        self.assertEqual(config.deadband_high, 79)
        self.assertEqual(config.deadband_low, 73)

    def test_fields_cannot_bypass_validation_by_direct_assignment(self):
        config = PIDConfig()

        with self.assertRaisesRegex(AttributeError, "use update"):
            config.kp = -1


if __name__ == "__main__":
    unittest.main()
