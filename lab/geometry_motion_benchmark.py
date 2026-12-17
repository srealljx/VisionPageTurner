"""A2: fixed head motions, varying camera installations, one reference per setup."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from geometry_calibration import load_profile, parameters
from geometry_extended_benchmark import smooth_face
from geometry_frames import Frame, fit_frame
from geometry_shadow import Shadow
from head_geometry import IDS, MP_TO_CV, mesh, solve

SIZE = (640,480)
MOUNTS = {'front':[0,0,0], 'side':[0,22,0], 'below':[-18,0,0]}
ACTIONS = {'still':([0,0,0],[0,0,0]), 'left':([0,-12,0],[0,0,0]),
           'right':([0,12,0],[0,0,0]), 'up':([-10,0,0],[0,0,0]),
           'down':([10,0,0],[0,0,0]), 'shift':([0,0,0],[2,1,3])}


def project_frame(actual,xyz,k,d,mount,action,stamp,rng,noise,solver=solve):
    rotation,shift = ACTIONS[action]
    camera = MP_TO_CV @ cv2.Rodrigues(np.deg2rad(MOUNTS[mount]))[0]
    r = camera @ cv2.Rodrigues(np.deg2rad(rotation))[0]
    t = camera @ shift + [0.,0.,60.]
    xy = cv2.projectPoints(actual,r,t,k,d)[0].reshape(-1,2)
    xy += rng.normal(0,noise,xy.shape)
    return fit_frame(Frame(stamp,observed=xy),xyz,SIZE,100,(k,d),solver=solver)


def scenario(xyz,k,d,seed,smooth,noise=.32):
    actual = xyz.copy()
    if smooth:
        actual[list(IDS)] = smooth_face(seed)
    results = {}
    for j,mount in enumerate(MOUNTS):
        rng = np.random.default_rng(seed*10+j)
        session = Shadow(xyz,SIZE)
        init = session.reference
        for i in range(76):
            session.observe(project_frame(actual,xyz,k,d,mount,'still',i/15,rng,noise),SIZE)
            if init.anchor or init.failure:
                break
        if not init.anchor:
            results[mount] = {'failure':init.failure or '未初始化'}
            continue
        results[mount] = {}
        for i,(name,(rotation,shift)) in enumerate(ACTIONS.items()):
            frame = project_frame(actual,xyz,k,d,mount,name,init.last+(i+1)/15,rng,noise)
            sample = session.observe(frame,SIZE)
            if sample.status!='OK':
                results[mount][name] = {'failure':sample.status}
                continue
            results[mount][name] = dict(geometry=sample.angles[:2],light=sample.light_xy,
                                        shift_error=float(np.linalg.norm(np.subtract(sample.translation,shift))))
    return results


def summarize(rows):
    summary = {}
    for mount in MOUNTS:
        results = [r[mount] for r in rows]
        current = summary[mount] = dict(initialized=sum('failure' not in r for r in results))
        for group,keys in [('turn',['left','right','up','down']),('still',['still']),('shift',['shift'])]:
            pairs = [(r[key],np.array(ACTIONS[key][0][:2])) for r in results for key in keys
                     if key in r and 'failure' not in r[key]]
            out = current[group] = dict(paired=len(pairs),total=len(rows)*len(keys))
            if pairs:
                for method in ('geometry','light'):
                    errors = [np.linalg.norm(item[method]-truth) for item,truth in pairs]
                    out[method] = np.percentile(errors,[50,95]).round(4).tolist()
                out['shift_error'] = round(float(np.median([item['shift_error'] for item,_ in pairs])),4)
    summary['common'] = compare_mounts(rows)
    return summary


def compare_mounts(rows):
    """Largest pairwise XY disagreement, restricted to the same action and face."""
    common = [row for row in rows if all('failure' not in row[m] for m in MOUNTS)]
    result = dict(initialized_all=len(common),total=len(rows)*4)
    for method in ('geometry','light'):
        spreads = []
        for row in common:
            for action in ('left','right','up','down'):
                if not all(method in row[m][action] for m in MOUNTS):
                    continue
                angles = np.array([row[m][action][method] for m in MOUNTS])
                spreads.append(max(np.linalg.norm(x-y) for x in angles for y in angles))
        result['paired'] = len(spreads)
        if spreads:
            result[method] = np.percentile(spreads,[50,95]).round(4).tolist()
    return result


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',required=True)
    parser.add_argument('--start',type=int,default=10010)
    parser.add_argument('--count',type=int,default=40)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    k,d = parameters(load_profile(args.profile,0),0,SIZE)
    xyz = mesh()
    result = dict(start=args.start,count=args.count)
    for group in ('standard','smooth'):
        rows = [scenario(xyz,k,d,s,group=='smooth') for s in range(args.start,args.start+args.count)]
        result[group] = dict(summary=summarize(rows),rows=rows)
        print(group,result[group]['summary'])
    with args.out.open('x',encoding='utf8') as fp:
        json.dump(result,fp,ensure_ascii=False,allow_nan=False,indent=2)
