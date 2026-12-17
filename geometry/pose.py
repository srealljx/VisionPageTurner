"""Synthetic pose experiments in the head coordinate frame."""
from dataclasses import dataclass

import cv2
import numpy as np

MP_TO_CV = np.diag([1., -1., -1.])


@dataclass(frozen=True)
class Pose:
    rotation: np.ndarray  # head to OpenCV camera
    center: np.ndarray    # camera in head coordinates, template units
    inliers: int
    rms: float            # pixels, inliers only
    indices: tuple = ()


def angle_deg(a, b):
    return float(np.degrees(np.arccos(np.clip((np.trace(a.T @ b)-1)/2, -1, 1))))


def mp_rotation(matrix):
    """Convert MediaPipe camera axes only. Head axes remain canonical."""
    if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
        raise ValueError('Invalid pose')
    u, s, vt = np.linalg.svd(matrix[:3, :3])
    if s[-1] < 1e-6 or s[0]/s[-1] > 3 or np.linalg.det(u @ vt) < 0:
        raise ValueError('Degenerate pose')
    return MP_TO_CV @ u @ vt


def solve(points, pixels, k, distortion=None, threshold=4.):
    x, y, k = [np.ascontiguousarray(a, dtype=float) for a in (points, pixels, k)]
    if (x.ndim != 2 or x.shape[1] != 3 or len(x) < 8 or y.shape != (len(x), 2)
            or k.shape != (3, 3) or not all(np.isfinite(a).all() for a in (x, y, k))
            or min(k[0, 0], k[1, 1]) <= 0 or not np.allclose(k[2], [0, 0, 1])
            or not np.isfinite(threshold) or threshold <= 0):
        raise ValueError('Invalid observations or camera')
    if distortion is not None:
        distortion = np.asarray(distortion, dtype=float).ravel()
        if distortion.size not in (4, 5, 8, 12, 14) or not np.isfinite(distortion).all():
            raise ValueError('Invalid distortion')
    if np.linalg.matrix_rank(y-y.mean(0)) < 2 or np.linalg.matrix_rank(x-x.mean(0)) < 3:
        raise ValueError('Degenerate geometry')
    ok, rv, tv, idx = cv2.solvePnPRansac(
        x, y, k, distortion, iterationsCount=200, reprojectionError=threshold,
        confidence=.999, flags=cv2.SOLVEPNP_EPNP)
    if not ok or idx is None or len(idx) < max(8, int(np.ceil(.65*len(x)))):
        raise ValueError('Insufficient consensus')
    i = idx.ravel()
    rv, tv = cv2.solvePnPRefineLM(x[i], y[i], k, distortion, rv, tv)
    r = cv2.Rodrigues(rv)[0]
    center = -r.T @ tv.ravel()
    projected = cv2.projectPoints(x[i], rv, tv, k, distortion)[0].reshape(-1, 2)
    rms = float(np.sqrt(np.mean(np.sum((projected-y[i])**2, axis=1))))
    if (not np.isfinite(rms) or rms > threshold or not np.all((x @ r.T + tv.ravel())[:, 2] > 0)
            or not center[2] > 0):
        raise ValueError('Invalid fit or camera behind face')
    return Pose(r, center, len(i), rms, tuple(map(int, i)))
