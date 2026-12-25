import json
import os
import tempfile
import unittest
from pathlib import Path

import yaml
from kfp import compiler

from secure_mlops.pipeline import training_pipeline

os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
ROOT = Path(__file__).resolve().parents[1]


def compiled() -> dict:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "p.yaml"
        compiler.Compiler().compile(training_pipeline, str(path))
        return yaml.safe_load(path.read_text())


class PipelineSpecTests(unittest.TestCase):
    def test_four_steps_in_order_with_typed_artifacts(self):
        spec = compiled()
        tasks = spec["root"]["dag"]["tasks"]
        self.assertEqual(set(tasks), {"prepare-data", "train-model", "evaluate-and-gate", "publish-model"})
        self.assertEqual(tasks["train-model"]["dependentTasks"], ["prepare-data"])
        self.assertEqual(sorted(tasks["publish-model"]["dependentTasks"]), ["evaluate-and-gate", "prepare-data", "train-model"])
        outputs = spec["components"]["comp-evaluate-and-gate"]["outputDefinitions"]["artifacts"]
        self.assertEqual(outputs["metrics"]["artifactType"]["schemaTitle"], "system.Metrics")
        self.assertEqual(outputs["report"]["artifactType"]["schemaTitle"], "system.Markdown")

    def test_configs_are_parameters_with_the_committed_defaults(self):
        params = compiled()["root"]["inputDefinitions"]["parameters"]
        from secure_mlops.config import load, parse
        from secure_mlops.gate import load_policy, parse_policy
        self.assertEqual(parse(params["train_config"]["defaultValue"]), load(ROOT / "configs/train.yaml"))
        self.assertEqual(parse_policy(params["gate_policy"]["defaultValue"]), load_policy(ROOT / "configs/gate.yaml"))
        self.assertNotIn("\n", params["train_config"]["defaultValue"])      # multi-line defaults break the YAML
        self.assertEqual(params["n"]["defaultValue"], 3000)

    def test_a_setting_python_writes_with_an_exponent_reaches_the_step_as_the_same_number(self):
        # the parameters are one line of JSON that the steps read as YAML; JSON writes 0.00001 as 1e-05, which PyYAML
        # reads as text unless it has a decimal point, so the train step refused a config that smlops train takes
        from secure_mlops.config import TrainConfig, parse
        from secure_mlops.gate import GatePolicy, parse_policy
        from secure_mlops.pipeline import as_parameter
        self.assertEqual(parse(as_parameter({"c": 0.00001, "min_df": 2})), TrainConfig(c=0.00001))
        self.assertEqual(parse(as_parameter({"c": 1.5e-07})), TrainConfig(c=1.5e-07))
        self.assertEqual(parse(as_parameter({"c": 1e22})), TrainConfig(c=1e22))
        self.assertEqual(parse_policy(as_parameter({"max_drop_overall": 0.00005, "min_slice_size": 30})),
                         GatePolicy(max_drop_overall=0.00005))
        for settings in ({"c": 4.0, "class_weight": "balanced", "seed": 7, "sublinear_tf": True},
                         {"class_weight": None, "c": 0.05}, {"note": "c was 1e-05, now 2e+22", "c": -1e-05}, None, {}):
            with self.subTest(settings=settings):
                line = as_parameter(settings)
                self.assertEqual(yaml.safe_load(line), settings)         # what the step reads
                self.assertEqual(json.loads(line), settings)             # and still JSON
                self.assertNotIn("\n", line)
        self.assertEqual(as_parameter({"c": 4.0, "b": [1, 0.5]}), json.dumps({"c": 4.0, "b": [1, 0.5]}, sort_keys=True))

    def test_run_local_hands_the_steps_settings_they_read_as_the_file_was_written(self):
        import io
        from contextlib import redirect_stderr
        from unittest import mock

        import mlflow

        from secure_mlops import pipeline
        from secure_mlops.cli import main
        from secure_mlops.config import load, parse
        from secure_mlops.gate import load_policy, parse_policy
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()), mock.patch("kfp.local.init"), \
                mock.patch.object(pipeline, "training_pipeline") as run:
            config, gate = Path(d, "train.yaml"), Path(d, "gate.yaml")
            config.write_text("c: 0.00001\n")
            gate.write_text("max_drop_per_label: 0.00002\n")
            try:
                main(["pipeline", "run-local", "--config", str(config), "--gate", str(gate),
                      "--tracking-uri", f"sqlite:///{d}/mlflow.db", "-o", d])
            finally:
                mlflow.set_tracking_uri("")
            sent = run.call_args.kwargs
            self.assertEqual(parse(sent["train_config"]), load(config))
            self.assertEqual(parse_policy(sent["gate_policy"]), load_policy(gate))

    def test_components_run_in_the_project_image(self):
        images = {e["container"]["image"] for e in compiled()["deploymentSpec"]["executors"].values()}
        self.assertEqual(len(images), 1)
        self.assertTrue(images.pop().startswith("ghcr.io/sunilmehta-si/kubernetes-secure-mlops-pipeline"))

    def test_an_empty_or_padded_image_variable_still_names_the_image(self):
        # SMLOPS_IMAGE set to "" (a CI output that came back empty) compiled steps with no image at all
        import subprocess
        import sys
        code = ("import json, yaml, tempfile; from kfp import compiler; from secure_mlops.pipeline import "
                "training_pipeline as p\nwith tempfile.NamedTemporaryFile(suffix='.yaml') as f:\n"
                "    compiler.Compiler().compile(p, f.name)\n"
                "    spec = yaml.safe_load(open(f.name))\n"
                "print(json.dumps([e['container'].get('image') for e in spec['deploymentSpec']['executors'].values()]))")
        for value, image in (("", "ghcr.io/sunilmehta-si/kubernetes-secure-mlops-pipeline:dev"),
                             ("  ghcr.io/x/y:1 \n", "ghcr.io/x/y:1")):
            env = {**os.environ, "SMLOPS_IMAGE": value, "PYTHONPATH": str(ROOT)}
            out = subprocess.run([sys.executable, "-c", code], env=env, cwd=ROOT, capture_output=True, text=True,
                                 check=True).stdout
            self.assertEqual(set(json.loads(out.splitlines()[-1])), {image}, repr(value))

    def test_steps_that_read_or_write_the_registry_are_never_cached(self):
        # Data and training are deterministic, so a rerun with the same parameters hits the cache all the way down:
        # a cached gate would reuse a verdict against a champion that has since changed, and a cached publish would
        # register nothing and hand back the old version.
        tasks = compiled()["root"]["dag"]["tasks"]
        for name in ("evaluate-and-gate", "publish-model"):
            self.assertFalse(tasks[name]["cachingOptions"].get("enableCache", False), name)


