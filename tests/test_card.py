import copy
import unittest

from secure_mlops.card import model_card
from secure_mlops.config import TrainConfig
from secure_mlops.gate import GatePolicy, decide
from tests.test_gate import GOOD

PRINTS = {"train": "sha256:" + "a" * 64, "validation": "sha256:" + "b" * 64, "test": "sha256:" + "c" * 64}


def card(evaluation, decision=None, **kwargs) -> str:
    decision = decision or decide(evaluation, None, GatePolicy())
    return model_card("ticket-router", "3", TrainConfig(), PRINTS, evaluation, decision, **kwargs)


class ModelCardTests(unittest.TestCase):
    def test_numbers_have_the_precision_the_gate_judged(self):
        # accuracy 0.8996 fails the 0.90 floor; three decimals would print it as 0.900 next to "failed: accuracy"
        weak = copy.deepcopy(GOOD)
        weak["accuracy"] = 0.8996
        weak["recall_by_label"]["security"] = 0.8496
        text = card(weak)
        self.assertIn("failed: accuracy, recall[security]", text)
        self.assertIn("accuracy 0.8996", text)
        self.assertIn("| security | 0.8496 |", text)
        self.assertNotIn("accuracy 0.900,", text)


if __name__ == "__main__":
    unittest.main()
