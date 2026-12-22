import os
import tempfile
import unittest
from pathlib import Path

import yaml

from secure_mlops.helm import HelmError, pinned_version, template

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "charts/ticket-router"
MODEL = "kind-registry:5000/ticket-router@sha256:" + "a" * 64
SERVER = "kind-registry:5000/smlops-server@sha256:" + "b" * 64
IMAGES = {"model.image": MODEL, "server.image": SERVER}


def objects(text: str) -> dict[tuple[str, str], dict]:
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(text) if d}


# SHA-256 of the chart's templates, values and schema, per chart version: what each version number stands for.
CHART_CONTENT = {"0.3.1": "707f38af8f7bd7f70981a1a8c2769bba5f55307d5d21e700efe0e3278f1ab07b",
                 "0.3.2": "caf34c0f6346811778c85c3c05b039f1a72c09df829d7b014e22ffb5a54cb16c",
                 "0.3.3": "d74acb98b3097c56093c13cc2cb31c2143666e6ecece902c81c78597abc5a1f1",
                 "0.3.4": "f8f75b4dfb94c2fb9a67694010274fe59ff0f2e55f8ac7fb8e9f6ea76b297a3c"}


def chart_fingerprint() -> str:
    import hashlib
    files = sorted([*(CHART / "templates").iterdir(), CHART / "values.yaml", CHART / "values.schema.json"])
    digest = hashlib.sha256()
    for path in files:
        digest.update(path.relative_to(CHART).as_posix().encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


class ChartTests(unittest.TestCase):
    def test_every_object_says_what_made_it(self):
        for key, obj in objects(template(CHART, values=IMAGES)).items():
            with self.subTest(object=key):
                self.assertEqual(obj["metadata"]["labels"]["app.kubernetes.io/part-of"], "smlops")
                self.assertRegex(obj["metadata"]["labels"]["helm.sh/chart"], r"^ticket-router-\d+\.\d+\.\d+$")

    def test_no_render_without_both_images_by_digest(self):
        for values, message in (({"server.image": SERVER}, "model.image is required"),
                                ({**IMAGES, "model.image": MODEL.split("@")[0] + ":v4"}, "model/image"),
                                ({**IMAGES, "replicas.min": "3"}, "replicas")):
            with self.subTest(message=message), self.assertRaisesRegex(HelmError, message):
                template(CHART, values=values)

    def test_the_chart_takes_only_image_references_the_name_grammar_allows(self):
        # smlops render-release and verify-image refuse a ".." or "." path segment, a component starting with a
        # separator (what a tool could read as a flag) and a host label starting with "-", but the chart's helper
        # and schema took them, so `helm template` rendered a release smlops would have refused.
        from secure_mlops.images import DIGEST_REF
        digest = "@sha256:" + "c" * 64
        for ref in ("kind-registry:5000/../ticket-router", "kind-registry:5000/./ticket-router",
                    "kind-registry:5000/-ticket-router", "kind-registry:5000/ticket-router.", "-registry:5000/model",
                    "kind-registry:5000/ticket--router_"):
            self.assertIsNone(DIGEST_REF.fullmatch(ref + digest), ref)
            with self.subTest(ref=ref), self.assertRaisesRegex(HelmError, "model"):
                template(CHART, values={**IMAGES, "model.image": ref + digest})
        for ref in ("kind-registry:5000/ticket-router", "kind-registry:5000/team/ticket_router-v2",
                    "registry.example.com/a__b/c.d"):
            self.assertIsNotNone(DIGEST_REF.fullmatch(ref + digest), ref)
            template(CHART, values={**IMAGES, "model.image": ref + digest})

    def test_the_client_label_must_be_a_label_key_kubernetes_accepts(self):
        # clients.namespaceLabel was only checked to be non-empty: a key with a space or an empty name rendered and
        # linted clean, and the release then failed only when Argo CD applied its NetworkPolicy; one with ": " broke
        # the rendered YAML with a parse error naming no value.
        for label in ("smlops io/model-clients", "smlops.io/", "/model-clients", "-model-clients",
                      "a: b", "Smlops.io/model-clients", "x" * 64):
            with self.subTest(label=label), self.assertRaisesRegex(HelmError, "namespaceLabel"):
                template(CHART, values={**IMAGES, "clients.namespaceLabel": label})
        for label in ("smlops.io/model-clients", "model-clients", "kubernetes.io/metadata.name", "x" * 63):
            policy = objects(template(CHART, values={**IMAGES, "clients.namespaceLabel": label}))[
                ("NetworkPolicy", "ticket-router-clients")]
            self.assertEqual(policy["spec"]["ingress"][0]["from"][0]["namespaceSelector"]["matchLabels"],
                             {label: "true"})

    def test_a_disruption_budget_only_where_a_replica_can_be_spared(self):
        # one replica (the defaults, dev, staging): a budget would block every drain instead of protecting anything
        self.assertNotIn(("PodDisruptionBudget", "ticket-router"), objects(template(CHART, values=IMAGES)))
        prod = objects(template(CHART, [ROOT / "deploy/gitops/envs/prod/values.yaml"], IMAGES))
        pdb = prod[("PodDisruptionBudget", "ticket-router")]
        self.assertEqual(pdb["spec"]["minAvailable"], 1)
        self.assertEqual(pdb["spec"]["selector"]["matchLabels"], {"serving.kserve.io/inferenceservice": "ticket-router"})

    def test_a_budget_that_would_block_every_drain_is_refused(self):
        # minAvailable at replicas.min leaves no replica to evict at the usual size: drains and upgrades hang
        with tempfile.TemporaryDirectory() as d:
            for min_available in (2, 3):
                values = Path(d, f"values-{min_available}.yaml")
                values.write_text(f"replicas: {{min: 2, max: 4}}\ndisruptionBudget: {{minAvailable: {min_available}}}\n")
                with self.subTest(min_available=min_available), self.assertRaisesRegex(
                        HelmError, rf"disruptionBudget.minAvailable \({min_available}\) must be below replicas.min \(2\)"):
                    template(CHART, [values], IMAGES)
            spare = Path(d, "spare.yaml")
            spare.write_text("replicas: {min: 3, max: 4}\ndisruptionBudget: {minAvailable: 2}\n")
            pdb = objects(template(CHART, [spare], IMAGES))[("PodDisruptionBudget", "ticket-router")]
            self.assertEqual(pdb["spec"]["minAvailable"], 2)

    def test_the_predictor_scales_on_cpu_between_min_and_max(self):
        pred = objects(template(CHART, values=IMAGES))[("InferenceService", "ticket-router")]["spec"]["predictor"]
        self.assertEqual((pred["scaleMetric"], pred["scaleTarget"]), ("cpu", 70))
        with self.assertRaisesRegex(HelmError, "autoscaling"):
            template(CHART, values={**IMAGES, "autoscaling.targetCpuUtilization": "150"})

    def test_prod_replicas_prefer_different_nodes_without_refusing_to_run(self):
        prod = objects(template(CHART, [ROOT / "deploy/gitops/envs/prod/values.yaml"], IMAGES))
        (spread,) = prod[("InferenceService", "ticket-router")]["spec"]["predictor"]["topologySpreadConstraints"]
        self.assertEqual((spread["topologyKey"], spread["whenUnsatisfiable"], spread["maxSkew"]),
                         ("kubernetes.io/hostname", "ScheduleAnyway", 1))
        dev = objects(template(CHART, [ROOT / "deploy/gitops/envs/dev/values.yaml"], IMAGES))
        self.assertNotIn("topologySpreadConstraints", dev[("InferenceService", "ticket-router")]["spec"]["predictor"])

    def test_the_release_goes_only_where_admission_checks_it(self):
        # The Kyverno policies (signatures, provenance, registry and digest, hardening), the Argo CD projects and the
        # verify key all cover the namespace serving by name. The chart took any namespace, and a release rendered
        # into another one ran with no signature or digest check at admission at all.
        for namespace in ("models", "serving-prod", "default"):
            with self.subTest(namespace=namespace), self.assertRaisesRegex(HelmError, "namespace"):
                template(CHART, values={**IMAGES, "namespace": namespace})
        for obj in objects(template(CHART, values=IMAGES)).values():
            self.assertEqual(obj["metadata"]["namespace"], "serving")

    def test_memory_in_millibytes_is_refused_and_every_kubernetes_unit_accepted(self):
        # cpu and memory shared one pattern, [0-9.]+ with m, Ki, Mi or Gi: memory "512m" (half a byte, the m being
        # valid only for cpu) rendered and linted clean and the server could not start, while "1G", "2Ti" or "1e3"
        # (valid Kubernetes quantities) were refused, and so was nothing like "1.2.3".
        for key, value in (("limits.memory", "768m"), ("requests.memory", "1.2.3Mi"), ("limits.cpu", "500Mi"),
                           ("limits.cpu", "."), ("requests.cpu", "1.5k")):
            with self.subTest(**{key: value}), self.assertRaisesRegex(HelmError, "memory|cpu"):
                template(CHART, values={**IMAGES, f"server.resources.{key}": value})
        for key, value in (("limits.memory", "1G"), ("limits.memory", "1.5Gi"), ("limits.memory", "2Ti"),
                           ("limits.memory", "800M"), ("requests.memory", "500000k"), ("limits.cpu", "1.5"),
                           ("requests.cpu", "250m"), ("limits.memory", "1e9")):
            with self.subTest(**{key: value}):
                rendered = objects(template(CHART, values={**IMAGES, f"server.resources.{key}": value}))
                container = rendered[("ServingRuntime", "smlops-runtime")]["spec"]["containers"][0]
                section, name = key.split(".")
                self.assertEqual(str(container["resources"][section][name]), value)

    def test_another_helm_version_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d, "helm")
            fake.write_text("#!/bin/sh\necho v3.0.0+gdeadbeef\n")
            fake.chmod(0o755)
            old, os.environ["SMLOPS_HELM"] = os.environ.get("SMLOPS_HELM"), str(fake)
            try:
                with self.assertRaisesRegex(HelmError, f"rendered with {pinned_version()}"):
                    template(CHART, values=IMAGES)
            finally:
                os.environ.pop("SMLOPS_HELM") if old is None else os.environ.__setitem__("SMLOPS_HELM", old)

    def test_a_helm_that_cannot_be_run_is_a_helm_error_naming_it(self):
        # SMLOPS_HELM pointing at a missing file or a directory raised FileNotFoundError or PermissionError out of
        # subprocess, which render() does not turn into a ReleaseError, so promote and stale_releases crashed
        from unittest import mock

        from secure_mlops.gitops import ReleaseError, render
        with tempfile.TemporaryDirectory() as d:
            for helm in (str(Path(d, "missing")), d):
                with self.subTest(helm=helm), mock.patch.dict(os.environ, {"SMLOPS_HELM": helm}):
                    with self.assertRaisesRegex(HelmError, f"{helm} could not be run"):
                        template(CHART, values=IMAGES)
                    with self.assertRaisesRegex(ReleaseError, "could not be run"):
                        render(MODEL, SERVER, Path(d, "out"))

    def test_the_readme_documents_every_value_and_app_version_tracks_the_package(self):
        from secure_mlops import __version__
        values = yaml.safe_load((CHART / "values.yaml").read_text())

        def leaves(d, prefix=""):
            for k, v in d.items():
                if isinstance(v, dict) and k != "resources":
                    yield from leaves(v, f"{prefix}{k}.")
                else:
                    yield prefix + k
        readme = (CHART / "README.md").read_text()
        for key in leaves(values):
            with self.subTest(value=key):
                self.assertIn(f"| `{key}` |", readme)
        self.assertEqual(yaml.safe_load((CHART / "Chart.yaml").read_text())["appVersion"], __version__)


    def test_a_template_or_default_change_comes_with_a_new_chart_version(self):
        # Chart.yaml says to bump the version on every template or default change; the disruption budget check
        # changed a template under 0.3.0, so two different charts both called themselves ticket-router-0.3.0 in
        # every object's helm.sh/chart label. Change the chart, bump its version, and record the new fingerprint.
        version = yaml.safe_load((CHART / "Chart.yaml").read_text())["version"]
        self.assertIn(version, CHART_CONTENT, f"no fingerprint recorded for chart {version}")
        self.assertEqual(chart_fingerprint(), CHART_CONTENT[version],
                         f"the chart's templates or defaults changed under version {version}: bump it in Chart.yaml "
                         f"and record {chart_fingerprint()} for the new version in tests/test_chart.py")

if __name__ == "__main__":
    unittest.main()
