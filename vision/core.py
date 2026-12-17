"""Temporal trigger logic. No camera, serial port or third-party dependencies."""
from dataclasses import dataclass
from math import isfinite


@dataclass
class TriggerGate:
    dwell: float = 0.5
    release: float = 0.4
    cooldown: float = 2.5
    max_gap: float = 0.3
    armed: bool = False
    target_since: float | None = None
    reading_since: float | None = None
    last_fire: float = float('-inf')
    last_update: float | None = None
    unknown_grace: float = 0.
    pause_since: float | None = None
    paused_total: float = 0.

    def __post_init__(self):
        if any(type(v) not in (int,float) or not isfinite(v) or v <= 0
               for v in (self.dwell,self.release,self.cooldown,self.max_gap)):
            raise ValueError('Timing parameters must be finite and positive')
        if type(self.unknown_grace) not in (int,float) or not isfinite(self.unknown_grace) or not 0 <= self.unknown_grace <= self.max_gap:
            raise ValueError('UNKNOWN grace must be between zero and the frame gap limit')

    def reset(self):
        return TriggerGate(self.dwell, self.release, self.cooldown, self.max_gap,
                           unknown_grace=self.unknown_grace)

    def clear_target(self):
        self.target_since = self.pause_since = None
        self.paused_total = 0.

    def update(self, label: str, now: float, *, allow_unknown=False) -> bool:
        """Only consecutive confident target intervals count toward the dwell."""
        previous = self.last_update
        if previous is not None:
            if now < previous:
                raise ValueError('Time must be monotonic')
            if now - previous > self.max_gap:
                self.armed = False
                self.clear_target()
                self.reading_since = None
        self.last_update = now
        if label == 'READING':
            self.clear_target()
            if self.reading_since is None:
                self.reading_since = now
            if now - self.reading_since >= self.release:
                self.armed = True
        elif label == 'TARGET':
            self.reading_since = None
            if not self.armed or now - self.last_fire < self.cooldown:
                self.clear_target()
                return False
            if self.pause_since is not None:
                interruption = now - self.pause_since
                if self.paused_total + interruption > self.unknown_grace:
                    self.clear_target()
                else:
                    self.target_since += interruption
                    self.paused_total += interruption
                    self.pause_since = None
            if self.target_since is None:
                self.target_since = now
            if now - self.target_since >= self.dwell:
                self.last_fire = now
                self.armed = False
                self.clear_target()
                return True
        else:
            self.reading_since = None
            if label == 'UNKNOWN' and allow_unknown and self.unknown_grace > 0 and self.target_since is not None:
                if self.pause_since is None:
                    self.pause_since = previous if previous is not None else now
                if self.paused_total + now - self.pause_since <= self.unknown_grace:
                    return False
            self.clear_target()
        return False

    def snapshot(self, label, now, enabled=True):
        """Read-only UI status; does not advance trigger timers."""
        cooldown = max(0., self.cooldown - (now - self.last_fire))
        dwell_end = self.pause_since if self.pause_since is not None else now
        dwell = 0. if self.target_since is None else min(1., (dwell_end-self.target_since)/self.dwell)
        release = 0. if self.reading_since is None else min(1., (now-self.reading_since)/self.release)
        if not enabled:
            state = 'PAUSED'
        elif cooldown > 0:
            state = 'COOLDOWN'
        elif label == 'UNKNOWN':
            state = 'UNKNOWN_PAUSE' if self.pause_since is not None else 'INPUT_UNKNOWN'
        elif not self.armed:
            state = 'READING_CONFIRM' if label == 'READING' else 'NEED_READING'
        elif self.target_since is not None:
            state = 'TARGET_CONFIRM'
        else:
            state = 'READY'
        return dict(state=state, dwell_progress=max(0., dwell),
                    release_progress=max(0., release), cooldown_remaining=cooldown)
