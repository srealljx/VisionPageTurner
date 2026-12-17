"""Matched-input experiment for the temporal gate. No camera or external data."""
from .core import TriggerGate
from .evaluation import EvaluationMetrics


def recording():
    # Eight samples per second, 32 seconds. Each pair is (manual truth, classifier output).
    samples = [('READING', 'READING')] * 256
    # A glance during reading, then three intended turns with different hold lengths.
    for start, length, intended in [(16, 3, False), (64, 5, True),
                                    (128, 9, True), (192, 9, True)]:
        for i in range(start, start + length):
            samples[i] = ('TARGET' if intended else 'READING', 'TARGET')
    samples[195] = ('TARGET', 'UNKNOWN')
    return samples


def replay(samples, dwell):
    gate = TriggerGate(dwell=dwell)
    metrics = EvaluationMetrics(settle=0)
    events = []
    for i, (truth, predicted) in enumerate(samples):
        now = i / 8
        metrics.annotate(truth, now)
        fired = gate.update(predicted, now)
        metrics.observe(now, predicted, fired)
        if fired:
            events.append(dict(time=now, correct=truth == 'TARGET'))
    summary = metrics.summary(len(samples) / 8)
    return dict(dwell=dwell, events=events, **summary)


def compare():
    samples = recording()
    return dict(fps=8, samples=samples,
                runs=[replay(samples, dwell) for dwell in (.25, .5, .75)])
