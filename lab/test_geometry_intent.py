from dataclasses import replace
import unittest

import numpy as np

from geometry_benchmark import camera
from geometry_frames import Frame
from geometry_intent import Comparison, Direction, Output, decisions
from geometry_intent_benchmark import (
    DIRECTION, SIZE, assess, features, movement, pixels, summarize, trial,
)
from geometry_shadow import Observation
from head_geometry import TASK, mesh
from test_geometry_personal import sequence


class RuleTests(unittest.TestCase):
    def test_direction_is_explicit_and_bounded(self):
        for degrees in (0,8,20,np.nan,np.inf):
            with self.assertRaises(ValueError):
                Direction(0,degrees)
        for angles,expected in [((0,6),'READING'),((0,8),'UNKNOWN'),((0,9),'TARGET'),
                                ((6,19),'TARGET'),((6.1,12),'UNKNOWN'),((0,20),'UNKNOWN'),
                                ((0,-12),'UNKNOWN'),((0,12,np.nan),'UNKNOWN')]:
            self.assertEqual(DIRECTION.classify(angles),expected)
        self.assertEqual(Direction(-12,0).classify((-12,0)), 'TARGET')

    def test_abstention_and_translation_veto(self):
        s = Observation(0,'OK',(0,12,0),(0,0,0),(0,12))
        self.assertEqual(decisions(s,'TARGET',None)['geometry'],'UNKNOWN')
        self.assertEqual(decisions(s,'READING',DIRECTION)['agreement'],'UNKNOWN')
        self.assertEqual(decisions(s,'TARGET',DIRECTION)['agreement'],'TARGET')
        for t in [(0,0,4.1),(np.nan,0,0),()]:
            row = decisions(replace(s,translation=t),'TARGET',DIRECTION)
            self.assertEqual(row,dict(model='TARGET',light='TARGET',geometry='UNKNOWN',agreement='UNKNOWN'))
        self.assertEqual(decisions(replace(s,status='lost'),'TARGET',DIRECTION)['light'],'UNKNOWN')

    def test_score_after_prediction_counts_misses_and_relabels_identical_observations(self):
        traces = [dict(x=Output('TARGET',i in (4,7))) for i in range(10)]
        hit = assess(traces,['READING']*2+['TARGET']*8)['x']
        false = assess(traces,['READING']*10)['x']
        self.assertEqual(hit['events'],false['events'])
        self.assertEqual((hit['hit_trials'],hit['duplicate_target_triggers'],false['false_triggers']),(1,1,2))
        self.assertAlmostEqual(hit['latencies_seconds'][0],.2)
        miss = assess([dict(x=Output('UNKNOWN',False))],['TARGET'])['x']
        self.assertEqual((miss['target_trials'],miss['hit_trials'],miss['unknown_frames']),(1,0,1))


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class SyntheticTests(unittest.TestCase):
    def test_exact_counterexamples(self):
        xyz = mesh()
        def image(case):
            return pixels(xyz,camera(*SIZE,1.),None,'side',movement(case,19),
                          np.random.default_rng(13),camera_motion=case=='camera')
        np.testing.assert_allclose(image('head_only'),image('camera'),atol=1e-10,rtol=0.)
        for a,b in [('neutral','eyes_only'),('head_only','combined')]:
            np.testing.assert_array_equal(image(a)[:468],image(b)[:468])
            self.assertGreater(np.linalg.norm(features(image(a))[:4]-features(image(b))[:4]),.1)

    def test_reference_cannot_be_learned_from_labeled_window(self):
        class Stub:
            def diagnose(self,x):
                return x,None,'OK'
        s = Comparison(mesh(),SIZE,Stub(),DIRECTION)
        f = next(sequence())
        for i in range(45):
            out = s.step(replace(f,time=i/10),SIZE,'READING' if i<39 else 'TARGET')
        self.assertIsNone(s.shadow.reference.anchor)
        self.assertTrue(out['model'].fired)
        self.assertEqual(out['geometry'],Output('UNKNOWN',False))
        with self.assertRaises(RuntimeError):
            s.initialize(f,SIZE)
        for t,size in [(4.4,SIZE),(4.3,SIZE),(np.nan,SIZE),(4.5,(20,30))]:
            with self.assertRaises(ValueError):
                s.step(Frame(t),size,'TARGET')

    def test_paired_clips(self):
        cases = ('head_only','camera','combined','neutral','eyes_only','brief')
        r = trial(100010,camera(*SIZE,1.),None,cases,mounts=('front',))
        clips = r['mounts']['front']['cases']
        self.assertEqual(clips['head_only'],clips['camera'])
        for key in ('light','geometry'):
            for a,b in [('head_only','combined'),('neutral','eyes_only')]:
                self.assertEqual(clips[a]['scores'][key]['trace'],clips[b]['scores'][key]['trace'])
                self.assertEqual(clips[a]['scores'][key]['events'],clips[b]['scores'][key]['events'])
        for clip in clips.values():
            self.assertEqual(clip['scores']['model'],clip['scores']['refit'])
        summary = summarize([r])['front']
        for row in summary['all'].values():
            self.assertEqual(row['targets'],2)
            self.assertEqual(row['hits']+row['missed'],2)
        self.assertTrue(all(row['false']==0 for row in summary['cases']['brief'].values()))
        self.assertEqual(summary['cases']['combined']['geometry']['hits'],1)
        self.assertEqual(summary['cases']['head_only']['geometry']['false'],1)
