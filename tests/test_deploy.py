"""The deployment files: pinned versions, locked-down workloads, and policies that match the threat model."""
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def versions() -> dict[str, str]:
    out = {}
    for line in (ROOT / "deploy/versions.env").read_text().splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


class VersionTests(unittest.TestCase):
    def test_every_component_is_pinned_to_an_exact_release(self):
        v = versions()
        self.assertEqual(set(v), {"KIND_VERSION", "KIND_NODE_IMAGE", "CERT_MANAGER_VERSION", "KSERVE_VERSION",
                                  "KYVERNO_VERSION", "ZOT_VERSION", "COSIGN_VERSION", "PROMETHEUS_VERSION", "ALERTMANAGER_VERSION", "ARGOCD_VERSION",
                                  "ORAS_VERSION", "HELM_VERSION", "UV_VERSION", "UV_SHA256_LINUX_X86_64",
                                  "OSV_SCANNER_VERSION", "OSV_SCANNER_SHA256_LINUX_AMD64",
                                  "HELM_SHA256_LINUX_AMD64", "KYVERNO_CLI_SHA256_LINUX_X86_64", "KYVERNO_SHA256_INSTALL_YAML", "CERT_MANAGER_SHA256_MANIFEST", "KSERVE_SHA256_CRDS", "KSERVE_SHA256_MANIFEST", "PROMETHEUS_SHA256_LINUX_AMD64",
                                  "ALERTMANAGER_SHA256_LINUX_AMD64", "ORAS_SHA256_LINUX_AMD64",
                                  "REGISTRY",
                                  "KIND_CONTEXT"})
        self.assertEqual(v.pop("REGISTRY"), "kind-registry:5000")
        self.assertEqual(v.pop("KIND_CONTEXT"), "kind-smlops")                       # kind-<name in kind.yaml>
        self.assertRegex(v.pop("UV_SHA256_LINUX_X86_64"), r"^[0-9a-f]{64}$")
        for key in [k for k in v if "_SHA256_" in k]:
            self.assertRegex(v.pop(key), r"^[0-9a-f]{64}$", key)
        self.assertRegex(v.pop("UV_VERSION"), r"^\d+\.\d+\.\d+$")                   # uv has no v prefix
        self.assertRegex(v.pop("KIND_NODE_IMAGE"), r"^kindest/node:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")   # by digest
        policy = (ROOT / "deploy/policy/require-digests.yaml").read_text()
        self.assertIn("'^kind-registry:5000/[^@]+@sha256:", policy)                 # policy and scripts agree
        for key, value in v.items():
            with self.subTest(key=key):
                self.assertRegex(value.split(":")[-1], r"^v\d+\.\d+\.\d+$")


def docs(path: str) -> list[dict]:
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


class ServingNamespaceTests(unittest.TestCase):
    def test_restricted_pod_security(self):
        (ns,) = docs("deploy/serving/namespace.yaml")
        self.assertEqual(ns["metadata"]["labels"]["pod-security.kubernetes.io/enforce"], "restricted")


DIGEST = "registry.local/x@sha256:" + "a" * 64
ENVS = ("dev", "staging", "prod")


def chart(env: str) -> dict[tuple[str, str], dict]:
    """The chart rendered for one environment: {(kind, name): object}. The hardening below must hold in every one."""
    from secure_mlops.helm import template
    text = template(ROOT / "charts/ticket-router", [ROOT / f"deploy/gitops/envs/{env}/values.yaml"],
                    {"model.image": DIGEST, "server.image": DIGEST})
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(text) if d}


class ServingRuntimeTests(unittest.TestCase):
    def test_runs_smlops_serve_with_the_keys_mounted_read_only(self):
        for env in ENVS:
            with self.subTest(env=env):
                rt = chart(env)[("ServingRuntime", "smlops-runtime")]
                c = rt["spec"]["containers"][0]
                self.assertEqual(c["image"], DIGEST)
                self.assertEqual(c["args"][:3], ["serve", "--bundle", "/mnt/models"])
                keys_file = c["args"][c["args"].index("--api-keys") + 1]
                api = next(m for m in c["volumeMounts"] if m["name"] == "api-keys")
                self.assertTrue(keys_file.startswith(api["mountPath"]) and api["readOnly"])
                self.assertEqual(next(v for v in rt["spec"]["volumes"] if v["name"] == "api-keys")["secret"]
                                 ["secretName"], "smlops-api-keys")
                key = c["args"][c["args"].index("--public-key") + 1]
                mount = next(m for m in c["volumeMounts"] if m["name"] == "verify-key")
                self.assertTrue(key.startswith(mount["mountPath"]) and mount["readOnly"])

    def test_container_meets_pod_security_restricted_in_every_environment(self):
        for env in ENVS:
            with self.subTest(env=env):
                c = chart(env)[("ServingRuntime", "smlops-runtime")]["spec"]["containers"][0]
                sc = c["securityContext"]
                self.assertEqual((sc["runAsNonRoot"], sc["allowPrivilegeEscalation"], sc["readOnlyRootFilesystem"]),
                                 (True, False, True))
                self.assertEqual((sc["capabilities"]["drop"], sc["seccompProfile"]["type"]),
                                 (["ALL"], "RuntimeDefault"))
                self.assertIn("memory", c["resources"]["limits"])


