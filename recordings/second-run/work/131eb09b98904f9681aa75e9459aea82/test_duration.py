import unittest

from duration import short_duration


class TestShortDuration(unittest.TestCase):
    def test_seconds_examples(self):
        self.assertEqual(short_duration(0), "0s")
        self.assertEqual(short_duration(42), "42s")
        self.assertEqual(short_duration(59), "59s")

    def test_minutes_examples(self):
        self.assertEqual(short_duration(60), "1m 00s")
        self.assertEqual(short_duration(187), "3m 07s")
        self.assertEqual(short_duration(3599), "59m 59s")

    def test_hours_examples(self):
        self.assertEqual(short_duration(3600), "1h 00m")
        self.assertEqual(short_duration(3661), "1h 01m")
        self.assertEqual(short_duration(100000), "27h 46m")
        self.assertEqual(short_duration(360000), "100h 00m")

    def test_boundaries(self):
        self.assertEqual(short_duration(59), "59s")
        self.assertEqual(short_duration(60), "1m 00s")
        self.assertEqual(short_duration(3599), "59m 59s")
        self.assertEqual(short_duration(3600), "1h 00m")

    def test_negative_raises_value_error(self):
        with self.assertRaises(ValueError):
            short_duration(-1)

    def test_float_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration(1.5)

    def test_integral_float_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration(60.0)

    def test_bool_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration(True)
        with self.assertRaises(TypeError):
            short_duration(False)

    def test_str_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration("60")

    def test_none_raises_type_error(self):
        with self.assertRaises(TypeError):
            short_duration(None)


if __name__ == "__main__":
    unittest.main()
