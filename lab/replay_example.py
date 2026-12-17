"""Build a synthetic recording and compare timing settings without any account."""
import argparse
from pathlib import Path
from test_replay import recording
from replay import load_recording, compare, search, export_report

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    root = parser.parse_args().destination
    root.mkdir(parents=True, exist_ok=False)
    trace = recording(root)
    record = load_recording(trace)
    plans = [{'name':f'dwell-{d}', 'parameters':{'dwell':d}} for d in (.25,.5,.75)]
    comparison = compare([record], plans, keep_trace=True)
    export_report(comparison, root/'traces')
    grid = search([record], {}, {'dwell':[.25,.5,.75], 'cooldown':[1.,2.5]},
                  roles={record.id:'validation'})
    export_report(grid, root/'grid')
    print(trace, len(grid['plans']), 'validation plans')
