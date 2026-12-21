import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from secure_mlops.provenance import git_info


def sh(cwd, *args):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


class GitInfoTests(unittest.TestCase):
    def test_commit_and_dirty_flag_from_a_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            sh(d, "git", "init", "-q")
            sh(d, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
            Path(d, "f.txt").write_text("1")
            sh(d, "git", "add", "f.txt")
            sh(d, "git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "y")
            clean = git_info(d)
            self.assertRegex(clean["code.git_commit"], r"^[0-9a-f]{40}$")
            self.assertEqual((clean["code.git_dirty"], clean["code.source"]), ("false", "git"))
            Path(d, "f.txt").write_text("2")                  # an uncommitted change to a tracked file
            self.assertEqual(git_info(d)["code.git_dirty"], "true")

    def test_falls_back_to_the_environment_outside_a_checkout(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"GITHUB_SHA": "a" * 40}, clear=False):
                os.environ.pop("SMLOPS_GIT_COMMIT", None)
                info = git_info(d)
            self.assertEqual((info["code.git_commit"], info["code.source"]), ("a" * 40, "environment"))
            with mock.patch.dict(os.environ, {}, clear=True):
                self.assertEqual(git_info(d)["code.git_commit"], "unknown")

    def test_a_failed_status_check_is_unknown_not_clean(self):
        def git(root, *args):
            return "c" * 40 if args[0] == "rev-parse" else None     # git status timed out or failed
        with mock.patch("secure_mlops.provenance._git", side_effect=git):
            info = git_info(".")
        self.assertEqual((info["code.git_commit"], info["code.git_dirty"]), ("c" * 40, "unknown"))


class EnvironmentTests(unittest.TestCase):
    def test_frozen_requirements_and_hash_identify_the_environment(self):
        from secure_mlops.provenance import environment_info, frozen_requirements
        deps = frozen_requirements()
        self.assertIn("scikit-learn==", deps)
        self.assertEqual(deps, frozen_requirements())                  # stable order
        info = environment_info()
        self.assertTrue(info["env.deps_hash"].startswith("sha256:"))
        self.assertEqual(info["env.image"], os.environ.get("SMLOPS_IMAGE", "local"))
        with mock.patch.dict(os.environ, {"SMLOPS_IMAGE": "ghcr.io/x/y@sha256:" + "b" * 64}):
            self.assertTrue(environment_info()["env.image"].endswith("b" * 64))

    def test_an_empty_image_variable_is_unset_as_the_pipeline_reads_it(self):
        # pipeline.py treats an empty SMLOPS_IMAGE (a CI output that came back empty) as unset; provenance recorded
        # the run's image as "" and the model card printed image ``
        from secure_mlops.provenance import environment_info
        for value in ("", "  "):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"SMLOPS_IMAGE": value}):
                self.assertEqual(environment_info()["env.image"], "local")

    def test_a_shadowed_second_copy_of_a_package_is_not_what_gets_recorded(self):
        from secure_mlops.provenance import frozen_requirements

        def dist(name, version):
            return mock.Mock(metadata={"Name": name}, version=version)
        installed = [dist("numpy", "2.3.0"), dist("typing_extensions", "4.16.0"),       # first on sys.path: imported
                     dist("numpy", "1.26.4"), dist("Typing-Extensions", "4.12.0")]     # shadowed copies further on
        with mock.patch("secure_mlops.provenance.metadata.distributions", return_value=installed):
            self.assertEqual(frozen_requirements(), "numpy==2.3.0\ntyping_extensions==4.16.0\n")
