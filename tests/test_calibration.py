import json, unittest
from pathlib import Path
from tempfile import TemporaryDirectory
import cv2
import numpy as np
from geometry.calibration import BOARD, calibrate, check_view, corners, load_profile, parameters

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
