"""Single-owner page turner. Serial output requires an explicit connection and a separate ARM."""
from collections import Counter, deque
from dataclasses import dataclass, replace
import inspect
from pathlib import Path
from queue import SimpleQueue, Empty
import sys
from threading import Condition, Lock, Thread
import time


LABELS = dict(disarmed='未启用', configuring='通信中',off='仅记录', connecting='连接模拟器', ready='模拟就绪',
              pending='待发送', accepted='已接受', running='执行中',
              done='模拟完成', rejected='拒绝', unknown='结果未知',
              inspection='查询结果', failed='连接失败', stopping='断开中')


@dataclass(frozen=True)
class Receipt:
    phase: str
    event: int = 0
    session: int = 0
    request: int = 0
    detail: str = ''
    latency_ms: float | None = None
    hardware: bool = False

    def __str__(self):
        source = f'模拟翻页 #{self.event}' if self.event else ('单次试运行' if self.request else '模拟设备')
        if self.hardware:
            source = source.replace('模拟','实机')
        phase = LABELS[self.phase].replace('模拟','实机') if self.hardware else LABELS[self.phase]
        timing = '' if self.latency_ms is None else f' +{self.latency_ms:.1f} ms'
        return (f'{source} SID {self.session or "-"} '
                f'REQ {self.request or "-"} {phase}{timing} {self.detail}').rstrip()


@dataclass(frozen=True)
class LiveStats:
    """Only visual submissions in this connection. Trials have event zero."""
    triggered: int = 0
    done: int = 0
    rejected: int = 0
    unknown: int = 0
    event: int = 0
    request: int = 0
    accepted_ms: float | None = None
    done_ms: float | None = None


@dataclass(frozen=True)
class Motion:
    phase: str = 'DISARMED'
    pulse: int = 0
    request: int = 0
    elapsed: int = 0
    home: int = 0
    target: int = 0
    total: int = 0


@dataclass(frozen=True)
class Diagnostics:
    state: str
    sid: int
    motion: Motion
    counts: tuple
    receipts: tuple
    protocol: tuple
    trace: tuple
    live: LiveStats = LiveStats()
    port: str = ''
    config: tuple = ()
    diagnostics: str = ''
    can_repeat: bool = False
    checked: bool = False
    firmware_info: str = ''
    calibrated: bool = False
    last_fault: str = ''
    port_description: str = ''


def load_turner_link():
    """Import turner_link in both frozen EXE and source-tree layouts."""
    try:
        import turner_link as module
        return module
    except ImportError:
        host_dir = Path(__file__).resolve().parents[1] / 'firmware' / 'host'
        if host_dir.is_dir():
            host_text = str(host_dir)
            if host_text not in sys.path:
                sys.path.insert(0, host_text)
        import turner_link as module
        return module


def simulation_available():
    return not getattr(sys, 'frozen', False) and (
        Path(__file__).resolve().parents[1]/'firmware'/'host'/'sim_transport.py'
    ).is_file()


def serial_available():
    try:
        import serial  # noqa: F401
        from serial.tools.list_ports import comports  # noqa: F401
        load_turner_link()
        return True
    except Exception:
        return False


def turner_available():
    return serial_available() or simulation_available()


def list_serial_ports():
    from serial.tools.list_ports import comports
    items = []
    for port in sorted(comports(), key=lambda entry: getattr(entry, 'device', '')):
        device = getattr(port, 'device', '')
        if not device:
            continue
        desc = getattr(port, 'description', '') or ''
        if desc.lower() == 'n/a' or desc == device:
            desc = ''
        items.append((device, desc))
    return items


