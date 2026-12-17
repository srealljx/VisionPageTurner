"""Immutable, provenance-preserving administrator datasets across source libraries."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
import tempfile
from uuid import uuid4

from bundle_format import canonical, sha, batch_fingerprint
from capture_data import read_packet
from training_data import TrainingStore

SPLITS=('train','validation','test')
COMPAT=('feature_version','min_open','model_sha256')


def source_store(root,key):
    if not re.fullmatch(r'[a-f0-9]{64}',key or ''):raise ValueError('资料库编号无效')
    path=(Path(root)/key/'training_data.json').resolve()
    if not path.is_relative_to(Path(root).resolve()):raise ValueError('资料库路径越界')
    doc=json.loads(path.read_text(encoding='utf-8'))
    return SnapshotSource(path,doc['context'],doc['profile'],doc)


def identity(profile):
    person=str(profile.get('account_id') or profile.get('person') or '')
    if not person:raise ValueError('资料库缺少采集人来源，不能加入联合训练集')
    return str(profile.get('auth_origin') or 'legacy')+'|'+person


def details(store,batch,*,profile=None):
    source={'context':store.context,'profile':store.profile_details() if profile is None else profile};files={};session=None
    if batch.get('packet'):
        store._check_packet_reference(batch)
        path=(store.path.parent/batch['packet']['manifest']).resolve()
        manifest,_=read_packet(path.parent)
        if manifest.get('profile')!=source['profile']:raise ValueError('原始包与索引的来源不一致')
        files[batch['packet']['manifest']]=path.read_bytes();session=manifest.get('session_id')
    return dict(fingerprint=batch_fingerprint(batch,source,files),participant=identity(source['profile']),
        session=str(session) if session else None)


def catalog(root):
    rows=[];warnings=[]
    for path in sorted(Path(root).glob('*/training_data.json')):
        try:
            store=source_store(root,path.parent.name);profile=store.profile_details()
            for batch in store.document['batches']:
                if not batch.get('active',True):continue
                rows.append(dict(library_key=path.parent.name,batch_id=batch['id'],label=batch['label'],
                    count=len(batch['samples']),captured_at=batch['captured_at'],profile=profile,
                    score_position=batch['score_position'].strip() if isinstance(batch.get('score_position'),str) else '',
                    context=store.context,raw=bool(batch.get('packet')),**details(store,batch,profile=profile)))
        except (ValueError,OSError,KeyError) as error:warnings.append(f'{path.parent.name[:12]}：{error}')
    return {'rows':rows,'warnings':warnings}


def create_dataset(library_root,dataset_root,name,entries,owner,split_policy='session'):
    if not isinstance(name,str) or not name.strip() or len(name.strip())>80:raise ValueError('训练集名称需为1—80字')
    if split_policy not in ('session','participant'):raise ValueError('划分策略无效')
    if not isinstance(entries,list) or not entries or len(entries)>10000:raise ValueError('请选择1—10000个批次')
    stores={};batches_by_key={};profiles_by_key={};chosen=[];seen=set();units={};base=None;glasses=None
    for entry in entries:
        key=entry.get('library_key');bid=entry.get('batch_id');split=entry.get('split')
        if split not in SPLITS:raise ValueError('训练/验证/测试划分无效')
        if bid in seen:raise ValueError('同一批次ID重复出现；请去重，避免重复加权或数据泄漏')
        seen.add(bid)
        if key not in stores:
            s=source_store(library_root,key)
            stores[key]=s
            batches_by_key[key]={b['id']:b for b in s.document['batches']}
            profiles_by_key[key]=s.profile_details()
        store=stores[key];profile=profiles_by_key[key];batch=batches_by_key[key].get(bid)
        if not batch or not batch.get('active',True):raise ValueError('所选批次已移除或排除，请刷新')
        provenance=details(store,batch,profile=profile)
        if entry.get('fingerprint')!=provenance['fingerprint']:raise ValueError('批次在选择后已变化，请重新选择')
        condition=profile.get('glasses')
        if condition not in ('yes','no'):raise ValueError('未标注眼镜状态的历史数据不能混入联合训练集')
        context={k:store.context.get(k) for k in COMPAT}
        if any(v is None for v in context.values()):raise ValueError('缺少模型/特征上下文')
        if base is None:base,glasses=context,condition
        if base!=context:raise ValueError('MediaPipe模型、特征版本或睁眼阈值不同，不能联合拟合')
        if glasses!=condition:raise ValueError('戴眼镜与不戴眼镜请建立不同训练集')
        # Camera indices are local enumerations; preserve them, do not require equality.
        unit=provenance['participant']
        if split_policy=='session':unit+='|'+(provenance['session'] or 'legacy-library:'+key)
        if unit in units and units[unit]!=split:raise ValueError('同一参与者/采集会话不能跨训练、验证和测试集合；旧数据无会话时按整库隔离')
        units[unit]=split
        chosen.append(dict(library_key=key,batch_id=bid,split=split,**provenance))
    if not any(e['split']=='train' for e in chosen):raise ValueError('至少需要一个训练批次')
    target_root=Path(dataset_root);target_root.mkdir(parents=True,exist_ok=True)
    identifier=uuid4().hex;target=target_root/identifier
    with tempfile.TemporaryDirectory(dir=target_root,prefix='.dataset-') as temporary:
        stage=Path(temporary);sources=[]
        for key,store in stores.items():
            doc=deepcopy(store.document);wanted={e['batch_id'] for e in chosen if e['library_key']==key}
            doc['batches']=[b for b in doc['batches'] if b['id'] in wanted];doc.pop('deleted_batches',None)
            doc['profile']=profiles_by_key[key]
            folder=stage/'sources'/key;folder.mkdir(parents=True)
            for batch in doc['batches']:
                if batch.get('packet'):
                    original=(store.path.parent/batch['packet']['manifest']).resolve().parent
                    destination=(folder/batch['packet']['manifest']).parent.resolve()
                    if not destination.is_relative_to(folder.resolve()):raise ValueError('原始包路径无效')
                    destination.mkdir(parents=True,exist_ok=True)
                    for filename in ('manifest.json','samples.npz'):shutil.copyfile(original/filename,destination/filename)
            index=folder/'training_data.json';index.write_bytes(canonical(doc))
            sources.append(dict(key=key,index=f'sources/{key}/training_data.json',index_sha256=sha(index.read_bytes()),
                profile=store.profile_details(),context=store.context))
        manifest=dict(format='srtp_dataset',schema_version=1,id=identifier,name=name.strip(),owner=str(owner),
            created_at=datetime.now(timezone.utc).isoformat(),glasses=glasses,context={**base,'camera_index':0},
            split_policy=split_policy,sources=sources,entries=chosen)
        (stage/'dataset.json').write_bytes(canonical(manifest))
        # Revalidate the copied snapshot before publishing it. Never rewrite source libraries.
        DatasetStore(stage/'dataset.json').verify()
        stage.rename(target)
    return identifier


def list_datasets(root):
    result=[]
    for path in sorted(Path(root).glob('*/dataset.json')):
        if not re.fullmatch(r'[a-f0-9]{32}',path.parent.name):continue
        try:
            manifest=json.loads(path.read_text(encoding='utf-8'))
            result.append(dict(key=manifest['id'],name=manifest['name'],glasses=manifest['glasses'],
                batches=len(manifest['entries']),created_at=manifest['created_at']))
        except (ValueError,OSError,KeyError):continue
    return result


class SubsetStore(TrainingStore):
    def __init__(self,store,batch_ids):
        super().__init__(store.path,store.context,store.profile);self.ids=set(batch_ids);self.source=store
    def read(self):
        doc=self.source.read();doc['batches']=[b for b in doc['batches'] if b['id'] in self.ids];return doc


class SnapshotSource(TrainingStore):
    """One hash-verified index read per operation, not one disk read per batch field."""
    def __init__(self,path,context,profile,document):
        super().__init__(path,context,profile);self.document=self._validate(document)
    def read(self):return deepcopy(self.document)
    def profile_details(self):return {**self.document.get('profile',{}),**self.profile}


class DatasetStore:
    def __init__(self,path):
        self.path=Path(path)
        self.manifest=json.loads(self.path.read_text(encoding='utf-8'))
        m=self.manifest
        if m.get('format')!='srtp_dataset' or m.get('schema_version')!=1:raise ValueError('训练集格式不支持')
        self.context=m['context'];self.sources={s['key']:s for s in m['sources']}
        self.profile=dict(name=m['name'],person='联合训练集',glasses=m['glasses'],dataset_id=m['id'],owner=m['owner'])

    def profile_details(self):return dict(self.profile)

    def stores(self):
        if self.path.read_bytes()!=canonical(self.manifest):raise ValueError('训练集清单已变化，请重新打开')
        result={}
        for key,source in self.sources.items():
            path=(self.path.parent/source['index']).resolve()
            if not path.is_relative_to(self.path.parent.resolve()):raise ValueError('训练集来源路径越界')
            raw=path.read_bytes()
            if sha(raw)!=source['index_sha256']:raise ValueError('训练集快照索引已损坏或修改')
            result[key]=SnapshotSource(path,source['context'],source['profile'],json.loads(raw))
        return result

    def verify(self):
        stores=self.stores();seen=set();units={}
        batches={key:{b['id']:b for b in store.document['batches']} for key,store in stores.items()}
        profiles={key:store.profile_details() for key,store in stores.items()}
        if self.manifest.get('split_policy') not in ('session','participant'):raise ValueError('训练集划分策略无效')
        for entry in self.manifest['entries']:
            if entry['batch_id'] in seen or entry['split'] not in SPLITS:raise ValueError('训练集批次重复或划分无效')
            seen.add(entry['batch_id']);store=stores[entry['library_key']];profile=profiles[entry['library_key']]
            if entry['batch_id'] not in batches[entry['library_key']]:raise ValueError('训练集快照缺少批次')
            batch=batches[entry['library_key']][entry['batch_id']]
            info=details(store,batch,profile=profile)
            if info['fingerprint']!=entry['fingerprint']:raise ValueError('训练集批次快照指纹不匹配')
            if (any(store.context.get(k)!=self.context.get(k) for k in COMPAT)
                    or profile.get('glasses')!=self.manifest['glasses']):raise ValueError('训练集混入不兼容来源')
            if entry.get('participant')!=info['participant'] or entry.get('session')!=info['session']:raise ValueError('训练集来源身份/会话记录不匹配')
            unit=info['participant']
            if self.manifest['split_policy']=='session':unit+='|'+(info['session'] or 'legacy-library:'+entry['library_key'])
            if unit in units and units[unit]!=entry['split']:raise ValueError('同一划分单位跨集合，存在数据泄漏')
            units[unit]=entry['split']
        if not any(e['split']=='train' for e in self.manifest['entries']):raise ValueError('训练集没有训练批次')
        return stores

    def select_training(self,scheme,common_only=False,split='train'):
        from feature_models import training_selection
        groups={'READING':[],'TARGET':[]}
        report=dict(eligible_reading=0,eligible_target=0,excluded=0,candidates=0,legacy_incompatible=0,source_batches=[])
        stores=self.verify()
        for key,store in stores.items():
            ids=[e['batch_id'] for e in self.manifest['entries'] if e['library_key']==key and e['split']==split]
            if not ids:continue
            selected,info=training_selection(SubsetStore(store,ids),scheme,common_only)
            for label in groups:groups[label].extend(selected[label])
            for counter in ('excluded','candidates','legacy_incompatible'):report[counter]+=info[counter]
            report['feature_names']=info['feature_names']
            report['source_batches'].extend({**b,'library_key':key,'profile':store.profile_details()} for b in info['source_batches'])
        from feature_models import NAMES,SCHEMES
        report.setdefault('feature_names',[NAMES[i] for i in SCHEMES[scheme][1]])
        report['eligible_reading'],report['eligible_target']=len(groups['READING']),len(groups['TARGET'])
        report['dataset']=dict(id=self.manifest['id'],name=self.manifest['name'],split=split,
            split_batches={s:sum(e['split']==s for e in self.manifest['entries']) for s in SPLITS})
        participant_labels={}
        labels={key:{b['id']:b['label'] for b in store.read()['batches']} for key,store in stores.items()}
        for entry in self.manifest['entries']:
            if entry['split']!=split:continue
            store=stores[entry['library_key']]
            label=labels[entry['library_key']][entry['batch_id']]
            participant_labels.setdefault(entry['participant'],set()).add(label)
        report['warnings']=['部分参与者只提供单一类别，模型可能学到人员差异；建议每人覆盖读谱和目标。'] if any(len(v)<2 for v in participant_labels.values()) else []
        return groups,report

    def model_provenance(self):
        self.verify()
        return {'manifest':deepcopy(self.manifest),'sha256':sha(canonical(self.manifest))}

    def describe(self):
        rows=[]
        for key,store in self.stores().items():
            by_id={b['id']:b for b in store.describe()}
            for entry in self.manifest['entries']:
                if entry['library_key']==key:
                    row=by_id[entry['batch_id']]
                    rows.append({**row,'id':key[:12]+':'+row['id'],'active':entry['split']=='train',
                        'source_person':store.profile_details().get('person',''),'split':entry['split']})
        return rows

    def describe_deleted(self):return []

    def evaluate(self,model):
        import numpy as np
        result={}
        for split in ('validation','test'):
            groups,report=self.select_training(model.scheme,model.metadata.get('common_only',False),split)
            confusion={};correct=unknown=total=0
            for label,rows in groups.items():
                for row in rows:
                    predicted,_,_=model.classifier.diagnose(row)
                    key=label+'->'+predicted;confusion[key]=confusion.get(key,0)+1
                    total+=1;correct+=predicted==label;unknown+=predicted=='UNKNOWN'
            result[split]=dict(frames=total,accuracy_including_unknown=correct/total if total else None,
                unknown_frames=unknown,confusion=confusion,selection=report)
        scale,centers,radii=model.classifier.model
        model_hash=sha(canonical({**model.metadata,'scale':np.asarray(scale).tolist(),
            'centers':np.asarray(centers).tolist(),'radii':np.asarray(radii).tolist()}))
        return {'format':'srtp_dataset_evaluation','schema_version':1,
            'scope':'离线逐帧分类；不包含连续触发误触发率、漏触发或延迟',
            'model_sha256':model_hash,'scheme':model.scheme,
            'model_created_at':model.metadata['created_at'],'dataset_sha256':sha(canonical(self.manifest)),
            'splits':result}
