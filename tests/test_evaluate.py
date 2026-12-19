import unittest

import numpy as np
import pandas as pd

from secure_mlops.config import TrainConfig
from secure_mlops.data import LABELS, DataSpec, generate
from secure_mlops.dataset import split
from secure_mlops.evaluate import calibration_error, evaluate
from secure_mlops.train import train

SPLITS = split(pd.DataFrame(generate(DataSpec(n=1500))))
MODEL = train(SPLITS.train, TrainConfig())


class EvaluateTests(unittest.TestCase):
    def test_report_has_overall_per_label_slices_and_latency(self):
        r = evaluate(MODEL, SPLITS.test)
        self.assertEqual(r["n"], len(SPLITS.test))
        self.assertEqual(set(r["recall_by_label"]), set(LABELS))
        self.assertIn("channel=chat", r["slices"])
        self.assertIn("length=short", r["slices"])
        self.assertEqual(sum(v["n"] for k, v in r["slices"].items() if k.startswith("tier=")), r["n"])
        self.assertLess(r["latency_ms"]["p50"], r["latency_ms"]["p95"] + 1e-9)
        self.assertGreater(r["latency_ms"]["p95"], 0)
        self.assertNotIn("latency_ms", evaluate(MODEL, SPLITS.test, measure_latency=False))

    def test_calibration_error(self):
        classes = ["a", "b"]
        perfect = np.array([[1.0, 0.0], [0.0, 1.0]])
        self.assertEqual(calibration_error(perfect, np.array(["a", "b"]), classes), 0.0)
        overconfident = np.array([[0.99, 0.01]] * 4)
        self.assertGreater(calibration_error(overconfident, np.array(["a", "b", "b", "b"]), classes), 0.7)


class _Oracle:
    """Routes every ticket to its true team: every score must come out perfect."""
    classes_ = np.array(sorted(LABELS))

    def __init__(self, frame):
        self.truth = dict(zip(frame["text"], frame["label"]))

    def predict(self, x):
        return np.array([self.truth[t] for t in x["text"]])

    def predict_proba(self, x):
        return np.array([[1.0 if c == self.truth[t] else 0.0 for c in self.classes_] for t in x["text"]])


class PerfectScoresTests(unittest.TestCase):
    def test_a_slice_without_some_teams_is_not_marked_down_for_them(self):
        rows = [{"text": f"ticket {i} about {lab}", "channel": "email", "tier": "free", "label": lab}
                for i, lab in enumerate(LABELS * 4)]
        rows += [{"text": f"enterprise ticket {i}", "channel": "chat", "tier": "enterprise", "label": lab}
                 for i, lab in enumerate(["billing", "security"] * 4)]
        frame = pd.DataFrame(rows)
        r = evaluate(_Oracle(frame), frame, measure_latency=False)
        self.assertEqual(r["macro_f1"], 1.0)
        self.assertEqual(r["slices"]["tier=enterprise"]["macro_f1"], 1.0)
        self.assertEqual(r["slices"]["channel=chat"]["macro_f1"], 1.0)


class LatencyTests(unittest.TestCase):
    def test_percentiles_are_nearest_rank_as_in_the_load_report(self):
        from unittest import mock

        from secure_mlops import evaluate as ev
        ticks = iter([x for i in range(1, 11) for x in (i, i + i / 1000)])   # calls take 1..10 ms
        clock = mock.Mock(perf_counter=lambda: next(ticks))
        frame = SPLITS.test.head(10)
        with mock.patch.object(ev, "time", clock), mock.patch.object(MODEL, "predict", lambda x: None, create=True):
            r = ev.latency_ms(MODEL, frame)
        self.assertEqual(r, {"p50": 5.0, "p95": 10.0})      # 10 calls: p95 is the slowest, as smlops load takes it