def simulator():
    if not simulation_available():
        raise RuntimeError('当前正式版不包含本地模拟器，请连接实机串口')
    root = str(Path(__file__).resolve().parents[1])
    if root not in sys.path:
        sys.path.append(root)
    from firmware.host.sim_transport import SimTransport
    link = load_turner_link()
    Client, Rejected = link.Client, link.Rejected

    class LiveSimulation(SimTransport):
        def __init__(self):
            super().__init__()
            self.sent = deque(maxlen=120)
            self.deadline = time.monotonic()

        fault = ''
        muted_until = 0

        def write(self, data):
            count = super().write(data)
            if data.startswith(b'TURN '):
                fault, self.fault = self.fault, ''
                if fault == 'lost':
                    self.buffer.clear()
                elif fault == 'timeout':
                    self.muted_until = self.clock() + 2
                elif fault == 'reset_device':
                    self.reset_device()
                elif fault == 'unplug':
                    self.close()
                    raise OSError('模拟拔线')
            return count

        def read(self, size):
            data = super().read(size)
            return b'' if self.clock() <= self.muted_until else data

        def advance(self, milliseconds=10):
            # Absorb small scheduling delays without fast-forwarding across idle time.
            now = time.monotonic()
            if now - self.deadline > .05:
                self.deadline = now
            self.deadline += milliseconds / 1000
            if self.deadline > now:
                time.sleep(self.deadline - now)
            super().advance(milliseconds)

    return Client(LiveSimulation()), Rejected


def serial_client(port):
    link = load_turner_link()
    SerialTransport, Client, Rejected = link.SerialTransport, link.Client, link.Rejected
    if port not in {device for device, _ in list_serial_ports()}:
        raise ValueError('串口已移除或不可用')
    return Client(SerialTransport(port)), Rejected


def _accepts_kw(fn, name):
    try:
        params = inspect.signature(fn).parameters
        return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        return False


