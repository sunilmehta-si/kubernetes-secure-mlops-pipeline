import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class ScriptTests(unittest.TestCase):
    def test_scripts_are_valid_bash_strict_and_executable(self):
        scripts = sorted((ROOT / "scripts").glob("*.sh"))
        self.assertTrue(scripts)
        for script in scripts:
            with self.subTest(script=script.name):
                self.assertEqual(subprocess.run(["bash", "-n", str(script)], capture_output=True).returncode, 0)
                self.assertTrue(script.stat().st_mode & 0o111, "not executable")
                self.assertIn("set -euo pipefail", script.read_text())
                self.assertIn(". deploy/versions.env", script.read_text())       # one source of versions

    def test_cluster_scripts_act_only_on_the_kind_cluster(self):
        for script in sorted((ROOT / "scripts").glob("*.sh")):
            if script.name == "cluster-up.sh":                                  # it creates and selects the context
                continue
            code = [line for line in script.read_text().splitlines() if not line.lstrip().startswith("#")]
            calls = [i for i, line in enumerate(code) if "kubectl " in line]
            if not calls:
                continue
            with self.subTest(script=script.name):
                guard = next((i for i, line in enumerate(code) if '= "$KIND_CONTEXT" ]' in line), None)
                self.assertIsNotNone(guard, "no kubectl context guard")
                self.assertEqual(calls[0], guard, "kubectl runs before the context guard")

    def test_every_kubectl_call_after_the_guard_names_the_kind_context(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d, "kubectl")
            fake.write_text("#!/bin/sh\n[ \"$1 $2\" = \"config current-context\" ] && echo kind-smlops && exit 0\n"
                            "echo \"$@\" >> \"$(dirname \"$0\")/calls\"\n")
            fake.chmod(0o755)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            for script in sorted((ROOT / "scripts").glob("*.sh")):
                text = script.read_text()
                if '= "$KIND_CONTEXT" ]' not in text:
                    continue
                with self.subTest(script=script.name):
                    head = text[:text.index("\n", text.index("kubectl() {")) + 1]   # up to the pinned function
                    Path(d, "calls").unlink(missing_ok=True)
                    run = subprocess.run(["bash", "-c", head + "kubectl get pods\n", str(script)], env=env,
                                         capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertEqual(Path(d, "calls").read_text(), "--context kind-smlops get pods\n")

    def test_guard_refuses_any_other_context(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d, "kubectl")
            fake.write_text("#!/bin/sh\n[ \"$1 $2\" = \"config current-context\" ] && echo gke_prod && exit 0\n"
                            "echo \"$@\" >> \"$(dirname \"$0\")/calls\"\n")
            fake.chmod(0o755)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            run = subprocess.run(["bash", str(ROOT / "scripts/install-monitoring.sh")], env=env, capture_output=True,
                                 text=True)
            self.assertEqual(run.returncode, 1)
            self.assertIn("kubectl context is not kind-smlops", run.stderr)
            self.assertFalse(Path(d, "calls").exists(), "a kubectl command ran against the wrong cluster")


def stub(directory: Path, name: str, body: str) -> None:
    """A fake command on PATH: the scripts' tools are never the real ones in a test."""
    path = Path(directory, name)
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def function(script: str, name: str) -> str:
    """The text of one shell function in a script, to run on its own against stubs."""
    text = (ROOT / "scripts" / script).read_text()
    start = text.index(f"\n{name}() {{") + 1
    return text[start:text.index("\n}\n", start) + 3]


class InstallPlatformTests(unittest.TestCase):
    def test_a_second_run_on_an_installed_cluster_takes_back_the_fields_it_changed(self):
        # After applying KServe and Kyverno server-side, the script edits what it applied: the KServe configmap
        # (client-side apply) and the Kyverno admission controller's args (kubectl patch). On a second run, the
        # server-side apply then conflicts with those managers over the same fields and the install failed, after
        # six retries for KServe. Every server-side apply must take its fields back (--force-conflicts).
        text = (ROOT / "scripts/install-platform.sh").read_text()
        applies = [line.strip() for line in text.splitlines()
                   if "apply --server-side" in line and not line.lstrip().startswith("#")]
        self.assertEqual(len(applies), 3, applies)
        with tempfile.TemporaryDirectory() as d:
            stub(d, "kubectl", 'case " $* " in *" --server-side "*) case " $* " in *" --force-conflicts "*) ;; '
                               '*) echo "error: Apply failed with 1 conflict: conflict with kubectl-patch" >&2; '
                               'exit 1 ;; esac ;; esac; exit 0')
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            for line in applies:
                with self.subTest(line=line):
                    run = subprocess.run(["bash", "-c", "set -euo pipefail\nretry() { \"$@\"; }\n"
                                          f"kserve_crds=a kserve=b kyverno=c\n{line}\n"],
                                         env=env, capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)


class InstallMonitoringTests(unittest.TestCase):
    def test_a_rerun_restarts_what_reads_its_config_only_at_start(self):
        # Prometheus and Alertmanager read their config and rules only when they start, and the relay its token
        # hashes. Re-run on a cluster that had them, the script updated the ConfigMaps and Secrets and the pods kept
        # the old rules, routes and hashes: not the rules CI tested (check-monitoring.sh then failed on the rule
        # count), and with a new WORK the relay refused Alertmanager's new token.
        with tempfile.TemporaryDirectory() as d:
            stub(d, "kubectl", '[ "$1 $2" = "config current-context" ] && echo kind-smlops && exit 0\n'
                               'case " $* " in *" -f - "*) cat >/dev/null ;; esac\n'
                               'echo "$@" >> "$(dirname "$0")/calls"')
            stub(d, "smlops", 'echo token-not-real')
            stub(d, "envsubst", 'cat')
            Path(d, "images.env").write_text("SERVER_IMAGE=kind-registry:5000/smlops-server@sha256:" + "1" * 64 + "\n")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            run = subprocess.run(["bash", str(ROOT / "scripts/install-monitoring.sh"), d], env=env,
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL)
            self.assertEqual(run.returncode, 0, run.stderr)
            calls = Path(d, "calls").read_text().splitlines()
        last_config = max(i for i, c in enumerate(calls) if "apply" in c)
        restarts = [i for i, c in enumerate(calls) if "rollout restart" in c]
        self.assertTrue(restarts, "nothing restarted after the config was applied")
        restarted = " ".join(calls[i] for i in restarts)
        for deployment in ("deployment/prometheus", "deployment/alertmanager", "deployment/alert-relay"):
            self.assertIn(deployment, restarted)
        self.assertGreater(min(restarts), last_config)


class PublishTests(unittest.TestCase):
    def test_a_failed_build_or_push_is_not_replaced_by_the_tags_old_digest(self):
        # push() runs inside $(...), where bash drops set -e: a failed build or push went on to ask the registry for
        # the tag, and a tag left by an earlier run answered with the old image's digest, which was then signed.
        old = "sha256:" + "0" * 64
        for broken in ("build", "push"):
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as d:
                stub(d, "docker", f'[ "$1" = {broken} ] && exit 1; exit 0')
                stub(d, "curl", f"printf 'HTTP/1.1 200 OK\\r\\nDocker-Content-Digest: {old}\\r\\n\\r\\n'")
                env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
                script = ("set -euo pipefail\n" + function("publish-model.sh", "push")
                          + 'image="$(push ctx kind-registry:5000/ticket-router:v1)"\necho "signed $image"\n')
                run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0, run.stdout)
                self.assertNotIn("signed", run.stdout)

    def test_push_prints_the_registrys_digest(self):
        digest = "sha256:" + "1" * 64
        with tempfile.TemporaryDirectory() as d:
            stub(d, "docker", "exit 0")
            stub(d, "curl", f"printf 'HTTP/1.1 200 OK\\r\\ndocker-content-digest: {digest}\\r\\n\\r\\n'")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            script = "set -euo pipefail\n" + function("publish-model.sh", "push") + "push ctx kind-registry:5000/x:v1\n"
            run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stdout), (0, f"kind-registry:5000/x@{digest}\n"), run.stderr)

    def test_nothing_is_published_with_provenance_naming_a_commit_it_was_not_built_from(self):
        # The server image is built from the working tree and its signed provenance names HEAD as its source; with
        # uncommitted changes to what the image copies, the attestation said the image came from a commit it did not.
        import re
        text = (ROOT / "scripts/publish-model.sh").read_text()
        guarded = re.search(r"git status --porcelain(?: --ignored)? -- ([^)]*)\)", text).group(1).split()
        dockerfile = (ROOT / "Dockerfile").read_text()
        copied = [w.rstrip("/") for line in dockerfile.splitlines()
                  if line.startswith("COPY ") and "--from=" not in line for w in line.split()[1:-1]]
        self.assertTrue(copied)
        for path in ["Dockerfile", *copied]:
            self.assertIn(path, guarded, f"{path} goes into the image but a change to it is not checked")
        for status, expected in ((" M secure_mlops/serve/app.py", 1), ("?? configs/new.yaml", 1), ("", 3)):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as d:
                stub(d, "git", f'[ "$1" = status ] && {{ printf "%s" "{status}"; exit 0; }}; echo 1234567')
                stub(d, "smlops", 'echo "$@" >> "$(dirname "$0")/calls"; exit 3')    # the first step after the check
                stub(d, "docker", 'echo "$@" >> "$(dirname "$0")/calls"; exit 3')
                env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
                run = subprocess.run(["bash", str(ROOT / "scripts/publish-model.sh"), str(Path(d, "work"))],
                                     env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, expected, run.stderr)
                if expected == 1:
                    self.assertIn("refusing to publish", run.stderr)
                    self.assertFalse(Path(d, "calls").exists(), "something was built or trained anyway")

    def test_files_git_ignores_but_the_image_copies_also_stop_a_publish(self):
        # git status hides ignored files, but the build copies them: a Finder .DS_Store or a stray *.pem under
        # configs/ went into the server image while its provenance named a commit without them. What the build
        # leaves out itself (.dockerignore: __pycache__, egg-info) may stay.
        for ignored, expected in (("!! configs/.DS_Store", 1), ("!! configs/models/key.pem", 1),
                                  ("!! secure_mlops/serve/x.pyc", 1),
                                  ("!! secure_mlops/__pycache__/\n!! secure_mlops/serve/__pycache__/", 3)):
            with self.subTest(ignored=ignored), tempfile.TemporaryDirectory() as d:
                stub(d, "git", '[ "$1" = status ] && { case " $* " in *" --ignored "*) printf "%b" "' + ignored
                     + '";; esac; exit 0; }; echo 1234567')
                stub(d, "smlops", 'echo "$@" >> "$(dirname "$0")/calls"; exit 3')    # the first step after the check
                env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
                run = subprocess.run(["bash", str(ROOT / "scripts/publish-model.sh"), str(Path(d, "work"))],
                                     env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, expected, run.stderr)
                if expected == 1:
                    self.assertIn(ignored.split()[-1], run.stderr)
                    self.assertFalse(Path(d, "calls").exists(), "something was built or trained anyway")


