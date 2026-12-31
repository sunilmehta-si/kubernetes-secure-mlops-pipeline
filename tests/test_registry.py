import os
import tempfile
import unittest

import mlflow
import mlflow.sklearn
import pandas as pd

from secure_mlops import registry
from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split
from secure_mlops.train import train

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
SPLITS = split(pd.DataFrame(generate(DataSpec(n=600))))


def logged_model():
    with mlflow.start_run():
        return mlflow.sklearn.log_model(train(SPLITS.train, TrainConfig()), name="model").model_uri


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        mlflow.set_tracking_uri(f"sqlite:///{self.dir.name}/mlflow.db")
        mlflow.set_experiment("registry-test")       # MLflow caches the active experiment across tracking URIs

    def tearDown(self):
        mlflow.set_tracking_uri("")
        self.dir.cleanup()

    def test_only_a_gate_pass_moves_the_champion_and_rollback_restores_it(self):
        self.assertIsNone(registry.by_alias("router", registry.CHAMPION))
        v1 = registry.register(logged_model(), "router", {"params_hash": "x"})
        self.assertEqual(registry.by_alias("router", registry.CHALLENGER), v1)
        self.assertTrue(registry.promote(v1, {"passed": True}))
        v2 = registry.register(logged_model(), "router", {})
        self.assertFalse(registry.promote(v2, {"passed": False}))
        self.assertEqual(registry.by_alias("router", registry.CHAMPION), v1)        # a failed gate changes nothing
        v3 = registry.register(logged_model(), "router", {})
        self.assertTrue(registry.promote(v3, {"passed": True}))
        self.assertEqual((registry.by_alias("router", registry.CHAMPION), registry.by_alias("router", registry.PREVIOUS)),
                         (v3, v1))
        self.assertEqual(registry.rollback("router"), v1)
        self.assertEqual(registry.by_alias("router", registry.CHAMPION), v1)
        with self.assertRaisesRegex(ValueError, "no previous champion"):
            registry.rollback("router")
        self.assertEqual(list(registry.load(v1).predict(SPLITS.test[["text"]].head(1))), [registry.load(v3).predict(
            SPLITS.test[["text"]].head(1))[0]])

    def test_a_model_whose_file_cannot_be_opened_is_refused_not_a_crash(self):
        # skops' BadZipFile passed what verify, drift and train catch: a cut-off champion ended each in a traceback,
        # and train's exit 1 for it reads as a gate failure
        from pathlib import Path

        from mlflow import MlflowClient

        from secure_mlops.safeload import UnsafeModelError
        from secure_mlops.signing import generate_keys
        private, public = generate_keys(Path(self.dir.name, "keys"))
        uri = logged_model()
        stored = MlflowClient().get_logged_model(uri.rsplit("/", 1)[-1])
        file = Path(stored.artifact_location.removeprefix("file://")) / "model.skops"
        file.write_bytes(file.read_bytes()[:2000])
        signature = registry.sign_stored_model(uri, stored.source_run_id, private)      # signed as it is, cut off
        version = registry.register(uri, "router", {"signature": signature})
        for key in (None, public):
            with self.subTest(key=key), self.assertRaisesRegex(
                    UnsafeModelError, r"router v1 cannot be loaded \(BadZipFile: File is not a zip file\)"):
                registry.load(version, key)

    def test_retiring_removes_every_release_alias_and_blocks_promotion(self):
        v1 = registry.register(logged_model(), "router", {})
        registry.promote(v1, {"passed": True})
        v2 = registry.register(logged_model(), "router", {})
        registry.promote(v2, {"passed": True})
        self.assertIsNone(registry.retired("router"))
        with self.assertRaisesRegex(ValueError, "a reason and who"):
            registry.retire("router", " ", "on-call")
        self.assertEqual(registry.retire("router", "replaced by a vendor router", "@owner"),
                         ["champion", "challenger", "previous"])
        for alias in (registry.CHAMPION, registry.CHALLENGER, registry.PREVIOUS):
            self.assertIsNone(registry.by_alias("router", alias))
        record = registry.retired("router")
        self.assertEqual((record["reason"], record["by"]), ("replaced by a vendor router", "@owner"))
        self.assertRegex(record["at"], r"^\d{4}-\d{2}-\d{2}T")
        with self.assertRaisesRegex(ValueError, "retired"):
            registry.promote(v2, {"passed": True})
        self.assertIsNotNone(registry.load(v1))                            # the versions stay, for audit

    def test_a_pass_against_a_champion_since_replaced_does_not_promote(self):
        # two runs judged against v1 at the same time both passed; the one that published second replaced the other's
        # champion without ever being compared with it, whichever of the two was better
        def gate(champion):
            return {"passed": True, "compared_with_champion": champion is not None,
                    **({"champion_version": champion.version} if champion else {})}
        v1 = registry.register(logged_model(), "router", {})
        v2 = registry.register(logged_model(), "router", {})
        v3 = registry.register(logged_model(), "router", {})
        self.assertTrue(registry.promote(v1, gate(None)))
        self.assertTrue(registry.promote(v2, gate(v1)))
        for judged, words in ((v1, "champion v1"), (None, "no champion")):
            with self.subTest(judged=words), \
                    self.assertRaisesRegex(ValueError, f"v3 was judged against {words}, but the champion is now v2"):
                registry.promote(v3, gate(judged))
        self.assertEqual((registry.by_alias("router", registry.CHAMPION), registry.by_alias("router", registry.PREVIOUS)),
                         (v2, v1))
        self.assertTrue(registry.promote(v3, gate(v2)))

    def test_a_retired_model_gets_no_new_challenger_to_package(self):
        v1 = registry.register(logged_model(), "router", {})
        registry.promote(v1, {"passed": True})
        registry.retire("router", "replaced by a vendor router", "@owner")
        with self.assertRaisesRegex(ValueError, "router is retired"):
            registry.register(logged_model(), "router", {})
        self.assertIsNone(registry.by_alias("router", registry.CHALLENGER))


    def test_retiring_again_keeps_the_first_record(self):
        # a second retire overwrote retired_at, retired_reason and retired_by, so whoever ran it last rewrote when,
        # why and by whom the model was retired, the record kept for audit
        v1 = registry.register(logged_model(), "router", {})
        registry.promote(v1, {"passed": True})
        registry.retire("router", "replaced by a vendor router", "@owner")
        first = registry.retired("router")
        with self.assertRaisesRegex(ValueError, "already retired .* by @owner: replaced by a vendor router"):
            registry.retire("router", "something else", "@someone")
        self.assertEqual(registry.retired("router"), first)

    def test_a_retirement_the_registry_cut_short_can_be_finished(self):
        # "retired" was the first tag written: when the registry then failed on the reason, the model was retired for
        # no recorded reason, and a second retire was refused, so the audit record could never be completed
        from unittest import mock

        from mlflow import MlflowClient
        from mlflow.exceptions import MlflowException
        v1 = registry.register(logged_model(), "router", {})
        registry.promote(v1, {"passed": True})
        for method in ("set_registered_model_tag", "delete_registered_model_alias"):
            real = getattr(MlflowClient, method)
            def failing(client, name, key, *value):
                if key in ("retired_reason", "challenger"):
                    raise MlflowException("connection reset")
                return real(client, name, key, *value)
            with self.subTest(fails=method), mock.patch.object(MlflowClient, method, failing):
                with self.assertRaisesRegex(MlflowException, "connection reset"):
                    registry.retire("router", "replaced by a vendor router", "@owner")
                self.assertIsNone(registry.retired("router"))
        registry.retire("router", "replaced by a vendor router", "@owner")
        record = registry.retired("router")
        self.assertEqual((record["reason"], record["by"]), ("replaced by a vendor router", "@owner"))
        self.assertIsNone(registry.by_alias("router", registry.CHALLENGER))


