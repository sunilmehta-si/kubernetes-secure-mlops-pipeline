import io
import unittest
from contextlib import redirect_stdout

from secure_mlops import __version__
from secure_mlops.cli import main


class CliTests(unittest.TestCase):
    def test_version(self):
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            main(["--version"])
        self.assertIn(__version__, out.getvalue())

    def test_no_command_prints_help(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main([]), 0)
        self.assertIn("usage: smlops", out.getvalue())


class DataCliTests(unittest.TestCase):
    def test_generate_writes_splits_and_manifest_then_validate_passes(self):
        import json
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["data", "generate", "--n", "1000", "-o", d]), 0)   # 30 per team in each split
            manifest = json.loads((Path(d) / "manifest.json").read_text())
            rows = manifest["rows"]
            self.assertEqual((sum(rows.values()), rows["test"]), (1000, 150))
            self.assertEqual(set(manifest["fingerprints"]), {"train", "validation", "test"})
            self.assertEqual(main(["data", "validate", str(Path(d) / "train.csv")]), 0)
            bad = Path(d) / "bad.csv"
            bad.write_text((Path(d) / "test.csv").read_text().replace(",email,", ",fax,", 1))
            self.assertEqual(main(["data", "validate", str(bad)]), 1)
            self.assertIn("'fax'", err.getvalue())
            self.assertEqual(main(["data", "generate", "--drift", "2", "-o", d]), 2)

    def test_combine_writes_retraining_data_or_refuses_overlapping_sources(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            base, recent = str(Path(d, "base")), str(Path(d, "recent"))
            self.assertEqual(main(["data", "generate", "--n", "1000", "-o", base]), 0)
            self.assertEqual(main(["data", "generate", "--n", "1000", "--seed", "11", "--drift", "0.6",
                                   "-o", recent]), 0)
            self.assertEqual(main(["data", "combine", "--base", base, "--recent", recent, "-o", str(Path(d, "c"))]), 0)
            self.assertRegex(err.getvalue(), r"and 150 recent test tickets")
            self.assertEqual(main(["data", "combine", "--base", base, "--recent", base, "-o", str(Path(d, "x"))]), 1)
            self.assertEqual(main(["data", "combine", "--base", d, "--recent", recent, "-o", str(Path(d, "y"))]), 2)

    def test_too_small_a_dataset_is_refused(self):
        import tempfile
        from contextlib import redirect_stderr
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["data", "generate", "--n", "400", "-o", d]), 1)
        self.assertIn("validation split failed the data contract", err.getvalue())   # ~12 tickets per team

    def test_default_dataset_passes_its_own_contract(self):
        # regression: the default 3000 tickets used to repeat template text 28% of the time, over the 25% limit
        import tempfile
        from contextlib import redirect_stderr
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["data", "generate", "-o", d]), 0, err.getvalue())


class TrainCliTests(unittest.TestCase):
    def test_train_promotes_then_blocks_a_worse_config(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path

        import mlflow
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            try:
                self.assertEqual(main(["data", "generate", "--n", "3000", "-o", f"{d}/data"]), 0)
                common = ["train", "--data", f"{d}/data", "--tracking-uri", f"sqlite:///{d}/mlflow.db", "-o", f"{d}/out",
                          "--gate", str(root / "configs/gate.yaml")]
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main([*common, "--config", str(root / "configs/train.yaml")]), 0)
                self.assertIn("**passed**", out.getvalue())
                self.assertIn("v1 promoted to champion", err.getvalue())
                weak = Path(d) / "weak.yaml"
                weak.write_text("c: 0.05\nmin_df: 5\n")
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main([*common, "--config", str(weak)]), 1)
                self.assertIn("v2 registered, not promoted", err.getvalue())
                self.assertEqual(main([*common, "--config", f"{d}/missing.yaml"]), 2)
            finally:
                mlflow.set_tracking_uri("")


class SigningCliTests(unittest.TestCase):
    def test_keys_train_signed_and_verify(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path

        import mlflow
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            uri = f"sqlite:///{d}/mlflow.db"
            try:
                self.assertEqual(main(["keys", "generate", "-o", f"{d}/keys"]), 0)
                self.assertEqual(main(["keys", "generate", "-o", f"{d}/keys"]), 1)        # never overwrites
                self.assertEqual(main(["data", "generate", "-o", f"{d}/data"]), 0)
                self.assertEqual(main(["train", "--data", f"{d}/data", "--tracking-uri", uri, "-o", f"{d}/out",
                                       "--config", str(root / "configs/train.yaml"), "--gate", str(root / "configs/gate.yaml"),
                                       "--signing-key", f"{d}/keys/signing-key.pem"]), 0)
                verify = ["verify", "--public-key", f"{d}/keys/signing-key.pub.pem", "--tracking-uri", uri]
                self.assertEqual(main(verify), 0)
                self.assertIn("v1 verified", err.getvalue())
                self.assertEqual(main([*verify, "--alias", "missing"]), 2)
            finally:
                mlflow.set_tracking_uri("")


class DriftCliTests(unittest.TestCase):
    def test_drill_drifted_batch_alerts_and_clean_batch_passes(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path

        import mlflow
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()):
            uri = f"sqlite:///{d}/mlflow.db"
            try:
                self.assertEqual(main(["data", "generate", "-o", f"{d}/data"]), 0)
                self.assertEqual(main(["data", "generate", "--seed", "21", "-o", f"{d}/clean"]), 0)
                self.assertEqual(main(["data", "generate", "--seed", "22", "--drift", "1", "-o", f"{d}/shifted"]), 0)
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["train", "--data", f"{d}/data", "--tracking-uri", uri, "-o", f"{d}/out",
                                           "--config", str(root / "configs/train.yaml"),
                                           "--gate", str(root / "configs/gate.yaml")]), 0)
                drift = ["drift", "--reference", f"{d}/data/train.csv", "--tracking-uri", uri,
                         "--policy", str(root / "configs/drift.yaml")]
                out = io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(main([*drift, "--current", f"{d}/clean/test.csv"]), 0)
                    self.assertEqual(main([*drift, "--current", f"{d}/shifted/test.csv"]), 1)
                self.assertIn("**ALERT**", out.getvalue())
                self.assertIn("Retraining recommended.", out.getvalue())
                self.assertIn("| accuracy drop |", out.getvalue())
            finally:
                mlflow.set_tracking_uri("")


