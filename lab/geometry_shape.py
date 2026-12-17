"""M4.1–M4.2: experimental shared shape and per-view pose fit, in template units."""
from dataclasses import dataclass

import cv2
import numpy as np

from head_geometry import IDS, solve, template

BOUNDS = np.array([.20,.35,1.25,.16,.09,1.2,.7,.25])


def basis(x, expanded=False):
    # Each column is a displacement field. The two outer canthi remain fixed.
    b = np.zeros((len(IDS), 3, 8 if expanded else 3))
    b[:, 1, 0] = x[:, 1]
    b[:, 2, 1] = x[:, 2]
    for idx, weight in ((1, 1.), (6, .6), (168, .3)):
        b[IDS.index(idx), 2, 2] = weight
    if expanded:
        for i,idx in enumerate(IDS):
            side = np.sign(x[i,0])
            if idx in (127,356,50,280,205,425):
                b[i,0,3] = x[i,0]
                b[i,0,4] = side*x[i,0]
                b[i,2,5] = 1. if idx not in (127,356) else .25
                b[i,2,6] = side
            elif idx in (133,362):
                b[i,0,7] = x[i,0]
    return b


def relative_change(center, initial):
    a,b = np.asarray(center, float), np.asarray(initial, float)
    if (a.shape != (3,) or b.shape != (3,) or not np.isfinite([a,b]).all()
            or np.linalg.norm(b) <= 1e-9):
        raise ValueError('Invalid camera centers')
    return (a-b)/np.linalg.norm(b), np.linalg.norm(a)/np.linalg.norm(b)-1


@dataclass(frozen=True)
class ShapeFit:
    points: np.ndarray
    coefficients: np.ndarray
    usable: int
    total: int


@dataclass(frozen=True)
class FocalFit:
    shape: ShapeFit
    focal: float
    condition: float
    log_gain: float
    residual_px: float


def _linearize(points, fields, pose, pixels, k, d, joint=False):
    rv,t = pose[:3], pose[3:]
    projected, jac = cv2.projectPoints(points, rv, t, k, d)
    residual = pixels-projected.reshape(-1, 2)
    # Pixel derivatives w.r.t. camera-space translation also apply to R dX.
    rotation = cv2.Rodrigues(rv)[0]
    shape_jac = jac[:,3:6].reshape(-1,2,3) @ (rotation @ fields)
    weight = np.sqrt(2/np.maximum(2, np.linalg.norm(residual, axis=1))).repeat(2)
    shared = shape_jac.reshape(-1,fields.shape[2])
    if joint:
        # f = exp(log_f); fx and fy vary together.
        shared = np.column_stack([shared, k[0,0]*(jac[:,6]+jac[:,7])])
    return weight[:,None]*jac[:,:6], weight[:,None]*shared, weight*residual.ravel()


def estimate(views, k, d=None, *, expanded=False):
    """views: V x 16 x 2 original pixels, one subject, one fixed camera setup."""
    return _fit(views,k,d,None,expanded=expanded)


def estimate_focal(views, size, start_ratio=.8, *, omit=(), expanded=False):
    """Blind fit: centered principal point, square pixels, no distortion."""
    w,h = size
    if (not np.isfinite([w,h,start_ratio]).all() or min(w,h) <= 0
            or not .3 < start_ratio < 2.5):
        raise ValueError('相机尺寸或初始焦距无效')
    f = start_ratio*w
    k = np.array([[f,0.,w/2],[0.,f,h/2],[0.,0.,1.]])
    return _fit(views,k,None,w,omit,expanded)


