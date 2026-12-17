from dataclasses import replace
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import numpy as np

from qt_test_support import application
from geometry_frames import Frame
from geometry_live import observation
from geometry_profile import digest, write_new
from geometry_two_point import Session, extract, fit, usable, validate_hold
from geometry_two_point_benchmark import observe, run
from geometry_two_point_dialog import TwoPointDialog
from geometry_two_point_profile import candidate, context, read, restore
from geometry_viewer import Viewer
from geometry_shadow import Observation
from head_geometry import TASK, mesh
from test_geometry_live import result_for
from test_geometry_personal import K, SIZE, PROFILE
from geometry_intent_benchmark import pixels


class MathTests(unittest.TestCase):
    def test_eyes_head_reverse_and_residual(self):
        a = np.zeros(4)
        for b in [[0,12,0,0],[0,0,0,.12],[0,-10,0,-.1],[-10,0,-.1,0]]:
            m = fit([a]*14,[b]*14)
            self.assertEqual(m.classify(a).label,'READING')
            self.assertEqual(m.classify(b).label,'TARGET')
            self.assertEqual(m.classify(np.array(b)*.5).label,'UNKNOWN')
            self.assertEqual(m.classify(np.array(b)*1.4).label,'UNKNOWN')
            self.assertEqual(m.classify([0,np.nan,0,0]).label,'UNKNOWN')
        m = fit([a]*14,[[0,12,0,0]]*14)
        out = m.classify([9,12,0,0])
        self.assertAlmostEqual(out.position,1.)
        self.assertEqual(out.label,'UNKNOWN')

    def test_too_close_unstable_or_wrong_hold(self):
        a = np.zeros((12,4))
        b = a+[0,12,0,.12]
        m = fit(a,b)
        for x in (a+.001,b[:9],b*np.nan,b+np.arange(12)[:,None]*.03):
            with self.assertRaises(ValueError):
                fit(a,x)
        self.assertEqual(validate_hold(m,b,'TARGET'),1)
        with self.assertRaises(ValueError):
            validate_hold(m,np.vstack((b,a[:1])),'TARGET')
        for times in ([i/10 for i in range(10)], [i/10 for i in range(17) if i not in (6,7,8)]):
            with self.assertRaises(ValueError):
                usable([(t,a[0]) for t in times],17)


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.xyz = mesh()
        self.f = []
        for yaw,eye in [(0.,0.),(12.,.12)]:
            xy = pixels(self.xyz,K,None,'front',(0,yaw,0,eye),np.random.default_rng(5))
            self.f.append(observe(self.xyz,xy,0,K))

    def guided(self,previous=None,wrong=False):
        s = Session(self.xyz,SIZE,previous)
        for i in range(200):
            if s.stage in ('test','failed'):
                break
            target = s.stage=='hold' and s.step%2 and not (wrong and s.step==3)
            s.feed(replace(self.f[int(target)],time=i/10),SIZE)
        return s

    def test_reject_bad_iris_and_live_opt_in(self):
        f = self.f[0]
        obs = Observation(0,'OK',(0,0,0),(0,0,0))
        self.assertFalse(extract(f,obs,SIZE)[1])
        for iris in (None,f.iris*np.nan,f.iris+[[10,0],[0,0]],f.iris-1000):
            self.assertIsNone(extract(replace(f,iris=iris),obs,SIZE)[0])
        result = result_for(f)
        result.face_landmarks[0].extend([result.face_landmarks[0][33]]*10)
        self.assertIsNone(observation(result,(1280,720),0,self.xyz,80).iris)
        self.assertEqual(observation(result,(1280,720),0,self.xyz,80,eyes=True).iris.shape,(2,2))

    def test_no_calibration_events_repeat_or_stale_reference(self):
        s = self.guided()
        self.assertEqual(s.stage,'test')
        self.assertEqual(len(s.validation),2)
        self.assertFalse(s.gate.armed)
        def supply(index,n):
            for _ in range(n):
                s.feed(replace(self.f[index],time=s.shadow.last+.1),SIZE)
        supply(1,10)
        self.assertEqual(s.count,0)
        supply(0,10)
        supply(1,40)
        self.assertEqual(s.count,1)
        supply(0,10)
        supply(1,8)
        self.assertEqual(s.count,2)
        s.feed(replace(self.f[0],time=s.shadow.last+.6),SIZE)
        self.assertTrue(s.failure)
        self.assertFalse(s.gate.armed)
        supply(1,5)
        self.assertEqual(s.count,2)

    def test_export_round_trip_and_required_fresh_validation(self):
        s = self.guided()
        cfg = context(0,SIZE,PROFILE,80)
        with TemporaryDirectory() as tmp:
            file = Path(tmp)/'pair.json'
            write_new(file,candidate(s,cfg))
            with self.assertRaises(FileExistsError):
                write_new(file,candidate(s,cfg))
            data = read(file)
        model = restore(data,cfg)
        self.assertEqual(model,s.model)
        for bad in (dict(cfg,index=1),dict(cfg,size=[1,2]),context(0,SIZE,None,80)):
            with self.assertRaises(ValueError):
                restore(data,bad)
        for bad in (dict(data,reading=[]),dict(data,checksum='x'),dict(data,target=[0,0,0,0])):
            with self.assertRaises(ValueError):
                restore(bad,cfg)
        bad = dict(data,target=data['reading'])
        bad['checksum'] = digest({k:v for k,v in bad.items() if k!='checksum'})
        with self.assertRaises(ValueError):
            restore(bad,cfg)
        with self.assertRaises(ValueError):
            candidate(Session(self.xyz,SIZE,model),cfg)
        good = self.guided(model)
        self.assertEqual(good.stage,'test')
        self.assertEqual(good.groups[:2],[[],[]])
        bad = self.guided(model,wrong=True)
        self.assertEqual(bad.stage,'failed')
        self.assertEqual(bad.count,0)

    def test_loss_size_and_bad_visibility(self):
        for frame,size in [(Frame(0,reason='多人入镜'),SIZE),(self.f[0],(100,100))]:
            s = Session(self.xyz,SIZE)
            s.feed(frame,size)
            self.assertTrue(s.failure)
        s = Session(self.xyz,SIZE)
        for i in range(80):
            s.feed(replace(self.f[0],time=i/10,iris=None),SIZE)
        self.assertEqual(s.stage,'failed')
        self.assertIn('有效帧不足',s.failure)

    def test_independent_trials(self):
        result = run(130010,'eyes','front')
        self.assertIn('head',result['failures'])
        for name in ('target','brief','partial','single_eye'):
            scores = result['scenes'][name]['two_point']
            self.assertEqual(scores['hit_trials'],int(name=='target'))
            self.assertFalse(scores['false_triggers'])

    @patch('geometry_two_point_dialog.Capture')
    def test_no_camera_by_default_demo_and_stop(self,capture):
        v = Viewer()
        self.addCleanup(v.close)
        d = TwoPointDialog(v)
        self.addCleanup(d.reject)
        d.show()
        application.processEvents()
        d.play.click()
        for _ in range(215):
            d.poll()
        self.assertEqual(d.session.count,1)
        self.assertFalse(d.grab().isNull())
        d.stop.click()
        self.assertFalse(d.save.isEnabled())
        self.assertIsNone(d.session)
        capture.assert_not_called()
        d.live.click()
        self.assertTrue(capture.call_args.kwargs['eyes'])
        worker = capture.return_value
        worker.frames = Queue()
        worker.frames.put((time.monotonic(),SIZE,Frame(0,reason='未检测到人脸')))
        d.poll()
        self.assertIsNone(d.session)
        self.assertTrue(d.timer.isActive())
        for i in range(205):
            target = d.session and d.session.stage=='hold' and d.session.step%2
            worker.frames.put((time.monotonic(),SIZE,replace(self.f[int(bool(target))],time=i/10)))
            d.poll()
        self.assertEqual(d.session.stage,'test')
        d.stop.click()
        self.assertFalse(d.save.isEnabled())
        worker.requestInterruption.assert_called_once()
        d.released()
        self.assertTrue(d.save.isEnabled())
        d.live.click()
        d.reject()
        d.released()
        self.assertIsNone(d.export)