class ServeCliTests(unittest.TestCase):
    def test_serves_only_a_verified_bundle(self):
        import os
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from tests.test_serve_bundle import make_bundle
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SMLOPS_VERIFY_KEY", None)
                self.assertEqual(main(["serve", "--bundle", f"{d}/b"]), 2)        # no key, no serving
            self.assertIn("unverified models are never served", err.getvalue())
            self.assertEqual(main(["serve", "--bundle", f"{d}/b", "--public-key", str(public)]), 2)   # no API keys
            self.assertIn("an endpoint anyone can call is never started", err.getvalue())
            from secure_mlops.serve.auth import add_client
            add_client(Path(d, "api-keys.txt"), "support")
            with mock.patch("uvicorn.run") as run:
                self.assertEqual(main(["serve", "--bundle", f"{d}/b", "--public-key", str(public), "--port", "9000",
                                       "--api-keys", f"{d}/api-keys.txt"]), 0)
            self.assertEqual(run.call_args.kwargs["port"], 9000)
            with mock.patch("uvicorn.run") as run:
                self.assertEqual(main(["serve", "--bundle", f"{d}/b", "--public-key", str(public), "--burst", "0",
                                       "--api-keys", f"{d}/api-keys.txt"]), 2)
            run.assert_not_called()
            (Path(d, "b", "model", "model.skops")).write_bytes(b"swapped")
            with mock.patch("uvicorn.run") as run:
                self.assertEqual(main(["serve", "--bundle", f"{d}/b", "--public-key", str(public),
                                       "--api-keys", f"{d}/api-keys.txt"]), 2)
            run.assert_not_called()                                              # never opened a port
            self.assertIn("refusing to serve", err.getvalue())


class ApiKeysCliTests(unittest.TestCase):
    def test_add_prints_the_key_once_and_stores_its_hash(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path

        from secure_mlops.serve.auth import authenticate, load
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["api-keys", "add", "--client", "support-tool", "--file", f"{d}/k/api-keys.txt"]), 0)
            key = out.getvalue().strip()
            self.assertTrue(key.startswith("smk_"))
            self.assertNotIn(key, Path(d, "k/api-keys.txt").read_text())
            self.assertEqual(authenticate(load(f"{d}/k/api-keys.txt"), key), "support-tool")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["api-keys", "add", "--client", "support-tool", "--file", f"{d}/k/api-keys.txt"]), 1)


class RetrainCheckCliTests(unittest.TestCase):
    def run_check(self, payload: str):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err:
            Path(d, "p.json").write_text(payload)
            code = main(["retrain-check", str(Path(d, "p.json"))])
        return code, out.getvalue(), err.getvalue()

    def test_a_firing_retrain_alert_says_true_and_why(self):
        code, out, err = self.run_check('{"alerts": [{"status": "firing", "labels": {"alertname": '
                                        '"TicketRouterNewVocabulary", "action": "retrain"}, '
                                        '"annotations": {"summary": "1.45x unknown words"}}]}')
        self.assertEqual((code, out), (0, "retrain=true\n"))
        self.assertIn("TicketRouterNewVocabulary: 1.45x unknown words", err)

    def test_nothing_to_do_and_garbage_are_told_apart(self):
        self.assertEqual(self.run_check('{"alerts": []}')[:2], (0, "retrain=false\n"))
        self.assertEqual(self.run_check("not json")[0], 2)
        self.assertEqual(self.run_check('["alerts"]')[0], 2)
        self.assertEqual(self.run_check('{"alerts": ["x"]}')[0], 2)

    def test_a_payload_nested_too_deeply_is_refused_with_a_message(self):
        # json.loads gives up on it with a RecursionError, which is no ValueError: it was a traceback
        code, _, err = self.run_check('{"alerts": ' + "[" * 100_000 + "]" * 100_000 + "}")
        self.assertEqual(code, 2)
        self.assertIn("nested too deeply", err)

    def test_alerts_that_are_not_a_list_are_garbage_not_a_traceback(self):
        for payload in ('{"alerts": null}', '{"alerts": 3}'):
            with self.subTest(payload=payload):
                code, out, err = self.run_check(payload)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("not an Alertmanager payload: alerts must be a list", err)


class RenderReleaseCliTests(unittest.TestCase):
    def test_writes_manifests_or_refuses_a_tag(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        model = "kind-registry:5000/ticket-router@sha256:" + "a" * 64
        server = "kind-registry:5000/smlops/server@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["render-release", "--model-image", model, "--server-image", server, "-o", d]), 0)
            self.assertIn(f"oci://{model}", Path(d, "inferenceservice.yaml").read_text())
            self.assertEqual(main(["render-release", "--model-image", model.split("@")[0] + ":latest",
                                   "--server-image", server, "-o", str(Path(d, "x"))]), 2)
        self.assertIn("pinned by digest", err.getvalue())


    def test_a_new_release_for_prod_is_refused(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        model = "kind-registry:5000/ticket-router@sha256:" + "a" * 64
        server = "kind-registry:5000/smlops/server@sha256:" + "b" * 64
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["render-release", "--env", "prod", "--model-image", model, "--server-image", server,
                                   "-o", d]), 2)
            self.assertEqual(list(Path(d).iterdir()), [])
        self.assertIn("prod runs only images that ran in staging", err.getvalue())


class AlertRelayCliTests(unittest.TestCase):
    def test_refuses_to_start_unless_it_is_safe_and_knows_where_to_send(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            keys, empty, token = Path(d, "keys.txt"), Path(d, "empty.txt"), Path(d, "token")
            empty.write_text("# nobody\n")
            token.write_text("")
            with redirect_stdout(io.StringIO()):
                main(["api-keys", "add", "--client", "alertmanager", "--file", str(keys)])
            for argv in (["--api-keys", str(keys)],                                         # nowhere to send
                         ["--api-keys", str(keys), "--dry-run", "--repo", "a/b"],           # both
                         ["--api-keys", str(keys), "--repo", "a/b"],                        # no token file
                         ["--api-keys", str(empty), "--dry-run"],                           # anyone could call it
                         ["--api-keys", str(keys), "--repo", "a/b", "--github-token-file", str(token)],
                         ["--api-keys", str(keys), "--repo", "not a repo", "--github-token-file", str(keys)],
                         ["--api-keys", str(keys), "--dry-run", "--cooldown", "-1"]):
                with self.subTest(argv=argv):
                    self.assertEqual(main(["alert-relay", *argv]), 2)
        self.assertIn("empty.txt: no keys", err.getvalue())


class RollbackAndRetireCliTests(unittest.TestCase):
    def test_rollback_one_step_then_retire_blocks_promotion(self):
        import tempfile
        from contextlib import redirect_stderr

        import mlflow
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            uri = f"sqlite:///{d}/mlflow.db"
            common = ["--tracking-uri", uri]
            try:
                self.assertEqual(main(["data", "generate", "-o", f"{d}/data"]), 0)       # enough to pass the floors
                for run in ("a", "b"):                    # the same config twice: v2 passes the gate against v1
                    self.assertEqual(main(["train", "--data", f"{d}/data", "-o", f"{d}/{run}", *common]), 0)
                self.assertEqual(main(["rollback", *common]), 0)
                self.assertIn("champion is v1 again", err.getvalue())
                self.assertEqual(main(["rollback", *common]), 1)                  # only one step back
                self.assertEqual(main(["retire", "--reason", "replaced", "--by", "@owner", "--model-name", "nope",
                                       *common]), 2)
                self.assertEqual(main(["retire", "--reason", "replaced", "--by", "@owner", *common]), 0)
                self.assertIn("removed champion, challenger", err.getvalue())
                self.assertEqual(main(["train", "--data", f"{d}/data", "-o", f"{d}/c", *common]), 2)
                self.assertIn("is retired; nothing is promoted", err.getvalue())
            finally:
                mlflow.set_tracking_uri("")


class ArgoCdCiCliTests(unittest.TestCase):
    def test_writes_both_manifests_or_refuses_a_foreign_source(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path

        import yaml
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()):
            out = Path(d, "argocd.yaml")
            self.assertEqual(main(["argocd-ci", "--source", "oci://kind-registry:5000/smlops/release",
                                   "--revision", "run-7", "-o", str(out)]), 0)
            kinds = [doc["kind"] for doc in yaml.safe_load_all(out.read_text())]
            self.assertEqual(kinds, ["AppProject", "Application"])
            self.assertEqual(main(["argocd-ci", "--source", "oci://ghcr.io/x/y", "--revision", "v1",
                                   "-o", str(Path(d, "x.yaml"))]), 2)


class PromoteCliTests(unittest.TestCase):
    def test_refuses_to_skip_staging_and_explains(self):
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["promote", "--from", "dev", "--to", "prod"]), 2)
            self.assertEqual(main(["promote", "--from", "staging", "--to", "prod"]), 2)   # nothing in staging yet
        self.assertIn("prod is promoted from staging, not dev", err.getvalue())
        self.assertIn("staging has no release yet", err.getvalue())