class RegistryErrorTests(unittest.TestCase):
    """Only "no such model or alias" means none: a registry that cannot answer must say so, not read as empty."""

    def _client(self, exc):
        from unittest import mock
        client = mock.Mock()
        client.get_model_version_by_alias.side_effect = exc
        client.get_registered_model.side_effect = exc
        return mock.patch.object(registry, "MlflowClient", return_value=client)

    def test_a_missing_model_or_alias_is_none(self):
        from mlflow.exceptions import MlflowException
        from mlflow.protos import databricks_pb2 as codes
        for exc in (MlflowException("Registered Model with name=m not found", error_code=codes.RESOURCE_DOES_NOT_EXIST),
                    MlflowException("Registered model alias champion not found.", error_code=codes.INVALID_PARAMETER_VALUE)):
            with self.subTest(exc=exc.error_code), self._client(exc):
                self.assertIsNone(registry.by_alias("m", registry.CHAMPION))
        with self._client(MlflowException("not found", error_code=codes.RESOURCE_DOES_NOT_EXIST)):
            self.assertIsNone(registry.retired("m"))

    def test_a_registry_that_cannot_answer_raises(self):
        from mlflow.exceptions import MlflowException
        from mlflow.protos import databricks_pb2 as codes
        down = MlflowException("Model Registry features are not supported by the store", error_code=codes.FEATURE_DISABLED)
        with self._client(down):
            with self.assertRaises(MlflowException):
                registry.by_alias("m", registry.CHAMPION)
            with self.assertRaises(MlflowException):
                registry.retired("m")
