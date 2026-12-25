"""The governance and security page must not claim more than the code does."""
import importlib.util
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("governance_diagrams", ROOT / "scripts/governance_diagrams.py")
gov = importlib.util.module_from_spec(spec)
sys.modules["governance_diagrams"] = gov
spec.loader.exec_module(gov)
DOC = (ROOT / "docs/governance-and-security.md").read_text()


class GovernanceTests(unittest.TestCase):
    def test_built_and_partial_items_name_files_that_exist(self):
        items = [(g[0], g[7], g[8]) for g in gov.GATES] + [(t[0], t[5], t[6]) for t in gov.THREATS] + \
                [(r[0], r[3], r[4]) for r in gov.TRAIL]
        for name, status, path in items:
            with self.subTest(item=name):
                self.assertIn(status, gov.STATUS_LABEL)
                if status in ("built", "partial"):
                    self.assertTrue(path and (ROOT / path).exists(), f"{name} is {status} but names no real file")
                else:
                    self.assertEqual(path, "", f"{name} is planned but names a file")

    def test_doc_tables_match_the_diagram_statuses(self):
        for gid, title, *_, status, _f in gov.GATES:
            row = next(line for line in DOC.splitlines() if line.startswith(f"| {gid} {title}"))
            self.assertIn(status, row.lower(), gid)
        for tid, threat, _w, _c, owasp, status, _f in gov.THREATS:
            row = next(line for line in DOC.splitlines() if line.startswith(f"| {tid} | {threat}"))
            self.assertTrue(row.rstrip(" |").lower().endswith(status), tid)
            self.assertIn(f"| {owasp} |", row, tid)

    def test_the_text_gives_each_gate_the_status_its_row_does(self):
        # The NIST mapping said release approval (G4, planned) and drift alerts (G7, partial), and the page said a
        # model would need G4 to G6 "when they exist", while the gates table had G4 partial and G6 and G7 built.
        import re
        status = {g[0]: g[7] for g in gov.GATES}
        text = " ".join(DOC.split())
        for gid, said in re.findall(r"\((G\d), (built|partial|planned)\)", text):
            with self.subTest(gate=gid):
                self.assertEqual(said, status[gid])
        for first, last in re.findall(r"when (G\d) to (G\d) exist", text):
            gates = [g for g in status if first <= g <= last]
            self.assertFalse([g for g in gates if status[g] == "built"], f"{first} to {last} said not to exist yet")

    def test_committed_svgs_match_the_generator_and_are_accessible(self):
        with tempfile.TemporaryDirectory() as d:
            for fresh in gov.write(Path(d)):
                committed = ROOT / "docs/images" / fresh.name
                self.assertEqual(committed.read_text(), fresh.read_text(),
                                 f"{committed.name} is stale: run python scripts/governance_diagrams.py")
                root = ET.fromstring(committed.read_text())
                self.assertEqual(root.get("role"), "img")

    def test_every_command_a_diagram_names_is_one_the_cli_has(self):
        # the evaluation gate's card said it is enforced by "smlops gate, exit 1": there is no such command, the gate
        # is the exit code of smlops train
        import re

        from secure_mlops.cli import _parser
        commands = set(next(a for a in _parser()._actions if a.dest == "command").choices)
        self.assertIn("train", commands)
        for row in [*gov.GATES, *gov.THREATS, *gov.TRAIL]:
            for field in row:
                for named in re.findall(r"\bsmlops ([a-z][a-z-]*)", field):
                    with self.subTest(item=row[0], command=named):
                        self.assertIn(named, commands)

    def test_doc_shows_every_diagram_in_both_themes(self):
        for name in gov.DIAGRAMS:
            self.assertIn(f'srcset="images/{name}-dark.svg"', DOC)
            self.assertIn(f'src="images/{name}-light.svg"', DOC)

    def test_audit_trail_description_gives_each_records_real_status(self):
        # the text screen readers get once said the signed artifact, the deployment and the prediction were planned
        ns = "{http://www.w3.org/2000/svg}"
        desc = ET.fromstring(gov.audit_trail("light")).find(f"{ns}desc").text
        for stage, _ident, _example, status, _f in gov.TRAIL:
            self.assertIn(f"{stage.lower()} ({status})", desc.lower(), stage)
        if all(status != "planned" for *_, status, _f in gov.TRAIL):
            self.assertNotIn("planned", desc)
        footer = "".join(ET.fromstring(gov.audit_trail("light")).itertext())
        self.assertNotIn("will be recorded in Git next", footer)    # releases are Git commits already (section 5)

    def test_threat_model_dashes_only_what_is_planned(self):
        # its subtitle says dashed parts are planned, yet every trust zone was dashed, the laptop and GitHub included,
        # and the cluster and clients zones were marked planned while every node in them is built
        built = gov.BUILT_NODES
        svg = gov.threat_model("light")
        for x, y, w, h, label, planned in gov.ZONES:
            inside = [k for k, (nx, ny, _, _) in gov.NODES.items() if x <= nx and nx + gov.NODE_W <= x + w
                      and y <= ny and ny + gov.NODE_H <= y + h]
            self.assertFalse(planned and set(inside) & built, f"{label} is planned but holds built {inside}")
            rect = next(line for line in svg.splitlines()
                        if line.startswith(f'<rect x="{x}" y="{y - 22}" width="{w}" height="{h + 22}"'))
            self.assertEqual("stroke-dasharray" in rect, planned, label)
