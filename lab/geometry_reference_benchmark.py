"""Known-pose reference benchmark. Synthetic pixels only, no camera access."""
import argparse
import json
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

from geometry_benchmark import camera
from geometry_calibration import load_profile, parameters
from geometry_extended_benchmark import smooth_face
from geometry_frames import Frame, fit_frame
from geometry_reference import Initializer
from head_geometry import IDS, MP_TO_CV, angle_deg, mesh, solve, solve_robust

SIZE = (640,480)
CASES = ('steady','blink','spike','slow_turn','lean','swing','closed','lost','multiple','low_rate')
STRESS = ('smooth','noise','gradual','late_jump','sparse')


def trial(xyz,k,d,case,seed,solver=solve):
    rng = np.random.default_rng(seed)
    baseline = cv2.Rodrigues(np.deg2rad(rng.uniform(-10,10,3)))[0] @ MP_TO_CV
    t0 = rng.uniform([-2,-2,50],[2,2,70])
    center = -baseline.T @ t0
    init = Initializer(SIZE)
    single = None
    costs = []
    actual = xyz.copy()
    if case=='smooth':
        actual[list(IDS)] = smooth_face(seed)
    rate = {'low_rate':5,'sparse':4}.get(case,15)
    for i in range(rate*6):
        t = i/rate
        offset = {'slow_turn':1.25*t,'swing':8*np.sin(4*t),'spike':9*(i==14),
                  'gradual':.45*t,'late_jump':8*(t>=2.9)}.get(case,0)
        r = cv2.Rodrigues(np.deg2rad(rng.normal(0,.15,3)+[0,offset,0]))[0] @ baseline
        tr = t0 + rng.normal(0,.04,3)
        if case=='lean':
            tr[2] -= 1.3*t
        xy = cv2.projectPoints(actual,r,tr,k,d)[0].reshape(-1,2)
        xy += rng.normal(0,1.25 if case=='noise' else .32,xy.shape)
        if case=='closed' or (case=='blink' and i in (16,17,18)):
            xy[[145,374]] = xy[[159,386]]
        start = perf_counter()
        if i==23 and case in ('lost','multiple'):
            f = Frame(t,reason='多人入镜' if case=='multiple' else '未检测到人脸')
        else:
            f = fit_frame(Frame(t,observed=xy),xyz,SIZE,100,(k,d),solver=solver)
        if i==0:
            single = f.fit
        init.feed(f)
        costs.append((perf_counter()-start)*1000)
        if init.failure or init.anchor:
            break
    row = dict(seed=seed,seconds=t,reason=init.failure,frame_ms=np.median(costs))
    for name,p in [('single',single),('auto',init.anchor)]:
        if p:
            row[name] = [angle_deg(baseline,p.rotation),
                         100*np.linalg.norm(p.center-center)/np.linalg.norm(center)]
    return row


def run(profile=None,start=6010,count=20,cases=CASES,solver=solve):
    k,d = parameters(profile,0,SIZE) if profile else (camera(*SIZE,1.),None)
    xyz = mesh()
    result = {}
    for case in cases:
        rows = [trial(xyz,k,d,case,s,solver) for s in range(start,start+count)]
        paired = [row for row in rows if 'auto' in row and 'single' in row]
        summary = dict(accepted=sum('auto' in row for row in rows), total=len(rows),paired=len(paired),
                       median_frame_ms=round(float(np.median([r['frame_ms'] for r in rows])),3))
        if paired:
            for key in ('single','auto','seconds'):
                summary[key] = np.median([r[key] for r in paired],axis=0).round(4).tolist()
        print(case,summary)
        result[case] = dict(summary=summary,rows=rows)
    return dict(calibrated=profile is not None,solver=solver.__name__,cases=result)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile')
    parser.add_argument('--start',type=int,default=6010)
    parser.add_argument('--count',type=int,default=20)
    parser.add_argument('--stress',action='store_true')
    parser.add_argument('--robust',action='store_true')
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    result = run(load_profile(args.profile,0) if args.profile else None,args.start,args.count,
                 STRESS if args.stress else CASES,solve_robust if args.robust else solve)
    with args.out.open('x',encoding='utf8') as fp:
        json.dump(result,fp,ensure_ascii=False,allow_nan=False,indent=2)