class ProvenanceCliTests(unittest.TestCase):
    def test_writes_the_predicate_or_refuses_a_short_sha_and_a_missing_bundle(self):
        import json
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            out = Path(d, "p.json")
            self.assertEqual(main(["provenance", "--kind", "server", "--commit", "b" * 40, "-o", str(out)]), 0)
            self.assertEqual(json.loads(out.read_text())["buildDefinition"]["externalParameters"], {"kind": "server"})
            self.assertEqual(main(["provenance", "--kind", "server", "--commit", "abc", "-o", str(out)]), 2)
            self.assertEqual(main(["provenance", "--kind", "model", "--commit", "b" * 40, "--bundle", d,
                                   "-o", str(out)]), 2)
        self.assertIn("full git SHA", err.getvalue())


class AuditSummaryCliTests(unittest.TestCase):
    def test_prints_the_tables_or_refuses_a_missing_file(self):
        import json
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            log = Path(d, "audit.log")
            log.write_text(json.dumps({"event": "predict", "client": "support-tool", "tickets": 2,
                                       "digest": "sha256:aa"}) + "\n")
            self.assertEqual(main(["audit-summary", str(log)]), 0)
            self.assertEqual(main(["audit-summary", str(Path(d, "missing.log"))]), 2)
        self.assertIn("| support-tool | 1 | 2 | 0 | - |", out.getvalue())


class VersionsCliTests(unittest.TestCase):
    def test_reports_and_strict_exit_from_a_fake_upstream(self):
        import json
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from pathlib import Path
        from unittest import mock

        from secure_mlops import versions
        latest = dict.fromkeys(versions.COMPONENTS.values(), "v9.9.9")
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest", lambda repo: latest[repo]), \
                mock.patch.object(versions, "github_stable", lambda repo: []), \
                mock.patch.object(versions, "github_release_body", lambda repo, tag: versions.load_pins()["KIND_NODE_IMAGE"]):
            self.assertEqual(main(["versions", "-o", str(Path(d, "v.md")), "--json", str(Path(d, "v.json"))]), 0)
            self.assertIn("behind upstream", Path(d, "v.md").read_text())
            self.assertTrue(all(row["adopt_now"] for row in json.loads(Path(d, "v.json").read_text())[:-1]))
            self.assertTrue(json.loads(Path(d, "v.json").read_text())[-1]["ok"])      # the node image check rides along
            self.assertEqual(main(["versions", "--strict"]), 1)
        self.assertIn("| HELM_VERSION", out.getvalue())
        self.assertIn("pin(s) behind upstream", err.getvalue())

    def test_strict_passes_while_every_newer_release_is_too_new(self):
        from contextlib import redirect_stderr, redirect_stdout
        from datetime import date
        from unittest import mock

        from secure_mlops import versions
        fresh = versions.Release("v9.9.9", date.today())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest", lambda repo: fresh), \
                mock.patch.object(versions, "github_stable", lambda repo: [fresh]), \
                mock.patch.object(versions, "github_release_body", lambda repo, tag: versions.load_pins()["KIND_NODE_IMAGE"]):
            self.assertEqual(main(["versions", "--strict"]), 0)
        self.assertIn("too new to adopt", err.getvalue())
        self.assertNotIn("pin(s) behind upstream", err.getvalue())


    def test_strict_fails_when_an_earlier_release_is_old_enough_though_the_latest_is_not(self):
        from contextlib import redirect_stderr, redirect_stdout
        from datetime import date, timedelta
        from unittest import mock

        from secure_mlops import versions
        fresh = versions.Release("v9.9.9", date.today())
        aged = versions.Release("v9.9.8", date.today() - timedelta(days=20))
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest", lambda repo: fresh), \
                mock.patch.object(versions, "github_stable", lambda repo: [fresh, aged]), \
                mock.patch.object(versions, "github_release_body", lambda repo, tag: versions.load_pins()["KIND_NODE_IMAGE"]):
            self.assertEqual(main(["versions", "--strict"]), 1)
        self.assertIn("**v9.9.8**", out.getvalue())
        self.assertIn(f"HELM_VERSION {versions.load_pins()['HELM_VERSION']} -> v9.9.8", err.getvalue())
        self.assertIn("(v9.9.8 is adoptable now)", err.getvalue())


class VersionsPinnedEarlyCliTests(unittest.TestCase):
    def test_strict_fails_on_a_pin_younger_than_two_weeks(self):
        from contextlib import redirect_stderr, redirect_stdout
        from datetime import date
        from unittest import mock

        from secure_mlops import versions
        pins = versions.load_pins()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest",
                                  lambda repo: versions.Release(pins[next(k for k, v in versions.COMPONENTS.items()
                                                                          if v == repo)], date.today())), \
                mock.patch.object(versions, "github_release_body", lambda repo, tag: pins["KIND_NODE_IMAGE"]):
            self.assertEqual(main(["versions"]), 0)
            self.assertEqual(main(["versions", "--strict"]), 1)
        self.assertIn(f"HELM_VERSION {pins['HELM_VERSION']} (published {date.today()}, adoptable", err.getvalue())


class VersionsOutputCliTests(unittest.TestCase):
    def test_an_output_path_that_cannot_be_written_is_reported_not_a_traceback(self):
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from pathlib import Path
        from unittest import mock

        from secure_mlops import versions
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest", lambda repo: "v0.0.1"), \
                mock.patch.object(versions, "github_release_body", lambda repo, tag: versions.load_pins()["KIND_NODE_IMAGE"]):
            for flag in ("-o", "--json"):
                with self.subTest(flag=flag):
                    self.assertEqual(main(["versions", flag, str(Path(d, "missing", "v.out"))]), 2)
        self.assertIn("No such file or directory", err.getvalue())


