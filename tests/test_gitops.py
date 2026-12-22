import tempfile
import unittest
from pathlib import Path

import yaml

from secure_mlops import gitops
from secure_mlops.gitops import ORDER, ReleaseError, ci_argocd, promote, released_images, render, stale_releases

MODEL = "kind-registry:5000/ticket-router@sha256:" + "a" * 64
SERVER = "kind-registry:5000/smlops/server@sha256:" + "b" * 64


def docs(path: Path) -> list[dict]:
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


class RenderTests(unittest.TestCase):
    def test_renders_the_serving_manifests_with_both_images_by_digest(self):
        with tempfile.TemporaryDirectory() as d:
            files = render(MODEL, SERVER, d)
            self.assertEqual([f.name for f in files], ["inferenceservice.yaml", "networkpolicy.yaml",
                                                       "poddisruptionbudget.yaml", "serviceaccount.yaml",
                                                       "servingruntime.yaml", "kustomization.yaml"])
            self.assertIn("--env prod", files[0].read_text().splitlines()[0])
            self.assertEqual(yaml.safe_load(Path(d, "target.yaml").read_text())["env"], "prod")   # not a resource
            isvc = docs(Path(d, "inferenceservice.yaml"))[0]
            self.assertEqual(isvc["spec"]["predictor"]["model"]["storageUri"], f"oci://{MODEL}")
            runtime = docs(Path(d, "servingruntime.yaml"))[0]
            self.assertEqual(runtime["spec"]["containers"][0]["image"], SERVER)
            kustomization = docs(Path(d, "kustomization.yaml"))[0]
            self.assertEqual(kustomization["resources"], [f.name for f in files[:-1]])
            self.assertEqual(kustomization["commonAnnotations"]["smlops.io/model-image"], MODEL)
            self.assertEqual(kustomization["commonAnnotations"]["smlops.io/environment"], "prod")
            for f in files:
                self.assertNotIn("${", f.read_text(), f.name)

    def test_rendering_is_deterministic(self):
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            render(MODEL, SERVER, a)
            render(MODEL, SERVER, b)
            for f in Path(a).iterdir():
                self.assertEqual(f.read_text(), Path(b, f.name).read_text())

    def test_tags_and_foreign_registries_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for model, server, message in [
                ("kind-registry:5000/ticket-router:v4", SERVER, "pinned by digest"),
                (MODEL, "docker.io/someone/server@sha256:" + "b" * 64, "cluster registry"),
                (MODEL, SERVER + "\nimage: evil", "pinned by digest"),
                (MODEL + "\n", SERVER, "pinned by digest"),                    # $ alone would allow this
            ]:
                with self.subTest(message=message), self.assertRaisesRegex(ReleaseError, message):
                    render(model, server, d)
            with self.assertRaisesRegex(ReleaseError, "no environment 'qa'; environments are dev, prod, staging"):
                render(MODEL, SERVER, d, env="qa")
            self.assertEqual(list(Path(d).iterdir()), [])                   # nothing written on refusal

    def test_each_environment_gets_its_own_values(self):
        with tempfile.TemporaryDirectory() as d:
            replicas = {}
            for env in ("dev", "prod"):
                render(MODEL, SERVER, Path(d, env), env=env)
                isvc = docs(Path(d, env, "inferenceservice.yaml"))[0]
                replicas[env] = isvc["spec"]["predictor"]["minReplicas"]
            self.assertEqual(replicas, {"dev": 1, "prod": 2})


