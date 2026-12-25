import copy
import tempfile
import unittest
from pathlib import Path

from secure_mlops.gate import GatePolicy, decide, load_policy

ROOT = Path(__file__).resolve().parents[1]
GOOD = {"n": 450, "accuracy": 0.95, "macro_f1": 0.95, "calibration_error": 0.04, "latency_ms": {"p50": 1.0, "p95": 2.0},
        "recall_by_label": {"billing": 0.95, "technical": 0.96, "account": 0.94, "shipping": 0.95, "security": 0.93},
        "slices": {"channel=chat": {"n": 140, "accuracy": 0.94, "macro_f1": 0.94},
                   "tier=enterprise": {"n": 20, "accuracy": 0.9, "macro_f1": 0.9}}}


class GateTests(unittest.TestCase):
    def test_first_model_is_judged_on_floors(self):
        d = decide(GOOD, None, GatePolicy())
        self.assertTrue(d["passed"], d["failed"])
        self.assertFalse(d["compared_with_champion"])
        self.assertTrue(all(c["kind"] == "floor" for c in d["checks"]))

    def test_floors_fail_on_one_weak_team(self):
        weak = copy.deepcopy(GOOD)
        weak["recall_by_label"]["security"] = 0.7
        self.assertEqual(decide(weak, None, GatePolicy())["failed"], ["recall[security]"])

    def test_regression_on_a_large_slice_blocks_but_a_small_slice_does_not(self):
        challenger = copy.deepcopy(GOOD)
        challenger["slices"]["channel=chat"]["macro_f1"] = 0.88        # -0.06 on 140 tickets
        challenger["slices"]["tier=enterprise"]["macro_f1"] = 0.70     # -0.20 on 20 tickets: too few to judge
        d = decide(challenger, GOOD, GatePolicy())
        self.assertEqual(d["failed"], ["drop in macro_f1[channel=chat]"])
        self.assertNotIn("drop in macro_f1[tier=enterprise]", [c["name"] for c in d["checks"]])

    def test_equal_or_better_passes_and_test_sets_must_match(self):
        self.assertTrue(decide(GOOD, GOOD, GatePolicy())["passed"])
        with self.assertRaisesRegex(ValueError, "same test set"):
            decide(GOOD, {**GOOD, "n": 10}, GatePolicy())

    def test_committed_policy_and_unknown_keys(self):
        self.assertEqual(load_policy(ROOT / "configs/gate.yaml"), GatePolicy())
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "g.yaml"
            p.write_text("min_acuracy: 0.9\n")
            with self.assertRaisesRegex(ValueError, "unknown gate key"):
                load_policy(p)

    def test_limits_that_are_not_numbers_are_refused_when_the_policy_is_read(self):
        from secure_mlops.gate import parse_policy
        for text in ('min_accuracy: "0.9"\n', "max_drop_overall: null\n", "min_recall_per_label: true\n",
                     "min_slice_size: [30]\n"):
            with self.subTest(policy=text), self.assertRaisesRegex(ValueError, "must be a number"):
                parse_policy(text)
        self.assertEqual(parse_policy("min_accuracy: 1\nmax_latency_p95_ms: 30\n").min_accuracy, 1)

    def test_a_limit_set_twice_or_text_that_is_not_yaml_is_refused(self):
        from secure_mlops.gate import parse_policy
        # YAML keeps the last of two equal keys: a reviewer reading 0.95 would approve a gate of 0.5
        with self.assertRaisesRegex(ValueError, "g.yaml: min_accuracy is set twice; keep one"):
            parse_policy("min_accuracy: 0.95\nmin_macro_f1: 0.9\nmin_accuracy: 0.5\n", "g.yaml")
        with self.assertRaisesRegex(ValueError, "g.yaml: not valid YAML"):
            parse_policy("min_accuracy: [0.9\n", "g.yaml")

    def test_a_key_that_is_not_text_is_named_not_a_crash(self):
        from secure_mlops.gate import parse_policy
        for text in ("1: 0.9\n", "true: 0.9\nmin_acuracy: 0.9\n", "null: 0.9\n"):
            with self.subTest(policy=text), self.assertRaisesRegex(ValueError, "unknown gate key"):
                parse_policy(text)

    def test_limits_outside_their_range_are_refused(self):
        from secure_mlops.gate import parse_policy
        # .nan fails every comparison, so its check never passes; 1.5 or -0.1 as a share and inf as a latency make
        # a check that no model, or every model, meets
        for text in ("min_accuracy: .nan\n", "min_macro_f1: 1.5\n", "max_drop_overall: -0.01\n",
                     "max_calibration_error: .inf\n", "max_latency_p95_ms: .inf\n", "max_latency_p95_ms: 0\n",
                     "min_slice_size: 0\n", "min_slice_size: 2.5\n"):
            with self.subTest(policy=text), self.assertRaisesRegex(ValueError, "must be"):
                parse_policy(text)
        self.assertEqual(parse_policy("min_accuracy: 1\nmax_drop_overall: 0\nmin_slice_size: 1\n").min_slice_size, 1)

    def test_a_policy_that_is_not_utf8_is_refused_naming_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "gate.yaml")
            path.write_bytes("min_accuracy: 0.9   # d\xe9cid\xe9 en revue\n".encode("latin-1"))
            with self.assertRaisesRegex(ValueError, r"gate\.yaml: not UTF-8 text \(byte 23\)"):
                load_policy(path)

    def test_a_policy_written_as_0_false_or_an_empty_list_is_refused_not_judged_by_the_defaults(self):
        from secure_mlops.gate import parse_policy
        # `or {}` read every empty value as "no settings": a gate file holding 0, false, [] or '' judged by the defaults
        for text in ("0\n", "false\n", "[]\n", "''\n", "0.0\n"):
            with self.subTest(policy=text), self.assertRaisesRegex(ValueError, "g.yaml: expected a mapping"):
                parse_policy(text, "g.yaml")
        for text in ("", "# every limit at its default\n", "{}\n", "null\n"):      # an empty file is the defaults
            with self.subTest(policy=text):
                self.assertEqual(parse_policy(text), GatePolicy())
