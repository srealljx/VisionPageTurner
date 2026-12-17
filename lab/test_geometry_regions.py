import unittest
from unittest.mock import patch

import cv2
import numpy as np

from geometry_environment_benchmark import METHODS, sequence, stream_summary, stream_trial
from geometry_frames import Frame, fit_frame
from geometry_live import observation
from geometry_regions import REGIONS, RegionalPose, solve_guarded
from geometry_viewer import Viewer
from head_geometry import IDS, MP_TO_CV, TASK, angle_deg, mesh, solve_robust
from test_geometry_live import result_for
from test_geometry_personal import K, SIZE


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class RegionTests(unittest.TestCase):
    def setUp(self):
        self.xyz = mesh()
        self.r = cv2.Rodrigues(np.deg2rad([8.,-10.,2.]))[0]@MP_TO_CV
        self.t = np.array([1.,-2.,60.])
        self.d = np.array([.05,-.12,.002,-.003,.01])
        self.xy = cv2.projectPoints(self.xyz,self.r,self.t,K,self.d)[0].reshape(-1,2)

    def test_regional_reconstruction(self):
        for region,ids in REGIONS.items():
            with self.subTest(region=region):
                xy = self.xy.copy()
                xy[list(ids)] += [9.,-2.7]
                f = fit_frame(Frame(0,observed=xy),self.xyz,SIZE,100,(K,self.d),solver=solve_guarded)
                self.assertIsInstance(f.fit,RegionalPose)
                self.assertEqual(f.fit.omitted_region,region)
                self.assertEqual(set(IDS[i] for i in f.fit.indices),set(IDS)-set(ids))
                self.assertLess(angle_deg(f.fit.rotation,self.r),.001)
                np.testing.assert_allclose(f.fit.center,-self.r.T@self.t,atol=.001)

    def test_refit_replaces_previous_result_and_error(self):
        f = Frame(0,observed=self.xy,reference=self.r)
        args = f,self.xyz,SIZE,100,(K,self.d)
        fit_frame(*args)
        self.assertIsNotNone(f.delta)
        f.observed = np.zeros_like(self.xy)
        fit_frame(*args,solver=solve_guarded)
        self.assertTrue(f.reason)
        self.assertEqual((f.fit,f.projected,f.delta),(None,None,None))
        f.observed = self.xy
        fit_frame(*args,solver=solve_guarded)
        self.assertFalse(f.reason)
        self.assertIsNotNone(f.fit)
        self.assertIsNotNone(f.projected)
        self.assertLess(f.delta,.001)

    def test_clean_frame_and_invalid_input(self):
        x,y = self.xyz[list(IDS)],self.xy[list(IDS)]
        ref = solve_robust(x,y,K,self.d)
        result = solve_guarded(x,y,K,self.d)
        self.assertNotIsInstance(result,RegionalPose)
        np.testing.assert_array_equal(ref.rotation,result.rotation)
        for bad in (y*np.nan,y[:-1],np.zeros_like(y)):
            with self.assertRaises(ValueError):
                solve_guarded(x,bad,K,self.d)
        with self.assertRaises(ValueError):
            solve_guarded(x[:8],y[:8],K,self.d)

    def test_nonuniform_offsets_do_not_remove_the_entire_region(self):
        for offset in ([[9,0],[9,0],[0,0]],[[9,0],[-9,0],[9,0]]):
            xy = self.xy.copy()
            xy[[10,109,338]] += offset
            fit = solve_guarded(self.xyz[list(IDS)],xy[list(IDS)],K,self.d)
            self.assertNotIsInstance(fit,RegionalPose)

    def test_drop_preserves_probes_and_interruption_invalidates(self):
        for case in ('drop','sparse'):
            frames = list(sequence(20,case,self.xyz,K,self.d))
            self.assertEqual([i for i,*_ in frames if i>=76],[76,77,78,79])
        rows = [stream_trial(25,K,self.d,('interruption','sparse','slow_turn'))]
        for case,stats in stream_summary(rows).items():
            self.assertEqual(stats['total'],4)
            for method in METHODS:
                self.assertEqual(stats[method]['initialized'],0,(case,method))
                self.assertEqual(stats[method]['all_deg'],[])

    def test_opt_in_and_feedback(self):
        v = Viewer()
        self.addCleanup(v.close)
        self.assertFalse(v.regional.isEnabled())
        v.robust.click()
        v.regional.click()
        self.assertTrue(v.regional.isChecked())
        xy = self.xy.copy()
        xy[[10,109,338]] += [9.,-2.7]
        result = result_for(Frame(0,observed=xy*[1280/640,720/480]))
        with patch('geometry_live.solve_guarded',wraps=solve_guarded) as solver:
            observation(result,SIZE,0,v.exp.xyz,100,(K,self.d),regional=True)
            solver.assert_not_called()
            f = observation(result,SIZE,0,v.exp.xyz,100,(K,self.d),robust=True,regional=True)
            solver.assert_called_once()
        v.render_frame(f)
        self.assertIn('10、109、338',v.status.text())
        with patch('geometry_viewer.Capture') as worker:
            v.toggle_camera()
            self.assertTrue(worker.call_args.kwargs['regional'])
            self.assertFalse(v.regional.isEnabled())
            worker.return_value.error = ''
            v.camera_finished()
            self.assertTrue(v.regional.isEnabled())
        v.robust.click()
        self.assertFalse(v.regional.isEnabled())
        self.assertFalse(v.regional.isChecked())
