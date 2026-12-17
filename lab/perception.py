"""Feature extraction and explainable calibration baseline."""
import numpy as np

REASONS = {
    'NO_FACE': 'No face detected',
    'MULTIPLE_FACES': 'More than one face; do not select a person automatically',
    'MISSING_LANDMARKS': 'Incomplete iris/eye landmarks',
    'EYE_TOO_SMALL': 'Eye too small in image; move closer/check focus',
    'EYE_CLOSED': 'Eye openness below threshold; blink/squint/occlusion possible',
    'FACE_TOO_SMALL': 'Eye-center separation too small',
    'INVALID_FEATURES': 'Non-finite landmark/features',
    'NOT_TRAINED': 'No fitted classifier',
    'OUT_OF_RANGE': 'Outside the calibration class radius',
    'AMBIGUOUS': 'Distances to the two classes are too similar',
    'OK': 'Classification accepted',
}


class Calibration:
    def __init__(self):
        self.samples = {'READING': [], 'TARGET': []}
        self.model = None
        self.fit_reason = 'Need at least 30 samples per class; press R/T then F'

    def fit(self):
        self.model = None
        if any(len(self.samples[k]) < 30 for k in ('READING', 'TARGET')):
            self.fit_reason = 'Need at least 30 valid frames for EACH class'
            raise ValueError(self.fit_reason)
        groups = [np.asarray(self.samples[k], dtype=float) for k in ('READING', 'TARGET')]
        scale = np.maximum(np.std(np.vstack(groups), axis=0), 0.025)
        centers = [np.mean(g / scale, axis=0) for g in groups]
        radii = [max(0.5, float(np.quantile(
            np.linalg.norm(g / scale - c, axis=1), 0.95)) * 1.5)
            for g, c in zip(groups, centers)]
        if np.linalg.norm(centers[0] - centers[1]) < 1.0:
            self.fit_reason = 'Classes too similar; improve calibration/marker placement'
            raise ValueError(self.fit_reason)
        self.model = scale, centers, radii
        self.fit_reason = ''

    def diagnose(self, features, feature_reason='OK'):
        if features is None:
            return 'UNKNOWN', None, feature_reason if feature_reason != 'OK' else 'INVALID_FEATURES'
        arr = np.asarray(features, dtype=float)
        if arr.size == 0 or not np.isfinite(arr).all():
            return 'UNKNOWN', None, feature_reason if feature_reason != 'OK' else 'INVALID_FEATURES'
        if self.model is None:
            return 'UNKNOWN', None, 'NOT_TRAINED'
        scale, centers, radii = self.model
        distances = [float(np.linalg.norm(arr / scale - c)) for c in centers]
        if not all(np.isfinite(d) for d in distances):
            return 'UNKNOWN', None, 'INVALID_FEATURES'
        best = int(np.argmin(distances))
        if distances[best] > radii[best]:
            return 'UNKNOWN', distances, 'OUT_OF_RANGE'
        if distances[1-best] - distances[best] < .6:
            return 'UNKNOWN', distances, 'AMBIGUOUS'
        return ('READING', 'TARGET')[best], distances, 'OK'

    def predict(self, features):
        label, distances, _ = self.diagnose(features)
        return label, distances


def feature_report(landmarks, width, height, min_open):
    if len(landmarks) < 478:
        return None, 'MISSING_LANDMARKS'
    points = np.array([(p.x * width, p.y * height) for p in landmarks])
    if not np.isfinite(points).all():
        return None, 'INVALID_FEATURES'
    features = []
    for a, b, upper, lower, iris in [
        (33, 133, 159, 145, 468), (362, 263, 386, 374, 473)
    ]:
        axis = points[b] - points[a]
        eye_width = float(np.linalg.norm(axis))
        if eye_width < 12:
            return None, 'EYE_TOO_SMALL'
        axis /= eye_width
        vertical = np.array([-axis[1], axis[0]])
        openness = abs(float(np.dot(points[lower] - points[upper], vertical))) / eye_width
        if openness < min_open:
            return None, 'EYE_CLOSED'
        offset = points[iris] - (points[a] + points[b]) / 2
        features.extend([np.dot(offset, axis) / eye_width,
                         np.dot(offset, vertical) / eye_width])
    left, right = (points[33] + points[133])/2, (points[362] + points[263])/2
    distance = float(np.linalg.norm(right - left))
    if distance < 24:
        return None, 'FACE_TOO_SMALL'
    nose = (points[1] - (left + right)/2) / distance
    features.extend([nose[0], nose[1]])
    result = np.asarray(features)
    return (result, 'OK') if np.isfinite(result).all() else (None, 'INVALID_FEATURES')


def extract_features(landmarks, width, height, min_open):
    return feature_report(landmarks, width, height, min_open)[0]


def analyze_faces(faces, width, height, min_open):
    if not faces:
        return None, 'NO_FACE'
    if len(faces) != 1:
        return None, 'MULTIPLE_FACES'
    return feature_report(faces[0], width, height, min_open)
