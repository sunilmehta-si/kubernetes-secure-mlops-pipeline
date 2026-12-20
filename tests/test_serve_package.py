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


if __name__ == "__main__":
    unittest.main()
