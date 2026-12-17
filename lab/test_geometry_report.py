import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from geometry_profile import write_new
from geometry_report import comparison, render, save_report


def record():
    score = dict(paired=8,preferred=True,median_px=[1.2,.8],reason='通过')
    return dict(schema='srtp.geometry.research.v1',source='calibrated',size=[640,480],
                fx=642,fy=638,train_count=16,validation_count=8,three=score,
                eight=dict(score,median_px=[1.2,.5]),blind_three=dict(focal=704),
                blind_eight_px=608,passed_three=False)


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def add(self,name,**updates):
        path = self.root/(name+'.json')
        write_new(path,dict(record(),**updates))
        return path

    def test_groups_and_missing_pairs(self):
        a = self.add('A')
        b = self.add('B',three={'error':'<script>alert(1)</script>'},blind_three=dict(focal=None),
                     recheck={'eight':record()['eight']})
        c = self.add('C',eight=dict(record()['eight'],paired=7,median_px=[3,.7]))
        runs,res,n,ref = comparison([a,b,c])
        self.assertEqual((len(runs),n,ref),(3,1,640))
        self.assertEqual(res['three']['passed'],2)
        self.assertAlmostEqual(res['three']['deviation'],10.)
        self.assertAlmostEqual(res['eight']['deviation'],5.)
        self.assertAlmostEqual(res['eight']['gain'],.7)
        path = self.root/'test.html'
        save_report([a,b,c],path)
        html = path.read_text(encoding='utf8')
        self.assertIn('旧八参数复验',html)
        self.assertNotIn('<script>',html)
        self.assertNotIn(str(self.root),html)
        with self.assertRaises(FileExistsError):
            save_report([a],path)

    def test_no_fake_reference(self):
        path = self.add('A',source='assumed',blind_eight_px=None)
        self.assertIsNone(comparison([path])[1]['three']['deviation'])
        self.assertIn('假设焦距',render([path]))

    def test_mismatch_private_and_malformed(self):
        a = self.add('A')
        cases = [{},{'size':[320,240]},{'source':'assumed'},{'configuration':'different'},
                 {'schema':'srtp.geometry.shape.v1'},{'fx':False},{'blind_three':{}},
                 {'three':dict(paired=1,median_px=[1,.2],preferred=True,reason='')},
                 {'three':None},{'eight':{}},{'recheck':[]}]
        for i,flags in enumerate(cases):
            with self.subTest(flags=flags),self.assertRaises(ValueError):
                comparison([a,self.add(str(i),**flags)])
