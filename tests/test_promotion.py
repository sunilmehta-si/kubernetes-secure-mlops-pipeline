import json
import tempfile
import unittest
from pathlib import Path

from secure_mlops.promotion import PromotionError, promotion_request

RELEASE = {"name": "ticket-router", "version": "4", "run_id": "abc123", "promoted": True}
GATE = {"passed": True, "failed": [], "champion_version": "3",
        "checks": [{"name": "drop in accuracy", "value": 0.002, "limit": 0.01, "passed": True, "kind": "regression"}]}
EVALUATION = {"accuracy": 0.94, "macro_f1": 0.93, "calibration_error": 0.04}


def run_dir(d: str, **files) -> Path:
    root = Path(d)
    contents = {"release.json": RELEASE, "gate.json": GATE, "evaluation.json": EVALUATION}
    for name, data in contents.items():
        (root / name).write_text(files.get(name.replace(".", "_"), json.dumps(data)))
    (root / "model_card.md").write_text("# Model card: ticket-router v4\n")
    return root


class PromotionRequestTests(unittest.TestCase):
    def test_a_finished_passing_run_gets_a_request(self):
        with tempfile.TemporaryDirectory() as d:
            body = promotion_request(run_dir(d))
        self.assertIn("# Promote ticket-router v4 to production", body)
        self.assertIn("Replaces: champion v3", body)

    def test_a_truncated_or_incomplete_run_file_is_refused_not_a_crash(self):
        cases = [("gate.json", ""), ("release.json", '{"name": "ticket-router"'), ("evaluation.json", "[]"),
                 ("gate.json", json.dumps({"failed": []})), ("evaluation.json", json.dumps({"accuracy": None}))]
        for name, text in cases:
            with self.subTest(file=name, text=text), tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(PromotionError, f"{name} is not"):
                    promotion_request(run_dir(d, **{name.replace(".", "_"): text}))

    def test_a_run_file_nested_too_deeply_is_refused_by_name_not_a_traceback(self):
        with tempfile.TemporaryDirectory() as d:        # json raises RecursionError for it, which is no ValueError
            with self.assertRaisesRegex(PromotionError, "gate.json is nested too deeply"):
                promotion_request(run_dir(d, gate_json="[" * 200_000 + "]" * 200_000))

    def test_only_a_gate_that_says_passed_true_gets_a_request(self):
        # passed was read for truth, so "false", "no" or 1 in gate.json wrote a promotion request for a model the
        # gate never passed; the gate writes a JSON boolean
        for passed in ("false", "no", 1, [False]):
            gate = {**GATE, "passed": passed, "failed": ["accuracy"]}
            with self.subTest(passed=passed), tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(PromotionError, "gate.json is not what a training run writes"):
                    promotion_request(run_dir(d, gate_json=json.dumps(gate)))


    def test_malformed_gate_checks_are_refused_by_name_not_a_traceback(self):
        # the CLI turns only PromotionError into a message: checks that were null or not objects, a regression
        # without a number, or failed naming something other than text ended in a TypeError traceback
        cases = ({"checks": None}, {"checks": ["drop in accuracy"]}, {"checks": {"name": "x"}},
                 {"checks": [{"name": "drop in accuracy", "value": None, "kind": "regression"}]},
                 {"checks": [{"name": 3, "value": 0.1, "kind": "regression"}]},
                 {"checks": [{"value": 0.1}]},
                 {"passed": False, "failed": [1]}, {"passed": False, "failed": "accuracy"})
        for change in cases:
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(PromotionError, "gate.json is not what a training run writes"):
                    promotion_request(run_dir(d, gate_json=json.dumps({**GATE, **change})))

    def test_a_pass_that_lists_a_failed_check_or_no_check_is_refused(self):
        # only passed was believed: a gate.json that says passed: true beside failed: ["accuracy"], or beside a check
        # that did not pass, wrote a request to promote a model the gate had blocked
        blocked = {**GATE["checks"][0], "passed": False}
        for change, reason in (({"failed": ["accuracy"]}, "these checks did not pass: accuracy"),
                               ({"checks": [blocked]}, "these checks did not pass: drop in accuracy"),
                               ({"checks": [{**blocked, "passed": "false"}]}, "these checks did not pass"),
                               ({"checks": []}, "it lists no checks")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(PromotionError, f"gate.json contradicts itself: .*{reason}"):
                    promotion_request(run_dir(d, gate_json=json.dumps({**GATE, **change})))
        with tempfile.TemporaryDirectory() as d:                    # a blocked model is told so, as before
            with self.assertRaisesRegex(PromotionError, r"v4 failed the evaluation gate \(drop in accuracy\)"):
                promotion_request(run_dir(d, gate_json=json.dumps({**GATE, "passed": False, "checks": [blocked],
                                                                   "failed": ["drop in accuracy"]})))

    def test_a_score_that_is_nan_or_infinite_is_refused(self):
        # json.loads reads NaN and Infinity as numbers: the approver was shown "Test accuracy nan", and a NaN drop
        # beside a real one hid it, since max() keeps whichever comes first
        for score in ("accuracy", "macro_f1", "calibration_error"):
            for value in (float("nan"), float("inf")):
                with self.subTest(score=score, value=value), tempfile.TemporaryDirectory() as d:
                    with self.assertRaisesRegex(PromotionError, "evaluation.json is not what a training run writes"):
                        promotion_request(run_dir(d, evaluation_json=json.dumps({**EVALUATION, score: value})))
        checks = [{**GATE["checks"][0], "value": float("nan")}, {**GATE["checks"][0], "name": "drop in macro_f1"}]
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(PromotionError, "gate.json is not what a training run writes"):
                promotion_request(run_dir(d, gate_json=json.dumps({**GATE, "checks": checks})))

    def test_a_champion_version_written_as_a_number_is_named_as_the_card_names_it(self):
        with tempfile.TemporaryDirectory() as d:
            body = promotion_request(run_dir(d, gate_json=json.dumps({**GATE, "champion_version": 3})))
        self.assertIn("Replaces: champion v3", body)


    def test_a_model_card_from_another_version_is_refused(self):
        # training writes release.json, gate.json and evaluation.json before model_card.md into the same directory;
        # a run that stopped between them left the last run's card, and the request showed v4's results with v3's
        # card for the approver to sign off
        for card in ("# Model card: ticket-router v3\n", "# Model card: other-model v4\n", "no heading\n", ""):
            with self.subTest(card=card), tempfile.TemporaryDirectory() as d:
                root = run_dir(d)
                (root / "model_card.md").write_text(card)
                with self.assertRaisesRegex(PromotionError, "model_card.md is not the card of ticket-router v4"):
                    promotion_request(root)


    def test_a_release_without_a_model_name_and_version_is_refused(self):
        # release.json only had to have the keys: a null name or version became "# Promote None vNone to
        # production", and a run_id of null "MLflow run: `None`", for an approver to sign off
        for change in ({"name": None}, {"name": ""}, {"name": 7}, {"version": None}, {"version": True},
                       {"version": 4.5}, {"run_id": None}, {"run_id": ""}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                with self.assertRaisesRegex(PromotionError, "release.json is not what a training run writes"):
                    promotion_request(run_dir(d, release_json=json.dumps({**RELEASE, **change})))
        with tempfile.TemporaryDirectory() as d:                    # an integer version, as the server reads it
            self.assertIn("Promote ticket-router v4 ", promotion_request(run_dir(d, release_json=json.dumps(
                {**RELEASE, "version": 4}))))


if __name__ == "__main__":
    unittest.main()
