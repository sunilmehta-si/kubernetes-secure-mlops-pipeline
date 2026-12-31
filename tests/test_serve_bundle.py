import json
import os
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split
from secure_mlops.serve.bundle import BundleError, load_verified
from secure_mlops.signing import generate_keys, sign
from secure_mlops.steps import save_model
from secure_mlops.train import train

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
MODEL = train(split(pd.DataFrame(generate(DataSpec(n=1000)))).train, TrainConfig())


def make_bundle(root: Path, keys: Path) -> tuple[Path, Path]:
    private, public = generate_keys(keys)
    save_model(MODEL, root / "model")
    sign(root / "model", root / "model.sig.json", private)
    (root / "release.json").write_text(json.dumps({"name": "ticket-router", "version": "4", "run_id": "abc"}))
    return private, public


class BundleTests(unittest.TestCase):
    def test_verified_bundle_loads_with_its_identity(self):
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            served = load_verified(Path(d, "b"), public)
            self.assertEqual((served.name, served.version), ("ticket-router", "4"))
            self.assertRegex(served.digest, r"^sha256:[0-9a-f]{64}$")
            x = pd.DataFrame({"text": ["please refund the $40 charge from last week"]})
            self.assertEqual(list(served.predict(x)), ["billing"])

    def test_tampered_incomplete_or_wrongly_keyed_bundles_never_load(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            _, public = make_bundle(root, Path(d, "keys"))
            _, other = generate_keys(Path(d, "other"))
            with self.assertRaisesRegex(BundleError, "refusing to serve"):
                load_verified(root, other)
            target = root / "model" / "model.skops"
            data = bytearray(target.read_bytes())
            data[len(data) // 2] ^= 0xFF
            target.write_bytes(bytes(data))
            with self.assertRaisesRegex(BundleError, "refusing to serve"):
                load_verified(root, public)
            (root / "model.sig.json").unlink()
            with self.assertRaisesRegex(BundleError, "missing model.sig.json"):
                load_verified(root, public)

    def test_a_signed_model_in_an_unsafe_format_is_a_bundle_error(self):
        # smlops serve reports BundleError; a signed pickle raised UnsafeModelError past it, as a traceback
        import mlflow.sklearn
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            private, public = make_bundle(root, Path(d, "keys"))
            import shutil
            shutil.rmtree(root / "model")
            mlflow.sklearn.save_model(MODEL, root / "model", serialization_format="cloudpickle")
            sign(root / "model", root / "model.sig.json", private)
            with self.assertRaisesRegex(BundleError, "refusing to serve: .*cloudpickle"):
                load_verified(root, public)

    def test_a_malformed_release_file_is_a_bundle_error(self):
        # each of these raised JSONDecodeError, KeyError or AttributeError past smlops serve, as a traceback
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            _, public = make_bundle(root, Path(d, "keys"))
            for content in (b"{not json", b'["ticket-router", "4"]', b'{"version": "4"}', b'{"name": "ticket-router"}',
                            b'{"name": 7, "version": "4"}', b'{"name": "ticket-router", "version": "4", "run_id": 1}',
                            b'{"name": "ticket-router", "version": "4", "run_id": "\xff"}'):
                (root / "release.json").write_bytes(content)
                with self.subTest(content=content), self.assertRaisesRegex(BundleError, "release.json"):
                    load_verified(root, public)

    def test_a_release_file_nested_too_deeply_is_a_bundle_error(self):
        # json's RecursionError is no ValueError: load_verified raised it, and smlops serve blamed the signed model
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            _, public = make_bundle(root, Path(d, "keys"))
            (root / "release.json").write_text("[" * 200_000 + "]" * 200_000)
            with self.assertRaisesRegex(BundleError, "release.json is nested too deeply"):
                load_verified(root, public)

    def test_a_malformed_training_profile_is_a_bundle_error(self):
        # the profile is read from the signed MLmodel after verification; metadata that was not a mapping raised
        # AttributeError past smlops serve, and a profile that was not one crashed the app as it was built
        import yaml
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            private, public = make_bundle(root, Path(d, "keys"))
            meta = yaml.safe_load((root / "model" / "MLmodel").read_text())
            for metadata in ([1], {"smlops_reference": [1]}, {"smlops_reference": "teams"}):
                (root / "model" / "MLmodel").write_text(yaml.safe_dump({**meta, "metadata": metadata}))
                (root / "model.sig.json").unlink()
                sign(root / "model", root / "model.sig.json", private)
                with self.subTest(metadata=metadata), self.assertRaisesRegex(BundleError, "training profile"):
                    load_verified(root, public)

    def test_a_signed_model_that_cannot_be_loaded_is_a_bundle_error(self):
        # only smlops serve turned these into a refusal: load_verified itself raised FileNotFoundError,
        # IsADirectoryError or skops' zip error to anyone else building a server from a bundle
        import yaml
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            private, public = make_bundle(root, Path(d, "keys"))
            meta = yaml.safe_load((root / "model" / "MLmodel").read_text())
            for model_file in ("missing.skops", "."):
                meta["flavors"]["sklearn"]["pickled_model"] = model_file
                (root / "model" / "MLmodel").write_text(yaml.safe_dump(meta))
                (root / "model.sig.json").unlink()
                sign(root / "model", root / "model.sig.json", private)
                with self.subTest(model_file=model_file), \
                        self.assertRaisesRegex(BundleError, "refusing to serve: .*cannot be loaded"):
                    load_verified(root, public)
            meta["flavors"]["sklearn"]["pickled_model"] = "model.skops"
            (root / "model" / "MLmodel").write_text(yaml.safe_dump(meta))
            (root / "model" / "model.skops").write_bytes(b"not a zip archive")
            (root / "model.sig.json").unlink()
            sign(root / "model", root / "model.sig.json", private)
            with self.assertRaisesRegex(BundleError, "refusing to serve: .*cannot be loaded"):
                load_verified(root, public)

    def test_a_release_file_that_cannot_be_read_is_a_bundle_error(self):
        # a release.json that is a directory passed the exists() check and raised IsADirectoryError past the bundle
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            _, public = make_bundle(root, Path(d, "keys"))
            (root / "release.json").unlink()
            (root / "release.json").mkdir()
            with self.assertRaisesRegex(BundleError, "release.json cannot be read"):
                load_verified(root, public)

    def test_a_profile_whose_team_shares_are_all_zero_is_a_bundle_error(self):
        # each share was within 0 to 1, so it loaded; once the live window filled, PSI against a training mix with
        # no tickets raised ValueError and every scrape of /metrics failed with a 500
        import yaml
        with tempfile.TemporaryDirectory() as d:
            root = Path(d, "b")
            private, public = make_bundle(root, Path(d, "keys"))
            meta = yaml.safe_load((root / "model" / "MLmodel").read_text())
            meta["metadata"] = {"smlops_reference": {"teams": {"billing": 0, "shipping": 0.0}}}
            (root / "model" / "MLmodel").write_text(yaml.safe_dump(meta))
            (root / "model.sig.json").unlink()
            sign(root / "model", root / "model.sig.json", private)
            with self.assertRaisesRegex(BundleError, "training profile.*team shares"):
                load_verified(root, public)