class CompiledPipelineTests(unittest.TestCase):
    def test_committed_pipeline_matches_the_code(self):
        import io
        from contextlib import redirect_stderr

        from secure_mlops.cli import main
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()):
            self.assertEqual(main(["pipeline", "compile", "-o", f"{d}/p.yaml"]), 0)
            fresh = Path(d, "p.yaml").read_text()
        self.assertEqual((ROOT / "pipelines/ticket-router-training.yaml").read_text(), fresh,
                         "pipelines/ticket-router-training.yaml is stale: run smlops pipeline compile")
        yaml.safe_load(fresh)                                           # valid YAML, as Kubeflow will parse it

    def test_components_install_nothing_at_run_time(self):
        # kfp's default component command pip-installs kfp before the step runs. The project image already holds
        # the locked kfp, and an environment built from the lock has no pip: the CI run found every step failing.
        self.assertNotIn("pip install", (ROOT / "pipelines/ticket-router-training.yaml").read_text())


class LocalRunTests(unittest.TestCase):
    def test_pipeline_runs_end_to_end_and_gates_the_second_model(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout

        import mlflow

        from secure_mlops import registry
        from secure_mlops.cli import main
        with tempfile.TemporaryDirectory() as d, redirect_stderr(io.StringIO()) as err, redirect_stdout(io.StringIO()):
            uri = f"sqlite:///{d}/mlflow.db"
            # the default 3000 tickets: on 1200 the test split is small enough that calibration error lands just
            # over the gate's 0.10 floor, and the gate (rightly) holds the model back
            common = ["pipeline", "run-local", "--n", "3000", "--tracking-uri", uri, "-o", f"{d}/runs",
                      "--gate", str(ROOT / "configs/gate.yaml")]
            try:
                self.assertEqual(main([*common, "--config", str(ROOT / "configs/train.yaml")]), 0)
                self.assertIn("v1 is the new champion", err.getvalue())
                weak = Path(d, "weak.yaml")
                weak.write_text("c: 0.05\nmin_df: 5\n")
                self.assertEqual(main([*common, "--config", str(weak)]), 1)
                self.assertIn("v2 was registered but not promoted (champion: v1)", err.getvalue())
                mlflow.set_tracking_uri(uri)
                self.assertEqual(registry.by_alias("ticket-router", registry.CHAMPION).version, "1")
                cards = list(Path(d, "runs").rglob("card"))
                self.assertEqual(len(cards), 2)                         # one model card artifact per run
            finally:
                mlflow.set_tracking_uri("")
