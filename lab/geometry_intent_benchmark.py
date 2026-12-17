"""Synthetic A3 experiment. No accounts, camera, live model or serial connection."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
from pathlib import Path

import cv2
import numpy as np

from evaluation import EvaluationMetrics
from feature_models import FeatureModel, expanded_features, select_live
from geometry_benchmark import camera
from geometry_calibration import load_profile, parameters
from geometry_extended_benchmark import smooth_face
from geometry_frames import Frame, fit_frame
from geometry_intent import Comparison, Direction
from geometry_motion_benchmark import MOUNTS, SIZE
from geometry_regions import solve_guarded
from head_geometry import IDS, MP_TO_CV, mesh
from perception import Calibration

RATE = 10
START, END, LENGTH = 12, 28, 36
DIRECTION = Direction(0., 12.)
CASES = ('neutral', 'scan', 'keyboard', 'lean', 'brief', 'head_only', 'camera',
         'combined', 'eyes_only', 'opposite')
TARGETS = ('combined', 'eyes_only', 'opposite')


def movement(case, i):
    """Independent motion script. No labels, learned parameters or gate state."""
    j = i-START
    if not 0 <= j < END-START:
        return 0., 0., 0., 0.
    ramp = min(1., (j+1)/3)
    if case == 'scan':
        return 0., 5*np.sin(j*.45), 0., .04*np.sin(j*.9)
    if case == 'keyboard':
        return 16*ramp, 0., 0., 0.
    if case == 'lean':
        return 0., 0., 7*ramp, 0.
    if case == 'brief':
        return (0., 12., 0., .12) if j < 3 else (0., 0., 0., 0.)
    if case in ('head_only','camera','combined','opposite'):
        sign = -1 if case == 'opposite' else 1
        return 0., sign*12*ramp, 0., sign*.12*ramp if case in ('combined','opposite') else 0.
    if case == 'eyes_only':
        return 0., 0., 0., .12*ramp
    if case == 'neutral':
        return 0., 0., 0., 0.
    raise ValueError(case)


def pixels(face, k, d, mount, motion, rng, *, camera_motion=False, mounts=MOUNTS):
    pitch, yaw, lean, iris = motion
    base = MP_TO_CV @ cv2.Rodrigues(np.deg2rad(mounts[mount]))[0]
    q = cv2.Rodrigues(np.deg2rad([pitch,yaw,0.]))[0]
    # Orbit about the head origin with fixed image center, or rotate the head.
    camera_r, head_r = (base @ q, np.eye(3)) if camera_motion else (base, q)
    t = np.array([0.,0.,60.]) + base @ [0.,0.,lean]
    xy = cv2.projectPoints(face,camera_r @ head_r,t,k,d)[0].reshape(-1,2)
    xy += rng.normal(0,.32,xy.shape)
    # Eye-local image offsets only. No iris geometry or ground-truth pose is
    # supplied to the classifier. Scheme A reads the two center indices only.
    centers = []
    for a,b in ((33,133),(362,263)):
        center = (xy[a]+xy[b])/2 + iris*(xy[b]-xy[a]) + rng.normal(0,.24,2)
        centers.extend([center]*5)
    return np.vstack((xy,centers))


def features(xy):
    points = np.column_stack((xy/SIZE, np.zeros(478)))
    return expanded_features(points,*SIZE,None,.12)


def train(face, k, d, mount, seed):
    """Simulate a separate supervised session. No trial observations are reused."""
    rng = np.random.default_rng([seed, 1])
    clf = Calibration()
    for label,yaw,eye in [('READING',0.,0.),('TARGET',12.,.12)]:
        for _ in range(60):
            motion = rng.normal([0.,yaw,0.,eye],[1.4,1.8,.35,.018])
            x = select_live(features(pixels(face,k,d,mount,motion,rng)), 'A')
            if x is not None:
                clf.samples[label].append(x)
    try:
        clf.fit()
    except ValueError:
        # Keep the subject in the denominator. An unfitted classifier abstains.
        pass
    return FeatureModel('A',clf,{})


def assess(traces, labels):
    """Score after all predictions. No label or transition times enter Comparison."""
    if len(traces) != len(labels) or not traces:
        raise ValueError('Expected a truth label per frame')
    result = {}
    for method in traces[0]:
        metrics = EvaluationMetrics(settle=0.)
        events = []
        for i,(outputs,truth) in enumerate(zip(traces,labels)):
            out = outputs[method]
            metrics.annotate(truth,i/RATE)
            metrics.observe(i/RATE,out.label,out.fired)
            if out.fired:
                events.append(i)
        row = metrics.summary(len(labels)/RATE)
        result[method] = {key:row[key] for key in
                          ('hit_trials','target_trials','false_triggers','duplicate_target_triggers',
                           'reading_seconds','unknown_frames','labeled_frames','latencies_seconds')}
        result[method]['events'] = events
        result[method]['trace'] = ''.join(tr[method].label[0] for tr in traces)
    return result


def trial(seed, k, d, cases=CASES, mounts=tuple(MOUNTS)):
    xyz = mesh()
    face = xyz.copy()
    face[list(IDS)] = smooth_face(seed)
    model = train(face,k,d,'front',seed)
    results = {}
    for mount in mounts:
        local = model if mount == 'front' else train(face,k,d,mount,seed)
        def frame(t,xy):
            return fit_frame(Frame(t,observed=xy[:468]),xyz,SIZE,100,(k,d),solver=solve_guarded)
        rng = np.random.default_rng([seed, 2])
        prefix = [frame(i/RATE,pixels(face,k,d,mount,(0.,0.,0.,0.),rng))
                  for i in range(5*RATE+1)]
        record = results[mount] = dict(trained=model.classifier.model is not None,
                                      refit=local.classifier.model is not None, cases={})
        for case in cases:
            comparison = Comparison(xyz,SIZE,model,DIRECTION,local_model=local)
            for f in prefix:
                comparison.initialize(f,SIZE)
            record['initialized'] = comparison.shadow.reference.anchor is not None
            traces = []
            # Same per-frame noise across cases, including indistinguishable pairs.
            rng = np.random.default_rng([seed, 3])
            for i in range(LENGTH):
                xy = pixels(face,k,d,mount,movement(case,i),rng,camera_motion=case=='camera')
                f = frame((5*RATE+1+i)/RATE,xy)
                traces.append(comparison.step(f,SIZE,features(xy)))
            labels = ['TARGET' if case in TARGETS and START<=i<END else 'READING'
                      for i in range(LENGTH)]
            record['cases'][case] = dict(scores=assess(traces,labels),
                                         invalid=comparison.shadow.invalid)
    return dict(seed=seed,mounts=results)


def pooled(rows):
    def total(key):
        return sum(r[key] for r in rows)
    delays = [t for r in rows for t in r['latencies_seconds']]
    seconds = total('reading_seconds')
    return dict(hits=total('hit_trials'),targets=total('target_trials'),
                missed=total('target_trials')-total('hit_trials'),
                false=total('false_triggers'),duplicates=total('duplicate_target_triggers'),
                reading_s=round(seconds,4),false_per_min=total('false_triggers')*60/seconds if seconds else None,
                unknown_fraction=total('unknown_frames')/total('labeled_frames'),
                median_delay_s=float(np.median(delays)) if delays else None)


def summarize(rows):
    result = {}
    for mount in rows[0]['mounts']:
        runs = [r['mounts'][mount] for r in rows]
        cases = runs[0]['cases']
        methods = next(iter(cases.values()))['scores']
        def group(selected):
            return {m:pooled([run['cases'][c]['scores'][m] for run in runs for c in selected])
                    for m in methods}
        result[mount] = dict(subjects=len(runs),initialized=sum(r['initialized'] for r in runs),
                             trained=sum(r['trained'] for r in runs),refitted=sum(r['refit'] for r in runs),
                             invalid_clips=sum(bool(r['cases'][c]['invalid']) for r in runs for c in cases),
                             all=group(cases),cases={c:group([c]) for c in cases})
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', help='Optional local camera 0 calibration, 640x480')
    parser.add_argument('--start',type=int,default=110010)
    parser.add_argument('--count',type=int,default=4)
    parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    if args.start < 0 or min(args.count,args.workers)<1 or args.out.exists():
        parser.error('Use nonnegative start, positive count/workers and a new output file')
    k,d = parameters(load_profile(args.profile,0),0,SIZE) if args.profile else (camera(*SIZE,1.),None)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(partial(trial,k=k,d=d),range(args.start,args.start+args.count)))
    report = dict(protocol='A3-synthetic-v1',rate=RATE,profile=bool(args.profile),
                  start=args.start,count=args.count,summary=summarize(rows),rows=rows)
    with args.out.open('x',encoding='utf8') as f:
        json.dump(report,f,ensure_ascii=False,indent=2,allow_nan=False)
