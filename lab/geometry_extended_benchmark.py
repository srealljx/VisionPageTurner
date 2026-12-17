"""Compare three- and eight-parameter fits on shared, unseen observations."""
import argparse
import json
import numpy as np

from geometry_calibration import load_profile, parameters
from geometry_joint_benchmark import observations, FAILURES
from geometry_shape import estimate, estimate_focal, review
from geometry_shape_benchmark import face
from head_geometry import solve, angle_deg

CASES = ('standard','shape','cheeks','mild','asymmetric','eyes','forehead')


def subject(name):
    x = face(name)
    if name == 'mild':
        x[10:,0] *= 1.035
        x[12:,2] += .25
    elif name == 'asymmetric':
        x[[10,12,14],0] *= 1.06
        x[[10,12,14],2] += .35
    elif name == 'eyes':
        x[2:4,0] *= 1.10
    elif name == 'forehead':
        x[7:10,2] -= .65
        x[8:10,0] *= 1.07
    return x


def smooth_face(seed):
    # Independent, continuous deformation over the mesh, not the fitted fields.
    rng = np.random.default_rng(seed+83000)
    x = face('standard')
    u,v,z = x.T.copy()
    height,depth,width,shear,bulge,tilt = rng.uniform(-1,1,6)
    weight = np.clip((abs(u)-2)/5,0,1)
    x[:,0] += weight*(.075*width*u+.21*shear)
    x[:,1] += .06*height*v+.18*tilt*np.sin(u/4)
    x[:,2] += .15*depth*z+.48*bulge*np.exp(-((v+3)/3)**2)+.15*shear*u/6
    # Keep the same origin, outer-eye scale and orientation for scoring.
    x -= x[:2].mean(0)
    unit = x[1]/np.linalg.norm(x[1])
    axis = np.cross(unit,[0.,1.,0.])
    axis /= np.linalg.norm(axis)
    return x @ np.stack([unit,np.cross(axis,unit),axis]).T * (u[1]/np.linalg.norm(x[1]))


def trial(name,seed,k,d,size):
    x = smooth_face(seed) if name=='smooth' else subject(name)
    train = [y for y,_,_ in observations(x,k,d,seed,16)]
    hold = [y for y,_,_ in observations(x,k,d,seed+5000,8)]
    result = {'seed':seed}
    candidates = []
    for expanded in (False,True):
        key = 'eight' if expanded else 'three'
        item = result[key] = {}
        try:
            blind = estimate_focal(train,size,expanded=expanded)
            item['blind_pct'] = abs(blind.focal/float(np.mean([k[0,0],k[1,1]]))-1)*100
        except FAILURES as exc:
            item['blind_failure'] = str(exc)
        try:
            fit = estimate(train,k,d,expanded=expanded)
            item['preferred'] = review(fit,hold,k,d).preferred
            candidates.append(fit)
        except FAILURES as exc:
            item['failure'] = str(exc)
    if len(candidates) == 2:
        rows = []
        for y,r,c in observations(x,k,d,seed+10000,50):
            try:
                poses = [solve(f.points,y,k,d) for f in candidates]
            except FAILURES:
                continue
            rows.append([[angle_deg(p.rotation,r),
                          abs(np.linalg.norm(p.center)/np.linalg.norm(c)-1)*100] for p in poses])
        result['paired'] = len(rows)
        if rows:
            result['median_deg_pct'] = np.median(rows,axis=0).tolist()
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('profile')
    args = parser.parse_args()
    profile = load_profile(args.profile,0)
    k,d = parameters(profile,0)
    results = {case:[trial(case,seed,k,d,profile['size']) for seed in range(3216,3226)]
               for case in CASES}
    results['smooth'] = [trial('smooth',seed,k,d,profile['size']) for seed in range(4216,4256)]
    print(json.dumps(results,indent=2,ensure_ascii=False,allow_nan=False))
