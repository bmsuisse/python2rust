import unittest


def add(a: int, b: int) -> int:
    return a + b


def half(x: float) -> float:
    return x / 2


def nothing() -> int | None:
    return None


def first(xs: list[int]) -> int:
    return xs[0]


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(add(1, 2), 3)
        self.assertNotEqual(add(1, 2), 4)
        self.assertTrue(add(1, 1) == 2)
        self.assertFalse(add(1, 1) == 3)
        self.assertIn(2, [1, 2, 3])
        self.assertIsNone(nothing())
        self.assertAlmostEqual(half(1.0), 0.5)
        self.assertAlmostEqual(half(1.0), 0.5, places=3)

    def test_raises(self):
        with self.assertRaises(IndexError):
            first([])
        self.assertRaises(IndexError, first, [])
