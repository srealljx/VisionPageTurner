"""Opt-in camera acquisition for the geometry workbench. No frame persistence."""
from queue import Queue, Full
import time

import cv2
import mediapipe as mp
import numpy as np
from PySide6.QtCore import QThread

from geometry_selection import select
from geometry_frames import Frame, fit_frame
from geometry_regions import solve_guarded
from head_geometry import TASK, mp_rotation, solve, solve_robust


def detector():
    vision = mp.tasks.vision
    return vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_buffer=TASK.read_bytes()),
        running_mode=vision.RunningMode.VIDEO, num_faces=2,
        output_facial_transformation_matrixes=True))


def observation(result, size, seconds, xyz, focal, intrinsics=None, *, robust=False, regional=False,
                eyes=False):
    faces = result.face_landmarks
    if len(faces) != 1:
        return Frame(seconds, reason='多人入镜' if faces else '未检测到人脸')
    points = np.array([(p.x, p.y) for p in faces[0][:468]])
    if points.shape != (468, 2) or not np.isfinite(points).all():
        return Frame(seconds, reason='关键点不完整')
    frame = Frame(seconds, observed=points * size)
    if eyes and len(faces[0]) >= 478:
        frame.iris = np.array([(faces[0][i].x, faces[0][i].y) for i in (468,473)]) * size
    if len(result.facial_transformation_matrixes):
        try:
            frame.reference = mp_rotation(result.facial_transformation_matrixes[0])
        except (ValueError, np.linalg.LinAlgError):
            pass
    solver = solve
    if robust:
        solver = solve_guarded if regional else solve_robust
    return fit_frame(frame, xyz, size, focal, intrinsics,solver=solver)


class Capture(QThread):
    def __init__(self, index, xyz, focal, profile=None, *, robust=False, regional=False, eyes=False):
        super().__init__()
        self.index, self.xyz, self.focal = index, xyz, focal
        self.profile = profile
        self.robust = robust
        self.regional = regional
        self.eyes = eyes
        self.frames = Queue(maxsize=1)
        self.error = ''

    def run(self):
        cap = None
        try:
            cap = cv2.VideoCapture(self.index, cv2.CAP_DSHOW)
            if not cap.isOpened():
                self.error = '摄像头无法打开，请检查编号、权限和占用'
                return
            with detector() as model:
                start, last, size = time.monotonic(), -1, None
                while not self.isInterruptionRequested():
                    ok, image = cap.read()
                    stamp = time.monotonic()
                    if not ok or image is None:
                        self.error = '摄像头读取失败，请检查连接'
                        break
                    current = image.shape[1], image.shape[0]
                    if size and size != current:
                        self.error = '分辨率发生变化，请重新启动摄像头'
                        break
                    if not size:
                        try:
                            choice = select(current,self.index,self.profile,self.focal)
                            intrinsics = choice.k, choice.d
                        except ValueError as exc:
                            self.error = str(exc)
                            break
                    size = current
                    rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                    last = max(last+1, int((stamp-start)*1000))
                    result = model.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), last)
                    frame = observation(result, size, stamp-start, self.xyz, self.focal, intrinsics,
                                        robust=self.robust,regional=self.regional,eyes=self.eyes)
                    while not self.isInterruptionRequested():
                        try:
                            self.frames.put((stamp, size, frame), timeout=.05)
                            break
                        except Full:
                            continue
        except Exception as exc:
            self.error = f'摄像头或检测器异常 ({type(exc).__name__})'
        finally:
            if cap is not None:
                cap.release()
