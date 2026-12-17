"""A3 causal, offline comparisons. Inputs carry no annotations or device handles."""
from dataclasses import dataclass
from math import hypot, isfinite

from core import TriggerGate
from geometry_shadow import Shadow


@dataclass(frozen=True)
class Direction:
    """Head X/Y components in degrees. Target direction must be given externally."""
    pitch: float
    yaw: float

    def __post_init__(self):
        if not 9 <= hypot(self.pitch, self.yaw) <= 19:
            raise ValueError('Expected a finite target 9–19 degrees from the reference')

    def classify(self, angles):
        if len(angles) < 2 or not all(map(isfinite, angles)):
            return 'UNKNOWN'
        x, y = angles[:2]
        if hypot(x, y) <= 6:
            return 'READING'
        radius = hypot(self.pitch, self.yaw)
        along = (x*self.pitch + y*self.yaw)/radius
        cross = (x*self.yaw - y*self.pitch)/radius
        if 9 <= along <= 19 and abs(cross) <= 6:
            return 'TARGET'
        return 'UNKNOWN'


def decisions(sample, model_label, direction):
    light = spatial = 'UNKNOWN'
    if sample.status == 'OK' and direction is not None:
        light = direction.classify(sample.light_xy)
        # Translation is in template units. It is a veto, not a range measurement.
        if len(sample.translation) == 3 and hypot(*sample.translation) <= 4:
            spatial = direction.classify(sample.angles)
    return dict(model=model_label, light=light, geometry=spatial,
                agreement=spatial if spatial == model_label else 'UNKNOWN')


@dataclass(frozen=True)
class Output:
    label: str
    fired: bool


class Comparison:
    """One mount, one subject, one immutable protocol. Never drives a device."""
    def __init__(self, xyz, size, model, direction, *, local_model=None):
        self.shadow = Shadow(xyz, size)
        self.model = model
        self.local_model = local_model
        self.direction = direction
        self.gates = {k: TriggerGate() for k in ('model', 'light', 'geometry', 'agreement')}
        if local_model is not None:
            self.gates['refit'] = TriggerGate()
        self.started = False
        self.last = None

    def _check(self, frame, size):
        if tuple(size) != self.shadow.reference.size:
            raise ValueError('Start a fresh comparison for a new image size')
        if not isfinite(frame.time) or (self.last is not None and frame.time <= self.last):
            raise ValueError('Expected strictly increasing finite timestamps')
        self.last = frame.time

    def initialize(self, frame, size):
        if self.started:
            raise RuntimeError('Start a fresh comparison to reinitialize')
        self._check(frame, size)
        self.shadow.observe(frame, size)

    def step(self, frame, size, full):
        self._check(frame, size)
        # A failed or late initialization must not acquire an anchor from the task.
        if not self.started and not self.shadow.reference.anchor and not self.shadow.invalid:
            self.shadow.invalid = '初始化窗口结束仍无参考'
            self.shadow.reference.fail(self.shadow.invalid)
        self.started = True
        sample = self.shadow.observe(frame, size)
        baseline = self.model.diagnose(full)[0]
        labels = decisions(sample, baseline, self.direction)
        if self.local_model is not None:
            labels['refit'] = self.local_model.diagnose(full)[0]
        return {name: Output(label, self.gates[name].update(label, frame.time))
                for name, label in labels.items()}
