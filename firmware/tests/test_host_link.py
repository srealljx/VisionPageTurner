"""End-to-end tests: Python sender vs existing firmware C, plus line failures."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'host'))
from turner_link import Client, FrameReader, OutcomeUnknown, Rejected, encode
from sim_transport import SimTransport


class FilterTransport:
    def __init__(self, inner, filter_bytes):
        self.inner = inner
        self.filter_bytes = filter_bytes

    def clock(self):
        return self.inner.clock()

    def read(self, size):
        return self.filter_bytes(self.inner.read(size))

    def write(self, data):
        return self.inner.write(data)

    def close(self):
        self.inner.close()


class HostTests(unittest.TestCase):
    def setUp(self):
        self.sim = SimTransport()
        self.addCleanup(self.sim.close)
        self.client = Client(self.sim, timeout=.3, motion_timeout=3)

    def ready(self):
        self.client.open_session(42)
        self.client.arm()

    def test_stats_round_trip(self):
        self.assertIn('CURVES', self.client.info())
        self.ready()
        self.client.turn()
        stats = self.client.stats()
        self.assertEqual((stats['completed'], stats['last_ms']), (1, 1500))
        self.client.clear_stats()
        self.assertEqual(self.client.stats()['requests'], 0)

    def test_checked_release_does_not_resume_or_replay(self):
        self.ready()
        self.client.turn()
        self.sim.inject_link_fault()
        self.assertEqual(self.client.inspect_session().state,'FAULT')
        with self.assertRaises(Rejected):
            self.client.release_checked()
        self.client.release_checked(confirmed=True)
        self.assertEqual(self.count_turns(),1)
        self.assertEqual(sum(x.startswith(b'ARM ') for x in self.sim.sent),1)
        self.assertEqual(self.client.hello().session,0)
        self.assertTrue(self.client.blocked)

    def test_checked_release_refuses_reboot(self):
        self.ready()
        self.sim.reset_device()
        with self.assertRaises(OutcomeUnknown):
            self.client.release_checked(confirmed=True)
        self.assertFalse(any(x.startswith((b'CLOSE ',b'RESETFAULT ')) for x in self.sim.sent))

    def test_explicit_persistence(self):
        self.client.open_session()
        defaults = self.client.get_config()
        changed = dict(defaults,turn_us=1750)
        self.client.set_config(changed)
        self.client.save_config()
        self.client.defaults()
        self.client.arm()
        with self.assertRaises(Rejected):
            self.client.save_config()
        self.sim.reset_device()
        fresh = Client(self.sim)
        fresh.open_session()
        self.assertEqual(fresh.get_config(), changed)
        self.assertEqual(fresh.status().state,'DISARMED')

    def test_profile_round_trip(self):
        import tempfile
        from turner_link import save_profile, load_profile
        self.client.open_session()
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'profile.json'
            values = self.client.get_config()
            save_profile(path, values)
            self.assertEqual(load_profile(path), values)
            with self.assertRaises(ValueError):
                save_profile(path, dict(values, curve=True))
            self.assertEqual(load_profile(path), values)
            path.write_bytes(b'x' * 4097)
            with self.assertRaises(ValueError):
                load_profile(path)

    def test_online_settings_and_curves(self):
        self.client.open_session(0xffffffff)
        defaults = self.client.get_config()
        self.assertEqual(defaults['turn_us'], 1900)
        for change in [dict(home_us=67036), dict(curve=3), dict(timeout_ms=1500),
                       dict(turn_us=1500), dict(return_ms=111), dict(min_us=999)]:
            with self.assertRaises(Rejected):
                self.client.set_config(dict(defaults, **change))
            self.assertEqual(self.client.get_config(), defaults)
        for mode in (1, 2):
            config = dict(defaults, curve=mode, ramp_ms=100, return_ms=600, turn_us=1100)
            self.client.set_config(config)
            self.client.arm()
            with self.assertRaises(Rejected):
                self.client.defaults()
            self.client.turn()
            self.assertEqual(self.client.stats()['last_ms'], 1700)
            self.client.disarm()
        self.assertEqual(self.client.defaults(), defaults)
        self.client.release()
        self.assertEqual(self.client.hello().session, 0)

    def test_watch_stop_and_manual_reset(self):
        self.ready()
        self.client.watch()
        self.sim.advance(3100)
        with self.assertRaises(Rejected):
            self.client.status()
        with self.assertRaises(Rejected):
            self.client.reset_fault()
        self.client.reset_fault(confirmed=True)
        self.client.arm()
        self.assertEqual(self.client.stop().state, 'FAULT')
        self.client.reset_fault(confirmed=True)
        self.assertFalse(self.client.ready)
        self.assertEqual(self.count_turns(), 0)

    def count_turns(self):
        return sum(frame.startswith(b'TURN ') for frame in self.sim.sent)

    def test_monitor_reports_c_steps_without_injecting_frames(self):
        samples = []
        self.sim.monitor(lambda *sample: samples.append(sample))
        self.ready()
        self.client.turn()
        phases = list(dict.fromkeys(r[0] for r in samples if r[2] == 1))
        self.assertEqual(phases, ['OUTBOUND','HOLDING','RETURNING','SETTLING','READY'])
        self.assertEqual(samples[-1], ('READY',1500,1,1500,1500,1900,1500))
        self.assertEqual({r[1] for r in samples if r[2]}, set(range(1500,1901,20)))
        self.assertEqual(self.client.reader.bad_frames, 0)
        self.assertEqual(self.count_turns(), 1)

    def test_connect_is_read_only_and_arm_is_explicit(self):
        reply = self.client.hello()
        self.assertEqual((reply.session, reply.state, reply.target), (0, 'DISARMED', 0))
        with self.assertRaises(Rejected):
            self.client.turn()
        self.assertTrue(all(frame.startswith(b'HELLO') for frame in self.sim.sent))

    def test_full_cycle_and_increasing_ids(self):
        self.ready()
        for number in [1, 2]:
            result = self.client.turn()
            self.assertEqual((result.state, result.last), ('READY', number))
        self.assertEqual(self.count_turns(), 2)

    def test_fragmented_and_coalesced_replies(self):
        original_read = self.sim.read
        self.sim.read = lambda size: original_read(1)
        self.client.timeout = 4
        self.client.motion_timeout = 15
        self.ready()
        self.assertEqual(self.client.turn().last, 1)

    def test_crc_and_overlong_recovery(self):
        reader = FrameReader()
        good = encode('OK STATUS SID 42 REQ 0 STATE READY LAST 1 TARGET 1500 ERROR NONE')
        bad = good[:-5] + b'0000\n'
        replies = reader.feed(b'x' * 2000 + b'\n' + bad + good)
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0].last, 1)
        self.assertEqual(reader.bad_frames, 2)
        self.assertEqual(reader.buffer, b'')

    def test_reset_after_arm_blocks_motion(self):
        self.ready()
        self.sim.reset_device()
        with self.assertRaises(OutcomeUnknown):
            self.client.status()
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        with self.assertRaises(OutcomeUnknown):
            self.client.open_session()
        self.assertEqual(self.count_turns(), 0)

    def test_reset_during_motion(self):
        self.ready()
        write = self.sim.write
        def reset_on_turn(data):
            count = write(data)
            if data.startswith(b'TURN '):
                self.sim.reset_device()
            return count
        self.sim.write = reset_on_turn
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertEqual(self.count_turns(), 1)
        self.assertTrue(self.client.blocked)

    def test_lost_ack_never_retries_turn(self):
        self.ready()
        self.client.transport = FilterTransport(self.sim, lambda data: b'')
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertEqual(self.count_turns(), 1)
        self.assertEqual(self.client.pending, 1)

    def test_lost_done_event_can_use_read_only_status(self):
        self.ready()
        self.client.transport = FilterTransport(self.sim,
            lambda data: b''.join(line + b'\n' for line in data.splitlines()
                                  if not line.startswith(b'EVT DONE')))
        self.assertEqual(self.client.turn().last, 1)
        self.assertEqual(self.count_turns(), 1)

    def test_busy_traffic_does_not_extend_motion_deadline(self):
        self.ready()
        self.client.motion_timeout = .1
        noise = encode('EVT STATE SID 42 REQ 1 STATE OUTBOUND LAST 1 TARGET 1500 ERROR NONE')
        self.client.transport = FilterTransport(self.sim, lambda data: data or noise)
        start = self.sim.clock()
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertLess(self.sim.clock()-start,.15)
        self.assertEqual(self.count_turns(),1)

    def test_motion_timeout_blocks_next_request(self):
        self.ready()
        self.client.motion_timeout = .1
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertTrue(self.client.blocked)
        self.sim.advance(2000)
        self.assertEqual(self.client.status().state, 'READY')
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertEqual(self.count_turns(), 1)

    def test_disconnect_locks_actions(self):
        self.ready()
        self.sim.close()
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertTrue(self.client.blocked)

    def test_partial_write_never_reuses_id(self):
        self.ready()
        self.sim.write = lambda data: 3
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertEqual(self.client.next_id, 2)
        self.assertEqual(self.client.pending, 1)

    def test_bound_device_not_automatically_adopted(self):
        self.ready()
        another = Client(self.sim, timeout=.3)
        with self.assertRaises(Rejected):
            another.open_session(43)
        self.assertIsNone(another.session)
        self.assertEqual(self.count_turns(), 0)

    def test_busy_is_not_queued_or_retried(self):
        self.ready()
        self.sim.write(encode('TURN 42 1'))
        self.client.next_id = 2
        with self.assertRaises(Rejected):
            self.client.turn()
        self.assertEqual(self.count_turns(), 2)  # Manual TURN 1 + single client TURN 2.
        self.assertFalse(self.client.ready)
        self.assertIsNone(self.client.pending)

    def test_firmware_duplicate_done_does_not_repeat_motion(self):
        self.ready()
        self.client.turn()
        self.sim.write(encode('TURN 42 1'))
        replies = FrameReader().feed(self.sim.read(4096))
        self.assertTrue(any(r.prefix == 'OK TURN DONE' for r in replies))
        self.assertFalse(any(r.state == 'OUTBOUND' for r in replies))

    def test_fault_is_reported_and_prevents_new_motion(self):
        self.ready()
        self.sim.inject_link_fault()
        with self.assertRaises(Rejected):
            self.client.status()
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertEqual(self.client.latest.error, 'LINK')
        self.assertEqual(self.count_turns(), 0)

    def test_crc_noise_does_not_hide_following_valid_reply(self):
        self.sim.buffer[:0] = b'HELLO V1*0000\n'
        self.assertEqual(self.client.hello().state, 'DISARMED')
        self.assertEqual(self.client.reader.bad_frames, 1)

    def test_crc_command_matches_firmware_known_examples(self):
        self.assertEqual(encode('HELLO'), b'HELLO*49D6\n')
        self.assertEqual(encode('OPEN 42'), b'OPEN 42*7120\n')
        self.assertEqual(encode('TURN 42 1'), b'TURN 42 1*0E5A\n')

    def test_forged_other_session_reply_is_not_accepted(self):
        self.ready()
        self.sim.buffer[:0] = encode('OK STATUS SID 43 REQ 0 STATE READY LAST 0 TARGET 1500 ERROR NONE')
        with self.assertRaises(OutcomeUnknown):
            self.client.status()
        self.assertTrue(self.client.blocked)

    def test_protocol_frames_strict_validation_and_queued_reply_on_deadline(self):
        import protocol_frames
        with self.assertRaises(ValueError):
            protocol_frames.decode('HELLO*+001')
        with self.assertRaises(ValueError):
            protocol_frames.decode('NO_STAR')
        self.ready()
        # Even if clock is already at/past deadline, a parsed reply already in queue must be returned.
        self.client.queue.append(FrameReader().feed(
            encode('OK STATUS SID 42 REQ 0 STATE READY LAST 0 TARGET 1500 ERROR NONE'))[0])
        got = self.client._read(self.client.clock() - 1.0)
        self.assertEqual(got.prefix, 'OK STATUS')

    def test_in_motion_stop_callback_and_reply_observer(self):
        from turner_link import MotionAborted
        replies = []
        self.client.on_reply = replies.append
        self.ready()
        seen_ack = {'flag': False}
        def on_ack(reply):
            seen_ack['flag'] = True
        with self.assertRaises(MotionAborted) as cm:
            self.client.turn(on_ack=on_ack, stop_requested=lambda: seen_ack['flag'])
        self.assertTrue(cm.exception.sent)
        self.assertTrue(seen_ack['flag'])
        self.assertTrue(any(r.prefix == 'OK TURN ACCEPTED' for r in replies))
        stopped = self.client.stop()
        self.assertEqual(stopped.prefix, 'OK STOP')
        self.assertEqual(stopped.state, 'FAULT')
        self.assertEqual(stopped.error, 'LINK')
        self.assertTrue(self.client.blocked)
        recovered = self.client.reset_fault(confirmed=True)
        self.assertEqual(recovered.state, 'DISARMED')
        self.assertFalse(self.client.blocked)

    def test_pre_send_stop_cancels_arm_and_turn_without_writing_frames(self):
        from turner_link import MotionAborted
        self.client.open_session(42)
        sent_before = len(self.sim.sent)
        with self.assertRaises(MotionAborted) as arm_exc:
            self.client.arm(stop_requested=lambda: True)
        self.assertFalse(arm_exc.exception.sent)
        self.assertEqual(len(self.sim.sent), sent_before)
        self.client.arm()
        sent_before_turn = len(self.sim.sent)
        next_before = self.client.next_id
        with self.assertRaises(MotionAborted) as turn_exc:
            self.client.turn(stop_requested=lambda: True)
        self.assertFalse(turn_exc.exception.sent)
        self.assertEqual(len(self.sim.sent), sent_before_turn)
        self.assertEqual(self.client.next_id, next_before)
        self.assertTrue(self.client.ready)

    def test_two_check_window_preserves_turn_state_and_partial_write_never_reuses_id(self):
        from turner_link import MotionAborted
        logged = []
        self.client.log = logged.append
        self.ready()
        before = (self.client.next_id, self.client.pending, self.client.ready)
        flag = iter([False, True])
        with self.assertRaises(MotionAborted) as exc:
            self.client.turn(stop_requested=lambda: next(flag, True))
        self.assertFalse(exc.exception.sent)
        self.assertEqual((self.client.next_id, self.client.pending, self.client.ready), before)
        self.assertEqual(self.count_turns(), 0)
        self.assertFalse(any(line.startswith('TX TURN ') for line in logged))

        # Partial write MUST consume next_id (never reuse) and lock client as blocked.
        orig_write = self.sim.write
        def partial_turn(data):
            if data.startswith(b'TURN '):
                return len(data) - 2
            return orig_write(data)
        self.sim.write = partial_turn
        with self.assertRaises(OutcomeUnknown):
            self.client.turn()
        self.assertTrue(self.client.blocked)
        self.assertFalse(self.client.ready)
        self.assertEqual(self.client.next_id, 2)
        self.assertTrue(any(line.startswith('TX TURN ') for line in logged))
        # STOP + reset_fault never restores ready without explicit arm(), nor reuses request ID 1.
        self.sim.write = orig_write
        self.client.stop()
        recovered = self.client.reset_fault(confirmed=True)
        self.assertEqual(recovered.state, 'DISARMED')
        self.assertFalse(self.client.ready)
        self.assertEqual(self.client.next_id, 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
