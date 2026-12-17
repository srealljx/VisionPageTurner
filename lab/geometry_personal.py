"""M4.4 guided local observations, independent of camera ownership and UI."""
from dataclasses import asdict

import numpy as np

from geometry_confidence import assess, FAILURES
from geometry_profile import configuration, export_candidates, validate
from geometry_selection import select
from geometry_shape import estimate, estimate_focal, review
from head_geometry import IDS

# Two horizontal sweeps and a lower arc, then a separate verification pass.
TARGETS = np.array([(0,0),(-10,0),(-20,0),(-20,-11),(-10,-11),(0,-11),
                    (10,-11),(20,-11),(20,0),(10,0),(20,11),(10,11),
                    (0,11),(-10,11),(-20,11),(-24,5),
                    (-15,-6),(0,-7),(15,-6),(15,6),(0,7),(-15,6),(-6,0),(6,0)],float)
TRAIN = 16
RADIUS = 4.


def direction(center):
    x,y,z = center
    # Screen mirror: a turn toward the user's right should move the point right.
    return np.degrees([np.arctan2(x,z),np.arctan2(y,np.hypot(x,z))])


class Sweep:
    def __init__(self):
        self.views = []
        self.origin = None
        self.cursor = None
        self.stable = []
        self.last = self.last_face = None

    @property
    def complete(self):
        return len(self.views) == len(TARGETS)

    @property
    def target(self):
        return None if self.complete else TARGETS[len(self.views)]

    def interrupt(self):
        self.cursor = None
        self.stable.clear()

    def feed(self,frame,size):
        if self.complete:
            return '采集完成'
        if self.last is not None and not 0 < frame.time-self.last <= .5:
            self.interrupt()
        self.last = frame.time
        if frame.reason == '多人入镜':
            self.__init__()
            return '多人入镜，已清空本轮，请单人重新开始'
        if self.last_face is not None and frame.time-self.last_face > 3:
            self.__init__()
            return '失跟超过 3 秒，已清空本轮，请重新正视'
        if frame.fit is None or frame.observed is None:
            self.interrupt()
            return frame.reason or '未找到有效人脸'
        pixels = frame.observed[list(IDS)]
        if (not np.isfinite(pixels).all() or (pixels<0).any() or (pixels>=size).any()
                or frame.fit.inliers<12 or frame.fit.rms>3.):
            self.interrupt()
            return '请保持面部完整入镜，避免反光或遮挡'
        self.last_face = frame.time
        angles = direction(frame.fit.center)
        if self.origin is None:
            self.cursor = np.zeros(2)
        else:
            self.cursor = angles-self.origin
        if np.linalg.norm(self.cursor-self.target) > RADIUS:
            self.stable.clear()
            return '缓慢转头，让青点进入金色圆圈'
        if self.stable and np.linalg.norm(self.stable[0][1]-angles)>2.:
            self.stable.clear()
        self.stable.append((frame.time,angles,pixels.copy()))
        if len(self.stable)<3 or frame.time-self.stable[0][0]<.25:
            return '请稍停，保持头部稳定'
        if self.origin is None:
            self.origin = np.median([s[1] for s in self.stable],axis=0)
        self.views.append(np.median([s[2] for s in self.stable],axis=0))
        self.stable.clear()
        return '采集完成' if self.complete else '已记录，请转向下一处'


def analyze(views,size,index,profile,focal_percent):
    return analyze_study(views,size,index,profile,focal_percent)[:2]


def analyze_study(views,size,index,profile,focal_percent,previous=None):
    if len(views)!=len(TARGETS):
        raise ValueError('需要完整的 16 个拟合与 8 个验证视角')
    train,hold = views[:TRAIN],views[TRAIN:]
    check = assess(train,size)
    choice = select(size,index,profile,focal_percent,check)
    report = dict(schema='srtp.geometry.research.v1',size=list(size),source=choice.source,
                  fx=float(choice.k[0,0]),fy=float(choice.k[1,1]),guidance=choice.guidance,
                  train_count=TRAIN, validation_count=len(hold),
                  blind_three=asdict(check),passed_three=check.passed)
    if profile is not None:
        report['configuration'] = configuration(profile,index,size)
    if previous is not None:
        saved = validate(previous,profile,index,size)
        report['recheck'] = {key:asdict(review(fit,hold,choice.k,choice.d))
                             for key,fit in saved.items()}
    points, fits = {}, {}
    for key,expanded in [('three',False),('eight',True)]:
        try:
            fit = estimate(train,choice.k,choice.d,expanded=expanded)
            verdict = review(fit,hold,choice.k,choice.d)
            report[key] = dict(usable=fit.usable,**asdict(verdict))
            points[key] = fit.points
            fits[key] = fit
        except FAILURES as exc:
            report[key] = dict(error=str(exc))
    try:
        report['blind_eight_px'] = estimate_focal(train,size,expanded=True).focal
    except FAILURES as exc:
        report['blind_eight_error'] = str(exc)
    return report,points,export_candidates(fits,report)
