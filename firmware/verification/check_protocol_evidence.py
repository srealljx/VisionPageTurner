"""Independent Python CRC and captured UART/PWM check; no third-party modules."""
from bisect import bisect_right
import binascii
import json
from pathlib import Path


def valid_frames(path):
    lines = path.read_text(encoding='utf-8').splitlines()
    for line in lines:
        body, crc = line.rsplit('*', 1)
        assert len(crc) == 4
        assert int(crc, 16) == binascii.crc_hqx(body.encode('ascii'), 0xffff), line
    return lines


def uart_decode(edges, baud):
    times = [time for time, _ in edges]
    period = 1e9 / baud
    consumed_until = -1
    out = bytearray()
    def level(time):
        index = bisect_right(times, time) - 1
        return edges[index][1] if index >= 0 else 1
    for index in range(1, len(edges)):
        start, value = edges[index]
        if value or not edges[index - 1][1] or start < consumed_until:
            continue
        if start + 9.5 * period > times[-1]:
            break
        byte = sum(level(start + (1.5 + bit) * period) << bit for bit in range(8))
        assert level(start + 9.5 * period) == 1, 'Invalid UART stop bit'
        out.append(byte)
        consumed_until = start + 9.75 * period
    return out.decode('ascii', errors='replace')


if __name__ == '__main__':
    root = Path(__file__).resolve().parent
    normal = valid_frames(root / 'wokwi-uart-serial.log')
    reset = valid_frames(root / 'wokwi-uart-reset.log')
    for prefix in ['OK OPEN', 'OK ARM ACCEPTED', 'EVT READY', 'OK TURN ACCEPTED',
                   'OK TURN ACTIVE', 'ERR TURN BUSY', 'EVT DONE', 'OK TURN DONE', 'ERR CRC']:
        assert any(line.startswith(prefix) for line in normal), prefix
    assert any(line.startswith('ERR NEED_OPEN') for line in reset)
    assert any(line.startswith('ERR SESSION ') for line in reset)
    channels = {symbol: [] for symbol in ['!', '#', '$']}
    now = 0
    for line in (root / 'wokwi-uart.vcd').read_text().splitlines():
        if line.startswith('#'):
            now = int(line[1:])
        elif len(line) == 2 and line[0] in '01' and line[1] in channels:
            channels[line[1]].append((now, int(line[0])))
    received = uart_decode(channels['#'], 9600)
    transmitted = uart_decode(channels['$'], 115200)
    assert 'OPEN 42*7120\n' in received
    assert 'TURN 42 1*0E5A\n' in received
    assert 'OK TURN ACCEPTED' in transmitted
    assert 'EVT DONE' in transmitted
    high_at = None
    widths = []
    for time, value in channels['!']:
        if value: high_at = time
        elif high_at is not None: widths.append((time - high_at) / 1000); high_at = None
    assert any(abs(w - 1500) <= 1 for w in widths)
    assert any(abs(w - 1900) <= 1 for w in widths)
    report = {'reply_crc_frames': len(normal) + len(reset),
              'received_at_9600': received, 'transmitted_at_115200': transmitted,
              'pwm_pulses': len(widths), 'pulse_min_us': min(widths), 'pulse_max_us': max(widths),
              'result': 'PASS: simulated GPIO RX -> shared protocol/core -> PWM and replies',
              'hardware_usart_rx_verified': False}
    (root / 'uart-report.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print('PASS: independent CRC, captured 9600 RX / 115200 TX, TURN/DONE and servo pulse range')
