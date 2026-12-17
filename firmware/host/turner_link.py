"""Synchronous, single-owner SRTP V1 client. No motion retries or reconnects."""
from dataclasses import dataclass
import binascii
import math
import re
import secrets
from threading import Lock
import time


class LinkError(Exception):
    pass


class OutcomeUnknown(LinkError):
    """Motion may have happened; this client now permits read-only queries."""


class Rejected(LinkError):
    pass


class MotionAborted(LinkError):
    """Caller requested software STOP before sending or while waiting for device motion."""
    def __init__(self, message='收到软件停止输出请求', *, sent=False):
        super().__init__(message)
        self.sent = sent


def encode(body):
    data = body.encode('ascii')
    if not data or b'*' in data or any(c < 32 or c > 126 for c in data):
        raise ValueError('Invalid ASCII command')
    if len(data) + 5 > 95:
        raise ValueError('Command too long')
    return data + f'*{binascii.crc_hqx(data, 0xffff):04X}\n'.encode('ascii')


STATES = {'DISARMED', 'HOMING', 'READY', 'OUTBOUND', 'HOLDING',
          'RETURNING', 'SETTLING', 'FAULT'}
PATTERN = re.compile(r'(.+) SID ([0-9]+) REQ ([0-9]+) STATE ([A-Z]+) '
                     r'LAST ([0-9]+) TARGET ([0-9]+) ERROR ([A-Z]+)')


@dataclass(frozen=True)
class Reply:
    prefix: str
    session: int
    request: int
    state: str
    last: int
    target: int
    error: str


def decode(line):
    if line.endswith(b'\r'):
        line = line[:-1]
    body, separator, checksum = line.rpartition(b'*')
    if (not separator or not re.fullmatch(rb'[0-9A-Fa-f]{4}', checksum)
            or any(c < 32 or c > 126 for c in body)
            or binascii.crc_hqx(body, 0xffff) != int(checksum, 16)):
        raise ValueError('Bad frame/CRC')
    match = PATTERN.fullmatch(body.decode('ascii'))
    if not match:
        raise ValueError('Bad reply structure')
    prefix, sid, req, state, last, target, error = match.groups()
    numbers = [int(sid), int(req), int(last), int(target)]
    if any(n > 0xffffffff for n in numbers) or state not in STATES:
        raise ValueError('Bad reply values')
    if error not in {'NONE', 'DRIVER', 'TIMEOUT', 'LINK'}:
        raise ValueError('Unknown error')
    if not (prefix == 'HELLO V1' or prefix.startswith(('OK ', 'ERR ', 'EVT '))):
        raise ValueError('Unknown reply')
    return Reply(prefix, numbers[0], numbers[1], state, numbers[2], numbers[3], error)


class FrameReader:
    """Bounded streaming reader; malformed lines drop through the next LF."""
    def __init__(self):
        self.buffer = bytearray()
        self.dropping = False
        self.bad_frames = 0

    def feed(self, data):
        result = []
        for byte in data:
            if byte == 10:
                if not self.dropping and self.buffer:
                    try:
                        result.append(decode(bytes(self.buffer)))
                    except ValueError:
                        self.bad_frames += 1
                self.buffer.clear()
                self.dropping = False
            elif not self.dropping:
                if len(self.buffer) >= 199:
                    self.buffer.clear()
                    self.dropping = True
                    self.bad_frames += 1
                else:
                    self.buffer.append(byte)
        return result


CONFIG_FIELDS = ('min_us', 'max_us', 'home_us', 'turn_us', 'outbound_ms',
                 'return_ms', 'turn_hold_ms', 'return_settle_ms', 'home_settle_ms',
                 'timeout_ms', 'curve', 'ramp_ms')


def validate_profile(values):
    if not isinstance(values, dict) or set(values) != set(CONFIG_FIELDS) or any(
            type(x) is not int or not 0 <= x <= 0xffffffff for x in values.values()):
        raise ValueError('参数字段缺失或数值无效')
    return values


def save_profile(path, values):
    import json
    from pathlib import Path
    from tempfile import NamedTemporaryFile
    dest = Path(path)
    content = json.dumps(dict(schema=1, config=validate_profile(values)), indent=2)
    with NamedTemporaryFile('w', dir=dest.parent, delete=False, encoding='utf8') as fp:
        temp = Path(fp.name)
        try:
            fp.write(content)
            fp.close()
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)