class InferenceServiceTests(unittest.TestCase):
    def test_model_by_digest_on_the_bundle_runtime_without_a_token(self):
        for env in ENVS:
            with self.subTest(env=env):
                objs = chart(env)
                isvc, rt = objs[("InferenceService", "ticket-router")], objs[("ServingRuntime", "smlops-runtime")]
                sa = objs[("ServiceAccount", "model-server")]
                pred = isvc["spec"]["predictor"]
                self.assertEqual(isvc["metadata"]["annotations"]["serving.kserve.io/deploymentMode"], "Standard")
                self.assertEqual(pred["model"]["storageUri"], f"oci://{DIGEST}")
                self.assertEqual(pred["model"]["runtime"], rt["metadata"]["name"])
                self.assertEqual(pred["model"]["modelFormat"]["name"], rt["spec"]["supportedModelFormats"][0]["name"])
                self.assertEqual(pred["serviceAccountName"], sa["metadata"]["name"])
                self.assertIs(sa["automountServiceAccountToken"], False)


class NetworkPolicyTests(unittest.TestCase):
    def test_default_deny_both_ways_and_one_narrow_ingress(self):
        for env in ENVS:
            with self.subTest(env=env):
                objs = chart(env)
                deny, allow = objs[("NetworkPolicy", "default-deny")], objs[("NetworkPolicy", "ticket-router-clients")]
                self.assertEqual((deny["spec"]["podSelector"], sorted(deny["spec"]["policyTypes"])),
                                 ({}, ["Egress", "Ingress"]))
                self.assertNotIn("ingress", deny["spec"])
                self.assertNotIn("egress", deny["spec"])
                self.assertEqual(allow["spec"]["policyTypes"], ["Ingress"])         # no egress is ever allowed
                (rule,) = allow["spec"]["ingress"]
                self.assertEqual(rule["ports"], [{"protocol": "TCP", "port": 8080}])
                self.assertEqual(rule["from"][0]["namespaceSelector"]["matchLabels"],
                                 {"smlops.io/model-clients": "true"})


