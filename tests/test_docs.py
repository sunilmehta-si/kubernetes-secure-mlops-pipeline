"""The architecture diagrams must describe the code as it is: same pipeline steps, same gate limits."""
import re
import unittest
from pathlib import Path

from secure_mlops.gate import load_policy
from tests.test_pipeline import compiled

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs/architecture.md").read_text()
DOC_GOV = (ROOT / "docs/governance-and-security.md").read_text()


class ArchitectureDocTests(unittest.TestCase):
    def test_every_pipeline_step_is_drawn(self):
        for task in compiled()["root"]["dag"]["tasks"]:
            self.assertIn(f'subgraph s', DOC)
            self.assertRegex(DOC, rf'subgraph s\d\["{task}"\]', task)

    def test_gate_limits_match_the_committed_policy(self):
        p = load_policy(ROOT / "configs/gate.yaml")
        for text in (f"accuracy ≥ {p.min_accuracy:.2f}", f"macro F1 ≥ {p.min_macro_f1:.2f}",
                     f"recall ≥ {p.min_recall_per_label:.2f}", f"calibration error ≤ {p.max_calibration_error:.2f}",
                     f"p95 latency ≤ {p.max_latency_p95_ms:g} ms", f"drop ≤ {p.max_drop_overall:.2f}",
                     f"recall<br/>drop ≤ {p.max_drop_per_label:.2f}", f"≥ {p.min_slice_size} tickets"):
            self.assertIn(text, DOC)

    def test_diagrams_are_closed_mermaid_blocks(self):
        for doc in (DOC, (ROOT / "README.md").read_text()):
            self.assertEqual(doc.count("```mermaid"), len(re.findall(r"```mermaid\n.*?\n```", doc, re.S)))


class SecurityPolicyTests(unittest.TestCase):
    def test_policy_asks_for_private_reports_and_links_the_threat_model(self):
        text = (ROOT / "SECURITY.md").read_text()
        self.assertIn("Report a vulnerability", text)
        self.assertIn("not in a public issue", text)
        self.assertIn("docs/governance-and-security.md#4-threat-model", text)
        self.assertIn("## 4. Threat model", DOC_GOV)

    def test_the_policy_says_which_upstream_images_are_pulled_by_tag(self):
        # SECURITY.md said nothing from upstream reaches the cluster unchecked, but only the release manifests are
        # checked by SHA-256: the images they name, and the zot registry image cluster-up.sh runs, are pulled by tag.
        text = " ".join((ROOT / "SECURITY.md").read_text().split())
        cluster_up = (ROOT / "scripts/cluster-up.sh").read_text()
        zot = re.search(r"ghcr\.io/project-zot/zot:\S+", cluster_up)
        self.assertIsNotNone(zot)
        if "@sha256:" not in zot[0]:
            self.assertNotIn("Nothing from upstream reaches the cluster unchecked", text)
            self.assertRegex(text, r"zot registry image .{0,80}pulled by tag")


