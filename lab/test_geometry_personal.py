import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np

from qt_test_support import application
from geometry_benchmark import camera
from geometry_confidence import Assessment
from geometry_extended_benchmark import subject
from geometry_frames import Frame, fit_frame
from geometry_personal import Sweep, TARGETS, analyze
from geometry_selection import select
from geometry_shape import estimate, estimate_focal, basis
from geometry_study_dialog import StudyDialog
from geometry_viewer import Viewer
from geometry_calibration import SCHEMA
from head_geometry import TASK, IDS, MP_TO_CV, mesh, template

SIZE = (640,480)
K = camera(*SIZE,1.)
PROFILE = dict(schema=SCHEMA,index=0,size=list(SIZE),K=K.tolist(),D=[0.]*5,
               fit_px=.3,check_px=[.4,.3,.5])


def sequence():
    xyz = mesh()
    personal = xyz.copy()
    personal[list(IDS)] = subject('mild')
    for i,(h,v) in enumerate(np.deg2rad(TARGETS)):
        r = MP_TO_CV @ cv2.Rodrigues(np.array([v,-h,0.]))[0]
        t = np.array([0.,0.,60.])
        obs = cv2.projectPoints(personal,r,t,K,None)[0].reshape(-1,2)
        yield fit_frame(Frame(i,observed=obs),xyz,SIZE,100)


class SelectionTests(unittest.TestCase):
    def test_source(self):
        a = Assessment(770,{},())
        b = Assessment(None,{},('不足',))
        self.assertEqual(select(SIZE,0,PROFILE,80,a).k[0,0],640)
        self.assertEqual(select(SIZE,0,None,80,a).k[0,0],512)
        self.assertIn('补充',select(SIZE,0,None,80,b).guidance)
        self.assertIn('不稳定',select(SIZE,0,None,80,Assessment(880,{},('residual',))).guidance)
        for size,index in [((640,360),0),(SIZE,1)]:
            with self.assertRaises(ValueError):
                select(size,index,PROFILE)


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class PersonalTests(unittest.TestCase):
    def test_sweep(self):
        sweep = Sweep()
        for i,f in enumerate(sequence()):
            for j in range(4):
                f.time = i*.5+j*.1
                hint = sweep.feed(f,SIZE)
            self.assertEqual(len(sweep.views),i+1,(i,hint,sweep.cursor,sweep.target))
        self.assertTrue(sweep.complete)
        report,points = analyze(sweep.views,SIZE,0,PROFILE,80)
        self.assertEqual(report['source'],'calibrated')
        self.assertEqual(len(points),2)
        self.assertLess(report['eight']['median_px'][1],report['three']['median_px'][1])
        self.assertNotIn('points',json.dumps(report,allow_nan=False))

    def test_interrupt(self):
        for bad in (Frame(.6,reason='多人入镜'),Frame(4.,reason='失跟')):
            s = Sweep()
            f = next(sequence())
            for i in range(4):
                f.time = .1*i
                s.feed(f,SIZE)
            self.assertEqual(len(s.views),1)
            s.feed(bad,SIZE)
            self.assertFalse(s.views)
            self.assertIsNone(s.origin)

    def test_extended(self):
        x = template()
        np.testing.assert_array_equal(basis(x,True)[:2],0)
        views = [f.observed[list(IDS)] for f in sequence()][:16]
        fit = estimate(views,K,expanded=True)
        self.assertEqual(len(fit.coefficients),8)
        np.testing.assert_array_equal(fit.points[:2],x[:2])

    def test_expanded_regression(self):
        from geometry_joint_benchmark import observations
        for case in ('cheeks','mild','asymmetric','eyes'):
            x = subject(case)
            views = [y for y,_,_ in observations(x,K,None,3216,16,noise=.1)]
            fit = estimate(views,K,expanded=True)
            self.assertLess(np.linalg.norm(x-fit.points),.3)
            blind = estimate_focal(views,SIZE,expanded=True)
            self.assertLess(abs(blind.focal/640-1),.06)

    def test_missing_frames_and_quality(self):
        s = Sweep()
        f = next(sequence())
        f.observed[33] = [-1,0]
        for i in range(5):
            f.time = i*.1
            s.feed(f,SIZE)
        self.assertFalse(s.views)
        with self.assertRaises(ValueError):
            analyze([],SIZE,0,None,80)

    def wait(self,check):
        end = time.monotonic()+6
        while time.monotonic()<end and not check():
            application.processEvents()
            time.sleep(.005)
        self.assertTrue(check())

    @patch('geometry_study_dialog.Capture')
    def test_dialog(self,capture):
        from PySide6.QtCore import QThread
        from queue import Queue
        class Synthetic(QThread):
            def __init__(self):
                super().__init__()
                self.error = ''
                self.frames = Queue()
            def run(self):
                while not self.isInterruptionRequested():
                    self.msleep(5)
        capture.side_effect = lambda *args:Synthetic()
        v = Viewer()
        self.addCleanup(v.close)
        v.apply_profile(PROFILE)
        d = StudyDialog(v)
        self.addCleanup(d.reject)
        d.show()
        d.begin()
        for i,f in enumerate(sequence()):
            for j in range(4):
                f.time = i*.5+j*.1
                d.worker.frames.put((time.monotonic(),SIZE,f))
                d.poll()
        self.wait(lambda:d.worker is None)
        self.assertTrue(d.save.isEnabled(),d.info.text())
        self.assertTrue(d.export_shape.isEnabled())
        self.assertFalse(d.grab().isNull())
        with TemporaryDirectory() as folder:
            path = Path(folder)/'study.json'
            with patch('geometry_study_dialog.QFileDialog.getSaveFileName',return_value=(str(path),'')):
                d.persist()
                content = path.read_bytes()
                self.assertEqual(json.loads(content)['size'],list(SIZE))
                with patch('geometry_study_dialog.QMessageBox.warning') as warning:
                    d.persist()
                    warning.assert_called_once()
                self.assertEqual(path.read_bytes(),content)
            from PySide6.QtWidgets import QMessageBox
            private = Path(folder)/'private.json'
            with patch('geometry_study_dialog.QFileDialog.getSaveFileName',return_value=(str(private),'')), \
                    patch('geometry_study_dialog.QFileDialog.getOpenFileName',return_value=(str(private),'')), \
                    patch('geometry_study_dialog.QMessageBox.question',return_value=QMessageBox.No) as confirm:
                d.save_shape()
                self.assertFalse(private.exists())
                confirm.return_value = QMessageBox.Yes
                d.save_shape()
                d.choose_previous()
                self.assertIsNotNone(d.previous)
                d.choose_previous()
                self.assertIsNone(d.previous)
        d.begin()
        d.close()
        self.wait(lambda:d.worker is None)
        self.assertFalse(d.isVisible())
