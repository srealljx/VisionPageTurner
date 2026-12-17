"""Offline M4.2.3 consistency diagnostics, independent of calibrated intrinsics."""
from dataclasses import dataclass
import cv2
import numpy as np

from geometry_shape import estimate_focal
from head_geometry import IDS

FAILURES = (ValueError,cv2.error,np.linalg.LinAlgError)


@dataclass(frozen=True)
class Assessment:
    focal: float | None
    metrics: dict
    reasons: tuple

    @property
    def passed(self):
        return self.focal is not None and not self.reasons


# Frozen before running seeds 2216..2235. Pixel thresholds for 640x480 only.
LIMITS = dict(condition=7.,log_gain=.08,residual=.90,split=.08,
              left=.08,right=.08,cheeks=.12,nose=.05)


def assess(views,size):
    if tuple(size) != (640,480):
        return Assessment(None,{},('当前筛选阈值仅适用于 640×480 研究组',))
    metrics = {}
    reasons = []
    try:
        views = np.asarray(views,float)
        fit = estimate_focal(views,size)
    except FAILURES as exc:
        return Assessment(None,metrics,('基础求解失败：'+str(exc),))
    metrics.update(condition=fit.condition,log_gain=fit.log_gain,residual=fit.residual_px)
    if len(views)<16:
        return Assessment(fit.focal,metrics,('至少需要 16 个视角用于交叉检查',))
    # Sort by projected nose offset along the eye baseline, a proxy for yaw.
    left,right,nose = (views[:,IDS.index(i)] for i in (33,263,1))
    eye = right-left
    denom = np.sum(eye*eye,axis=1)
    if np.any(denom<1):
        return Assessment(fit.focal,metrics,('外眼角基线退化',))
    yaw = np.sum((nose-(left+right)/2)*eye,axis=1)/denom
    order = np.argsort(yaw,kind='stable')
    # Keep a common central band so both sides can still initialize.
    trim = len(order)//4
    groups = [('left',views[order[:-trim]],()),('right',views[order[trim:]],()),
              ('cheeks',views,(127,356,50,280,205,425)),('nose',views,(1,))]
    for name,group,omit in groups:
        try:
            candidate = estimate_focal(group,size,omit=omit)
            metrics[name] = candidate.focal/fit.focal-1
        except FAILURES as exc:
            reasons.append(f'{name} 子集失败：{exc}')
    if 'left' in metrics and 'right' in metrics:
        metrics['split'] = abs(metrics['left']-metrics['right'])
    for key,limit in LIMITS.items():
        if key in metrics and (not np.isfinite(metrics[key]) or abs(metrics[key]) > limit):
            reasons.append(key)
    return Assessment(fit.focal,metrics,tuple(reasons))
