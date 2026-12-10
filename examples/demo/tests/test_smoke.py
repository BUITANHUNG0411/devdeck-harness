import unittest

import calc


class SmokeTests(unittest.TestCase):
    def test_calc_imports(self):
        self.assertTrue(calc.__name__ == "calc")


if __name__ == "__main__":
    unittest.main()