class VerifyImageCliTests(unittest.TestCase):
    def test_needs_at_least_one_image(self):
        from contextlib import redirect_stderr
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["verify-image", "--cosign-key", "k.pub"]), 2)
        self.assertIn("give --model-image, --server-image or both", err.getvalue())

    def test_an_empty_image_beside_a_good_one_is_refused_not_skipped(self):
        # scripts/deploy-model.sh passes both images from variables: with one empty, only the other was verified and
        # the command exited 0, so the release went on with an image nothing had checked
        from contextlib import redirect_stderr
        from unittest import mock
        with redirect_stderr(io.StringIO()) as err, mock.patch("secure_mlops.images.verify_image") as verify:
            for empty, given in (("--model-image", "--server-image"), ("--server-image", "--model-image")):
                for value in ("", " "):
                    with self.subTest(empty=empty, value=value):
                        self.assertEqual(main(["verify-image", empty, value, given, "r/s@sha256:" + "a" * 64,
                                               "--cosign-key", "k.pub"]), 2)
            verify.assert_not_called()
        self.assertIn("--model-image is empty", err.getvalue())
        self.assertIn("--server-image is empty", err.getvalue())


class LoadCliTests(unittest.TestCase):
    def test_refuses_to_run_without_a_key_or_with_unknown_objectives(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            empty = Path(d, "key"); empty.write_text("\n")
            self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(empty)]), 2)
            bad = Path(d, "s.yaml"); bad.write_text("p95_ms: 1\nextra: 2\n")
            key = Path(d, "k"); key.write_text("smk_x")
            self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(key),
                                   "--objectives", str(bad)]), 2)
            with mock.patch("sys.stdin", io.StringIO("")):
                self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x"]), 2)
        self.assertIn("no API key", err.getvalue())
        self.assertIn("unknown serving objective", err.getvalue())


class DataValidateUnreadableCliTests(unittest.TestCase):
    def test_an_empty_or_non_utf8_csv_is_refused_with_a_message(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            empty, binary = Path(d, "empty.csv"), Path(d, "export.csv")
            empty.write_text("")
            binary.write_bytes("ticket_id,text\nT1,caf\xe9 au lait\n".encode("latin-1"))
            self.assertEqual(main(["data", "validate", str(empty)]), 2)
            self.assertEqual(main(["data", "validate", str(binary)]), 2)
        self.assertIn("No columns to parse", err.getvalue())
        self.assertIn("utf-8", err.getvalue())


class RollbackAndRetireHintsCliTests(unittest.TestCase):
    def test_the_next_steps_name_the_directory_prod_is_released_from(self):
        import re
        from contextlib import redirect_stderr
        from unittest import mock

        from secure_mlops import registry
        from secure_mlops.gitops import ROOT, release_dir
        with redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(registry, "rollback", return_value=registry.Version("ticket-router", "1")), \
                mock.patch.object(registry, "retire", return_value=["champion"]):
            self.assertEqual(main(["rollback", "--tracking-uri", "sqlite:///:memory:"]), 0)
            self.assertEqual(main(["retire", "--reason", "replaced", "--by", "@owner",
                                   "--tracking-uri", "sqlite:///:memory:"]), 0)
        named = set(re.findall(r"deploy/gitops/[\w/-]+", err.getvalue()))
        self.assertEqual(named, {release_dir("prod").relative_to(ROOT).as_posix() + "/"})
        for path in re.findall(r"configs/models/[\w.-]+", err.getvalue()):
            self.assertTrue((ROOT / path).is_file(), path)


class VerifyMissingVersionCliTests(unittest.TestCase):
    def test_a_version_the_registry_does_not_have_is_an_error_not_a_failed_check(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path

        import mlflow
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            key = Path(d, "signing-key.pub.pem")
            key.write_text("")
            try:
                for version in ("99", "abc"):
                    self.assertEqual(main(["verify", "--version", version, "--public-key", str(key),
                                           "--tracking-uri", f"sqlite:///{d}/mlflow.db"]), 2)
            finally:
                mlflow.set_tracking_uri("")
        self.assertIn("smlops: Model Version (name=ticket-router, version=99) not found", err.getvalue())
        self.assertNotIn("NOT VERIFIED", err.getvalue())


class DataCombineUnreadableCliTests(unittest.TestCase):
    def test_an_empty_recent_split_is_refused_with_a_message(self):
        import shutil
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            base, recent = Path(d, "base"), Path(d, "recent")
            self.assertEqual(main(["data", "generate", "--n", "1000", "-o", str(base)]), 0)
            shutil.copytree(base, recent)
            Path(recent, "test.csv").write_text("")              # an export that wrote nothing
            self.assertEqual(main(["data", "combine", "--base", str(base), "--recent", str(recent),
                                   "-o", str(Path(d, "c"))]), 2)
        self.assertIn("No columns to parse", err.getvalue())


class RunLocalCliTests(unittest.TestCase):
    def test_a_failed_run_is_not_reported_with_the_previous_runs_model(self):
        # raise_on_error=False: a failed step leaves the aliases as the last successful run set them, and that
        # run's champion must not be announced as this run's result.
        import tempfile
        from contextlib import redirect_stderr
        from unittest import mock

        import mlflow

        from secure_mlops import pipeline, registry
        earlier = registry.Version("ticket-router", "3")            # the last run's model, champion and challenger
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch("kfp.local.init"), mock.patch.object(pipeline, "training_pipeline") as run, \
                mock.patch.object(registry, "by_alias", return_value=earlier):
            try:
                code = main(["pipeline", "run-local", "--tracking-uri", f"sqlite:///{d}/mlflow.db", "-o", d])
            finally:
                mlflow.set_tracking_uri("")
        run.assert_called_once()
        self.assertEqual(code, 2)
        self.assertIn("the pipeline failed before publishing a model", err.getvalue())
        self.assertNotIn("is the new champion", err.getvalue())


class ServeBudgetCliTests(unittest.TestCase):
    def test_a_ticket_budget_that_is_not_a_finite_number_is_refused(self):
        # float() takes "nan" and "inf": a NaN rate let every batch through and an infinite burst lifted the cap,
        # so a client's ticket budget (threat T9) silently disappeared.
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops.serve.auth import add_client
        from tests.test_serve_bundle import make_bundle
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            add_client(Path(d, "api-keys.txt"), "support")
            common = ["serve", "--bundle", f"{d}/b", "--public-key", str(public), "--api-keys", f"{d}/api-keys.txt"]
            for flag, value in (("--tickets-per-minute", "nan"), ("--tickets-per-minute", "inf"),
                                ("--burst", "nan"), ("--burst", "inf")):
                with self.subTest(flag=flag, value=value), mock.patch("uvicorn.run") as run:
                    self.assertEqual(main([*common, flag, value]), 2)
                    run.assert_not_called()
        self.assertIn("--tickets-per-minute and --burst must be finite numbers above 0", err.getvalue())


    def test_a_burst_below_one_ticket_is_refused(self):
        # a request carries at least one ticket and one larger than the burst is refused for good: --burst 0.5
        # started a server that answered 413 to every request
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops.serve.auth import add_client
        from tests.test_serve_bundle import make_bundle
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch("uvicorn.run") as run:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            add_client(Path(d, "api-keys.txt"), "support")
            self.assertEqual(main(["serve", "--bundle", f"{d}/b", "--public-key", str(public), "--api-keys",
                                   f"{d}/api-keys.txt", "--burst", "0.5"]), 2)
            run.assert_not_called()
        self.assertIn("--burst must be at least 1", err.getvalue())

class AlertRelayCooldownCliTests(unittest.TestCase):
    def test_a_cooldown_that_is_not_a_finite_number_is_refused(self):
        # a NaN cooldown compares false, so every repeat of a firing alert would start a retraining run; an
        # infinite one would let the first dispatch be the last until the relay restarts
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            keys = Path(d, "keys.txt")
            with redirect_stdout(io.StringIO()):
                main(["api-keys", "add", "--client", "alertmanager", "--file", str(keys)])
            for value in ("nan", "inf", "-1"):
                with self.subTest(cooldown=value), mock.patch("uvicorn.run") as run:
                    self.assertEqual(main(["alert-relay", "--api-keys", str(keys), "--dry-run", "--cooldown", value]), 2)
                    run.assert_not_called()
            with mock.patch("uvicorn.run") as run:
                self.assertEqual(main(["alert-relay", "--api-keys", str(keys), "--dry-run", "--cooldown", "0"]), 0)
        self.assertIn("--cooldown must be a finite number of seconds, 0 or more", err.getvalue())


class UnwritableOutputCliTests(unittest.TestCase):
    def test_an_output_path_that_cannot_be_written_is_an_error_and_the_result_is_still_shown(self):
        # exit 1 means "objectives missed" or "gate failed" to the callers; a traceback from writing -o must not
        # read as one, and a load run's measurements must not be lost to it
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops import load, promotion
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err:
            missing = str(Path(d, "no-such-dir", "out"))
            key = Path(d, "key")
            key.write_text("smk_x")
            with mock.patch.object(load, "run", return_value={"requests": 300}), \
                    mock.patch.object(load, "judge", return_value={"passed": True}), \
                    mock.patch.object(load, "markdown", return_value="load report\n"):
                self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(key),
                                       "-o", missing]), 2)
            self.assertIn("load report", out.getvalue())
            with mock.patch.object(promotion, "promotion_request", return_value="body\n"):
                self.assertEqual(main(["promotion-request", "-o", missing]), 2)
        self.assertEqual(err.getvalue().count("No such file or directory"), 2)


