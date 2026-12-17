"""Opt-in local shape candidates. Never substitute them into production inference."""
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from geometry_calibration import parameters
from geometry_shape import BOUNDS, ShapeFit, basis
from head_geometry import IDS, META_SHA, TASK, template

SCHEMA = 'srtp.geometry.shape.v1'
DIMENSIONS = {'three': 3, 'eight': 8}


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False,
                             separators=(',', ':')).encode()).hexdigest()


def configuration(profile, index, size):
    k, d = parameters(profile, index, size)
    return digest(dict(camera=profile['schema'], index=index, size=list(size),
                       K=k.tolist(), D=d.tolist(), mirrored=False, rotation=0,
                       ids=IDS, template=META_SHA, model=sha256(TASK.read_bytes()).hexdigest(),
                       basis='outer-canthi-v1'))


def export_candidates(fits, report):
    if report['source'] != 'calibrated':
        return None
    models = {key: dict(coefficients=fit.coefficients.tolist(), usable=fit.usable,
                        paired=report[key]['paired'], median_px=report[key]['median_px'])
              for key, fit in fits.items() if report[key]['preferred']}
    if not models:
        return None
    data = dict(schema=SCHEMA, configuration=report['configuration'], models=models)
    return dict(data, checksum=digest(data))


def write_new(path, data):
    content = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2)
    with Path(path).with_suffix('.json').open('x', encoding='utf8') as fp:
        fp.write(content)


def load_candidates(path, profile, index):
    path = Path(path)
    if path.stat().st_size > 16384:
        raise ValueError('个人参数文件过大')
    data = json.loads(path.read_text(encoding='utf8'))
    validate(data, profile, index, profile['size'] if profile else ())
    return data


def validate(data, profile, index, size):
    expected = configuration(profile, index, size)
    if not isinstance(data, dict) or data.get('schema') != SCHEMA:
        raise ValueError('需要支持的个人参数文件，不能用汇总或内参文件代替')
    if data.get('configuration') != expected:
        raise ValueError('机号、内参、分辨率或模型不一致，请重新采集')
    try:
        models = data['models']
        if (set(data) != {'schema','configuration','models','checksum'}
                or digest({k:v for k,v in data.items() if k != 'checksum'}) != data['checksum']
                or not isinstance(models,dict) or not models or not models.keys() <= DIMENSIONS.keys()):
            raise ValueError
        base = template()
        result = {}
        for key,item in models.items():
            n = DIMENSIONS[key]
            values = item['coefficients']
            old,new = item['median_px']
            if (set(item) != {'coefficients','usable','paired','median_px'}
                    or not isinstance(values,list) or len(values) != n
                    or any(type(v) not in (int,float) for v in [*values,old,new])
                    or type(item['usable']) is not int or not 12 <= item['usable'] <= 16
                    or type(item['paired']) is not int or not 7 <= item['paired'] <= 8
                    or not 0 <= new < .9*old or old-new <= .10):
                raise ValueError
            coeff = np.asarray(values,float)
            if not np.isfinite(coeff).all() or np.any(abs(coeff) > BOUNDS[:n]):
                raise ValueError
            points = base + basis(base, n == 8) @ coeff
            result[key] = ShapeFit(points, coeff, item['usable'], 16)
        return result
    except (TypeError, KeyError, ValueError, OverflowError):
        raise ValueError('个人参数损坏或不符合研究范围，请改用原始文件') from None
