"""Named feature sets, replayable training selection and versioned centroids."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace

import numpy as np
from capture_data import read_packet
from perception import Calibration, feature_report
from training_data import FEATURES

FEATURE_VERSION = 'eye_pose_v1'
NAMES = FEATURES + ['open_left', 'open_right', 'yaw_rad', 'pitch_rad']
SCHEMES = {
    'A': ('A · 原六维', [0, 1, 2, 3, 4, 5]),
    'B': ('B · 虹膜与头部角度（6维）', [0, 1, 2, 3, 8, 9]),
    'C': ('C · 原六维与眼睛开合（8维）', list(range(8))),
    'D': ('D · 完整十维', list(range(10))),
}


def pose_angles(matrix):
    """Radians, canonical-face transform convention: R=Rz(roll)Ry(yaw)Rx(pitch).

    Strip positive scale with SVD. These are NOT calibrated physical gaze angles.
    """
    matrix = np.asarray(matrix, dtype=float)
    if matrix.shape != (4, 4) or not np.isfinite(matrix).all():
        return None
    rotation = matrix[:3, :3]
    u, singular, vt = np.linalg.svd(rotation)
    if singular.min() < 1e-6 or singular.max()/singular.min() > 3:
        return None
    rotation = u @ vt
    if np.linalg.det(rotation) < 0:
        return None
    cy = np.hypot(rotation[0, 0], rotation[1, 0])
    if cy < .05:  # Reject Euler singularities rather than invent angles.
        return None
    return np.array([np.arctan2(-rotation[2, 0], cy),
                     np.arctan2(rotation[2, 1], rotation[2, 2])])


def expanded_features(points, width, height, pose, min_open, base=None):
    """Always 10 columns; unavailable extra inputs stay NaN, never zero-filled."""
    full = np.full(10, np.nan)
    points = np.asarray(points, dtype=float)
    if points.shape != (478, 3) or not np.isfinite(points).all():
        return full
    if base is None:
        marks = [SimpleNamespace(x=p[0], y=p[1], z=p[2]) for p in points]
        base, _ = feature_report(marks, width, height, min_open)
    if base is None:
        return full
    full[:6] = base
    pixels = points[:, :2] * [width, height]
    # Two upper/lower pairs per eye; normalize by eye width (not changing eyelid height).
    for column, a, b, pairs in [
        (6, 362, 263, [(385, 380), (387, 373)]),
        (7, 33, 133, [(160, 144), (158, 153)]),
    ]:
        axis = pixels[b]-pixels[a]
        eye_width = np.linalg.norm(axis)
        if eye_width >= 12:
            vertical = np.array([-axis[1], axis[0]])/eye_width
            full[column] = np.mean([abs(np.dot(pixels[l]-pixels[h], vertical))
                                    for h, l in pairs])/eye_width
    angles = pose_angles(pose)
    if angles is not None:
        full[8:] = angles
    return full


def select_live(full, scheme):
    selected = np.asarray(full)[SCHEMES[scheme][1]]
    return selected if np.isfinite(selected).all() else None


def training_selection(store, scheme, common_only=False):
    if scheme not in SCHEMES:
        raise ValueError('Unknown feature scheme')
    if hasattr(store,'select_training'):
        return store.select_training(scheme,common_only)
    document = store.read()
    groups = {'READING': [], 'TARGET': []}
    report = dict(eligible_reading=0, eligible_target=0, excluded=0, candidates=0,
                  legacy_incompatible=0, source_batches=[])
    for batch in document['batches']:
        if not batch.get('active', True):
            continue
        rows = np.asarray(batch['samples'], dtype=float)
        report['candidates'] += len(rows)
        if batch.get('packet'):
            store._check_packet_reference(batch)
            manifest_path = (store.path.parent/batch['packet']['manifest']).resolve()
            manifest, arrays = read_packet(manifest_path.parent)
            mask = arrays['feature_valid']
            if not np.allclose(rows, arrays['features6'][mask], atol=2e-6, rtol=2e-5):
                raise ValueError(f'Index/packet features differ: {batch["id"]}')
            # Keep existing six values exact. Additional columns are recomputed.
            full = np.asarray([expanded_features(
                arrays['landmarks'][i], *arrays['image_size'][i], arrays['pose'][i],
                store.context['min_open'], base=arrays['features6'][i])
                for i in np.flatnonzero(mask)])
        else:
            full = np.full((len(rows), 10), np.nan)
            full[:, :6] = rows
        selected = full[:, SCHEMES[scheme][1]]
        valid = np.isfinite(full if common_only else selected).all(axis=1)
        groups[batch['label']].extend(selected[valid].tolist())
        report['excluded'] += int((~valid).sum())
        if not batch.get('packet'):
            report['legacy_incompatible'] += int((~valid).sum())
        report['source_batches'].append({'id': batch['id'], 'label': batch['label'],
                                         'used': int(valid.sum()),
                                         'samples_sha256': batch.get('packet', {}).get('samples_sha256')})
    report['eligible_reading'] = len(groups['READING'])
    report['eligible_target'] = len(groups['TARGET'])
    report['feature_names'] = [NAMES[i] for i in SCHEMES[scheme][1]]
    return groups, report


class FeatureModel:
    def __init__(self, scheme, classifier, metadata):
        self.scheme, self.classifier, self.metadata = scheme, classifier, metadata

    @classmethod
    def train(cls, store, scheme, common_only=False):
        groups, report = training_selection(store, scheme, common_only)
        classifier = Calibration()
        classifier.samples = groups
        classifier.fit()
        metadata=dict(
            schema_version=1, feature_version=FEATURE_VERSION,
            classifier='nearest_centroid_v1', scheme=scheme,
            feature_names=report['feature_names'], context=store.context,
            profile=store.profile_details(), common_only=common_only,
            created_at=datetime.now(timezone.utc).isoformat(), selection=report,
            source_index_sha256=hashlib.sha256(store.path.read_bytes()).hexdigest())
        if hasattr(store,'model_provenance'):metadata['dataset']=store.model_provenance()
        return cls(scheme,classifier,metadata)

    def diagnose(self, full, feature_reason='OK'):
        selected = select_live(full, self.scheme)
        if selected is None:
            return 'UNKNOWN', None, feature_reason if feature_reason != 'OK' else 'EXTRA_FEATURE_MISSING'
        return self.classifier.diagnose(selected)

    def to_document(self):
        """Self-contained numeric snapshot; no training or account mutation."""
        scale, centers, radii = self.classifier.model
        return {**self.metadata, 'scale': np.asarray(scale).tolist(),
                'centers': np.asarray(centers).tolist(), 'radii': list(radii)}

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self.to_document()
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             suffix='.tmp', delete=False) as file:
                temporary = Path(file.name)
                json.dump(data, file, indent=2, ensure_ascii=False, allow_nan=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    @classmethod
    def load(cls, path, store):
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        scheme = data.get('scheme')
        if (data.get('schema_version') != 1 or data.get('feature_version') != FEATURE_VERSION
                or data.get('classifier') != 'nearest_centroid_v1' or scheme not in SCHEMES):
            raise ValueError('Unsupported model format')
        if data['feature_names'] != [NAMES[i] for i in SCHEMES[scheme][1]]:
            raise ValueError('Feature order/version mismatch')
        dataset=data.get('dataset')
        portable=bool(dataset) and not hasattr(store,'model_provenance')
        if dataset:
            from bundle_format import canonical,sha
            manifest=dataset.get('manifest',{})
            if (manifest.get('format')!='srtp_dataset' or manifest.get('schema_version')!=1
                    or sha(canonical(manifest))!=dataset.get('sha256')
                    or data.get('source_index_sha256')!=dataset.get('sha256')
                    or manifest.get('context')!=data['context']
                    or manifest.get('id')!=data['profile'].get('dataset_id')):
                raise ValueError('联合模型训练来源记录无效')
        if portable:
            from datasets import COMPAT
            if (any(data['context'].get(k)!=store.context.get(k) for k in COMPAT)
                    or store.profile_details().get('glasses')!=dataset['manifest'].get('glasses')):
                raise ValueError('联合模型与当前眼镜状态、MediaPipe模型或特征设置不兼容')
        else:
            if data['context'] != store.context or data['profile'] != store.profile_details():
                raise ValueError('Model belongs to a different profile/camera context')
            if (not store.path.exists() or data.get('source_index_sha256') !=
                    hashlib.sha256(store.path.read_bytes()).hexdigest()):
                raise ValueError('Training index changed since model creation; please retrain')
            if hasattr(store,'verify'):store.verify()
        count = len(SCHEMES[scheme][1])
        scale, centers, radii = [np.asarray(data[k], dtype=float) for k in ('scale', 'centers', 'radii')]
        if (scale.shape != (count,) or centers.shape != (2, count) or radii.shape != (2,)
                or not all(np.isfinite(a).all() for a in (scale, centers, radii))
                or (scale <= 0).any() or (radii <= 0).any()):
            raise ValueError('Invalid model parameters')
        classifier = Calibration()
        classifier.model = scale, centers, radii
        return cls(scheme, classifier, data)
