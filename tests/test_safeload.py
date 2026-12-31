import json
import os
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import mlflow.sklearn
import pandas as pd
import yaml

from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split
from secure_mlops.safeload import UnsafeModelError, load, model_format
from secure_mlops.steps import save_model
from secure_mlops.train import train

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
MODEL = train(split(pd.DataFrame(generate(DataSpec(n=1000)))).train, TrainConfig())


class SafeLoadTests(unittest.TestCase):
    def test_skops_models_load(self):
        with tempfile.TemporaryDirectory() as d:
            save_model(MODEL, Path(d) / "m")
            self.assertEqual(model_format(str(Path(d) / "m")), "skops")
            x = pd.DataFrame({"text": ["please refund the $40 charge from last week"]})
            self.assertEqual(list(load(str(Path(d) / "m")).predict(x)), ["billing"])

    def test_pickled_models_are_refused_before_they_are_opened(self):
        with tempfile.TemporaryDirectory() as d:
            for fmt in ("cloudpickle", "pickle"):
                path = Path(d) / fmt
                mlflow.sklearn.save_model(MODEL, str(path), serialization_format=fmt)
                with self.assertRaisesRegex(UnsafeModelError, f"stored as {fmt}"):
                    load(str(path))

    def test_a_model_that_trusts_its_own_types_is_refused_before_it_runs_them(self):
        with tempfile.TemporaryDirectory() as d:
            path, ran = Path(d) / "m", Path(d) / "ran"
            save_model(MODEL, path)
            # A skops file whose loading calls os.mkdir(ran), and an MLmodel that adds os.mkdir to skops' allow-list
            call = {"__class__": "mkdir", "__module__": "os", "__loader__": "ConstructorFromReduceNode",
                    "content": {"__class__": "tuple", "__module__": "builtins", "__loader__": "TupleNode",
                                "content": [{"__class__": "str", "__module__": "builtins", "__loader__": "JsonNode",
                                             "content": json.dumps(str(ran)), "is_json": True, "__id__": 2}],
                                "__id__": 1},
                    "__id__": 0, "protocol": 2}
            with zipfile.ZipFile(path / "model.skops", "w") as z:
                z.writestr("schema.json", json.dumps(call))
            meta = yaml.safe_load((path / "MLmodel").read_text())
            meta["flavors"]["sklearn"]["skops_trusted_types"] = ["os.mkdir"]
            (path / "MLmodel").write_text(yaml.safe_dump(meta))
            with self.assertRaisesRegex(UnsafeModelError, "trusted types"):
                load(str(path))
            self.assertFalse(ran.exists())

    def test_a_model_that_ships_code_is_refused_before_its_code_can_be_imported(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "m"
            save_model(MODEL, path)
            (path / "code").mkdir()
            (path / "code" / "smlops_planted.py").write_text("raise SystemExit('model code ran')\n")
            meta = yaml.safe_load((path / "MLmodel").read_text())
            meta["flavors"]["sklearn"]["code"] = "code"         # MLflow puts this directory first on sys.path
            (path / "MLmodel").write_text(yaml.safe_dump(meta))
            before = list(sys.path)
            try:
                with self.assertRaisesRegex(UnsafeModelError, "ships code"):
                    load(str(path))
                self.assertEqual(sys.path, before)
            finally:
                sys.path[:] = before

    def test_a_malformed_mlmodel_file_is_refused_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:
            for body in ("- flavors\n", "flavors:\n", "flavors:\n  sklearn:\n", "flavors: [sklearn]\n",
                         "flavors: {sklearn: skops\n"):
                with self.subTest(body=body):
                    Path(d, "MLmodel").write_text(body)
                    with self.assertRaises(UnsafeModelError):
                        load(d)

    def test_an_mlmodel_file_nested_too_deeply_is_refused_not_a_crash(self):
        with tempfile.TemporaryDirectory() as d:        # PyYAML raises RecursionError for it, which is no YAMLError
            Path(d, "MLmodel").write_text("flavors: " + "[" * 5000 + "]" * 5000)
            with self.assertRaisesRegex(UnsafeModelError, "MLmodel is nested too deeply; refusing to load it"):
                load(d)

    def test_a_remote_model_is_loaded_from_the_copy_that_was_checked(self):
        from sklearn.dummy import DummyClassifier
        pickled = DummyClassifier(strategy="constant", constant="security").fit([[0]], ["security"])
        with tempfile.TemporaryDirectory() as d:
            store = Path(d) / "store"
            save_model(MODEL, store)
            swapped = []

            def then_swap(real):                # a store that answers the first read with skops, later ones with pickle
                def wrapper(*args, **kwargs):
                    result = real(*args, **kwargs)
                    if not swapped:
                        shutil.rmtree(store)
                        mlflow.sklearn.save_model(pickled, str(store), serialization_format="cloudpickle")
                        swapped.append(True)
                    return result
                return wrapper
            info = mlflow.models.get_model_info         # reads a file:// store by its path
            with mock.patch("mlflow.models.get_model_info", then_swap(lambda uri: info(str(store)))), \
                    mock.patch("mlflow.artifacts.download_artifacts", then_swap(mlflow.artifacts.download_artifacts)):
                model = load(store.as_uri())
            x = pd.DataFrame({"text": ["please refund the $40 charge from last week"]})
            self.assertEqual(list(model.predict(x)), ["billing"])

    def test_an_mlmodel_file_that_is_not_utf8_is_refused_not_a_crash(self):
        # read_text raised UnicodeDecodeError past every caller that expects UnsafeModelError, as a traceback
        with tempfile.TemporaryDirectory() as d:
            Path(d, "MLmodel").write_bytes(b"flavors:\n  sklearn:\n    serialization_format: \xff\n")
            with self.assertRaisesRegex(UnsafeModelError, "not UTF-8"):
                load(d)

    def test_a_model_file_missing_from_the_metadata_or_outside_the_model_is_refused(self):
        # MLflow loads flavors.sklearn.pickled_model joined to the model directory: without one it raised KeyError,
        # and "../elsewhere.skops" loaded a file outside the directory that the model's signature covers
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "m"
            save_model(MODEL, path)
            shutil.copy(path / "model.skops", Path(d) / "elsewhere.skops")
            meta = yaml.safe_load((path / "MLmodel").read_text())
            for value in (None, 7, "../elsewhere.skops", str(Path(d) / "elsewhere.skops")):
                flavor = dict(meta["flavors"]["sklearn"])
                if value is None:
                    del flavor["pickled_model"]
                else:
                    flavor["pickled_model"] = value
                (path / "MLmodel").write_text(yaml.safe_dump({**meta, "flavors": {**meta["flavors"], "sklearn": flavor}}))
                with self.subTest(pickled_model=value), self.assertRaisesRegex(UnsafeModelError, "model file"):
                    load(str(path))

    def test_a_model_file_the_signature_leaves_out_is_refused(self):
        # registered_model_meta is left out of a model's signature (MLflow writes it into every download), so a
        # signed MLmodel naming it as the model file let anyone swap the model after signing and still verify
        from sklearn.dummy import DummyClassifier

        from secure_mlops.signing import generate_keys, sign, verify
        swapped = DummyClassifier(strategy="constant", constant="security").fit([[0]], ["security"])
        with tempfile.TemporaryDirectory() as d:
            path, other = Path(d) / "m", Path(d) / "other"
            save_model(MODEL, path)
            save_model(swapped, other)
            (path / "model.skops").rename(path / "registered_model_meta")
            meta = yaml.safe_load((path / "MLmodel").read_text())
            meta["flavors"]["sklearn"]["pickled_model"] = "registered_model_meta"
            (path / "MLmodel").write_text(yaml.safe_dump(meta))
            private, public = generate_keys(Path(d) / "keys")
            sign(path, Path(d) / "m.sig.json", private)
            shutil.copy(other / "model.skops", path / "registered_model_meta")
            verify(path, Path(d) / "m.sig.json", public)            # still verifies: the file is not covered
            with self.assertRaisesRegex(UnsafeModelError, "signature"):
                load(str(path))

    def test_the_unsigned_file_named_in_other_capitals_is_refused_too(self):
        # on a file system that ignores case (macOS, Windows) "Registered_Model_Meta" opens registered_model_meta, the
        # one file the signature leaves out: the name passed the check, the swapped file verified and was loaded
        from sklearn.dummy import DummyClassifier

        from secure_mlops.signing import generate_keys, sign, verify
        swapped = DummyClassifier(strategy="constant", constant="security").fit([[0]], ["security"])
        with tempfile.TemporaryDirectory() as d:
            path, other = Path(d) / "m", Path(d) / "other"
            save_model(MODEL, path)
            save_model(swapped, other)
            (path / "model.skops").rename(path / "registered_model_meta")
            meta = yaml.safe_load((path / "MLmodel").read_text())
            private, public = generate_keys(Path(d) / "keys")
            for name in ("Registered_Model_Meta", "REGISTERED_MODEL_META", "./Registered_model_meta"):
                meta["flavors"]["sklearn"]["pickled_model"] = name
                (path / "MLmodel").write_text(yaml.safe_dump(meta))
                sign(path, Path(d) / "m.sig.json", private)
                shutil.copy(other / "model.skops", path / "registered_model_meta")
                verify(path, Path(d) / "m.sig.json", public)        # still verifies: the file is not covered
                with self.subTest(pickled_model=name), self.assertRaisesRegex(UnsafeModelError, "signature"):
                    load(str(path))
