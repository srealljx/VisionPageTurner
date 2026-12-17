"""Private two-point candidates. Loading always requires new A and B holds."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from geometry_profile import digest
from geometry_selection import select
from geometry_two_point import Model
from head_geometry import TASK

SCHEMA = 'srtp.geometry.two-point.v1'


def context(index,size,profile,focal):
    choice = select(size,index,profile,focal)
    return dict(index=index,size=list(size),source=choice.source,
                camera=digest([choice.k.tolist(),None if choice.d is None else choice.d.tolist()]),
                solver='regional-v1',axes='unmirrored-head-xy-iris-down-right-v1',
                detector=sha256(TASK.read_bytes()).hexdigest())


def candidate(session,config):
    if session.stage!='test' or len(session.validation)!=2:
        raise ValueError('必须先通过两次复验')
    m = session.model
    data = dict(schema=SCHEMA,session=uuid4().hex,verified=datetime.now(timezone.utc).isoformat(),
                context=config,reading=list(m.reading),target=list(m.target),
                radii=list(m.radii),checks=list(session.validation))
    return dict(data,checksum=digest(data))


def read(path):
    path = Path(path)
    if path.stat().st_size > 16384:
        raise ValueError('参数文件过大')
    data = json.loads(path.read_text(encoding='utf8'))
    if not isinstance(data,dict) or data.get('schema')!=SCHEMA:
        raise ValueError('请选择双点校准参数文件')
    return data


def restore(data,config):
    try:
        if (not isinstance(data,dict) or data.get('schema')!=SCHEMA or
                set(data)!={'schema','session','verified','context','reading','target','radii','checks','checksum'}
                or digest({k:v for k,v in data.items() if k!='checksum'})!=data['checksum']):
            raise ValueError
        for key,n in [('reading',4),('target',4),('radii',2),('checks',2)]:
            a = data[key]
            if not isinstance(a,list) or len(a)!=n or any(type(v) not in (int,float) for v in a):
                raise ValueError
        if not all(.8 <= q <= 1 for q in data['checks']):
            raise ValueError
        model = Model(*(tuple(data[k]) for k in ('reading','target','radii')))
        model.check()
    except (KeyError,TypeError,ValueError,OverflowError,RecursionError):
        raise ValueError('双点文件损坏或参数无效') from None
    if data['context']!=config:
        raise ValueError('相机、内参、分辨率或模型变化，请重新校准')
    return model
