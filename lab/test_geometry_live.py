"""Camera is replaced throughout, including the real model smoke test."""
import time
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

import numpy as np
from qt_test_support import application
from geometry_live import Capture, observation
from geometry_frames import Experiment, Frame
from geometry_viewer import Viewer
from head_geometry import TASK


def result_for(frame):
    face = [SimpleNamespace(x=x, y=y) for x,y in frame.observed/[1280,720]]
    return SimpleNamespace(face_landmarks=[face], facial_transformation_matrixes=[])


@skipUnless(TASK.is_file(), 'MediaPipe task missing')
class LiveTests(TestCase):
    def test_observations(self):
        exp = Experiment(noise=0)
        frame = exp.get(5)
        result = result_for(frame)
        def read():
            return observation(result, (1280,720), 0, exp.xyz, 80)
        np.testing.assert_allclose(read().fit.center, frame.truth, atol=.001)
        result.face_landmarks *= 2
        self.assertEqual(read().reason, '多人入镜')
        result.face_landmarks.pop()
        result.face_landmarks[0][15].x = np.nan
        self.assertIsNone(read().fit)
        result.face_landmarks.clear()
        self.assertEqual(read().reason, '未检测到人脸')

    def test_reference(self):
        v = Viewer()
        self.addCleanup(v.close)
        v.mark()
        self.assertIn('0.00°', v.offset.text())
        v.step(30)
        self.assertNotIn('转角 0.00°', v.offset.text())
        v.focal.setValue(85)
        self.assertIsNone(v.anchor)

    def until(self, condition):
        end = time.monotonic()+5
        while not condition() and time.monotonic()<end:
            application.processEvents()
            time.sleep(.005)
        self.assertTrue(condition())

    @patch('geometry_live.cv2.VideoCapture')
    @patch('geometry_live.detector')
    def test_live_stop_and_close(self, factory, camera):
        v = Viewer()
        self.addCleanup(v.close)
        v.show()
        v.step(7)
        camera.return_value.read.return_value = True, np.zeros((72,128,3), np.uint8)
        model = factory.return_value.__enter__.return_value
        model.detect_for_video.return_value = result_for(v.frame)
        # Keep focal lengths and coordinates proportional to the input resolution.
        camera.assert_not_called()
        v.toggle_camera()
        self.until(lambda: v.frame.fit is not None)
        self.assertFalse(v.export_button.isEnabled())
        v.mark()
        self.assertIsNotNone(v.anchor)
        self.assertFalse(v.grab().isNull())
        v.last_stamp -= 2
        v.poll_camera()
        self.assertIsNone(v.anchor)
        self.until(lambda: v.frame.fit is not None)
        v.mark()
        model.detect_for_video.return_value = SimpleNamespace(face_landmarks=[])
        self.until(lambda: v.frame.reason == '未检测到人脸')
        self.assertIsNone(v.anchor)
        self.assertFalse(v.set_ref.isEnabled())
        for _ in range(125):
            v.display_live(Frame(3, reason='失跟'))
        self.assertEqual(len(v.exp.cache), 120)
        v.toggle_camera()
        self.until(lambda: v.worker is None)
        self.assertEqual(v.seek.value(), 7)
        camera.return_value.release.assert_called_once()
        v.toggle_camera()
        self.until(lambda: v.frame.reason == '未检测到人脸')
        v.close()
        self.until(lambda: v.worker is None)
        self.assertFalse(v.isVisible())
        self.assertEqual(camera.return_value.release.call_count, 2)

    @patch('geometry_live.cv2.VideoCapture')
    def test_real_model_on_blank_input(self, camera):
        camera.return_value.read.side_effect = [(True, np.zeros((240,320,3), np.uint8)), (False,None)]
        worker = Capture(0, Experiment().xyz, 80)
        worker.run()
        self.assertIn('读取失败', worker.error)
        self.assertEqual(worker.frames.get_nowait()[2].reason, '未检测到人脸')
        camera.return_value.release.assert_called_once()

    @patch('geometry_live.cv2.VideoCapture')
    def test_denied(self, camera):
        camera.return_value.isOpened.return_value = False
        worker = Capture(0, Experiment().xyz, 80)
        worker.run()
        self.assertIn('无法打开', worker.error)
        camera.return_value.release.assert_called_once()
