import unittest
from demo import geometry, turner


class DemoTests(unittest.TestCase):
    def test_turns_and_faults(self):
        cases = turner()
        self.assertEqual(cases["repeat"]["events"], [1.5, 5.5])
        self.assertEqual(cases["lost"]["events"], [])
        self.assertEqual(cases["hold"]["duration"], 1500)
        self.assertIn("RETURNING", cases["hold"]["phases"])

    def test_scale_sweep(self):
        frames = geometry()
        self.assertEqual(len(frames), 41)
        for f in frames:
            self.assertLess(f["rms"], .001)
            self.assertAlmostEqual(f["truth"] / f["distance"], f["scale"] / 100, places=4)
