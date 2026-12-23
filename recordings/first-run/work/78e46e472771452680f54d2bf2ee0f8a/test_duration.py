"""Unit tests for duration.short_duration."""

import unittest

from duration import short_duration


class ShortDurationTests(unittest.TestCase):
    def test_examples(self):
        cases = {
            0: "0s",
            59: "59s",
            60: "1m 00s",
            61: "1m 01s",
            3599: "59m 59s",
            3600: "1h 00m",
            3660: "1h 01m",
            3900: "1h 05m",
            86399: "23h 59m",
            86400: "24h 00m",
        }
        for seconds, expected in cases.items():
            with self.subTest(seconds=seconds):
                self.assertEqual(short_duration(seconds), expected)

    def test_under_a_minute(self):
        self.assertEqual(short_duration(42), "42s")

    def test_minutes_seconds_padded(self):
        self.assertEqual(short_duration(187), "3m 07s")

    def test_hours_not_capped_at_24(self):
        self.assertEqual(short_duration(25 * 3600), "25h 00m")

    def test_negative_raises_value_error(self):
        with self.assertRaises(ValueError):
            short_duration(-1)

    def test_float_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration(60.0)
        with self.assertRaises(TypeError):
            short_duration(1.5)

    def test_bool_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration(True)
        with self.assertRaises(TypeError):
            short_duration(False)

    def test_other_types_raise_type_error(self):
        for bad in (None, "60", [60]):
            with self.subTest(value=bad):
                with self.assertRaises(TypeError):
                    short_duration(bad)


if __name__ == "__main__":
    unittest.main()
