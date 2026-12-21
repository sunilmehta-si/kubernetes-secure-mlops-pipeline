import unittest

import pandas as pd

from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split
from secure_mlops.profile import reference_profile
from secure_mlops.serve.live_drift import LiveDrift, model_vocabulary, new_word_rate
from secure_mlops.train import features, train

SPLITS = split(pd.DataFrame(generate(DataSpec(n=3000))))
MODEL = train(SPLITS.train, TrainConfig())
PROFILE = reference_profile(SPLITS.train, MODEL, SPLITS.test)
REFERENCE = PROFILE["teams"]


def watch(drift: float) -> dict:
    monitor = LiveDrift(REFERENCE, model_vocabulary(MODEL), window=500, min_tickets=200,
                        baseline_new_word_rate=PROFILE["new_word_rate"])
    batch = pd.DataFrame(generate(DataSpec(n=500, seed=303, drift=drift)))
    monitor.observe(batch["text"], MODEL.predict(features(batch)))
    return monitor.snapshot()


class LiveDriftTests(unittest.TestCase):
    def test_vocabulary_is_the_models_single_words(self):
        vocab = model_vocabulary(MODEL)
        self.assertIn("refund", vocab)
        self.assertFalse(any(" " in w for w in vocab))

    def test_clean_traffic_is_quiet_and_shifted_traffic_stands_out(self):
        clean, shifted = watch(0.0), watch(1.0)
        self.assertLess(clean["psi_predicted_team"], 0.10)
        self.assertLess(clean["new_word_ratio"], 1.15)                    # about the model's own baseline
        self.assertGreater(shifted["psi_predicted_team"], clean["psi_predicted_team"])
        self.assertGreater(shifted["new_word_ratio"], 1.3)                # the live alert threshold

    def test_nothing_is_reported_before_the_window_is_meaningful(self):
        monitor = LiveDrift(REFERENCE, model_vocabulary(MODEL), window=500, min_tickets=200)
        monitor.observe(["my parcel never arrived"] * 50, ["shipping"] * 50)
        self.assertEqual(monitor.snapshot(), {"tickets": 50, "psi_predicted_team": None, "new_word_rate": None,
                                              "new_word_ratio": None})
        with self.assertRaises(ValueError):
            LiveDrift(REFERENCE, frozenset(), window=10, min_tickets=20)

    def test_words_in_any_script_or_with_accents_are_words(self):
        # [a-z]+ found no words at all in a ticket written in another script, so a wave of them lowered the new-word
        # rate instead of raising it; and the vectorizer strips accents, so "café" is its known word "cafe"
        vocab = frozenset({"cafe", "refund"})
        self.assertEqual(new_word_rate(["Возврат денег за заказ", "返金してください"], vocab), 1.0)
        self.assertEqual(new_word_rate(["Café REFUND"], vocab), 0.0)
        monitor = LiveDrift(REFERENCE, vocab, window=10, min_tickets=2)
        monitor.observe(["refund", "Возврат денег за заказ"], ["billing"] * 2)
        self.assertEqual(monitor.snapshot()["new_word_rate"], 0.8)

    def test_the_ratio_is_taken_from_the_exact_rate_not_the_rounded_one(self):
        # the ratio divided the rate after it was rounded to 4 decimals: against a small baseline 1 new word in 7002
        # read as 0.0001, a ratio of 1.0, when it is 1.43 and over the alert threshold
        monitor = LiveDrift(REFERENCE, frozenset({"known"}), window=10, min_tickets=2, baseline_new_word_rate=0.0001)
        monitor.observe(["zzz " + "known " * 7000, "known"], ["billing"] * 2)
        snapshot = monitor.snapshot()
        self.assertEqual(snapshot["new_word_rate"], 0.0001)
        self.assertEqual(snapshot["new_word_ratio"], round(1 / 7002 / 0.0001, 3))
