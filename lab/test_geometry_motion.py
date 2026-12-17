from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from geometry_frames import Frame
from geometry_motion_benchmark import scenario,summarize,MOUNTS,ACTIONS
from geometry_shadow import Shadow
from head_geometry import TASK,mesh
from test_geometry_personal import sequence,K,SIZE


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class MotionTests(unittest.TestCase):
    def test_invariance_and_coverage(self):
        row = scenario(mesh(),K,None,11022,False,noise=0.)
        for mount in MOUNTS:
            for key,(angles,_) in ACTIONS.items():
                item = row[mount][key]
                np.testing.assert_allclose(item['geometry'],angles[:2],atol=.001)
                self.assertLess(item['shift_error'],.001)
        missing = dict(row,front={'failure':'不稳定'})
        summary = summarize([row,missing])
        self.assertEqual(summary['common']['paired'],4)
        self.assertEqual(summary['common']['total'],8)
        self.assertLess(summary['common']['geometry'][1],.001)
        self.assertEqual(summary['front']['initialized'],1)

    def test_causal_and_no_default_output(self):
        f,g = list(sequence())[:2]
        s = Shadow(mesh(),SIZE)
        for i in range(31):
            sample = s.observe(replace(f,time=i/10),SIZE)
            self.assertFalse(sample.angles)
        for i in range(31,46):
            sample = s.observe(replace(g,time=i/10),SIZE)
            self.assertEqual(sample.status,'OK')
            self.assertEqual(sample.prediction,'UNKNOWN')
            self.assertFalse(sample.triggered)
        s.observe(Frame(4.6,reason='多人入镜'),SIZE)
        self.assertIsNone(s.reference.anchor)
        self.assertFalse(s.observe(replace(g,time=4.7),SIZE).angles)

    def test_synthetic_gate_and_invalidation(self):
        f,g = list(sequence())[:2]
        def rule(angles,shift,light):
            return 'TARGET' if abs(angles[1]) > 5 else 'READING'
        for size,t in [((320,240),5.6),(SIZE,6.2),(SIZE,5.4)]:
            s = Shadow(mesh(),SIZE,rule)
            events = [s.observe(replace(f if i<40 else g,time=i/10),SIZE) for i in range(56)]
            self.assertEqual(sum(r.triggered for r in events),1)
            self.assertFalse(s.observe(replace(g,time=t),size).angles)
            self.assertIsNone(s.reference.anchor)
            self.assertIsNone(s.gate.last_update)

    def test_existing_recording_remains_reproducible(self):
        from test_replay import recording
        from replay import load_recording,verify,replay
        with TemporaryDirectory() as folder:
            record = load_recording(recording(Path(folder),gap=True,grace=.1))
            self.assertTrue(verify(record)['passed'])
            baseline = replay(record)
            self.assertTrue(baseline['trigger_times'])
            self.assertTrue(all(e['trigger']==e['online_trigger'] for e in baseline['trace']))
