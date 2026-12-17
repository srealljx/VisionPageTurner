"""M3.3. Pixel-space calibration for one unmirrored DirectShow configuration."""
import json
from pathlib import Path

import cv2
import numpy as np

PATTERN = (9, 6)
FIT, CHECK = 12, 3
BOARD = np.zeros((54, 3), np.float32)
BOARD[:, :2] = np.mgrid[:9, :6].T.reshape(-1, 2)*25
SCHEMA = 'srtp.dshow.9x6.25mm.v1'


def corners(bgr):
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    ok, pts = cv2.findChessboardCornersSB(gray, PATTERN)
    if not ok:
        raise ValueError('未找到全部 54 个内角点，请完整入镜、对焦并避免反光')
    return pts.reshape(-1, 2)


def check_view(points, size, previous):
    if (points.shape != (54, 2) or not np.isfinite(points).all()
            or (points < 0).any() or (points >= size).any()):
        raise ValueError('角点无效或超出画面')
    if cv2.contourArea(cv2.convexHull(points.astype(np.float32))) < .025*np.prod(size):
        raise ValueError('棋盘格过小，请靠近摄像头')
    for old in previous:
        if min(np.sqrt(np.mean(np.sum(((points-q)/size)**2, axis=1)))
               for q in (old, old[::-1])) < .035:
            raise ValueError('与已采视角接近，请改变位置、倾角或距离')


def parameters(profile, index, size=None):
    try:
        w, h = profile['size']
        if (profile['schema'] != SCHEMA or profile['index'] != index
                or not all(type(v) is int and 0 < v <= 16384 for v in (w,h))):
            raise ValueError
        k = np.asarray(profile['K'], float)
        d = np.asarray(profile['D'], float)
        errors = np.asarray(profile['check_px'], float)
        rms = float(profile['fit_px'])
        if (k.shape != (3,3) or d.shape != (5,) or errors.shape != (CHECK,)
                or not all(np.isfinite(a).all() for a in (k,d,errors,rms))
                or not np.array_equal(k[2], [0,0,1]) or k[0,1] or k[1,0]
                or not (.15*w < k[0,0] < 6*w and .15*w < k[1,1] < 6*w)
                or not (0 < k[0,2] < w and 0 < k[1,2] < h)
                or np.max(abs(d)) > 20 or not 0 <= rms <= 1.5
                or np.min(errors) < 0 or np.max(errors) > 2):
            raise ValueError
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError('标定文件、机号或误差不符合要求，请核对设备并重新标定') from None
    if size is not None and (w,h) != tuple(size):
        raise ValueError(f'标定分辨率 {w}×{h} 与实际 {size[0]}×{size[1]} 不符，已停止')
    return k,d


def load_profile(path, index):
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError('标定文件过大')
    profile = json.loads(path.read_text(encoding='utf8'))
    parameters(profile, index)
    return profile


def calibrate(views, size, index):
    if len(views) != FIT+CHECK:
        raise ValueError('需要 12 个拟合视角和 3 个验证视角')
    for i, pts in enumerate(views):
        check_view(pts, size, views[:i])
    train = [np.asarray(v, np.float32) for v in views[:FIT]]
    if np.any(np.ptp(np.vstack(train), axis=0)/size < .60):
        raise ValueError('拟合视角覆盖不足，请让角点靠近画面四边')
    rms,k,d,rotations,_ = cv2.calibrateCamera([BOARD]*FIT, train, size, None, None)
    normals = [cv2.Rodrigues(r)[0][:2,2] for r in rotations]
    if not np.isfinite(k).all() or np.any(np.ptp(normals, axis=0) < .3):
        raise ValueError('倾斜变化不足，请增加左右、上下两轴倾角')
    errors = []
    # New views only. Use half the grid for extrinsics, score the remaining corners.
    mask = np.arange(54)%2 == 0
    for pts in views[FIT:]:
        ok,rv,tv = cv2.solvePnP(BOARD[mask], pts[mask], k, d)
        if not ok or tv[2,0] <= 0:
            raise ValueError('验证视角位姿求解失败')
        pred = cv2.projectPoints(BOARD[~mask],rv,tv,k,d)[0].reshape(-1,2)
        errors.append(float(np.sqrt(np.mean(np.sum((pred-pts[~mask])**2,axis=1)))))
    profile = dict(schema=SCHEMA, index=index, size=list(size), K=k.tolist(),
                   D=d.ravel().tolist(), fit_px=rms, check_px=errors)
    if rms > 1.5 or max(errors) > 2:
        raise ValueError(f'拟合 {rms:.2f} px，最差验证 {max(errors):.2f} px，请检查打印平整度与清晰度')
    parameters(profile,index,size)
    return profile
