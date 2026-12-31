import re
import unittest
from pathlib import Path

import yaml

from secure_mlops.drift import load_policy

ROOT = Path(__file__).resolve().parents[1]
ALERTS = yaml.safe_load((ROOT / "deploy/monitoring/alerts.yaml").read_text())
RULES = {r["alert"]: r for g in ALERTS["groups"] for r in g["rules"]}


def threshold(alert: str) -> float:
    return float(re.search(r">\s*([0-9.]+)\s*$", RULES[alert]["expr"].strip()).group(1))


class AlertRuleTests(unittest.TestCase):
    def test_live_drift_alerts_use_the_drift_policy(self):
        policy = load_policy(ROOT / "configs/drift.yaml")
        self.assertEqual(threshold("TicketRouterTeamMixShifting"), policy.psi_warn)
        self.assertEqual(threshold("TicketRouterTeamMixDrifted"), policy.psi_alert)
        self.assertEqual(threshold("TicketRouterNewVocabularyRising"), policy.live_new_word_ratio_warn)
        self.assertEqual(threshold("TicketRouterNewVocabulary"), policy.live_new_word_ratio_alert)
        self.assertEqual(threshold("TicketRouterAccuracyDropped"), policy.max_accuracy_drop)   # same as batch

    def test_the_latency_alert_is_the_serving_objective(self):
        from secure_mlops.load import load_objectives
        slo = load_objectives(ROOT / "configs/serving.yaml")
        self.assertEqual(threshold("TicketRouterSlow"), slo.p95_ms / 1000)

    def test_only_critical_drift_starts_retraining(self):
        retrain = sorted(name for name, r in RULES.items() if r["labels"].get("action") == "retrain")
        self.assertEqual(retrain, ["TicketRouterAccuracyDropped", "TicketRouterNewVocabulary",
                                   "TicketRouterTeamMixDrifted"])
        self.assertTrue(all(RULES[name]["labels"]["severity"] == "critical" for name in retrain))

    def test_no_feedback_waits_for_a_day_of_history_before_saying_a_day_passed(self):
        # increase() over [1d] reads whatever samples exist: an hour after a first deployment, or after Prometheus
        # restarted (its storage is an emptyDir), "no agent feedback counted for a day" fired on an hour of data.
        expr = " ".join(RULES["TicketRouterNoFeedback"]["expr"].split())
        self.assertIn('[1d])) == 0', expr)
        self.assertRegex(expr, r'and on\(\) .*smlops_feedback_requests_total\{outcome="counted"\}\[1h\] offset 1d')
        cases = (ROOT / "deploy/monitoring/tests/alerts-test.yaml").read_text()
        self.assertIn("a server younger than a day", cases)

    def test_every_metric_an_alert_reads_is_exported_by_the_server(self):
        source = "".join((ROOT / p).read_text() for p in ("secure_mlops/serve/app.py", "secure_mlops/relay.py"))
        exported = set(re.findall(r'"(smlops_[a-z_]+)"', source))
        for name, rule in RULES.items():
            for metric in re.findall(r"smlops_[a-z_]+", rule["expr"]):
                base = re.sub(r"_(total|bucket|count|sum)$", "", metric)
                self.assertIn(base, exported, f"{name} reads {metric}, which the server does not export")

    def test_every_alert_says_what_it_means(self):
        for name, rule in RULES.items():
            self.assertIn(rule["labels"]["severity"], {"warning", "critical"}, name)
            self.assertTrue(rule["annotations"]["summary"], name)
            self.assertIn("for", rule, f"{name} would fire on a single scrape")

    def test_a_runbook_reading_logs_by_label_asks_for_every_line(self):
        # With a selector, kubectl logs prints only the last 10 lines of each pod: the accuracy alert's runbook piped
        # those into audit-summary, which showed the clients of the last ten requests as if they were all of them
        commands = [c for r in RULES.values()
                    for c in re.findall(r"kubectl [^;|]*", r["annotations"].get("runbook", ""))]
        by_label = [c for c in commands if " logs " in c and re.search(r" (-l|--selector)\b", c)]
        self.assertTrue(by_label)
        for command in by_label:
            self.assertIn("--tail=-1", command)

    def test_an_alert_the_relay_refuses_raises_the_trigger_alert_too(self):
        # a 401 from the relay (a token rotated on one side only) starts no retraining, exactly as a failed dispatch does
        expr = RULES["TicketRouterRetrainTriggerFailing"]["expr"]
        outcomes = re.search(r'outcome=~"([a-z|]+)"', expr)
        self.assertIsNotNone(outcomes, expr)
        self.assertEqual(set(outcomes.group(1).split("|")), {"failed", "refused"})
        cases = yaml.safe_load((ROOT / "deploy/monitoring/tests/alerts-test.yaml").read_text())["tests"]
        self.assertTrue(any([s["series"] for s in case["input_series"]]
                            == ['smlops_relay_retrain_requests_total{outcome="refused"}'] for case in cases),
                        "no promtool case where refused alerts alone raise it")

    def test_refused_requests_do_not_hide_failing_predictions(self):
        # 5xx were divided by every request, 401s and 429s included: with half the predictions failing, someone guessing
        # keys 50 times as often as clients ask brought the share under 2% and the alert stayed silent
        failing, asked = RULES["TicketRouterErrors"]["expr"].split("/")
        self.assertIn('status=~"5.."', failing)
        self.assertIn('smlops_predict_requests_total{status!~"4.."}', asked)
        cases = yaml.safe_load((ROOT / "deploy/monitoring/tests/alerts-test.yaml").read_text())["tests"]

        def a_minute(case, status):
            return sum(int(re.fullmatch(r"0\+(\d+)x\d+", s["values"]).group(1)) for s in case["input_series"]
                       if s["series"].startswith("smlops_predict_requests_total")
                       and re.search(rf'status="{status}"', s["series"]))
        flooded = [c for c in cases if a_minute(c, "5..") and a_minute(c, "5..") < 0.02 * a_minute(c, "...")
                   and any(t["alertname"] == "TicketRouterErrors" and t.get("exp_alerts") for t in c["alert_rule_test"])]
        self.assertTrue(flooded, "no promtool case where refusals outnumber the failures 50 to 1")

    def test_a_relay_prometheus_cannot_scrape_is_an_alert(self):
        # Retraining starts only through the alert relay, and its one alert (failed dispatches) is read from the
        # relay's own metrics: with the relay down, every retrain alert went nowhere and nothing said so.
        prometheus = next(d for d in yaml.safe_load_all((ROOT / "deploy/monitoring/prometheus.yaml").read_text())
                          if d and d["kind"] == "ConfigMap")
        jobs = {j["job_name"] for j in yaml.safe_load(prometheus["data"]["prometheus.yml"])["scrape_configs"]}
        self.assertIn("alert-relay", jobs)
        down = [name for name, r in RULES.items() if 'up{job="alert-relay"}' in r["expr"]]
        self.assertEqual(len(down), 1, down)
        self.assertEqual(RULES[down[0]]["labels"]["severity"], "critical")
        self.assertNotIn("action", RULES[down[0]]["labels"])       # nothing to start: the relay is what is down
        cases = (ROOT / "deploy/monitoring/tests/alerts-test.yaml").read_text()
        self.assertIn(f"alertname: {down[0]}", cases)


