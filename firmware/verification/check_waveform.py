"""Check the actual Wokwi VCD capture; D0=PWM, D1=button. Python stdlib only."""
from collections import Counter
import json
from pathlib import Path

def check(path):
    now = 0
    rising, widths = [], []
    high_at = None
    lines = path.read_text(encoding='utf-8').splitlines()
    if '$timescale 1ns $end' not in lines or '$var wire 1 ! D0 $end' not in lines:
        raise ValueError('Unsupported VCD timescale or D0 identifier')
    for line in lines:
        if line.startswith('#'):
            now = int(line[1:])
        elif line == '1!':
            rising.append(now)
            high_at = now
        elif line == '0!' and high_at is not None:
            widths.append((now - high_at) / 1000)
            high_at = None
    periods = [(b - a) / 1000 for a, b in zip(rising, rising[1:])]
    if not widths or not periods:
        raise AssertionError('No PWM pulses captured')
    # Wokwi timestamps have small instruction/event scheduling differences,
    # including 0.75 us around initial timer enabling. Declare 1 us tolerance.
    assert max(abs(value - 20000) for value in periods) <= 1
    assert all(1000 <= value <= 2000 for value in widths)
    assert any(abs(value - 1500) <= 1 for value in widths)
    assert any(abs(value - 1900) <= 1 for value in widths)
    assert abs(widths[0] - 1500) <= 1 and abs(widths[-1] - 1500) <= 1
    return {
        'source': path.name, 'timescale': '1ns', 'tolerance_us': 1,
        'complete_pulses': len(widths), 'first_rising_ms': rising[0] / 1e6,
        'period_min_us': min(periods), 'period_max_us': max(periods),
        'max_period_error_us': max(abs(value - 20000) for value in periods),
        'pulse_min_us': min(widths), 'pulse_max_us': max(widths),
        'rounded_pulse_counts': dict(sorted(Counter(round(w) for w in widths).items())),
        'result': 'PASS: observed 50Hz PWM, home/turn/home; simulated signals only',
    }

if __name__ == '__main__':
    root = Path(__file__).resolve().parent
    result = check(root / 'wokwi-logic.vcd')
    encoded = json.dumps(result, indent=2, ensure_ascii=False)
    (root / 'waveform-report.json').write_text(encoded + '\n', encoding='utf-8')
    print(encoded)
