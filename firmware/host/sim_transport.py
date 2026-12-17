"""A deterministic transport backed by the unchanged C firmware logic."""
from pathlib import Path
import os
import subprocess


class SimTransport:
    def __init__(self):
        root = Path(__file__).resolve().parent.parent
        binary = root / 'build' / ('serial_simulator.exe' if os.name == 'nt' else 'serial_simulator')
        binary.parent.mkdir(exist_ok=True)
        sources = [root/'host'/'simulator.c', root/'core'/'page_turner.c',
                   root/'core'/'serial_protocol.c', root/'core'/'config_store.c']
        if not binary.exists() or any(p.stat().st_mtime > binary.stat().st_mtime
                                      for p in sources + list((root/'core').glob('*.h'))):
            subprocess.run(['gcc', '-std=c99', '-Wall', '-Wextra', '-Werror', '-pedantic',
                            '-I', str(root/'core'), *map(str, sources), '-o', str(binary)], check=True)
        self.process = subprocess.Popen([str(binary)], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.buffer = bytearray()
        self.elapsed = 0
        self.sent = []
        self.closed = False
        self.observer = None
        self._collect()

    def monitor(self, observer):
        self.observer = observer
        self._command('M')

    def _collect(self):
        while True:
            line = self.process.stdout.readline()
            if not line:
                raise OSError('C simulator exited')
            if line in (b'.\n', b'.\r\n'):
                return
            if line.startswith(b'@ ') and self.observer:
                _, phase, *values = line.decode('ascii').split()
                self.observer(phase, *map(int, values))
                continue
            self.buffer.extend(line.replace(b'\r\n', b'\n'))

    def _command(self, text):
        if self.closed:
            raise OSError('Simulator disconnected')
        try:
            self.process.stdin.write(text.encode('ascii') + b'\n')
            self.process.stdin.flush()
            self._collect()
        except (BrokenPipeError, ValueError) as exc:
            raise OSError('Simulator disconnected') from exc

    def clock(self):
        return self.elapsed / 1000

    def advance(self, milliseconds=10):
        self._command('T ' + str(milliseconds))
        self.elapsed += milliseconds

    def reset_device(self):
        self._command('R')

    def inject_link_fault(self):
        self._command('X')

    def read(self, size):
        self.advance()
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def write(self, data):
        self.sent.append(data)
        self._command('F ' + data.hex())
        return len(data)

    def close(self):
        if not self.closed:
            self.closed = True
            self.process.stdin.close()
            self.process.wait(timeout=2)
            self.process.stdout.close()