class AlertRoutingScriptTests(unittest.TestCase):
    def run_routing(self, python3: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as d:
            stub(d, "amtool", 'echo "$@" >> "$(dirname "$0")/calls"; exit 0')     # every route as expected
            stub(d, "python3", python3)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            run = subprocess.run(["bash", str(ROOT / "scripts/test-alert-routing.sh"), str(Path(d, "amtool"))],
                                 env=env, capture_output=True, text=True)
            run.calls = Path(d, "calls").read_text() if Path(d, "calls").exists() else ""
            return run

    def test_alerts_that_cannot_be_read_fail_the_routing_test(self):
        # The alert list came from python3 in a process substitution, whose failure bash ignores: with pyyaml
        # missing or alerts.yaml broken, no alert was tested and the script still passed on its two fixed cases.
        run = self.run_routing("echo 'ModuleNotFoundError: yaml' >&2; exit 1")
        self.assertNotEqual(run.returncode, 0, run.stdout)
        self.assertNotIn("alertname=SomethingNew", run.calls)

    def test_no_alerts_at_all_is_a_failure_not_a_pass(self):
        run = self.run_routing("exit 0")
        self.assertNotEqual(run.returncode, 0, run.stdout)
        self.assertIn("no alerts", run.stderr)

    def test_every_alert_is_routed(self):
        import yaml
        run = self.run_routing('exec "%s" "$@"' % sys.executable)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        alerts = [r["alert"] for g in yaml.safe_load((ROOT / "deploy/monitoring/alerts.yaml").read_text())["groups"]
                  for r in g["rules"]]
        for alert in alerts:
            self.assertIn(f"PASS: alertname={alert} ", run.stdout)


class FeedbackDrillTests(unittest.TestCase):
    def test_the_audit_check_accepts_any_count_of_two_or_more_confirmed_tickets(self):
        # The drill matched the confirmed column with [2-9][0-9]*, so 10 to 19 confirmed tickets (a few drills on
        # one cluster) failed it while 9 and 20 passed.
        import re
        text = (ROOT / "scripts/drill-feedback.sh").read_text()
        pattern = re.search(r"grep -Eq '([^']+)' <<<\"\$summary\"", text).group(1)
        for confirmed, expected in (("0", 1), ("1", 1), ("2", 0), ("9", 0), ("10", 0), ("15", 0), ("19", 0),
                                    ("20", 0), ("100", 0), ("01", 1)):
            with self.subTest(confirmed=confirmed):
                row = f"| support-tool | 3 | 4 | {confirmed} | 1.0 |\n"
                run = subprocess.run(["grep", "-Eq", pattern], input=row, capture_output=True, text=True)
                self.assertEqual(run.returncode, expected, row)


class ClusterUpTests(unittest.TestCase):
    def registry_step(self, state: str) -> tuple[subprocess.CompletedProcess, str]:
        """Only the registry lines of cluster-up.sh, with docker stubbed: nothing else of the script runs."""
        text = (ROOT / "scripts/cluster-up.sh").read_text()
        step = text[text.index('reg_name="${REGISTRY%%:*}"'):text.index("if ! kind get clusters")]
        with tempfile.TemporaryDirectory() as d:
            stub(d, "docker", 'echo "$1" >> "$(dirname "$0")/calls"\n'
                              f'[ "$1" = inspect ] && {{ {state}; }}\n'
                              '[ "$1" = run ] && [ -n "$EXISTS" ] && { echo "Conflict. The container name is already in use" >&2; exit 125; }\n'
                              "exit 0")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "EXISTS": "" if "exit 1" in state else "1"}
            run = subprocess.run(["bash", "-c", "set -euo pipefail\nREGISTRY=kind-registry:5000 ZOT_VERSION=v0\n" + step],
                                 env=env, capture_output=True, text=True)
            return run, Path(d, "calls").read_text()

    def test_a_stopped_registry_is_started_again(self):
        # A registry container stopped by hand stays stopped despite --restart=always; `docker run` with its name
        # then failed with a name conflict and the cluster could not come up until the container was removed.
        run, calls = self.registry_step("echo false")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(calls.split(), ["inspect", "start"])

    def test_a_missing_registry_is_created_and_a_running_one_left_alone(self):
        run, calls = self.registry_step("echo 'No such object' >&2; exit 1")
        self.assertEqual((run.returncode, calls.split()), (0, ["inspect", "run"]), run.stderr)
        run, calls = self.registry_step("echo true")
        self.assertEqual((run.returncode, calls.split()), (0, ["inspect"]), run.stderr)


