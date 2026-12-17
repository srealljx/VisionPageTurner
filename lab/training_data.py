"""Versioned, labeled calibration batches; atomic replacement, no pickle."""
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
from uuid import uuid4

FEATURES = ['iris_rx', 'iris_ry', 'iris_lx', 'iris_ly', 'nose_x', 'nose_y']
LABELS = ('READING', 'TARGET')


class TrainingStore:
    def __init__(self, path, context, profile=None):
        self.path = Path(path)
        self.context = context
        self.profile = profile or {}

    def _validate(self, document):
        if (not isinstance(document, dict) or document.get('version') != 1
                or document.get('features') != FEATURES):
            raise ValueError('Unsupported training file format/feature version')
        if document.get('context') != self.context:
            raise ValueError('Camera/model/settings mismatch; use another --training-file')
        stored_profile = document.get('profile', {})
        if not isinstance(stored_profile, dict):
            raise ValueError('Invalid profile metadata')
        for key, value in self.profile.items():
            if key in stored_profile and stored_profile[key] != value:
                raise ValueError(f'Profile {key} mismatch; choose a separate --profile')
        if not isinstance(document.get('batches'), list):
            raise ValueError('Training batches must be a list')
        deleted = document.get('deleted_batches', [])
        if not isinstance(deleted, list) or any(
                not isinstance(entry, dict) or not isinstance(entry.get('batch'), dict)
                or not isinstance(entry.get('deleted_at'), str) for entry in deleted):
            raise ValueError('Invalid local recycle bin')
        all_batches = document['batches'] + [entry['batch'] for entry in deleted]
        ids = []
        for batch in all_batches:
            if (not isinstance(batch, dict) or batch.get('label') not in LABELS
                    or not isinstance(batch.get('id'), str)
                    or not isinstance(batch.get('captured_at'), str)
                    or not isinstance(batch.get('samples'), list)
                    or not batch['samples']):
                raise ValueError('Invalid training batch')
            ids.append(batch['id'])
            if type(batch.get('active', True)) is not bool:
                raise ValueError('Batch active flag must be boolean')
            for row in batch['samples']:
                if (not isinstance(row, list) or len(row) != len(FEATURES)
                        or any(type(v) not in (int, float) or not math.isfinite(v) for v in row)):
                    raise ValueError('Training features must be six finite numbers')
        if len(ids) != len(set(ids)):
            raise ValueError('Duplicate batch IDs in active/recycled data')
        return document

    def read(self):
        if not self.path.exists():
            return {'version': 1, 'features': FEATURES.copy(),
                    'context': self.context, 'batches': []}
        with self.path.open(encoding='utf-8') as file:
            return self._validate(json.load(file))

    def load_samples(self):
        samples = {label: [] for label in LABELS}
        for batch in self.read()['batches']:
            if batch.get('active', True):
                if batch.get('packet'):
                    self._check_packet_reference(batch)
                samples[batch['label']].extend(batch['samples'])
        return samples

    def _check_packet_reference(self, batch):
        """Cheap startup link check; inspect_packet.py does full hash/replay."""
        reference = batch['packet']
        if not isinstance(reference, dict) or reference.get('format') != 'capture_packet_v1':
            raise ValueError('Unsupported packet reference')
        path = (self.path.parent/reference['manifest']).resolve()
        if not path.is_relative_to(self.path.parent.resolve()):
            raise ValueError('Packet reference escapes training directory')
        manifest = json.loads(path.read_text(encoding='utf-8'))
        if (manifest.get('schema_version') != 1 or manifest.get('batch_id') != batch['id']
                or manifest.get('label') != batch['label'] or manifest.get('context') != self.context
                or manifest.get('valid_frames') != len(batch['samples'])
                or manifest.get('samples_sha256') != reference.get('samples_sha256')
                or not (path.parent/'samples.npz').is_file()):
            raise ValueError('Missing/incompatible capture packet reference')

    def append_batch(self, label, rows, *, batch_id=None, packet=None, captured_at=None, score_position=''):
        """Commit one completed capture. Existing batches are preserved.

        Single-process use: do not open two app instances on the same file.
        """
        document = self.read()
        batch_id = batch_id or uuid4().hex
        if any(b['id'] == batch_id for b in document['batches']) or any(
                entry['batch']['id'] == batch_id for entry in document.get('deleted_batches', [])):
            raise ValueError('Duplicate batch ID')
        batch = {'id': batch_id,
                 'captured_at': captured_at or datetime.now(timezone.utc).isoformat(),
                 'label': label, 'samples': rows}
        if packet is not None:
            batch['packet'] = packet
        if score_position:
            batch['score_position'] = score_position
        document['batches'].append(batch)
        self._write(document)
        return batch['id']

    def _estimate_batch_bytes(self, batch):
        total = len(batch['samples']) * 160 + 512
        reference = batch.get('packet')
        if isinstance(reference, dict) and isinstance(reference.get('manifest'), str):
            manifest_path = self.path.parent / reference['manifest']
            for name in ('manifest.json', 'samples.npz'):
                try:
                    total += (manifest_path.parent / name).stat().st_size
                except OSError:
                    pass
        return total

    def describe(self):
        return [{'id': b['id'], 'label': b['label'], 'count': len(b['samples']),
                 'captured_at': b['captured_at'], 'active': b.get('active', True),
                 'estimated_bytes': self._estimate_batch_bytes(b)}
                 | {'packet': b.get('packet')}
                 | ({'score_position': b['score_position']} if isinstance(b.get('score_position'), str) else {})
                for b in self.read()['batches']]

    def set_active(self, batch_id, active):
        """Undo is reversible: keep samples, exclude batch from fitting."""
        return self.set_active_many([batch_id], active)

    @staticmethod
    def _selected_ids(batch_ids, available):
        requested = list(dict.fromkeys(batch_ids))
        if not requested or any(not isinstance(key, str) for key in requested):
            raise ValueError('Select at least one batch')
        if not set(requested).issubset(available):
            raise ValueError('Some selected batches no longer exist; refresh the list')
        return set(requested)

    def set_active_many(self, batch_ids, active):
        if type(active) is not bool:
            raise ValueError('Active state must be boolean')
        document = self.read()
        selected = self._selected_ids(batch_ids, {b['id'] for b in document['batches']})
        for batch in document['batches']:
            if batch['id'] in selected:
                batch['active'] = active
        self._write(document)

    def delete_many(self, batch_ids):
        """Atomic logical deletion. Original rows/packet files stay recoverable.

        The local recycle bin is part of this index. This does not free disk space.
        """
        document = self.read()
        selected = self._selected_ids(batch_ids, {b['id'] for b in document['batches']})
        deleted_at = datetime.now(timezone.utc).isoformat()
        trash = document.setdefault('deleted_batches', [])
        trash.extend({'batch': batch, 'deleted_at': deleted_at}
                     for batch in document['batches'] if batch['id'] in selected)
        document['batches'] = [batch for batch in document['batches'] if batch['id'] not in selected]
        self._write(document)

    def describe_deleted(self):
        return [{'id': entry['batch']['id'], 'label': entry['batch']['label'],
                 'count': len(entry['batch']['samples']), 'deleted_at': entry['deleted_at']}
                for entry in self.read().get('deleted_batches', [])]

    def restore_deleted_many(self, batch_ids):
        document = self.read()
        entries = document.get('deleted_batches', [])
        selected = self._selected_ids(batch_ids, {e['batch']['id'] for e in entries})
        restored = [e['batch'] for e in entries if e['batch']['id'] in selected]
        for batch in restored:
            if batch.get('packet'):
                self._check_packet_reference(batch)
        document['batches'].extend(restored)
        document['deleted_batches'] = [e for e in entries if e['batch']['id'] not in selected]
        self._write(document)

    def profile_details(self):
        return {**self.read().get('profile', {}), **self.profile}

    def _write(self, document):
        document['profile'] = {**document.get('profile', {}), **self.profile}
        self._validate(document)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8',
                                             dir=self.path.parent, delete=False,
                                             suffix='.tmp') as file:
                temporary = Path(file.name)
                json.dump(document, file, ensure_ascii=False, indent=2, allow_nan=False)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
