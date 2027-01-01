import datetime as dt
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from secure_mlops.attest import BUILD_TYPE, ProvenanceError, predicate

COMMIT = "a" * 40
NOW = dt.datetime(2026, 10, 23, 9, 0, tzinfo=dt.timezone.utc)
ACTIONS = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "sunilmehta-si/kubernetes-secure-mlops-pipeline",
           "GITHUB_RUN_ID": "42", "GITHUB_RUN_ATTEMPT": "2", "GITHUB_SERVER_URL": "https://github.com",
           "GITHUB_WORKFLOW_REF": "sunilmehta-si/kubernetes-secure-mlops-pipeline/.github/workflows/cluster.yml@refs/heads/main"}


def bundle(d: str, datasets=("train", "test")) -> Path:
    root = Path(d)
    (root / "release.json").write_text(json.dumps({"name": "ticket-router", "version": "4", "run_id": "abc123"}))
    (root / "model.sig.json").write_text('{"signature": "x"}')
    (root / "mlbom.cdx.json").write_text(json.dumps({"metadata": {"component": {
        "type": "machine-learning-model", "name": "ticket-router", "version": "4"}}, "components": [
        {"type": "data", "name": f"tickets-{s}", "hashes": [{"alg": "SHA-256", "content": hashlib.sha256(s.encode()).hexdigest()}]}
        for s in datasets] + [{"type": "library", "name": "pandas"}]}))
    return root


