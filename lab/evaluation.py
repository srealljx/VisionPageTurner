"""Manual-label independent evaluation. Samples here are NEVER training data."""
from collections import Counter
from datetime import datetime
import csv
import json
import gzip
import hashlib
import math
import os
from pathlib import Path
from uuid import uuid4


class EvaluationMetrics:
    def __init__(self, settle=1., max_gap=.3):
        self.settle = settle
        self.max_gap = max_gap
        self.requested = None
        self.ready_at = float('inf')
        self.last = None
        self.target = None
        self.trials = []
        self.confusion = Counter()
        self.reading_seconds = 0.
        self.false_triggers = 0
        self.duplicates = 0
        self.unscored_triggers = 0
        self.target_frames = self.reading_frames = 0
        self.last_time = None

    def _end_target(self, now):
        if self.target is not None:
            self.trials.append({**self.target, 'end': now})
            self.target = None

    def annotate(self, label, now):
        if label not in ('READING', 'TARGET', None):
            raise ValueError('Unsupported ground truth')
        if label == self.requested:
            return  # Key repeats must not create new trials/reset settle time.
        self._end_target(now)
        self.requested = label
        self.ready_at = now + self.settle
        self.last = None

    def truth(self, now):
        return self.requested if now >= self.ready_at else None

    def observe(self, now, prediction, fired):
        if self.last_time is not None and now < self.last_time:
            raise ValueError('Evaluation time must be monotonic')
        self.last_time = now
        truth = self.truth(now)
        if truth == 'TARGET' and self.target is None:
            self.target = {'start': now, 'first_trigger': None}
        if self.last is not None:
            previous_time, previous_truth = self.last
            dt = now - previous_time
            # Do not count unobserved stalls as reading exposure time.
            if previous_truth == truth == 'READING' and dt <= self.max_gap:
                self.reading_seconds += dt
        self.last = now, truth
        if truth:
            self.confusion[(truth, prediction)] += 1
            if truth == 'TARGET':
                self.target_frames += 1
            else:
                self.reading_frames += 1
        if fired:
            if truth == 'READING':
                self.false_triggers += 1
            elif truth == 'TARGET':
                if self.target['first_trigger'] is None:
                    self.target['first_trigger'] = now
                else:
                    self.duplicates += 1
            else:
                self.unscored_triggers += 1
        return truth

    def summary(self, now):
        trials = list(self.trials)
        if self.target is not None:
            trials.append({**self.target, 'end': now})
        latencies = [t['first_trigger']-t['start'] for t in trials if t['first_trigger'] is not None]
        total = sum(self.confusion.values())
        correct = sum(self.confusion[(label, label)] for label in ('READING', 'TARGET'))
        unknown = sum(self.confusion[(label, 'UNKNOWN')] for label in ('READING', 'TARGET'))
        return {
            'target_trials': len(trials), 'hit_trials': len(latencies),
            'missed_trials': len(trials)-len(latencies),
            'hit_rate': len(latencies)/len(trials) if trials else None,
            'false_triggers': self.false_triggers, 'duplicate_target_triggers': self.duplicates,
            'unscored_triggers': self.unscored_triggers,
            'reading_seconds': self.reading_seconds,
            'false_triggers_per_minute': self.false_triggers*60/self.reading_seconds
                if self.reading_seconds > 0 else None,
            'mean_latency_seconds': sum(latencies)/len(latencies) if latencies else None,
            'latencies_seconds': latencies,
            'labeled_frames': total, 'unknown_frames': unknown,
            'frame_accuracy_including_unknown': correct/total if total else None,
            'confusion': {f'{a}->{b}': n for (a, b), n in self.confusion.items()},
            'trials': trials,
        }


class EvaluationSession:
    def __init__(self, directory, metadata, *, replay=False):
        self.id = uuid4().hex
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S_%f')
        self.summary_path = directory / f'evaluation_{stamp}.json'
        self.frame_path = directory / f'evaluation_{stamp}.csv'
        self.metrics = EvaluationMetrics()
        self.metadata = metadata
        self.file = self.frame_path.open('w', newline='', encoding='utf-8')
        self.writer = csv.writer(self.file)
        self.writer.writerow(['elapsed', 'manual_label', 'predicted_label', 'reason', 'trigger'])
        self.closed = False
        self.error = None
        self.trace = None
        self.trace_path = self.summary_path.with_suffix('.replay.jsonl.gz')
        self.trace_frames = 0
        if replay:
            self.trace = gzip.open(self.trace_path, 'wt', encoding='utf-8', newline='\n')
            self._record(dict(type='header', format='srtp_replay', schema_version=1,
                id=self.id, metadata=metadata, settle=self.metrics.settle, max_gap=self.metrics.max_gap))

    def _record(self, value):
        if self.trace:
            try:self.trace.write(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))+'\n')
            except (OSError,ValueError) as error:
                self.error=str(error);raise

    def annotate(self, label, now):
        if label != self.metrics.requested:
            self.metrics.annotate(label, now)
            self._record(dict(type='annotation', elapsed=now, label=label))

    def observe(self, now, prediction, reason, fired, *, full=None, quality=None, gate_time=None, state=None):
        truth = self.metrics.observe(now, prediction, fired)
        try:self.writer.writerow([now, truth or '', prediction, reason, fired])
        except OSError as error:
            self.error=str(error);raise
        if self.trace:
            features=None if full is None else [float(v) if math.isfinite(float(v)) else None for v in full]
            self._record(dict(type='frame', elapsed=now, gate_time=now if gate_time is None else gate_time,
                prediction=prediction, reason=reason, quality=quality, truth=truth, trigger=bool(fired),
                features=features, state=state))
            self.trace_frames += 1
            if self.trace_frames % 64 == 0:
                self.trace.flush();self.file.flush()
        return truth

    def close(self, now):
        if self.closed:
            if self.error:raise OSError(self.error)
            return self.summary_path
        try:
            if self.error:raise OSError('评估记录写入失败：'+self.error)
            return self._finish(now)
        except Exception as error:
            self.error=str(error);raise
        finally:
            self.closed=True
            for handle in (self.file,self.trace):
                if handle is not None:
                    try:handle.close()
                    except OSError:pass
            self.trace=None

    def _finish(self,now):
        self.file.close()
        report = {'metadata': self.metadata, 'metrics': self.metrics.summary(now),
                  'notes': ['Manual intent labels, not objective eye-tracker ground truth.',
                            '1s after label changes is unscored transition time.',
                            'Latency starts at first scored frame, not physical eye movement.',
                            'Short/incomplete manual target intervals can count as misses.',
                            'No evaluation samples are added to training.',
                            'Unknown frames count as incorrect in frame accuracy.']}
        if self.trace:
            self._record(dict(type='end', elapsed=now, frames=self.trace_frames, metadata=self.metadata))
            self.trace.close();self.trace=None
            report['replay'] = dict(format='srtp_replay', schema_version=1, id=self.id,
                file=self.trace_path.name, sha256=hashlib.sha256(self.trace_path.read_bytes()).hexdigest(),
                csv_file=self.frame_path.name, csv_sha256=hashlib.sha256(self.frame_path.read_bytes()).hexdigest())
        temporary=self.summary_path.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        os.replace(temporary,self.summary_path)
        return self.summary_path
