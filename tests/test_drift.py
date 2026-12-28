import tempfile
import unittest
from collections import Counter
from pathlib import Path

import pandas as pd

from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split
from secure_mlops.drift import DriftPolicy, check, load_policy, markdown, psi
from secure_mlops.train import features, train

ROOT = Path(__file__).resolve().parents[1]
SPLITS = split(pd.DataFrame(generate(DataSpec(n=3000))))
MODEL = train(SPLITS.train, TrainConfig())
REF_ACC = float((MODEL.predict(features(SPLITS.validation)) == SPLITS.validation["label"]).mean())


def batch(drift, n=600):
    return pd.DataFrame(generate(DataSpec(n=n, seed=101, drift=drift)))


class DriftTests(unittest.TestCase):
    def test_psi_is_zero_for_the_same_mix_and_grows_with_shift(self):
        self.assertAlmostEqual(psi(Counter(a=50, b=50), Counter(a=5, b=5)), 0.0)
        self.assertGreater(psi(Counter(a=50, b=50), Counter(a=90, b=10)), 0.25)

    def test_clean_batch_is_ok_and_a_shifted_batch_alerts(self):
        policy = load_policy(ROOT / "configs/drift.yaml")
        clean = check(MODEL, SPLITS.train, batch(0.0), policy, REF_ACC)
        self.assertEqual((clean["level"], clean["retrain"]), ("ok", False), clean["checks"])
        shifted = check(MODEL, SPLITS.train, batch(1.0), policy, REF_ACC)
        self.assertEqual((shifted["level"], shifted["retrain"]), ("alert", True))
        levels = {c["name"]: c["level"] for c in shifted["checks"]}
        self.assertEqual((levels["psi[channel]"], levels["new word rate"]), ("alert", "alert"))
        self.assertEqual(levels["accuracy drop"], "ok")       # drift is a reason to look, not proof of harm

    def test_accuracy_is_measured_on_labelled_tickets_only_and_only_on_enough_of_them(self):
        policy = DriftPolicy()
        partly = batch(0.0).astype(str)
        partly.loc[partly.index[300:], "label"] = ""                # agents labelled 300 of 600
        report = check(MODEL, SPLITS.train, partly, policy, REF_ACC)
        drop = {c["name"]: c for c in report["checks"]}["accuracy drop"]
        self.assertEqual((report["labelled"], drop["level"]), (300, "ok"), drop)
        self.assertIn("(300 labelled)", markdown(report, "m"))
        partly.loc[partly.index[150:300], "label"] = ""             # 150: too few to measure, so no check
        report = check(MODEL, SPLITS.train, partly, policy, REF_ACC)
        self.assertNotIn("accuracy drop", [c["name"] for c in report["checks"]])

    def test_committed_policy_matches_the_defaults(self):
        self.assertEqual(load_policy(ROOT / "configs/drift.yaml"), DriftPolicy())

    def test_small_batches_and_unknown_keys_are_refused(self):
        with self.assertRaisesRegex(ValueError, "at least 200"):
            check(MODEL, SPLITS.train, batch(0.0, n=100), DriftPolicy())
        with tempfile.TemporaryDirectory() as d:
            Path(d, "d.yaml").write_text("psi_warm: 0.1\n")
            with self.assertRaisesRegex(ValueError, "unknown drift key"):
                load_policy(Path(d, "d.yaml"))

    def test_an_empty_reference_is_refused_not_divided_by(self):
        with self.assertRaisesRegex(ValueError, "reference has no tickets"):
            check(MODEL, SPLITS.train[:0], batch(0.0), DriftPolicy())
        with self.assertRaisesRegex(ValueError, "empty"):
            psi(Counter(), Counter(a=3))

    def test_a_policy_file_that_is_not_a_mapping_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for body, error in (("- psi_warn: 0.1\n", "expected a mapping"), ("psi_warn\n", "expected a mapping"),
                                ("psi_warn: 0.1\n  psi_alert: [\n", "not valid YAML")):
                with self.subTest(body=body):
                    Path(d, "d.yaml").write_text(body)
                    with self.assertRaisesRegex(ValueError, f"d.yaml: {error}"):
                        load_policy(Path(d, "d.yaml"))

    def test_thresholds_that_are_not_numbers_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for body in ("psi_warn: high\n", "psi_alert: .nan\n", "max_accuracy_drop: true\n", "min_batch: 0\n",
                         "min_batch: 12.5\n", "new_word_rate_alert: -0.1\n"):
                with self.subTest(body=body):
                    Path(d, "d.yaml").write_text(body)
                    with self.assertRaisesRegex(ValueError, f"d.yaml: {body.split(':')[0]} must be"):
                        load_policy(Path(d, "d.yaml"))
            Path(d, "d.yaml").write_text("psi_warn: 0\nmin_batch: 50\n")
            self.assertEqual(load_policy(Path(d, "d.yaml")), DriftPolicy(psi_warn=0, min_batch=50))

    def test_a_label_with_surrounding_spaces_is_the_same_team(self):
        clean = batch(0.0)
        padded = clean.assign(label=" " + clean["label"] + " ")         # "billing, " exported with a space
        def drop(b):
            return {c["name"]: c for c in check(MODEL, SPLITS.train, b, DriftPolicy(), REF_ACC)["checks"]}["accuracy drop"]
        self.assertEqual(drop(padded), drop(clean))

    def test_a_threshold_set_twice_is_refused(self):
        from secure_mlops.drift import load_policy
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "drift.yaml"
            p.write_text("psi_alert: 0.25\nmin_batch: 200\npsi_alert: 5\n")        # 5 would silence every PSI alert
            with self.assertRaisesRegex(ValueError, "psi_alert is set twice; keep one"):
                load_policy(p)

    def test_a_policy_key_that_is_not_text_is_named_not_a_crash(self):
        from secure_mlops.drift import load_policy
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "drift.yaml"
            for text in ("1: 0.2\n", "true: 0.2\npsi_alrt: 0.3\n"):
                p.write_text(text)
                with self.subTest(policy=text), self.assertRaisesRegex(ValueError, "unknown drift key"):
                    load_policy(p)

    def test_a_label_that_is_no_team_is_refused_not_counted_as_a_wrong_prediction(self):
        # feedback to the server refuses a team it does not know (422); a batch must not instead count "Billing" or
        # "sales" as the model's mistake and raise an accuracy alert that starts retraining
        clean = batch(0.0)
        for label in ("Billing", "sales"):
            bad = clean.copy()
            bad.loc[bad.index[:100], "label"] = label
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, f"'{label}'.*100 ticket"):
                check(MODEL, SPLITS.train, bad, DriftPolicy(), REF_ACC)

    def test_a_share_above_one_is_refused_since_it_would_silence_its_check(self):
        # max_accuracy_drop: 3 (meaning three points) would never alert, as a rate or a drop cannot exceed 1; the
        # gate policy refuses such shares for the same reason. PSI and the live ratios have no such ceiling.
        with tempfile.TemporaryDirectory() as d:
            for body in ("max_accuracy_drop: 3\n", "new_word_rate_warn: 1.5\n", "new_word_rate_alert: 3\n"):
                with self.subTest(body=body):
                    Path(d, "d.yaml").write_text(body)
                    with self.assertRaisesRegex(ValueError, f"{body.split(':')[0]} must be a share between 0 and 1"):
                        load_policy(Path(d, "d.yaml"))
            Path(d, "d.yaml").write_text("psi_alert: 1.5\nlive_new_word_ratio_alert: 2\nmax_accuracy_drop: 1\n")
            self.assertEqual(load_policy(Path(d, "d.yaml")),
                             DriftPolicy(psi_alert=1.5, live_new_word_ratio_alert=2, max_accuracy_drop=1))

    def test_a_missing_column_is_named_with_the_side_it_is_missing_from(self):
        # a batch exported without its tier column stopped smlops drift with "smlops: 'tier'", and a reference without
        # text with a pandas message about an Index
        clean = batch(0.0)
        for reference, current, side, column in ((SPLITS.train, clean.drop(columns=["tier"]), "batch", "tier"),
                                                 (SPLITS.train.drop(columns=["text"]), clean, "reference", "text"),
                                                 (SPLITS.train, clean.drop(columns=["channel", "text"]), "batch",
                                                  "channel, text")):
            with self.subTest(side=side, column=column):
                with self.assertRaisesRegex(ValueError, f"the {side} has no {column} column"):
                    check(MODEL, reference, current, DriftPolicy(), REF_ACC)

    def test_a_channel_or_tier_the_contract_does_not_know_is_refused_not_an_alert(self):
        # "Chat" for chat, or "pro " exported with a space, scored a PSI of 16 and an alert that starts retraining:
        # a broken export, as a label that is no team is, not traffic that changed
        clean = batch(0.0)
        for column, change in (("channel", lambda s: s.str.title()), ("tier", lambda s: s.replace("pro", "premium"))):
            bad = clean.assign(**{column: change(clean[column])})
            with self.subTest(column=column), self.assertRaisesRegex(ValueError, f"batch {column} value"):
                check(MODEL, SPLITS.train, bad, DriftPolicy(), REF_ACC)
        padded = clean.assign(tier=clean["tier"] + " ")                   # surrounding spaces, as for labels, are not
        levels = {c["name"]: c["level"] for c in check(MODEL, SPLITS.train, padded, DriftPolicy(), REF_ACC)["checks"]}
        self.assertEqual(levels["psi[tier]"], "ok")

    def test_a_warning_level_above_its_alert_level_is_refused(self):
        # psi_warn 0.3 under the default psi_alert 0.25 left no warn band at all: a PSI of 0.2 read as ok, and the
        # check went straight from ok to alert without a word about the swapped pair
        with tempfile.TemporaryDirectory() as d:
            for body, pair in (("psi_warn: 0.3\n", "psi_warn"), ("new_word_rate_warn: 0.05\n", "new_word_rate_warn"),
                               ("live_new_word_ratio_warn: 1.5\nlive_new_word_ratio_alert: 1.2\n",
                                "live_new_word_ratio_warn")):
                with self.subTest(body=body):
                    Path(d, "d.yaml").write_text(body)
                    with self.assertRaisesRegex(ValueError, f"{pair} .* is above"):
                        load_policy(Path(d, "d.yaml"))
            Path(d, "d.yaml").write_text("psi_warn: 0.25\npsi_alert: 0.25\n")        # equal: no warn band, by choice
            self.assertEqual(load_policy(Path(d, "d.yaml")).psi_warn, 0.25)

    def test_a_policy_file_that_is_a_scalar_or_an_empty_list_is_refused_not_read_as_the_defaults(self):
        # `- psi_warn: 0.1` was refused as not a mapping, but `0`, `false`, `''` and `[]` count as empty and were read
        # as no thresholds set: the batch was then judged against the defaults, as the serving objectives once were
        with tempfile.TemporaryDirectory() as d:
            for text in ("0\n", "false\n", "''\n", "[]\n"):
                with self.subTest(text=text):
                    Path(d, "d.yaml").write_text(text)
                    with self.assertRaisesRegex(ValueError, "d.yaml: expected a mapping of drift settings"):
                        load_policy(Path(d, "d.yaml"))
            for text in ("", "# nothing set\n", "{}\n"):         # no thresholds set: the defaults, as before
                Path(d, "d.yaml").write_text(text)
                self.assertEqual(load_policy(Path(d, "d.yaml")), DriftPolicy())

    def test_words_are_counted_as_the_model_and_the_live_check_read_them(self):
        # the batch check split text on [a-z]+ alone. An accented word became new ones ("café" read as "caf"), though
        # the model's vectorizer strips the accent and reads the word it knows: a batch the model routed exactly as
        # before scored a new-word rate of 0.54 and started retraining. And a ticket in another script held no words
        # at all, so a wave of them left the rate where it was, which the live check stopped doing long ago.
        def result(b):
            return {c["name"]: c["value"] for c in check(MODEL, SPLITS.train, b, DriftPolicy())["checks"]}
        clean = batch(0.0)
        accented = clean.assign(text=clean["text"].str.replace("e", "é"))
        self.assertEqual(result(accented), result(clean))
        foreign = clean.copy()
        foreign.loc[foreign.index[:300], "text"] = "не могу войти в аккаунт после обновления"
        self.assertGreater(result(foreign)["new word rate"], 0.25)       # it stayed at 0.0041
        self.assertLess(result(clean)["new word rate"], 0.01)

    def test_tickets_without_text_are_refused_not_an_alert(self):
        # an export that lost its text column's content (blank, or NaN from a join) was judged: every blank ticket was
        # routed to one team, a predicted-team PSI that starts retraining, and NaN ended in an AttributeError
        clean = batch(0.0)
        half = clean.copy()
        half.loc[half.index[:300], "text"] = "  "
        for bad, count in ((clean.assign(text=""), 600), (half, 300), (clean.assign(text=float("nan")), 600)):
            with self.subTest(count=count), \
                    self.assertRaisesRegex(ValueError, f"the batch has no text on {count} of 600 ticket"):
                check(MODEL, SPLITS.train, bad, DriftPolicy(), REF_ACC)
        with self.assertRaisesRegex(ValueError, "the reference has no text"):
            check(MODEL, SPLITS.train.assign(text=""), clean, DriftPolicy(), REF_ACC)

    def test_a_drop_of_exactly_the_limit_is_ok_whatever_the_accuracies(self):
        # 0.97 - 0.94 comes out as 0.030000000000000027 and 0.96 - 0.93 as 0.029999999999999916: the same three points,
        # the most the policy allows, raised an alert that starts retraining from one baseline and not from the other
        clean = batch(0.0, n=200)
        routed = list(MODEL.predict(features(clean)))
        def drop(baseline, wrong):
            labels = [("billing" if team != "billing" else "account") if i < wrong else team
                      for i, team in enumerate(routed)]
            report = check(MODEL, SPLITS.train, clean.assign(label=labels), DriftPolicy(), baseline)
            return {c["name"]: (c["value"], c["level"]) for c in report["checks"]}["accuracy drop"]
        self.assertEqual(drop(0.97, 12), (0.03, "ok"))          # 188 of 200 right
        self.assertEqual(drop(0.96, 14), (0.03, "ok"))          # 186 of 200
        self.assertEqual(drop(0.9701, 12), (0.0301, "alert"))