class ProvenanceTests(unittest.TestCase):
    def test_the_model_image_names_its_source_model_run_signature_and_data(self):
        with tempfile.TemporaryDirectory() as d:
            p = predicate("model", COMMIT, bundle(d), env=ACTIONS, now=NOW)
        build = p["buildDefinition"]
        self.assertEqual(build["buildType"], BUILD_TYPE)
        self.assertEqual(build["externalParameters"], {"kind": "model", "model": "ticket-router", "version": "4"})
        self.assertEqual(build["internalParameters"]["trainingRun"], "abc123")
        self.assertRegex(build["internalParameters"]["modelSignatureSha256"], r"^[0-9a-f]{64}$")
        self.assertEqual([r["uri"] for r in build["resolvedDependencies"]],
                         [f"git+https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline@{COMMIT}",
                          "smlops:dataset/tickets-train", "smlops:dataset/tickets-test"])
        run = p["runDetails"]
        self.assertEqual(run["builder"]["id"], "https://github.com/sunilmehta-si/kubernetes-secure-mlops-pipeline"
                                               "/.github/workflows/cluster.yml")
        self.assertTrue(run["metadata"]["invocationId"].endswith("/actions/runs/42/attempts/2"))

    def test_the_server_image_names_its_source_and_dependency_lock(self):
        p = predicate("server", COMMIT, env={}, now=NOW)
        (source, lock) = p["buildDefinition"]["resolvedDependencies"]
        self.assertEqual(source["digest"], {"gitCommit": COMMIT})
        self.assertEqual(lock["uri"], "smlops:uv.lock")
        self.assertEqual(p["runDetails"], {"builder": {"id": "local"},
                                           "metadata": {"startedOn": "2026-10-23T09:00:00+00:00"}})

    def test_incomplete_provenance_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for args, message in ((("model", "abc123", bundle(d)), "full git SHA"),
                                  (("model", COMMIT), "needs its bundle"),
                                  (("model", COMMIT, bundle(d, datasets=())), "names no datasets"),
                                  (("library", COMMIT), "model or server")):
                with self.subTest(message=message), self.assertRaisesRegex(ProvenanceError, message):
                    predicate(*args, env={})

    def test_each_dataset_digest_is_its_sha256_and_one_without_it_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = bundle(d)
            bom = json.loads((root / "mlbom.cdx.json").read_text())
            bom["components"][0]["hashes"] = [{"alg": "MD5", "content": "f" * 32}, {"alg": "SHA-256", "content": "e" * 64}]
            (root / "mlbom.cdx.json").write_text(json.dumps(bom))
            train = predicate("model", COMMIT, root, env={}, now=NOW)["buildDefinition"]["resolvedDependencies"][1]
            self.assertEqual(train["digest"], {"sha256": "e" * 64})
            for hashes in ([], [{"alg": "MD5", "content": "f" * 32}]):
                bom["components"][0]["hashes"] = hashes
                (root / "mlbom.cdx.json").write_text(json.dumps(bom))
                with self.subTest(hashes=hashes), self.assertRaisesRegex(ProvenanceError, "tickets-train has no SHA-256"):
                    predicate("model", COMMIT, root, env={}, now=NOW)

    def test_an_ml_bom_of_another_model_or_version_is_refused(self):
        # the provenance took its datasets from whatever ML-BOM lay in the bundle: beside a release.json for v4, the
        # BOM of v3 gave a signed statement that v4 was trained on v3's data
        with tempfile.TemporaryDirectory() as d:
            root = bundle(d)
            bom = json.loads((root / "mlbom.cdx.json").read_text())
            for component in ({"name": "ticket-router", "version": "3"}, {"name": "other", "version": "4"}, {}, None):
                (root / "mlbom.cdx.json").write_text(json.dumps({**bom, "metadata": {"component": component}}))
                with self.subTest(component=component), \
                        self.assertRaisesRegex(ProvenanceError, "mlbom.cdx.json describes .* release.json is ticket-router v4"):
                    predicate("model", COMMIT, root, env={}, now=NOW)
            (root / "mlbom.cdx.json").write_text(json.dumps(bom))
            (root / "release.json").write_text(json.dumps({"name": "ticket-router", "version": 4, "run_id": "abc123"}))
            predicate("model", COMMIT, root, env={}, now=NOW)                       # a version written as a number is the same

    def test_a_dataset_hash_that_is_not_a_sha256_digest_is_refused(self):
        # any non-empty content was copied into the provenance as the dataset's sha256, "zz" included
        with tempfile.TemporaryDirectory() as d:
            root = bundle(d)
            bom = json.loads((root / "mlbom.cdx.json").read_text())
            for content in ("zz", "a" * 63, "a" * 65, "g" * 64, " " + "a" * 64, 7):
                bom["components"][0]["hashes"] = [{"alg": "SHA-256", "content": content}]
                (root / "mlbom.cdx.json").write_text(json.dumps(bom))
                with self.subTest(content=content), self.assertRaisesRegex(ProvenanceError, "tickets-train has no SHA-256"):
                    predicate("model", COMMIT, root, env={}, now=NOW)
            bom["components"][0]["hashes"] = [{"alg": "SHA-256", "content": "AB" * 32}]     # CycloneDX allows upper case
            (root / "mlbom.cdx.json").write_text(json.dumps(bom))
            train = predicate("model", COMMIT, root, env={}, now=NOW)["buildDefinition"]["resolvedDependencies"][1]
            self.assertEqual(train["digest"], {"sha256": "ab" * 32})

    def test_a_bundle_whose_json_is_not_what_package_writes_is_refused_by_name(self):
        # a release.json without a name reached the CLI as "smlops: 'name'", and a list there or components: null
        # in the ML-BOM ended in a TypeError traceback
        cases = (("release.json", {"version": "4", "run_id": "abc123"}, "release.json is not what smlops package writes"),
                 ("release.json", {"name": "ticket-router", "version": "4"}, "release.json is not what smlops package"),
                 ("release.json", [1], "release.json is not what smlops package writes"),
                 ("release.json", {"name": "", "version": "4", "run_id": "abc123"}, "release.json is not what"),
                 ("mlbom.cdx.json", {"components": None}, "mlbom.cdx.json is not a CycloneDX BOM"),
                 ("mlbom.cdx.json", [1], "mlbom.cdx.json is not a CycloneDX BOM"),
                 ("mlbom.cdx.json", {"components": ["x"]}, "mlbom.cdx.json is not a CycloneDX BOM"),
                 ("mlbom.cdx.json", {"components": [{"type": "data", "name": "t", "hashes": ["x"]}]},
                  "dataset t has no SHA-256"))
        for name, content, message in cases:
            with tempfile.TemporaryDirectory() as d, self.subTest(name=name, content=content):
                root = bundle(d)
                (root / name).write_text(json.dumps(content))
                with self.assertRaisesRegex(ProvenanceError, message):
                    predicate("model", COMMIT, root, env={}, now=NOW)
        with tempfile.TemporaryDirectory() as d:
            root = bundle(d)
            (root / "release.json").write_text("{not json")
            with self.assertRaisesRegex(ProvenanceError, "release.json is not valid JSON"):
                predicate("model", COMMIT, root, env={}, now=NOW)

    def test_a_bundle_file_nested_too_deeply_is_refused_by_name_not_a_traceback(self):
        for name in ("release.json", "mlbom.cdx.json"):   # json raises RecursionError for it, which is no ValueError
            with tempfile.TemporaryDirectory() as d, self.subTest(name=name):
                root = bundle(d)
                (root / name).write_text("[" * 200_000 + "]" * 200_000)
                with self.assertRaisesRegex(ProvenanceError, f"{name} is nested too deeply"):
                    predicate("model", COMMIT, root, env={}, now=NOW)

    def test_release_json_is_held_to_the_types_the_server_accepts(self):
        # the server refuses a bundle whose name is not text, whose version is a boolean or a float, or whose run_id
        # is not text (serve/bundle.py), but provenance was written for it anyway: version 4.0 became "4.0", which
        # verify-image then compared with the registry's "4", and true became the version "True"
        for field, value in (("name", 7), ("name", True), ("version", True), ("version", 4.0), ("version", [4]),
                             ("run_id", 123), ("run_id", False)):
            with tempfile.TemporaryDirectory() as d, self.subTest(field=field, value=value):
                root = bundle(d)
                release = json.loads((root / "release.json").read_text())
                (root / "release.json").write_text(json.dumps({**release, field: value}))
                with self.assertRaisesRegex(ProvenanceError, "release.json is not what smlops package writes"):
                    predicate("model", COMMIT, root, env={}, now=NOW)
        with tempfile.TemporaryDirectory() as d:
            root = bundle(d)
            (root / "release.json").write_text(json.dumps({"name": "ticket-router", "version": 4, "run_id": "abc123"}))
            self.assertEqual(predicate("model", COMMIT, root, env={}, now=NOW)["buildDefinition"]["externalParameters"]
                             ["version"], "4")                              # an integer version, as the server reads it


if __name__ == "__main__":
    unittest.main()