class VerifyEmptyKeyCliTests(unittest.TestCase):
    def test_an_empty_public_key_is_refused_not_read_as_verification_off(self):
        # registry.load reads an empty key as "no key" and loads the model unchecked, so `--public-key "$UNSET"`
        # printed "verified: every file matches its signature" for a model whose signature was never looked at
        from contextlib import redirect_stderr
        from unittest import mock

        from secure_mlops import registry
        with redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(registry, "by_alias", return_value=registry.Version("ticket-router", "1")), \
                mock.patch("mlflow.MlflowClient"), mock.patch.object(registry, "load") as load:
            for key in ("", "  "):
                with self.subTest(key=key):
                    self.assertEqual(main(["verify", "--public-key", key]), 2)
            load.assert_not_called()
        self.assertNotIn("every file matches", err.getvalue())
        self.assertIn("--public-key is empty", err.getvalue())


class VerifyEmptyVersionCliTests(unittest.TestCase):
    def test_an_empty_version_is_refused_not_read_as_the_champion(self):
        # `--version "$VERSION"` with the variable unset verified the champion instead, and exited 0 for a version
        # nobody had looked at
        from contextlib import redirect_stderr
        from unittest import mock

        from secure_mlops import registry
        with redirect_stderr(io.StringIO()) as err, mock.patch("mlflow.MlflowClient"), \
                mock.patch.object(registry, "by_alias", return_value=registry.Version("ticket-router", "1")) as alias, \
                mock.patch.object(registry, "load") as load:
            for version in ("", "  "):
                with self.subTest(version=version):
                    self.assertEqual(main(["verify", "--version", version, "--public-key", "k.pem"]), 2)
            alias.assert_not_called()
            load.assert_not_called()
            self.assertEqual(main(["verify", "--public-key", "k.pem"]), 0)          # left out: the champion, as before
        self.assertIn("--version is empty", err.getvalue())


class VersionsPinnedEarlyThenSupersededCliTests(unittest.TestCase):
    def test_strict_fails_on_a_young_pin_though_a_newer_release_is_out(self):
        # a pin bumped to a release two days old passed --strict as soon as a newer, also young, release appeared
        from contextlib import redirect_stderr
        from datetime import date, timedelta
        from unittest import mock

        from secure_mlops import versions
        pins = versions.load_pins()
        pin_of = {repo: pins[name] for name, repo in versions.COMPONENTS.items()}
        fresh = versions.Release("v9.9.9", date.today())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest", lambda repo: fresh), \
                mock.patch.object(versions, "github_stable",
                                  lambda repo: [fresh, versions.Release(pin_of[repo], date.today() - timedelta(days=2))]), \
                mock.patch.object(versions, "github_release_body", lambda repo, tag: pins["KIND_NODE_IMAGE"]):
            self.assertEqual(main(["versions", "--strict"]), 1)
        self.assertIn(f"HELM_VERSION {pins['HELM_VERSION']} (published {date.today() - timedelta(days=2)}, adoptable",
                      err.getvalue())


class AuditSummaryUndecodableCliTests(unittest.TestCase):
    def test_a_line_that_is_not_utf8_is_skipped_not_a_traceback(self):
        # kubectl logs interleave whatever the containers wrote; one byte that is not UTF-8 ended the summary in a
        # UnicodeDecodeError, on a file or on stdin, instead of counting that line as skipped like any other
        import json
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock
        event = json.dumps({"event": "predict", "client": "support-tool", "tickets": 2, "digest": "sha256:aa"}).encode()
        data = event + b"\n\xff\xfe binary noise\n" + event + b"\n"
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()):
            log = Path(d, "audit.log")
            log.write_bytes(data)
            self.assertEqual(main(["audit-summary", str(log)]), 0)
            with mock.patch("sys.stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8")):
                self.assertEqual(main(["audit-summary", "-"]), 0)
        self.assertEqual(out.getvalue().count("| support-tool | 2 | 4 | 0 | - |"), 2)
        self.assertEqual(out.getvalue().count("1 line"), 2, out.getvalue())


class LoadKeyFileUndecodableCliTests(unittest.TestCase):
    def test_a_key_file_that_is_not_text_is_refused_with_a_message(self):
        # a binary file given as --api-key-file (the signing key's DER form, say) was a UnicodeDecodeError traceback
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops import load
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(load, "run") as run:
            key = Path(d, "key.der")
            key.write_bytes(b"\x30\x82\xff\xfe")
            self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(key)]), 2)
            run.assert_not_called()
        self.assertIn(f"smlops: {key} is not a text file", err.getvalue())


