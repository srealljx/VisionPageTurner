"""Reproducible M4 synthetic comparison. No personal observations or devices."""
import argparse
import json
import cv2
import numpy as np

from geometry_benchmark import camera, project, summary
from geometry_shape import estimate, relative_change, review
from head_geometry import MP_TO_CV, angle_deg, solve, template


def samples(x, seed, count, noise=.6, outliers=False):
    rng = np.random.default_rng(seed)
    for i in range(count):
        v = np.deg2rad(rng.uniform([-15,-28,-6],[15,28,6]))
        r = cv2.Rodrigues(v)[0] @ MP_TO_CV
        c = -r.T @ rng.uniform([-4,-4,50],[4,4,78])
        y = project(x,r,c,camera(1280,720))
        y += rng.normal(0,noise,y.shape)
        if outliers:
            y[i%len(x)] += [25,-20]
        yield y,r,c


def face(case):
    x = template()
    if case == 'scale':
        return 1.1*x
    if case in ('standard','wrong_focal'):
        return x
    if case == 'cheeks':
        x[10:,0] *= 1.065
        x[12:,2] += .55
        return x
    x[:,1] *= 1.04
    x[:,2] *= 1.12
    x[4:7,2] += [.35,.21,.105]
    return x


def compare(case, seed=1216):
    true = face(case)
    k = camera(1280,720,.88 if case in ('wrong_focal','combined') else .8)
    train = [y for y,_,_ in samples(true,seed,16,outliers=case=='outliers')]
    base = template()
    try:
        fit = estimate(train,k)
    except ValueError as exc:
        return dict(rejected=str(exc))
    validation = [y for y,_,_ in samples(true,seed+5000,8,outliers=case=='outliers')]
    verdict = review(fit,validation,k)
    rows = [[],[]]
    counts = [0,0]
    anchor = None
    for y,r,c in samples(true,seed+10000,100,outliers=case=='outliers'):
        pair = []
        for j,points in enumerate((base,fit.points)):
            try:
                pair.append(solve(points,y,k))
                counts[j] += 1
            except (ValueError,cv2.error):
                continue
        if len(pair) < 2:
            continue
        if anchor is None:
            anchor = [c,pair[0].center,pair[1].center]
            continue
        actual,_ = relative_change(c,anchor[0])
        for j,p in enumerate(pair):
            predicted,_ = relative_change(p.center,anchor[j+1])
            rows[j].append([angle_deg(p.rotation,r),np.linalg.norm(p.center-c),
                            abs(np.linalg.norm(p.center)/np.linalg.norm(c)-1)*100,
                            np.linalg.norm(actual-predicted)*100, p.rms])
    return dict(preferred=verdict.preferred, review_px=verdict.median_px,
                review_paired=verdict.paired, reason=verdict.reason, coeff=fit.coefficients.round(5).tolist(), usable=fit.usable,
                accepted=counts, paired=len(rows[0]),
                median_p95=[summary(row,len(row)).get('median_p95') for row in rows])


if __name__ == '__main__':
    cases = ['standard','shape','scale','wrong_focal','combined','cheeks','outliers']
    parser = argparse.ArgumentParser()
    parser.add_argument('--runs',type=int,choices=range(1,51),default=1)
    runs = parser.parse_args().runs
    results = {seed:{name:compare(name,seed) for name in cases}
               for seed in range(1216,1216+runs)}
    print(json.dumps(results,ensure_ascii=False,indent=2))
