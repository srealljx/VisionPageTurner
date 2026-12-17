"""Offline-only calibration experiment. Nothing here sends device commands."""
from dataclasses import dataclass

from core import TriggerGate
from geometry_reference import Initializer, continuous_time, paired_features, quality


@dataclass(frozen=True)
class Observation:
    time: float
    status: str
    angles: tuple = ()
    translation: tuple = ()
    light_xy: tuple = ()
    prediction: str = 'UNKNOWN'
    triggered: bool = False


class Shadow:
    """One fixed configuration and person. Start a new instance to recalibrate."""
    def __init__(self,xyz,size,decision=None,timing=None):
        self.xyz = xyz
        self.reference = Initializer(size)
        self.decision = decision
        self.gate = TriggerGate(**(timing or {}))
        self.last = None
        self.invalid = ''

    def observe(self,frame,size):
        t = frame.time
        init = self.reference
        if self.invalid:
            return Observation(t,self.invalid)
        if tuple(size) != init.size:
            self.invalid = '成像尺寸变化'
        elif not continuous_time(self.last,t):
            self.invalid = '帧时间异常或中断'
        elif not frame.fit or frame.observed is None or frame.reason:
            self.invalid = frame.reason or '失跟'
        if self.invalid:
            self.gate = self.gate.reset()
            init.fail(self.invalid)
            return Observation(t,self.invalid)
        self.last = t
        if init.anchor is None:
            init.feed(frame)
            self.invalid = init.failure
            return Observation(t,init.message)
        issue = quality(frame,size)
        if issue:
            self.gate.update('UNKNOWN',t)
            return Observation(t,issue)
        angles,shift,light = paired_features(frame,init.anchor,self.xyz)
        features = tuple(map(float,angles)),tuple(map(float,shift)),tuple(map(float,light))
        # The optional offline rule has no access to future frames, labels or gate state.
        prediction = self.decision(*features) if self.decision else 'UNKNOWN'
        if prediction not in ('READING','TARGET','UNKNOWN'):
            raise ValueError('未知的离线判定结果')
        fired = self.gate.update(prediction,t)
        return Observation(t,'OK',*features,prediction,fired)
