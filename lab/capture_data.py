"""v0.4 labeled capture packets. No images, no hardware, no network."""
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
from perception import feature_report
from training_data import FEATURES, LABELS

APP_VERSION = '0.4'


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def make_frame(result, features, reason, width, height, elapsed, timestamp_ms):
    faces = result.face_landmarks
    landmarks = np.full((478, 3), np.nan, dtype=np.float32)
    landmark_valid = False
    if len(faces) == 1 and len(faces[0]) == 478:
        points = np.asarray([(p.x, p.y, p.z) for p in faces[0]], dtype=np.float32)
        if np.isfinite(points).all():
            landmarks = points
            landmark_valid = True
    pose = np.full((4, 4), np.nan, dtype=np.float32)
    matrices = getattr(result, 'facial_transformation_matrixes', None)
    if len(faces) == 1 and matrices is not None and len(matrices) == 1:
        matrix = np.asarray(matrices[0], dtype=np.float32)
        if matrix.shape == (4, 4) and np.isfinite(matrix).all():
            pose = matrix.copy()
    feature_valid = features is not None
    return dict(landmarks=landmarks, landmarks_valid=landmark_valid,
                pose=pose, pose_valid=bool(np.isfinite(pose).all()),
                features6=np.asarray(features, dtype=np.float64).copy() if feature_valid
                    else np.full(6, np.nan),
                feature_valid=feature_valid, reason=reason,
                image_size=(width, height), face_count=len(faces),
                elapsed_s=elapsed, timestamp_ms=timestamp_ms, frame_utc=utc_now())


def pack_frames(frames):
    if not frames or len(frames) > 10000:
        raise ValueError('Capture needs 1..10000 frames')
    types = {'landmarks': np.float32, 'landmarks_valid': bool, 'pose': np.float32,
             'pose_valid': bool, 'features6': np.float64, 'feature_valid': bool,
             'reason': 'U32', 'image_size': np.int32, 'face_count': np.int32,
             'elapsed_s': np.float64, 'timestamp_ms': np.int64, 'frame_utc': 'U40'}
    return {key: np.asarray([f[key] for f in frames], dtype=dtype)
            for key, dtype in types.items()}


def validate_arrays(arrays):
    if 'elapsed_s' not in arrays or arrays['elapsed_s'].ndim != 1:
        raise ValueError('Missing/invalid frame times')
    count = len(arrays['elapsed_s'])
    if not 1 <= count <= 10000:
        raise ValueError('Invalid frame count')
    shapes = {'landmarks': (count, 478, 3), 'landmarks_valid': (count,),
              'pose': (count, 4, 4), 'pose_valid': (count,), 'features6': (count, 6),
              'feature_valid': (count,), 'reason': (count,), 'image_size': (count, 2),
              'face_count': (count,), 'timestamp_ms': (count,), 'frame_utc': (count,)}
    for key, shape in shapes.items():
        if key not in arrays or arrays[key].shape != shape:
            raise ValueError(f'Invalid array: {key}')
    for key in ('landmarks_valid', 'feature_valid', 'pose_valid'):
        if arrays[key].dtype != np.dtype(bool):
            raise ValueError(f'Invalid validity mask: {key}')
    for key in ('elapsed_s', 'timestamp_ms'):
        if not np.isfinite(arrays[key]).all() or (np.diff(arrays[key]) <= 0).any():
            raise ValueError(f'Times must be finite and strictly increasing: {key}')
    if (arrays['image_size'] <= 0).any() or (arrays['face_count'] < 0).any():
        raise ValueError('Invalid image dimensions/face count')
    for data, mask in [('landmarks', 'landmarks_valid'), ('pose', 'pose_valid'),
                       ('features6', 'feature_valid')]:
        if not np.isfinite(arrays[data][arrays[mask]]).all():
            raise ValueError(f'Non-finite valid {data}')
        if not np.isnan(arrays[data][~arrays[mask]]).all():
            raise ValueError(f'Missing {data} must be explicit NaN')
    if (arrays['landmarks_valid'] & (arrays['face_count'] != 1)).any():
        raise ValueError('Landmarks require exactly one face')
    if (arrays['feature_valid'] & ~arrays['landmarks_valid']).any():
        raise ValueError('Valid features require saved landmarks')
    if not np.array_equal(arrays['feature_valid'], arrays['reason'] == 'OK'):
        raise ValueError('Feature validity/reason mismatch')
    return count


def read_packet(directory):
    directory = Path(directory)
    manifest = json.loads((directory/'manifest.json').read_text(encoding='utf-8'))
    if (manifest.get('schema_version') != 1 or manifest.get('feature_names') != FEATURES
            or manifest.get('label') not in LABELS or manifest.get('purpose') != 'training'):
        raise ValueError('Unsupported capture manifest')
    path = directory/'samples.npz'
    if path.stat().st_size > 128*1024*1024:
        raise ValueError('Packet exceeds local reader size limit')
    if hashlib.sha256(path.read_bytes()).hexdigest() != manifest.get('samples_sha256'):
        raise ValueError('Packet checksum mismatch')
    with np.load(path, allow_pickle=False) as archive:
        arrays = {key: archive[key] for key in archive.files}
    count = validate_arrays(arrays)
    if count != manifest['frame_count'] or int(arrays['feature_valid'].sum()) != manifest['valid_frames']:
        raise ValueError('Manifest frame counts mismatch')
    return manifest, arrays


