import time
import unittest
from threading import Event, get_ident
from types import SimpleNamespace

from turner import Turner


class FakeClient:
    session = 42
    next_id = 1
    blocked = False
    error = None

    def __init__(self):
        self.started, self.finish = Event(), Event()
        self.calls = []

    def record(self, name):
        self.calls.append((name, get_ident()))

    def open_session(self):
        self.record('open')

    def arm(self):
        self.record('arm')

    def turn(self, *, on_ack):
        self.record('turn')
        self.next_id += 1
        self.started.set()
        if not self.finish.wait(3):
            raise TimeoutError()
        if self.error:
            raise self.error
        on_ack(SimpleNamespace(prefix='OK TURN ACCEPTED', state='OUTBOUND'))

    def close(self):
        self.record('close')


class TurnerTests(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.device = Turner(lambda: (self.client, ValueError))
        self.addCleanup(self.device.close)
        self.addCleanup(self.client.finish.set)

    def wait_state(self, state):
        deadline = time.monotonic() + 3
        while self.device.state != state and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertEqual(self.device.state, state)

    def connect(self):
        self.assertTrue(self.device.connect())
        self.assertFalse(self.device.connect())
        self.wait_state('ready')

    def test_one_owner_no_backlog_no_duplicate_even_across_reconnect(self):
        self.assertEqual(self.device.state, 'off')
        self.assertFalse(self.device.submit(1))
        self.assertFalse(self.client.calls)
        self.connect()
        self.assertTrue(self.device.submit(2))
        self.assertTrue(self.client.started.wait(1))
        self.assertFalse(self.device.submit(3))
        self.client.finish.set()
        self.wait_state('ready')
        self.assertFalse(self.device.submit(3))
        self.assertTrue(self.device.close())
        self.assertEqual([n for n,_ in self.client.calls], ['open','arm','turn','close'])
        owners = {tid for _,tid in self.client.calls}
        self.assertEqual(len(owners), 1)
        self.assertNotIn(get_ident(), owners)
        self.connect()
        self.assertFalse(self.device.submit(2))

    def test_simulated_faults_and_inspection(self):
        import shutil
        if not shutil.which('gcc'):
            self.skipTest('requires C simulator')
        for fault in ('lost', 'timeout', 'reset_device', 'unplug'):
            with self.subTest(fault=fault):
                self.device = Turner()
                self.addCleanup(self.device.close)
                self.connect()
                self.assertTrue(self.device.trial(fault))
                self.wait_state('unknown')
                self.assertFalse(self.device.submit(2))
                self.assertTrue(self.device.inspect())
                end = time.monotonic() + 3
                while time.monotonic() < end:
                    if any(r.phase == 'inspection' for _,r in self.device.snapshot().receipts):
                        break
                    time.sleep(.01)
                else:
                    self.fail('missing read-only reply')
                self.assertEqual(self.device.state, 'unknown')
                self.assertEqual(sum('TX TURN ' in line for _,line in self.device.snapshot().protocol), 1)
                self.assertEqual(self.device.snapshot().checked, fault in ('lost','timeout'))
                if fault in ('lost','timeout'):
                    self.assertTrue(self.device.control('release_checked'))
                    self.wait_state('off')
                    self.assertEqual(sum('TX ARM ' in line for _,line in self.device.snapshot().protocol), 1)
                self.assertTrue(self.device.close())

    def test_only_one_confirmed_supplement_after_cooldown(self):
        self.connect()
        self.assertFalse(self.device.supplement(True))
        self.client.finish.set()
        self.device.submit(1)
        self.wait_state('ready')
        self.assertFalse(self.device.supplement(True))
        self.device._repeat_at = time.monotonic()-1
        self.assertFalse(self.device.supplement())
        self.assertTrue(self.device.supplement(True))
        self.wait_state('ready')
        self.assertIsNone(self.device._repeat_at)
        self.assertEqual([n for n,_ in self.client.calls].count('turn'), 2)

    def test_serial_adapter_with_c_firmware(self):
        from unittest.mock import patch
        import turner
        import shutil
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        client, rejected = turner.simulator()
        self.addCleanup(client.close)
        self.device = Turner()
        self.addCleanup(self.device.close)
        with patch('turner.serial_client',return_value=(client,rejected)):
            self.device.connect('TEST')
            self.wait_state('disarmed')
            self.assertFalse(any(x.startswith(b'ARM ') for x in client.transport.sent))
            cfg = dict(self.device.snapshot().config)
            self.assertTrue(self.device.control('apply',dict(cfg,curve=2,ramp_ms=100)))
            self.wait_state('disarmed')
            self.assertEqual(dict(self.device.snapshot().config)['curve'],2)
            self.assertTrue(self.device.control('arm'))
            self.wait_state('ready')
            self.assertFalse(self.device.control('apply',cfg))
            self.assertTrue(self.device.trial())
            self.wait_state('ready')
            self.assertTrue(self.device.control('diagnose'))
            self.wait_state('ready')
            self.assertIn('完成 1',self.device.snapshot().diagnostics)
            self.assertTrue(self.device.close())
            self.assertTrue(any(x.startswith(b'CLOSE ') for x in client.transport.sent))

    def test_unknown_locks_without_resend(self):
        self.client.error = OSError('lost reply')
        self.check_failure('unknown')

    def test_trial_does_not_consume_vision_id_or_queue_while_busy(self):
        self.connect()
        self.assertTrue(self.device.trial())
        self.assertTrue(self.client.started.wait(1))
        self.assertFalse(self.device.trial())
        self.client.finish.set()
        self.wait_state('ready')
        self.assertTrue(self.device.submit(1))
        self.wait_state('ready')
        snapshot = self.device.snapshot()
        self.assertEqual(snapshot.counts, (3,2,1,0))
        self.assertEqual((snapshot.live.triggered,snapshot.live.done,snapshot.live.rejected),(1,1,0))
        self.assertEqual([(r.event,r.request) for _,r in snapshot.receipts if r.phase=='done'],
                         [(0,1),(1,2)])
        for _ in range(100):
            self.assertFalse(self.device.submit(1))
        self.assertEqual(len(self.device.snapshot().receipts),60)
        self.assertEqual(self.device.snapshot().live.rejected,100)

    def test_busy_visual_request_does_not_replace_inflight_timing(self):
        self.connect()
        self.device.submit(7)
        self.client.started.wait(1)
        self.assertFalse(self.device.submit(8))
        self.client.finish.set()
        self.wait_state('ready')
        live=self.device.snapshot().live
        self.assertEqual((live.triggered,live.done,live.rejected),(2,1,1))
        self.assertEqual((live.event,live.request),(7,1))
        self.assertGreaterEqual(live.done_ms,live.accepted_ms)

    def test_rejection_never_retried(self):
        self.client.error = ValueError('BUSY')
        self.check_failure('rejected')

    def check_failure(self, state):
        self.connect()
        self.client.finish.set()
        self.assertTrue(self.device.submit(4))
        self.wait_state(state)
        self.assertFalse(self.device.submit(5))
        self.assertFalse(self.device.connect())
        self.assertTrue(self.device.close())
        self.assertEqual([n for n,_ in self.client.calls].count('turn'), 1)
        self.assertIn((state, 4, 42, 1), [(r.phase,r.event,r.session,r.request)
                                         for r in self.device.drain()])

    def test_disconnect_in_flight_preserves_final_receipt(self):
        self.connect()
        self.device.submit(1)
        self.assertTrue(self.client.started.wait(1))
        self.device.disconnect()
        self.assertFalse(self.device.submit(2))
        self.client.finish.set()
        self.assertTrue(self.device.close())
        self.assertEqual([r.phase for r in self.device.drain() if r.event == 1],
                         ['pending','accepted','running','done'])

    def test_account_change_hides_history_and_late_replies(self):
        self.connect()
        self.device.trial()
        self.assertTrue(self.client.started.wait(1))
        self.device.end_account()
        self.client.finish.set()
        self.assertTrue(self.device.close())
        self.assertFalse(self.device.snapshot().receipts)
        self.assertEqual(self.device.snapshot().counts, (0,0,0,0))
        self.assertFalse(any(r.session for r in self.device.drain()))
        self.connect()
        self.assertTrue(self.device.snapshot().receipts)

    def test_connect_error_can_be_dismissed(self):
        self.device = Turner(lambda: (_ for _ in ()).throw(OSError('no gcc')))
        self.addCleanup(self.device.close)
        self.device.connect()
        self.wait_state('failed')
        self.assertTrue(self.device.close())
        self.assertEqual(self.device.state, 'off')

    def test_release_mode_blocks_simulator_and_supports_serial_helpers(self):
        from unittest.mock import patch
        import turner
        link = turner.load_turner_link()
        self.assertTrue(hasattr(link, 'Client') and hasattr(link, 'SerialTransport'))
        self.assertTrue(turner.serial_available())
        with patch('serial.tools.list_ports.comports', return_value=[]):
            self.assertEqual(turner.list_serial_ports(), [])
        with patch('serial.tools.list_ports.comports', return_value=[
            SimpleNamespace(device='COM9', description='USB-SERIAL CH340'),
            SimpleNamespace(device='COM3', description='STM32 Virtual COM'),
        ]):
            self.assertEqual(turner.list_serial_ports(), [
                ('COM3', 'STM32 Virtual COM'),
                ('COM9', 'USB-SERIAL CH340'),
            ])
        with patch('turner.simulation_available', return_value=False):
            dev = Turner()
            with self.assertRaises(RuntimeError):
                dev.connect()
            self.assertEqual(dev.state, 'off')

    def test_in_motion_stop_aborts_promptly_single_owner_and_recovers(self):
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        client, rejected = turner.simulator()
        self.addCleanup(client.close)
        owners = set()
        orig_write = client.transport.write
        orig_read = client.transport.read
        def tracked_write(data):
            owners.add(get_ident())
            return orig_write(data)
        def tracked_read(size):
            owners.add(get_ident())
            return orig_read(size)
        client.transport.write = tracked_write
        client.transport.read = tracked_read
        self.device = Turner()
        self.addCleanup(self.device.close)
        with patch('turner.serial_client', return_value=(client, rejected)):
            self.device.connect('COM_STOP', description='COM_STOP · Test')
            self.wait_state('disarmed')
            snap0 = self.device.snapshot()
            self.assertIn('V1', snap0.firmware_info)
            self.assertFalse(snap0.calibrated)
            self.assertTrue(self.device.confirm_calibration(snap0.sid, confirmed=True))
            self.assertTrue(self.device.calibrated)
            self.assertTrue(self.device.control('arm'))
            self.wait_state('ready')
            t0 = time.monotonic()
            self.assertTrue(self.device.trial())
            deadline = time.monotonic() + 2
            while self.device.state != 'running' and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.device.state, 'running')
            # Request STOP while in motion — must abort well before the ~1.5s planned turn finishes!
            self.assertTrue(self.device.request_stop())
            self.wait_state('failed')
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 1.0)
            snap_stopped = self.device.snapshot()
            self.assertFalse(snap_stopped.calibrated)
            self.assertIn('LINK', snap_stopped.last_fault)
            self.assertFalse(self.device.submit(1))
            self.assertEqual(len(owners), 1)
            self.assertNotIn(get_ident(), owners)
            # Recover via inspect -> reset_fault -> disarmed (never auto-arm or auto-calibrate!)
            self.assertFalse(self.device.control('reset_fault'))
            self.assertTrue(self.device.inspect())
            end = time.monotonic() + 3
            while not self.device.snapshot().checked and time.monotonic() < end:
                time.sleep(0.01)
            self.assertTrue(self.device.snapshot().checked)
            self.assertTrue(self.device.control('reset_fault'))
            self.wait_state('disarmed')
            self.assertFalse(self.device.calibrated)
            self.assertTrue(self.device.close())

    def test_stop_lost_reply_and_disconnect_lock_unknown_never_fake_success(self):
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        for mode in ('lost_stop_reply', 'disconnect_on_stop'):
            with self.subTest(mode=mode):
                client, rejected = turner.simulator()
                client.timeout = 0.25
                self.addCleanup(client.close)
                orig_write = client.transport.write
                def failing_stop_write(data, orig=orig_write, kind=mode):
                    if data.startswith(b'STOP '):
                        if kind == 'disconnect_on_stop':
                            raise OSError('USB disconnected during STOP')
                        count = orig(data)
                        client.transport.buffer.clear()
                        client.transport.muted_until = client.transport.clock() + 10
                        return count
                    return orig(data)
                client.transport.write = failing_stop_write
                dev = Turner()
                self.addCleanup(dev.close)
                with patch('turner.serial_client', return_value=(client, rejected)):
                    dev.connect('COM_ERR')
                    end = time.monotonic() + 3
                    while dev.state != 'disarmed' and time.monotonic() < end:
                        time.sleep(0.01)
                    self.assertTrue(dev.control('arm'))
                    end = time.monotonic() + 3
                    while dev.state != 'ready' and time.monotonic() < end:
                        time.sleep(0.01)
                    self.assertTrue(dev.request_stop())
                    end = time.monotonic() + 3
                    while dev.state != 'unknown' and time.monotonic() < end:
                        time.sleep(0.01)
                    self.assertEqual(dev.state, 'unknown')
                    self.assertTrue(client.blocked)
                    self.assertFalse(dev.submit(1))
                    texts = [str(r) for _, r in dev.snapshot().receipts]
                    self.assertTrue(any('结果未知' in t for t in texts))
                    self.assertFalse(any('已执行软件停止输出' in t for t in texts))
                    self.assertTrue(dev.close())

    def test_calibration_reset_on_param_change_reconnect_and_account_change(self):
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        client, rejected = turner.simulator()
        self.addCleanup(client.close)
        self.device = Turner()
        self.addCleanup(self.device.close)
        with patch('turner.serial_client', return_value=(client, rejected)):
            self.device.connect('COM_CAL')
            self.wait_state('disarmed')
            sid = self.device.snapshot().sid
            self.assertFalse(self.device.calibrated)
            self.assertFalse(self.device.confirm_calibration(sid, confirmed=False))
            self.assertTrue(self.device.confirm_calibration(sid, confirmed=True))
            self.assertTrue(self.device.calibrated)
            # Modifying parameters MUST invalidate calibration confirmation
            cfg = dict(self.device.snapshot().config)
            self.assertTrue(self.device.control('apply', dict(cfg, outbound_ms=420)))
            self.wait_state('disarmed')
            self.assertFalse(self.device.calibrated)
            # Confirm again, then end_account MUST clear calibration & disconnect
            self.assertTrue(self.device.confirm_calibration(sid, confirmed=True))
            self.assertTrue(self.device.calibrated)
            self.device.end_account()
            self.assertFalse(self.device.calibrated)
            self.assertTrue(self.device.close())

    def test_stop_pre_send_arm_turn_and_stop_disconnect_ordering(self):
        """Formal regression matching PR #2 independent review repro_stop.py."""
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        for mode in ('ARM', 'TURN', 'STOP_DISCONNECT'):
            with self.subTest(mode=mode):
                client, rejected = turner.simulator()
                self.addCleanup(client.close)
                dev = Turner()
                self.addCleanup(dev.close)
                entered, release = Event(), Event()
                self.addCleanup(release.set)
                sent = []
                owners = set()
                orig_write = client.transport.write
                def capture(frame, orig=orig_write, log=sent, tids=owners):
                    tids.add(get_ident())
                    log.append(frame.decode().strip().split()[0])
                    return orig(frame)
                client.transport.write = capture
                orig_op = client.arm if mode == 'ARM' else client.turn
                def pause(*args, stop_requested=None, orig=orig_op, **kw):
                    entered.set()
                    self.assertTrue(release.wait(3))
                    return orig(*args, stop_requested=stop_requested, **kw)
                with patch('turner.serial_client', return_value=(client, rejected)):
                    dev.connect('COM_RACE')
                    end = time.monotonic() + 4
                    while dev.state != 'disarmed' and time.monotonic() < end:
                        time.sleep(0.005)
                    self.assertEqual(dev.state, 'disarmed')
                    if mode == 'ARM':
                        client.arm = pause
                    self.assertTrue(dev.control('arm'))
                    if mode != 'ARM':
                        end = time.monotonic() + 4
                        while dev.state != 'ready' and time.monotonic() < end:
                            time.sleep(0.005)
                        self.assertEqual(dev.state, 'ready')
                    if mode == 'TURN':
                        client.turn = pause
                        self.assertTrue(dev.trial())
                    if mode != 'STOP_DISCONNECT':
                        self.assertTrue(entered.wait(3))
                        sent.clear()
                        self.assertTrue(dev.request_stop())
                        release.set()
                        end = time.monotonic() + 4
                        while dev.state != 'failed' and time.monotonic() < end:
                            time.sleep(0.005)
                        self.assertEqual(dev.state, 'failed')
                        receipts = [r for _, r in dev.snapshot().receipts]
                        self.assertTrue(any(r.phase == 'rejected' and '未发送' in r.detail for r in receipts))
                    else:
                        with dev._cv:
                            sent.clear()
                            self.assertTrue(dev.request_stop())
                            dev.disconnect()
                        end = time.monotonic() + 4
                        while dev.state != 'off' and time.monotonic() < end:
                            time.sleep(0.005)
                        self.assertEqual(dev.state, 'off')
                        drained = list(dev.drain())
                        self.assertTrue(any(r.phase == 'failed' and 'LINK' in r.detail for r in drained))
                    self.assertEqual(sent, ['STOP'])
                    self.assertNotIn('ARM', sent)
                    self.assertNotIn('TURN', sent)
                    self.assertNotIn('DISARM', sent)
                    self.assertNotIn('CLOSE', sent)
                    self.assertNotIn('RESETFAULT', sent)
                    self.assertEqual(len(owners), 1)
                    self.assertNotIn(get_ident(), owners)
                    self.assertTrue(dev.close())

    def test_stop_racing_with_turn_completion_preserves_done_and_locks_stop(self):
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        client, rejected = turner.simulator()
        self.addCleanup(client.close)
        dev = Turner()
        self.addCleanup(dev.close)
        done_seen, release = Event(), Event()
        self.addCleanup(release.set)
        sent = []
        orig_write = client.transport.write
        def capture(frame):
            sent.append(frame.decode().strip().split()[0])
            return orig_write(frame)
        client.transport.write = capture
        orig_turn = client.turn
        def finish_then_pause(*, on_ack=None, stop_requested=None):
            reply = orig_turn(on_ack=on_ack, stop_requested=stop_requested)
            done_seen.set()
            self.assertTrue(release.wait(3))
            return reply
        with patch('turner.serial_client', return_value=(client, rejected)):
            dev.connect('COM_DONE_STOP')
            end = time.monotonic() + 4
            while dev.state != 'disarmed' and time.monotonic() < end:
                time.sleep(0.005)
            sid = dev.snapshot().sid
            self.assertTrue(dev.confirm_calibration(sid, confirmed=True))
            self.assertTrue(dev.control('arm'))
            end = time.monotonic() + 4
            while dev.state != 'ready' and time.monotonic() < end:
                time.sleep(0.005)
            client.turn = finish_then_pause
            self.assertTrue(dev.submit(9))
            self.assertTrue(done_seen.wait(4))
            sent.clear()
            self.assertTrue(dev.request_stop())
            release.set()
            end = time.monotonic() + 4
            while dev.state != 'failed' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertEqual(dev.state, 'failed')
            self.assertFalse(dev.calibrated)
            self.assertEqual(sent, ['STOP'])
            receipts = [r for _, r in dev.snapshot().receipts]
            self.assertTrue(any(r.phase == 'done' and r.event == 9 for r in receipts))
            self.assertTrue(any(r.phase == 'failed' and 'LINK' in r.detail for r in receipts))
            self.assertIsNone(dev._repeat_at)
            self.assertTrue(dev.close())

    def test_stop_lost_reply_with_close_and_account_switch_races(self):
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        # Case A: STOP reply lost + immediate close() (window exit) -> reports unknown, no DISARM/CLOSE, thread exits cleanly
        client, rejected = turner.simulator()
        client.timeout = 0.25
        self.addCleanup(client.close)
        sent = []
        orig_write = client.transport.write
        def drop_stop_reply(frame):
            sent.append(frame.decode().strip().split()[0])
            count = orig_write(frame)
            if frame.startswith(b'STOP '):
                client.transport.buffer.clear()
                client.transport.muted_until = client.transport.clock() + 10
            return count
        client.transport.write = drop_stop_reply
        dev = Turner()
        self.addCleanup(dev.close)
        with patch('turner.serial_client', return_value=(client, rejected)):
            dev.connect('COM_CLOSE_STOP')
            end = time.monotonic() + 4
            while dev.state != 'disarmed' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue(dev.control('arm'))
            end = time.monotonic() + 4
            while dev.state != 'ready' and time.monotonic() < end:
                time.sleep(0.005)
            with dev._cv:
                sent.clear()
                self.assertTrue(dev.request_stop())
                dev.disconnect()
            self.assertTrue(dev.close(timeout=4))
            self.assertEqual(dev.state, 'off')
            self.assertEqual(sent, ['STOP'])
            self.assertTrue(client.blocked)
            drained = list(dev.drain())
            self.assertTrue(any(r.phase == 'unknown' and '结果未知' in r.detail for r in drained))
            self.assertFalse(any(r.phase == 'failed' and '已执行软件停止输出' in r.detail for r in drained))

        # Case B: STOP + immediate end_account() (account switch) -> still writes STOP, hides old receipts, clears auth
        client2, rejected2 = turner.simulator()
        self.addCleanup(client2.close)
        sent2 = []
        orig_write2 = client2.transport.write
        def capture2(frame):
            sent2.append(frame.decode().strip().split()[0])
            return orig_write2(frame)
        client2.transport.write = capture2
        dev2 = Turner()
        self.addCleanup(dev2.close)
        with patch('turner.serial_client', return_value=(client2, rejected2)):
            dev2.connect('COM_ACCT_STOP')
            end = time.monotonic() + 4
            while dev2.state != 'disarmed' and time.monotonic() < end:
                time.sleep(0.005)
            sid2 = dev2.snapshot().sid
            self.assertTrue(dev2.confirm_calibration(sid2, confirmed=True))
            self.assertTrue(dev2.control('arm'))
            end = time.monotonic() + 4
            while dev2.state != 'ready' and time.monotonic() < end:
                time.sleep(0.005)
            with dev2._cv:
                sent2.clear()
                self.assertTrue(dev2.request_stop())
                dev2.end_account()
            self.assertTrue(dev2.close(timeout=4))
            self.assertEqual(dev2.state, 'off')
            self.assertFalse(dev2.calibrated)
            self.assertEqual(sent2, ['STOP'])
            self.assertTrue(client2.blocked)
            self.assertFalse(dev2.snapshot().receipts)
            self.assertFalse(any(r.session for r in dev2.drain()))

    def test_write_boundary_before_lock_in_flight_write_and_tx_log_window(self):
        """Covers RC2 P0 write-boundary races: pre-lock encode pause, in-write pause, and TX log pause."""
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        link = turner.load_turner_link()

        # 1. Pause RIGHT BEFORE write_lock (inside encode) -> STOP wins, 0 ARM/TURN written, next_id untouched.
        for command in ('ARM', 'TURN'):
            with self.subTest(boundary='pre_lock', command=command):
                client, rejected = turner.simulator()
                self.addCleanup(client.close)
                dev = Turner()
                self.addCleanup(dev.close)
                entered, resume = Event(), Event()
                self.addCleanup(resume.set)
                trace = []
                orig_write = client.transport.write
                def capture(data, orig=orig_write, log=trace):
                    log.append(data.decode().split()[0])
                    return orig(data)
                client.transport.write = capture
                orig_encode = link.encode
                def paused_encode(body, orig=orig_encode, cmd=command, ent=entered, res=resume):
                    frame = orig(body)
                    if body.startswith(cmd + ' '):
                        ent.set()
                        self.assertTrue(res.wait(4))
                    return frame
                with patch('turner.serial_client', return_value=(client, rejected)):
                    dev.connect('COM_PRELOCK')
                    end = time.monotonic() + 4
                    while dev.state != 'disarmed' and time.monotonic() < end:
                        time.sleep(0.005)
                    if command == 'TURN':
                        self.assertTrue(dev.control('arm'))
                        end = time.monotonic() + 4
                        while dev.state != 'ready' and time.monotonic() < end:
                            time.sleep(0.005)
                    next_before = client.next_id
                    trace.clear()
                    with patch.object(link, 'encode', side_effect=paused_encode):
                        self.assertTrue(dev.control('arm') if command == 'ARM' else dev.trial())
                        self.assertTrue(entered.wait(3))
                        # Snapshot stays responsive and STOP returns immediately without waiting on encode.
                        self.assertIsNotNone(dev.snapshot())
                        self.assertTrue(dev.request_stop())
                        trace.append('STOP_ACCEPTED')
                        resume.set()
                        end = time.monotonic() + 4
                        while dev.state != 'failed' and time.monotonic() < end:
                            time.sleep(0.005)
                    self.assertEqual(dev.state, 'failed')
                    self.assertEqual(trace, ['STOP_ACCEPTED', 'STOP'])
                    self.assertEqual(client.next_id, next_before)
                    self.assertFalse(any(line.startswith('TX ' + command + ' ') for _, line in dev.snapshot().protocol))
                    self.assertTrue(dev.close())

        # 2. Pause INSIDE transport.write (write already started) -> write finishes before STOP_ACCEPTED,
        #    snapshot() never blocks during write, and STOP runs immediately without waiting for motion completion.
        for command in ('ARM', 'TURN'):
            with self.subTest(boundary='in_write', command=command):
                client, rejected = turner.simulator()
                self.addCleanup(client.close)
                dev = Turner()
                self.addCleanup(dev.close)
                in_write, release_write = Event(), Event()
                self.addCleanup(release_write.set)
                trace = []
                orig_write = client.transport.write
                def blocking_write(data, orig=orig_write, log=trace, cmd=command, ent=in_write, rel=release_write):
                    head = data.decode().split()[0]
                    if head == cmd:
                        ent.set()
                        self.assertTrue(rel.wait(4))
                    log.append(head)
                    return orig(data)
                client.transport.write = blocking_write
                with patch('turner.serial_client', return_value=(client, rejected)):
                    dev.connect('COM_INWRITE')
                    end = time.monotonic() + 4
                    while dev.state != 'disarmed' and time.monotonic() < end:
                        time.sleep(0.005)
                    if command == 'TURN':
                        self.assertTrue(dev.control('arm'))
                        end = time.monotonic() + 4
                        while dev.state != 'ready' and time.monotonic() < end:
                            time.sleep(0.005)
                    trace.clear()
                    self.assertTrue(dev.control('arm') if command == 'ARM' else dev.trial())
                    self.assertTrue(in_write.wait(3))
                    stop_done = Event()
                    def run_stop(done=stop_done, log=trace):
                        if dev.request_stop():
                            log.append('STOP_ACCEPTED')
                        done.set()
                    from threading import Thread
                    stopper = Thread(target=run_stop)
                    stopper.start()
                    # GUI snapshot MUST NOT block while transport.write holds _tx_lock.
                    t0 = time.monotonic()
                    _ = dev.snapshot()
                    self.assertLess(time.monotonic() - t0, 0.2)
                    # STOP_ACCEPTED must NOT fire before the in-flight transport.write finishes.
                    self.assertFalse(stop_done.wait(0.1))
                    release_write.set()
                    stopper.join(3)
                    self.assertTrue(stop_done.is_set())
                    end = time.monotonic() + 4
                    while dev.state != 'failed' and time.monotonic() < end:
                        time.sleep(0.005)
                    self.assertEqual(dev.state, 'failed')
                    self.assertEqual(trace, [command, 'STOP_ACCEPTED', 'STOP'])
                    if command == 'TURN':
                        self.assertEqual(client.next_id, 2)
                    self.assertTrue(dev.close())

        # 3. Pause inside client.log('TX ...') (repro_write_boundary.py window) -> no ARM/TURN after STOP_ACCEPTED.
        for command in ('ARM', 'TURN'):
            with self.subTest(boundary='tx_log', command=command):
                client, rejected = turner.simulator()
                self.addCleanup(client.close)
                dev = Turner()
                self.addCleanup(dev.close)
                entered, resume = Event(), Event()
                self.addCleanup(resume.set)
                trace = []
                orig_write = client.transport.write
                def capture(data, orig=orig_write, log=trace):
                    log.append(data.decode().split()[0])
                    return orig(data)
                client.transport.write = capture
                with patch('turner.serial_client', return_value=(client, rejected)):
                    dev.connect('COM_TXLOG')
                    end = time.monotonic() + 4
                    while dev.state != 'disarmed' and time.monotonic() < end:
                        time.sleep(0.005)
                    if command == 'TURN':
                        self.assertTrue(dev.control('arm'))
                        end = time.monotonic() + 4
                        while dev.state != 'ready' and time.monotonic() < end:
                            time.sleep(0.005)
                    old_log = client.log
                    def hook_log(msg, prev=old_log, cmd=command, ent=entered, res=resume):
                        prev(msg)
                        if msg.startswith('TX ' + cmd + ' '):
                            ent.set()
                            self.assertTrue(res.wait(4))
                    client.log = hook_log
                    trace.clear()
                    self.assertTrue(dev.control('arm') if command == 'ARM' else dev.trial())
                    self.assertTrue(entered.wait(3))
                    self.assertTrue(dev.request_stop())
                    trace.append('STOP_ACCEPTED')
                    resume.set()
                    end = time.monotonic() + 4
                    while dev.state != 'failed' and time.monotonic() < end:
                        time.sleep(0.005)
                    self.assertIn('STOP', trace)
                    self.assertIn('STOP_ACCEPTED', trace)
                    self.assertNotIn(command, trace[trace.index('STOP_ACCEPTED') + 1:])
                    self.assertTrue(dev.close())

    def test_partial_write_locks_without_reusing_id_and_stop_timeout_with_disconnect(self):
        from unittest.mock import patch
        import shutil
        import turner
        if not shutil.which('gcc'):
            self.skipTest('requires gcc')
        # Case A: Partial TURN write -> locks unknown, consumes request ID 1, subsequent STOP still works.
        client, rejected = turner.simulator()
        self.addCleanup(client.close)
        orig_write = client.transport.write
        def partial_turn(data):
            if data.startswith(b'TURN '):
                return len(data) - 2
            return orig_write(data)
        client.transport.write = partial_turn
        dev = Turner()
        self.addCleanup(dev.close)
        with patch('turner.serial_client', return_value=(client, rejected)):
            dev.connect('COM_PARTIAL')
            end = time.monotonic() + 4
            while dev.state != 'disarmed' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue(dev.control('arm'))
            end = time.monotonic() + 4
            while dev.state != 'ready' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue(dev.trial())
            end = time.monotonic() + 4
            while dev.state != 'unknown' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertEqual(dev.state, 'unknown')
            self.assertEqual(client.next_id, 2)
            self.assertTrue(client.blocked)
            self.assertFalse(dev.submit(1))
            self.assertTrue(dev.request_stop())
            end = time.monotonic() + 4
            while dev.state != 'failed' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertEqual(client.next_id, 2)
            self.assertTrue(dev.close())

        # Case B: In-motion TURN + STOP timeout + concurrent disconnect -> unknown receipt, no DISARM/CLOSE, clean exit.
        client2, rejected2 = turner.simulator()
        client2.timeout = 0.25
        self.addCleanup(client2.close)
        sent2 = []
        orig_write2 = client2.transport.write
        def drop_stop_after_turn(data):
            sent2.append(data.decode().split()[0])
            count = orig_write2(data)
            if data.startswith(b'STOP '):
                client2.transport.buffer.clear()
                client2.transport.muted_until = client2.transport.clock() + 10
            return count
        client2.transport.write = drop_stop_after_turn
        dev2 = Turner()
        self.addCleanup(dev2.close)
        with patch('turner.serial_client', return_value=(client2, rejected2)):
            dev2.connect('COM_STOP_TIMEOUT')
            end = time.monotonic() + 4
            while dev2.state != 'disarmed' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue(dev2.control('arm'))
            end = time.monotonic() + 4
            while dev2.state != 'ready' and time.monotonic() < end:
                time.sleep(0.005)
            sent2.clear()
            self.assertTrue(dev2.trial())
            end = time.monotonic() + 3
            while dev2.state != 'running' and time.monotonic() < end:
                time.sleep(0.005)
            self.assertTrue(dev2.request_stop())
            dev2.disconnect()
            self.assertTrue(dev2.close(timeout=4))
            self.assertEqual(dev2.state, 'off')
            self.assertEqual(sent2, ['TURN', 'STOP'])
            self.assertTrue(client2.blocked)
            drained = list(dev2.drain())
            self.assertTrue(any(r.phase == 'unknown' and '结果未知' in r.detail for r in drained))
            self.assertFalse(any(r.phase == 'failed' and '已执行软件停止输出' in r.detail for r in drained))