class RelayDeploymentTests(unittest.TestCase):
    def relay(self, path):
        docs = [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]
        return next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "alert-relay")

    def test_ci_runs_a_dry_run_and_production_patch_dispatches_to_this_repo(self):
        from secure_mlops.cli import _parser
        ci = self.relay("deploy/monitoring/alerting.yaml")["spec"]["template"]["spec"]
        patch = self.relay("deploy/monitoring/relay-github-patch.yaml")["spec"]["template"]["spec"]
        (ci_container,), (prod_container,) = ci["containers"], patch["containers"]
        self.assertEqual(prod_container["name"], ci_container["name"])            # the patch hits the container
        ci_args, prod_args = (_parser().parse_args(c["args"]) for c in (ci_container, prod_container))
        self.assertTrue(ci_args.dry_run)
        self.assertFalse(prod_args.dry_run)
        self.assertEqual(prod_args.repo, "sunilmehta-si/kubernetes-secure-mlops-pipeline")
        self.assertEqual(prod_args.api_keys, ci_args.api_keys)
        mount = prod_container["volumeMounts"][0]
        self.assertTrue(prod_args.github_token_file.startswith(mount["mountPath"] + "/"))
        self.assertTrue(mount["readOnly"])
        self.assertEqual(patch["volumes"][0]["secret"]["secretName"], "alert-relay-github")

    def test_the_patched_relay_mounts_nothing_inside_a_read_only_secret_volume(self):
        # The production patch mounted the GitHub token at /etc/relay/github, inside the read-only Secret volume at
        # /etc/relay. Secret volumes are read-only, so the runtime cannot create the inner mount point there and the
        # patched relay would not start; CI never applies the patch, so nothing caught it.
        ci = self.relay("deploy/monitoring/alerting.yaml")["spec"]["template"]["spec"]
        patch = self.relay("deploy/monitoring/relay-github-patch.yaml")["spec"]["template"]["spec"]
        mounts = {m["name"]: m["mountPath"] for c in (ci, patch) for m in c["containers"][0]["volumeMounts"]}
        sources = {v["name"]: v for c in (ci, patch) for v in c["volumes"]}
        for inner, inner_path in mounts.items():
            for outer, outer_path in mounts.items():
                if inner != outer and ("secret" in sources[outer] or "configMap" in sources[outer]):
                    with self.subTest(inner=inner, outer=outer):
                        self.assertFalse(inner_path.startswith(outer_path.rstrip("/") + "/"),
                                         f"{inner} at {inner_path} is inside the read-only {outer} at {outer_path}")