class PromotionTests(unittest.TestCase):
    def test_the_next_environment_gets_exactly_the_same_digests(self):
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            render(MODEL, SERVER, rendered / "dev", "dev")
            promote("dev", "staging", rendered)
            promote("staging", "prod", rendered)
            self.assertEqual(released_images("prod", rendered), (MODEL, SERVER))
            prod = docs(rendered / "prod/inferenceservice.yaml")[0]
            self.assertEqual(prod["spec"]["predictor"]["minReplicas"], 2)       # prod's own values, same images

    def test_no_skipping_no_going_back_and_nothing_from_an_empty_environment(self):
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            with self.assertRaisesRegex(ReleaseError, "dev has no release yet"):
                promote("dev", "staging", rendered)
            render(MODEL, SERVER, rendered / "dev", "dev")
            for source, target, message in (("dev", "prod", "prod is promoted from staging, not dev"),
                                            ("staging", "dev", "nothing is promoted to dev"),
                                            ("dev", "qa", "not on that path")):
                with self.subTest(source=source, target=target), self.assertRaisesRegex(ReleaseError, message):
                    promote(source, target, rendered)
            self.assertFalse((rendered / "prod").exists())

    def test_committed_releases_are_exactly_what_the_chart_renders(self):
        self.assertEqual(stale_releases(), {}, "re-render with smlops render-release; never edit releases by hand")

    def test_a_hand_edit_or_an_unrendered_values_change_is_caught(self):
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            render(MODEL, SERVER, rendered / "dev", "dev")
            self.assertEqual(stale_releases(rendered), {})
            isvc = rendered / "dev/inferenceservice.yaml"
            isvc.write_text(isvc.read_text().replace("maxReplicas: 1", "maxReplicas: 9"))
            self.assertEqual(stale_releases(rendered), {"dev": ["inferenceservice.yaml"]})

    def test_a_release_directory_without_its_kustomization_is_stale_not_skipped(self):
        # stale_releases looked only at */kustomization.yaml, but the ApplicationSet makes an Application for every
        # */target.yaml: with the kustomization deleted, Argo CD applies the directory's YAML as it is, hand edits
        # included, and the check that every committed release is exactly the chart's render saw nothing
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            render(MODEL, SERVER, rendered / "dev", "dev")
            (rendered / "dev/kustomization.yaml").unlink()
            isvc = rendered / "dev/inferenceservice.yaml"
            isvc.write_text(isvc.read_text().replace("maxReplicas: 1", "maxReplicas: 9"))
            self.assertEqual(stale_releases(rendered), {"dev": ["kustomization.yaml"]})
            (rendered / "prod").mkdir()
            (rendered / "prod/target.yaml").write_text((rendered / "dev/target.yaml").read_text())
            self.assertEqual(stale_releases(rendered), {"dev": ["kustomization.yaml"], "prod": ["kustomization.yaml"]})

    def test_re_rendering_removes_a_kind_the_release_no_longer_has(self):
        # prod at one replica renders no disruption budget. The budget file from the two-replica release must go:
        # left behind, the kustomization no longer lists it (so it reads as released but is not applied) and
        # stale_releases flags the release for ever.
        import shutil
        from unittest import mock

        from secure_mlops import gitops
        with tempfile.TemporaryDirectory() as d:
            rendered, envs = Path(d, "rendered"), Path(d, "envs")
            shutil.copytree(gitops.ENVS, envs)
            Path(rendered, "prod").mkdir(parents=True)
            Path(rendered, "prod", "README.md").write_text("not ours\n")
            with mock.patch.object(gitops, "ENVS", envs):
                render(MODEL, SERVER, rendered / "prod", "prod")
                self.assertTrue((rendered / "prod/poddisruptionbudget.yaml").is_file())
                (envs / "prod/values.yaml").write_text("replicas: {min: 1, max: 4}\n")
                files = render(MODEL, SERVER, rendered / "prod", "prod")
                self.assertEqual(sorted(p.name for p in rendered.joinpath("prod").iterdir()),
                                 sorted([*(f.name for f in files), "target.yaml", "README.md"]))
                self.assertNotIn("poddisruptionbudget.yaml", [f.name for f in files])
                self.assertEqual(stale_releases(rendered), {})

    def test_a_kustomization_that_names_no_images_is_refused_with_a_reason(self):
        # promote and stale_releases read the images from here; a hand edit that empties or breaks it must stop
        # them with a ReleaseError (exit 2 from the CLI), not an AttributeError traceback
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            (rendered / "dev").mkdir()
            for text in ("", "commonAnnotations:\n", "- a list\n", "commonAnnotations: [1]\n", "a: [unclosed\n",
                         "commonAnnotations:\n  smlops.io/model-image: 3\n  smlops.io/server-image: 4\n"):
                (rendered / "dev/kustomization.yaml").write_text(text)
                with self.subTest(text=text), self.assertRaisesRegex(ReleaseError, "does not say which images it runs"):
                    released_images("dev", rendered)
                with self.subTest(text=text), self.assertRaisesRegex(ReleaseError, "does not say which images"):
                    promote("dev", "staging", rendered)

    def test_a_new_release_starts_in_dev_and_later_environments_take_only_what_ran_before(self):
        # render-release --env prod with fresh images wrote a prod release nothing had run in staging, the order
        # promote enforces and docs/environments.md promises
        from secure_mlops.gitops import new_release
        other = MODEL.replace("a" * 64, "c" * 64)
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            for env, message in (("prod", "staging has no release yet"), ("staging", "dev has no release yet")):
                with self.subTest(env=env), self.assertRaisesRegex(ReleaseError, message):
                    new_release(MODEL, SERVER, rendered / env, env, rendered)
            new_release(MODEL, SERVER, rendered / "dev", "dev", rendered)
            promote("dev", "staging", rendered)
            with self.assertRaisesRegex(ReleaseError, "prod runs only images that ran in staging"):
                new_release(other, SERVER, rendered / "prod", "prod", rendered)
            self.assertFalse((rendered / "prod").exists())
            new_release(MODEL, SERVER, rendered / "prod", "prod", rendered)           # staging's images: allowed
            new_release(other, SERVER, rendered / "dev", "dev", rendered)             # dev moves on
            promote("dev", "staging", rendered)
            new_release(MODEL, SERVER, rendered / "prod", "prod", rendered)           # prod re-rendered as it runs
            self.assertEqual(released_images("prod", rendered), (MODEL, SERVER))

    def test_a_release_is_not_written_into_another_environments_directory(self):
        # render-release --env dev -o deploy/gitops/rendered/prod took new images (allowed for dev) and wrote them
        # where prod's release lives, around the order the command now enforces
        from secure_mlops.gitops import new_release
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            with self.assertRaisesRegex(ReleaseError, "is prod's release directory, not dev's"):
                new_release(MODEL, SERVER, rendered / "prod", "dev", rendered)
            with self.assertRaisesRegex(ReleaseError, "is prod's release directory, not dev's"):
                new_release(MODEL, SERVER, rendered / "staging" / ".." / "prod", "dev", rendered)
            self.assertFalse((rendered / "prod").exists())
            with self.assertRaisesRegex(ReleaseError, "is elsewhere's release directory, not dev's"):
                new_release(MODEL, SERVER, rendered / "elsewhere", "dev", rendered)      # would be an Application too
            new_release(MODEL, SERVER, rendered / "dev", "dev", rendered)
            with tempfile.TemporaryDirectory() as scratch:
                new_release(MODEL, SERVER, scratch, "dev", rendered)                     # a scratch copy is fine

    def test_promotion_takes_the_images_the_release_runs_not_only_what_its_annotations_say(self):
        # promote read the images from the kustomization's annotations alone: a hand edit there sent staging an
        # image dev's manifests never ran
        from secure_mlops.gitops import new_release
        other = MODEL.replace("a" * 64, "c" * 64)
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            render(MODEL, SERVER, rendered / "dev", "dev")
            kustomization = rendered / "dev/kustomization.yaml"
            kustomization.write_text(kustomization.read_text().replace(MODEL, other))
            with self.assertRaisesRegex(ReleaseError, r"dev's release is not what the chart renders .*inferenceservice.yaml differs"):
                promote("dev", "staging", rendered)
            with self.assertRaisesRegex(ReleaseError, "dev's release is not what the chart renders"):
                new_release(other, SERVER, rendered / "staging", "staging", rendered)
            self.assertFalse((rendered / "staging").exists())

    def test_a_re_render_keeps_only_images_the_environments_manifests_run(self):
        # new_release trusted prod's own kustomization annotations alone: editing them to name a model image staging
        # never ran let render-release --env prod write a release with it, and the result was not even stale
        from secure_mlops.gitops import new_release
        other = MODEL.replace("a" * 64, "c" * 64)
        with tempfile.TemporaryDirectory() as d:
            rendered = Path(d)
            new_release(MODEL, SERVER, rendered / "dev", "dev", rendered)
            promote("dev", "staging", rendered)
            promote("staging", "prod", rendered)
            kustomization = rendered / "prod/kustomization.yaml"
            kustomization.write_text(kustomization.read_text().replace(MODEL, other))
            with self.assertRaisesRegex(ReleaseError, "prod runs only images that ran in staging"):
                new_release(other, SERVER, rendered / "prod", "prod", rendered)
            self.assertNotIn(other, (rendered / "prod/inferenceservice.yaml").read_text())
            new_release(MODEL, SERVER, rendered / "prod", "prod", rendered)           # what prod runs: allowed

    def test_the_order_covers_every_environment(self):
        envs = sorted(p.name for p in (Path(__file__).resolve().parents[1] / "deploy/gitops/envs").iterdir())
        self.assertEqual(sorted(ORDER), envs)


class ProjectTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def projects(self):
        return {p["metadata"]["name"]: p for p in docs(self.ROOT / "deploy/gitops/argocd/projects.yaml")}

    def test_one_fenced_project_per_environment_with_the_same_fence(self):
        projects = self.projects()
        self.assertEqual(sorted(projects), ["ml-serving-dev", "ml-serving-prod", "ml-serving-staging"])
        fences = {name: {k: v for k, v in p["spec"].items() if k not in ("description", "syncWindows")}
                  for name, p in projects.items()}
        self.assertEqual(fences["ml-serving-dev"], fences["ml-serving-staging"])
        self.assertEqual(fences["ml-serving-dev"], fences["ml-serving-prod"])
        for name, project in projects.items():
            with self.subTest(project=name):
                self.assertEqual(project["spec"]["clusterResourceWhitelist"], [])
                self.assertEqual([d["namespace"] for d in project["spec"]["destinations"]], ["serving"])

    def test_every_kind_a_release_contains_is_allowed_and_nothing_more(self):
        allowed = {(k["group"], k["kind"])
                   for k in self.projects()["ml-serving-prod"]["spec"]["namespaceResourceWhitelist"]}
        with tempfile.TemporaryDirectory() as d:
            files = render(MODEL, SERVER, d)
            rendered = {(doc["apiVersion"].rpartition("/")[0], doc["kind"]) for f in files[:-1] for doc in docs(f)}
        self.assertEqual(rendered, allowed)

    def test_only_prod_has_sync_windows_and_hand_syncs_stay_possible(self):
        projects = self.projects()
        self.assertNotIn("syncWindows", projects["ml-serving-dev"]["spec"])
        self.assertNotIn("syncWindows", projects["ml-serving-staging"]["spec"])
        (window,) = projects["ml-serving-prod"]["spec"]["syncWindows"]
        self.assertEqual((window["kind"], window["schedule"], window["manualSync"]), ("allow", "0 8 * * 1-5", True))
        targets = {e: yaml.safe_load((self.ROOT / f"deploy/gitops/envs/{e}/target.yaml").read_text())["project"]
                   for e in ("dev", "staging", "prod")}
        self.assertEqual(set(targets.values()), set(projects))                 # every target names a real project


class ApplicationSetTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def appset(self):
        (appset,) = docs(self.ROOT / "deploy/gitops/argocd/applicationset.yaml")
        return appset

    def test_one_application_per_rendered_environment_in_its_own_directory_and_project(self):
        spec = self.appset()["spec"]
        (gen,) = spec["generators"]
        self.assertEqual(gen["git"]["files"], [{"path": "deploy/gitops/rendered/*/target.yaml"}])
        template = spec["template"]["spec"]
        self.assertEqual(template["project"], "{{ .project }}")
        self.assertEqual(template["source"]["path"], "deploy/gitops/rendered/{{ .env }}")
        self.assertEqual((template["source"]["targetRevision"], gen["git"]["revision"]), ("main", "main"))
        self.assertEqual(template["syncPolicy"]["automated"], {"prune": True, "selfHeal": True})
        self.assertIn("missingkey=error", spec["goTemplateOptions"])

    def test_the_template_reads_only_fields_every_target_has(self):
        import re
        fields = set(re.findall(r"\{\{ \.(\w+) \}\}", (self.ROOT / "deploy/gitops/argocd/applicationset.yaml")
                                .read_text()))
        for env in ("dev", "staging", "prod"):
            target = yaml.safe_load((self.ROOT / f"deploy/gitops/envs/{env}/target.yaml").read_text())
            self.assertLessEqual(fields, set(target), env)

    def test_cli_default_output_is_the_directory_the_applicationset_reads(self):
        from secure_mlops.cli import _parser
        args = _parser().parse_args(["render-release", "--env", "staging", "--model-image", MODEL,
                                     "--server-image", SERVER])
        self.assertEqual(args.output, None)                    # resolved per environment by the command
        from secure_mlops.gitops import release_dir
        self.assertEqual(release_dir("staging"), self.ROOT / "deploy/gitops/rendered/staging")


