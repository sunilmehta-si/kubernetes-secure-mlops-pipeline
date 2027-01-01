import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def docs(path: str) -> list[dict]:
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


DOCS = docs("deploy/monitoring/prometheus.yaml") + docs("deploy/monitoring/alerting.yaml")
DEPLOYMENTS = {d["metadata"]["name"]: d for d in DOCS if d["kind"] == "Deployment"}
POLICIES = [d for d in DOCS if d["kind"] == "NetworkPolicy"]


class MonitoringPodTests(unittest.TestCase):
    def test_every_pod_meets_pod_security_restricted(self):
        self.assertEqual(set(DEPLOYMENTS), {"prometheus", "alertmanager", "alert-relay"})
        for name, deployment in DEPLOYMENTS.items():
            spec = deployment["spec"]["template"]["spec"]
            with self.subTest(deployment=name):
                self.assertTrue(spec["securityContext"]["runAsNonRoot"])
                self.assertEqual(spec["securityContext"]["seccompProfile"]["type"], "RuntimeDefault")
                for c in spec["containers"]:
                    sc = c["securityContext"]
                    self.assertFalse(sc["allowPrivilegeEscalation"])
                    self.assertTrue(sc["readOnlyRootFilesystem"])
                    self.assertEqual(sc["capabilities"]["drop"], ["ALL"])
                    self.assertIn("limits", c["resources"])

    def test_images_are_pinned_by_digest_or_filled_in_by_digest(self):
        for name, deployment in DEPLOYMENTS.items():
            for c in deployment["spec"]["template"]["spec"]["containers"]:
                with self.subTest(deployment=name):
                    self.assertRegex(c["image"], r"(@sha256:[0-9a-f]{64}$|^\$\{SERVER_IMAGE\}$)")

    def test_only_prometheus_has_a_kubernetes_api_token(self):
        for name, deployment in DEPLOYMENTS.items():
            spec = deployment["spec"]["template"]["spec"]
            with self.subTest(deployment=name):
                if name == "prometheus":
                    self.assertEqual(spec["serviceAccountName"], "prometheus")         # pod discovery in serving
                else:
                    self.assertIs(spec["automountServiceAccountToken"], False)

    def test_prometheus_may_read_pods_in_serving_and_nothing_else(self):
        roles = [d for d in DOCS if d["kind"] in ("Role", "ClusterRole")]
        self.assertEqual([(r["kind"], r["metadata"]["namespace"]) for r in roles], [("Role", "serving")])
        self.assertEqual(roles[0]["rules"], [{"apiGroups": [""], "resources": ["pods"],
                                              "verbs": ["get", "list", "watch"]}])


class MonitoringNetworkTests(unittest.TestCase):
    def test_ingress_is_denied_except_along_the_alert_path(self):
        deny = [p for p in POLICIES if p["spec"]["podSelector"] == {}]
        self.assertEqual(len(deny), 1)
        self.assertEqual(deny[0]["spec"]["policyTypes"], ["Ingress"])
        self.assertNotIn("ingress", deny[0]["spec"])
        allowed = {}
        for p in POLICIES:
            if p["spec"]["podSelector"]:
                target = p["spec"]["podSelector"]["matchLabels"]["app"]
                (rule,) = p["spec"]["ingress"]
                allowed[target] = ({peer["podSelector"]["matchLabels"]["app"] for peer in rule["from"]},
                                   [port["port"] for port in rule["ports"]])
        self.assertEqual(allowed, {"alertmanager": ({"prometheus"}, [9093]),
                                   "alert-relay": ({"alertmanager", "prometheus"}, [9095])})

    def test_prometheus_listens_on_localhost_only(self):
        args = DEPLOYMENTS["prometheus"]["spec"]["template"]["spec"]["containers"][0]["args"]
        self.assertIn("--web.listen-address=127.0.0.1:9090", args)

    def test_alertmanager_reaches_the_relay_with_a_token_file_never_an_inline_secret(self):
        config = (ROOT / "deploy/monitoring/alertmanager.yml").read_text()
        receiver = next(r for r in yaml.safe_load(config)["receivers"] if r["name"] == "retrain-relay")
        (hook,) = receiver["webhook_configs"]
        self.assertEqual(hook["url"], "http://alert-relay.monitoring.svc:9095/alerts")
        self.assertEqual(set(hook["http_config"]["authorization"]), {"type", "credentials_file"})
        self.assertFalse(re.search(r"credentials:\s", config))