class MonitoringDocTests(unittest.TestCase):
    DOC = (ROOT / "docs/monitoring.md").read_text()

    def test_every_alert_is_documented(self):
        table = [line for line in self.DOC.splitlines() if line.startswith("| TicketRouter")]
        documented = {name.strip() for line in table for name in line.split("|")[1].split(",")}
        self.assertEqual(documented, set(RULES))

    def test_every_relative_link_resolves(self):
        for target in re.findall(r"\]\((\.\./[^)#]+)\)", self.DOC):
            self.assertTrue((ROOT / "docs" / target).resolve().exists(), target)

    def test_the_new_word_ratios_are_the_ones_the_generator_gives(self):
        # The page said 1.04 for clean tickets, 1.12 at 30% shifted, 1.21 at 50% and 1.51 fully shifted, figures from
        # an older generator: measured now they are 0.94, 1.06, 1.14 and 1.36, so half-shifted traffic no longer
        # reached the 1.15 warning the page said it did.
        import pandas as pd

        from secure_mlops.config import TrainConfig
        from secure_mlops.data import DataSpec, generate
        from secure_mlops.dataset import split
        from secure_mlops.serve.live_drift import model_vocabulary, new_word_rate
        from secure_mlops.train import train
        splits = split(pd.DataFrame(generate(DataSpec())), seed=DataSpec().seed)    # as `smlops data generate`
        vocabulary = model_vocabulary(train(splits.train, TrainConfig()))
        baseline = new_word_rate(splits.test["text"], vocabulary)                  # as the signed profile has it

        def ratio(drift):
            texts = [t["text"] for seed in (101, 102, 103) for t in generate(DataSpec(n=3000, seed=seed, drift=drift))]
            return new_word_rate(texts, vocabulary) / baseline
        text = " ".join(self.DOC.split())
        share = re.search(r"score about (\d+)% unknown words", text)
        self.assertIsNotNone(share)
        self.assertEqual(int(share[1]), round(baseline * 100))
        said = re.search(r"baseline is ([\d.]+) for fresh tickets like the training data, ([\d.]+) at 30% shifted "
                         r"traffic, ([\d.]+) at 50% and ([\d.]+) fully shifted", text)
        self.assertIsNotNone(said, "the measured ratios are not stated")
        for drift, value in zip((0.0, 0.3, 0.5, 1.0), said.groups()):
            with self.subTest(drift=drift):
                self.assertAlmostEqual(float(value), ratio(drift), delta=0.02)
        policy = load_policy(ROOT / "configs/drift.yaml")
        warn = re.search(r"so warnings start at ([\d.]+)", text)
        self.assertEqual(float(warn[1]), policy.live_new_word_ratio_warn)
        self.assertEqual(ratio(0.5) >= policy.live_new_word_ratio_warn, "half-shifted traffic warns" in text)
        # the thresholds' own file kept the old figures (about 6%; 1.04, 1.12, 1.21, 1.51) when the page was corrected
        comment = " ".join((ROOT / "configs/drift.yaml").read_text().replace("#", " ").split())
        self.assertIn(f"held-out tickets score about {share[1]}%;", comment)
        fresh, some, half, full = said.groups()
        self.assertIn(f"fresh {fresh}, 30% shifted {some}, 50% shifted {half}, fully shifted {full}.", comment)


if __name__ == "__main__":
    unittest.main()
