import unittest
from vision.replay import compare, recording, replay


class ReplayTests(unittest.TestCase):
    def test_matched_exposure(self):
        runs = compare()['runs']
        self.assertEqual(len({r['reading_seconds'] for r in runs}), 1)
        self.assertEqual([r['hit_trials'] for r in runs], [3, 3, 1])
        self.assertEqual([r['false_triggers'] for r in runs], [1, 0, 0])
        self.assertEqual(runs[1]['events'][-1]['time'], 25)
        self.assertEqual(runs[1]['mean_latency_seconds'], 2/3)

    def test_no_labels_leak_into_gate(self):
        samples = recording()
        flipped = [('READING', label) for _, label in samples]
        times = lambda seq: [e['time'] for e in replay(seq, .5)['events']]
        self.assertEqual(times(flipped), times(samples))
        self.assertEqual(replay(flipped, .5)['false_triggers'], 3)
        self.assertIsNone(replay(flipped, .5)['hit_rate'])