class ListenPortCliTests(unittest.TestCase):
    def test_a_port_outside_1_to_65535_is_refused_before_the_server_starts(self):
        # argparse takes any int: serve and alert-relay printed that they were listening, then uvicorn ended in an
        # OverflowError traceback from bind()
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops.serve.auth import add_client
        from tests.test_serve_bundle import make_bundle
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            add_client(Path(d, "api-keys.txt"), "support")
            commands = (["serve", "--bundle", f"{d}/b", "--public-key", str(public), "--api-keys", f"{d}/api-keys.txt"],
                        ["alert-relay", "--api-keys", f"{d}/api-keys.txt", "--dry-run"])
            for command in commands:
                for port in ("0", "-1", "65536", "70000"):
                    with self.subTest(command=command[0], port=port), mock.patch("uvicorn.run") as run:
                        self.assertEqual(main([*command, "--port", port]), 2)
                        run.assert_not_called()
                with mock.patch("uvicorn.run") as run:
                    self.assertEqual(main([*command, "--port", "65535"]), 0)
                    run.assert_called_once()
        self.assertIn("--port must be between 1 and 65535", err.getvalue())
        self.assertNotIn("on 0.0.0.0:70000", err.getvalue())


class OutputUnderAFileCliTests(unittest.TestCase):
    def test_an_output_directory_that_cannot_be_made_is_an_error_not_a_traceback(self):
        # data generate, keys generate, api-keys add and pipeline compile made their output directory outside any
        # handler, so a path under an existing file ended in a FileExistsError or NotADirectoryError traceback
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as err:
            blocker = Path(d, "file")
            blocker.write_text("")
            for argv in (["data", "generate", "--n", "300", "-o", f"{blocker}/data"],
                         ["keys", "generate", "-o", f"{blocker}/keys"],
                         ["api-keys", "add", "--client", "support", "--file", f"{blocker}/keys/api-keys.txt"],
                         ["pipeline", "compile", "-o", f"{blocker}/pipelines/p.yaml"]):
                with self.subTest(command=argv[:2]):
                    self.assertEqual(main(argv), 2)
        self.assertEqual(err.getvalue().count(f"smlops: cannot write {blocker}/"), 4, err.getvalue())


class RegistryFilesUnreachableCliTests(unittest.TestCase):
    def test_model_files_the_registry_cannot_fetch_are_an_error_not_a_traceback(self):
        # with a sqlite registry the artifacts sit under ./mlruns of wherever training ran; verify, drift and package
        # run from another directory ended in an MlflowException traceback from download_artifacts
        from contextlib import redirect_stderr
        from unittest import mock

        from mlflow.exceptions import MlflowException

        from secure_mlops import registry
        from secure_mlops.serve import package
        gone = MlflowException("Failed to download artifacts from path 'model.sig.json'")
        with redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()), \
                mock.patch.object(registry, "by_alias", return_value=registry.Version("ticket-router", "1")), \
                mock.patch("mlflow.MlflowClient"), mock.patch.object(registry, "load", side_effect=gone), \
                mock.patch.object(package, "package", side_effect=gone):
            self.assertEqual(main(["verify", "--public-key", "k.pem"]), 2)
            self.assertEqual(main(["drift", "--reference", "a.csv", "--current", "b.csv"]), 2)
            self.assertEqual(main(["package", "--public-key", "k.pem", "-o", "never-written"]), 1)
        self.assertEqual(err.getvalue().count("Failed to download artifacts from path 'model.sig.json'"), 3)
        self.assertNotIn("NOT VERIFIED", err.getvalue())


class TrainRegistryUnusableCliTests(unittest.TestCase):
    def test_a_tracking_uri_mlflow_cannot_use_is_an_error_not_a_traceback(self):
        # a mistyped --tracking-uri (or a registry server that is down) ended train in an MlflowException traceback
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        import mlflow
        from mlflow.exceptions import MlflowException

        from secure_mlops import steps
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(steps, "train_and_gate", side_effect=MlflowException("registry unavailable")):
            try:
                self.assertEqual(main(["train", "--data", d, "--tracking-uri", "bogus://x", "-o", f"{d}/out",
                                       "--config", str(root / "configs/train.yaml"),
                                       "--gate", str(root / "configs/gate.yaml")]), 2)
            finally:
                mlflow.set_tracking_uri("")
        self.assertIn("smlops: registry unavailable", err.getvalue())


class RunLocalDataSpecCliTests(unittest.TestCase):
    def test_tickets_seed_or_drift_data_generate_refuses_are_refused_before_the_pipeline_runs(self):
        # data generate refuses --drift 2 or --n 3 with the reason; run-local started the pipeline anyway, and its
        # data step failed with nothing but "the pipeline failed before publishing a model; see the step logs"
        import tempfile
        from contextlib import redirect_stderr
        from unittest import mock

        import mlflow

        from secure_mlops import pipeline
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch("kfp.local.init"), mock.patch.object(pipeline, "training_pipeline") as run:
            try:
                for flag, value, reason in (("--drift", "2", "drift must be between 0 and 1"),
                                            ("--n", "3", "n must be at least"), ("--seed", "-1", "seed must be")):
                    with self.subTest(flag=flag):
                        self.assertEqual(main(["pipeline", "run-local", flag, value,
                                               "--tracking-uri", f"sqlite:///{d}/mlflow.db", "-o", d]), 2)
                        self.assertIn(f"smlops: {reason}", err.getvalue())
            finally:
                mlflow.set_tracking_uri("")
        run.assert_not_called()


class ServeUnloadableModelCliTests(unittest.TestCase):
    def test_a_signed_model_that_cannot_be_loaded_is_refused_not_a_traceback(self):
        # load_verified's errors were caught only as BundleError, KeyFileError or OSError: a signed bundle whose skops
        # file is not a zip (BadZipFile), whose metadata lacks a field (KeyError) or that MLflow refuses
        # (MlflowException) ended serve in a traceback instead of the refusal every other bad bundle gets
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from mlflow.exceptions import MlflowException

        from secure_mlops.serve import bundle
        from secure_mlops.serve.auth import add_client
        from secure_mlops.signing import sign
        from tests.test_serve_bundle import make_bundle
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch("uvicorn.run") as run:
            root = Path(d, "b")
            private, public = make_bundle(root, Path(d, "keys"))
            (root / "model" / "model.skops").write_bytes(b"not a zip")          # broken, but signed as it is
            (root / "model.sig.json").unlink()
            sign(root / "model", root / "model.sig.json", private)
            add_client(Path(d, "api-keys.txt"), "support")
            argv = ["serve", "--bundle", str(root), "--public-key", str(public), "--api-keys", f"{d}/api-keys.txt"]
            self.assertEqual(main(argv), 2)
            with mock.patch.object(bundle, "safe_load", side_effect=MlflowException("model flavor is unreadable")):
                self.assertEqual(main(argv), 2)
            run.assert_not_called()
        self.assertEqual(err.getvalue().count(f"smlops: refusing to serve: the signed model in {root} cannot be "
                                              "loaded"), 2, err.getvalue())
        self.assertIn("model flavor is unreadable", err.getvalue())


