import unittest
from vision.core import TriggerGate


class TriggerTests(unittest.TestCase):
    def drive(self, gate, label, start, count):
        return sum(gate.update(label, round(start + i * 0.1, 5)) for i in range(count))

    def test_startup_target_never_fires(self):
        self.assertEqual(self.drive(TriggerGate(), 'TARGET', 0, 40), 0)

    def test_hold_fires_once(self):
        gate = TriggerGate()
        self.drive(gate, 'READING', 0, 7)
        self.assertEqual(self.drive(gate, 'TARGET', 0.7, 40), 1)

    def test_unknown_cannot_rearm(self):
        gate = TriggerGate()
        self.drive(gate, 'READING', 0, 7)
        self.drive(gate, 'TARGET', 0.7, 10)
        self.drive(gate, 'UNKNOWN', 1.7, 40)
        self.assertEqual(self.drive(gate, 'TARGET', 5.7, 20), 0)

    def test_reading_rearms(self):
        gate = TriggerGate()
        self.drive(gate, 'READING', 0, 7)
        self.assertEqual(self.drive(gate, 'TARGET', 0.7, 30), 1)
        self.drive(gate, 'READING', 3.7, 7)
        self.assertEqual(self.drive(gate, 'TARGET', 4.4, 20), 1)

    def test_stall_cancels_dwell(self):
        gate = TriggerGate()
        self.drive(gate, 'READING', 0, 7)
        self.drive(gate, 'TARGET', 0.7, 3)
        self.assertFalse(gate.update('TARGET', 5))

    def test_tracking_loss_cancels_dwell(self):
        gate = TriggerGate()
        self.drive(gate, 'READING', 0, 7)
        self.drive(gate, 'TARGET', 0.7, 3)
        gate.update('UNKNOWN', 1.0)
        self.assertEqual(self.drive(gate, 'TARGET', 1.1, 4), 0)

    def test_ambiguous_frames_pause_without_counting_toward_dwell(self):
        gate = TriggerGate(dwell=.3, unknown_grace=.12, armed=True)
        self.assertFalse(gate.update('TARGET', 0.))
        self.assertFalse(gate.update('TARGET', .15))
        self.assertFalse(gate.update('UNKNOWN', .18, allow_unknown=True))
        self.assertEqual(gate.snapshot('UNKNOWN', .18)['state'], 'UNKNOWN_PAUSE')
        self.assertAlmostEqual(gate.snapshot('UNKNOWN', .2)['dwell_progress'], .5)
        self.assertFalse(gate.update('TARGET', .24))
        self.assertFalse(gate.update('TARGET', .36))
        self.assertTrue(gate.update('TARGET', .40))

    def test_ambiguity_budget_is_cumulative_and_tracking_loss_resets(self):
        gate = TriggerGate(unknown_grace=.12, armed=True)
        gate.update('TARGET', 0.)
        gate.update('UNKNOWN', .04, allow_unknown=True)
        gate.update('TARGET', .08)
        gate.update('UNKNOWN', .13, allow_unknown=True)
        self.assertIsNone(gate.target_since)
        gate.update('TARGET', .15)
        gate.update('UNKNOWN', .17)  # No face, invalid input, or an unscored evaluation frame.
        self.assertIsNone(gate.target_since)
        self.assertEqual(gate.reset().unknown_grace,.12)

    def test_status_progress_and_cooldown(self):
        gate = TriggerGate()
        self.assertEqual(gate.snapshot('TARGET', 0, False)['state'], 'PAUSED')
        self.assertEqual(gate.snapshot('TARGET', 0)['state'], 'NEED_READING')
        self.drive(gate, 'READING', 0, 7)
        self.drive(gate, 'TARGET', .7, 3)
        status = gate.snapshot('TARGET', .9)
        self.assertEqual(status['state'], 'TARGET_CONFIRM')
        self.assertAlmostEqual(status['dwell_progress'], .4)
        self.assertEqual(gate.last_update, .9)  # snapshot is read-only
        self.drive(gate, 'TARGET', 1., 5)
        self.assertEqual(gate.snapshot('TARGET', 1.4)['state'], 'COOLDOWN')


if __name__ == '__main__':
    unittest.main()
