import json
import tempfile
import unittest
from pathlib import Path

from secure_mlops.data import DataSpec
from secure_mlops.dataset import read
from secure_mlops.retrain import combine, retrain_reasons
from secure_mlops.steps import StepError, prepare


class CombineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.base, cls.recent = Path(cls.dir.name, "base"), Path(cls.dir.name, "recent")
        prepare(DataSpec(n=1000, seed=7), cls.base)
        prepare(DataSpec(n=1000, seed=11, drift=0.6), cls.recent)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_trains_on_both_and_judges_on_recent_traffic_only(self):
        out = Path(self.dir.name, "combined")
        manifest = combine(self.base, self.recent, out)
        train, test = read(out, "train"), read(out, "test")
        self.assertTrue(train["ticket_id"].str.startswith("T007-").any())
        self.assertTrue(train["ticket_id"].str.startswith("T011-").any())
        self.assertTrue(test["ticket_id"].str.startswith("T011-").all())
        self.assertFalse(train["text"].isin(set(test["text"])).any())          # no test text leaks into training
        self.assertEqual(manifest["rows"]["test"], len(read(self.recent, "test")))
        self.assertEqual(json.loads((out / "manifest.json").read_text()), manifest)

    def test_the_same_tickets_twice_are_refused(self):
        with self.assertRaisesRegex(StepError, "share ticket ids"):
            combine(self.base, self.base, Path(self.dir.name, "twice"))

    def test_a_ticket_in_two_combined_splits_is_refused(self):
        # A ticket the base trained on, exported again in the recent validation split, would sit in both training
        # and validation: early stopping and thresholds would be tuned on a ticket the model has seen.
        import shutil
        recent = Path(self.dir.name, "recent-overlap")
        shutil.copytree(self.recent, recent)
        seen = (self.base / "train.csv").read_text().splitlines()[1]
        with open(recent / "validation.csv", "a") as f:
            f.write(seen + "\n")
        with self.assertRaisesRegex(StepError, f"{seen.split(',')[0]} is in both train and validation"):
            combine(self.base, recent, Path(self.dir.name, "overlap"))

    def test_a_test_ticket_differing_only_in_case_or_spacing_is_kept_out_of_training(self):
        # combine dropped only training tickets with exactly a test ticket's text; the vectorizer lowercases and
        # splits on whitespace, so the same ticket in other case or spacing still leaked into training
        import shutil
        base = Path(self.dir.name, "base-cased")
        shutil.copytree(self.base, base)
        held_out = read(self.recent, "test")["text"].iloc[0]
        train = read(base, "train")
        train.loc[0, "text"] = "  " + held_out.upper().replace(" ", "   ") + " "
        train.to_csv(base / "train.csv", index=False, lineterminator="\n")
        out = Path(self.dir.name, "combined-cased")
        manifest = combine(base, self.recent, out)
        seen = {" ".join(t.casefold().split()) for t in read(out, "train")["text"]}
        self.assertNotIn(" ".join(held_out.casefold().split()), seen)
        self.assertGreaterEqual(manifest["combined"]["removed_for_overlap_with_test"]["train"], 1)

    def test_each_split_combine_reads_must_keep_the_contract_rows_named_by_file(self):
        # combine checked only what it wrote: a column the export added was dropped without a word, a missing text
        # column ended in a bare KeyError, and a bad label in the recent data was blamed on the combined split
        import shutil
        cases = (("extra column", "train", lambda f: f.assign(agent_note="x"), "agent_note"),
                 ("no text column", "test", lambda f: f.drop(columns=["text"]), "text"),
                 ("bad label", "validation", lambda f: f.assign(label=f["label"].str.title()), "label"))
        for case, name, change, named in cases:
            with self.subTest(case=case):
                recent = Path(self.dir.name, f"recent-{case}")
                shutil.copytree(self.recent, recent)
                change(read(recent, name)).to_csv(recent / f"{name}.csv", index=False, lineterminator="\n")
                out = Path(self.dir.name, f"out-{case}")
                with self.assertRaisesRegex(StepError, rf"{name}\.csv: .*{named}"):
                    combine(self.base, recent, out)
                self.assertFalse(out.exists())                  # nothing is written from data that breaks the contract


class AlertTests(unittest.TestCase):
    def alert(self, name, status="firing", **labels):
        return {"status": status, "labels": {"alertname": name, **labels},
                "annotations": {"summary": f"{name} summary"}}

    def test_only_firing_retrain_alerts_count(self):
        payload = {"alerts": [self.alert("TicketRouterTeamMixDrifted", action="retrain"),
                              self.alert("TicketRouterNewVocabulary", status="resolved", action="retrain"),
                              self.alert("TicketRouterSlow"),
                              self.alert("TicketRouterTeamMixDrifted", action="retrain")]}
        self.assertEqual(retrain_reasons(payload), ["TicketRouterTeamMixDrifted: TicketRouterTeamMixDrifted summary"])

    def test_an_empty_or_unrelated_payload_starts_nothing(self):
        self.assertEqual(retrain_reasons({}), [])
        self.assertEqual(retrain_reasons({"alerts": [self.alert("TicketRouterDown")]}), [])


if __name__ == "__main__":
    unittest.main()


class AlertRulesStartRetrainingTests(unittest.TestCase):
    def test_exactly_the_retrain_alerts_in_alerts_yaml_start_retraining(self):
        import yaml

        from secure_mlops.relay import forwarded
        root = Path(__file__).resolve().parents[1]
        rules = [r for g in yaml.safe_load((root / "deploy/monitoring/alerts.yaml").read_text())["groups"]
                 for r in g["rules"]]
        self.assertGreaterEqual(sum(r["labels"].get("action") == "retrain" for r in rules), 3)
        for rule in rules:
            payload = {"alerts": [{"status": "firing", "labels": {"alertname": rule["alert"], **rule["labels"]},
                                   "annotations": {"summary": "s"}}]}
            starts = rule["labels"].get("action") == "retrain"
            with self.subTest(alert=rule["alert"]):
                self.assertEqual(bool(retrain_reasons(payload)), starts)       # the workflow's own check
                self.assertEqual(bool(forwarded(payload)), starts)             # what the relay sends on
