"""Offline research only. Head frame: canonical axes, origin midway between outer canthi."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np

TASK = Path(__file__).with_name('face_landmarker.task')
META_SHA = 'bdbcda96dfcb7da883da124aaa2c55dee49770d934f0fcc71747f8c21bdc75b4'
IDS = (33, 263, 133, 362, 1, 6, 168, 10, 109, 338, 127, 356, 50, 280, 205, 425)
MP_TO_CV = np.diag([1., -1., -1.])


def mesh(task=TASK):
    with ZipFile(task) as z:
        blob = z.read('geometry_pipeline_metadata_landmarks.binarypb')
    # Only this exact serialized proto layout is supported. Field 3 fixed32, XYZUV.
    if sha256(blob).hexdigest() != META_SHA:
        raise ValueError('Unverified geometry metadata')
    fields = np.frombuffer(blob, [('tag', 'u1'), ('v', '<f4')], count=468*5, offset=8)
    if not np.all(fields['tag'] == 29):
        raise ValueError('Unexpected vertex layout')
    xyz = fields['v'].reshape(468, 5)[:, :3].astype(float)
    return xyz - xyz[[33, 263]].mean(axis=0)


def template(task=TASK):
    return mesh(task)[list(IDS)]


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


def solve_robust(points, pixels, k, distortion=None, threshold=4.):
    """M4.6. Keep the initial consensus gate, smooth the final pose across mask changes."""
    initial = solve(points,pixels,k,distortion,threshold)
    return _refine_robust(initial,points,pixels,k,distortion,threshold)


def _refine_robust(initial,points,pixels,k,distortion,threshold):
    x,y,k = [np.ascontiguousarray(a,dtype=float) for a in (points,pixels,k)]
    d = None if distortion is None else np.asarray(distortion,float)
    pose = np.r_[cv2.Rodrigues(initial.rotation)[0].ravel(),-initial.rotation@initial.center]
    cutoff = np.clip(4*initial.rms,threshold/2,threshold)
    for _ in range(12):
        uv,jac = cv2.projectPoints(x,pose[:3],pose[3:],k,d)
        residual = y-uv.reshape(-1,2)
        # Square root of the Cauchy weight, smoothly tapered to zero for gross outliers.
        scaled = np.linalg.norm(residual,axis=1)/threshold
        u = np.clip(scaled*(threshold/cutoff)-2.,0.,1.)
        weight = (1-u*u*(3-2*u))/np.sqrt(1+scaled**2)
        w = weight.repeat(2)
        step,_,rank,_ = np.linalg.lstsq(jac[:,:6]*w[:,None],residual.ravel()*w,rcond=None)
        if rank < 6 or not np.isfinite(step).all():
            raise ValueError('Degenerate geometry')
        pose += step
        if np.max(np.abs(step)) < 1e-6:
            break
    r = cv2.Rodrigues(pose[:3])[0]
    center = -r.T@pose[3:]
    uv = cv2.projectPoints(x,pose[:3],pose[3:],k,d)[0].reshape(-1,2)
    errors = np.sum((uv-y)**2,axis=1)
    # Keep the original consensus as the support for reporting unweighted RMS.
    rms = float(np.sqrt(np.mean(errors[list(initial.indices)])))
    if (not np.isfinite(rms) or rms > threshold or not center[2] > 0
            or not np.all((x@r.T+pose[3:])[:,2] > 0)):
        raise ValueError('Invalid fit or camera behind face')
    return Pose(r,center,initial.inliers,max(initial.rms,rms),initial.indices)
