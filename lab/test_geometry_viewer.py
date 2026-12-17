"""Offscreen and synthetic tests only, no local user records."""
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import numpy as np
from qt_test_support import application
from geometry_frames import Experiment, packet
from head_geometry import TASK
from geometry_viewer import Viewer


@unittest.skipUnless(TASK.is_file(), 'MediaPipe task missing')
class ViewerTests(unittest.TestCase):
    def test_scale_and_outliers(self):
        f = Experiment(scale=110, noise=0).get(8)
        self.assertLess(f.fit.rms, .001)
        np.testing.assert_allclose(f.fit.center, f.truth/1.1, atol=.001)
        g = Experiment(noise=0, outliers=True).get(8)
        self.assertEqual(g.fit.inliers, 14)
        self.assertNotIn(4, g.fit.indices)

    def test_history_and_rejection(self):
        f = Experiment(noise=0).get(0)
        marks = np.zeros((2, 478, 3))
        marks[:, :468, :2] = f.observed/[1280, 720]
        d = dict(elapsed_s=np.array([2., 2.1]), landmarks=marks, face_count=[1,0],
                 landmarks_valid=[True,False], image_size=[[1280,720]]*2, pose_valid=[False]*2)
        v = Viewer()
        self.addCleanup(v.close)
        v.load(d)
        v.fill()
        self.assertTrue(v.export_button.isEnabled())
        self.assertFalse(v.scale.isEnabled())
        self.assertIsNotNone(v.frame.fit)
        self.assertIsNone(v.frame.delta)
        v.step(1)
        self.assertIsNone(v.frame.fit)
        self.assertFalse(v.grab().isNull())
        with TemporaryDirectory() as folder:
            path = Path(folder)/'实验.csv'
            v.exp.export(path)
            with path.open(encoding='utf-8-sig') as fp:
                rows = list(csv.DictReader(fp))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]['cx'], '')
            self.assertNotEqual(rows[1]['status'], 'OK')
            with self.assertRaises(FileExistsError):
                v.exp.export(path)

    def test_playback(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.show()
        v.toggle()
        self.assertTrue(v.timer.isActive())
        v.step(1)
        self.assertEqual(v.seek.value(), 1)
        self.assertFalse(v.timer.isActive())
        v.focal.setValue(90)
        self.assertEqual(v.exp.focal, 90)
        self.assertEqual(v.seek.value(), 1)
        v.labels.setChecked(True)
        v.fill()
        application.processEvents()
        self.assertFalse(v.grab().isNull())
        v.seek.setValue(239)
        v.toggle()
        self.assertEqual(v.seek.value(), 0)

    def test_packet_name(self):
        with self.assertRaises(ValueError):
            packet('other.npz')

    def test_unverified_requires_opt_in_and_never_bypasses_manifest(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)/'samples.npz'
            np.savez(path, elapsed_s=[0.], timestamp_ms=[1], frame_utc=[''],
                     image_size=[[1280,720]], face_count=[0], reason=['NO_FACE'],
                     landmarks=np.full((1,478,3), np.nan), landmarks_valid=[False],
                     pose=np.full((1,4,4), np.nan), pose_valid=[False],
                     features6=np.full((1,6), np.nan), feature_valid=[False])
            with self.assertRaises(FileNotFoundError):
                packet(path)
            exp = Experiment(packet(path, allow_unverified=True))
            self.assertEqual(exp.source, 'unverified')
            self.assertIsNone(exp.get(0).fit)
            path.with_name('manifest.json').write_text('{}')
            with self.assertRaises(ValueError):
                packet(path, allow_unverified=True)
