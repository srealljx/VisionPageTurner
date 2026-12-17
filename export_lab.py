"""Export offline examples from the classifier, paired trials and real C simulator."""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch
import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/'lab'))
from geometry_two_point import fit, validate_hold
from firmware.tests.test_host_link import HostTests, SimTransport


def faults():
    logs = {}
    for name in ['full_cycle_and_increasing_ids','lost_ack_never_retries_turn',
                 'firmware_duplicate_done_does_not_repeat_motion','reset_during_motion',
                 'motion_timeout_blocks_next_request','fault_is_reported_and_prevents_new_motion']:
        log = []
        def trace(method, arrow):
            def wrapped(self, data):
                result = method(self, data)
                raw = data if arrow == '→' else result
                if raw:
                    log.extend(arrow+' '+line for line in raw.decode('ascii').splitlines())
                return result
            return wrapped
        with patch.object(SimTransport,'write',trace(SimTransport.write,'→')), \
             patch.object(SimTransport,'read',trace(SimTransport.read,'←')):
            HostTests('test_'+name).debug()
        logs[name] = log
    return logs


def calibration():
    rng = np.random.default_rng(782)
    def group(target):
        return rng.normal([0,12*target,0,.12*target],[.15,.2,.002,.003],(17,4))
    model = fit(group(0),group(1))
    checks = [validate_hold(model,group(i),v) for i,v in enumerate(['READING','TARGET'])]
    grid = []
    for offset in range(21):
        line = []
        for step in range(51):
            x = np.array(model.reading)*(1-step/50)+np.array(model.target)*step/50
            x[0] += offset*.4
            result = model.classify(x)
            line.append([result.label,round(result.position,3),round(result.residual,3),result.reason])
        grid.append(line)
    return dict(checks=checks,grid=grid)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('validation', type=Path)
    parser.add_argument('frozen', type=Path)
    args = parser.parse_args()
    data = dict(faults=faults(), calibration=calibration())
    for key,start in [('validation',140010),('frozen',150010)]:
        raw = json.loads(getattr(args,key).read_bytes())
        if raw['protocol']!='B1-synthetic-v1' or len(raw['rows'])!=240 or \
                {r['seed'] for r in raw['rows']}!=set(range(start,start+12)):
            raise ValueError('Unexpected experiment group')
        data[key] = raw['summary']
    (ROOT/'assets/lab-data.js').write_bytes(('const trials = '+json.dumps(
        data,ensure_ascii=False,allow_nan=False,separators=(',',':'))+';\n').encode())
