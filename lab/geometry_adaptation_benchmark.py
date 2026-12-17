"""M4.6 paired benchmark. All solvers see the same synthetic observations."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from functools import partial
import json
from pathlib import Path

import cv2
import numpy as np

from geometry_calibration import load_profile, parameters
from geometry_extended_benchmark import smooth_face
from geometry_joint_benchmark import observations, FAILURES
from geometry_motion_benchmark import ACTIONS, MOUNTS, SIZE, project_frame
from geometry_reference import quality
from geometry_regions import solve_guarded
from geometry_shadow import Shadow
from geometry_shape import estimate, review
from head_geometry import IDS, MP_TO_CV, angle_deg, mesh, solve, solve_robust

TURNS = ('left','right','up','down')


def diagnostic(poses):
    switches = Counter()
    jumps = same = 0
    for p,q in zip(poses,poses[1:]):
        if p and q and angle_deg(p.rotation,q.rotation)>2:
            jumps += 1
            delta = set(p.indices)^set(q.indices)
            same += not delta
            switches.update(IDS[i] for i in delta)
    return dict(jumps=jumps,unchanged=same,switches=dict(switches))


def mount_trial(actual,model,k,d,seed,j,mount,solver):
    rng = np.random.default_rng(seed*10+j)
    session = Shadow(model,SIZE)
    init = session.reference
    poses = []
    rejected = 0
    for i in range(76):
        f = project_frame(actual,model,k,d,mount,'still',i/15,rng,.32,solver)
        session.observe(f,SIZE)
        poses.append(f.fit)
        rejected += bool(quality(f,SIZE))
        if init.anchor or init.failure:
            break
    result = dict(rejected=rejected,seconds=i/15,**diagnostic(poses))
    if not init.anchor:
        return dict(result,failure=init.failure or '未初始化')
    r = MP_TO_CV @ cv2.Rodrigues(np.deg2rad(MOUNTS[mount]))[0]
    center = -r.T @ [0.,0.,60.]
    result['absolute'] = [angle_deg(r,init.anchor.rotation),
                          float(np.linalg.norm(center-init.anchor.center)/60*100)]
    # Decouple motion noise from the number of frames consumed by each initializer.
    rng = np.random.default_rng(2_000_000+seed*10+j)
    for i,name in enumerate(ACTIONS):
        f = project_frame(actual,model,k,d,mount,name,init.last+(i+1)/15,rng,.32,solver)
        sample = session.observe(f,SIZE)
        if sample.status=='OK':
            result[name] = list(sample.angles[:2])
    return result


def trial(seed,k,d,methods):
    xyz = mesh()
    actual = xyz.copy()
    actual[list(IDS)] = smooth_face(seed)
    result = {}
    for method in methods:
        model = xyz.copy()
        solver = solve if method=='baseline' else solve_robust
        if method=='regional':
            solver = solve_guarded
        source = 'template'
        if method in ('three','eight'):
            # Additional sessions are simulated independently from the test sequence.
            train = [y for y,_,_ in observations(actual[list(IDS)],k,d,seed+310000,16)]
            hold = [y for y,_,_ in observations(actual[list(IDS)],k,d,seed+410000,8)]
            try:
                fit = estimate(train,k,d,expanded=method=='eight')
                if review(fit,hold,k,d).preferred:
                    model[list(IDS)] = fit.points
                    source = method
                else:
                    source = 'screened'
            except FAILURES:
                source = 'fit_failed'
        result[method] = dict(source=source,mounts={
            mount:mount_trial(actual,model,k,d,seed,j,mount,solver)
            for j,mount in enumerate(MOUNTS)})
    return dict(seed=seed,results=result)


def metrics(mounts):
    ready = all('failure' not in m for m in mounts.values())
    errors = {}
    for name in TURNS:
        if all(name in m for m in mounts.values()):
            values = np.array([m[name] for m in mounts.values()])
            errors[name] = [max(np.linalg.norm(x-y) for x in values for y in values),
                            *np.linalg.norm(values-ACTIONS[name][0][:2],axis=1)]
    return ready,errors


def percentiles(values):
    return np.percentile(values,[50,95]).round(4).tolist() if values else []


def summary(rows,method,paired=False):
    acquired = shots = rejected = jumps = same = 0
    switches = Counter()
    sources = Counter()
    spread,truth,absolute,distance,stationary,shift = [],[],[],[],[],[]
    for row in rows:
        run = row['results'][method]
        mounts = run['mounts']
        sources[run['source']] += 1
        ready,errors = metrics(mounts)
        acquired += ready
        shots += len(errors)==4
        common = [metrics(other['mounts'])[1] for other in row['results'].values()] if paired else []
        for name,values in errors.items():
            if all(name in other for other in common):
                spread.append(values[0])
                truth.extend(values[1:])
        for key,m in mounts.items():
            if not paired and 'failure' in m:
                switches.update(m['switches'])
                rejected += m['rejected']
                jumps += m['jumps']
                same += m['unchanged']
            for feature,target in (('absolute',absolute),('still',stationary),('shift',shift)):
                if feature in m and (not paired or all(feature in other['mounts'][key]
                                                       for other in row['results'].values())):
                    if feature=='absolute':
                        target.append(m[feature][0])
                        distance.append(m[feature][1])
                    else:
                        target.append(np.linalg.norm(m[feature]))
    return dict(faces=len(rows),initialized_all=acquired,completed_all=shots,sources=dict(sources),
                actions=len(spread),spread_deg=percentiles(spread),truth_deg=percentiles(truth),
                reference_count=len(absolute),reference_deg=percentiles(absolute),
                center_pct=percentiles(distance),stationary_deg=percentiles(stationary),
                shift_deg=percentiles(shift),failed_diagnostic=None if paired else
                dict(jumps=jumps,unchanged=same,rejected=rejected,switches=dict(switches)))


def evaluate(rows,method):
    """A candidate must pass coverage AND non-regression on the same faces/actions."""
    paired = [dict(results={key:r['results'][key] for key in ('baseline',method)}) for r in rows]
    base,current = [summary(paired,key,True) for key in ('baseline',method)]
    checks = dict(initialization=current['initialized_all']>=.9*len(rows),
                  completion=current['completed_all']>=.9*len(rows),
                  overlap=current['actions']>=2*len(rows))
    for key in ('truth_deg','spread_deg','reference_deg','stationary_deg','shift_deg'):
        checks[key] = bool(current[key]) and all(a<=b+limit for a,b,limit in
                                                 zip(current[key],base[key],(.15,.30)))
    checks['center_pct'] = bool(current['center_pct']) and all(
        a<=b+limit for a,b,limit in zip(current['center_pct'],base['center_pct'],(.25,.50)))
    return dict(passed=all(checks.values()),checks=checks,baseline=base,candidate=current)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',required=True)
    parser.add_argument('--start',type=int,default=10010)
    parser.add_argument('--count',type=int,default=40)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--personal',action='store_true')
    parser.add_argument('--regional',action='store_true')
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    if args.count<1 or args.out.exists():
        parser.error('Provide a positive count and a new output file')
    k,d = parameters(load_profile(args.profile,0),0,SIZE)
    methods = ['baseline','robust']+(['three','eight'] if args.personal else [])
    if args.regional:
        methods.append('regional')
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = list(pool.map(partial(trial,k=k,d=d,methods=methods),range(args.start,args.start+args.count)))
    report = {}
    for method in methods:
        report[method] = {scope:summary(rows,method,paired=scope=='paired') for scope in ('all','paired')}
        if method!='baseline':
            report[method]['comparison'] = evaluate(rows,method)
            print(method,report[method]['comparison']['checks'])
        print(method,report[method]['all'])
    with args.out.open('x',encoding='utf8') as fp:
        json.dump(dict(start=args.start,summary=report,rows=rows),fp,ensure_ascii=False,allow_nan=False,indent=2)
