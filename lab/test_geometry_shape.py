import unittest

import cv2
import numpy as np

from geometry_shape import basis, estimate, relative_change, review
from geometry_shape_benchmark import compare, face, samples
from geometry_benchmark import camera
from head_geometry import TASK, template


class ScaleTests(unittest.TestCase):
    def test_common_scale_cancels(self):
        a,b = np.array([2.,1,64]),np.array([4.,0,50])
        delta,ratio = relative_change(a,b)
        v,r = relative_change(1.1*a,1.1*b)
        np.testing.assert_allclose(v,delta)
        self.assertAlmostEqual(r,ratio)
        with self.assertRaises(ValueError):
            relative_change(a,b*0)


@unittest.skipUnless(TASK.is_file(), 'MediaPipe task missing')
class ShapeTests(unittest.TestCase):
    def setUp(self):
        self.k = camera(1280,720)
        self.x = face('shape')
        self.views = [y for y,_,_ in samples(self.x,1216,16,noise=0)]

    def test_shape(self):
        x = template()
        self.assertTrue(np.all(basis(x)[:2] == 0))
        fit = estimate(self.views,self.k)
        np.testing.assert_allclose(fit.coefficients,[.04,.12,.35],atol=.01)
        np.testing.assert_array_equal(fit.points[:2],x[:2])
        with self.assertRaises(ValueError):
            review(fit,self.views[:4],self.k)

    def test_distorted(self):
        d = np.array([-.15,.03,.001,-.002,.01])
        views = [cv2.projectPoints(self.x,r,-r@c,self.k,d)[0].reshape(-1,2)
                 for _,r,c in samples(self.x,1216,16)]
        fit = estimate(views,self.k,d)
        np.testing.assert_allclose(fit.coefficients,[.04,.12,.35],atol=.01)

    def test_reject(self):
        for bad in (self.views[:7],self.views[:1]*16,np.zeros((16,16,2)),
                    np.full((16,16,2),np.nan),np.zeros((16,15,2))):
            with self.assertRaises(ValueError):
                estimate(bad,self.k)

    def test_generalization(self):
        for name in ('shape','outliers'):
            result = compare(name)
            self.assertTrue(result['preferred'])
            self.assertEqual(result['paired'],99)
            before,after = result['median_p95']
            self.assertLess(after[0][0],before[0][0]*.5)
            self.assertLess(after[0][3],before[0][3]*.5)

    def test_no_gain(self):
        for name in ('standard','wrong_focal','scale'):
            self.assertFalse(compare(name)['preferred'])

    def test_residual_is_not_distance(self):
        result = compare('combined')
        self.assertTrue(result['preferred'])
        before,after = result['median_p95']
        self.assertGreater(after[0][2],before[0][2])