class UnreadableRegistryCliTests(unittest.TestCase):
    """A registry that cannot answer is reported as such, not as a model with no champion."""

    def test_drift_and_rollback_report_the_registry_error(self):
        from contextlib import redirect_stderr
        from unittest import mock

        from mlflow.exceptions import MlflowException
        from mlflow.protos import databricks_pb2 as codes

        from secure_mlops import registry
        client = mock.Mock()
        client.get_model_version_by_alias.side_effect = MlflowException(
            "Model Registry features are not supported by the store", error_code=codes.FEATURE_DISABLED)
        for argv in (["drift", "--reference", "r.csv", "--current", "c.csv", "--tracking-uri", "bogus://x"],
                     ["rollback", "--tracking-uri", "bogus://x"]):
            err = io.StringIO()
            with self.subTest(command=argv[0]), mock.patch.object(registry, "MlflowClient", return_value=client), \
                    mock.patch("mlflow.set_tracking_uri"), redirect_stderr(err):
                self.assertEqual(main(argv), 2)
            self.assertIn("cannot read ticket-router from the registry", err.getvalue())
            self.assertNotIn("no champion", err.getvalue())
            self.assertNotIn("no previous champion", err.getvalue())


class VerifyUnreadableRegistryCliTests(unittest.TestCase):
    def test_a_registry_that_cannot_answer_for_the_alias_is_an_error_not_a_traceback(self):
        # verify read the alias outside any handler: a registry that is down or a mistyped --tracking-uri ended in an
        # MlflowException traceback, where rollback and drift report the registry error
        from contextlib import redirect_stderr
        from unittest import mock

        from mlflow.exceptions import MlflowException
        from mlflow.protos import databricks_pb2 as codes

        from secure_mlops import registry
        client = mock.Mock()
        client.get_model_version_by_alias.side_effect = MlflowException(
            "Model Registry features are not supported by the store", error_code=codes.FEATURE_DISABLED)
        with redirect_stderr(io.StringIO()) as err, mock.patch.object(registry, "MlflowClient", return_value=client), \
                mock.patch("mlflow.set_tracking_uri"), mock.patch.object(registry, "load") as load:
            self.assertEqual(main(["verify", "--public-key", "k.pub", "--tracking-uri", "bogus://x"]), 2)
            load.assert_not_called()
        self.assertIn("smlops: cannot read ticket-router from the registry: Model Registry features are not "
                      "supported", err.getvalue())
        self.assertNotIn("has no alias", err.getvalue())


class PromotionRequestUnreadableCliTests(unittest.TestCase):
    def test_a_run_dir_that_cannot_be_read_is_an_error_not_a_traceback(self):
        # only a missing file was reported: a --run-dir that is a file (NotADirectoryError) or a model card that is
        # not UTF-8 (UnicodeDecodeError) ended promotion-request in a traceback
        import json
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            not_a_dir = Path(d, "gate.md")
            not_a_dir.write_text("# gate\n")
            self.assertEqual(main(["promotion-request", "--run-dir", str(not_a_dir)]), 2)
            run = Path(d, "run")
            run.mkdir()
            Path(run, "release.json").write_text(json.dumps({"name": "ticket-router", "version": "3", "run_id": "r"}))
            Path(run, "gate.json").write_text(json.dumps({"passed": True, "failed": [], "checks": [
                {"name": "accuracy", "value": 0.95, "limit": 0.9, "passed": True, "kind": "floor"}]}))
            Path(run, "evaluation.json").write_text(json.dumps({"accuracy": 0.95, "macro_f1": 0.94,
                                                                "calibration_error": 0.02}))
            Path(run, "model_card.md").write_bytes(b"# Model card: ticket-router v3\n\xff\xfe\n")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main(["promotion-request", "--run-dir", str(run)]), 2)
            self.assertEqual(out.getvalue(), "")
            Path(run, "model_card.md").write_text("# Model card: ticket-router v3\n")
            with redirect_stdout(out):
                self.assertEqual(main(["promotion-request", "--run-dir", str(run)]), 0)
        self.assertIn(f"smlops: cannot read the run in {not_a_dir}:", err.getvalue())
        self.assertIn(f"smlops: cannot read the run in {run}: model_card.md is not UTF-8 text", err.getvalue())
        self.assertIn("# Promote ticket-router v3 to production", out.getvalue())


class LoadTooFewRequestsCliTests(unittest.TestCase):
    def test_fewer_requests_than_the_objectives_need_are_refused_before_any_is_sent(self):
        # --requests 50 against min_requests 200 sent all 50 to the endpoint, spending the client's ticket budget,
        # and only then refused to judge them
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops import load
        sent = {"requests": 50, "latency_ms": {"p95": 1.0}, "error_rate": 0.0, "errors": 0, "status_counts": {"200": 50}}
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(load, "run", return_value=sent) as run:
            key = Path(d, "key")
            key.write_text("smk_x\n")
            self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(key),
                                   "--requests", "50"]), 2)
            run.assert_not_called()
        self.assertIn("smlops: 50 requests are too few to judge; the objectives need 200", err.getvalue())


class DriftEmptyKeyCliTests(unittest.TestCase):
    def test_an_empty_public_key_is_refused_not_read_as_verification_off(self):
        # registry.load reads an empty key as "no key", so drift --public-key "$UNSET" checked the batch with a
        # champion whose signature was never looked at, as verify did before it refused an empty key
        import os
        from contextlib import redirect_stderr
        from unittest import mock

        from secure_mlops import registry
        env = {k: v for k, v in os.environ.items() if k != "SMLOPS_VERIFY_KEY"}
        with redirect_stderr(io.StringIO()) as err, mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(registry, "by_alias", return_value=registry.Version("ticket-router", "1")), \
                mock.patch("mlflow.set_tracking_uri"), \
                mock.patch.object(registry, "load", side_effect=OSError("stop here")) as load:
            for key in ("", "  "):
                with self.subTest(key=key):
                    self.assertEqual(main(["drift", "--reference", "r.csv", "--current", "c.csv",
                                           "--public-key", key]), 2)
            load.assert_not_called()
        self.assertIn("--public-key is empty", err.getvalue())


class DriftUnreadableFileCliTests(unittest.TestCase):
    def test_the_file_that_cannot_be_read_is_named(self):
        # smlops drift reads a reference, a batch and a policy: an empty batch stopped it with "No columns to parse
        # from file" and a Latin-1 policy with "can't decode byte 0xe9", and neither said which of the three it was
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops import registry
        header = "ticket_id,text,channel,tier,label\n"
        with tempfile.TemporaryDirectory() as d:
            good, empty, latin = Path(d, "good.csv"), Path(d, "empty.csv"), Path(d, "latin.csv")
            good.write_text(header)
            empty.write_text("")
            latin.write_bytes((header + "T1,caf\xe9 order,chat,free,billing\n").encode("latin-1"))
            policy = Path(d, "drift.yaml")
            policy.write_bytes("psi_warn: 0.1   # d\xe9cid\xe9\n".encode("latin-1"))
            for reference, current, config, message in (
                    (empty, good, "configs/drift.yaml", f"cannot read {empty} as a tickets CSV"),
                    (good, empty, "configs/drift.yaml", f"cannot read {empty} as a tickets CSV"),
                    (good, latin, "configs/drift.yaml", f"cannot read {latin} as a tickets CSV"),
                    (good, good, policy, f"{policy}: not UTF-8 text (byte 19)")):
                with self.subTest(message=message), redirect_stderr(io.StringIO()) as err, \
                        mock.patch("mlflow.MlflowClient"), mock.patch("mlflow.get_run"), \
                        mock.patch.object(registry, "by_alias", return_value=registry.Version("ticket-router", "1")), \
                        mock.patch.object(registry, "load"):
                    self.assertEqual(main(["drift", "--reference", str(reference), "--current", str(current),
                                           "--policy", str(config)]), 2)
                    self.assertIn(message, err.getvalue())


