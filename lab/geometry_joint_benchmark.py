"""M4.2.2: compare blind joint fitting with fixed intrinsics on synthetic faces."""
import argparse
import json

import cv2
import numpy as np

from geometry_benchmark import camera
from geometry_calibration import load_profile, parameters
from geometry_shape import estimate, estimate_focal
from geometry_shape_benchmark import face, samples
from head_geometry import MP_TO_CV, solve, angle_deg

STARTS = (.6, .8, 1.2)
CASES = ('standard','shape','cheeks','narrow','moderate','ideal')
FAILURES = (ValueError,cv2.error,np.linalg.LinAlgError)


def observations(x,k,d,seed,n,span=1.,noise=.6):
    rng = np.random.default_rng(seed+50000)
    for _,r,c in samples(x,seed,n):
        t = -r@c
        if span != 1.:
            rv = cv2.Rodrigues(r@MP_TO_CV.T)[0]
            r = cv2.Rodrigues(rv*span)[0] @ MP_TO_CV
        y = cv2.projectPoints(x,r,t,k,d)[0].reshape(-1,2)
        yield y+rng.normal(0,noise,y.shape),r,-r.T@t


def trial(size,k,d,case,seed):
    x = face(case)
    span = {'narrow':.2,'moderate':.6}.get(case,1.)
    if case == 'ideal':
        k,d = camera(*size,.95),None
    train = [y for y,_,_ in observations(x,k,d,seed,16,span)]
    fits = {}
    row = {'starts':{}, 'errors':{}}
    for start in STARTS:
        try:
            fit = estimate_focal(train,size,start)
            row['starts'][str(start)] = fit.focal
            if start == .8:
                fits['joint'] = (fit.shape,camera(*size,fit.focal/size[0]),None)
                row['coeff'] = fit.shape.coefficients.tolist()
                row['usable'] = fit.shape.usable
        except FAILURES as exc:
            row['errors'][str(start)] = str(exc)
    # Fixed comparison arms are independent of the blind estimator.
    for name,m,lens in [('default',camera(*size),None),('known',k,d)]:
        try:
            fits[name] = (estimate(train,m,lens),m,lens)
        except FAILURES as exc:
            row['errors'][name] = str(exc)
    row['reference'] = float((k[0,0]+k[1,1])/2)
    if len(fits) != 3:
        return row
    paired = {name:[] for name in fits}
    for y,r,c in observations(x,k,d,seed+10000,100):
        try:
            poses = {name:solve(shape.points,y,m,lens) for name,(shape,m,lens) in fits.items()}
        except FAILURES:
            continue
        for name,p in poses.items():
            paired[name].append([angle_deg(p.rotation,r),
                                 abs(np.linalg.norm(p.center)/np.linalg.norm(c)-1)*100,p.rms])
    row['paired'] = len(paired['joint'])
    if row['paired']:
        row['median_deg_pct_px'] = {name:np.median(v,axis=0).tolist() for name,v in paired.items()}
    return row


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('profile')
    parser.add_argument('--index',type=int,default=0)
    args = parser.parse_args()
    profile = load_profile(args.profile,args.index)
    k,d = parameters(profile,args.index)
    results = {case:[trial(profile['size'],k,d,case,seed) for seed in range(1216,1226)]
               for case in CASES}
    print(json.dumps(results,indent=2,ensure_ascii=False,allow_nan=False))