class SignaturePolicyTests(unittest.TestCase):
    # Kyverno 1.20 refuses kyverno.io/v1 ClusterPolicies and no longer runs them: this policy must be the CEL type.
    def policy(self):
        (policy,) = docs("deploy/policy/verify-signatures.yaml")
        self.assertEqual((policy["apiVersion"], policy["kind"]), ("policies.kyverno.io/v1", "ImageValidatingPolicy"))
        return policy["spec"]

    def test_every_serving_image_needs_the_pipeline_signature_and_failures_block(self):
        spec = self.policy()
        self.assertEqual((spec["validationActions"], spec["failurePolicy"]), (["Deny"], "Fail"))
        self.assertFalse(spec["evaluation"]["background"]["enabled"])
        self.assertEqual(spec["matchConditions"][0]["expression"], "request.namespace == 'serving'")
        (rule,) = spec["matchConstraints"]["resourceRules"]
        self.assertEqual((rule["resources"], rule["operations"]),
                         (["pods", "pods/ephemeralcontainers"], ["CREATE", "UPDATE"]))   # kubectl debug too
        self.assertEqual(spec["matchImageReferences"], [{"glob": "*"}])
        self.assertEqual(spec["validationConfigurations"], {"required": True, "verifyDigest": True, "mutateDigest": False})
        signed = spec["validations"][0]["expression"]
        self.assertIn("images.all(kind, images[kind].all(image,", signed)    # containers, init and ephemeral ones
        self.assertIn("verifyImageSignatures(image, [attestors.pipeline]) > 0", signed)

    def test_the_key_is_the_configmap_the_installer_creates_and_no_transparency_log_is_used(self):
        spec = self.policy()
        (variable,) = spec["variables"]
        self.assertEqual(variable["expression"], 'resource.get("v1", "configmaps", "kyverno", "smlops-signing-key")')
        (attestor,) = spec["attestors"]
        self.assertEqual(attestor["cosign"]["key"], {"expression": "variables.signingKey.data['cosign.pub']"})
        self.assertEqual(attestor["cosign"]["ctlog"], {"insecureIgnoreTlog": True, "insecureIgnoreSCT": True})
        install = (ROOT / "scripts/install-platform.sh").read_text()
        self.assertIn('kubectl -n kyverno create configmap smlops-signing-key --from-file=cosign.pub="$keys/cosign.pub"',
                      install)
        self.assertIn("imagevalidatingpolicy/verify-model-signatures", install)
        self.assertNotIn("clusterpolicy", install)
        for name in ("publish-model.sh", "drill-admission.sh"):     # signed the way Kyverno reads without a log
            text = (ROOT / "scripts" / name).read_text().replace("\\\n", " ")     # one line per command
            for line in (l for l in text.splitlines() if "cosign sign " in l or "cosign attest " in l):
                self.assertIn("--tlog-upload=false", line)

    def test_every_serving_image_needs_provenance_from_this_publish_step(self):
        from secure_mlops.attest import BUILD_TYPE, PREDICATE_TYPE
        spec = self.policy()
        types = {a["name"]: a["intoto"]["type"] for a in spec["attestations"]}
        self.assertEqual(types["provenance"], PREDICATE_TYPE)
        check = spec["validations"][1]["expression"]
        self.assertIn("verifyAttestationSignatures(image, attestations.provenance, [attestors.pipeline]) > 0", check)
        self.assertIn(f"predicate.buildDefinition.buildType == '{BUILD_TYPE}'", " ".join(check.split()))
        self.assertIn("resolvedDependencies) >= 2", check)                    # source plus data or lock
        self.assertIn("attestation", spec["validations"][1]["message"])          # what the drill looks for

    def test_model_images_need_their_ml_bom_signed_by_the_same_key(self):
        spec = self.policy()
        registry = versions()["REGISTRY"]
        publish = (ROOT / "scripts/publish-model.sh").read_text()
        self.assertIn('"${REGISTRY}/ticket-router:v${version}"', publish)          # where model images are pushed
        types = {a["name"]: a["intoto"]["type"] for a in spec["attestations"]}
        self.assertEqual(types["mlbom"], "https://cyclonedx.org/bom")
        check = " ".join(spec["validations"][2]["expression"].split())
        self.assertIn(f"!image.startsWith('{registry}/ticket-router')", check)
        self.assertIn("verifyAttestationSignatures(image, attestations.mlbom, [attestors.pipeline]) > 0", check)
        self.assertIn("predicate.metadata.component.type == 'machine-learning-model'", check)

    def test_the_installer_applies_only_manifests_it_checked(self):
        install = (ROOT / "scripts/install-platform.sh").read_text().replace("\\\n", " ")
        for line in (l for l in install.splitlines() if "kubectl apply" in l):    # never a URL straight into the cluster
            self.assertNotRegex(line, r"https://|\$base/", line)
        fetched = re.findall(r'fetch "([^"]+)"\s+"\$([A-Z0-9_]+)"', install)
        self.assertIn(("https://github.com/kyverno/kyverno/releases/download/${KYVERNO_VERSION}/install.yaml",
                       "KYVERNO_SHA256_INSTALL_YAML"), fetched)
        self.assertIn(("https://github.com/cert-manager/cert-manager/releases/download/${CERT_MANAGER_VERSION}/"
                       "cert-manager.yaml", "CERT_MANAGER_SHA256_MANIFEST"), fetched)
        self.assertIn(("$base/kserve-crds.yaml", "KSERVE_SHA256_CRDS"), fetched)
        self.assertIn(("$base/kserve.yaml", "KSERVE_SHA256_MANIFEST"), fetched)
        self.assertNotIn("$(fetch", " ".join(l for l in install.splitlines() if "apply" in l))   # set -e sees a mismatch
        self.assertIn("applied only if\ntheir SHA-256 matches", (ROOT / "SECURITY.md").read_text())   # what it promises
        for _, pin in fetched:
            self.assertRegex(versions()[pin], r"^[0-9a-f]{64}$")

    def test_every_download_in_the_workflows_is_checked_before_use(self):
        files = [*(ROOT / ".github/workflows").glob("*.yml"), *(ROOT / ".github/actions").rglob("*.yml")]
        for path in files:
            lines = path.read_text().splitlines()
            for i, line in enumerate(lines):
                if "curl " in line and " -o " in line:
                    target = re.search(r'-o "([^"]+)"', line).group(1)
                    self.assertRegex(lines[i + 1], r'^\s*echo "\$\{[A-Z0-9_]+_SHA256_[A-Z0-9_]+\}  ' + re.escape(target)
                                     + r'" \| sha256sum -c -$', f"{path.name}: {line.strip()}")

    def test_the_cluster_run_installs_kind_and_cosign_at_the_pinned_versions(self):
        # They were typed into cluster.yml as well, so a bump in versions.env left the cluster run on the old ones.
        workflow = yaml.safe_load((ROOT / ".github/workflows/cluster.yml").read_text())
        steps = workflow["jobs"]["serve"]["steps"]
        by_action = {s["uses"].split("@")[0]: s for s in steps if "uses" in s}
        self.assertEqual(by_action["helm/kind-action"]["with"]["version"], "${{ steps.pins.outputs.KIND_VERSION }}")
        self.assertEqual(by_action["sigstore/cosign-installer"]["with"]["cosign-release"],
                         "${{ steps.pins.outputs.COSIGN_VERSION }}")
        (pins,) = [s for s in steps if s.get("id") == "pins"]
        self.assertLess(steps.index(pins), steps.index(by_action["helm/kind-action"]))
        self.assertIn("deploy/versions.env", pins["run"])
        self.assertNotRegex((ROOT / ".github/workflows/cluster.yml").read_text(), r"v0\.33\.0|v3\.1\.4")

    def test_kyverno_is_a_release_that_runs_only_the_cel_policy_types(self):
        # v1.20 is the release that dropped kyverno.io/v1 policies; an older pin would also run a legacy policy
        # someone added back, and the drill would pass on a cluster that production no longer matches.
        major, minor, _ = (int(p) for p in versions()["KYVERNO_VERSION"].lstrip("v").split("."))
        self.assertGreaterEqual((major, minor), (1, 20))

    def test_no_legacy_cluster_policy_is_left(self):
        for path in (ROOT / "deploy").rglob("*.yaml"):
            for doc in yaml.safe_load_all(path.read_text()):
                if isinstance(doc, dict):
                    self.assertNotEqual(doc.get("apiVersion"), "kyverno.io/v1", path)


