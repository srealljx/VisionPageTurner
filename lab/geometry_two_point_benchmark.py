"""B1 controlled action trials. No participant files or camera required."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
import json
from pathlib import Path

import numpy as np

from core import TriggerGate
from feature_models import FeatureModel, select_live
from geometry_benchmark import camera
from geometry_extended_benchmark import smooth_face
from geometry_frames import Frame, fit_frame
from geometry_intent import Output
from geometry_intent_benchmark import (START, END, LENGTH, RATE, assess, features,
                                       movement, pixels, pooled)
from geometry_motion_benchmark import SIZE, MOUNTS as ORIGINAL
from geometry_regions import solve_guarded
from geometry_shadow import Shadow
from geometry_two_point import LABELS, Model, extract, fit, validate_hold, usable
from head_geometry import IDS, mesh
from perception import Calibration

MODES = ('model','head','eyes','fixed','two_point')
STYLES = dict(combined=(12.,.12),eyes=(0.,.12),head=(12.,0.),reverse=(-10.,-.10))
SCENES = ('target','repeat','brief','scan','keyboard','lean','single_eye','partial','camera')
MOUNTS = dict(ORIGINAL,other_side=[0,-22,0],above=[18,0,0])


def observe(xyz,xy,t,k):
    frame = Frame(t,observed=xy[:468],iris=xy[[468,473]])
    return fit_frame(frame,xyz,SIZE,100,(k,None),solver=solve_guarded)


def masked(x,mode):
    if mode=='head':
        return x*[1,1,0,0]
    if mode=='eyes':
        return x*[0,0,1,1]
    return x


def calibrate(groups,mode):
    def values(i):
        return usable([(j/RATE,masked(x,mode)) for j,x in enumerate(groups[i]) if x is not None],
                      len(groups[i]))
    if mode=='fixed':
        a = np.median(values(0),axis=0)
        return Model(tuple(a),tuple(a+[0,12,0,.12]),(.75,.75))
    model = fit(values(0),values(1))
    for i,label in enumerate(LABELS):
        validate_hold(model,values(i+2),label)
    return model


def run(seed,style,mount):
    xyz = mesh()
    face = xyz.copy()
    face[list(IDS)] = smooth_face(seed)
    k = camera(*SIZE,1.)
    yaw,eye = STYLES[style]
    target = np.array([0.,yaw,0.,eye])
    def sample(motion,rng):
        return pixels(face,k,None,mount,motion,rng,mounts=MOUNTS)

    # Separate labeled session at the SAME mount, classifier never sees test frames.
    clf = Calibration()
    rng = np.random.default_rng([seed,10])
    for i,label in enumerate(LABELS):
        for _ in range(60):
            xy = sample(rng.normal(target*i,[1.4,1.8,.35,.018]),rng)
            row = select_live(features(xy),'A')
            if row is not None:
                clf.samples[label].append(row)
    try:
        clf.fit()
    except ValueError:
        pass
    baseline = FeatureModel('A',clf,{})
    shadow = Shadow(xyz,SIZE)
    rng = np.random.default_rng([seed,11])
    for i in range(51):
        shadow.observe(observe(xyz,sample(np.zeros(4),rng),i/RATE,k),SIZE)
    initialized = shadow.reference.anchor is not None
    reasons = {} if clf.model else {'model':clf.fit_reason}
    groups = []
    for j in range(4):
        group = []
        rng = np.random.default_rng([seed,12,j])
        for i in range(17):
            xy = sample(rng.normal(target*(j%2),[.14,.20,.06,.004]),rng)
            frame = observe(xyz,xy,(51+17*j+i)/RATE,k)
            x,_ = extract(frame,shadow.observe(frame,SIZE),SIZE)
            group.append(x)
        groups.append(group)
    models = {}
    for mode in MODES[1:]:
        try:
            if not initialized or shadow.invalid:
                raise ValueError(shadow.invalid or '初始化失败')
            models[mode] = calibrate(groups,mode)
        except ValueError as exc:
            reasons[mode] = str(exc)

    results = {}
    # Replay each independent clip from the same pre-task state.
    for scene in SCENES:
        session = deepcopy(shadow)
        gates = {name:TriggerGate() for name in MODES}
        traces = []
        rng = np.random.default_rng([seed,13])
        variation = np.random.default_rng([seed,14])
        gain = variation.uniform(.8,1.2)
        for i in range(LENGTH):
            active = START<=i<END
            j = i-START
            amount = min(1.,(j+1)/3) if active else 0.
            motion = movement('neutral',i)
            if scene=='target' or (scene=='brief' and 0<=j<3):
                motion = target*amount
            elif scene=='repeat':
                motion = variation.normal(target*amount*gain,[.6,.65,.3,.009])
            elif scene in ('scan','keyboard','lean','camera'):
                motion = movement(scene,i)
            elif scene=='partial':
                motion = target*amount*.45
            xy = pixels(face,k,None,mount,motion,rng,camera_motion=scene=='camera',mounts=MOUNTS)
            if scene=='single_eye' and active:
                xy[468] += .22*(xy[133]-xy[33])
            frame = observe(xyz,xy,(119+i)/RATE,k)
            x,_ = extract(frame,session.observe(frame,SIZE),SIZE)
            labels = dict.fromkeys(MODES,'UNKNOWN')
            labels['model'] = baseline.diagnose(features(xy))[0]
            if x is not None:
                for mode,model in models.items():
                    labels[mode] = model.classify(masked(x,mode)).label
            traces.append({key:Output(v,gates[key].update(v,frame.time)) for key,v in labels.items()})
        truth = ['TARGET' if scene in ('target','repeat') and START<=i<END else 'READING'
                 for i in range(LENGTH)]
        results[scene] = assess(traces,truth)
    return dict(seed=seed,style=style,mount=mount,initialized=initialized,failures=reasons,scenes=results)


def summarize(rows):
    result = {}
    for mode in MODES:
        def stats(selected):
            scores = [r['scenes'][s][mode] for r in selected for s in SCENES if s!='camera']
            return dict(pooled(scores),ready=sum(mode not in r['failures'] for r in selected),
                        camera_events=sum(r['scenes']['camera'][mode]['false_triggers'] for r in selected))
        result[mode] = dict(all=stats(rows),
                            failures=dict(Counter(r['failures'][mode] for r in rows if mode in r['failures'])),
                            styles={s:stats([r for r in rows if r['style']==s]) for s in STYLES},
                            mounts={m:stats([r for r in rows if r['mount']==m]) for m in MOUNTS})
    return result


def subject(seed):
    return [run(seed,s,m) for s in STYLES for m in MOUNTS]


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start',type=int,default=140010)
    parser.add_argument('--count',type=int,default=1)
    parser.add_argument('--workers',type=int,default=2)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    if args.start<0 or min(args.count,args.workers)<1 or args.out.exists():
        parser.error('Expected new file, positive count/workers and non-negative start')
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = [r for batch in pool.map(subject,range(args.start,args.start+args.count)) for r in batch]
    with args.out.open('x',encoding='utf8') as fp:
        json.dump(dict(protocol='B1-synthetic-v1',summary=summarize(rows),rows=rows),
                  fp,ensure_ascii=False,allow_nan=False,indent=2)
