"""Read-only deterministic evaluation replay. Never trains or controls hardware."""
from collections import Counter
from dataclasses import dataclass
import csv
import gzip
import hashlib
import itertools
import json
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace

import numpy as np
from core import TriggerGate
from evaluation import EvaluationMetrics
from feature_models import FeatureModel, FEATURE_VERSION, SCHEMES, NAMES
from perception import Calibration

ENGINE_VERSION='replay_v1'
LABELS=('READING','TARGET','UNKNOWN')
TIMINGS=('dwell','release','cooldown','max_gap','unknown_grace')
MAX_BYTES=256*1024*1024
MAX_FRAMES=300000
MAX_WORK=10000000


class Cancelled(Exception):
    pass


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(',',':')).encode('utf-8')


def digest(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        for chunk in iter(lambda:f.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()


def strict_json(raw):
    def invalid(value):raise ValueError('JSON含非有限数值：'+value)
    def pairs(items):
        result={}
        for key,value in items:
            if key in result:raise ValueError('JSON含重复字段：'+key)
            result[key]=value
        return result
    return json.loads(raw,parse_constant=invalid,object_pairs_hook=pairs)


def number(value, name):
    if type(value) not in (int,float) or not math.isfinite(value):raise ValueError(name+'必须为有限数值')
    return float(value)


def timing(values):
    defaults=dict(dwell=.5,release=.4,cooldown=2.5,max_gap=.3,unknown_grace=0.)
    unknown=set(values)-set(defaults)
    if unknown:raise ValueError('未知触发参数：'+','.join(sorted(unknown)))
    result={k:number(values.get(k,v),k) for k,v in defaults.items()}
    TriggerGate(**result)
    return result


def sibling(base,name):
    if not isinstance(name,str) or not name or Path(name).name!=name or '\\' in name:
        raise ValueError('记录引用文件名无效')
    target=(base.parent/name).resolve()
    if target.parent!=base.parent.resolve():raise ValueError('记录引用文件越界')
    return target


@dataclass
class Recording:
    path: Path
    sha256: str
    metadata: dict
    events: list
    original: dict
    warnings: list
    certified: bool
    id: str

    @property
    def frames(self):return sum(e['type']=='frame' for e in self.events)


def load_recording(path):
    path=Path(path).resolve()
    if path.stat().st_size>MAX_BYTES:raise ValueError('记录文件过大')
    if path.suffix.lower()=='.csv':return load_legacy(path)
    report=strict_json(path.read_text(encoding='utf-8-sig'))
    if not isinstance(report,dict) or not isinstance(report.get('metadata'),dict):raise ValueError('不是独立评估报告')
    ref=report.get('replay')
    if ref is None:return load_legacy(path.with_suffix('.csv'),report)
    if ref.get('format')!='srtp_replay' or ref.get('schema_version')!=1:raise ValueError('不支持的回放格式版本')
    trace=sibling(path,ref.get('file'));csv_path=sibling(path,ref.get('csv_file'))
    if digest(trace)!=ref.get('sha256') or digest(csv_path)!=ref.get('csv_sha256'):
        raise ValueError('回放记录或CSV完整性校验失败')
    events=[];size=0;header=None;ended=False;frames=0;last=-math.inf;gate_last=-math.inf;offset=None
    with gzip.open(trace,'rt',encoding='utf-8') as f:
        while True:
            line=f.readline(2*1024*1024+1)
            if not line:break
            size+=len(line.encode('utf-8'))
            if size>MAX_BYTES or len(line)>2*1024*1024:raise ValueError('回放展开大小超过限制')
            e=strict_json(line)
            if not isinstance(e,dict):raise ValueError('回放事件无效')
            if header is None:
                if e.get('type')!='header' or e.get('format')!='srtp_replay' or e.get('schema_version')!=1:
                    raise ValueError('回放头无效')
                header=e;continue
            if ended:raise ValueError('结束标记后出现额外事件')
            t=number(e.get('elapsed'),'时间')
            if t<last:raise ValueError('回放时间倒退')
            last=t
            kind=e.get('type')
            if kind=='annotation':
                if e.get('label') not in ('READING','TARGET',None):raise ValueError('人工标注无效')
            elif kind=='frame':
                frames+=1
                if frames>MAX_FRAMES:raise ValueError('记录帧数超过限制')
                gt=number(e.get('gate_time'),'触发时钟')
                if gt<gate_last:raise ValueError('触发时钟倒退')
                if offset is None:offset=gt-t
                if abs((gt-t)-offset)>1e-5:raise ValueError('触发时间与评估时间不同步')
                gate_last=gt
                if e.get('prediction') not in LABELS or e.get('truth') not in ('READING','TARGET',None):
                    raise ValueError('逐帧类别无效')
                if type(e.get('trigger')) is not bool or not isinstance(e.get('reason'),str):raise ValueError('逐帧结果无效')
                features=e.get('features')
                if features is not None:
                    if not isinstance(features,list) or len(features)!=10:raise ValueError('特征必须为十维或缺失')
                    for v in features:
                        if v is not None:number(v,'特征')
            elif kind=='end':
                if e.get('frames')!=frames:raise ValueError('结束帧数不符')
                ended=True
            else:raise ValueError('未知回放事件')
            events.append(e)
    if header is None or not ended:raise ValueError('回放未完整结束；保留原文件供故障检查')
    if frames==0:raise ValueError('评估没有可回放帧，请录制新的独立评估')
    initial=header.get('metadata',{});final=report['metadata']
    # Mobile receipt metadata is appended during evaluation; model/configuration
    # provenance stays immutable and the footer authenticates the final metadata.
    without_receipts=lambda m:{k:v for k,v in m.items() if k!='remote_annotations'}
    if (header.get('id')!=ref.get('id') or without_receipts(initial)!=without_receipts(final)
        or events[-1].get('metadata',initial)!=final):
        raise ValueError('回放头与报告不匹配')
    meta=report['metadata']
    if header.get('settle')!=1. or header.get('max_gap')!=.3:
        raise ValueError('不支持的人工标注计分规则')
    return Recording(path,digest(path),meta,events,report.get('metrics',{}),[],True,header['id'])


def load_legacy(path,report=None):
    """Exploratory only: old CSV lacks actual annotation events/model snapshot."""
    path=Path(path).resolve()
    if path.stat().st_size>MAX_BYTES:raise ValueError('旧CSV过大')
    if report is None and path.with_suffix('.json').is_file():
        report=strict_json(path.with_suffix('.json').read_text(encoding='utf-8-sig'))
        if report.get('replay'):return load_recording(path.with_suffix('.json'))
    report=report or {};events=[];last=-math.inf;truth=object()
    with path.open(encoding='utf-8-sig',newline='') as f:
        reader=csv.DictReader(f)
        if not {'elapsed','manual_label','predicted_label','reason','trigger'}<=set(reader.fieldnames or []):
            raise ValueError('旧格式只支持独立评估CSV；普通GUI日志缺少完整判定开关信息')
        for row in reader:
            t=number(float(row['elapsed']),'时间');label=row['manual_label'] or None
            if t<last:raise ValueError('旧记录时间倒退')
            last=t
            if label not in ('READING','TARGET',None) or row['predicted_label'] not in LABELS:raise ValueError('旧记录类别无效')
            if label!=truth:
                events.append(dict(type='annotation',elapsed=t,label=label));truth=label
            if row['trigger'] not in ('True','False','0','1'):raise ValueError('旧记录触发值无效')
            events.append(dict(type='frame',elapsed=t,gate_time=t,prediction=row['predicted_label'],
                truth=label,reason=row['reason'],trigger=row['trigger'] in ('True','1'),quality=None,features=None,state=None))
            if len(events)>MAX_FRAMES*2:raise ValueError('旧记录过长')
    events.append(dict(type='end',elapsed=max(0,last)))
    return Recording(path,digest(path),report.get('metadata',{}),events,report.get('metrics',{}),
        ['旧CSV缺少原始标注事件和完整状态；仅探索性回放，统计区间可能与旧报告不同，不认证在线复现，不支持模型重分类。'],False,digest(path))


def numeric_model(data):
    if not isinstance(data,dict):raise ValueError('模型内容无效')
    scheme=data.get('scheme')
    if (data.get('schema_version')!=1 or data.get('feature_version')!=FEATURE_VERSION or
        data.get('classifier')!='nearest_centroid_v1' or scheme not in SCHEMES or
        data.get('feature_names')!=[NAMES[i] for i in SCHEMES[scheme][1]]):
        raise ValueError('不支持的离线模型或特征版本')
    dataset=data.get('dataset')
    if dataset:
        if not isinstance(dataset,dict):raise ValueError('模型训练来源无效')
        manifest=dataset.get('manifest',{})
        if (not isinstance(manifest,dict) or manifest.get('format')!='srtp_dataset' or
            manifest.get('schema_version')!=1 or hashlib.sha256(canonical(manifest)).hexdigest()!=dataset.get('sha256') or
            data.get('source_index_sha256')!=dataset.get('sha256') or manifest.get('context')!=data.get('context') or
            manifest.get('id')!=(data.get('profile') or {}).get('dataset_id')):
            raise ValueError('模型训练来源清单/哈希无效')
    n=len(SCHEMES[scheme][1])
    try:scale,centers,radii=[np.asarray(data[k],dtype=float) for k in ('scale','centers','radii')]
    except (KeyError,TypeError,ValueError) as e:raise ValueError('模型参数缺失或无效') from e
    if (scale.shape!=(n,) or centers.shape!=(2,n) or radii.shape!=(2,) or
        not all(np.isfinite(a).all() for a in (scale,centers,radii)) or
        (scale<=0).any() or (radii<=0).any()):raise ValueError('模型参数形状/数值无效')
    cal=Calibration();cal.model=scale,centers,radii
    return FeatureModel(scheme,cal,data)


def compatible_model(record,data):
    model=numeric_model(data)
    original=record.metadata.get('model_snapshot') or record.metadata.get('model') or {}
    for key in ('model_sha256','feature_version','min_open'):
        a=original.get('context',{}).get(key);b=data.get('context',{}).get(key)
        if a is None or a!=b:raise ValueError('模型与记录输入上下文不兼容：'+key)
    def glasses(m):return ((m.get('dataset') or {}).get('manifest',{}).get('glasses') or (m.get('profile') or {}).get('glasses'))
    if glasses(original) not in ('yes','no') or glasses(original)!=glasses(data):raise ValueError('模型眼镜条件不兼容')
    if not record.certified:raise ValueError('旧记录缺少连续特征，不能重新分类')
    return model


def training_overlap(record,model):
    """Report only explicit provenance matches; absence is not proof of separation."""
    session=record.metadata.get('capture_session_id')
    if not session:return False
    manifest=((model or {}).get('dataset') or {}).get('manifest',{})
    return any(e.get('split')=='train' and e.get('session')==session for e in manifest.get('entries',[]))


def original_timing(record):
    return timing({k:record.metadata[k] for k in TIMINGS if k in record.metadata})


def replay(record,parameters=None,model_data=None,*,keep_trace=True,cancel=lambda:False):
    params=original_timing(record) if parameters is None else timing(parameters)
    gate=TriggerGate(**params);metrics=EvaluationMetrics(settle=1. if record.certified else 0.)
    model=compatible_model(record,model_data) if model_data is not None else None
    baseline=model is None and params==original_timing(record)
    reasons=Counter();quality=Counter();trace=[];mismatches=[];trigger_times=[];end=0.;index=0
    for event in record.events:
        if index%256==0 and cancel():raise Cancelled('回放已取消')
        t=event['elapsed'];end=t
        if event['type']=='annotation':metrics.annotate(event['label'],t);continue
        if event['type']=='end':continue
        index+=1
        label,reason=event['prediction'],event['reason']
        if model is not None:
            full=event.get('features')
            if full is None:raise ValueError('记录缺少连续特征，不能比较模型')
            q=event.get('quality')
            if not isinstance(q,str):raise ValueError('记录缺少检测质量原因')
            label,_,reason=model.diagnose(np.array([np.nan if v is None else v for v in full]),q)
        truth=metrics.truth(t);effective=truth is not None
        fired=gate.update(label if effective else 'UNKNOWN',event['gate_time'],allow_unknown=effective and reason=='AMBIGUOUS')
        state=gate.snapshot(label,event['gate_time'],effective)
        if not effective:state['state']='EVAL_UNLABELED'
        metrics.observe(t,label,fired);reasons[reason]+=1;quality[event.get('quality') or 'UNRECORDED']+=1
        if baseline and record.certified:
            differences=[]
            if fired!=event['trigger']:differences.append('trigger')
            if truth!=event['truth']:differences.append('truth')
            if event.get('state') is not None:
                expected=event['state']
                if state['state']!=expected.get('state'):differences.append('state')
                for key in ('dwell_progress','release_progress','cooldown_remaining'):
                    if key in expected and abs(state[key]-expected[key])>1e-8:differences.append(key)
            if differences:mismatches.append(dict(frame=index,elapsed=t,fields=differences))
        if fired:trigger_times.append(t)
        if keep_trace:trace.append(dict(frame=index,elapsed=t,truth=truth,prediction=label,reason=reason,
            trigger=fired,online_trigger=event['trigger'],**state))
    summary=metrics.summary(end)
    if baseline and record.certified:
        for k,value in record.original.items():
            actual=summary.get(k)
            if isinstance(value,(int,float)) and value is not None and type(value) is not bool:
                same=isinstance(actual,(int,float)) and math.isclose(value,actual,rel_tol=1e-9,abs_tol=1e-9)
            else:same=canonical(value)==canonical(actual)
            if not same:mismatches.append(dict(metric=k,expected=value,actual=actual))
    warnings=list(record.warnings)
    if not summary['labeled_frames']:warnings.append('没有有效人工标注，不产生算法性能结论。')
    if not summary['target_trials']:warnings.append('没有有效目标区间，不能评价漏触发和目标延迟。')
    if not summary['reading_seconds']:warnings.append('没有有效读谱观察时长，不能评价每分钟误触发。')
    if training_overlap(record,model_data or record.metadata.get('model_snapshot')):
        warnings.append('记录采集会话与模型训练来源重合，不能作为独立泛化测试。')
    return dict(engine=ENGINE_VERSION,record_id=record.id,record_sha256=record.sha256,
        parameters=params,model_sha256=hashlib.sha256(canonical(model_data)).hexdigest() if model_data is not None else None,
        metrics=summary,reason_counts=dict(reasons),quality_counts=dict(quality),trigger_times=trigger_times,
        verification=dict(certified=record.certified,scope='online_baseline' if baseline else 'candidate',
            passed=record.certified and baseline and not mismatches,
            mismatches=mismatches[:100],mismatch_count=len(mismatches)),warnings=warnings,trace=trace)


def verify(record,cancel=lambda:False):
    result=replay(record,keep_trace=False,cancel=cancel)
    if record.certified and not result['verification']['passed']:
        raise ValueError('原参数无法复现在线结果，停止可信对照；请先检查记录及程序版本：'+str(result['verification']['mismatches'][:3]))
    if record.certified and record.metadata.get('model_snapshot'):
        model=compatible_model(record,record.metadata['model_snapshot'])
        for i,e in enumerate(record.events):
            if i%256==0 and cancel():raise Cancelled('回放已取消')
            if e['type']!='frame':continue
            if e.get('features') is None:raise ValueError('新版记录缺少特征，不能认证模型复现')
            if not isinstance(e.get('quality'),str):raise ValueError('新版记录缺少特征质量字段，不能认证模型复现')
            label,_,reason=model.diagnose(np.array([np.nan if v is None else v for v in e['features']]),e['quality'])
            if (label,reason)!=(e['prediction'],e['reason']):
                raise ValueError('模型快照无法复现记录的分类结果，请检查特征或模型版本')
    return result['verification']


def aggregate(results):
    totals={k:0 for k in ('target_trials','hit_trials','missed_trials','false_triggers','duplicate_target_triggers',
                          'unscored_triggers','reading_seconds','labeled_frames','unknown_frames')}
    latency=[];confusion=Counter()
    for r in results:
        m=r['metrics']
        for k in totals:totals[k]+=m[k]
        latency.extend(m['latencies_seconds']);confusion.update(m['confusion'])
    n=totals['labeled_frames'];trials=totals['target_trials'];seconds=totals['reading_seconds']
    totals.update(hit_rate=totals['hit_trials']/trials if trials else None,
        false_triggers_per_minute=totals['false_triggers']*60/seconds if seconds else None,
        unknown_ratio=totals['unknown_frames']/n if n else None,
        mean_latency_seconds=sum(latency)/len(latency) if latency else None,
        frame_accuracy_including_unknown=sum(confusion[k] for k in ('READING->READING','TARGET->TARGET'))/n if n else None,
        latency_p95_seconds=float(np.percentile(latency,95)) if latency else None,confusion=dict(confusion),records=len(results))
    return totals


def check_duplicates(records):
    keys=[r.id for r in records]
    if len(set(keys))!=len(keys):raise ValueError('同一评估记录重复加入；请去重，避免重复加权')


def compare(records,plans,*,cancel=lambda:False,progress=lambda done,total:None,keep_trace=False):
    check_duplicates(records)
    if not records or not plans:raise ValueError('请选择记录和至少一个方案')
    if len(plans)>128 or len(records)>64 or sum(r.frames for r in records)*len(plans)>MAX_WORK:
        raise ValueError('对照规模过大，请减少记录或方案（最多128方案、64记录、1000万帧计算）')
    if keep_trace and sum(r.frames for r in records)*len(plans)>500000:
        raise ValueError('逐帧导出规模超过50万帧，请减少记录/方案或仅导出汇总')
    names=[p.get('name','') for p in plans]
    if any(not isinstance(n,str) or not n.strip() for n in names) or len(set(names))!=len(names):raise ValueError('方案名称需非空且唯一')
    verifications=[verify(r,cancel) for r in records];total=len(records)*len(plans);done=0;out=[]
    for plan in plans:
        rows=[];by_group={}
        for rec in records:
            result=replay(rec,plan.get('parameters'),plan.get('model'),keep_trace=keep_trace,cancel=cancel)
            rows.append(result);profile=rec.metadata.get('profile') or {}
            if not isinstance(profile,dict):profile={}
            group=str(profile.get('auth_origin','legacy'))+'|'+str(profile.get('account_id') or profile.get('person') or '未知')+'|'+str(profile.get('glasses','未知'))
            by_group.setdefault(group,[]).append(result);done+=1;progress(done,total)
        out.append(dict(name=plan['name'],parameters=plan.get('parameters'),model=plan.get('model'),
            aggregate=aggregate(rows),groups={k:aggregate(v) for k,v in by_group.items()},records=rows))
    return dict(format='srtp_replay_comparison',schema_version=1,engine=ENGINE_VERSION,
        sources=[dict(id=r.id,sha256=r.sha256,path=r.path.name,frames=r.frames,certified=r.certified,
                      profile=r.metadata.get('profile'),original_parameters=original_timing(r),
                      runtime=r.metadata.get('runtime'),program_sources=r.metadata.get('program_sources'),
                      original_model_sha256=hashlib.sha256(canonical(r.metadata['model_snapshot'])).hexdigest() if r.metadata.get('model_snapshot') else None,
                      capture_session_id=r.metadata.get('capture_session_id')) for r in records],
        verification=verifications,plans=out,
        notes=['逐记录重置状态，按有效读谱时长加权，不平均各记录的每分钟误触发率。',
               'UNKNOWN不删帧，人工标注过渡期不计分；缺维模型输入作为UNKNOWN保留时间。',
               '离线比较不证明真人或机械效果，不自动修改实时参数或发布模型。'])


def parameter_grid(base,axes):
    if set(axes)-set(TIMINGS):raise ValueError('参数网格字段无效')
    count=math.prod(len(v) for v in axes.values())
    if not count or count>128:raise ValueError('参数网格需为1—128种组合')
    keys=list(axes)
    plans=[]
    for values in itertools.product(*(axes[k] for k in keys)):
        params=timing({**base,**dict(zip(keys,values))})
        name=' / '.join(f'{k}={params[k]:g}' for k in keys)
        if any(p['parameters']==params for p in plans):continue
        plans.append(dict(name=name,parameters=params))
    return plans


def search(records,base,axes,*,roles,cancel=lambda:False,progress=lambda done,total:None):
    """Search only explicitly designated validation records; no test-set tuning."""
    if any(roles.get(r.id)!='validation' for r in records):raise ValueError('参数搜索只接受明确指定为验证用途的记录；测试/未指定记录不能调参')
    if any(not r.certified for r in records):raise ValueError('旧格式不能用于可信参数搜索')
    if (sum(r.original.get('reading_seconds',0) for r in records)<=0 or
        sum(r.original.get('target_trials',0) for r in records)<=0):
        raise ValueError('验证记录须覆盖有效读谱时长及目标区间，不能只优化单一类别')
    if any(training_overlap(r,r.metadata.get('model_snapshot')) for r in records):
        raise ValueError('验证记录与模型训练来源是同一采集会话，请使用独立验证记录')
    result=compare(records,parameter_grid(base,axes),cancel=cancel,progress=progress)
    result['purpose']='validation_parameter_search'
    # Present a trade-off frontier; do not silently choose/apply a winner.
    frontier=[]
    for i,p in enumerate(result['plans']):
        m=p['aggregate']
        if m['false_triggers_per_minute'] is None or m['hit_rate'] is None or m['mean_latency_seconds'] is None:continue
        x=(m['false_triggers_per_minute'],1-m['hit_rate'],m['mean_latency_seconds'])
        dominated=False
        for j,q in enumerate(result['plans']):
            n=q['aggregate']
            if i==j or any(n[k] is None for k in ('false_triggers_per_minute','hit_rate','mean_latency_seconds')):continue
            y=(n['false_triggers_per_minute'],1-n['hit_rate'],n['mean_latency_seconds'])
            if all(a<=b for a,b in zip(y,x)) and any(a<b for a,b in zip(y,x)):dominated=True;break
        if not dominated:frontier.append(p['name'])
    result['tradeoff_frontier']=frontier
    result['notes'].append('仅列出误触发、漏触发与命中延迟的折中前沿；参数需用新的冻结测试集验证。')
    result['notes'].append('显式用途不能代替实验设计；缺少训练来源会话信息时，无法自动证明记录与训练集独立。')
    return result


def validate_roles(records,roles,policy='session'):
    if policy not in ('session','participant'):raise ValueError('隔离策略无效')
    units={};warnings=[]
    for r in records:
        role=roles.get(r.id,'unassigned')
        if role not in ('unassigned','validation','test'):raise ValueError('记录用途无效')
        if role=='unassigned':continue
        profile=r.metadata.get('profile') or {}
        if not isinstance(profile,dict):profile={}
        person=str(profile.get('auth_origin','legacy'))+'|'+str(profile.get('account_id') or profile.get('person') or '')
        session=r.metadata.get('capture_session_id')
        if not person.split('|')[-1] or (policy=='session' and not session):
            warnings.append('记录缺少参与者或采集会话，无法证明验证/测试隔离：'+r.path.name);continue
        unit=person if policy=='participant' else person+'|'+str(session)
        if unit in units and units[unit]!=role:raise ValueError('同一参与者/采集会话不能同时用于验证调参和最终测试')
        units[unit]=role
    return warnings


def export_report(result,directory):
    """New directory only; never overwrite recordings or a previous experiment."""
    directory=Path(directory)
    directory.parent.mkdir(parents=True,exist_ok=True)
    if directory.exists():raise ValueError('导出目录已存在，请使用新的实验名称')
    with tempfile.TemporaryDirectory(dir=directory.parent,prefix='.replay-export-') as tmp:
        stage=Path(tmp);(stage/'comparison.json').write_bytes(canonical(result))
        config=dict(format='srtp_replay_experiment',schema_version=1,engine=ENGINE_VERSION,
            plans=[{k:p.get(k) for k in ('name','parameters','model')} for p in result['plans']],
            roles=result.get('roles',{}),policy=result.get('policy','session'),sources=result['sources'])
        (stage/'experiment.json').write_bytes(canonical(config))
        keys=['records','reading_seconds','target_trials','hit_trials','missed_trials','false_triggers',
              'false_triggers_per_minute','duplicate_target_triggers','unknown_ratio','mean_latency_seconds','latency_p95_seconds']
        with (stage/'summary.csv').open('w',newline='',encoding='utf-8-sig') as f:
            w=csv.writer(f);w.writerow(['方案',*keys])
            for p in result['plans']:w.writerow([csv_text(p['name']),*(p['aggregate'].get(k) for k in keys)])
        traces_present=any(r.get('trace') for p in result['plans'] for r in p['records'])
        if traces_present:
          with (stage/'frames.csv').open('w',newline='',encoding='utf-8-sig') as f:
              columns=['frame','elapsed','truth','prediction','reason','trigger','online_trigger','state','dwell_progress','release_progress','cooldown_remaining']
              w=csv.writer(f);w.writerow(['plan','record_id',*columns])
              for p in result['plans']:
                  for r in p['records']:
                      for row in r.get('trace',[]):w.writerow([csv_text(p['name']),r['record_id'],*(csv_text(row.get(k)) for k in columns)])
        lines=['SRTP 离线评估对照报告','',f'引擎 {ENGINE_VERSION}；来源 {len(result["sources"])} 份。',
               '原参数认证：'+('全部通过' if all(v['passed'] for v in result['verification']) else '包含旧格式探索性记录，不能作为完整在线复现证据。'),'']
        for p in result['plans']:
            m=p['aggregate'];lines+=[p['name'],json.dumps(m,ensure_ascii=False,indent=2),'']
        lines+=['experiment.json可重新载入方案；必须另行保留来源评估JSON、CSV及replay.jsonl.gz，报告不复制原始记录。',
                '逐帧CSV：'+('已导出' if traces_present else '未请求；本次仅导出汇总，需逐帧结果时重新选择含逐帧导出。')]
        lines+=result['notes'];(stage/'报告.txt').write_text('\n'.join(lines),encoding='utf-8')
        (stage/'SHA256SUMS.json').write_bytes(canonical({p.name:digest(p) for p in stage.iterdir()}))
        stage.rename(directory)
    return directory


def csv_text(value):
    # Keep imported experiment labels as text when users open CSV in Excel.
    if isinstance(value,str) and value.lstrip().startswith(('=','+','-','@')):return "'"+value
    return value
