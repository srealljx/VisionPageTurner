"""M4.2.1: vary assumed intrinsics on identical synthetic observations."""
import argparse
import json

import cv2
import numpy as np

from geometry_benchmark import camera
from geometry_calibration import load_profile, parameters
from geometry_shape import estimate
from geometry_shape_benchmark import face, samples
from head_geometry import angle_deg, solve


def assumptions(k,d,width,height):
    yield 'default',camera(width,height),None
    centered = k.copy()
    centered[:2,2] = [width/2,height/2]
    yield 'centered_no_distortion',centered,None
    yield 'no_distortion',k,None
    for percent in (80,90,100,110,120):
        m = k.copy()
        m[0,0] *= percent/100
        m[1,1] *= percent/100
        yield str(percent),m,d


def observe(x,seed,n,k,d):
    rng = np.random.default_rng(seed+50000)
    for _,r,c in samples(x,seed,n):
        uv = cv2.projectPoints(x,r,-r@c,k,d)[0].reshape(-1,2)
        yield uv+rng.normal(0,.6,uv.shape),r,c


def experiment(profile):
    k,d = parameters(profile,profile['index'])
    result = {}
    for case in ('standard','shape'):
        x = face(case)
        train = [y for y,_,_ in observe(x,1216,16,k,d)]
        test = list(observe(x,11216,100,k,d))
        for label,m,lens in assumptions(k,d,*profile['size']):
            record = result.setdefault(case,{}).setdefault(label,{})
            try:
                fit = estimate(train,m,lens)
            except (ValueError,cv2.error,np.linalg.LinAlgError) as exc:
                record['rejected'] = str(exc)
                continue
            record['shape'] = fit.coefficients.tolist()
            record['usable'] = fit.usable
            errors = []
            for y,r,c in test:
                try:
                    p = solve(fit.points,y,m,lens)
                except (ValueError,cv2.error,np.linalg.LinAlgError):
                    continue
                errors.append([angle_deg(p.rotation,r),
                               abs(np.linalg.norm(p.center)/np.linalg.norm(c)-1)*100,p.rms])
            record['accepted'] = len(errors)
            if errors:
                record['median_deg_pct_px'] = np.median(errors,axis=0).tolist()
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('profile')
    parser.add_argument('--index',type=int,default=0)
    args = parser.parse_args()
    print(json.dumps(experiment(load_profile(args.profile,args.index)),indent=2,allow_nan=False))
