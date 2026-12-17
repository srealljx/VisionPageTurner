import unittest
from types import SimpleNamespace
import numpy as np
from vision.perception import Calibration, extract_features


class CalibrationTests(unittest.TestCase):
    def test_missing_class_and_indistinguishable_classes_rejected(self):
        calibration = Calibration()
        with self.assertRaises(ValueError):
            calibration.fit()
        for name in calibration.samples:
            calibration.samples[name] = [np.zeros(6) for _ in range(30)]
        with self.assertRaises(ValueError):
            calibration.fit()
        self.assertIsNone(calibration.model)

    def test_separated_classes_and_out_of_distribution(self):
        calibration = Calibration()
        rng = np.random.default_rng(123)
        calibration.samples['READING'] = list(rng.normal(0, 0.02, (60, 6)))
        calibration.samples['TARGET'] = list(rng.normal(1, 0.02, (60, 6)))
        calibration.fit()
        self.assertEqual(calibration.predict(np.zeros(6))[0], 'READING')
        self.assertEqual(calibration.predict(np.ones(6))[0], 'TARGET')
        self.assertEqual(calibration.predict(np.ones(6) * 100)[0], 'UNKNOWN')
        self.assertEqual(calibration.predict(np.ones(6) * 0.5)[0], 'UNKNOWN')
        self.assertEqual(calibration.predict(None)[0], 'UNKNOWN')
        self.assertEqual(calibration.diagnose(np.array([np.nan, 0, 0, 0, 0, 0])), ('UNKNOWN', None, 'INVALID_FEATURES'))
        self.assertEqual(calibration.diagnose(np.array([np.inf, 0, 0, 0, 0, 0])), ('UNKNOWN', None, 'INVALID_FEATURES'))

    def test_closed_or_degenerate_eyes_rejected(self):
        self.assertIsNone(extract_features([], 640, 480, 0.12))
        marks = [SimpleNamespace(x=0.5, y=0.5) for _ in range(478)]
        self.assertIsNone(extract_features(marks, 640, 480, 0.12))

    def test_features_ignore_global_translation(self):
        marks = [SimpleNamespace(x=0.5, y=0.5) for _ in range(478)]
        for i, x, y in [(33, .3, .5), (133, .4, .5), (159, .35, .48),
                        (145, .35, .52), (468, .35, .5), (362, .6, .5),
                        (263, .7, .5), (386, .65, .48), (374, .65, .52),
                        (473, .65, .5), (1, .5, .6)]:
            marks[i] = SimpleNamespace(x=x, y=y)
        before = extract_features(marks, 640, 480, .12)
        moved = [SimpleNamespace(x=p.x + .03, y=p.y + .04) for p in marks]
        after = extract_features(moved, 640, 480, .12)
        self.assertIsNotNone(before)
        np.testing.assert_allclose(before, after, atol=1e-12)


if __name__ == '__main__':
    unittest.main()
