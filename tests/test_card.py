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

    def test_intended_use_is_the_risk_registers(self):
        # the card is written from the run's records: the register entry, not a sentence fixed in the code
        import dataclasses
        from pathlib import Path

        from secure_mlops.risk import load
        entry = load("ticket-router", Path(__file__).resolve().parents[1] / "configs/models")
        entry = dataclasses.replace(entry, intended_use="Suggest a queue to the agent who triages the ticket.")
        text = card(GOOD, risk=entry)
        self.assertIn("**Intended use:** Suggest a queue to the agent who triages the ticket.", text)
        self.assertNotIn("route customer support tickets", text)

    def test_a_decision_against_a_champion_is_never_called_floors_only(self):
        # the gate report reads compared_with_champion; the card looked only for champion_version, so a decision
        # that ran every regression check but did not name the version was described as "first model, floors only"
        decision = decide(GOOD, GOOD, GatePolicy())
        text = card(GOOD, decision)
        self.assertNotIn("floors only", text)
        self.assertIn("Evaluation gate: passed (against the champion)", text)
        self.assertIn("(against champion v2)", card(GOOD, {**decision, "champion_version": "2"}))
        self.assertIn("(first model, floors only)", card(GOOD))


    def test_a_checkout_not_checked_for_changes_is_not_shown_as_clean(self):
        # provenance records code.git_dirty=unknown when git status failed or there is no checkout: a failed check
        # proves nothing, so the card must not show the commit as if the model can be rebuilt from it
        env = {"env.python": "3.12", "env.image": "img", "env.deps_hash": "sha256:d"}
        clean = card(GOOD, provenance={"code.git_commit": "abc", "code.git_dirty": "false", **env})
        self.assertIn("- Code: commit `abc`\n", clean)
        unknown = card(GOOD, provenance={"code.git_commit": "abc", "code.git_dirty": "unknown", **env})
        self.assertIn("- Code: commit `abc` (not known whether it had uncommitted changes)", unknown)
        self.assertIn("(uncommitted changes: not reproducible from the commit)",
                      card(GOOD, provenance={"code.git_commit": "abc", "code.git_dirty": "true", **env}))


if __name__ == "__main__":
    unittest.main()