class DriftWithoutRunCliTests(unittest.TestCase):
    def test_a_champion_without_a_run_id_tag_is_named_not_a_bare_key(self):
        # a version registered by hand has no run_id tag, and smlops drift said only "smlops: 'run_id'"
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        from secure_mlops import registry
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch("mlflow.MlflowClient") as client, mock.patch("mlflow.get_run") as get_run, \
                mock.patch.object(registry, "by_alias", return_value=registry.Version("ticket-router", "7")), \
                mock.patch.object(registry, "load"):
            client.return_value.get_model_version.return_value.tags = {"signature": "unsigned"}
            batch = Path(d, "batch.csv")
            batch.write_text("ticket_id,text,channel,tier,label\n")
            self.assertEqual(main(["drift", "--reference", str(batch), "--current", str(batch)]), 2)
        self.assertIn("ticket-router v7 has no run_id tag", err.getvalue())
        get_run.assert_not_called()


class TrainEmptyKeyCliTests(unittest.TestCase):
    def test_an_empty_signing_or_public_key_is_refused_not_read_as_not_set(self):
        # an empty --signing-key registered an unsigned model and an empty --public-key compared against a champion
        # whose signature was never checked: `--signing-key "$UNSET"` read as "unsigned if neither is set"
        import os
        from contextlib import redirect_stderr
        from unittest import mock

        from secure_mlops import steps
        env = {k: v for k, v in os.environ.items() if k not in ("SMLOPS_SIGNING_KEY", "SMLOPS_VERIFY_KEY")}
        with redirect_stderr(io.StringIO()) as err, mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("mlflow.set_tracking_uri"), \
                mock.patch.object(steps, "train_and_gate", side_effect=steps.StepError("stop here")) as train:
            for flag in ("--signing-key", "--public-key"):
                for key in ("", " "):
                    with self.subTest(flag=flag, key=key):
                        self.assertEqual(main(["train", "--data", "data", flag, key]), 2)
                        self.assertIn(f"smlops: {flag} is empty", err.getvalue())
            train.assert_not_called()


class LoadKeyOnTwoLinesCliTests(unittest.TestCase):
    def test_a_key_file_with_more_than_one_line_is_refused_not_run_as_a_dead_server(self):
        # only the ends were stripped: a key file of two lines put a newline inside the Authorization header, which
        # requests refuses before sending, so every request counted as no answer and the server failed the objectives
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        from unittest import mock

        import requests

        from secure_mlops import load
        with self.assertRaises(requests.exceptions.InvalidHeader):          # what each request would have met
            requests.Request("POST", "http://127.0.0.1:9/x", headers={"Authorization": "Bearer smk_a\nsmk_b"}).prepare()
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(load, "run", side_effect=load.LoadError("stop here")) as run:
            for text in ("smk_a\nsmk_b\n", "smk_a\r\n# the support tool's key\n", "smk_\ta"):
                with self.subTest(text=text):
                    key = Path(d, "key")
                    key.write_text(text)
                    self.assertEqual(main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(key)]), 2)
            run.assert_not_called()
            Path(d, "key").write_text("  smk_a  \n")                          # surrounding whitespace is still fine
            main(["load", "--url", "http://127.0.0.1:9/x", "--api-key-file", str(Path(d, "key"))])
            self.assertEqual(run.call_args.args[1], "smk_a")
        self.assertIn("is not one API key: it holds whitespace or a line break inside", err.getvalue())


class PipelineCompileOutputCliTests(unittest.TestCase):
    def test_an_output_name_kfp_cannot_write_is_refused_with_a_message_not_a_traceback(self):
        # KFP writes .yaml, .yml or .json and raises ValueError for any other name: -o pipeline.txt was a traceback
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            for name in ("pipeline.txt", "pipeline", "pipeline.YAML"):
                with self.subTest(name=name):
                    self.assertEqual(main(["pipeline", "compile", "-o", str(Path(d, name))]), 2)
                    self.assertFalse(Path(d, name).exists())
            self.assertIn(f'smlops: The output path {Path(d, "pipeline.txt")} should end with ".yaml".', err.getvalue())
            self.assertEqual(main(["pipeline", "compile", "-o", str(Path(d, "pipeline.yaml"))]), 0)


class DataValidateNoTicketsCliTests(unittest.TestCase):
    def test_a_csv_with_a_header_and_no_tickets_fails_the_contract_with_a_message(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err:
            export = Path(d, "export.csv")
            export.write_text("ticket_id,text,channel,tier,label\n")
            self.assertEqual(main(["data", "validate", str(export)]), 1)
        self.assertIn("problem(s) in 0 tickets", err.getvalue())
        self.assertIn("label: only 0 'billing' tickets (need 20)", err.getvalue())


class VersionsWithoutPinsCliTests(unittest.TestCase):
    def test_no_versions_env_is_an_error_with_a_message_not_a_traceback(self):
        # the pipeline image installs the package without deploy/: smlops versions there was a FileNotFoundError
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from pathlib import Path
        from unittest import mock

        from secure_mlops import versions
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out, \
                redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(versions, "github_latest", side_effect=AssertionError("no lookup without pins")):
            missing = Path(d, "deploy", "versions.env")
            with mock.patch.object(versions, "VERSIONS", missing):
                self.assertEqual(main(["versions", "--strict"]), 2)
            with mock.patch.object(versions, "VERSIONS", Path(d)):          # not a file
                self.assertEqual(main(["versions"]), 2)
        self.assertIn(f"smlops: cannot read the pins in {missing}: No such file or directory", err.getvalue())
        self.assertIn("run it in a checkout of the repository", err.getvalue())
        self.assertEqual(out.getvalue(), "")


class TrainSettingsNotUtf8CliTests(unittest.TestCase):
    def test_a_config_or_gate_file_that_is_not_utf8_is_named(self):
        import tempfile
        from contextlib import redirect_stderr
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d, "latin1.yaml")
            bad.write_bytes("# r\xe9vis\xe9\n".encode("latin-1"))
            for flag, other, good in (("--config", "--gate", "configs/gate.yaml"), ("--gate", "--config", "configs/train.yaml")):
                with self.subTest(flag=flag), redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(main(["train", "--data", d, flag, str(bad), other, str(root / good),
                                           "--tracking-uri", f"sqlite:///{d}/mlflow.db", "-o", str(Path(d, "out"))]), 2)
                    self.assertIn(f"smlops: {bad}: not UTF-8 text (byte 3)", err.getvalue())
