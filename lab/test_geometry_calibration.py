"""Controlled projections, generated boards and simulated capture only."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from qt_test_support import application
from geometry_calibration import BOARD, calibrate, check_view, corners, load_profile, parameters
from geometry_board_dialog import BoardDialog
from geometry_frames import Frame, fit_frame
from geometry_viewer import Viewer
from head_geometry import IDS, TASK, mesh, MP_TO_CV

SIZE = (1280,720)
K = np.array([[930.,0,620],[0,950,352],[0,0,1]])
D = np.array([-.14,.06,.001,-.002,.005])


def projections():
    views = []
    for i in range(15):
        rv = np.array([.36*np.cos(i*2), .42*np.sin(i*2), .2*np.sin(i)])
        t = np.array([160.*(i%3-1), 88.*((i//3)%3-1), 530.+(i%4)*44])
        if i >= 9:
            t[1] += 44
        t -= cv2.Rodrigues(rv)[0] @ BOARD.mean(0)
        views.append(cv2.projectPoints(BOARD,rv,t,K,D)[0].reshape(-1,2))
    return views


class BoardTests(unittest.TestCase):
    def test_board_detection(self):
        b = np.full((450,640,3),255,np.uint8)
        for i in range(7):
            for j in range(i%2,10,2):
                b[50+i*50:100+i*50,70+j*50:120+j*50] = 0
        points = corners(b)
        self.assertEqual(points.shape,(54,2))
        check_view(points,(640,450),[])
        with self.assertRaises(ValueError):
            check_view(points[::-1],(640,450),[points])
        with self.assertRaises(ValueError):
            corners(b*0)

    def test_calibration(self):
        p = calibrate(projections(), SIZE, 0)
        k,d = parameters(p,0,SIZE)
        np.testing.assert_allclose(k,K,atol=.01)
        np.testing.assert_allclose(d,D,atol=.001)
        self.assertLess(max(p['check_px']),.001)
        with TemporaryDirectory() as folder:
            f = Path(folder)/'camera.json'
            f.write_text(json.dumps(p))
            self.assertEqual(load_profile(f,0),p)
            with self.assertRaises(ValueError):
                load_profile(f,1)
        with self.assertRaisesRegex(ValueError,'分辨率'):
            parameters(p,0,(640,480))
        for key,value in [('K',np.eye(3)),('D',[np.nan]*5),('check_px',[0,0,4]),('size',None)]:
            with self.assertRaises(ValueError):
                parameters(dict(p,**{key:value}),0)

    def test_noise(self):
        rng = np.random.default_rng(1216)
        views = [v+rng.normal(0,.20,v.shape).astype(np.float32) for v in projections()]
        p = calibrate(views,SIZE,0)
        np.testing.assert_allclose(np.diag(p['K'])[:2],np.diag(K)[:2],rtol=.01)
        self.assertLess(max(p['check_px']),.5)

    def test_quality(self):
        views = projections()
        with self.assertRaises(ValueError):
            calibrate(views[:-1],SIZE,0)
        views[-1][1::2] += 6
        with self.assertRaisesRegex(ValueError,'最差验证'):
            calibrate(views,SIZE,0)
        with self.assertRaisesRegex(ValueError,'覆盖不足'):
            calibrate([p*.78 for p in projections()],SIZE,0)

    @unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
    def test_distorted_fit(self):
        xyz = mesh()
        t = np.array([22.,6,59])
        obs = cv2.projectPoints(xyz,MP_TO_CV,t,K,D)[0].reshape(-1,2)
        f = fit_frame(Frame(0,observed=obs),xyz,SIZE,80,(K,D))
        np.testing.assert_allclose(f.projected,obs[list(IDS)],atol=.001)
        np.testing.assert_allclose(f.fit.center,-MP_TO_CV.T@t,atol=.001)

    @unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
    @patch('geometry_board_dialog.cv2.VideoCapture')
    def test_dialog(self,camera):
        v = Viewer()
        self.addCleanup(v.close)
        dialog = BoardDialog(v,0)
        dialog.show()
        self.addCleanup(dialog.reject)
        def next_frame():
            time.sleep(.01)
            return True, np.zeros((720,1280,3),np.uint8)
        camera.return_value.read.side_effect = next_frame
        def wait_for(check):
            end = time.monotonic()+4
            while not check() and time.monotonic()<end:
                application.processEvents()
                time.sleep(.005)
            self.assertTrue(check())
        with patch('geometry_board_dialog.corners',side_effect=[ValueError('遮挡'),*projections()]):
            dialog.begin()
            dialog.take.click()
            wait_for(dialog.take.isEnabled)
            self.assertIn('遮挡', dialog.info.text())
            for _ in range(15):
                wait_for(dialog.take.isEnabled)
                dialog.take.click()
            wait_for(lambda: dialog.worker is None)
        self.assertTrue(dialog.save.isEnabled(),dialog.info.text())
        v.apply_profile(dialog.profile)
        self.assertTrue(v.clear_k.isEnabled())
        v.index.setValue(1)
        self.assertIsNone(v.profile)
        dialog.begin()
        dialog.reject()
        wait_for(lambda: dialog.worker is None)
        self.assertFalse(dialog.isVisible())
        self.assertEqual(camera.return_value.release.call_count,2)