class CiArgoCdTests(unittest.TestCase):
    SOURCE = "oci://kind-registry:5000/smlops/release"

    def test_only_the_source_changes_from_what_the_applicationset_and_project_say(self):
        from secure_mlops.gitops import application
        root = Path(__file__).resolve().parents[1]
        committed_project = ProjectTests().projects()["ml-serving-dev"]
        committed_app = application("dev")
        project, app = ci_argocd(self.SOURCE, "run-42")
        self.assertEqual((app["metadata"]["name"], app["spec"]["project"]), ("ticket-router-dev", "ml-serving-dev"))
        self.assertEqual(project["spec"]["sourceRepos"], [self.SOURCE])
        self.assertEqual(app["spec"]["source"], {"repoURL": self.SOURCE, "targetRevision": "run-42", "path": "."})
        for theirs, ours in ((committed_project, project), (committed_app, app)):
            for key in set(theirs["spec"]) - {"sourceRepos", "source"}:
                self.assertEqual(ours["spec"][key], theirs["spec"][key], key)
        self.assertEqual(committed_app["spec"]["source"]["path"], "deploy/gitops/rendered/dev")
        self.assertNotIn("{{", yaml.safe_dump(app))                          # every field filled in
        self.assertTrue((root / "deploy/gitops/argocd/applicationset.yaml").exists())

    def test_only_the_cluster_registry_and_plain_tags(self):
        for source, revision in (("oci://ghcr.io/someone/release", "v1"), ("https://kind-registry:5000/x", "v1"),
                                 (self.SOURCE, "v1; rm -rf /"), (self.SOURCE + "\n", "v1")):
            with self.subTest(source=source, revision=revision), self.assertRaises(ReleaseError):
                ci_argocd(source, revision)

    def test_a_source_outside_the_image_name_grammar_is_refused(self):
        # release images were held to the image name grammar, but the CI source took any of a-z0-9._- per path
        # segment: "..", "." and a leading dash, no repository the registry can serve, reached the Argo CD project
        for path in ("../release", "./release", "smlops/../release", "-release", "smlops/release.", "smlops/re--.lease"):
            with self.subTest(path=path), self.assertRaisesRegex(ReleaseError, "the CI source must be"):
                ci_argocd(f"oci://kind-registry:5000/{path}", "v1")
        self.assertEqual(ci_argocd("oci://kind-registry:5000/smlops/re_lease-1", "v1")[1]["spec"]["source"]["repoURL"],
                         "oci://kind-registry:5000/smlops/re_lease-1")


class ReleasePathDocsTests(unittest.TestCase):
    def test_the_docs_name_the_directory_releases_are_rendered_to(self):
        # releases live in deploy/gitops/rendered/<env>/; deploy/gitops/production/ never existed
        import re
        root = Path(__file__).resolve().parents[1]
        envs = {"dev", "staging", "prod", "<env>", "*", "{{ .env }}"}
        for doc in sorted((root / "docs").glob("*.md")) + [root / "README.md"]:
            for path in re.findall(r"deploy/gitops/[\w./<>{} *-]*?(?=[`)\s,]|$)", doc.read_text(), re.M):
                parts = path.rstrip("/.").split("/")
                with self.subTest(doc=doc.name, path=path):
                    if len(parts) > 2 and parts[2] not in ("argocd", "envs", "rendered"):
                        self.fail(f"{doc.name} names {path}, which is not under argocd/, envs/ or rendered/")
                    if len(parts) > 3 and parts[2] == "rendered":
                        self.assertIn(parts[3], envs | {"README.md"})

class ModelRepositoryTests(unittest.TestCase):
    def test_a_model_image_outside_the_repository_admission_checks_is_refused(self):
        # Kyverno requires the ML-BOM attestation only for kind-registry:5000/ticket-router*; a release naming a model
        # image at another path in the same registry was admitted on its signature alone
        for repository in ("smlops/ticket-router-model", "models/ticket-router", "ticket-router-shadow"):
            model = f"kind-registry:5000/{repository}@sha256:" + "a" * 64
            with self.subTest(repository=repository), tempfile.TemporaryDirectory() as d, \
                    self.assertRaisesRegex(gitops.ReleaseError, "ticket-router repository, where admission checks"):
                gitops.render(model, SERVER, d, "dev")

    def test_the_policy_checks_the_ml_bom_of_that_repository(self):
        policy = (gitops.ROOT / "deploy" / "policy" / "verify-signatures.yaml").read_text()
        self.assertIn(f'imageReferences: ["{gitops.cluster_registry()}/{gitops.MODEL_REPOSITORY}*"]', policy)


class ImageReferenceTests(unittest.TestCase):
    def test_a_reference_with_dot_segments_or_a_leading_dash_is_refused(self):
        digest = "@sha256:" + "b" * 64
        for ref in ("kind-registry:5000/smlops/../server", "kind-registry:5000/./smlops/server",
                    "kind-registry:5000/smlops/server.", "kind-registry:5000/-server", "kind-registry:5000/smlops//server"):
            with self.subTest(ref=ref), self.assertRaisesRegex(ReleaseError, "pinned by digest"):
                gitops.check_image(ref + digest, "the server image")
        gitops.check_image(SERVER, "the server image")              # the ordinary reference still passes


if __name__ == "__main__":
    unittest.main()