def load_profile(path):
    import json
    with open(path, 'rb') as fp:
        data = fp.read(4097)
    if len(data) > 4096:
        raise ValueError('配置文件过大')
    obj = json.loads(data)
    if not isinstance(obj, dict) or type(obj.get('schema')) is not int or obj['schema'] != 1:
        raise ValueError('不支持的配置版本')
    return validate_profile(obj.get('config'))


class Client:
    def __init__(self, transport, timeout=2.0, motion_timeout=8.0, log=None, on_reply=None, write_lock=None):
        if any(not math.isfinite(t) or t <= 0 for t in (timeout, motion_timeout)):
            raise ValueError('Timeouts must be finite and positive')
        self.transport = transport
        self.clock = getattr(transport, 'clock', time.monotonic)
        self.timeout = timeout
        self.motion_timeout = motion_timeout
        self.log = log or (lambda text: None)
        self.on_reply = on_reply
        self.write_lock = write_lock if write_lock is not None else Lock()
        self.reader = FrameReader()
        self.queue = []
        self.session = None
        self.blocked = False
        self.ready = False
        self.next_id = 1
        self.pending = None
        self.latest = None
        self._inspect_fault = False

    def _unknown(self, reason):
        self.blocked = True
        self.ready = False
        raise OutcomeUnknown(reason + '; 禁止自动重发动作，仅可查询状态。')

    def _send(self, body, *, stop_requested=None, on_commit=None):
        # Encode and format outside the write-arbitration lock; serialize only
        # the stop-check, state commit, and bounded transport.write().
        frame = encode(body)
        text = frame.decode('ascii').strip()
        attempted = False
        write_error = None
        count = 0
        with self.write_lock:
            if stop_requested is not None and stop_requested():
                raise MotionAborted('指令发送前收到软件停止输出请求', sent=False)
            if on_commit is not None:
                on_commit()
            attempted = True
            try:
                count = self.transport.write(frame)
            except OSError as exc:
                write_error = exc
        if attempted:
            self.log('TX ' + text)
        if write_error is not None:
            self._unknown('连接/写入失败: ' + str(write_error))
        if count != len(frame):
            self._unknown('命令仅部分发送，结果未知')

    def _consume_reply(self, reply):
        self.latest = reply
        self.log(f'RX {reply.prefix} SID {reply.session} REQ {reply.request} '
                 f'STATE {reply.state} LAST {reply.last} '
                 f'TARGET {reply.target} ERROR {reply.error}')
        if self.on_reply is not None:
            self.on_reply(reply)
        if self.session is not None and reply.session != self.session:
            self._unknown('会话改变或单片机重启')
        if reply.state == 'FAULT' or reply.error != 'NONE':
            self.blocked = True
            self.ready = False
            if not self._inspect_fault:
                raise Rejected('单片机故障: ' + reply.error)
        return reply

    def _drain_pending(self):
        while self.queue:
            self._consume_reply(self.queue.pop(0))

    def _read(self, deadline, stop_requested=None):
        while True:
            if stop_requested is not None and stop_requested():
                raise MotionAborted('收到软件停止输出请求', sent=True)
            if self.queue:
                return self._consume_reply(self.queue.pop(0))
            if self.clock() >= deadline:
                break
            try:
                data = self.transport.read(256)
            except OSError as exc:
                self._unknown('连接/读取失败: ' + str(exc))
            self.queue.extend(self.reader.feed(data))
            if stop_requested is not None and stop_requested():
                raise MotionAborted('收到软件停止输出请求', sent=True)
        self._unknown('等待回复超时，结果未知')

    def _exchange(self, body, accept, *, stop_requested=None, on_commit=None):
        self._send(body, stop_requested=stop_requested, on_commit=on_commit)
        deadline = self.clock() + self.timeout
        while True:
            reply = self._read(deadline, stop_requested=stop_requested)
            if reply.prefix.startswith('ERR '):
                raise Rejected(reply.prefix)
            if accept(reply):
                return reply

    def _allow_motion(self):
        if self.blocked:
            raise OutcomeUnknown('当前连接已锁定，请先查询并人工核对，不自动恢复。')

    def hello(self):
        self._drain_pending()
        return self._exchange('HELLO', lambda r: r.prefix == 'HELLO V1')

    def open_session(self, session=None):
        self._allow_motion()
        if self.session is not None:
            raise Rejected('当前客户端已经建立会话')
        snapshot = self.hello()
        if snapshot.session or snapshot.state != 'DISARMED' or snapshot.last:
            raise Rejected('设备已有会话或已经动作；不接管旧会话，请人工核对')
        sid = secrets.randbelow(0xffffffff) + 1 if session is None else session
        if not isinstance(sid, int) or isinstance(sid, bool) or not 1 <= sid <= 0xffffffff:
            raise ValueError('Session must be a positive uint32')
        reply = self._exchange(f'OPEN {sid}',
                               lambda r: r.prefix == 'OK OPEN' and r.session == sid)
        self.session = sid
        return reply

    def status(self):
        if self.session is None:
            return self.hello()
        self._drain_pending()
        return self._exchange(f'STATUS {self.session}', lambda r: r.prefix == 'OK STATUS')

    def info(self):
        return self._exchange('INFO', lambda r: r.prefix.startswith('OK INFO ')).prefix[8:]

    def _query(self, command, fields):
        if self.session is None:
            raise Rejected('请先建立会话')
        prefix = 'OK ' + command + ' '
        reply = self._exchange(f'{command} {self.session}', lambda r: r.prefix.startswith(prefix))
        data = reply.prefix[len(prefix):].split()
        if len(data) != len(fields) or any(not x.isdecimal() or int(x) > 0xffffffff for x in data):
            raise LinkError('设备返回参数格式错误')
        return dict(zip(fields, map(int, data)))

    def stats(self):
        result = self._query('STATS', 'uptime_ms requests completed busy duplicate last_ms'.split())
        result.update(self._query('ERRORS', 'crc overflow lost timeout tx_failed last_error'.split()))
        return result

    def clear_stats(self):
        self._allow_motion()
        if self.session is None:
            raise Rejected('请先建立会话')
        return self._exchange(f'CLEARSTATS {self.session}', lambda r: r.prefix == 'OK CLEARSTATS')

    def _control(self, command, args='', *, recovery=False):
        if self.session is None:
            raise Rejected('请先建立会话')
        if not recovery:
            self._allow_motion()
        self._inspect_fault = recovery
        try:
            return self._exchange(f'{command} {self.session}{args}',
                                  lambda r: r.prefix == 'OK ' + command)
        finally:
            self._inspect_fault = False

    def inspect_session(self):
        if self.session is None:
            raise Rejected('无原会话可核对')
        self._inspect_fault = True
        try:
            return self.status()
        finally:
            self._inspect_fault = False

    def release_checked(self, *, confirmed=False):
        """End only our own session. Never re-arm, reconnect, or resume a turn."""
        if confirmed is not True:
            raise Rejected('请人工确认已核对实际结果')
        self.ready = False
        self.blocked = True
        reply = self.inspect_session()
        if reply.state == 'FAULT' and reply.error in ('TIMEOUT','LINK'):
            reply = self._control('RESETFAULT', recovery=True)
        elif reply.state == 'READY':
            reply = self._control('DISARM', recovery=True)
        if reply.state != 'DISARMED' or reply.error != 'NONE':
            raise Rejected('设备未解除启用，不能交还控制权')
        self._control('CLOSE', recovery=True)
        self.session = None

    def watch(self):
        return self._control('WATCH')

    def stop(self):
        self.blocked, self.ready = True, False
        return self._control('STOP', recovery=True)

    def reset_fault(self, *, confirmed=False):
        if confirmed is not True:
            raise Rejected('请先人工核实动作和故障原因')
        result = self._control('RESETFAULT', recovery=True)
        if result.state != 'DISARMED':
            self._unknown('设备未解除启用')
        self.ready = self.blocked = False
        self.pending = None
        return result

    def disarm(self):
        self.ready = False
        return self._control('DISARM')

    def release(self):
        reply = self._control('CLOSE')
        self.session = None
        self.ready = False
        return reply

    def get_config(self):
        result = self._query('GETCFG', CONFIG_FIELDS[:6])
        result.update(self._query('TIMING', CONFIG_FIELDS[6:]))
        return result

    def set_config(self, values):
        validate_profile(values)
        self._control('SETCFG', ''.join(f' {values[k]}' for k in CONFIG_FIELDS))
        if self.get_config() != values:
            self._unknown('参数回读不一致')
        return values

    def save_config(self):
        return self._control('SAVECFG')

    def defaults(self):
        self._control('DEFAULT')
        return self.get_config()

    def arm(self, *, stop_requested=None):
        self._allow_motion()
        if self.session is None:
            raise Rejected('请先建立会话')
        if stop_requested is not None and stop_requested():
            raise MotionAborted('启用发送前收到软件停止输出请求', sent=False)
        self._exchange(f'ARM {self.session}',
                       lambda r: r.prefix in {'OK ARM ACCEPTED', 'OK ARM ALREADY'},
                       stop_requested=stop_requested)
        return self._wait_ready(None, stop_requested=stop_requested)

    def turn(self, *, on_ack=None, stop_requested=None):
        self._allow_motion()
        if self.session is None or not self.ready:
            raise Rejected('请先允许启动，并等待就绪')
        if self.next_id > 0xffffffff:
            raise Rejected('请求编号已用尽，需人工结束本会话')
        if stop_requested is not None and stop_requested():
            raise MotionAborted('动作发送前收到软件停止输出请求', sent=False)
        request = self.next_id

        def commit_turn():
            # Commit request ID and pending state atomically under write_lock right
            # before transport.write(). Never reused after partial/unknown writes.
            self.next_id = request + 1
            self.pending = request
            self.ready = False

        try:
            reply = self._exchange(f'TURN {self.session} {request}',
                                   lambda r: r.request == request and r.prefix in {
                                       'OK TURN ACCEPTED', 'OK TURN ACTIVE', 'OK TURN DONE'},
                                   stop_requested=stop_requested,
                                   on_commit=commit_turn)
        except Rejected:
            # A clear rejection is not an invitation to retry automatically.
            self.pending = None
            raise
        if on_ack is not None:
            on_ack(reply)
        if reply.prefix == 'OK TURN DONE':
            self.pending = None
            self.ready = True
            return reply
        return self._wait_ready(request, stop_requested=stop_requested)

    def _wait_ready(self, request, *, stop_requested=None):
        deadline = self.clock() + self.motion_timeout
        poll_at = self.clock() + 0.25
        status_pending = False
        status_sent_at = 0.0
        while True:
            if stop_requested is not None and stop_requested():
                raise MotionAborted('动作等待期间收到软件停止输出请求', sent=True)
            now = self.clock()
            # Bound total motion time even when unrelated valid messages arrive
            # continuously. Already parsed replies are still drained first.
            if not self.queue and now >= deadline:
                self._unknown('等待动作完成超时，结果未知')
            if status_pending and now - status_sent_at >= self.timeout:
                status_pending = False
            if not status_pending and now >= poll_at:
                # Only read-only STATUS may be repeated, never ARM or TURN.
                self._send(f'STATUS {self.session}')
                status_sent_at = self.clock()
                poll_at = status_sent_at + 0.25
                status_pending = True
            reply = self._read(deadline, stop_requested=stop_requested) if self.queue else None
            if reply is None:
                # Read transport without turning a polling interval into a timeout.
                try:
                    self.queue.extend(self.reader.feed(self.transport.read(256)))
                except OSError as exc:
                    self._unknown('连接/读取失败: ' + str(exc))
                if stop_requested is not None and stop_requested():
                    raise MotionAborted('动作等待期间收到软件停止输出请求', sent=True)
                if not self.queue and self.clock() >= deadline:
                    self._unknown('等待动作完成超时，结果未知')
                continue
            if reply.prefix.startswith('ERR '):
                self._unknown('动作等待期间收到 ' + reply.prefix)
            if reply.prefix == 'OK STATUS':
                status_pending = False
            if reply.state == 'READY' and (request is None or reply.last == request):
                if reply.prefix == 'OK STATUS' or reply.prefix == ('EVT READY' if request is None else 'EVT DONE'):
                    self.ready = True
                    self.pending = None
                    return reply

    def close(self):
        self.ready = False
        self.blocked = True
        self.transport.close()


class SerialTransport:
    """Optional pySerial backend. Fixed 8N1, bounded reads and writes."""
    def __init__(self, port, baudrate=115200):
        import serial
        self.port = serial.Serial(port=None, baudrate=baudrate, timeout=0.05,
                                  write_timeout=1, bytesize=serial.EIGHTBITS,
                                  parity=serial.PARITY_NONE, stopbits=serial.STOPBITS_ONE,
                                  xonxoff=False, rtscts=False, dsrdtr=False)
        self.port.dtr = False
        self.port.rts = False
        self.port.port = port
        self.port.open()

    def read(self, size):
        return self.port.read(min(size, self.port.in_waiting or 1))

    def write(self, data):
        return self.port.write(data)

    def close(self):
        self.port.close()
