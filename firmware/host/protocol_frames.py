"""Generate/check SRTP V1 serial text frames. Stdlib only, not a serial sender."""
import argparse
import binascii
import re


def encode(body: str) -> str:
    data = body.encode('ascii')
    if not data or any(value < 32 or value > 126 for value in data) or b'*' in data:
        raise ValueError('Body must be one nonempty printable ASCII line without *')
    if len(data) + 5 > 95:
        raise ValueError('Command exceeds the firmware frame limit')
    return f'{body}*{binascii.crc_hqx(data, 0xffff):04X}'


def decode(frame: str) -> str:
    # Preserve spaces inside the body: they are included in the CRC.
    frame = frame.rstrip('\r\n')
    body, sep, checksum = frame.rpartition('*')
    if not sep or not body or not re.fullmatch(r'[0-9A-Fa-f]{4}', checksum):
        raise ValueError('Invalid frame format')
    data = body.encode('ascii')
    if any(value < 32 or value > 126 for value in data) or b'*' in data:
        raise ValueError('Invalid frame characters')
    if int(checksum, 16) != binascii.crc_hqx(data, 0xffff):
        raise ValueError('CRC mismatch')
    return body


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('body', nargs='?', help='Quote the command, e.g. "TURN 42 1"')
    parser.add_argument('--check', help='Check/decode one reply frame')
    args = parser.parse_args()
    if args.check:
        print(decode(args.check))
    elif args.body:
        print(encode(args.body))
    else:
        for command in ['HELLO', 'OPEN 42', 'ARM 42', 'STATUS 42', 'TURN 42 1', 'TURN 42 2']:
            print(encode(command))
