"""Deterministic M4.2.3 checks without a camera or a real profile."""
import unittest
from unittest.mock import patch

import numpy as np

from geometry_benchmark import camera
from geometry_confidence import assess, LIMITS
from geometry_confidence_benchmark import counts, trial
from geometry_joint_benchmark import observations
from geometry_shape import estimate_focal
from geometry_shape_benchmark import face
from head_geometry import TASK


class CountsTests(unittest.TestCase):
    def test_split_unavailable(self):
        rows = [dict(error=None,passed=False),dict(error=.1,passed=False),
                dict(error=.11,passed=True),dict(error=.05,passed=True)]
        self.assertEqual(counts(rows),dict(no_fit=1,good=2,bad=1,false_accept=1,
                                           false_reject=1,accepted=2))


@unittest.skipUnless(TASK.is_file(), 'MediaPipe task missing')
class ConfidenceTests(unittest.TestCase):
    size = (640,480)

    def setUp(self):
        self.k = camera(*self.size,1.)
        self.views = np.array([y for y,_,_ in observations(
            face('standard'),self.k,None,1216,16)])

    def test_standard(self):
        check = assess(self.views,self.size)
        self.assertTrue(check.passed,check.reasons)
        self.assertEqual(set(LIMITS),set(check.metrics))

    def test_cheeks(self):
        row = trial('cheeks',1216,self.k,None,self.size)
        self.assertGreater(row['error'],.1)
        self.assertFalse(row['passed'])
        self.assertIn('cheeks',row['reasons'])

    def test_omitted_never_used(self):
        omit = (127,356,50,280,205,425)
        a = estimate_focal(self.views,self.size,omit=omit)
        self.views[:,10:] += 300
        b = estimate_focal(self.views,self.size,omit=omit)
        self.assertAlmostEqual(a.focal,b.focal)
        np.testing.assert_allclose(a.shape.points,b.shape.points)
        self.assertEqual(b.shape.points.shape,(16,3))
        with self.assertRaises(ValueError):
            estimate_focal(self.views,self.size,omit=(999,))

    def test_invalid_or_short(self):
        self.assertFalse(assess(self.views,(1280,720)).passed)
        self.assertFalse(assess(self.views[:12],self.size).passed)
        self.assertIsNone(assess(self.views*0,self.size).focal)
        self.assertIsNone(assess(self.views*np.nan,self.size).focal)

    def test_subset_failure(self):
        f = estimate_focal(self.views,self.size)
        with patch('geometry_confidence.estimate_focal',side_effect=[f,f,f,ValueError('test'),f]):
            result = assess(self.views,self.size)
        self.assertFalse(result.passed)
        self.assertIn('cheeks',result.reasons[0])
