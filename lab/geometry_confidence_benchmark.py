"""Synthetic held-out assessment. Calibrated K,D never enter assess()."""
import argparse
from dataclasses import asdict
import json

import numpy as np

from geometry_calibration import load_profile, parameters
from geometry_confidence import assess, LIMITS
from geometry_joint_benchmark import observations
from geometry_shape_benchmark import face

CASES = ('standard','shape','moderate','narrow','cheeks','mild','asymmetric','nose_bias','noise')
TOLERANCE = .10


def trial(case, seed, k, d, size):
    x = face(case)
    span = {'moderate':.6,'narrow':.2}.get(case,1.)
    if case == 'mild':
        x[10:,0] *= 1.035
        x[12:,2] += .25
    if case == 'asymmetric':
        x[[10,12,14],0] *= 1.06
        x[[10,12,14],2] += .35
    noise = 1.35 if case == 'noise' else .6
    views = np.array([y for y,_,_ in observations(x,k,d,seed,16,span,noise)])
    if case == 'nose_bias':
        views[:,4] += [4.,-3.]
    a = assess(views,size)
    error = None if a.focal is None else abs(a.focal/np.mean([k[0,0],k[1,1]])-1)
    return dict(seed=seed,**asdict(a),passed=a.passed,error=error)


def counts(rows):
    solved = [r for r in rows if r['error'] is not None]
    bad = [r for r in solved if r['error'] > TOLERANCE]
    good = [r for r in solved if r['error'] <= TOLERANCE]
    return dict(no_fit=len(rows)-len(solved), good=len(good),bad=len(bad),
                false_accept=sum(r['passed'] for r in bad),
                false_reject=sum(not r['passed'] for r in good),
                accepted=sum(r['passed'] for r in rows))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('profile')
    parser.add_argument('--index',type=int,default=0)
    args = parser.parse_args()
    profile = load_profile(args.profile,args.index)
    k,d = parameters(profile,args.index,(640,480))
    groups = {case:[trial(case,seed,k,d,profile['size']) for seed in range(2216,2236)]
              for case in CASES}
    groups['previous_cheeks'] = [trial('cheeks',seed,k,d,profile['size'])
                                 for seed in range(1216,1226)]
    print(json.dumps(dict(limits=LIMITS,tolerance=TOLERANCE,
                          summary={name:counts(rows) for name,rows in groups.items()},
                          trials=groups),ensure_ascii=False,allow_nan=False,indent=2))