class DigestPolicyTests(unittest.TestCase):
    def test_containers_and_init_containers_need_the_registry_and_a_digest(self):
        import re
        (policy,) = docs("deploy/policy/require-digests.yaml")
        self.assertEqual((policy["apiVersion"], policy["kind"]), ("policies.kyverno.io/v1", "ValidatingPolicy"))
        spec = policy["spec"]
        self.assertEqual((spec["validationActions"], spec["failurePolicy"]), (["Deny"], "Fail"))
        self.assertEqual(spec["matchConditions"][0]["expression"], "request.namespace == 'serving'")
        (images,) = spec["variables"]
        self.assertIn("object.spec.containers", images["expression"])
        self.assertIn("object.spec.initContainers", images["expression"])
        self.assertIn("object.spec.ephemeralContainers", images["expression"])
        # kubectl debug adds a container through pods/ephemeralcontainers; CEL policies match it only when listed
        self.assertEqual(spec["matchConstraints"]["resourceRules"][0]["resources"], ["pods", "pods/ephemeralcontainers"])
        (check,) = spec["validations"]
        pattern = re.search(r"matches\('([^']+)'\)", check["expression"]).group(1)
        self.assertTrue(re.search(pattern, "kind-registry:5000/ticket-router@sha256:" + "a" * 64))
        for bad in ("kind-registry:5000/ticket-router:latest", "docker.io/library/busybox@sha256:" + "a" * 64,
                    "kind-registry:5000/ticket-router@sha256:short"):
            self.assertFalse(re.search(pattern, bad), bad)


class HardeningPolicyTests(unittest.TestCase):
    def test_pods_only_with_autogen_off(self):
        # Kyverno's autogen rewrites object.spec to object.spec.template.spec for Deployments, and the typed
        # Object.spec{...} constructors become a type CEL does not know: every predictor Deployment was denied.
        (policy,) = docs("deploy/policy/harden-serving-pods.yaml")
        self.assertEqual((policy["apiVersion"], policy["kind"]), ("policies.kyverno.io/v1", "MutatingPolicy"))
        spec = policy["spec"]
        self.assertEqual(spec["autogen"]["podControllers"]["controllers"], [])
        (rule,) = spec["matchConstraints"]["resourceRules"]
        self.assertEqual(rule["resources"], ["pods"])


class KindTests(unittest.TestCase):
    def test_containerd_reads_per_registry_hosts(self):
        (cluster,) = docs("deploy/kind.yaml")
        self.assertEqual((cluster["kind"], cluster["name"]), ("Cluster", "smlops"))
        self.assertIn('config_path = "/etc/containerd/certs.d"', cluster["containerdConfigPatches"][0])
