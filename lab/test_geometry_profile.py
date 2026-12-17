import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from geometry_personal import analyze_study
from geometry_profile import digest, load_candidates, validate, write_new
from test_geometry_personal import sequence, SIZE, PROFILE, IDS, TASK


@unittest.skipUnless(TASK.is_file(),'MediaPipe task missing')
class PrivateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.views = np.array([f.observed[list(IDS)] for f in sequence()])
        cls.report,cls.points,cls.saved = analyze_study(cls.views,SIZE,0,PROFILE,80)

    def test_private_round_trip(self):
        self.assertNotIn('coefficients',json.dumps(self.report))
        with TemporaryDirectory() as folder:
            path = Path(folder)/'shape.json'
            write_new(path,self.saved)
            with self.assertRaises(FileExistsError):
                write_new(path,{})
            data = load_candidates(path,PROFILE,0)
            shapes = validate(data,PROFILE,0,SIZE)
            self.assertEqual(set(shapes),{'three','eight'})
            for key,fit in shapes.items():
                np.testing.assert_allclose(fit.points,self.points[key])
            # Deliberately destroy training diversity. Old fits still use only the held-out set.
            views = self.views.copy()
            views[:16] = views[0]
            report,_,candidate = analyze_study(views,SIZE,0,PROFILE,80,data)
            self.assertIsNone(candidate)
            self.assertEqual(report['recheck']['eight']['median_px'],self.report['eight']['median_px'])
            self.assertIn('error',report['eight'])
            self.assertNotIn('coefficients',json.dumps(report))

    def test_assumed_never_exports(self):
        self.assertIsNone(analyze_study(self.views,SIZE,0,None,100)[2])

    def test_mismatch_and_corruption(self):
        for profile,index,size in [(None,0,SIZE),(PROFILE,1,SIZE),(PROFILE,0,(640,360)),
                                   (dict(PROFILE,D=[.1]*5),0,SIZE)]:
            with self.assertRaises(ValueError):
                validate(self.saved,profile,index,size)
        for damaged in [self.report,dict(self.saved,checksum=''),dict(self.saved,schema='v2')]:
            with self.assertRaises(ValueError):
                validate(damaged,PROFILE,0,SIZE)
        for key,value in [('coefficients',[.1]*3),('coefficients',[.9]*8),
                          ('paired',6),('median_px',[2,2]),('usable',11)]:
            bad = deepcopy(self.saved)
            bad['models']['eight'][key] = value
            del bad['checksum']
            bad['checksum'] = digest(bad)
            with self.assertRaises(ValueError):
                validate(bad,PROFILE,0,SIZE)
