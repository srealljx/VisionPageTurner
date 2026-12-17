"""B1: two observable actions, session-local calibration, no device output."""
from dataclasses import dataclass
from math import isfinite

import numpy as np

from core import TriggerGate
from geometry_shadow import Shadow

LABELS = ('READING', 'TARGET')
SCALE = np.array([4., 4., .04, .04])
SETTLE, COLLECT = 2., 1.6


def extract(frame, sample, size):
    """Return pitch, yaw, mean iris down/right, or a reason for abstention."""
    if sample.status != 'OK':
        return None, sample.status
    if np.linalg.norm(sample.translation) > 4 or abs(sample.angles[2]) > 15:
        return None, '平移或侧倾过大'
    if (frame.iris is None or frame.iris.shape != (2,2) or not np.isfinite(frame.iris).all()
            or (frame.iris < 0).any() or (frame.iris >= size).any()):
        return None, '虹膜中心缺失或越界'
    offsets = []
    for (a,b), iris in zip(((33,133),(362,263)),frame.iris):
        start,end = frame.observed[[a,b]]
        axis = end-start
        if axis@axis < 144:
            return None, '眼部过小'
        offset = np.array([[-axis[1],axis[0]],axis]) @ (iris-(start+end)/2) / (axis@axis)
        offsets.append(offset)
    if np.max(np.abs(offsets)) > .48 or np.linalg.norm(offsets[0]-offsets[1]) > .12:
        return None, '虹膜偏移异常或双眼不一致'
    x = np.r_[sample.angles[:2],np.mean(offsets,axis=0)]
    if not np.isfinite(x).all() or np.max(abs(x[:2])) > 45:
        return None, '超出头姿范围'
    return x, ''


@dataclass(frozen=True)
class Decision:
    label: str = 'UNKNOWN'
    position: float | None = None
    residual: float | None = None
    reason: str = ''


@dataclass(frozen=True)
class Model:
    # Fixed scale, immutable centers in native units. Validation never changes them.
    reading: tuple
    target: tuple
    radii: tuple

    @property
    def distance(self):
        return float(np.linalg.norm((np.array(self.target)-self.reading)/SCALE))

    def check(self):
        for row in (self.reading,self.target):
            if (len(row)!=4 or not all(isfinite(v) for v in row)
                    or max(map(abs,row[:2]))>45 or max(map(abs,row[2:]))>.48):
                raise ValueError('中心超出允许范围')
        if len(self.radii)!=2 or not all(0 <= r <= 1.35 for r in self.radii):
            raise ValueError('采样波动过大，请保持稳定')
        if self.distance < 2 or max(self.radii) > .36*self.distance:
            raise ValueError('两点太近或波动重叠，请增大目标间距')

    def classify(self, values):
        if values is None or np.shape(values)!=(4,) or not np.isfinite(values).all():
            return Decision(reason='观测无效')
        axis = (np.asarray(self.target)-self.reading)/SCALE
        dx = (np.asarray(values)-self.reading)/SCALE
        s = float(dx@axis/(axis@axis))
        r = float(np.linalg.norm(dx-s*axis))
        i = int(s > .5)
        if abs(s-i) > .36:
            return Decision('UNKNOWN',s,r,'处于过渡区或超出两点')
        if r > min(1.6,max(.85,1.4*self.radii[i])):
            return Decision('UNKNOWN',s,r,'偏离校准方向')
        return Decision(LABELS[i],s,r)


def fit(reading, target):
    centers, radii = [], []
    for group in (reading,target):
        x = np.asarray(group,float)
        if x.ndim!=2 or x.shape[1]!=4 or len(x)<10 or not np.isfinite(x).all():
            raise ValueError('有效采样不足')
        c = np.median(x,axis=0)
        centers.append(tuple(map(float,c)))
        radii.append(float(np.percentile(np.linalg.norm((x-c)/SCALE,axis=1),90)))
    model = Model(*centers,tuple(radii))
    model.check()
    return model


def validate_hold(model, group, expected):
    if expected not in LABELS or len(group)<10:
        raise ValueError('复验帧不足')
    labels = [model.classify(x).label for x in group]
    if labels.count(expected) < .8*len(labels) or LABELS[1-LABELS.index(expected)] in labels:
        raise ValueError('重复注视与校准不一致，请重新校准')
    return labels.count(expected)/len(labels)


def usable(group,total):
    if (len(group)<max(10,.8*total) or group[-1][0]-group[0][0]<1.2
            or np.diff([p[0] for p in group]).max() > .35):
        raise ValueError('有效帧不足或中断，请保持睁眼和稳定入镜')
    return [x for _,x in group]


class Session:
    """Guided holds with independent return visits. All times are capture times."""
    def __init__(self,xyz,size,previous=None):
        self.shadow = Shadow(xyz,size)
        self.model = previous
        if previous is not None:
            previous.check()
        self.stage = 'reference'
        self.step = 2 if previous else 0
        self.start = self.sampled = None
        self.groups = [[],[],[],[]]
        self.total = 0
        self.validation = []
        self.failure = ''
        self.note = '请自然注视谱面中心'
        self.current = None
        self.decision = Decision()
        self.gate = TriggerGate()
        self.count = 0
        self.last_event = None

    def fail(self,reason):
        self.failure = self.note = reason
        self.stage = 'failed'
        self.gate = self.gate.reset()
        self.current = None
        self.decision = Decision(reason=reason)

    def feed(self,frame,size):
        if self.failure:
            return
        t = frame.time
        obs = self.shadow.observe(frame,size)
        if self.shadow.invalid:
            return self.fail(self.shadow.invalid)
        if self.stage == 'reference':
            self.note = self.shadow.reference.message
            if self.shadow.reference.anchor:
                self.start = t
                self.stage = 'hold'
                self.note = '已固定初始参考'
            return
        self.current, issue = extract(frame,obs,size)
        if self.stage == 'test':
            self.decision = (self.model.classify(self.current) if not issue
                             else Decision(reason=issue))
            self.note = self.decision.reason
            if self.gate.update(self.decision.label,t):
                self.count += 1
                self.last_event = t
            return
        elapsed = t-self.start
        self.note = issue
        if elapsed < SETTLE:
            return
        if self.sampled is not None and t-self.sampled < .049:
            return
        self.sampled = t
        self.total += 1
        group = self.groups[self.step]
        if self.current is not None:
            group.append((t,self.current))
        if elapsed < SETTLE+COLLECT:
            return
        try:
            values = usable(group,self.total)
            if self.step == 1:
                self.model = fit(*[[x for _,x in g] for g in self.groups[:2]])
            if self.step >= 2:
                self.validation.append(validate_hold(self.model,values,LABELS[self.step-2]))
        except ValueError as exc:
            return self.fail(str(exc))
        self.step += 1
        self.start,self.total,self.sampled = t,0,None
        self.note = ''
        if self.step == 4:
            self.stage = 'test'
            self.current = None
            self.note = '复验通过，请先回到读谱区'
