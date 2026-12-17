"""Portable bundle validation; standard library only, also deployed server-side."""
import ast
import hashlib
from io import BytesIO
import json
import math
import re
import struct
import sys
import zipfile

MAX_UPLOAD=32*1024*1024
MAX_EXPANDED=128*1024*1024
FEATURES=['iris_rx','iris_ry','iris_lx','iris_ly','nose_x','nose_y']
ID=re.compile(r'^[a-f0-9]{32}$')


def canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode('utf-8')


def sha(value):return hashlib.sha256(value).hexdigest()


def strict_json(raw):
    def pairs(items):
        result={}
        for key,value in items:
            if key in result:raise ValueError('Duplicate JSON key')
            result[key]=value
        return result
    def invalid(value):raise ValueError('Nonfinite JSON number')
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=invalid)


def zip_members(archive,max_files=602):
    infos=archive.infolist()
    names=[info.filename for info in infos]
    if not infos or len(infos)>max_files or len(names)!=len(set(names)):
        raise ValueError('Invalid archive member count or duplicate path')
    total=0
    for info in infos:
        name=info.filename
        if (not name or len(name)>200 or name.startswith('/') or '\\' in name
                or any(part in ('','.','..') for part in name.split('/'))
                or info.is_dir() or info.flag_bits&1 or (info.external_attr>>16)&0o170000==0o120000):
            raise ValueError('Unsafe archive member')
        total+=info.file_size
        if total>MAX_EXPANDED:raise ValueError('Expanded archive too large')
    return set(names)


def npy(raw):
    if raw[:6]!=b'\x93NUMPY' or raw[6:8] not in (b'\x01\x00',b'\x02\x00',b'\x03\x00'):
        raise ValueError('Unsupported NPY')
    sizebytes=2 if raw[6]==1 else 4
    start=8+sizebytes
    size=int.from_bytes(raw[8:start],'little')
    if size>16384 or start+size>len(raw):raise ValueError('Invalid NPY header')
    header=ast.literal_eval(raw[start:start+size].decode('utf-8' if raw[6]==3 else 'latin1'))
    if not isinstance(header,dict):raise ValueError('Invalid NPY header')
    shape=header.get('shape');dtype=header.get('descr')
    if (not isinstance(shape,tuple) or any(type(n) is not int or n<0 or n>10000 for n in shape)
            or len(shape)>3 or header.get('fortran_order') is not False
            or not isinstance(dtype,str) or not re.fullmatch(r'[<|=]([fiuUb])([0-9]{1,3})',dtype)):
        raise ValueError('Unsafe array shape/dtype')
    width=int(dtype[2:])*(4 if dtype[1]=='U' else 1)
    body=raw[start+size:]
    if len(body)!=math.prod(shape)*width:raise ValueError('Array payload length mismatch')
    return shape,dtype,body


def validate_npz(raw,count,rows):
    shapes={'landmarks':(count,478,3),'pose':(count,4,4),'features6':(count,6),
            'image_size':(count,2),'face_count':(count,),'elapsed_s':(count,),
            'timestamp_ms':(count,),'frame_utc':(count,),'reason':(count,),
            'landmarks_valid':(count,),'pose_valid':(count,),'feature_valid':(count,)}
    arrays={}
    with zipfile.ZipFile(BytesIO(raw)) as archive:
        if zip_members(archive,12)!={name+'.npy' for name in shapes}:raise ValueError('NPZ fields mismatch')
        for name,shape in shapes.items():
            actual,dtype,body=npy(archive.read(name+'.npy'))
            if actual!=shape:raise ValueError('NPZ shape mismatch')
            kind=dtype[1:]
            expected=('f4' if name in ('landmarks','pose') else
                      'f8' if name in ('features6','elapsed_s') else
                      'i4' if name in ('image_size','face_count') else
                      'i8' if name=='timestamp_ms' else
                      'b1' if name.endswith('_valid') else None)
            if expected and kind!=expected:raise ValueError('NPZ dtype mismatch')
            if expected is None and not re.fullmatch(r'U[1-9][0-9]{0,2}',kind):raise ValueError('NPZ text dtype mismatch')
            arrays[name]=(dtype,body)
    mask=arrays['feature_valid'][1]
    if any(value not in (0,1) for value in mask) or sum(mask)!=len(rows):raise ValueError('Valid-frame count mismatch')
    featurebytes=arrays['features6'][1];validrows=[]
    for i,valid in enumerate(mask):
        if valid:validrows.append(list(struct.unpack_from('<6d',featurebytes,i*48)))
    if validrows!=rows:raise ValueError('Indexed samples differ from raw feature rows')
    for name,mask_name,width,code in (('landmarks','landmarks_valid',478*3,'f'),
                                      ('pose','pose_valid',16,'f'),('features6','feature_valid',6,'d')):
        validity=arrays[mask_name][1]
        if any(v not in (0,1) for v in validity):raise ValueError('Invalid boolean mask')
        values=struct.iter_unpack('<'+code,arrays[name][1])
        for valid in validity:
            for _ in range(width):
                value=next(values)[0]
                if (valid and not math.isfinite(value)) or (not valid and not math.isnan(value)):
                    raise ValueError('Raw validity mask/value mismatch')
    previous=None
    for name,code in (('elapsed_s','d'),('timestamp_ms','q')):
        previous=None
        for (value,) in struct.iter_unpack('<'+code,arrays[name][1]):
            if not math.isfinite(value) or (previous is not None and value<=previous):raise ValueError('Invalid frame timing')
            previous=value
    if any(v<=0 for (v,) in struct.iter_unpack('<i',arrays['image_size'][1])):raise ValueError('Invalid image size')
    faces=[v for (v,) in struct.iter_unpack('<i',arrays['face_count'][1])]
    reason_width=int(arrays['reason'][0][2:])*4
    reasons=arrays['reason'][1]
    for i,(valid,landmark,face_count) in enumerate(zip(mask,arrays['landmarks_valid'][1],faces)):
        reason=reasons[i*reason_width:(i+1)*reason_width].decode('utf-32-le').rstrip('\x00')
        if face_count<0 or (landmark and face_count!=1) or (valid and not landmark) or bool(valid)!=(reason=='OK'):
            raise ValueError('Invalid face/feature quality flags')


