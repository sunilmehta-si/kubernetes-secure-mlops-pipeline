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
    def test_every_serving_image_needs_the_pipeline_signature_and_failures_block(self):
        (policy,) = docs("deploy/policy/verify-signatures.yaml")
        self.assertEqual((policy["spec"]["failurePolicy"], policy["spec"]["background"]), ("Fail", False))
        (rule,) = policy["spec"]["rules"]
        self.assertEqual(rule["match"]["any"][0]["resources"]["namespaces"], ["serving"])
        check, _ = rule["verifyImages"]
        self.assertEqual((check["imageReferences"], check["failureAction"], check["required"], check["verifyDigest"]),
                         (["*"], "Enforce", True, True))
        key = check["attestors"][0]["entries"][0]["keys"]
        self.assertEqual(key["secret"], {"name": "smlops-signing-key", "namespace": "kyverno"})

    def test_every_serving_image_needs_provenance_from_this_publish_step(self):
        from secure_mlops.attest import BUILD_TYPE, COMMIT, PREDICATE_TYPE
        (policy,) = docs("deploy/policy/verify-signatures.yaml")
        check, _ = policy["spec"]["rules"][0]["verifyImages"]
        (attestation,) = check["attestations"]
        self.assertEqual(attestation["type"], PREDICATE_TYPE)
        self.assertEqual(attestation["attestors"], check["attestors"])                # the same key signs both
        (condition, sources, commit) = attestation["conditions"][0]["all"]
        self.assertEqual((condition["key"], condition["operator"], condition["value"]),
                         ("{{ buildDefinition.buildType }}", "Equals", BUILD_TYPE))
        self.assertEqual(sources["operator"], "GreaterThanOrEquals")                   # source plus data or lock
        # two dependencies that are both datasets were enough, though smlops verify-image wants the source commit
        self.assertEqual((commit["operator"], commit["value"]), ("GreaterThanOrEquals", 1))
        self.assertIn(f"regex_match('{COMMIT.pattern}', digest.gitCommit)", commit["key"])

    def test_model_images_need_their_ml_bom_signed_by_the_same_key(self):
        (policy,) = docs("deploy/policy/verify-signatures.yaml")
        everything, models = policy["spec"]["rules"][0]["verifyImages"]
        registry = versions()["REGISTRY"]
        publish = (ROOT / "scripts/publish-model.sh").read_text()
        self.assertIn('"${REGISTRY}/ticket-router:v${version}"', publish)          # where model images are pushed
        self.assertEqual(models["imageReferences"], [f"{registry}/ticket-router*"])
        # admission tells a model image by that name alone; the page promised the ML-BOM of every model image
        page = " ".join((ROOT / "docs/serving.md").read_text().split())
        self.assertIn(f"model images, those named `{models['imageReferences'][0]}`, also with their ML-BOM", page)
        self.assertIn("A model image pushed under another name is admitted without its ML-BOM", page)
        (bom,) = models["attestations"]
        self.assertEqual(bom["type"], "https://cyclonedx.org/bom")
        self.assertEqual(bom["attestors"], everything["attestors"])
        (condition,) = bom["conditions"][0]["all"]
        self.assertEqual((condition["key"], condition["value"]), ("{{ metadata.component.type }}",
                                                                  "machine-learning-model"))


class InstallerTests(unittest.TestCase):
    def test_kyverno_stays_below_1_20_while_a_legacy_policy_is_needed(self):
        # Kyverno 1.20 refuses kyverno.io/v1 policies and does not run them; its ImageValidatingPolicy cannot check
        # attestations signed without a transparency log (see verify-signatures.yaml). Bumping Kyverno past 1.19
        # before that changes would leave serving with no signature check at all.
        legacy = [p for p in (ROOT / "deploy/policy").glob("*.yaml")
                  if any(isinstance(d, dict) and d.get("apiVersion") == "kyverno.io/v1"
                         for d in yaml.safe_load_all(p.read_text()))]
        self.assertEqual([p.name for p in legacy], ["verify-signatures.yaml"])
        major, minor, _ = (int(n) for n in versions()["KYVERNO_VERSION"].lstrip("v").split("."))
        self.assertLess((major, minor), (1, 20))
        self.assertIn("insecureIgnoreTlog", (ROOT / "deploy/policy/verify-signatures.yaml").read_text())
        install = (ROOT / "scripts/install-platform.sh").read_text()
        self.assertIn("kubectl wait --for=condition=Ready clusterpolicy --all", install)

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
        check, _ = spec["validations"]
        pattern = re.search(r"matches\('([^']+)'\)", check["expression"]).group(1)
        self.assertTrue(re.search(pattern, "kind-registry:5000/ticket-router@sha256:" + "a" * 64))
        for bad in ("kind-registry:5000/ticket-router:latest", "docker.io/library/busybox@sha256:" + "a" * 64,
                    "kind-registry:5000/ticket-router@sha256:short"):
            self.assertFalse(re.search(pattern, bad), bad)

    def test_an_image_mounted_as_a_volume_is_refused(self):
        # Kubernetes 1.37 mounts an image as a volume, and neither policy read spec.volumes: any image, unsigned and
        # by tag, could put its files into a serving pod. `kyverno test` runs the rule on the pod in tests/pods.yaml.
        (policy,) = docs("deploy/policy/require-digests.yaml")
        _, check = policy["spec"]["validations"]
        self.assertEqual(check["expression"], "!has(object.spec.volumes) || object.spec.volumes.all(v, !has(v.image))")
        pods = {p["metadata"]["name"]: p for p in docs("deploy/policy/tests/pods.yaml")}
        volumes = pods["image-volume"]["spec"]["volumes"]
        self.assertTrue(any("image" in v for v in volumes))
        self.assertTrue(any("image" not in v for v in pods["pinned-from-local-registry"]["spec"]["volumes"]))
        (results,) = docs("deploy/policy/tests/kyverno-test.yaml")
        wanted = {name.split("/")[1]: r["result"] for r in results["results"] for name in r["resources"]
                  if r["policy"] == "require-registry-and-digest"}
        self.assertEqual((wanted["image-volume"], wanted["pinned-from-local-registry"]), ("fail", "pass"))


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
