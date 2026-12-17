"""M4.7 synthetic, paired perturbations. Neither images nor personal captures."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
from pathlib import Path

import cv2
import numpy as np

from geometry_adaptation_benchmark import SIZE, percentiles
from geometry_calibration import load_profile, parameters
from geometry_extended_benchmark import smooth_face
from geometry_frames import Frame, fit_frame
from geometry_joint_benchmark import FAILURES
from geometry_regions import REGIONS, solve_regional, solve_guarded
from geometry_shadow import Shadow
from head_geometry import IDS, MP_TO_CV, angle_deg, mesh, solve_robust

METHODS = dict(robust=solve_robust,regional=solve_regional,adaptive=solve_guarded)
CONDITIONS = ('normal','side','below','above','tilt','offset','near','far','scale',
              'dim','reflection','expression','forehead','focal','assumed','drop',
              'interruption','slow_turn','sparse','occlusion')
GROUPS = ('clean','mixed','smooth','both','partial','opposed','uneven')


def region_trial(seed,k,d):
    """Each region receives a new offset direction, magnitude and independent point noise."""
    rng = np.random.default_rng(seed)
    standard = mesh()[list(IDS)]
    shaped = smooth_face(seed)
    r = cv2.Rodrigues(np.deg2rad(rng.uniform([-15,-28,-6],[15,28,6])))[0]@MP_TO_CV
    t = rng.uniform([-4,-4,50],[4,4,78])
    noise = rng.normal(0,.32,(16,2))
    result = {}
    for key,ids in REGIONS.items():
        idx = [IDS.index(i) for i in ids]
        a = rng.uniform(-np.pi,np.pi)
        delta = rng.uniform(6,12)*np.array([np.cos(a),np.sin(a)])
        shifts = delta+rng.normal(0,.25,(len(idx),2))
        result[key] = {}
        for group in GROUPS:
            actual = shaped if group in ('smooth','both') else standard
            y = cv2.projectPoints(actual,r,t,k,d)[0].reshape(-1,2)+noise
            if group in ('mixed','both'):
                y[idx] += shifts
            if group=='partial':
                y[idx[:-1]] += shifts[:-1]
            if group=='opposed':
                y[idx] += shifts
                y[idx[0]] -= 2*shifts[0]
            if group=='uneven':
                y[idx] += shifts*np.linspace(.45,1.25,len(idx))[:,None]
            pair = {}
            for name,solver in METHODS.items():
                try:
                    pose = solver(standard,y,k,d)
                    if pose.inliers>=12 and pose.rms<=3:
                        pair[name] = angle_deg(r,pose.rotation)
                except FAILURES:
                    pass
            result[key][group] = pair
    return result


def score(pairs):
    shared = [row for row in pairs if METHODS.keys()<=row.keys()]
    result = dict(total=len(pairs),paired=len(shared))
    for key in METHODS:
        scores = [row[key] for row in pairs if key in row]
        result[key] = dict(accepted=len(scores),all_deg=percentiles(scores),
                           above5=sum(v>5 for v in scores),
                           paired_deg=percentiles([row[key] for row in shared]))
    return result


def region_summary(rows):
    result = {}
    for group in GROUPS:
        regions = ('contour',) if group in ('clean','smooth') else REGIONS
        result[group] = {region:score([row[region][group] for row in rows]) for region in regions}
        result[group]['pooled'] = score([row[k][group] for row in rows for k in regions])
    return result


def sequence(seed,case,xyz,k,d):
    """Same subject and standardized noise across cases. Move only after the initial window."""
    actual = xyz.copy()
    actual[list(IDS)] = smooth_face(seed)
    if case=='scale':
        actual *= 1.15
    rng = np.random.default_rng(seed)
    angles = dict(side=(0,32,0),below=(-25,0,0),above=(25,0,0),tilt=(0,0,25))
    base = MP_TO_CV@cv2.Rodrigues(np.deg2rad(angles.get(case,(0,0,0))))[0]
    z = dict(near=38,far=94).get(case,60)
    t = np.array([12.,4.,z] if case=='offset' else [0.,0.,z])
    for i in range(80):
        noise = rng.normal(0,1.2 if case=='dim' else .32,(468,2))
        # Drop frames only during initialization. All four motion probes must be present.
        if i<76 and ((case=='drop' and i%4==2) or (case=='interruption' and 15<=i<26)
                     or (case=='sparse' and i%4)):
            continue
        stamp = i/15
        truth = ([(0.,-12.,0.),(0.,12.,0.),(-10.,0.,0.),(10.,0.,0.)][i-76]
                 if i>=76 else (0.,stamp if case=='slow_turn' else 0.,0.))
        r = base@cv2.Rodrigues(np.deg2rad(truth))[0]
        xy = cv2.projectPoints(actual,r,t,k,d)[0].reshape(-1,2)+noise
        if case=='occlusion' and i==20:
            xy[33,0] = -5
        if case=='reflection' and (12<=i<18 or i>=76):
            xy[[33,133]] += [7,-2]
        if case=='expression':
            xy[[50,280,205,425],1] += 3*np.sin(stamp*3)
        if case=='forehead' and (16<=i<26 or i>=76):
            xy[[10,109,338]] += [9,-2.7]
        yield i,stamp,xy,truth


def stream_trial(seed,k,d,cases=CONDITIONS):
    xyz = mesh()
    records = {}
    for case in cases:
        camera,dist = k.copy(),d
        if case=='focal':
            camera[0,0] *= 1.1
            camera[1,1] *= 1.1
        elif case=='assumed':
            camera = np.array([[512.,0.,320.],[0.,512.,240.],[0.,0.,1.]])
            dist = None
        sessions = {name:Shadow(xyz,SIZE) for name in METHODS}
        result = records[case] = {name:dict(anchor=None,errors={},failure='') for name in METHODS}
        for i,t,xy,truth in sequence(seed,case,xyz,k,d):
            if all(s.invalid for s in sessions.values()):
                break
            for name,s in sessions.items():
                if s.invalid:
                    continue
                frame = fit_frame(Frame(t,observed=xy),xyz,SIZE,100,(camera,dist),solver=METHODS[name])
                sample = s.observe(frame,SIZE)
                row = result[name]
                if i<=75 and s.reference.anchor and row['anchor'] is None:
                    row['anchor'] = t
                if s.invalid:
                    row['failure'] = s.invalid
                if i>=76 and sample.status=='OK' and row['anchor'] is not None:
                    row['errors'][str(i)] = float(np.linalg.norm(np.subtract(sample.angles[:2],truth[:2])))
        for row in result.values():
            if row['anchor'] is None and not row['failure']:
                row['failure'] = '窗口结束仍无参考'
    return records


def stream_summary(rows):
    result = {}
    for case in rows[0]:
        cases = [r[case] for r in rows]
        pairs = [{k:row[k]['errors'][str(i)] for k in METHODS if str(i) in row[k]['errors']}
                 for row in cases for i in range(76,80)]
        current = result[case] = score(pairs)
        for name in METHODS:
            current[name].update(initialized=sum(r[name]['anchor'] is not None for r in cases),
                                 completed=sum(len(r[name]['errors'])==4 for r in cases),
                                 failures=dict(Counter(r[name]['failure'] for r in cases if r[name]['failure'])))
    return result


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',required=True)
    parser.add_argument('--mode',choices=('regions','stream'),required=True)
    parser.add_argument('--start',type=int,required=True)
    parser.add_argument('--count',type=int,required=True)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    if args.out.exists() or args.count<1:
        parser.error('Provide a positive count and a new output file')
    k,d = parameters(load_profile(args.profile,0),0,SIZE)
    trial,summary = (region_trial,region_summary) if args.mode=='regions' else (stream_trial,stream_summary)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(partial(trial,k=k,d=d),range(args.start,args.start+args.count)))
    report = dict(mode=args.mode,start=args.start,count=args.count,summary=summary(rows),rows=rows)
    with args.out.open('x',encoding='utf8') as fp:
        json.dump(report,fp,ensure_ascii=False,allow_nan=False,indent=2)
