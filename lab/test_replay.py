"""Synthetic online recordings exercise actual gates/metrics before replay."""
from copy import deepcopy
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
from core import TriggerGate
from evaluation import EvaluationSession
from feature_models import FeatureModel, FEATURE_VERSION, NAMES, SCHEMES
from perception import Calibration
from replay import (load_recording,replay,verify,compare,search,parameter_grid,
                    export_report,digest,canonical,Cancelled)


def model_document(scheme='A'):
    n=len(SCHEMES[scheme][1]);cal=Calibration()
    cal.model=np.ones(n),np.array([[0.]*n,[1.]*n]),[2.,2.]
    meta=dict(schema_version=1,feature_version=FEATURE_VERSION,classifier='nearest_centroid_v1',
        scheme=scheme,feature_names=[NAMES[i] for i in SCHEMES[scheme][1]],
        profile={'glasses':'yes'},context=dict(feature_version=1,model_sha256='a'*64,min_open=.12))
    return FeatureModel(scheme,cal,meta).to_document()


def recording(directory,*,grace=0.,gap=False):
    doc=model_document();gate=TriggerGate(unknown_grace=grace)
    metadata=dict(profile=dict(account_id='synthetic',auth_origin='https://example.test',glasses='yes'),
        capture_session_id='synthetic-session',model_snapshot=doc,model={k:v for k,v in doc.items() if k not in ('scale','centers','radii')},
        dwell=gate.dwell,release=gate.release,cooldown=gate.cooldown,max_gap=gate.max_gap,unknown_grace=grace)
    session=EvaluationSession(directory,metadata,replay=True)
    session.annotate('READING',10.)
    model=FeatureModel('A',Calibration(),doc)
    model.classifier.model=np.array(doc['scale']),np.array(doc['centers']),doc['radii']
    for i in range(151):
        t=10+i*.1
        elapsed=t+(1. if gap and i>=50 else 0.)
        if i==30:session.annotate('TARGET',elapsed)
        if i==70:session.annotate('READING',elapsed)
        if i==100:session.annotate('TARGET',elapsed)
        if i==140:session.annotate(None,elapsed)
        full=np.zeros(10) if i<30 or 70<=i<100 else np.ones(10)
        quality='OK'
        if i in (12,48,108):full[:]=np.nan;quality='EYE_CLOSED'
        label,_,reason=model.diagnose(full,quality)
        # Keep the exact same absolute float clock as the online caller.
        now=987654.321+t+(1. if gap and i>=50 else 0.)
        truth=session.metrics.truth(elapsed)
        fired=gate.update(label if truth else 'UNKNOWN',now,allow_unknown=bool(truth) and reason=='AMBIGUOUS')
        state=gate.snapshot(label,now,truth is not None)
        if truth is None:state['state']='EVAL_UNLABELED'
        session.observe(elapsed,label,reason,fired,full=full,quality=quality,gate_time=now,state=state)
    return session.close(27.)


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.path=recording(self.root);self.record=load_recording(self.path)

    def test_online_round_trip_all_states_and_metrics(self):
        self.assertTrue(verify(self.record)['passed'])
        result=replay(self.record)
        self.assertEqual(result['metrics'],self.record.original)
        self.assertEqual(len(result['trace']),151)
        self.assertEqual(result['metrics']['target_trials'],2)
        self.assertEqual(result['metrics']['hit_trials'],2)
        self.assertTrue(any(r['state']=='EVAL_UNLABELED' for r in result['trace']))

    def test_randomized_unknown_grace_and_frame_stalls_reproduce(self):
        import random
        rng=random.Random(421)
        for trial in range(12):
            params=dict(dwell=rng.choice([.3,.5,.7]),release=.4,cooldown=2.5,max_gap=.3,unknown_grace=rng.choice([0,.12]))
            session=EvaluationSession(self.root/f'random{trial}',params,replay=True);gate=TriggerGate(**params);t=0.
            for i in range(400):
                t+=rng.choice([.03,.04,.1,.5])
                if i%45==0:session.annotate(rng.choice(['READING','TARGET',None]),t)
                label=rng.choice(['READING','TARGET','UNKNOWN']);reason=rng.choice(['AMBIGUOUS','EYE_CLOSED']) if label=='UNKNOWN' else 'OK'
                truth=session.metrics.truth(t);gt=30000.+t
                fired=gate.update(label if truth else 'UNKNOWN',gt,allow_unknown=truth is not None and reason=='AMBIGUOUS')
                state=gate.snapshot(label,gt,truth is not None)
                if truth is None:state['state']='EVAL_UNLABELED'
                session.observe(t,label,reason,fired,gate_time=gt,state=state)
            rec=load_recording(session.close(t+.1));self.assertTrue(verify(rec)['passed'])

    def test_candidate_model_reclassification_matches_online(self):
        original=replay(self.record)
        rerun=replay(self.record,model_data=model_document())
        self.assertEqual(rerun['metrics'],original['metrics'])
        for a,b in zip(original['trace'],rerun['trace']):self.assertEqual(a['prediction'],b['prediction'])
        bad=model_document();bad['context']['min_open']=.2
        with self.assertRaisesRegex(ValueError,'不兼容'):replay(self.record,model_data=bad)
        bad=model_document();bad['scale'][0]=0
        with self.assertRaisesRegex(ValueError,'无效'):replay(self.record,model_data=bad)

    def test_absolute_clock_gaps_and_missing_dimensions(self):
        rec=load_recording(recording(self.root/'gap',gap=True,grace=.12))
        self.assertTrue(verify(rec)['passed'])
        # A six-dimensional recording remains temporal input for D; unavailable
        # extra columns must produce UNKNOWN, never delete frames or fill zeros.
        for e in self.record.events:
            if e['type']=='frame':e['features'][8:]=[None,None]
        d=replay(self.record,model_data=model_document('D'))
        self.assertEqual(d['metrics']['hit_trials'],0)
        self.assertGreater(d['reason_counts']['EXTRA_FEATURE_MISSING'],0)

    def test_validation_test_session_isolation(self):
        from replay import validate_roles
        second=load_recording(recording(self.root/'second'))
        with self.assertRaisesRegex(ValueError,'不能同时'):
            validate_roles([self.record,second],{self.record.id:'validation',second.id:'test'})

    def test_truncated_trace_and_invalid_model_provenance(self):
        report=json.loads(self.path.read_bytes());p=self.path.parent/report['replay']['file']
        with gzip.open(p,'rt',encoding='utf-8') as f:lines=f.readlines()
        with gzip.open(p,'wt',encoding='utf-8') as f:f.writelines(lines[:-1])
        report['replay']['sha256']=digest(p);self.path.write_bytes(canonical(report))
        with self.assertRaisesRegex(ValueError,'完整结束'):load_recording(self.path)

    def test_parameter_tradeoffs_and_no_source_mutation(self):
        before=digest(self.path);short=replay(self.record,{'dwell':.3});long=replay(self.record,{'dwell':5.})
        self.assertGreater(long['metrics']['missed_trials'],short['metrics']['missed_trials'])
        self.assertEqual(before,digest(self.path))
        self.assertNotEqual(short['parameters'],long['parameters'])

    def test_batch_weighting_groups_and_duplicate_prevention(self):
        second=load_recording(recording(self.root/'second'))
        result=compare([self.record,second],[{'name':'baseline'}])
        agg=result['plans'][0]['aggregate']
        self.assertEqual(agg['target_trials'],4);self.assertEqual(agg['hit_trials'],4)
        self.assertEqual(len(result['plans'][0]['groups']),1)
        with self.assertRaisesRegex(ValueError,'重复'):compare([self.record,self.record],[{'name':'x'}])

    def test_validation_only_grid_and_cancellation(self):
        with self.assertRaisesRegex(ValueError,'验证'):search([self.record],{}, {'dwell':[.3,.7]},roles={self.record.id:'test'})
        result=search([self.record],{}, {'dwell':[.3,.7]},roles={self.record.id:'validation'})
        self.assertEqual(len(result['plans']),2);self.assertTrue(result['tradeoff_frontier'])
        with self.assertRaises(Cancelled):compare([self.record],[{'name':'x'}],cancel=lambda:True)
        with self.assertRaises(ValueError):parameter_grid({}, {'dwell':[.5]*129})
        with self.assertRaises(ValueError):parameter_grid({}, {'dwell':[float('nan')]})

    def test_integrity_traversal_missing_footer_and_baseline_mismatch(self):
        report=json.loads(self.path.read_text(encoding='utf-8'));trace=self.path.parent/report['replay']['file']
        original=trace.read_bytes();trace.write_bytes(original+b'x')
        with self.assertRaisesRegex(ValueError,'校验'):load_recording(self.path)
        trace.write_bytes(original)
        bad=deepcopy(report);bad['replay']['file']='../outside.gz';self.path.write_bytes(canonical(bad))
        with self.assertRaisesRegex(ValueError,'文件名'):load_recording(self.path)
        self.path.write_bytes(canonical(report))
        self.record.events[10]['trigger']=not self.record.events[10]['trigger']
        with self.assertRaisesRegex(ValueError,'无法复现'):compare([self.record],[{'name':'x'}])

    def test_legacy_is_explicitly_exploratory(self):
        path=self.root/'old.csv';path.write_text('elapsed,manual_label,predicted_label,reason,trigger\n0,READING,READING,OK,False\n0.5,TARGET,TARGET,OK,False\n',encoding='utf-8')
        rec=load_recording(path);self.assertFalse(rec.certified)
        result=compare([rec],[{'name':'legacy'}]);self.assertFalse(result['verification'][0]['passed'])
        with self.assertRaises(ValueError):replay(rec,model_data=model_document())

    def test_export_no_overwrite_and_trace_included(self):
        result=compare([self.record],[{'name':'baseline'}],keep_trace=True)
        dest=export_report(result,self.root/'export')
        self.assertEqual(len(list(dest.iterdir())),6)
        self.assertIn('READING',(dest/'frames.csv').read_text(encoding='utf-8-sig'))
        self.assertEqual(strict:=json.loads((dest/'comparison.json').read_bytes())['sources'][0]['sha256'],self.record.sha256)
        with self.assertRaisesRegex(ValueError,'已存在'):export_report(result,dest)

    def test_cli_reloads_exported_configuration_and_writes_reports(self):
        from replay_cli import main
        result=compare([self.record],[{'name':'baseline'}])
        export_report(result,self.root/'first')
        main([str(self.path),'--config',str(self.root/'first/experiment.json'),'--output',str(self.root/'second'),'--frames'])
        self.assertTrue((self.root/'second/frames.csv').is_file())
        rebuilt=json.loads((self.root/'second/comparison.json').read_bytes())
        self.assertEqual(rebuilt['plans'][0]['aggregate'],result['plans'][0]['aggregate'])


if __name__=='__main__':unittest.main()