class DrillOutputDocTests(unittest.TestCase):
    def test_the_documented_runs_show_every_check_the_cluster_scripts_make(self):
        import re
        documented = (ROOT / "docs/serving.md").read_text() + (ROOT / "docs/monitoring.md").read_text()
        for script in ("drill-admission.sh", "check-monitoring.sh", "drill-gitops.sh"):
            text = (ROOT / "scripts" / script).read_text()
            for line in re.findall(r'echo "(PASS: [^"$]+)', text):
                with self.subTest(script=script, check=line[:50]):
                    self.assertIn(line.split(" ${")[0].split(" $(")[0].rstrip(" .,"), documented)

    def test_the_local_cluster_steps_name_every_tool_their_scripts_run(self):
        # install-monitoring.sh runs envsubst (gettext), which macOS does not ship, but the local-cluster steps
        # listed only Docker, kind, kubectl, jq, cosign, oras and Helm: the install stopped halfway on a Mac.
        doc = (ROOT / "docs/serving.md").read_text()
        local = doc.split("## On a local cluster", 1)[1]
        needs = local.split("Needs ", 1)[1].split(". ", 1)[0].lower()
        steps = re.findall(r"^scripts/(\S+\.sh)", local.split("```bash", 1)[1].split("```", 1)[0], re.M)
        self.assertIn("drill-gitops.sh", steps)
        for tool in ("docker", "kind", "kubectl", "jq", "cosign", "oras", "envsubst"):
            used = [s for s in steps if re.search(rf"(^|[\s|(]){tool} ", (ROOT / "scripts" / s).read_text(), re.M)]
            with self.subTest(tool=tool):
                self.assertTrue(used, f"no local step runs {tool}")
                self.assertIn(tool, needs, f"{', '.join(used)} run {tool}")

    def test_the_documented_admission_drill_counts_its_rejections(self):
        import re
        drill = (ROOT / "scripts/drill-admission.sh").read_text()
        doc = (ROOT / "docs/serving.md").read_text()
        rejections = (drill.count("\nexpect_denied ")                            # one generic PASS line, used per call
                      + len(re.findall(r'echo "PASS: (?!\$1)[^"]*(?:rejected|refused \(401\)|could not reach)', drill)))
        words = {4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}
        self.assertIn(f"The drill must see {words[rejections]}\nrejections", doc)
        block = doc.split("The latest run, all ", 1)[1].split("```text", 1)[1].split("```", 1)[0]
        count = {"twenty-five": 25, "twenty-six": 26, "twenty-seven": 27}[doc.split("The latest run, all ", 1)[1].split()[0]]
        self.assertEqual(block.count("PASS: "), count)

    def test_the_readme_run_is_an_excerpt_of_the_documented_run(self):
        # The README shows part of the latest cluster run and says how many checks it had; both come from the full
        # run in docs/serving.md, so a new check or a new run updates them together.
        doc = (ROOT / "docs/serving.md").read_text()
        readme = (ROOT / "README.md").read_text()
        full = doc.split("The latest run, all ", 1)[1].split("```text\n", 1)[1].split("```", 1)[0].splitlines()
        excerpt = readme.split("The latest run:", 1)[1].split("```text\n", 1)[1].split("```", 1)[0].splitlines()
        self.assertEqual(excerpt[:2], full[:2])                               # the same run and release
        self.assertEqual([line for line in full if line in excerpt], excerpt)  # its lines, in its order
        words = doc.split("The latest run, all ", 1)[1].split()[0]
        self.assertIn(f"({words.capitalize()} checks in all;", readme)

    def test_the_ci_diagram_counts_the_checks_of_the_documented_run(self):
        # The CI diagram said 24 cluster checks after the run grew to twenty-five.
        doc = (ROOT / "docs/serving.md").read_text()
        words = doc.split("The latest run, all ", 1)[1].split()[0]
        count = {"twenty-four": 24, "twenty-five": 25, "twenty-six": 26, "twenty-seven": 27}[words]
        drawn = re.search(r"through Argo CD; (\d+) admission, network", DOC)
        self.assertIsNotNone(drawn)
        self.assertEqual(int(drawn.group(1)), count)


class GapsDocTests(unittest.TestCase):
    def test_the_gaps_do_not_list_as_next_what_is_already_built(self):
        # Section 7 still named the Alertmanager relay, a retirement step and Argo CD on the CI cluster as next,
        # long after the governance table above it called all three built.
        gaps = DOC_GOV.split("## 7. Gaps", 1)[1].split("Sources for", 1)[0]
        built = {"Alertmanager relay": (ROOT / "secure_mlops/relay.py").exists(),
                 "retirement step": "def retire(" in (ROOT / "secure_mlops/registry.py").read_text(),
                 "Argo CD on the CI cluster": (ROOT / "scripts/install-argocd.sh").exists()}
        upcoming = " ".join(re.findall(r"\bnext ([^.]*)\.", " ".join(gaps.split())))
        for thing, exists in built.items():
            with self.subTest(thing=thing):
                self.assertTrue(exists)
                self.assertNotIn(thing, upcoming)


class AlertAndChartCountDocTests(unittest.TestCase):
    WORDS = {"twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16}

    def test_the_documented_alert_count_and_chart_version_are_the_committed_ones(self):
        # The README and serving guide still said 13 alert rules and chart 0.3.0 after alerts and chart changes.
        alerts = (ROOT / "deploy/monitoring/alerts.yaml").read_text().count("- alert:")
        chart = re.search(r"^version: (\S+)", (ROOT / "charts/ticket-router/Chart.yaml").read_text(), re.M)[1]
        for name in ("README.md", "docs/serving.md", "docs/monitoring.md"):
            text = " ".join((ROOT / name).read_text().split())
            with self.subTest(doc=name):
                for n in re.findall(r"all (\d+) alert rules loaded", text):
                    self.assertEqual(int(n), alerts)
                numbers = "|".join(self.WORDS)
                for word in re.findall(rf"\b({numbers}) alert(?: rules are unit-tested|s in)", text, re.I):
                    self.assertEqual(self.WORDS[word.lower()], alerts, word)
                for version in re.findall(r"chart ticket-router-(\d+\.\d+\.\d+)", text):
                    self.assertEqual(version, chart)
