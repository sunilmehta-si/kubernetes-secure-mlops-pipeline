import fnmatch
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES = [line.split() for line in (ROOT / ".github/CODEOWNERS").read_text().splitlines()
         if line.strip() and not line.startswith("#")]


def owners(path: str) -> list[str]:
    """The last matching rule wins, as on GitHub."""
    found: list[str] = []
    for pattern, *who in RULES:
        p = pattern.lstrip("/")
        if pattern == "*" or path == p or (p.endswith("/") and path.startswith(p)) or fnmatch.fnmatch(path, p):
            found = who
    return found


class CodeownersTests(unittest.TestCase):
    def test_release_decisions_and_the_build_have_owners(self):
        for path in ("configs/gate.yaml", "configs/train.yaml", "secure_mlops/gate.py", "secure_mlops/validate.py",
                     "secure_mlops/registry.py", "secure_mlops/safeload.py", ".github/workflows/ci.yml",
                     "Dockerfile", "pyproject.toml", "secure_mlops/data.py",
                     "deploy/gitops/rendered/prod/inferenceservice.yaml", "deploy/policy/verify-signatures.yaml",
                     "deploy/monitoring/alerts.yaml", "secure_mlops/gitops.py", "secure_mlops/serve/auth.py",
                     "secure_mlops/relay.py", "deploy/monitoring/alertmanager.yml", "uv.lock",
                     "configs/models/ticket-router.yaml", "scripts/install-argocd.sh",
                     "charts/ticket-router/values.yaml", "deploy/gitops/envs/prod/values.yaml"):
            with self.subTest(path=path):
                self.assertTrue(owners(path), f"{path} has no code owner")

    def test_every_named_path_exists(self):
        for pattern, *_ in RULES:
            if pattern != "*":
                self.assertTrue((ROOT / pattern.lstrip("/")).exists(), pattern)

    def test_what_decides_a_release_is_named_on_its_own_line(self):
        # CODEOWNERS lists release-deciding files on their own lines so that changing the owner of "*" cannot change
        # who approves them, and its header names "promotion and signing code"; but signing.py, promotion.py, the
        # image and provenance checks, the server's model verification, the pins (REGISTRY decides which images a
        # release may name) and the serving namespace's Pod Security were covered only by "*".
        def named(path: str) -> bool:
            return any(pattern != "*" and owners_of(pattern, path) for pattern, *_ in RULES)

        def owners_of(pattern: str, path: str) -> bool:
            p = pattern.lstrip("/")
            return path == p or (p.endswith("/") and path.startswith(p)) or fnmatch.fnmatch(path, p)
        for path in ("secure_mlops/signing.py", "secure_mlops/promotion.py", "secure_mlops/images.py",
                     "secure_mlops/attest.py", "secure_mlops/serve/bundle.py", "deploy/versions.env",
                     "deploy/serving/namespace.yaml", "secure_mlops/gate.py", "deploy/policy/require-digests.yaml"):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists(), path)
                self.assertTrue(named(path), f"{path} is owned only through *")

