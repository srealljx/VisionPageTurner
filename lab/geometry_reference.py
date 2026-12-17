"""Causal, session-only head reference for the independent research viewer."""
from dataclasses import dataclass

import cv2
import numpy as np

from geometry_shape import relative_change
from head_geometry import IDS, angle_deg

EYES = ((33,133,159,145),(362,263,386,374))
VISIBLE = list(IDS) + [159,145,386,374]


def continuous_time(previous, current):
    return np.isfinite(current) and (previous is None or 0 < current-previous <= .5)


@dataclass(frozen=True)
class Reference:
    rotation: np.ndarray
    center: np.ndarray
    seconds: float
    retained: int
    total: int
    angle_p90: float
    position_p90: float
    nose: np.ndarray


def nose_offset(xy):
    """2D proxy in eye-width units, positive down and right respectively."""
    left,right,nose = xy[[33,263,1]]
    axis = right-left
    delta = nose-(left+right)/2
    return np.array([[-axis[1],axis[0]],axis]) @ delta / (axis @ axis)


def motion(pose,anchor):
    """Rotation and displacement of the current head in the initial head axes."""
    q = anchor.rotation.T @ pose.rotation
    return np.rad2deg(cv2.Rodrigues(q)[0].ravel()), anchor.center-q@pose.center


def paired_features(frame,anchor,xyz):
    angles,shift = motion(frame.fit,anchor)
    ratio = np.linalg.norm(xyz[263]-xyz[33])/xyz[1,2]
    light = np.rad2deg((nose_offset(frame.observed)-anchor.nose)*ratio)
    return angles,shift,light


def relative(pose, anchor):
    displacement, distance = relative_change(pose.center,anchor.center)
    return displacement, distance, angle_deg(anchor.rotation,pose.rotation)


def quality(frame,size):
    if frame.fit is None or frame.observed is None or frame.reason:
        return frame.reason or '未获得有效位姿'
    p = frame.fit
    if (p.inliers < 12 or not 0 <= p.rms <= 3 or not np.isfinite(p.center).all()
            or p.center[2] <= 0 or not np.isfinite(p.rotation).all()
            or not np.allclose(p.rotation.T @ p.rotation,np.eye(3),atol=1e-5)
            or np.linalg.det(p.rotation) < 0):
        return '位姿质量不足'
    xy = frame.observed
    if xy.shape != (468,2):
        return '关键点不完整'
    pts = xy[VISIBLE]
    if not np.isfinite(pts).all() or (pts < 0).any() or (pts >= size).any():
        return '请保持面部完整入镜'
    if np.linalg.norm(xy[263]-xy[33]) < 24:
        return '眼角间距过小'
    for a,b,upper,lower in EYES:
        axis = xy[b]-xy[a]
        width = np.linalg.norm(axis)
        if width < 12:
            return '眼部过小'
        if abs((xy[lower]-xy[upper]) @ [-axis[1],axis[0]]) < .12*width**2:
            return '等待双眼睁开'
    return ''


def rotation_mean(rotations):
    u,_,vt = np.linalg.svd(np.mean(rotations,axis=0))
    return u @ np.diag([1,1,np.sign(np.linalg.det(u@vt))]) @ vt


def _consistent(errors, floor, ceiling):
    median = np.median(errors)
    mad = np.median(np.abs(errors-median))
    return errors <= min(ceiling, max(floor, median + 3*1.4826*mad))


def _trend(times,values,limit):
    # Direction is estimated from this window, then project scatter along it.
    x = times-times.mean()
    y = values-values.mean(axis=0)
    slope = (x @ y)/(x @ x)
    speed = np.linalg.norm(slope)
    if speed*np.ptp(times) < limit:
        return False
    projection = y @ (slope/speed)
    return speed**2 * (x @ x) >= .45*(projection @ projection)


