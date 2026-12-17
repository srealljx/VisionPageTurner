from copy import deepcopy
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from geometry_adaptation_benchmark import trial, metrics, evaluate, summary
from geometry_live import observation
from geometry_reference_benchmark import trial as reference_trial
from geometry_viewer import Viewer
from head_geometry import IDS, TASK, MP_TO_CV, mesh, solve, solve_robust, angle_deg
from test_geometry_live import result_for
from test_geometry_personal import K


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class AdaptationTests(unittest.TestCase):
    def test_inverse_and_quality_support(self):
        points = mesh()[list(IDS)]
        rotation = cv2.Rodrigues(np.deg2rad([7.,-20.,3.]))[0]@MP_TO_CV
        t = np.array([2.,-3.,60.])
        d = np.array([.05,-.12,.002,-.003,.01])
        clean = cv2.projectPoints(points,rotation,t,K,d)[0].reshape(-1,2)
        for amount in (0,40):
            pixels = clean.copy()
            pixels[[10,12,14]] += [amount,-.3*amount]
            baseline = solve(points,pixels,K,d)
            new = solve_robust(points,pixels,K,d)
            self.assertEqual(baseline.indices,new.indices)
            self.assertGreaterEqual(new.rms,baseline.rms)
            self.assertLess(angle_deg(new.rotation,rotation),.001)
            np.testing.assert_allclose(new.center,-rotation.T@t,atol=.001)
        for pixels in (np.zeros_like(clean),clean*np.nan,clean*[-1,1]+[640,0]):
            with self.assertRaises(ValueError):
                solve_robust(points,pixels,K,d)

    def test_original_failure_and_matched_comparison(self):
        row = trial(10010,K,None,['baseline','robust','three','eight'])
        runs = row['results']
        self.assertTrue(metrics(runs['robust']['mounts'])[0])
        self.assertEqual(summary([row],'robust')['actions'],4)
        missing = deepcopy(row)
        missing['results']['robust']['mounts']['side'] = dict(failure='失跟')
        verdict = evaluate([row,missing],'robust')
        self.assertFalse(verdict['checks']['initialization'])
        self.assertFalse(verdict['passed'])
        self.assertEqual(verdict['baseline']['actions'],verdict['candidate']['actions'])
        self.assertLessEqual(verdict['candidate']['actions'],4)

    def test_reference_safeguards(self):
        xyz = mesh()
        for case in ('steady','blink','slow_turn','swing','late_jump','lean','multiple','closed','lost'):
            with self.subTest(case=case):
                result = reference_trial(xyz,K,None,case,9041,solve_robust)
                self.assertEqual('auto' in result,case in ('steady','blink'))

    def test_viewer_opt_in(self):
        v = Viewer()
        self.addCleanup(v.close)
        self.assertFalse(v.robust.isChecked())
        result = result_for(v.frame)
        with patch('geometry_live.solve_robust',wraps=solve_robust) as solver:
            observation(result,(1280,720),0,v.exp.xyz,80)
            solver.assert_not_called()
            observation(result,(1280,720),0,v.exp.xyz,80,robust=True)
            solver.assert_called_once()
        with patch('geometry_viewer.Capture') as worker:
            v.robust.setChecked(True)
            v.toggle_camera()
            self.assertTrue(worker.call_args.kwargs['robust'])
            self.assertFalse(v.robust.isEnabled())
            worker.return_value.error = ''
            v.camera_finished()
            self.assertTrue(v.robust.isEnabled())
