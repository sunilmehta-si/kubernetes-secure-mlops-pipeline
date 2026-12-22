"""smlops package: the bundle it writes is the champion it verified, and nothing is written when it cannot verify."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import mlflow
import pandas as pd

from secure_mlops.config import TrainConfig
from secure_mlops.data import DataSpec, generate
from secure_mlops.dataset import split, write
from secure_mlops.gate import GatePolicy
from secure_mlops.serve.bundle import load_verified
from secure_mlops.serve.package import PackageError, package
from secure_mlops.signing import SignatureError, generate_keys
from secure_mlops.steps import train_and_gate

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
ROOT = Path(__file__).resolve().parents[1]


class PackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.root = Path(cls.dir.name)
        cls.env = mock.patch.dict(os.environ, {"SMLOPS_RISK_DIR": str(ROOT / "configs/models")})
        cls.env.start()
        os.environ.pop("SMLOPS_VERIFY_KEY", None)
        mlflow.set_tracking_uri(f"sqlite:///{cls.root}/mlflow.db")
        write(split(pd.DataFrame(generate(DataSpec(n=3000)))), cls.root / "data")
        cls.private, cls.public = generate_keys(cls.root / "keys")
        train_and_gate(cls.root / "data", TrainConfig(), GatePolicy(), "ticket-router", cls.root / "out",
                       cls.private, cls.public)

    @classmethod
    def tearDownClass(cls):
        mlflow.set_tracking_uri("")
        cls.env.stop()
        cls.dir.cleanup()

    def test_an_empty_public_key_does_not_skip_verification(self):
        # registry.load reads an empty key as "no key" and loads unverified; package must never export that
        out = self.root / "empty-key"
        with self.assertRaises((PackageError, SignatureError)):
            package("ticket-router", "", out)
        self.assertFalse(out.exists() and any(out.iterdir()))
        self.assertEqual(load_verified(package("ticket-router", self.public, self.root / "ok"), self.public).name,
                         "ticket-router")


    def tampering_store(self, honest_downloads: int):
        """mlflow downloads in which every copy of the model after the first `honest_downloads` has a flipped byte."""
        real, served = mlflow.artifacts.download_artifacts, []

        def download(artifact_uri, dst_path=None, **kwargs):
            path = real(artifact_uri=artifact_uri, dst_path=dst_path, **kwargs)
            if artifact_uri.startswith("models:/"):
                served.append(path)
                if len(served) > honest_downloads:
                    stored = Path(path, "model.skops")
                    data = bytearray(stored.read_bytes())
                    data[len(data) // 2] ^= 0xFF
                    stored.write_bytes(bytes(data))
            return path
        return mock.patch("mlflow.artifacts.download_artifacts", download)

    def test_the_bundle_holds_the_bytes_that_were_verified(self):
        # A store that answers the check honestly and the copy with other bytes: the verified copy was a
        # different download from the packaged one, so the bundle failed verification where it was served.
        out = self.root / "toctou"
        with self.tampering_store(honest_downloads=1):
            package("ticket-router", self.public, out)
        self.assertEqual(load_verified(out, self.public).name, "ticket-router")

    def test_a_copy_that_fails_verification_leaves_no_bundle(self):
        out = self.root / "tampered"
        with self.tampering_store(honest_downloads=0), self.assertRaisesRegex(SignatureError, "does not match"):
            package("ticket-router", self.public, out)
        self.assertFalse(out.exists() and any(out.iterdir()))


    def test_a_verified_champion_that_cannot_be_loaded_is_a_package_error(self):
        # the signature verified, then skops or MLflow failed to open the model (a skops file that is not a zip, an
        # MLmodel naming a directory): BadZipFile and the like escaped smlops package as a traceback
        import zipfile
        out = self.root / "unloadable"
        for error in (zipfile.BadZipFile("File is not a zip file"), IsADirectoryError(21, "Is a directory")):
            with self.subTest(error=type(error).__name__), \
                    mock.patch("secure_mlops.serve.package.safe_load", side_effect=error), \
                    self.assertRaisesRegex(PackageError, "cannot be loaded"):
                package("ticket-router", self.public, out)
            self.assertFalse(out.exists() and any(out.iterdir()))

if __name__ == "__main__":
    unittest.main()
