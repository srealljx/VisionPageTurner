"""M4.7. Test a coherent regional error against the rest of the face."""
from dataclasses import dataclass

import cv2
import numpy as np

from head_geometry import IDS, Pose, angle_deg, solve, _refine_robust


REGIONS = dict(contour=(127,356),cheek=(127,50,205),other_cheek=(356,280,425),
               eye=(33,133),other_eye=(263,362),nose=(1,6,168),forehead=(10,109,338))


@dataclass(frozen=True)
class RegionalPose(Pose):
    omitted_region: str = ''


def _partition(ids):
    omitted = np.array([IDS.index(i) for i in ids])
    return omitted,np.delete(np.arange(len(IDS)),omitted)


PARTITIONS = tuple(_partition(ids) for ids in REGIONS.values())


def _alternative(initial,x,y,k,d,threshold,adaptive):
    rv = cv2.Rodrigues(initial.rotation)[0]
    tv = -initial.rotation@initial.center
    initial_uv = cv2.projectPoints(x,rv,tv,k,d)[0].reshape(-1,2)
    if initial.rms < .175*threshold and np.max(np.linalg.norm(y-initial_uv,axis=1)) < threshold*.5:
        return None
    matches = [[],[]]
    initial_cost = np.minimum(np.sum((y-initial_uv)**2,axis=1),threshold**2).sum()
    for region,(omit,keep) in zip(REGIONS,PARTITIONS):
        try:
            v,t = cv2.solvePnPRefineLM(x[keep],y[keep],k,d,rv.copy(),tv.copy())
            t = t.ravel()
            residual = y-cv2.projectPoints(x,v,t,k,d)[0].reshape(-1,2)
        except cv2.error:
            continue
        norm = np.linalg.norm(residual,axis=1)
        rms = float(np.sqrt(np.mean(norm[keep]**2)))
        if not np.isfinite(norm).all() or norm[omit].min()<threshold:
            continue
        # A region must disagree coherently, not simply contain several noisy points.
        block = residual[omit]
        spread = np.linalg.norm(block-block.mean(axis=0),axis=1).max()
        strength = norm[omit].mean()
        strict = (rms <= .25*threshold and norm[keep].max() <= .75*threshold
                  and norm[omit].min() >= 6*rms and spread <= .25*strength)
        strong = (adaptive and rms <= .45*threshold and norm[keep].max() < threshold
                  and strength >= max(1.5*threshold,4*rms) and spread <= .35*strength
                  and np.minimum(norm**2,threshold**2).sum() < initial_cost)
        if not (strict or strong):
            continue
        r = cv2.Rodrigues(v)[0]
        # With weaker evidence a large change can swap two plausible error regions.
        if not strict and angle_deg(initial.rotation,r)>4.:
            continue
        center = -r.T@t
        if not center[2]>0 or not np.all((x@r.T+t)[:,2]>0):
            continue
        matches[0 if strict else 1].append(RegionalPose(r,center,len(keep),rms,tuple(map(int,keep)),region))
    candidates = matches[0] or matches[1]
    return candidates[0] if len(candidates)==1 else None


def solve_regional(points,pixels,k,distortion=None,threshold=4.,*,adaptive=False):
    """Requires exactly the canonical IDS ordering. No caller-provided region label."""
    if len(points)!=len(IDS):
        raise ValueError('Expected all 16 geometry landmarks in IDS order')
    initial = solve(points,pixels,k,distortion,threshold)
    x,y,k = [np.ascontiguousarray(a,dtype=float) for a in (points,pixels,k)]
    d = None if distortion is None else np.asarray(distortion,float)
    if initial.inliers>=12 and initial.rms<=3:
        pose = _alternative(initial,x,y,k,d,threshold,adaptive)
        if pose is not None:
            return pose
    return _refine_robust(initial,x,y,k,d,threshold)


def solve_guarded(points,pixels,k,distortion=None,threshold=4.):
    return solve_regional(points,pixels,k,distortion,threshold,adaptive=True)
