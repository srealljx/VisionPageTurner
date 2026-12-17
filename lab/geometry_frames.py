"""M3: deterministic synthetic motion and read-only, validated capture playback."""
from dataclasses import dataclass
from pathlib import Path
import csv

import cv2
import numpy as np

from capture_data import read_packet, validate_arrays
from zipfile import ZipFile
from geometry_benchmark import camera, project
from head_geometry import IDS, MP_TO_CV, angle_deg, mesh, mp_rotation, solve


@dataclass
class Frame:
    time: float
    observed: np.ndarray | None = None
    reference: np.ndarray | None = None
    truth: np.ndarray | None = None
    fit: object = None
    projected: np.ndarray | None = None
    reason: str = ''
    delta: float | None = None
    iris: np.ndarray | None = None  # two center pixels, for opt-in two-point study only


def packet(path, *, allow_unverified=False):
    path = Path(path)
    if path.name != 'samples.npz':
        raise ValueError('请选择采集批次目录中的 samples.npz')
    if not (path.parent/'manifest.json').exists() and allow_unverified:
        with ZipFile(path) as archive:
            if sum(info.file_size for info in archive.infolist()) > 128*1024*1024:
                raise ValueError('解压数据超过 128 MiB')
        with np.load(path, allow_pickle=False) as archive:
            data = {key: archive[key] for key in archive.files}
        validate_arrays(data)
        data['_verified'] = False
        return data
    manifest, data = read_packet(path.parent)
    data['_verified'] = True
    coords = manifest.get('coordinates', {})
    if coords.get('mirrored') or coords.get('rotation_degrees', 0):
        raise ValueError('暂不支持镜像或旋转的批次')
    return data


class Experiment:
    def __init__(self, data=None, focal=80, scale=100, noise=1., outliers=False):
        self.data = data
        self.source = 'synthetic' if data is None else (
            'packet' if data.get('_verified') else 'unverified')
        self.focal, self.scale, self.noise, self.outliers = focal, scale, noise, outliers
        self.xyz = mesh()
        self.times = (np.arange(240)/30 if data is None else
                      data['elapsed_s']-data['elapsed_s'][0])
        self.cache = {}

    def get(self, index):
        if index in self.cache:
            return self.cache[index]
        f = Frame(float(self.times[index]))
        d = self.data
        if d is None:
            a = 2*np.pi*index/len(self.times)
            r = cv2.Rodrigues(np.deg2rad([10*np.cos(a), 22*np.sin(a), 5*np.sin(2*a)]))[0] @ MP_TO_CV
            f.reference = r
            f.truth = -r.T @ np.array([2*np.sin(a), -1., 62+9*np.sin(2*a)])
            size = (1280, 720)
            f.observed = project(self.xyz*self.scale/100, r, f.truth, camera(*size))
            f.observed += np.random.default_rng(1216+index).normal(0, self.noise, f.observed.shape)
            if self.outliers:
                f.observed[[1, 127]] += [30, -20]
        elif d['face_count'][index] != 1 or not d['landmarks_valid'][index]:
            f.reason = '需要单人且关键点完整'
        else:
            size = d['image_size'][index]
            f.observed = d['landmarks'][index, :468, :2] * size
            if d['pose_valid'][index]:
                try:
                    f.reference = mp_rotation(d['pose'][index])
                except (ValueError, np.linalg.LinAlgError):
                    pass
        if f.observed is not None:
            fit_frame(f, self.xyz, size, self.focal)
        self.cache[index] = f
        return f

    def export(self, path):
        with Path(path).open('x', encoding='utf-8-sig', newline='') as fp:
            w = csv.writer(fp)
            w.writerow('frame seconds source focal_ratio scale_percent noise_px outliers status inliers rms_px cx cy cz ref_angle_deg truth_position_error rejected_ids'.split())
            for i in range(len(self.times)):
                f = self.get(i)
                p = f.fit
                sim = self.data is None
                w.writerow([i+1, f.time, self.source, self.focal/100,
                            *([self.scale, self.noise, self.outliers] if sim else [None]*3),
                            f.reason or 'OK', p.inliers if p else None, p.rms if p else None,
                            *(p.center if p else [None]*3), f.delta,
                            np.linalg.norm(p.center-f.truth) if p and sim else None,
                            ' '.join(str(n) for j,n in enumerate(IDS) if j not in p.indices) if p else None])


def fit_frame(f, xyz, size, focal, intrinsics=None, *, solver=solve):
    # Re-fitting the same observations must replace all solver-dependent fields.
    f.fit = f.projected = f.delta = None
    f.reason = ''
    k,d = intrinsics if intrinsics is not None else (camera(*size, focal/100), None)
    try:
        fit = solver(xyz[list(IDS)], f.observed[list(IDS)], k, d)
        projected = cv2.projectPoints(xyz[list(IDS)], fit.rotation,
                                      -fit.rotation @ fit.center, k, d)[0].reshape(-1, 2)
        delta = angle_deg(fit.rotation, f.reference) if f.reference is not None else None
        f.fit, f.projected, f.delta = fit, projected, delta
    except (cv2.error, ValueError, np.linalg.LinAlgError) as exc:
        f.reason = {'Insufficient consensus':'内点不足', 'Degenerate geometry':'点分布退化',
                    'Invalid fit or camera behind face':'残差或相机朝向异常'}.get(str(exc), '几何输入或求解异常')
    return f
