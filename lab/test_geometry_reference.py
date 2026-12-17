from dataclasses import replace
import time
import unittest
from unittest.mock import MagicMock

import cv2
import numpy as np

from geometry_frames import Frame
from geometry_reference import Initializer, Reference, quality, relative, rotation_mean
from geometry_reference_benchmark import trial
from geometry_viewer import Viewer
from head_geometry import TASK, angle_deg, mesh
from test_geometry_personal import SIZE, K, sequence


class RotationTests(unittest.TestCase):
    def test_wrap(self):
        a,b = [cv2.Rodrigues(np.deg2rad([0,deg,0]))[0] for deg in (179,-179)]
        mean = rotation_mean([a,b])
        self.assertAlmostEqual(angle_deg(a,mean),1)
        self.assertAlmostEqual(np.linalg.det(mean),1)
        self.assertAlmostEqual(np.linalg.det(rotation_mean([np.diag([1,1,-1])])),1)


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class ReferenceTests(unittest.TestCase):
    def test_quality(self):
        f = next(sequence())
        self.assertFalse(quality(f,SIZE))
        for pose in [replace(f.fit,inliers=11),replace(f.fit,rms=3.01),
                     replace(f.fit,rotation=-f.fit.rotation)]:
            self.assertTrue(quality(replace(f,fit=pose),SIZE))
        f.observed[145] = f.observed[159]
        self.assertIn('睁开',quality(f,SIZE))
        f.observed[145] = [-1,0]
        self.assertIn('入镜',quality(f,SIZE))

    def test_timing_and_terminal(self):
        f = next(sequence())
        for t in (0,-.1,.501,float('nan')):
            init = Initializer(SIZE)
            init.feed(f)
            init.feed(replace(f,time=t))
            self.assertTrue(init.failure)
            for i in range(1,48):
                init.feed(replace(f,time=i/10))
            self.assertIsNone(init.anchor)
        init = Initializer(SIZE)
        for i in range(30):
            init.feed(replace(f,time=i/10))
        self.assertIsNone(init.anchor)
        init.feed(replace(f,time=3.))
        self.assertEqual(init.anchor.retained,31)
        init.feed(Frame(4,reason='失跟'))
        self.assertEqual(init.anchor.retained,31)
        with self.assertRaises(ValueError):
            init.anchor.center[0] = 1
        delta,distance,angle = relative(f.fit,init.anchor)
        np.testing.assert_allclose(delta,0)
        self.assertLess(abs(angle)+abs(distance),1e-4)

    def test_synthetic_categories(self):
        xyz = mesh()
        for case in ('steady','blink','spike','low_rate','slow_turn','lean','swing','closed',
                     'lost','multiple','sparse','late_jump','gradual'):
            row = trial(xyz,K,None,case,9023)
            self.assertEqual('auto' in row,case in ('steady','blink','spike','low_rate'),case)

    def test_live_auto_reference_requires_continuous_frames(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.worker = MagicMock()
        self.addCleanup(setattr,v,'worker',None)
        v.live_size = SIZE
        a = next(sequence())
        for t in (4.2,3.5,3.4):
            v.samples = []
            v.initializer = Initializer(SIZE)
            for i in range(31):
                v.display_live(replace(a,time=i/10))
            v.display_live(replace(a,time=3.5))
            self.assertIsInstance(v.anchor,Reference)
            v.display_live(replace(a,time=t))
            self.assertIsNone(v.anchor)
            self.assertIn('重新取参考',v.offset.text())
            self.assertTrue(v.auto_ref.isEnabled())
            v.display_live(replace(a,time=t+.1))
            self.assertIsNone(v.anchor)
            self.assertIn('重新取参考',v.offset.text())
            v.last_stamp = time.monotonic()
            v.auto_ref.click()
            self.assertFalse(v.initializer.failure)
            v.clear_ref.click()

    def test_live_controls(self):
        v = Viewer()
        self.addCleanup(v.close)
        self.assertFalse(v.auto_ref.isEnabled())
        v.worker = MagicMock()
        self.addCleanup(setattr,v,'worker',None)
        v.live_size = SIZE
        v.last_stamp = time.monotonic()
        v.samples = []
        a,b = list(sequence())[:2]
        v.display_live(a)
        v.auto_ref.click()
        self.assertFalse(v.auto_ref.isEnabled())
        v.clear_ref.click()
        self.assertIsNone(v.initializer)
        v.auto_ref.click()
        for i in range(31):
            v.display_live(replace(a,time=i/10))
        self.assertIsInstance(v.anchor,Reference)
        saved = v.anchor
        v.display_live(replace(b,time=3.1))
        self.assertIs(v.anchor,saved)
        self.assertIn('自动',v.offset.text())
        v.display_live(Frame(3.2,reason='多人入镜'))
        self.assertIsNone(v.anchor)
        v.display_live(replace(b,time=3.3))
        self.assertIsNone(v.anchor)
        v.mark()
        self.assertIs(v.anchor,b.fit)