def batch_fingerprint(batch,source,files):
    content={key:value for key,value in batch.items() if key not in ('active','packet')}
    reference=batch.get('packet')
    if reference:
        content['raw_manifest_sha256']=sha(files[reference['manifest']])
        content['raw_samples_sha256']=reference['samples_sha256']
    return sha(canonical({'source':source,'batch':content}))


def validate_bundle(path):
    from pathlib import Path
    path=Path(path)
    if not 0<path.stat().st_size<=MAX_UPLOAD:raise ValueError('Bundle size limit exceeded')
    with zipfile.ZipFile(path) as archive:
        names=zip_members(archive)
        if not {'submission.json','training.json'}<=names:raise ValueError('Missing bundle metadata')
        meta=strict_json(archive.read('submission.json'))
        if (meta.get('format')!='srtp_bundle' or meta.get('schema_version')!=1
                or not isinstance(meta.get('bundle_id'),str) or not ID.fullmatch(meta['bundle_id'])
                or not isinstance(meta.get('notes'),str) or len(meta['notes'])>2000
                or not isinstance(meta.get('created_at'),str) or len(meta['created_at'])>64):
            raise ValueError('Unsupported bundle metadata')
        hashes=meta.get('files')
        if not isinstance(hashes,dict) or set(hashes)!=names-{'submission.json'}:raise ValueError('File manifest mismatch')
        files={name:archive.read(name) for name in hashes}
        if any(sha(raw)!=hashes[name] for name,raw in files.items()):raise ValueError('Bundle checksum mismatch')
    doc=strict_json(files['training.json'])
    source={'context':doc.get('context'),'profile':doc.get('profile')}
    context=source['context'];profile=source['profile']
    if (doc.get('version')!=1 or doc.get('features')!=FEATURES or not isinstance(context,dict)
            or context.get('feature_version')!=1 or type(context.get('camera_index')) is not int
            or context['camera_index']<0 or type(context.get('min_open')) not in (float,int)
            or not 0<context['min_open']<1 or not isinstance(context.get('model_sha256'),str)
            or not re.fullmatch(r'[a-f0-9]{64}',context['model_sha256']) or not isinstance(profile,dict)
            or not isinstance(profile.get('name'),str) or len(canonical(profile))>8192):
        raise ValueError('Invalid source profile/context')
    batches=doc.get('batches')
    if not isinstance(batches,list) or not 1<=len(batches)<=200 or doc.get('deleted_batches'):
        raise ValueError('Invalid batch count or recycled data')
    ids=set();expected={'training.json'};summary=[]
    for batch in batches:
        bid=batch.get('id')
        if not isinstance(bid,str) or not ID.fullmatch(bid) or bid in ids:raise ValueError('Invalid or duplicate batch ID')
        ids.add(bid)
        rows=batch.get('samples')
        if (batch.get('label') not in ('READING','TARGET') or type(batch.get('active',True)) is not bool
                or not isinstance(batch.get('captured_at'),str) or len(batch['captured_at'])>64
                or not isinstance(rows,list) or not 1<=len(rows)<=10000
                or any(not isinstance(row,list) or len(row)!=6 or any(
                    type(v) not in (int,float) or not math.isfinite(v) for v in row) for row in rows)):
            raise ValueError('Invalid training rows')
        reference=batch.get('packet')
        if reference:
            manifest_path=f'raw/{bid}/manifest.json';sample_path=f'raw/{bid}/samples.npz'
            expected.update((manifest_path,sample_path))
            if reference.get('format')!='capture_packet_v1' or reference.get('manifest')!=manifest_path:
                raise ValueError('Invalid packet reference')
            manifest=strict_json(files[manifest_path]);raw=files[sample_path]
            if (manifest.get('schema_version')!=1 or manifest.get('batch_id')!=bid
                    or manifest.get('context')!=context or manifest.get('profile')!=profile
                    or manifest.get('label')!=batch['label'] or manifest.get('purpose')!='training'
                    or manifest.get('valid_frames')!=len(rows) or type(manifest.get('frame_count')) is not int
                    or not len(rows)<=manifest['frame_count']<=10000
                    or manifest.get('samples_sha256')!=sha(raw) or reference.get('samples_sha256')!=sha(raw)):
                raise ValueError('Raw packet metadata mismatch')
            validate_npz(raw,manifest['frame_count'],rows)
        summary.append({'id':bid,'label':batch['label'],'count':len(rows),
                        'sha256':batch_fingerprint(batch,source,files)})
    if set(files)!=expected:raise ValueError('Unexpected bundle files')
    return {'bundle_id':meta['bundle_id'],'notes':meta['notes'],'created_at':meta['created_at'],
            'source':source,'batches':summary,'sha256':sha(path.read_bytes()),
            'document':doc,'files':files,'metadata':meta}


if __name__=='__main__':
    try:
        result=validate_bundle(sys.argv[1])
        print(json.dumps({k:v for k,v in result.items() if k not in ('document','files','metadata')},ensure_ascii=False,allow_nan=False))
    except Exception:
        print(json.dumps({'error':'Invalid or incompatible SRTP data bundle'}))
        sys.exit(1)
