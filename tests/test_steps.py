import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mlflow
import pandas as pd

from secure_mlops import registry
from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split, write
from secure_mlops.gate import GatePolicy
from secure_mlops.steps import StepError, train_and_gate

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")


class StepsTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        mlflow.set_tracking_uri(f"sqlite:///{self.root}/mlflow.db")
        write(split(pd.DataFrame(generate(DataSpec(n=3000)))), self.root / "data")
        register = self.root / "register"
        register.mkdir()
        entry = (Path(__file__).resolve().parents[1] / "configs/models/ticket-router.yaml").read_text()
        (register / "router.yaml").write_text(entry.replace("name: ticket-router", "name: router"))
        self.env = mock.patch.dict(os.environ, {"SMLOPS_RISK_DIR": str(register)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        mlflow.set_tracking_uri("")
        self.dir.cleanup()

    def run_once(self, config=TrainConfig()):
        return train_and_gate(self.root / "data", config, GatePolicy(), "router", self.root / "out")

    def test_first_model_is_promoted_then_a_worse_one_is_blocked(self):
        first = self.run_once()
        self.assertEqual((first.version, first.promoted), ("1", True))
        worse = self.run_once(TrainConfig(c=0.05, min_df=5))
        self.assertEqual((worse.version, worse.promoted, worse.passed), ("2", False, False))
        self.assertIn("drop in accuracy", worse.failed_checks)
        self.assertEqual(registry.by_alias("router", registry.CHAMPION).version, "1")
        gate = json.loads((self.root / "out/gate.json").read_text())
        self.assertEqual((gate["compared_with_champion"], gate["champion_version"]), (True, "1"))
        self.assertIn("router v2 **failed**", (self.root / "out/gate.md").read_text())
        from secure_mlops.mlbom import summary
        bom = summary((self.root / "out/mlbom.cdx.json").read_text())
        self.assertEqual((bom["model"], bom["version"], bom["datasets"]), ("router", "2", 3))
        from mlflow import MlflowClient
        self.assertEqual(MlflowClient().get_model_version("router", "2").tags["mlbom"],
                         f"runs:/{worse.run_id}/mlbom.cdx.json")
        card = (self.root / "out/model_card.md").read_text()
        self.assertIn("# Model card: router v2", card)
        self.assertIn("Evaluation gate: failed: ", card)
        self.assertIn("against champion v1", card)
        self.assertIn("| security |", card)
        self.assertIn("synthetic tickets", card)
        self.assertRegex(card, r"- Code: commit `([0-9a-f]{40}|unknown)`")
        self.assertIn("packages `sha256:", card)
        self.assertIn("tier **minimal**", card)
        self.assertIn("- Not for: Deciding refunds", card)
        run = mlflow.get_run(worse.run_id)
        self.assertIn("model_card.md", [a.path for a in mlflow.MlflowClient().list_artifacts(run.info.run_id)])

    def test_no_training_without_a_current_risk_entry(self):
        (self.root / "register/router.yaml").unlink()
        with self.assertRaisesRegex(StepError, "no risk register entry"):
            self.run_once()
        self.assertIsNone(registry.by_alias("router", registry.CHALLENGER))

    def test_a_model_survives_the_hand_off_between_steps(self):
        from secure_mlops.steps import fit, load_model, save_model
        model = fit(self.root / "data", TrainConfig(), "router")
        save_model(model, self.root / "model")
        x = pd.DataFrame({"text": ["my account is locked after too many attempts"]})
        self.assertEqual(list(load_model(self.root / "model").predict(x)), list(model.predict(x)))
        files = {p.name for p in (self.root / "model").iterdir()}
        self.assertIn("model.skops", files)                           # never a pickle
        self.assertFalse({f for f in files if f.endswith((".pkl", ".pickle"))})

    def test_promotion_request_only_for_a_passing_model(self):
        from secure_mlops.promotion import PromotionError, promotion_request
        self.run_once()
        body = promotion_request(self.root / "out")
        self.assertIn("# Promote router v1 to production", body)
        self.assertIn("Replaces: nothing (first model)", body)
        self.assertIn("- [ ] I am not the author", body)
        self.assertIn("# Model card: router v1", body)
        self.run_once(TrainConfig(c=0.05, min_df=5))
        with self.assertRaisesRegex(PromotionError, "router v2 failed the evaluation gate"):
            promotion_request(self.root / "out")
        with self.assertRaisesRegex(PromotionError, "missing release.json"):
            promotion_request(self.root / "nowhere")

    def test_a_signing_key_signs_the_stored_model_and_its_absence_is_recorded(self):
        from mlflow import MlflowClient

        from secure_mlops.signing import generate_keys, verify
        private, public = generate_keys(self.root / "keys")
        unsigned = self.run_once()
        signed = train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", private)
        client = MlflowClient()
        self.assertEqual(client.get_model_version("router", unsigned.version).tags["signature"], "unsigned")
        sig_uri = client.get_model_version("router", signed.version).tags["signature"]
        self.assertEqual(sig_uri, f"runs:/{signed.run_id}/model.sig.json")
        model_uri = client.get_model_version("router", signed.version).source
        local = mlflow.artifacts.download_artifacts(artifact_uri=model_uri, dst_path=str(self.root / "dl"))
        sig = mlflow.artifacts.download_artifacts(artifact_uri=sig_uri, dst_path=str(self.root / "sig"))
        verify(local, sig, public)                                  # the stored files are what was signed

    def test_a_key_that_cannot_sign_stops_the_run_with_a_reason(self):
        # `smlops train` ended in a traceback whose exit 1 reads as a gate failure
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = self.root / "locked.pem"
        key.write_bytes(ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.BestAvailableEncryption(b"x" * 8)))
        with self.assertRaisesRegex(StepError, "cannot sign router: .*locked.pem is not an unencrypted"):
            train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", key)
        self.assertIsNone(registry.by_alias("router", registry.CHALLENGER))         # nothing was registered

    def test_drill_a_tampered_champion_stops_the_next_run(self):
        from mlflow import MlflowClient

        from secure_mlops.signing import generate_keys
        private, public = generate_keys(self.root / "keys")
        first = train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", private, public)
        second = train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", private, public)
        self.assertTrue(first.promoted and second.passed)            # verified champion: normal comparison
        client = MlflowClient()
        champion = registry.by_alias("router", registry.CHAMPION)
        model_id = client.get_model_version("router", champion.version).source.rsplit("/", 1)[-1]   # models:/m-...
        stored = Path(client.get_logged_model(model_id).artifact_location.removeprefix("file://")) / "model.skops"
        data = bytearray(stored.read_bytes())
        data[len(data) // 2] ^= 0xFF                                 # flip one byte: always a real change
        stored.write_bytes(bytes(data))
        with self.assertRaisesRegex(StepError, f"champion router v{champion.version} failed verification"):
            train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", private, public)

    def test_unsigned_champion_is_refused_when_verification_is_on(self):
        from secure_mlops.signing import generate_keys
        _, public = generate_keys(self.root / "keys")
        self.run_once()                                              # unsigned v1 becomes champion
        with self.assertRaisesRegex(StepError, "v1 is unsigned"):
            train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", None, public)

    def test_package_exports_a_bundle_that_serves_and_refuses_unsigned_champions(self):
        from secure_mlops.serve.bundle import load_verified
        from secure_mlops.serve.package import MODELCAR_BASE, PackageError, package
        from secure_mlops.signing import SignatureError, generate_keys
        private, public = generate_keys(self.root / "keys")
        train_and_gate(self.root / "data", TrainConfig(), GatePolicy(), "router", self.root / "out", private, public)
        bundle = package("router", public, self.root / "bundle")
        served = load_verified(bundle, public)
        self.assertEqual((served.name, served.version), ("router", "1"))
        self.assertIn(f"FROM {MODELCAR_BASE}", (bundle / "Dockerfile").read_text())
        self.assertIn('"bomFormat": "CycloneDX"', (bundle / "mlbom.cdx.json").read_text())
        with self.assertRaisesRegex(PackageError, "not empty"):
            package("router", public, bundle)
        self.run_once()                                              # an unsigned v2 becomes champion
        with self.assertRaisesRegex(SignatureError, "v2 is unsigned"):
            package("router", public, self.root / "bundle2")

    def test_bad_data_stops_before_training(self):
        test = self.root / "data/test.csv"
        test.write_text(test.read_text().replace(",email,", ",fax,", 1))
        with self.assertRaisesRegex(StepError, "test split failed the data contract"):
            self.run_once()
        self.assertIsNone(registry.by_alias("router", registry.CHALLENGER))      # nothing was registered

    def test_a_ticket_in_two_splits_stops_before_training(self):
        # each split met the contract on its own, so a training ticket exported again into test was trained on and
        # then scored as unseen, inflating every number the gate judges; data combine already refuses this
        from secure_mlops.steps import validate_splits
        data = self.root / "data"
        seen = (data / "train.csv").read_text().splitlines()[1]
        with open(data / "test.csv", "a") as f:
            f.write(seen + "\n")
        with self.assertRaisesRegex(StepError, f"ticket {seen.split(',')[0]} is in both train and test"):
            validate_splits(data)

    def test_a_pickled_champion_stops_the_run_with_a_reason(self):
        # A champion stored as a pickle is refused unopened (safeload); the run must stop with a step error, which
        # `smlops train` reports with exit 2, not with a traceback whose exit 1 reads as a gate failure.
        from mlflow import MlflowClient

        from secure_mlops.steps import fit
        model = fit(self.root / "data", TrainConfig(), "router")
        experiment = mlflow.MlflowClient().create_experiment("pickled")     # not whichever one an earlier test set
        with mlflow.start_run(experiment_id=experiment):
            info = mlflow.sklearn.log_model(model, name="model", serialization_format="cloudpickle")
        version = mlflow.register_model(info.model_uri, "router").version
        MlflowClient().set_registered_model_alias("router", registry.CHAMPION, version)
        with self.assertRaisesRegex(StepError, f"champion router v{version} cannot be loaded safely: .*cloudpickle"):
            self.run_once()
        self.assertEqual(registry.by_alias("router", registry.CHALLENGER), None)     # nothing was registered

    def test_nothing_is_promoted_until_the_records_of_the_release_are_written(self):
        # publish moved the champion alias before it checked the risk entry and built the ML-BOM: a lapsed entry or a
        # failed ML-BOM stopped the run with a champion that had no ML-BOM, which admission requires
        from secure_mlops.mlbom import MlBomError
        from secure_mlops.steps import fit, judge, publish, validate_splits
        data = self.root / "data"
        fingerprints = validate_splits(data)
        model = fit(data, TrainConfig(), "router")
        evaluation, decision = judge(model, data, GatePolicy(), "router")
        self.assertTrue(decision["passed"])
        with mock.patch("secure_mlops.steps._ml_bom", side_effect=MlBomError("ML-BOM failed validation")), \
                self.assertRaises(MlBomError):
            publish(model, TrainConfig(), data, fingerprints, evaluation, decision, "router", self.root / "out")
        self.assertIsNone(registry.by_alias("router", registry.CHAMPION))
        (self.root / "register/router.yaml").unlink()                  # the entry lapses between training and publish
        with self.assertRaisesRegex(StepError, "no risk register entry"):
            publish(model, TrainConfig(), data, fingerprints, evaluation, decision, "router", self.root / "out")
        self.assertIsNone(registry.by_alias("router", registry.CHAMPION))
        self.assertEqual(registry.by_alias("router", registry.CHALLENGER).version, "1")    # nothing new registered