class RetrainRoutingCommentTests(unittest.TestCase):
    def test_the_routing_comment_counts_the_alerts_that_start_retraining(self):
        import re
        import yaml
        root = Path(__file__).resolve().parents[1]
        rules = [r for g in yaml.safe_load((root / "deploy/monitoring/alerts.yaml").read_text())["groups"]
                 for r in g["rules"] if r.get("labels", {}).get("action") == "retrain"]
        words = {2: "two", 3: "three", 4: "four"}
        comment = (root / "deploy/monitoring/alertmanager.yml").read_text().split("route:")[0]
        self.assertIn(f"(the {words[len(rules)]} critical drift alerts in", " ".join(comment.replace("#", " ").split()))


class RejectedKeysAlertTests(unittest.TestCase):
    def test_key_guessing_against_feedback_counts_as_well_as_against_predict(self):
        # the server refuses a missing or wrong key on :feedback as well as :predict, and counts it as no-key
        app = (ROOT / "secure_mlops/serve/app.py").read_text()
        self.assertIn('401: "no-key"', app)
        rule = next(r for g in yaml.safe_load((ROOT / "deploy/monitoring/alerts.yaml").read_text())["groups"]
                    for r in g["rules"] if r.get("alert") == "TicketRouterRejectedKeys")
        self.assertIn('smlops_predict_requests_total{status="401"}', rule["expr"])
        self.assertIn('smlops_feedback_requests_total{outcome="no-key"}', rule["expr"])

    def test_feedback_over_a_clients_budget_counts_as_well_as_predictions(self):
        # feedback spends the same ticket budget and is refused 429 or 413 when over it, counted as rate-limited;
        # TicketRouterRateLimited read only predictions, so a client flooding :feedback raised nothing
        app = (ROOT / "secure_mlops/serve/app.py").read_text()
        self.assertIn('feedback_requests.labels("rate-limited").inc()', app)
        rule = next(r for g in yaml.safe_load((ROOT / "deploy/monitoring/alerts.yaml").read_text())["groups"]
                    for r in g["rules"] if r.get("alert") == "TicketRouterRateLimited")
        self.assertIn('smlops_predict_requests_total{status=~"413|429"}', rule["expr"])
        self.assertIn('smlops_feedback_requests_total{outcome=~"rate-limited|too-large"}', rule["expr"])
        cases = yaml.safe_load((ROOT / "deploy/monitoring/tests/alerts-test.yaml").read_text())["tests"]
        self.assertTrue(any(all("smlops_predict_requests_total" not in s["series"] for s in case["input_series"])
                            and any(t["alertname"] == "TicketRouterRateLimited" and t.get("exp_alerts")
                                    for t in case["alert_rule_test"]) for case in cases),
                        "no promtool case where feedback alone raises the alert")

    def test_the_rate_limited_alert_says_a_413_may_be_a_body_that_is_too_large(self):
        # a predict 413 is a batch over the burst or a body over 256 KB, which no budget lets through: the alert called
        # every one over budget and said to raise it. Feedback counts its oversized bodies as too-large, which it missed
        app = (ROOT / "secure_mlops/serve/app.py").read_text()
        self.assertIn('413: "too-large"', app)
        rule = next(r for g in yaml.safe_load((ROOT / "deploy/monitoring/alerts.yaml").read_text())["groups"]
                    for r in g["rules"] if r.get("alert") == "TicketRouterRateLimited")
        self.assertIn("too-large", rule["expr"])
        self.assertIn("ticket budget or too large", rule["annotations"]["summary"])
        self.assertIn("413 is a batch or body too large", rule["annotations"]["runbook"])


if __name__ == "__main__":
    unittest.main()
