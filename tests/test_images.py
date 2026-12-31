import base64
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from secure_mlops.attest import BUILD_TYPE, PREDICATE_TYPE
from secure_mlops.images import BOM_TYPE, ImageError, verify_image

MODEL = "kind-registry:5000/ticket-router@sha256:" + "a" * 64
SERVER = "kind-registry:5000/smlops-server@sha256:" + "b" * 64


def envelope(predicate_type, predicate):
    statement = {"_type": "https://in-toto.io/Statement/v1", "predicateType": predicate_type,
                 "subject": [{"name": "x", "digest": {"sha256": "a" * 64}}], "predicate": predicate}
    return json.dumps({"payloadType": "application/vnd.in-toto+json",
                       "payload": base64.b64encode(json.dumps(statement).encode()).decode(), "signatures": []})


def provenance(kind, build_type=BUILD_TYPE, model="ticket-router", version="4"):
    params = {"kind": kind, **({"model": model, "version": version} if kind == "model" else {})}
    return {"buildDefinition": {"buildType": build_type, "externalParameters": params,
                                "resolvedDependencies": [{"uri": "git+x", "digest": {"gitCommit": "c" * 40}},
                                                         {"uri": "smlops:x", "digest": {"sha256": "d" * 64}}]},
            "runDetails": {"builder": {"id": "local"}}}


def ml_bom(name="ticket-router", version="4"):
    return {"metadata": {"component": {"type": "machine-learning-model", "name": name, "version": version}}}


class FakeCosign:
    """A cosign on PATH that answers from canned attestations and records what it was asked."""

    def __init__(self, directory: Path, attestations: dict[str, list[str]], fail_verify=False):
        directory = Path(tempfile.mkdtemp(dir=directory))          # one script per fake, so cases never mix
        self.calls = directory / "calls.log"
        script = directory / "cosign"
        lines = ["#!/bin/sh", f'echo "$@" >> "{self.calls}"', 'case "$1" in',
                 f'  verify) {"echo verify failed >&2; exit 1" if fail_verify else "exit 0"} ;;',
                 "  verify-attestation)", '    for a in "$@"; do case "$prev" in --type) type="$a";; esac; prev="$a"; done']
        for kind, envs in attestations.items():
            body = "; ".join(f"printf '%s\\n' '{e}'" for e in envs) or "true"
            lines.append(f'    [ "$type" = {kind} ] && {{ {body}; exit 0; }}')
        lines += ["    exit 0 ;;", "esac"]
        script.write_text("\n".join(lines) + "\n")
        script.chmod(script.stat().st_mode | stat.S_IEXEC)
        self.path = str(script)


class VerifyImageTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.key = Path(self.dir.name, "cosign.pub")
        self.key.write_text("key")

    def tearDown(self):
        self.dir.cleanup()

    def cosign(self, attestations, **kw):
        return FakeCosign(Path(self.dir.name), attestations, **kw).path

    def test_a_properly_published_model_image_passes_and_the_log_is_ignored(self):
        cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("model"))],
                              "cyclonedx": [envelope(BOM_TYPE, ml_bom())]})
        result = verify_image(MODEL, self.key, "model", model="ticket-router", version="4", plain_http=True, cosign=cosign)
        self.assertEqual((result["signature"], result["provenance"], result["ml_bom"], result["version"]),
                         (True, True, True, "4"))
        self.assertEqual(result["source"], "c" * 40)
        calls = next(Path(self.dir.name).glob("*/calls.log")).read_text()
        self.assertIn("--insecure-ignore-tlog=true", calls)
        self.assertIn("--allow-http-registry", calls)
        self.assertEqual(calls.count("verify-attestation"), 2)

    def test_a_server_image_needs_provenance_but_no_ml_bom(self):
        cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("server"))]})
        result = verify_image(SERVER, self.key, "server", cosign=cosign)
        self.assertNotIn("ml_bom", result)
        self.assertEqual(next(Path(self.dir.name).glob("*/calls.log")).read_text().count("verify-attestation"), 1)

    def test_everything_that_admission_would_reject_is_refused_here(self):
        good_bom = envelope(BOM_TYPE, ml_bom())
        cases = [
            ("no signature", self.cosign({}, fail_verify=True), "verify failed"),
            ("no provenance", self.cosign({"slsaprovenance1": []}), "no SLSA provenance"),
            ("someone else's build", self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("model", build_type="https://example.com/other@v1"))]}), "not produced by this repository"),
            ("a server image passed off as the model", self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("server"))]}), "says this is a 'server' image"),
            ("another model's provenance", self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("model", version="3"))], "cyclonedx": [good_bom]}), "expected ticket-router v4"),
            ("no ML-BOM", self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("model"))], "cyclonedx": []}), "no ML-BOM attestation"),
        ]
        for name, cosign, message in cases:
            with self.subTest(case=name), self.assertRaisesRegex(ImageError, message):
                verify_image(MODEL, self.key, "model", model="ticket-router", version="4", cosign=cosign)
        with self.assertRaisesRegex(ImageError, "by digest"):
            verify_image("kind-registry:5000/ticket-router:v4", self.key, "model", cosign=self.cosign({}))
        with self.assertRaisesRegex(ImageError, "cosign is needed"):
            verify_image(MODEL, self.key, "model", cosign=str(Path(self.dir.name, "missing")))

    def test_provenance_naming_only_its_source_is_refused_as_admission_refuses_it(self):
        bare = provenance("server")
        bare["buildDefinition"]["resolvedDependencies"] = bare["buildDefinition"]["resolvedDependencies"][:1]
        with self.assertRaisesRegex(ImageError, "resolved dependencies"):
            verify_image(SERVER, self.key, "server", cosign=self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, bare)]}))

    def test_provenance_without_a_source_commit_is_refused(self):
        # the module says the two dependencies are the source commit and what the image was built from, but only
        # counted them: two datasets, or two empty objects, verified as "provenance from this repository (commit None)"
        dataset = {"uri": "smlops:x", "digest": {"sha256": "d" * 64}}
        for name, first in (("a dataset", dataset), ("nothing", {}),
                            ("a short commit", {"uri": "git+x", "digest": {"gitCommit": "c" * 7}}),
                            ("a commit that is no text", {"uri": "git+x", "digest": {"gitCommit": 7}})):
            built = provenance("server")
            built["buildDefinition"]["resolvedDependencies"] = [first, dataset]
            cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, built)]})
            with self.subTest(first=name), self.assertRaisesRegex(ImageError, "names no source commit"):
                verify_image(SERVER, self.key, "server", cosign=cosign)
        built["buildDefinition"]["resolvedDependencies"] = [dataset, provenance("server")["buildDefinition"][
            "resolvedDependencies"][0]]                                            # in either order
        cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, built)]})
        self.assertEqual(verify_image(SERVER, self.key, "server", cosign=cosign)["source"], "c" * 40)

    def test_every_attestation_must_pass_as_admission_requires_not_only_the_first(self):
        # `cosign attest` adds to an image's attestations, it does not replace them, and Kyverno holds every one of a
        # type to the policy's conditions. Only the first of this repository's was read here, and any other ignored, so
        # an image admission refuses was "verified" and its release rendered.
        good, elsewhere = provenance("model"), provenance("model", build_type="https://example.com/other@v1")
        no_commit, lone = provenance("model"), provenance("model")
        no_commit["buildDefinition"]["resolvedDependencies"] = [{"uri": "smlops:x", "digest": {"sha256": "d" * 64}}] * 2
        lone["buildDefinition"]["resolvedDependencies"] = lone["buildDefinition"]["resolvedDependencies"][:1]
        boms = [envelope(BOM_TYPE, ml_bom())]

        def verify(provenances, boms):
            cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, p) for p in provenances],
                                  "cyclonedx": boms})
            return verify_image(MODEL, self.key, "model", model="ticket-router", version="4", cosign=cosign)
        for name, bad, message in (("another build type", elsewhere, "not produced by this repository"),
                                   ("no source commit", no_commit, "names no source commit"),
                                   ("one dependency", lone, "fewer than two resolved dependencies"),
                                   ("another version", provenance("model", version="3"), "expected ticket-router v4")):
            for order in ([good, bad], [bad, good]):
                with self.subTest(case=name, first=order[0] is good), self.assertRaisesRegex(ImageError, message):
                    verify(order, boms)
        application = envelope(BOM_TYPE, {"metadata": {"component": {"type": "application", "name": "ticket-router"}}})
        with self.assertRaisesRegex(ImageError, "1 of its 2 CycloneDX attestations"):
            verify([good], [*boms, application])
        self.assertEqual(verify([good, good], boms * 2)["source"], "c" * 40)       # attested twice, the same: fine

    def test_a_cosign_that_cannot_be_run_is_an_image_error_not_a_traceback(self):
        # the CLI turns only ImageError into a message: a directory or a file without the execute bit was an OS
        # traceback from subprocess
        plain = Path(self.dir.name, "cosign-not-executable")
        plain.write_text("#!/bin/sh\nexit 0\n")
        for cosign in (self.dir.name, str(plain)):
            with self.subTest(cosign=cosign), self.assertRaisesRegex(ImageError, "could not be run"):
                verify_image(SERVER, self.key, "server", cosign=cosign)

    def test_a_reference_outside_the_image_name_grammar_is_refused_before_cosign_runs(self):
        # "." and ".." segments, or a part that starts with a dash, are no image name the cluster can pull, yet they
        # passed the digest check and reached cosign (a leading dash as one of its flags)
        cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("server"))]})
        digest = "@sha256:" + "b" * 64
        for ref in ("kind-registry:5000/../smlops-server", "kind-registry:5000/./smlops-server",
                    "kind-registry:5000/x/../smlops-server", "-kind-registry:5000/smlops-server",
                    "kind-registry:5000/-smlops-server", "kind-registry:5000/smlops-server.", "kind..registry/s",
                    "kind-registry:5000/smlops--server_"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ImageError, "by digest"):
                verify_image(ref + digest, self.key, "server", cosign=cosign)
        self.assertFalse(Path(cosign).with_name("calls.log").exists())
        for ref in ("kind-registry:5000/smlops-server", "ghcr.io/owner/smlops_server", "r.example/a/b.c/d__e--f"):
            with self.subTest(ref=ref):
                self.assertTrue(verify_image(ref + digest, self.key, "server", cosign=cosign)["signature"])


    def test_attestation_output_that_is_not_an_in_toto_statement_is_an_image_error(self):
        # the CLI turns only ImageError into "NOT VERIFIED"; a line cosign printed that was not a DSSE envelope, a
        # payload that was not base64 JSON, or a predicate of the wrong shape ended in a JSON, key or attribute
        # traceback
        def raw(statement):
            return json.dumps({"payload": base64.b64encode(json.dumps(statement).encode()).decode()})
        bad_build = provenance("server")
        bad_build["buildDefinition"] = ["not", "a", "mapping"]
        bad_params = provenance("server")
        bad_params["buildDefinition"]["externalParameters"] = "server"
        bad_dep = provenance("server")
        bad_dep["buildDefinition"]["resolvedDependencies"] = ["git+x", "smlops:x"]
        for name, line in (("not JSON", "{oops"), ("no payload", "{}"), ("payload not base64 JSON", '{"payload": "!!"}'),
                           ("statement a list", raw([1])), ("predicate a list", envelope(PREDICATE_TYPE, [1])),
                           ("buildDefinition a list", envelope(PREDICATE_TYPE, bad_build)),
                           ("externalParameters text", envelope(PREDICATE_TYPE, bad_params)),
                           ("dependencies not objects", envelope(PREDICATE_TYPE, bad_dep))):
            cosign = self.cosign({"slsaprovenance1": [line]})
            with self.subTest(case=name), self.assertRaises(ImageError):
                verify_image(SERVER, self.key, "server", cosign=cosign)
        bom = envelope(BOM_TYPE, {"metadata": ["x"]})
        cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("model"))], "cyclonedx": [bom]})
        with self.assertRaisesRegex(ImageError, "no ML-BOM attestation"):
            verify_image(MODEL, self.key, "model", cosign=cosign)


    def test_an_attestation_nested_too_deeply_is_an_image_error(self):
        # json raises RecursionError for it, which is no ValueError: a traceback in place of NOT VERIFIED
        deep = "[" * 200_000 + "]" * 200_000
        for name, line in (("envelope", '{"payload": ' + deep + "}"),
                           ("statement", json.dumps({"payload": base64.b64encode(deep.encode()).decode()}))):
            cosign = self.cosign({"slsaprovenance1": [line]})
            with self.subTest(nested=name), self.assertRaisesRegex(ImageError, "not a DSSE envelope"):
                verify_image(SERVER, self.key, "server", cosign=cosign)

    def test_the_ml_bom_must_describe_the_model_the_provenance_names(self):
        # any ML-BOM of type machine-learning-model was accepted: an image whose provenance is ticket-router v4 passed
        # with the BOM of v3, or of another model, attested next to it
        prov = envelope(PREDICATE_TYPE, provenance("model"))
        for name, version in (("ticket-router", "3"), ("other-model", "4"), (None, None)):
            bom = ml_bom(name, version)
            if name is None:
                del bom["metadata"]["component"]["name"], bom["metadata"]["component"]["version"]
            cosign = self.cosign({"slsaprovenance1": [prov], "cyclonedx": [envelope(BOM_TYPE, bom)]})
            with self.subTest(name=name, version=version), self.assertRaisesRegex(ImageError, "ticket-router v4"):
                verify_image(MODEL, self.key, "model", model="ticket-router", version="4", cosign=cosign)
        cosign = self.cosign({"slsaprovenance1": [prov], "cyclonedx": [envelope(BOM_TYPE, ml_bom("ticket-router", "3")),
                                                                       envelope(BOM_TYPE, ml_bom())]})
        self.assertTrue(verify_image(MODEL, self.key, "model", cosign=cosign)["ml_bom"])     # one for v4 is enough


    def test_an_empty_expected_model_or_version_is_refused_not_skipped(self):
        # deploy-model.sh passes --model-version "$(jq -r .version bundle/release.json)": when that read fails the
        # version is "", and an empty --model-name or --model-version silently turned its check off
        cosign = self.cosign({"slsaprovenance1": [envelope(PREDICATE_TYPE, provenance("model", version="3"))],
                              "cyclonedx": [envelope(BOM_TYPE, ml_bom(version="3"))]})
        for model, version in (("ticket-router", ""), ("", "4"), ("ticket-router", "  "), (" ", None)):
            with self.subTest(model=model, version=version), self.assertRaisesRegex(ImageError, "empty"):
                verify_image(MODEL, self.key, "model", model=model, version=version, cosign=cosign)
        self.assertFalse(Path(cosign).with_name("calls.log").exists())             # refused before cosign runs


if __name__ == "__main__":
    unittest.main()
