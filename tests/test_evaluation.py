import unittest
from vision.evaluation import EvaluationMetrics


class EvaluationTests(unittest.TestCase):
    def test_hits_misses_duplicates_latency_and_false_rate(self):
        metrics = EvaluationMetrics(settle=0)
        metrics.annotate('READING', 0)
        for i in range(11):
            metrics.observe(i/10, 'READING', i == 5)
        metrics.annotate('TARGET', 1.1)
        metrics.observe(1.1, 'TARGET', False)
        metrics.observe(1.6, 'TARGET', True)
        metrics.observe(1.7, 'TARGET', True)
        metrics.annotate('READING', 1.8)
        metrics.observe(1.8, 'UNKNOWN', False)
        metrics.annotate('TARGET', 2)
        metrics.observe(2., 'UNKNOWN', False)
        report = metrics.summary(3)
        self.assertEqual(report['target_trials'], 2)
        self.assertEqual(report['hit_trials'], 1)
        self.assertEqual(report['missed_trials'], 1)
        self.assertEqual(report['duplicate_target_triggers'], 1)
        self.assertEqual(report['false_triggers'], 1)
        self.assertAlmostEqual(report['mean_latency_seconds'], .5)
        self.assertAlmostEqual(report['reading_seconds'], 1.)
        self.assertAlmostEqual(report['false_triggers_per_minute'], 60.)
        self.assertEqual(report['unknown_frames'], 2)

    def test_settling_unlabeled_and_gaps(self):
        metrics = EvaluationMetrics()
        metrics.annotate('READING', 0)
        self.assertIsNone(metrics.observe(.5, 'READING', True))
        metrics.observe(1., 'READING', False)
        metrics.observe(5., 'READING', False)
        report = metrics.summary(5.)
        self.assertEqual(report['unscored_triggers'], 1)
        self.assertIsNone(report['false_triggers_per_minute'])
        self.assertEqual(report['reading_seconds'], 0.)
        self.assertIsNone(report['hit_rate'])

    def test_key_repeat_does_not_split_trial(self):
        metrics = EvaluationMetrics(settle=0)
        metrics.annotate('TARGET', 0)
        metrics.observe(0., 'TARGET', True)
        metrics.annotate('TARGET', .1)
        metrics.observe(.1, 'TARGET', False)
        self.assertEqual(metrics.summary(.2)['target_trials'], 1)