class Turner:
    """One Session owns this object. Its event ids only increase, even on reconnect."""

    def __init__(self, factory=None):
        self._factory = factory
        self._cv = Condition()
        # Strict lock order (DAG): _cv -> _tx_lock -> _motion_lock.
        # _cv never spans serial I/O; _tx_lock serializes stop acceptance against
        # actual transport.write(); _motion_lock protects motion/trace telemetry.
        self._tx_lock = Lock()
        self._motion_lock = Lock()
        self._events = SimpleQueue()
        self._thread = None
        self._state = 'off'
        self._last = self._sid = self._request = 0
        self._pending = None
        self._receipts = deque(maxlen=60)
        self._protocol = deque(maxlen=120)
        self._counts = Counter()
        self._motion = Motion()
        self._trace = deque(maxlen=256)
        self._hidden = False
        self._live = LiveStats()
        self.port = ''
        self._control = None
        self._config = ()
        self._diagnostics = ''
        self._repeat_at = None
        self._repeating = False
        self._started = 0.
        self._fault = ''
        self._query = False
        self._checked = False
        self._firmware_info = ''
        self._calibrated = False
        self._last_fault = ''
        self._port_description = ''
        self._stop_requested = False

    def end_account(self):
        """Hide even late replies from an old account while its worker finishes.
        Never clears an already-accepted STOP request so hardware still receives STOP.
        """
        with self._cv:
            self.disconnect()
            self._hidden = True
            self._calibrated = False
            self._firmware_info = ''
            self._last_fault = ''
            self._port_description = ''
            self._receipts.clear()
            self._protocol.clear()
            self._counts.clear()
            with self._motion_lock:
                self._trace.clear()
            self._events = SimpleQueue()

    def snapshot(self):
        with self._cv:
            if self._hidden:
                return Diagnostics(self._state, 0, Motion(), (0,0,0,0), (), (), ())
            counts = tuple(self._counts[key] for key in ('requests','done','rejected','unknown'))
            with self._motion_lock:
                motion = self._motion
                trace = tuple(self._trace)
            return Diagnostics(self._state, self._sid, motion, counts,
                               tuple(self._receipts), tuple(self._protocol), trace, self._live,
                               self.port, self._config, self._diagnostics, self._can_repeat(), self._checked,
                               self._firmware_info, self._calibrated, self._last_fault, self._port_description)

    @property
    def calibrated(self):
        with self._cv:
            return self._calibrated

    def confirm_calibration(self, sid, confirmed=False):
        with self._cv:
            if confirmed is not True or not self.port or self._sid != sid:
                return False
            if self._state not in ('disarmed', 'ready'):
                return False
            self._calibrated = True
            self._emit(Receipt('inspection', session=self._sid,
                               detail='人工已确认机械限位与行程标定（仅本会话有效）'))
            return True

    def request_stop(self):
        with self._cv:
            if self._state in ('off', 'stopping') or not self._sid:
                return False
            self._stop_requested = True
            self._calibrated = False
            self._checked = False
            self._repeat_at = None
            if self._pending is not None:
                self._emit(Receipt('rejected', self._pending, self._sid, self._request,
                                   '已请求停止输出，未发送'))
                self._pending = None
            self._cv.notify()
        # Synchronize with the write-boundary gate so once request_stop() returns True,
        # no subsequent ARM/TURN frame can enter transport.write() (any write already
        # inside the gate has finished before STOP_ACCEPTED is observed).
        with self._tx_lock:
            pass
        return True

    def _is_stop_requested(self):
        return self._stop_requested

    def _on_reply(self, reply):
        if not self.port:
            return
        with self._cv:
            cfg = dict(self._config)
            home = cfg.get('home_us', 0)
            target = cfg.get('turn_us', 0)
            total = sum(cfg.get(k, 0) for k in ('outbound_ms', 'return_ms', 'turn_hold_ms', 'return_settle_ms'))
            elapsed = int(max(0, (time.monotonic() - self._started) * 1000)) if self._started and self._state == 'running' else 0
            req = reply.request or (self._request if self._state == 'running' else reply.last)
            if reply.state == 'FAULT' and reply.error != 'NONE':
                self._last_fault = reply.error
                self._calibrated = False
            running = self._state == 'running'
            with self._motion_lock:
                self._motion = Motion(reply.state, reply.target, req, elapsed, home, target, total)
                if running and reply.target:
                    if not self._trace or self._trace[-1] != (elapsed, reply.target):
                        self._trace.append((elapsed, reply.target))

    def connection(self):
        with self._cv:
            return self._state, self._sid

    def _observe(self, *values):
        # Uses _motion_lock only (never _cv) so SimTransport.write() under _tx_lock
        # keeps a strict DAG lock order: _cv -> _tx_lock -> _motion_lock.
        with self._motion_lock:
            self._motion = m = Motion(*values)
            if m.request and m.elapsed <= m.total and (not self._trace or self._trace[-1][0] != m.elapsed):
                self._trace.append((m.elapsed, m.pulse))

    def _log(self, line):
        with self._cv:
            self._protocol.append((time.strftime('%H:%M:%S'), line))

    def _emit(self, receipt):
        with self._cv:
            if self.port:
                receipt = replace(receipt, hardware=True)
            if self._hidden and receipt.phase != 'off':
                return
            if self._hidden:
                receipt = Receipt('off')
            if receipt.phase in ('done','rejected','unknown'):
                self._counts[receipt.phase] += 1
            if receipt.event:
                live = self._live
                if receipt.phase == 'pending' or not receipt.request:
                    live = replace(live, triggered=live.triggered+1)
                if receipt.phase == 'pending':
                    live = replace(live, event=receipt.event, request=receipt.request,
                                   accepted_ms=None, done_ms=None)
                elif receipt.phase == 'accepted':
                    live = replace(live, accepted_ms=receipt.latency_ms)
                elif receipt.phase == 'done':
                    live = replace(live, done=live.done+1, done_ms=receipt.latency_ms)
                elif receipt.phase == 'rejected':
                    live = replace(live, rejected=live.rejected+1)
                elif receipt.phase == 'unknown':
                    live = replace(live, unknown=live.unknown+1)
                self._live = live
            self._receipts.append((time.strftime('%H:%M:%S'), receipt))
            self._events.put(receipt)

    @property
    def state(self):
        with self._cv:
            return self._state

    def drain(self):
        while True:
            try:
                yield self._events.get_nowait()
            except Empty:
                return

    def connect(self, port="", description=""):
        with self._cv:
            if self._state != 'off':
                return False
            if not port and self._factory is None and not simulation_available():
                raise RuntimeError('当前正式版不包含本地模拟器，请连接实机串口')
            self.port = port
            self._port_description = description
            self._control = self._repeat_at = None
            self._config = ()
            self._diagnostics = ''
            self._firmware_info = ''
            self._calibrated = False
            self._last_fault = ''
            self._stop_requested = False
            self._repeating = False
            self._hidden = False
            self._checked = False
            self._query = False
            self._fault = ''
            self._live = LiveStats()
            with self._motion_lock:
                self._motion = Motion()
                self._trace.clear()
            self._receipts.clear()
            self._protocol.clear()
            self._counts.clear()
            self._state = 'connecting'
            self._emit(Receipt('connecting'))
            self._thread = Thread(target=self._run, name='SRTP-Turner', daemon=True)
            self._thread.start()
            return True

    def _can_repeat(self):
        return (self._state == 'ready' and self._repeat_at is not None
                and time.monotonic() >= self._repeat_at)

    def supplement(self, confirmed=False):
        with self._cv:
            if confirmed is not True or not self._can_repeat():
                return False
            self._repeating = True
            self._log('人工确认未翻成功，单次补翻')
            return self._submit(0, manual=True)

    def control(self, action, values=None):
        allowed = {'ready': ('disarm', 'diagnose'), 'disarmed': ('arm', 'apply', 'defaults', 'diagnose', 'save')}
        with self._cv:
            if action in ('release_checked', 'reset_fault'):
                if self._state not in ('unknown','failed','rejected') or not self._checked:
                    return False
                self._checked = False
            elif action not in allowed.get(self._state, ()):
                return False
            self._control = (action, values, self._state)
            self._state = 'configuring'
            self._emit(Receipt('configuring', session=self._sid))
            self._cv.notify()
            return True

    def _configure(self, client, action, values, state):
        if action == 'arm':
            if self._stop_requested:
                link = load_turner_link()
                raise link.MotionAborted('启用发送前收到软件停止输出请求', sent=False)
            if _accepts_kw(client.arm, 'stop_requested'):
                client.arm(stop_requested=self._is_stop_requested)
            else:
                client.arm()
            state = 'ready'
        elif action == 'disarm':
            client.disarm()
            self._repeat_at = None
            state = 'disarmed'
        elif action == 'reset_fault':
            client.reset_fault(confirmed=True)
            self._calibrated = False
            self._last_fault = ''
            self._repeat_at = None
            state = 'disarmed'
        elif action == 'save':
            info = self._firmware_info or client.info()
            self._firmware_info = info
            if 'FLASH' not in info.split():
                raise ValueError('设备未启用 Flash 存储')
            client.save_config()
            self._firmware_info = client.info()
        elif action == 'diagnose':
            info = client.info()
            self._firmware_info = info
            stats = client.stats()
            fields = ('开机毫秒','请求','完成','忙碌','重复','上次耗时 ms','CRC 错误',
                      '缓冲区溢出','接收丢失','超时','发送失败','故障码')
            self._diagnostics = info + '\n' + '    '.join(
                f'{name} {number}' for name,number in zip(fields,stats.values()))
        else:
            config = client.defaults() if action == 'defaults' else client.set_config(values)
            self._config = tuple(config.items())
            self._calibrated = False
            client.motion_timeout = config['timeout_ms']/1000 + 3
            if self.port:
                with self._motion_lock:
                    self._motion = Motion(self._motion.phase, self._motion.pulse, self._motion.request,
                                          0, config['home_us'], config['turn_us'],
                                          sum(config[k] for k in ('outbound_ms','return_ms','turn_hold_ms','return_settle_ms')))
        return state

    def _perform_stop(self, client):
        with self._cv:
            self._stop_requested = False
            self._calibrated = False
            self._checked = False
            self._repeat_at = None
        if not hasattr(client, 'stop'):
            client.blocked = True
            client.ready = False
            with self._cv:
                self._last_fault = '不支持软件 STOP'
                if self._state != 'stopping':
                    self._state = 'unknown'
                self._emit(Receipt('unknown', session=self._sid,
                                   detail='当前连接不支持软件停止输出，已锁定后续动作；请直接检查设备或物理断电。'))
            return
        try:
            reply = client.stop()
            if getattr(reply, 'state', None) == 'FAULT' and getattr(reply, 'error', None) == 'LINK':
                with self._cv:
                    self._last_fault = 'LINK（软件停止输出）'
                    if self._state != 'stopping':
                        self._state = 'failed'
                    self._emit(Receipt('failed', session=self._sid,
                                       detail='已执行软件停止输出（PWM 已关闭，进入 LINK 故障锁定）。不能替代物理断电；请先只读查询并核实后恢复。'))
            else:
                client.blocked = True
                client.ready = False
                with self._cv:
                    self._last_fault = f'停止状态异常（{getattr(reply, "state", "?")} / {getattr(reply, "error", "?")}）'
                    if self._state != 'stopping':
                        self._state = 'unknown'
                    self._emit(Receipt('unknown', session=self._sid,
                                       detail='停止输出未确认故障锁定，结果未知，已锁定后续动作；请直接检查设备或物理断电。'))
        except Exception as exc:
            client.blocked = True
            client.ready = False
            with self._cv:
                self._last_fault = f'停止异常：{exc}'
                if self._state != 'stopping':
                    self._state = 'unknown'
                self._emit(Receipt('unknown', session=self._sid,
                                   detail=f'停止输出失败或回执丢失（{exc}），结果未知，已锁定后续动作；请直接检查设备或物理断电。'))

    def inspect(self):
        with self._cv:
            if self._state not in ('unknown', 'rejected', 'failed') or not self._sid:
                return False
            self._checked = False
            self._query = True
            self._cv.notify()
            return True

    def trial(self, fault=''):
        # Event zero denotes an explicit operator trial, never a vision event.
        if fault not in ('', 'lost', 'timeout', 'reset_device', 'unplug'):
            raise ValueError('未知故障')
        with self._cv:
            if self._state == 'ready':
                self._fault = fault
            return self._submit(0, manual=True)

    def submit(self, event):
        return self._submit(event, manual=False)

    def _submit(self, event, manual):
        started = time.monotonic()
        with self._cv:
            self._counts['requests'] += 1
            duplicate = not manual and event <= self._last
            self._last = max(event, self._last)
            if duplicate or self._state != 'ready':
                reason = '重复或过期事件' if duplicate else '设备未就绪或忙碌'
                self._emit(Receipt('rejected', event, self._sid, detail=reason))
                return False
            self._repeat_at = None
            self._pending = event
            self._started = started
            with self._motion_lock:
                self._trace.clear()
            self._state = 'pending'
            self._emit(Receipt('pending', event, self._sid, self._request))
            self._cv.notify()
            return True

    def disconnect(self):
        with self._cv:
            if self._state in ('off', 'stopping'):
                return
            self._state = 'stopping'
            if self._pending is not None:
                self._emit(Receipt('rejected', self._pending, self._sid,
                                         self._request, '已断开，未发送'))
                self._pending = None
            self._cv.notify()

    def close(self, timeout=4):
        self.disconnect()
        thread = self._thread
        if thread:
            thread.join(timeout)
        return not thread or not thread.is_alive()

    def _run(self):
        client = None
        try:
            client, rejected = serial_client(self.port) if self.port else (self._factory or simulator)()
            if self.state == 'stopping':
                return
            if hasattr(client, 'transport'):
                client.log = self._log
                if hasattr(client, 'write_lock'):
                    client.write_lock = self._tx_lock
                if hasattr(client, 'on_reply'):
                    client.on_reply = self._on_reply
                if not self.port:
                    client.transport.monitor(self._observe)
                else:
                    info = client.info()
                    self._firmware_info = info
                    if 'WATCH' not in info.split():
                        raise RuntimeError('请使用支持断联监测的新版固件')
            client.open_session()
            if self.state == 'stopping':
                return
            if not self._firmware_info and hasattr(client, 'info'):
                self._firmware_info = client.info()
            if hasattr(client, 'get_config'):
                cfg = client.get_config()
                self._config = tuple(cfg.items())
                client.motion_timeout = cfg['timeout_ms']/1000 + 3
                if self.port:
                    with self._motion_lock:
                        self._motion = Motion('DISARMED', 0, 0, 0, cfg['home_us'], cfg['turn_us'],
                                              sum(cfg[k] for k in ('outbound_ms','return_ms','turn_hold_ms','return_settle_ms')))
            if self.port:
                client.watch()
            else:
                client.arm()
            with self._cv:
                if self._state == 'stopping':
                    return
                self._sid = client.session
                self._request = client.next_id
                self._state = 'disarmed' if self.port else 'ready'
                self._emit(Receipt(self._state, session=self._sid))
            while True:
                with self._cv:
                    self._cv.wait_for(lambda: self._state in ('pending', 'stopping', 'configuring') or self._query or self._stop_requested,
                                      timeout=1 if self._state in ('ready','disarmed') and hasattr(client, 'status') else None)
                    stop_now = self._stop_requested
                    if not stop_now and self._state == 'stopping':
                        return
                    expected = self._state.upper()
                    control, self._control = self._control, None
                    query, self._query = self._query, False
                    event, self._pending = self._pending, None
                    if not stop_now and event is not None:
                        self._state = 'running'
                if stop_now:
                    self._perform_stop(client)
                    if self.state == 'stopping':
                        return
                    continue
                if control:
                    if self._stop_requested:
                        self._perform_stop(client)
                        if self.state == 'stopping':
                            return
                        continue
                    try:
                        if control[0] == 'release_checked':
                            client.release_checked(confirmed=True)
                            self._calibrated = False
                            self._last_fault = ''
                            self._emit(Receipt('inspection',session=self._sid,detail='原会话已释放'))
                            return
                        state = self._configure(client, *control)
                        message = '操作完成'
                    except Exception as exc:
                        if self._stop_requested or exc.__class__.__name__ == 'MotionAborted':
                            sent_before_stop = getattr(exc, 'sent', True)
                            if control[0] == 'arm':
                                self._emit(Receipt('unknown' if sent_before_stop else 'rejected',
                                                   session=self._sid,
                                                   detail=('启用已发送后请求软件停止输出，结果未知'
                                                           if sent_before_stop else '启用发送前已收到软件停止输出请求，未发送')))
                            self._perform_stop(client)
                            if self.state == 'stopping':
                                return
                            continue
                        message = str(exc)
                        if isinstance(exc,(rejected,ValueError)) and not client.blocked:
                            state = control[2]
                        else:
                            state = 'failed'
                            self._calibrated = False
                            self._last_fault = message
                            self._checked = False
                    if self._stop_requested:
                        self._perform_stop(client)
                        if self.state == 'stopping':
                            return
                        continue
                    with self._cv:
                        if self._state != 'stopping':
                            self._state = state
                            self._emit(Receipt('failed' if state=='failed' else 'inspection',
                                               session=self._sid, detail=message))
                elif event is not None:
                    if self._fault:
                        client.transport.fault, self._fault = self._fault, ''
                    self._execute(client, rejected, event)
                    if self.state == 'stopping':
                        return
                else:
                    if self._stop_requested:
                        self._perform_stop(client)
                        if self.state == 'stopping':
                            return
                        continue
                    try:
                        reply = client.inspect_session() if query else client.status()
                        if query:
                            self._checked = (reply.state in ('READY','DISARMED') or
                                             (reply.state=='FAULT' and reply.error in ('TIMEOUT','LINK')))
                            if reply.error != 'NONE':
                                self._last_fault = reply.error
                            detail = f'{reply.state} · LAST {reply.last} · ERROR {reply.error} · 仅供人工核对，仍锁定'
                        elif reply.state != expected:
                            self._calibrated = False
                            self._last_fault = f'状态异常变化（{reply.state}/{reply.error}）'
                            raise RuntimeError('设备离开就绪状态')
                        else:
                            continue
                    except Exception as exc:
                        self._checked = False
                        self._calibrated = False
                        detail = str(exc)
                        self._last_fault = detail
                        if not query:
                            with self._cv:
                                if self._state != 'stopping':
                                    self._state = 'failed'
                                    if self._pending is not None:
                                        self._emit(Receipt('rejected', self._pending, self._sid,
                                                           self._request, '监测异常，未发送'))
                                        self._pending = None
                                    self._emit(Receipt('failed', session=self._sid, detail=detail))
                            continue
                    self._emit(Receipt('inspection', session=self._sid, detail=detail))
        except Exception as exc:
            with self._cv:
                self._calibrated = False
                self._last_fault = str(exc)
                if self._state != 'stopping':
                    self._state = 'failed'
                    self._emit(Receipt('failed',session=self._sid,detail=str(exc)))
                    self._cv.wait_for(lambda: self._state == 'stopping')
        finally:
            try:
                if client:
                    try:
                        if self._stop_requested and client.session:
                            self._perform_stop(client)
                        elif self.port and client.session and not client.blocked:
                            client.disarm()
                            client.release()
                    finally:
                        client.close()
            except Exception as exc:
                self._emit(Receipt('failed', detail=str(exc)))
            with self._cv:
                self._emit(Receipt('off', session=self._sid))
                with self._motion_lock:
                    self._motion = Motion()
                    self._trace.clear()
                self._state = 'off'
                self._sid = self._request = 0
                self.port = ''
                self._port_description = ''
                self._firmware_info = ''
                self._calibrated = False
                self._last_fault = ''
                self._stop_requested = False
                self._config = ()
                self._diagnostics = ''

    def _execute(self, client, rejected, event):
        ids = event, self._sid, self._request

        def elapsed_ms():
            return (time.monotonic() - self._started) * 1000

        def acknowledge(reply):
            if reply.prefix == 'OK TURN ACCEPTED':
                self._emit(Receipt('accepted', *ids, latency_ms=elapsed_ms()))
            if reply.prefix != 'OK TURN DONE':
                self._emit(Receipt('running', *ids, reply.state))

        if self._stop_requested:
            with self._cv:
                self._repeating = False
                self._calibrated = False
                self._emit(Receipt('rejected', *ids, '发送前已收到软件停止输出请求，未发送'))
            self._perform_stop(client)
            return

        aborted = False
        try:
            if _accepts_kw(client.turn, 'stop_requested'):
                client.turn(on_ack=acknowledge, stop_requested=self._is_stop_requested)
            else:
                client.turn(on_ack=acknowledge)
            result = Receipt('done', *ids, latency_ms=elapsed_ms())
        except rejected as exc:
            if self._stop_requested or exc.__class__.__name__ == 'MotionAborted':
                aborted = True
                sent_before_stop = getattr(exc, 'sent', True)
                result = Receipt('unknown' if sent_before_stop else 'rejected', *ids,
                                 '执行期间已请求软件停止输出，结果未知' if sent_before_stop else '发送前已收到软件停止输出请求，未发送')
            else:
                result = Receipt('unknown' if client.blocked else 'rejected', *ids, str(exc))
                self._last_fault = str(exc)
        except Exception as exc:
            if self._stop_requested or exc.__class__.__name__ == 'MotionAborted':
                aborted = True
                sent_before_stop = getattr(exc, 'sent', True)
                result = Receipt('unknown' if sent_before_stop else 'rejected', *ids,
                                 '执行期间已请求软件停止输出，结果未知' if sent_before_stop else '发送前已收到软件停止输出请求，未发送')
            else:
                result = Receipt('unknown', *ids, str(exc))
                self._last_fault = str(exc)
        if aborted or self._stop_requested:
            with self._cv:
                self._repeating = False
                self._calibrated = False
                self._request = client.next_id
                # Emit truthful outcome of the turn itself (done if already finished, rejected if unsent, unknown if sent)
                self._emit(result)
            self._perform_stop(client)
            return
        with self._cv:
            if result.phase == 'done' and not self._repeating:
                self._repeat_at = time.monotonic() + 2.5
            self._repeating = False
            if result.phase in ('unknown', 'rejected'):
                self._calibrated = False
            self._emit(result)
            if self._state != 'stopping':
                self._request = client.next_id
                self._state = 'ready' if result.phase == 'done' else result.phase
