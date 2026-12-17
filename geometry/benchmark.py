import cv2
import numpy as np

from .pose import MP_TO_CV, angle_deg, solve


def camera(w, h, ratio=0.8):
    return np.array([[ratio*w, 0., w/2], [0., ratio*w, h/2], [0., 0., 1.]])


def project(x, r, center, k):
    # Independent pinhole projection, no OpenCV projection calls.
    h = (x-center) @ r.T @ k.T
    return h[:, :2]/h[:, 2:]


def summary(rows, total):
    result = dict(total=total, accepted=len(rows))
    if rows:
        result['median_p95'] = np.percentile(rows, [50, 95], axis=0).round(6).tolist()
    return result


def synthetic(x):
    k = camera(1280, 720)
    results = {}
    for case in ('ideal', 'noise', 'outliers', 'size110', 'focal110', 'shape'):
        rng = np.random.default_rng(1216)
        rows = []
        for _ in range(200):
            v = np.deg2rad(rng.uniform([-15, -25, -8], [15, 25, 8]))
            r = cv2.Rodrigues(v)[0] @ MP_TO_CV
            c = -r.T @ rng.uniform([-5, -4, 45], [5, 4, 90])
            face = x.copy()
            if case == 'size110':
                face *= 1.1
            if case == 'shape':
                face[:, 2] *= 1.15
            y = project(face, r, c, k)
            jitter = rng.normal(0, 1, y.shape)
            if case in ('noise', 'outliers'):
                y += jitter
            if case == 'outliers':
                y[[4, 10]] += [30, -20]
            try:
                pose = solve(x, y, camera(1280, 720, .88) if case == 'focal110' else k)
            except (ValueError, cv2.error):
                continue
            rows.append([angle_deg(pose.rotation, r), np.linalg.norm(pose.center-c),
                         abs(np.linalg.norm(pose.center)/np.linalg.norm(c)-1)*100, pose.rms])
        results[case] = summary(rows, 200)
    return results