def _fit(views, k, d, width, omit=(), expanded=False):
    joint = width is not None
    views = np.asarray(views, float)
    k = np.asarray(k, float)
    if (views.ndim != 3 or views.shape[1:] != (len(IDS),2)
            or not 8 <= len(views) <= 64 or not np.isfinite(views).all()):
        raise ValueError('需要 8 至 64 组完整的单人观测')
    x = template()
    fields = basis(x,expanded)
    dim = fields.shape[2]
    keep = ~np.isin(IDS,omit)
    if np.count_nonzero(keep) < 8 or not set(omit).issubset(IDS):
        raise ValueError('无效的去点方案')
    x,fields,views = x[keep],fields[keep],views[:,keep]
    good, poses, directions = [], [], []
    for pixels in views:
        try:
            p = solve(x,pixels,k,d)
        except (ValueError, cv2.error, np.linalg.LinAlgError):
            continue
        good.append(pixels)
        directions.append(p.center/np.linalg.norm(p.center))
        poses.append(np.r_[cv2.Rodrigues(p.rotation)[0].ravel(), -p.rotation @ p.center])
    if len(good) < max(8, .75*len(views)):
        raise ValueError('可初始化视角不足')
    dx,dy = np.ptp(directions, axis=0)[:2]
    if dx < .4 or dy < .2:
        raise ValueError('视角跨度不足，请增加左右和上下视角')
    poses = np.array(poses)
    a = np.zeros(dim)
    prior = np.diag(1/np.array([.10,.18,.60,.045,.025,.35,.18,.07][:dim]))
    bounds = BOUNDS[:dim]
    if joint:
        prior = np.column_stack([prior,np.zeros(dim)])
        a = np.r_[a,np.log(k[0,0])]
    for _ in range(30):
        points = x + fields @ a[:dim]
        blocks = [_linearize(points, fields, p, y, k, d, joint) for p,y in zip(poses,good)]
        lhs, rhs, local = [prior], [-prior@a], []
        for j,h,r in blocks:
            # Eliminate each six-dimensional pose update by least squares.
            v,_,rank,_ = np.linalg.lstsq(j, np.column_stack([h,r]), rcond=None)
            if rank < 6:
                raise ValueError('位姿退化')
            lhs.append(h-j@v[:,:-1])
            rhs.append(r-j@v[:,-1])
            local.append(v)
        da = np.linalg.lstsq(np.vstack(lhs),np.concatenate(rhs),rcond=None)[0]
        step = 1.
        if joint:
            if np.linalg.matrix_rank(np.vstack(lhs[1:])) < dim+1:
                raise ValueError('焦距与形状不可分辨')
            step = .18/max(.18,abs(da[-1]))
        dp = (np.asarray(local) @ np.r_[-da,1.])*step
        da *= step
        a += da
        poses += dp
        if not np.isfinite(a).all() or np.any(abs(a[:dim]) > bounds):
            raise ValueError('形变超出研究范围')
        if joint:
            f = float(np.exp(a[-1]))
            if not .3*width < f < 2.5*width or np.any(poses[:,5] <= 0):
                raise ValueError('焦距或深度超出研究范围')
            k[0,0] = k[1,1] = f
        if max(abs(da).max(),abs(dp).max()) < 1e-5:
            if not joint:
                return ShapeFit(x+fields@a[:dim],a[:dim],len(good),len(views))
            # Diagnostics use data alone, not the shape prior. The final
            # linearization is within the convergence tolerance of the fit.
            data = np.vstack(lhs[1:])
            condition = np.linalg.cond(data / np.linalg.norm(data,axis=0))
            gain = np.linalg.norm(np.linalg.pinv(data)[-1])
            residual = np.median(np.linalg.norm(
                np.concatenate([b[2] for b in blocks]).reshape(-1,2),axis=1))
            full = template() if len(omit) else x
            shape = ShapeFit(full+basis(full,expanded)@a[:dim],a[:dim],len(good),len(views))
            return FocalFit(shape,f,float(condition),float(gain),float(residual))
    raise ValueError('形变未收敛')


@dataclass(frozen=True)
class Review:
    preferred: bool
    paired: int
    median_px: tuple
    reason: str


def review(candidate, validation, k, d=None):
    """Screen on separate views, without using any synthetic truth."""
    validation = np.asarray(validation, float)
    if (validation.ndim != 3 or validation.shape[1:] != (len(IDS),2)
            or not 6 <= len(validation) <= 64 or not np.isfinite(validation).all()):
        raise ValueError('需要 6 至 64 组独立验证观测')
    base = template()
    rows = []
    lost = False
    for pixels in validation:
        errors = []
        for x in (base, candidate.points):
            try:
                p = solve(x,pixels,k,d)
                uv = cv2.projectPoints(x,p.rotation,-p.rotation @ p.center,k,d)[0].reshape(-1,2)
            except (ValueError,cv2.error,np.linalg.LinAlgError):
                lost |= bool(errors)
                break
            # Score identical point IDs, including points rejected by either RANSAC.
            errors.append(float(np.median(np.linalg.norm(pixels-uv,axis=1))))
        if len(errors) == 2:
            rows.append(errors)
    n = len(rows)
    if lost or n < max(6, .8*len(validation)):
        return Review(False,n,(),'有效视角减少或配对不足')
    old,new = np.asarray(rows).T
    med = tuple(map(float,np.median(rows,axis=0)))
    if not (med[1] < .90*med[0] and med[0]-med[1] > .10
            and np.mean(new < old) >= .75):
        return Review(False,n,med,'验证收益不足，保留标准模板')
    return Review(True,n,med,'仅通过像素残差筛选，仍需外部真值')
