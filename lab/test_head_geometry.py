import unittest

import cv2
import numpy as np

from geometry_benchmark import camera, project
from head_geometry import IDS, MP_TO_CV, TASK, angle_deg, mp_rotation, solve, template


class GeometryTests(unittest.TestCase):
    def setUp(self):
        self.x = np.random.default_rng(27).uniform([-6, -5, -3], [6, 5, 4], (16, 3))
        self.k = camera(1280, 720)
        self.r = cv2.Rodrigues(np.array([.12, -.22, .04]))[0] @ MP_TO_CV
        self.c = -self.r.T @ np.array([1., -2., 65.])
        self.y = project(self.x, self.r, self.c, self.k)

    @unittest.skipUnless(TASK.is_file(), 'MediaPipe task not installed')
    def test_model(self):
        face = template()
        self.assertEqual(face.shape, (len(IDS), 3))
        np.testing.assert_allclose(face[0]+face[1], 0, atol=1e-6)
        self.assertGreater(face[IDS.index(1), 2], 0)

    def test_inverse_and_axes(self):
        fit = solve(self.x, self.y, self.k)
        np.testing.assert_allclose(fit.center, self.c, atol=1e-5)
        self.assertLess(angle_deg(fit.rotation, self.r), .001)
        matrix = np.eye(4)
        matrix[:3, :3] = 2 * MP_TO_CV @ self.r
        np.testing.assert_allclose(mp_rotation(matrix), self.r, atol=1e-7)

    def test_distortion(self):
        d = np.array([-.18, .04, .003, -.001, 0])
        y = cv2.projectPoints(self.x, cv2.Rodrigues(self.r)[0], -self.r @ self.c,
                              self.k, d)[0].reshape(-1, 2)
        np.testing.assert_allclose(solve(self.x, y, self.k, d).center, self.c, atol=1e-4)

    def test_scale_ambiguity(self):
        y = project(self.x*1.1, self.r, self.c, self.k)
        fit = solve(self.x, y, self.k)
        self.assertLess(fit.rms, .001)
        np.testing.assert_allclose(fit.center, self.c/1.1, atol=1e-4)

    def test_outliers(self):
        self.y[:2] += 70
        fit = solve(self.x, self.y, self.k)
        self.assertEqual(fit.inliers, 14)
        np.testing.assert_allclose(fit.center, self.c, atol=1e-4)

    def test_invalid(self):
        for y in (self.y[:4], self.y*float('nan'), np.zeros_like(self.y)):
            with self.assertRaises(ValueError):
                solve(self.x, y, self.k)
        with self.assertRaises(ValueError):
            mp_rotation(np.diag([-1., 1., 1., 1.]))

    def test_mirror_rejected(self):
        self.y[:, 0] = 1280-self.y[:, 0]
        with self.assertRaises(ValueError):
            solve(self.x, self.y, self.k)
