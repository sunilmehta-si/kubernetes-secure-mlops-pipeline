import datetime
import re
import tomllib
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted((ROOT / ".github/workflows").glob("*.yml"))


class WorkflowTests(unittest.TestCase):
    def test_every_step_fails_when_any_command_in_a_pipe_fails(self):
        # GitHub's default shell is `bash -e {0}`: `drill.sh | tee out.txt` succeeds even when drill.sh fails.
        # This hid failing drills on the cluster run until it was caught; `shell: bash` adds -o pipefail.
        self.assertTrue(WORKFLOWS)
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                flow = yaml.safe_load(path.read_text())
                self.assertEqual(flow.get("defaults", {}).get("run", {}).get("shell"), "bash")
                for job in flow["jobs"].values():
                    for step in job.get("steps", []):
                        self.assertIn(step.get("shell", "bash"), {"bash"}, step.get("name", step.get("run")))

    def test_workflows_start_with_read_only_permissions(self):
        for path in WORKFLOWS:
            with self.subTest(workflow=path.name):
                self.assertEqual(yaml.safe_load(path.read_text())["permissions"], {"contents": "read"})

    def test_no_script_interpolates_event_data(self):
        # `${{ github.event.* }}` inside `run:` is pasted into the script before bash parses it: a crafted alert
        # payload or input could run commands. Event data reaches scripts only through env variables.
        for path in WORKFLOWS:
            for name, job in yaml.safe_load(path.read_text())["jobs"].items():
                for step in job.get("steps", []):
                    with self.subTest(workflow=path.name, job=name, step=step.get("name", step.get("run", ""))[:40]):
                        self.assertNotRegex(step.get("run", ""), r"\$\{\{\s*(github\.event|inputs)\.")

    def test_every_drill_script_runs_on_the_cluster_workflow(self):
        # a drill that exists but is not wired in proves nothing; the load drill was added this way
        cluster = (ROOT / ".github/workflows/cluster.yml").read_text()
        drills = sorted((ROOT / "scripts").glob("drill-*.sh"))
        self.assertGreaterEqual(len(drills), 4)
        for script in drills:
            with self.subTest(drill=script.name):
                self.assertIn(f"scripts/{script.name}", cluster)

    def test_ci_scans_the_lock_with_a_checksummed_osv_scanner(self):
        ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        steps = "\n".join(step.get("run", "") for step in ci["jobs"]["dependencies"]["steps"])
        self.assertIn("OSV_SCANNER_SHA256_LINUX_AMD64}  $RUNNER_TEMP/osv-scanner\" | sha256sum -c", steps)
        self.assertIn("scan --lockfile uv.lock", steps)

    def test_every_ignored_advisory_has_a_reason_and_expires_within_30_days(self):
        # osv-scanner reads osv-scanner.toml beside uv.lock. An entry with no date would hide the advisory for good,
        # including after a fixed release ships.
        config = tomllib.loads((ROOT / "osv-scanner.toml").read_text())
        self.assertLessEqual(set(config), {"IgnoredVulns"}, "only single advisories may be ignored, never a package")
        limit = datetime.datetime.now(datetime.timezone.utc).date() + datetime.timedelta(days=30)
        for entry in config.get("IgnoredVulns", []):
            with self.subTest(advisory=entry.get("id")):
                self.assertRegex(entry["id"], r"^(GHSA|CVE|PYSEC)-")
                self.assertGreater(len(entry["reason"]), 40)
                self.assertIs(type(entry["ignoreUntil"]), datetime.date)
                self.assertLessEqual(entry["ignoreUntil"], limit)

    def test_nothing_here_imports_pillow(self):
        # the reason given for ignoring GHSA-rr9w-vmjp-9cg9 in osv-scanner.toml
        sources = [p for d in ("secure_mlops", "scripts", "tests") for p in (ROOT / d).rglob("*.py")]
        self.assertGreater(len(sources), 20)
        for path in sources:
            with self.subTest(file=str(path.relative_to(ROOT))):
                self.assertNotRegex(path.read_text(), r"(?m)^\s*(import|from)\s+PIL\b")

    def test_every_download_checksum_comes_from_versions_env(self):
        # A literal checksum next to a ${VERSION} download goes stale the moment the version is bumped in
        # versions.env, which is how a bump broke two jobs once. The checksum lives beside the version now.
        from secure_mlops.versions import load_pins
        pins = load_pins(ROOT / "deploy/versions.env")
        checks = 0
        for path in WORKFLOWS:
            for line in path.read_text().splitlines():
                if "sha256sum -c" not in line:
                    continue
                checks += 1
                with self.subTest(workflow=path.name, line=line.strip()[:60]):
                    self.assertNotRegex(line, r"[0-9a-f]{64}", "literal checksum in a workflow")
                    var = re.search(r"\$\{([A-Z0-9_]+SHA256[A-Z0-9_]*)\}", line)
                    self.assertIsNotNone(var, "the checksum must come from deploy/versions.env")
                    self.assertIn(var.group(1), pins)
        self.assertGreaterEqual(checks, 6)

    def test_retraining_cannot_deploy_or_promote_on_its_own(self):
        flow = yaml.safe_load((ROOT / ".github/workflows/retrain.yml").read_text())
        self.assertEqual(flow["permissions"], {"contents": "read"})
        self.assertEqual(flow[True]["repository_dispatch"]["types"], ["drift-alert"])     # YAML reads `on` as True
        scripts = "\n".join(s.get("run", "") for job in flow["jobs"].values() for s in job["steps"])
        self.assertIn("smlops retrain-check -", scripts)
        for word in ("kubectl", "cosign sign", "git push", "gh "):
            self.assertNotIn(word, scripts)

    def test_ci_runs_weekly_so_the_versions_report_stays_current(self):
        flow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        self.assertIn("cron", flow[True]["schedule"][0])
        self.assertIn("versions", flow["jobs"])

    def test_the_cluster_runner_is_pinned_not_latest(self):
        flow = yaml.safe_load((ROOT / ".github/workflows/cluster.yml").read_text())
        for name, job in flow["jobs"].items():
            self.assertNotIn("latest", str(job["runs-on"]), name)     # ubuntu-latest moved to 26.04 under us once

    def test_a_package_pip_installs_in_a_workflow_is_the_version_uv_lock_pins(self):
        # A pin outside uv.lock does not move when the lock is bumped: pyyaml stayed at 6.0.3 here after 6.0.4.
        import tomllib
        locked = {p["name"]: p.get("version") for p in tomllib.loads((ROOT / "uv.lock").read_text())["package"]}
        pins = 0
        for path in WORKFLOWS:
            for name, version in re.findall(r"pip install[^\n]*?\b([A-Za-z0-9_.-]+)==([0-9][^\s\"']*)", path.read_text()):
                pins += 1
                with self.subTest(workflow=path.name, package=name):
                    self.assertEqual(version, locked.get(name.lower()), f"{name} is {locked.get(name.lower())} in uv.lock")
        self.assertGreaterEqual(pins, 1)

    def test_a_crashed_retrain_is_a_failure_not_a_blocked_challenger(self):
        # Python exits 1 on a traceback, the same code smlops train uses for a challenger the gate blocked. The
        # retrain step must tell them apart by the gate's own record, or a crash ends as a green run with a warning.
        import os
        import subprocess
        import tempfile
        flow = yaml.safe_load((ROOT / ".github/workflows/retrain.yml").read_text())
        (step,) = [s for s in flow["jobs"]["retrain"]["steps"] if s.get("name") == "Retrain on existing plus recent tickets"]
        fake = """#!/usr/bin/env bash
out=""; while [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done
case "$FAKE" in
  crash) [ -n "$out" ] && [[ "$out" == runs/* ]] && { echo Traceback >&2; exit 1; } ;;
  blocked) [[ "$out" == runs/* ]] && { mkdir -p "$out"; echo '{"passed": false}' > "$out/gate.json"; exit 1; } ;;
  crash-after-a-pass) [[ "$out" == runs/* ]] && { mkdir -p "$out"; echo '{"passed": true}' > "$out/gate.json"
                                                 echo Traceback >&2; exit 1; } ;;
esac
exit 0
"""
        # a crash after the gate wrote a pass (model card, MLflow upload) leaves gate.json too: it is no blocked model
        for mode, expected in (("crash", 1), ("blocked", 0), ("crash-after-a-pass", 1)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as d:
                Path(d, "bin").mkdir()
                Path(d, "bin", "smlops").write_text(fake)
                Path(d, "bin", "smlops").chmod(0o755)
                env = {**os.environ, "PATH": f"{d}/bin:{os.environ['PATH']}", "FAKE": mode, "RUNNER_TEMP": d,
                       "GITHUB_STEP_SUMMARY": f"{d}/summary.md", "GITHUB_RUN_NUMBER": "7", "EVENT": "schedule",
                       "DRIFT": "0.6"}
                run = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]], cwd=d, env=env,
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, expected, run.stdout + run.stderr)


    def test_contributing_asks_for_a_cluster_run_the_workflow_can_make(self):
        # CONTRIBUTING asked for "the cluster workflow on the pull request" to be green, but cluster.yml has never
        # run on pull requests: only on pushes to main and by hand. A contributor waited for a check that never came.
        flow = yaml.safe_load((ROOT / ".github/workflows/cluster.yml").read_text())
        contributing = " ".join((ROOT / "CONTRIBUTING.md").read_text().split())
        if "pull_request" not in flow[True]:
            self.assertFalse("`cluster` workflow on the pull request" in contributing, "cluster.yml has no PR runs")
            self.assertIn("workflow_dispatch", flow[True])
            self.assertIn("gh workflow run cluster --ref", contributing)

    def test_every_command_the_readme_says_ci_drills_is_in_the_drills_job(self):
        # "Every command below runs in CI on every push (the drills job)", the README says; the job never ran
        # smlops api-keys add, rollback or retire, so those three could break with the section still claiming CI.
        readme = (ROOT / "README.md").read_text()
        block = readme.split("the `drills` job", 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]
        promised = re.findall(r"^smlops ([a-z-]+(?: add)?)", block, re.M)
        self.assertGreaterEqual(len(promised), 8)
        flow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
        script = "\n".join(s.get("run", "") for s in flow["jobs"]["drills"]["steps"])
        run = set(re.findall(r"\bsmlops ([a-z-]+(?: add)?)", script))
        for command in promised:
            with self.subTest(command=command):
                self.assertIn(command, run)

if __name__ == "__main__":
    unittest.main()
