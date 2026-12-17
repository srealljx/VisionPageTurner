"""Synthetic benchmark and opt-in local aggregate comparison. No device access."""
import argparse
import json
from pathlib import Path

import cv2
import numpy as np

from head_geometry import IDS, MP_TO_CV, angle_deg, mp_rotation, solve, template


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


def historical(x, roots):
    stats = dict(files=0, unreadable=0, frames=0, eligible=0, sampled=0)
    rows = {ratio: [] for ratio in (.65, .8, 1.)}
    paired = {ratio: [] for ratio in rows}
    paths = {p.resolve() for root in roots for p in root.rglob('*.npz')}
    for path in sorted(paths):
        stats['files'] += 1
        try:
            with np.load(path, allow_pickle=False) as data:
                marks, matrices, sizes, good, pose_ok, counts = [
                    data[n] for n in ('landmarks', 'pose', 'image_size', 'landmarks_valid',
                                      'pose_valid', 'face_count')]
            if marks.shape[1:] != (478, 3) or matrices.shape[1:] != (4, 4):
                raise ValueError
            valid = np.flatnonzero(good & pose_ok & (counts == 1))
            stats['frames'] += len(marks)
            stats['eligible'] += len(valid)
            stats['sampled'] += len(valid[::10])
            for i in valid[::10]:
                y = marks[i, list(IDS), :2] * sizes[i]
                frame = {}
                for ratio in rows:
                    try:
                        mp = mp_rotation(matrices[i])
                        fit = solve(x, y, camera(*sizes[i], ratio))
                        frame[ratio] = [angle_deg(fit.rotation, mp), fit.rms, fit.inliers]
                        rows[ratio].append(frame[ratio])
                    except (ValueError, cv2.error, np.linalg.LinAlgError):
                        continue
                if len(frame) == len(rows):
                    for ratio in rows:
                        paired[ratio].append(frame[ratio])
        except (KeyError, OSError, ValueError, IndexError):
            stats['unreadable'] += 1
    return dict(stats=stats, accepted={str(k): len(v) for k, v in rows.items()},
                paired={str(k): summary(v, stats['sampled']) for k, v in paired.items()})


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--local', nargs='+', type=Path)
    args = parser.parse_args()
    face = template()
    result = dict(opencv=cv2.__version__, numpy=np.__version__, synthetic=synthetic(face))
    if args.local:
        result['local'] = historical(face, args.local)
    print(json.dumps(result, indent=2))
