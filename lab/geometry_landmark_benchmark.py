"""Controlled sensitivity to groups of erroneous pixels; no detector or camera."""
import argparse
import json
from pathlib import Path

import numpy as np

from geometry_adaptation_benchmark import SIZE, percentiles
from geometry_calibration import load_profile, parameters
from geometry_joint_benchmark import observations, FAILURES
from head_geometry import IDS, angle_deg, solve, solve_robust, template

REGIONS = dict(contour=(127,356),cheek=(127,50,205),eye=(33,133),
               nose=(1,6,168),forehead=(10,109,338))


def sensitivity(k,d,seed,count):
    x = template()
    data = list(observations(x,k,d,seed,count,noise=.32))
    regions = {}
    for region,ids in REGIONS.items():
        indices = [IDS.index(i) for i in ids]
        rows = []
        for magnitude in (0,4,6,8,9,10,11,12,20,40):
            scores = [[],[]]
            accepted = [0,0]
            for original,r,_ in data:
                y = original.copy()
                y[indices] += [magnitude,-.3*magnitude]
                pair = []
                for i,solver in enumerate((solve,solve_robust)):
                    try:
                        fit = solver(x,y,k,d)
                    except FAILURES:
                        continue
                    if fit.inliers>=12 and fit.rms<=3:
                        accepted[i] += 1
                        pair.append(angle_deg(r,fit.rotation))
                if len(pair)==2:
                    for dest,error in zip(scores,pair):
                        dest.append(error)
            rows.append(dict(dx=magnitude,accepted=accepted,paired=len(scores[0]),
                             baseline=percentiles(scores[0]),robust=percentiles(scores[1])))
        regions[region] = rows
    return dict(seed=seed,count=count,regions=regions)


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile',required=True)
    parser.add_argument('--seed',type=int,default=40010)
    parser.add_argument('--count',type=int,default=150)
    parser.add_argument('out',type=Path)
    args = parser.parse_args()
    k,d = parameters(load_profile(args.profile,0),0,SIZE)
    result = sensitivity(k,d,args.seed,args.count)
    with args.out.open('x',encoding='utf8') as fp:
        json.dump(result,fp,allow_nan=False,indent=2)