class AdmissionDrillTests(unittest.TestCase):
    def test_the_drill_images_are_named_by_the_registrys_digest(self):
        # publish-model.sh takes digests from the registry because Docker's own (RepoDigests) can name one the
        # registry does not hold; the drill took Docker's. A pod naming an image that is not there is rejected
        # whether or not it is signed, so "an unsigned image rejected" could pass without checking a signature.
        text = (ROOT / "scripts/drill-admission.sh").read_text()
        self.assertFalse("RepoDigests" in text, "a drill image named by Docker's digest")
        held = "sha256:" + "2" * 64
        with tempfile.TemporaryDirectory() as d:
            stub(d, "docker", f"echo kind-registry:5000/drill-unsigned@sha256:{'9' * 64}")
            stub(d, "curl", 'echo "$@" >> "$(dirname "$0")/calls"\n'
                            f"printf 'HTTP/1.1 200 OK\\r\\nDocker-Content-Digest: {held}\\r\\n\\r\\n'")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            script = ("set -euo pipefail\n" + function("drill-admission.sh", "pushed")
                      + 'pushed kind-registry:5000/drill-unsigned:1\n')
            run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stdout), (0, f"kind-registry:5000/drill-unsigned@{held}\n"),
                             run.stderr)
            self.assertIn("http://kind-registry:5000/v2/drill-unsigned/manifests/1", Path(d, "calls").read_text())
            stub(d, "curl", "exit 22")                                    # the registry does not have it: no image
            run = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            self.assertNotEqual(run.returncode, 0)

    def test_an_admitted_image_fails_the_drill_not_only_prints_fail(self):
        # expect_denied ran at the end of a pipe, so in a subshell: failed=1 was lost there. An unsigned image, or one
        # by tag, that the cluster admitted printed FAIL, and the drill still exited 0 with a green cluster run.
        text = (ROOT / "scripts/drill-admission.sh").read_text()
        steps = [line for line in text.splitlines() if "expect_denied \"" in line]
        self.assertEqual(len(steps), 3)
        setup = ("set -euo pipefail\nfailed=0\nunsigned=u@sha256:1\nMODEL_IMAGE=kind-registry:5000/m@sha256:1\n"
                 "SERVER_IMAGE=kind-registry:5000/s@sha256:1\n"
                 + function("drill-admission.sh", "pod") + function("drill-admission.sh", "expect_denied"))
        for step, policy in zip(steps, ("verify-model-signatures", *["require-registry-and-digest"] * 2)):
            for answer, code, verdict, failed in (("pod/x created", 0, "FAIL", 1),
                                                  ("connection refused", 1, "FAIL", 1),
                                                  (f"admission webhook denied the request: {policy}", 1, "PASS", 0)):
                with self.subTest(policy=policy, answer=answer), tempfile.TemporaryDirectory() as d:
                    stub(d, "kubectl", f"cat > '{d}/manifest'; echo '{answer}'; exit {code}")
                    run = subprocess.run(["bash", "-c", f'{setup}{step}\necho "failed=$failed"\n'],
                                         env={**os.environ, "PATH": f"{d}:/usr/bin:/bin"}, capture_output=True, text=True)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    verdict_line, failed_line = run.stdout.splitlines()
                    self.assertTrue(verdict_line.startswith(verdict), verdict_line)
                    self.assertEqual(failed_line, f"failed={failed}")
                    (pod,) = yaml.safe_load_all(Path(d, "manifest").read_text())
                    self.assertEqual(pod["kind"], "Pod")
                    self.assertEqual("volumes" in pod["spec"], "drill-volume" in step)
                    if "drill-volume" in step:
                        self.assertEqual(pod["spec"]["volumes"], [{"name": "v", "image": {"reference": "u@sha256:1"}}])

    def test_a_refusal_by_another_policy_first_is_asked_again(self):
        # Two policies refuse an image by tag. The API server asks both webhooks at once and returns one refusal, and
        # on a cluster run that was the signature policy's: rejected, but the policy drilled had proven nothing yet.
        other, ours = "denied: verify-model-signatures", "denied: require-registry-and-digest"
        script = ("set -euo pipefail\nfailed=0\n" + function("drill-admission.sh", "pod")
                  + function("drill-admission.sh", "expect_denied")
                  + 'expect_denied "an image by tag" require-registry-and-digest p i:v1; echo "failed=$failed"\n')
        for answers, verdict, failed in (((other, other, ours), "PASS", 0), ((other,) * 30, "FAIL", 1),
                                         ((other, "created"), "FAIL: an image by tag was admitted", 1)):
            with self.subTest(answers=answers[:3]), tempfile.TemporaryDirectory() as d:
                Path(d, "answers").write_text("\n".join(answers) + "\n")
                stub(d, "kubectl", f"cat >/dev/null; a=$(head -1 '{d}/answers'); sed 1d '{d}/answers' > '{d}/rest'\n"
                                   f"mv '{d}/rest' '{d}/answers'; echo \"$a\"; [ \"$a\" = created ]")
                run = subprocess.run(["bash", "-c", script], env={**os.environ, "PATH": f"{d}:/usr/bin:/bin"},
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertTrue(run.stdout.startswith(verdict), run.stdout)
                self.assertTrue(run.stdout.endswith(f"failed={failed}\n"), run.stdout)

    def test_verify_image_passes_only_when_it_refuses_for_the_drilled_reason(self):
        # Step 1c counted any failure of smlops verify-image as a pass: smlops missing from PATH (127), cosign
        # missing, or a registry that could not answer all read "refused the unsigned image", proving nothing.
        text = (ROOT / "scripts/drill-admission.sh").read_text()
        step = text[text.index("# 1c."):text.index("# 2. signed image")]
        refusals = {"unsigned": "smlops: NOT VERIFIED: error during command execution: no signatures found",
                    "signed": "smlops: NOT VERIFIED: error during command execution: no matching attestations"}
        cases = [  # (what smlops prints, its exit code, verdict for the unsigned image, for the signed-only one)
            ("", 127, "FAIL", "FAIL"),
            ("smlops: NOT VERIFIED: cosign is needed to verify images; cosign was not found", 1, "FAIL", "FAIL"),
            ("smlops: NOT VERIFIED: GET http://kind-registry:5000/v2/: connection refused", 1, "FAIL", "FAIL"),
            ("smlops: model image verified: signed, provenance for ticket-router v1, ML-BOM attested", 0,
             "FAIL", "FAIL"),
            ("smlops: NOT VERIFIED: kind-registry:5000/x@sha256:" + "1" * 64 + " has no SLSA provenance "
             "attestation signed with this key", 1, "FAIL", "PASS"),
        ]
        for message, code, unsigned, signed in cases + [(refusals["unsigned"], 1, "PASS", "FAIL"),
                                                       (refusals["signed"], 1, "FAIL", "PASS")]:
            with self.subTest(message=message), tempfile.TemporaryDirectory() as d:
                if code != 127:
                    stub(d, "smlops", f"echo '{message}' >&2; exit {code}")
                env = {**os.environ, "PATH": f"{d}:/usr/bin:/bin"}
                run = subprocess.run(["bash", "-c", "set -euo pipefail\nfailed=0\nwork=/w\nunsigned=u@sha256:1\n"
                                      f"signed_only=s@sha256:2\n{step}echo \"failed=$failed\"\n"],
                                     env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                lines = run.stdout.splitlines()
                self.assertTrue(lines[0].startswith(unsigned), lines)
                self.assertTrue(lines[1].startswith(signed), lines)


def kubectl_deletes(args: list[str]) -> set[tuple[str, str]]:
    """What `kubectl delete ARGS` removes, read the way kubectl reads it: TYPE NAME... or TYPE/NAME..., never mixed."""
    words = [a for a in args[args.index("delete") + 1:] if not a.startswith("-")]
    if all("/" in w for w in words):
        return {tuple(w.split("/", 1)) for w in words}
    if any("/" in w for w in words):
        raise ValueError("kubectl refuses TYPE NAME mixed with TYPE/NAME")
    return {(words[0], name) for name in words[1:]}


class LoadDrillTests(unittest.TestCase):
    def test_the_load_key_secret_is_deleted_with_the_pod(self):
        # `kubectl delete pod P secret S` reads "secret" and S as two more pod names: the Secret holding the
        # support tool's API key stayed in the support namespace after every run, the error hidden by || true.
        text = (ROOT / "scripts/drill-load.sh").read_text()
        (line,) = [l for l in text.splitlines() if " delete " in l and not l.lstrip().startswith("#")]
        with tempfile.TemporaryDirectory() as d:
            stub(d, "kubectl", 'for a in "$@"; do echo "$a"; done > "$(dirname "$0")/args"')
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            run = subprocess.run(["bash", "-c", f"set -euo pipefail\npod=load-1\n{line}\n"], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            args = Path(d, "args").read_text().split("\n")[:-1]
        self.assertEqual(kubectl_deletes(args), {("pod", "load-1"), ("secret", "smlops-load-key")})

    def test_the_wait_for_the_load_run_grows_with_the_requests_it_sends(self):
        # The run is paced at 4 requests a second, yet the drill waited a fixed three minutes for it: with
        # LOAD_REQUESTS above about 700 a run that met every objective was reported as not finishing.
        text = (ROOT / "scripts/drill-load.sh").read_text()
        wait = text[text.index('pod="load-'):text.index('kubectl -n support logs "$pod"')]
        for requests, polls_needed in (("300", 20), ("1000", 55), ("2000", 105)):
            with self.subTest(requests=requests), tempfile.TemporaryDirectory() as d:
                # the pod runs for requests/4 seconds; each poll is 5 s apart: Running until then, then Succeeded
                stub(d, "kubectl", 'n=$(cat "$(dirname "$0")/n" 2>/dev/null || echo 0); n=$((n + 1)); '
                                   'echo $n > "$(dirname "$0")/n"\n'
                                   'case "$*" in *exitCode*) echo 0;; *) [ $n -ge ' + str(polls_needed)
                                   + ' ] && echo Succeeded || echo Running;; esac')
                stub(d, "sleep", "exit 0")
                env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
                run = subprocess.run(["bash", "-c", f"set -euo pipefail\nrequests={requests}\nSERVER_IMAGE=s url=u\n{wait}"
                                      'echo "rc=$rc"\n'], env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn("rc=0", run.stdout)

    def test_the_servers_p95_is_judged_unrounded(self):
        # The Prometheus p95 was rounded to 0.1 ms before it was compared, so 250.04 ms passed a 250 ms objective.
        text = (ROOT / "scripts/drill-load.sh").read_text()
        step = text[text.index("# The server's own view"):text.index('exit "$failed"')]
        for seconds, verdict in (("0.25004", "FAIL"), ("0.25", "PASS"), ("0.0048", "PASS"), ("0.2501", "FAIL")):
            with self.subTest(seconds=seconds), tempfile.TemporaryDirectory() as d:
                answer = '{"data": {"result": [{"value": [0, "%s"]}]}}' % seconds      # Prometheus's query reply
                stub(d, "kubectl", f"echo '{answer}'")
                stub(d, "sleep", "exit 0")
                env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
                run = subprocess.run(["bash", "-c", f"set -euo pipefail\nfailed=0\n{step}echo \"failed=$failed\"\n"],
                                     cwd=ROOT, env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn(f"{verdict}: the server's own p95", run.stdout)


class DeployWaitTests(unittest.TestCase):
    FAKE_KUBECTL = """
import json, re, sys
from pathlib import Path
states = Path(sys.argv[0]).with_name("states")
lines = states.read_text().splitlines()
states.write_text("\\n".join(lines[1:]) + "\\n")
with Path(sys.argv[0]).with_name("calls").open("a") as calls:
    calls.write("x\\n")
status = json.loads(lines[0])                          # the Application's status, as Argo CD reports it
path = next(a for a in sys.argv if a.startswith("jsonpath=")).split("=", 1)[1]
def field(match):
    value = status
    for key in match.group(1).split(".")[2:]:          # .status.<...>
        value = value.get(key, {}) if isinstance(value, dict) else {}
    return value if isinstance(value, str) else ""
print(re.sub(r"\\{(\\.status[^}]*)\\}", field, path), end="")
"""

    def test_the_sync_wait_ends_only_when_this_release_is_synced(self):
        # On a cluster that already ran a release, the Application still reads Synced/Succeeded for the previous
        # one until Argo CD compares the new revision: the wait ended at once and the smoke test then called the
        # old model as if the new release served.
        import json
        text = (ROOT / "scripts/deploy-model.sh").read_text()
        loop = text[text.index("for i in $(seq 1 60); do"):text.index('echo "Argo CD synced release')]

        def status(release, sync, phase):
            return json.dumps({"sync": {"status": sync, "revision": "sha256:" + release[-1] * 64,
                                        "comparedTo": {"source": {"targetRevision": release}}},
                               "operationState": {"phase": phase}})
        with tempfile.TemporaryDirectory() as d:
            Path(d, "states").write_text("\n".join([status("release-old", "Synced", "Succeeded"),
                                                    status("release-new", "OutOfSync", "Running"),
                                                    status("release-new", "Synced", "Succeeded")]) + "\n")
            Path(d, "kubectl").write_text(f"#!{sys.executable}\n" + self.FAKE_KUBECTL)
            Path(d, "kubectl").chmod(0o755)
            stub(d, "sleep", "exit 0")
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}"}
            run = subprocess.run(["bash", "-c", f"set -euo pipefail\ntag=release-new\n{loop}echo waited\n"], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(len(Path(d, "calls").read_text().split()), 3, "the wait stopped on another release")
            # the old release's failed sync is not this one's; this one's is
            Path(d, "states").write_text("\n".join([status("release-old", "OutOfSync", "Failed"),
                                                    status("release-new", "OutOfSync", "Failed"), "{}"]) + "\n")
            run = subprocess.run(["bash", "-c", f"set -euo pipefail\ntag=release-new\n{loop}echo waited\n"], env=env,
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 1, run.stdout)
            self.assertIn("Argo CD could not sync the release", run.stderr)
            self.assertEqual(len(Path(d, "calls").read_text().split()), 6)
