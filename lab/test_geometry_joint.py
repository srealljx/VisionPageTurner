"""M4.2.2, synthetic views only. Does not load the local camera profile."""
import unittest

import numpy as np

from geometry_benchmark import camera
from geometry_joint_benchmark import STARTS, observations, trial
from geometry_shape import estimate_focal
from geometry_shape_benchmark import face
from head_geometry import TASK


@unittest.skipUnless(TASK.is_file(), 'MediaPipe task missing')
class JointTests(unittest.TestCase):
    size = (640,480)

    def views(self, ratio, span=1.):
        return [y for y,_,_ in observations(face('shape'),camera(*self.size,ratio),
                                              None,1216,16,span,noise=0.)]

    def test_blind_recovery(self):
        for ratio in (.73,1.13):
            views = self.views(ratio)
            original = np.array(views)
            for start in STARTS:
                fit = estimate_focal(views,self.size,start)
                self.assertAlmostEqual(fit.focal/(ratio*640),1.,delta=.015)
                np.testing.assert_allclose(fit.shape.coefficients,[.04,.12,.35],atol=.025)
            np.testing.assert_array_equal(original,views)

    def test_small_span_and_invalid_input(self):
        with self.assertRaisesRegex(ValueError,'视角跨度'):
            estimate_focal(self.views(1.,.1),self.size)
        for size,ratio in [((0,480),.8),(self.size,np.nan),(self.size,5.)]:
            with self.assertRaises(ValueError):
                estimate_focal([],size,ratio)

    def test_independent_test_views(self):
        result = trial(self.size,camera(*self.size,.95),None,'shape',1216)
        self.assertEqual(result['paired'],100)
        scores = result['median_deg_pct_px']
        self.assertLess(scores['joint'][1],scores['default'][1])

    def test_agreeing_starts_can_be_wrong(self):
        result = trial(self.size,camera(*self.size,1.),None,'cheeks',1216)
        fs = list(result['starts'].values())
        self.assertEqual(len(fs),3)
        self.assertLess(np.ptp(fs),.1)
        self.assertGreater(abs(np.mean(fs)/640-1),.1)