def aggregate(samples,total):
    times,centers,rotations,noses = map(np.asarray,zip(*samples))
    if len(times) < 24 or times[-1]-times[0] < 3 or len(times) < .8*total:
        return None, '有效时间或帧数不足'
    center = np.median(centers,axis=0)
    initial = rotation_mean(rotations)
    angles = np.array([angle_deg(initial,r) for r in rotations])
    positions = np.linalg.norm(centers-center,axis=1)/np.linalg.norm(center)
    keep = _consistent(angles,1.,3.) & _consistent(positions,.02,.055)
    kept = times[keep]
    if (len(kept) < max(24,.8*total) or kept[-1]-kept[0] < 3
            or np.diff(kept).max() > .5 or not keep[times >= times[-1]-.35].all()):
        return None, '姿态变化或中断过大'
    r0 = rotation_mean(rotations[keep])
    c0 = np.median(centers[keep],axis=0)
    # A slow sweep can have a small overall dispersion but systematic motion.
    start = keep & (times <= kept[0]+.7)
    end = keep & (times >= kept[-1]-.7)
    if min(start.sum(),end.sum()) < 3:
        return None, '首尾有效帧数不足'
    shift = np.median(centers[end],axis=0)-np.median(centers[start],axis=0)
    if (angle_deg(rotation_mean(rotations[start]),rotation_mean(rotations[end])) > 1.25
            or np.linalg.norm(shift) > .025*np.linalg.norm(c0)):
        return None, '检测到持续转头或身体移动'
    # Near the mean rotation the axial vector of the skew part is axis*sin(theta).
    rel = rotations[keep] @ r0.T
    skew = (rel-rel.transpose(0,2,1))/2
    vectors = skew[:,[2,0,1],[1,2,0]]
    if (_trend(kept,vectors,np.deg2rad(.9))
            or _trend(kept,centers[keep]/np.linalg.norm(c0),.018)):
        return None, '姿态存在连续漂移'
    a90 = float(np.percentile([angle_deg(r0,r) for r in rotations[keep]],90))
    p90 = float(np.percentile(np.linalg.norm(centers[keep]-c0,axis=1)/np.linalg.norm(c0),90))
    if a90 > 2 or p90 > .04:
        return None, '头部尚未稳定'
    r0.setflags(write=False)
    c0.setflags(write=False)
    nose = np.median(noses[keep],axis=0)
    nose.setflags(write=False)
    return Reference(r0,c0,float(kept[-1]-kept[0]),len(kept),total,a90,p90,nose), ''


class Initializer:
    """One explicit attempt. A failure requires a new request, never silent re-basing."""
    def __init__(self,size):
        self.size = tuple(size)
        self.first = self.last = self.sampled = None
        self.samples = []
        self.total = 0
        self.anchor = None
        self.failure = ''
        self.message = '请保持自然姿态，等待 3–5 秒'

    def fail(self,reason):
        self.anchor = None
        self.failure = reason
        self.message = reason+'，请重试'
        self.samples.clear()

    def feed(self,frame):
        if self.failure or self.anchor is not None:
            return
        t = frame.time
        if not continuous_time(self.last,t):
            return self.fail('帧时间异常或中断')
        if self.first is None:
            self.first = t
        self.last = t
        elapsed = t-self.first
        problem = quality(frame,self.size)
        if frame.fit is None or frame.reason or frame.observed is None:
            return self.fail(problem)
        if elapsed > 5:
            return self.fail('在 5 秒内未获得稳定参考')
        if self.sampled is not None and t-self.sampled < .049:
            return
        self.sampled = t
        self.total += 1
        if not problem:
            p = frame.fit
            self.samples.append((t,p.center.copy(),p.rotation.copy(),nose_offset(frame.observed)))
            if elapsed >= 3:
                self.anchor,problem = aggregate(self.samples,self.total)
                if self.anchor:
                    self.message = '参考已固定'
                    self.samples.clear()
                    return
        self.message = f'{elapsed:.1f} / 5 秒    有效 {len(self.samples)}/{self.total}    '+(problem or '自然睁眼，保持头部稳定')
        if elapsed >= 5:
            self.fail(problem or '未获得稳定参考')