def recompute_features(manifest, arrays):
    """Replay v1 feature extraction from saved coordinates (not images)."""
    if manifest['context'].get('feature_version') != 1:
        raise ValueError('Unsupported feature computation version')
    rows, reasons = [], []
    for i, points in enumerate(arrays['landmarks']):
        if not arrays['landmarks_valid'][i]:
            rows.append(np.full(6, np.nan))
            reasons.append(str(arrays['reason'][i]))
            continue
        width, height = arrays['image_size'][i]
        marks = [SimpleNamespace(x=float(p[0]), y=float(p[1]), z=float(p[2])) for p in points]
        features, reason = feature_report(marks, width, height, manifest['context']['min_open'])
        rows.append(features if features is not None else np.full(6, np.nan))
        reasons.append(reason)
    return np.asarray(rows), reasons


def verify_packet(directory):
    manifest, arrays = read_packet(directory)
    replay, reasons = recompute_features(manifest, arrays)
    mask = arrays['feature_valid']
    if not np.array_equal(np.isfinite(replay).all(axis=1), mask):
        raise ValueError('Replayed feature-valid mask differs; threshold-boundary or data mismatch')
    if not np.allclose(replay[mask], arrays['features6'][mask], atol=2e-6, rtol=2e-5):
        raise ValueError('Replayed features differ')
    if reasons != arrays['reason'].tolist():
        raise ValueError('Replayed validity reasons differ')
    return {'batch_id': manifest['batch_id'], 'frames': manifest['frame_count'],
            'valid_frames': manifest['valid_frames'], 'replay': 'passed'}


def save_capture(store, label, frames, session_id, capture_started_at, notes='', *, app_version=None,prepare_seconds=1,sample_seconds=3,score_position=''):
    """Background worker: packet first, then atomic training-index update.

    On index failure the completed packet remains recoverable. Incomplete writes
    remain .staging_* and are never referenced by the training index.
    """
    if label not in LABELS:
        raise ValueError('Invalid capture label')
    if type(prepare_seconds) not in (int,float) or not 1<=prepare_seconds<=10:
        raise ValueError('Invalid preparation duration')
    if type(sample_seconds) not in (int,float) or not 1<=sample_seconds<=60:
        raise ValueError('Invalid capture duration')
    if not isinstance(score_position,str) or len(score_position.strip())>40:
        raise ValueError('Invalid score position')
    score_position=score_position.strip()
    arrays = pack_frames(frames)
    count = validate_arrays(arrays)
    batch_id = uuid4().hex
    root = store.path.parent/'raw_batches'/store.path.stem
    root.mkdir(parents=True, exist_ok=True)
    staging = root/('.staging_'+batch_id)
    staging.mkdir(exist_ok=False)
    path = staging/'samples.npz'
    with path.open('wb') as file:
        np.savez_compressed(file, **arrays)
        file.flush()
        os.fsync(file.fileno())
    valid_count = int(arrays['feature_valid'].sum())
    manifest = dict(schema_version=1, app_version=app_version or APP_VERSION,
                    batch_id=batch_id, session_id=session_id, purpose='training',
                    label=label, capture_started_at=capture_started_at,
                    saved_at=utc_now(), notes=notes,
                    profile=store.profile_details(), context=store.context,
                    device={'hostname': platform.node(), 'os': platform.platform()},
                    feature_names=FEATURES, frame_count=count, valid_frames=valid_count,
                    dependencies={name: version(name) for name in
                                  ('mediapipe', 'numpy', 'opencv-contrib-python')},
                    detector_settings={'running_mode': 'VIDEO', 'num_faces': 2,
                                       'output_facial_transformation_matrixes': True},
                    collection_protocol={'name': 'manual_R_T_v1', 'prepare_seconds': prepare_seconds,
                                         'sample_seconds': sample_seconds, 'complete_rounds_only': True},
                    coordinates={'xy': 'normalized by source image width/height',
                                 'z': 'MediaPipe relative depth, NOT millimeters',
                                 'mirrored': False, 'rotation_degrees': 0,
                                 'pose': 'MediaPipe canonical-to-observed 4x4, no angle conversion'},
                    timing={'elapsed_s': 'monotonic seconds since this app session started',
                            'timestamp_ms': 'strictly increasing MediaPipe input timestamp',
                            'frame_utc': 'device wall clock, not server receive time'},
                    samples_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    if score_position:
        manifest['score_position']=score_position
    with (staging/'manifest.json').open('w', encoding='utf-8') as file:
        json.dump(manifest, file, indent=2, ensure_ascii=False, allow_nan=False)
        file.flush()
        os.fsync(file.fileno())
    # Structural readback before publishing a completed directory.
    read_packet(staging)
    final = root/batch_id
    staging.rename(final)
    indexed = False
    if valid_count:
        reference = {'format': 'capture_packet_v1',
                     'manifest': (final/'manifest.json').relative_to(store.path.parent).as_posix(),
                     'samples_sha256': manifest['samples_sha256']}
        try:
            store.append_batch(label, arrays['features6'][arrays['feature_valid']].tolist(),
                               batch_id=batch_id, packet=reference,
                               captured_at=capture_started_at,score_position=score_position)
        except (OSError, ValueError) as error:
            raise RuntimeError(f'Packet saved at {final}; training index NOT updated: {error}') from error
        indexed = True
    return dict(batch_id=batch_id, packet=str(final), frames=count,
                valid_frames=valid_count, indexed=indexed)
