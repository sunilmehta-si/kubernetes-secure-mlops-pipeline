import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from secure_mlops.serve.app import create_app
from secure_mlops.serve.auth import digest
from secure_mlops.serve.bundle import load_verified
from secure_mlops.serve.feedback import PredictionLog
from secure_mlops.serve.live_drift import LiveDrift
from secure_mlops.serve.ratelimit import TicketLimiter
from tests.test_serve_bundle import make_bundle

KEY = "smk_test-key"
KEYS = {digest(KEY): "tester"}
AUTH = {"Authorization": f"Bearer {KEY}"}


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        _, public = make_bundle(Path(cls.dir.name, "b"), Path(cls.dir.name, "keys"))
        cls.served = load_verified(Path(cls.dir.name, "b"), public)
        cls.client = TestClient(create_app(cls.served, KEYS), headers=AUTH)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_health_and_readiness_name_the_served_model(self):
        self.assertEqual(self.client.get("/healthz").json(), {"status": "ok"})
        ready = self.client.get("/v1/models/ticket-router").json()
        self.assertEqual((ready["ready"], ready["version"], ready["digest"]), (True, "4", self.served.digest))
        self.assertEqual(self.client.get("/v1/models/other").status_code, 404)

    def test_predict_routes_tickets_and_says_which_model_answered(self):
        r = self.client.post("/v1/models/ticket-router:predict", json={"instances": [
            {"text": "please refund the $40 charge from last week"},
            {"text": "the app crashes with error E404 when I open settings"}]})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual([p["team"] for p in body["predictions"]], ["billing", "technical"])
        self.assertTrue(all(0 < p["confidence"] <= 1 for p in body["predictions"]))
        self.assertEqual(body["model"]["digest"], self.served.digest)
        valid = {"instances": [{"text": "my parcel never arrived"}]}
        self.assertEqual(self.client.post("/v1/models/other:predict", json=valid).status_code, 404)


class InputLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        _, public = make_bundle(Path(cls.dir.name, "b"), Path(cls.dir.name, "keys"))
        cls.client = TestClient(create_app(load_verified(Path(cls.dir.name, "b"), public), KEYS), headers=AUTH)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def post(self, body):
        return self.client.post("/v1/models/ticket-router:predict", json=body)

    def test_schema_limits(self):
        from secure_mlops.serve.app import MAX_INSTANCES, MAX_TEXT
        ok = {"text": "my parcel never arrived"}
        for body in ({"instances": []}, {"instances": [ok] * (MAX_INSTANCES + 1)}, {"instances": [{"text": ""}]},
                     {"instances": [{"text": "x" * (MAX_TEXT + 1)}]}, {"instances": [{**ok, "label": "billing"}]},
                     {"instances": [ok], "debug": True}, {"inputs": [ok]}):
            with self.subTest(body=str(body)[:60]):
                self.assertEqual(self.post(body).status_code, 422)
        self.assertEqual(self.post({"instances": [ok] * MAX_INSTANCES}).status_code, 200)

    def test_a_lone_surrogate_is_refused_as_invalid_not_a_server_error(self):
        # "\\ud800" is valid JSON but not encodable text; echoing it back in the 422 used to crash the response
        for path, body in (("predict", b'{"instances": [{"text": "\\ud800"}]}'),
                           ("feedback", b'{"request_id": "r-1", "teams": ["\\ud800"]}')):
            with self.subTest(path=path):
                r = self.client.post(f"/v1/models/ticket-router:{path}", content=body,
                                     headers={"content-type": "application/json"})
                self.assertEqual(r.status_code, 422)
                self.assertIn("detail", r.json())

    def test_nan_or_infinity_in_a_request_is_answered_with_valid_json(self):
        # Python's JSON parser takes NaN and Infinity; the 422 echoed them back bare, which no strict parser reads
        def strict(text):
            return json.loads(text, parse_constant=lambda name: self.fail(f"{name} in the response"))
        for path, body in (("predict", b'{"instances": [{"text": NaN}]}'), ("predict", b'{"instances": -Infinity}'),
                           ("feedback", b'{"request_id": "r-1", "teams": [Infinity]}')):
            with self.subTest(body=body):
                r = self.client.post(f"/v1/models/ticket-router:{path}", content=body,
                                     headers={"content-type": "application/json"})
                self.assertEqual(r.status_code, 422)
                self.assertIn("detail", strict(r.text))

    def test_a_body_nested_too_deeply_to_echo_is_refused_not_a_server_error(self):
        # 6 KB of brackets parse, but walking them again to echo them in the 422 hit Python's recursion limit: the
        # refusal itself was a 500, which counts towards the alert on failing predictions
        client = TestClient(self.client.app, headers=AUTH, raise_server_exceptions=False)
        deep = b"[" * 3000 + b"]" * 3000
        for path, body in (("predict", b'{"instances": ' + deep + b"}"),
                           ("predict", b'{"instances": [{"text": ' + deep + b"}]}"),
                           ("feedback", b'{"request_id": "r-1", "teams": ' + deep + b"}")):
            with self.subTest(path=path, body=body[:30]):
                r = client.post(f"/v1/models/ticket-router:{path}", content=body,
                                headers={"content-type": "application/json"})
                self.assertEqual(r.status_code, 422)
                self.assertEqual(r.json()["detail"][0]["loc"][0], "body")              # still says where and why
                self.assertIn("should be", r.json()["detail"][0]["msg"])
        self.assertFalse('smlops_predict_requests_total{status="500"}' in client.get("/metrics").text)

    def test_oversized_bodies_are_refused_before_parsing(self):
        from secure_mlops.serve.app import MAX_BODY_BYTES
        big = b'{"instances": [' + b'{"text": "x"},' * (MAX_BODY_BYTES // 14) + b'{"text": "x"}]}'
        r = self.client.post("/v1/models/ticket-router:predict", content=big, headers={"content-type": "application/json"})
        self.assertEqual(r.status_code, 413)
        r = self.client.post("/v1/models/ticket-router:predict", content=b"{}",
                             headers={"content-type": "application/json", "content-length": "abc"})
        self.assertEqual(r.status_code, 413)


class StreamedBodyTests(unittest.TestCase):
    """Raw ASGI, as a server delivers a chunked body: TestClient would read the whole body before the app sees it."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        _, public = make_bundle(Path(cls.dir.name, "b"), Path(cls.dir.name, "keys"))
        cls.app = create_app(load_verified(Path(cls.dir.name, "b"), public), KEYS)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def call(self, headers, chunks):
        import asyncio
        pulled, sent = [], []
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST", "scheme": "http",
                 "path": "/v1/models/ticket-router:predict", "raw_path": b"/v1/models/ticket-router:predict",
                 "query_string": b"", "root_path": "", "server": ("test", 80), "client": ("test", 1),
                 "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}

        async def receive():
            if len(pulled) < len(chunks):
                pulled.append(chunks[len(pulled)])
                return {"type": "http.request", "body": pulled[-1], "more_body": len(pulled) < len(chunks)}
            await asyncio.sleep(3600)          # nothing more is coming

        async def send(message):
            sent.append(message)
        asyncio.run(asyncio.wait_for(self.app(scope, receive, send), 30))
        status = next(m["status"] for m in sent if m["type"] == "http.response.start")
        return status, len(pulled)

    def test_a_chunked_body_is_cut_off_at_the_limit_not_read_in_full(self):
        from secure_mlops.serve.app import MAX_BODY_BYTES
        chunk = b"x" * 65536
        chunks = [chunk] * (16 * MAX_BODY_BYTES // len(chunk))             # 16 times the limit, no Content-Length
        status, pulled = self.call({"content-type": "application/json", **AUTH}, chunks)
        self.assertEqual(status, 413)
        self.assertLessEqual(pulled * len(chunk), MAX_BODY_BYTES + len(chunk))

    def test_a_caller_without_a_key_is_refused_before_any_of_the_body_is_read(self):
        status, pulled = self.call({"content-type": "application/json"}, [b"x" * 65536] * 64)
        self.assertEqual((status, pulled), (401, 0))

    def test_a_chunked_body_within_the_limit_still_reaches_the_route(self):
        body = json.dumps({"instances": [{"text": "my parcel never arrived"}]}).encode()
        status, _ = self.call({"content-type": "application/json", **AUTH}, [body[:10], body[10:]])
        self.assertEqual(status, 200)


class AuditLogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        _, public = make_bundle(Path(cls.dir.name, "b"), Path(cls.dir.name, "keys"))
        cls.served = load_verified(Path(cls.dir.name, "b"), public)
        cls.client = TestClient(create_app(cls.served, KEYS), headers=AUTH)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_one_line_per_request_with_identity_and_never_the_text(self):
        import json
        secret = "my card ending 4242 was charged twice"
        with self.assertLogs("smlops.audit", level="INFO") as logs:
            r = self.client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "req-123"},
                                 json={"instances": [{"text": secret}, {"text": "parcel never arrived"}]})
        self.assertEqual((r.headers["x-request-id"], r.headers["x-model-digest"]), ("req-123", self.served.digest))
        self.assertEqual(len(logs.records), 1)
        line = json.loads(logs.records[0].getMessage())
        self.assertEqual((line["request_id"], line["version"], line["tickets"]), ("req-123", "4", 2))
        self.assertEqual(sum(line["teams"].values()), 2)
        self.assertNotIn("4242", logs.output[0])
        self.assertNotIn("charged", logs.output[0])

    def test_unsafe_request_ids_are_replaced(self):
        with self.assertLogs("smlops.audit", level="INFO"):
            r = self.client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "bad id\nINJECT"},
                                 json={"instances": [{"text": "parcel never arrived"}]})
        self.assertRegex(r.headers["x-request-id"], r"^[0-9a-f]{32}$")


class MetricsTests(unittest.TestCase):
    def test_requests_latency_teams_and_model_identity_are_exported(self):
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            served = load_verified(Path(d, "b"), public)
            client = TestClient(create_app(served, KEYS), headers=AUTH)
            client.post("/v1/models/ticket-router:predict", json={"instances": [{"text": "parcel never arrived"}]})
            client.post("/v1/models/ticket-router:predict", json={"instances": []})
            text = client.get("/metrics").text
        self.assertIn('smlops_predict_requests_total{status="200"} 1.0', text)
        self.assertIn('smlops_predict_requests_total{status="422"} 1.0', text)
        self.assertIn("smlops_predict_latency_seconds_count 1.0", text)               # the prediction, not the refusal
        self.assertRegex(text, r'smlops_tickets_routed_total\{team="\w+"\} 1\.0')
        self.assertIn(f'smlops_model_info{{digest="{served.digest}",name="ticket-router",version="4"}} 1.0', text)
        self.assertIn("smlops_live_window_tickets 1.0", text)
        self.assertNotIn("smlops_live_psi_predicted_team", text)       # one ticket is not a distribution

    def test_refused_requests_are_not_in_the_latency_of_predictions(self):
        # TicketRouterSlow and the load drill read p95 from this histogram. A client over its budget sends far more
        # requests than are answered, each refused in a millisecond, and they pulled p95 under the objective however
        # slow the predictions were.
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            client = TestClient(create_app(load_verified(Path(d, "b"), public), KEYS, TicketLimiter(per_minute=1, burst=2)),
                                headers=AUTH)
            one = {"instances": [{"text": "parcel never arrived"}]}
            path = "/v1/models/ticket-router:predict"
            statuses = [client.post(path, json=one).status_code for _ in range(6)]
            statuses += [client.post(path, json={"instances": one["instances"] * 3}).status_code,
                         client.post(path, json={}).status_code,
                         client.post("/v1/models/other:predict", json=one).status_code]
            text = client.get("/metrics").text
        self.assertEqual(statuses, [200, 200, 429, 429, 429, 429, 413, 422, 404])
        self.assertIn("smlops_predict_latency_seconds_count 2.0", text)
        for status, n in (("200", 2), ("429", 4), ("413", 1), ("422", 1), ("404", 1)):       # still counted by status
            self.assertIn(f'smlops_predict_requests_total{{status="{status}"}} {n}.0', text)

    def test_a_prediction_that_crashes_is_counted_as_a_500(self):
        # The error-rate alert divides 5xx by all predictions; a crash that escaped the counter kept it silent.
        import dataclasses

        class Broken:
            classes_ = ["billing"]

            def predict(self, frame):
                raise RuntimeError("model failed")
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            served = dataclasses.replace(load_verified(Path(d, "b"), public), model=Broken())
            client = TestClient(create_app(served, KEYS), headers=AUTH, raise_server_exceptions=False)
            r = client.post("/v1/models/ticket-router:predict", json={"instances": [{"text": "parcel never arrived"}]})
            text = client.get("/metrics").text
        self.assertEqual(r.status_code, 500)
        self.assertIn('smlops_predict_requests_total{status="500"} 1.0', text)
        self.assertIn("smlops_predict_latency_seconds_count 1.0", text)

    def test_predictions_refused_for_their_size_are_counted_and_feedback_is_not(self):
        from secure_mlops.serve.app import MAX_BODY_BYTES
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            client = TestClient(create_app(load_verified(Path(d, "b"), public), KEYS), headers=AUTH)
            big = b"x" * (MAX_BODY_BYTES + 1)
            predict, feedback = "/v1/models/ticket-router:predict", "/v1/models/ticket-router:feedback"
            for path, body in ((predict, big), (predict, iter([big])), (feedback, iter([big])), (feedback, iter([big]))):
                self.assertEqual(client.post(path, content=body).status_code, 413)   # a declared or streamed length
            text = client.get("/metrics").text
        self.assertIn('smlops_predict_requests_total{status="413"} 2.0', text)

    def test_live_drift_is_exported_once_the_window_is_full(self):
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            served = load_verified(Path(d, "b"), public)
            drift = LiveDrift({"billing": 0.5, "shipping": 0.5}, frozenset({"parcel", "never", "arrived"}), window=4,
                              min_tickets=2, baseline_new_word_rate=0.25)
            client = TestClient(create_app(served, KEYS, drift=drift), headers=AUTH)
            client.post("/v1/models/ticket-router:predict",
                        json={"instances": [{"text": "parcel never arrived"}, {"text": "quantum flux capacitor"}]})
            text = client.get("/metrics").text
        self.assertIn("smlops_live_window_tickets 2.0", text)
        self.assertIn("smlops_live_new_word_rate 0.5", text)
        self.assertIn("smlops_live_new_word_ratio 2.0", text)
        self.assertRegex(text, r"smlops_live_psi_predicted_team \d")

    def test_each_prediction_is_logged_for_its_client_under_its_request_id(self):
        log = PredictionLog()
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            client = TestClient(create_app(load_verified(Path(d, "b"), public), KEYS, predictions=log), headers=AUTH)
            r = client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "req-7"},
                            json={"instances": [{"text": "parcel never arrived"}, {"text": "refund my charge"}]})
        teams = [p["team"] for p in r.json()["predictions"]]
        self.assertEqual(log.confirm("req-7", "tester", ["shipping", "billing"]),
                         list(zip(teams, ["shipping", "billing"])))

    def test_a_request_id_already_in_use_is_answered_under_a_fresh_one(self):
        log = PredictionLog()
        log.record("req-7", "someone-else", ["billing"])
        with tempfile.TemporaryDirectory() as d:
            _, public = make_bundle(Path(d, "b"), Path(d, "keys"))
            client = TestClient(create_app(load_verified(Path(d, "b"), public), KEYS, predictions=log), headers=AUTH)
            r = client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "req-7"},
                            json={"instances": [{"text": "parcel never arrived"}]})
        fresh = r.headers["X-Request-ID"]
        self.assertNotEqual(fresh, "req-7")
        self.assertEqual(log.confirm("req-7", "someone-else", ["billing"]), [("billing", "billing")])
        self.assertEqual(len(log.confirm(fresh, "tester", ["shipping"])), 1)


class AuthEnforcementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        _, public = make_bundle(Path(cls.dir.name, "b"), Path(cls.dir.name, "keys"))
        cls.app = create_app(load_verified(Path(cls.dir.name, "b"), public), KEYS)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_predictions_need_a_valid_key_and_the_audit_names_the_client(self):
        import json
        body = {"instances": [{"text": "parcel never arrived"}]}
        anonymous = TestClient(self.app)
        for headers in ({}, {"Authorization": "Bearer smk_wrong"}, {"Authorization": KEY}, {"X-API-Key": KEY}):
            with self.subTest(headers=headers):
                r = anonymous.post("/v1/models/ticket-router:predict", json=body, headers=headers)
                self.assertEqual((r.status_code, r.headers.get("www-authenticate")), (401, "Bearer"))
        with self.assertLogs("smlops.audit", level="INFO") as logs:
            r = anonymous.post("/v1/models/ticket-router:predict", json=body, headers=AUTH)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(json.loads(logs.records[0].getMessage())["client"], "tester")
        self.assertNotIn(KEY, logs.output[0])

    def test_a_caller_without_a_key_learns_nothing_about_the_request_format(self):
        anonymous = TestClient(self.app)
        for path in ("/v1/models/ticket-router:predict", "/v1/models/ticket-router:feedback"):
            for body in (b'{"instances": [{"text": "x", "label": "billing"}]}', b'{"request_id": 1}', b"{not json"):
                with self.subTest(path=path, body=body):
                    r = anonymous.post(path, content=body, headers={"content-type": "application/json"})
                    self.assertEqual(r.json(), {"detail": "a valid API key is required"})
                    self.assertEqual(r.status_code, 401)

    def test_health_and_metrics_stay_open_for_the_platform(self):
        anonymous = TestClient(self.app)
        self.assertEqual(anonymous.get("/healthz").status_code, 200)
        self.assertEqual(anonymous.get("/metrics").status_code, 200)


class FeedbackTests(unittest.TestCase):
    OTHER = "smk_other-key"

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        _, public = make_bundle(Path(cls.dir.name, "b"), Path(cls.dir.name, "keys"))
        cls.served = load_verified(Path(cls.dir.name, "b"), public)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def setUp(self):
        keys = {**KEYS, digest(self.OTHER): "other-client"}
        self.client = TestClient(create_app(self.served, keys), headers=AUTH)
        self.client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "fb-1"},
                         json={"instances": [{"text": "parcel never arrived"}, {"text": "refund my charge"}]})

    def send(self, body, headers=None, name="ticket-router"):
        return self.client.post(f"/v1/models/{name}:feedback", json=body, headers=headers or {})

    def test_confirmed_teams_are_counted_once(self):
        r = self.send({"request_id": "fb-1", "teams": ["shipping", "billing"]})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["counted"], 2)
        self.assertEqual(self.send({"request_id": "fb-1", "teams": ["shipping", "billing"]}).status_code, 409)

    def test_feedback_is_known_only_to_the_replica_that_predicted_and_the_pages_say_so(self):
        # prod runs two replicas or more and nothing sends a client back to the same one; the pages promised a log of
        # a week and one budget per client, as if there were one server
        from pathlib import Path

        import yaml
        root = Path(__file__).resolve().parents[1]
        prod = yaml.safe_load((root / "deploy/gitops/envs/prod/values.yaml").read_text())
        self.assertGreater(prod["replicas"]["min"], 1)
        other = TestClient(create_app(self.served, KEYS), headers=AUTH)             # the same bundle, another pod
        body = {"request_id": "fb-1", "teams": ["shipping", "billing"]}
        self.assertEqual(other.post("/v1/models/ticket-router:feedback", json=body).status_code, 404)
        self.assertEqual(self.send(body).status_code, 200)
        monitoring, serving = (" ".join((root / f"docs/{page}.md").read_text().split())
                               for page in ("monitoring", "serving"))
        self.assertIn("feedback that reaches another replica than the one that predicted is refused (404)", monitoring)
        self.assertIn("each replica keeps its own", serving)

    def test_feedback_that_cannot_be_trusted_is_refused(self):
        body = {"request_id": "fb-1", "teams": ["shipping", "billing"]}
        for case, response, status in (
                ("no key", self.send(body, {"Authorization": ""}), 401),
                ("another client", self.send(body, {"Authorization": f"Bearer {self.OTHER}"}), 403),
                ("unknown request", self.send({**body, "request_id": "fb-404"}), 404),
                ("wrong model", self.send(body, name="other-model"), 404),
                ("unknown team", self.send({**body, "teams": ["shipping", "marketing"]}), 422),
                ("wrong count", self.send({**body, "teams": ["shipping"]}), 422),
                ("unsafe id", self.send({**body, "request_id": "../etc"}), 422),
                ("extra field", self.send({**body, "note": "x"}), 422)):
            with self.subTest(case=case):
                self.assertEqual(response.status_code, status)
        self.assertEqual(self.send(body).status_code, 200)                   # still countable afterwards

    def test_live_accuracy_and_feedback_outcomes_are_exported(self):
        from secure_mlops.serve.feedback import LiveAccuracy
        live = LiveAccuracy(baseline=0.9, window=4, min_labels=2)
        client = TestClient(create_app(self.served, KEYS, accuracy=live), headers=AUTH)
        r = client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "fb-2"},
                        json={"instances": [{"text": "parcel never arrived"}, {"text": "refund my charge"}]})
        first = r.json()["predictions"][0]["team"]
        wrong = "security" if first != "security" else "account"
        client.post("/v1/models/ticket-router:feedback", json={"request_id": "fb-2", "teams": [first, wrong]})
        client.post("/v1/models/ticket-router:feedback", json={"request_id": "fb-2", "teams": [first, wrong]})
        text = client.get("/metrics").text
        self.assertIn("smlops_live_labelled_tickets 2.0", text)
        self.assertRegex(text, r"smlops_live_accuracy (0\.5|1\.0)")
        self.assertRegex(text, r"smlops_live_accuracy_drop (0\.4|-0\.1)")
        self.assertIn('smlops_feedback_requests_total{outcome="counted"} 1.0', text)
        self.assertIn('smlops_feedback_requests_total{outcome="repeated"} 1.0', text)
        self.assertIn('smlops_feedback_requests_total{outcome="other-client"} 0.0', text)   # exported from the start

    def test_feedback_refused_before_the_route_is_counted_with_its_reason(self):
        # docs/monitoring.md: the outcome says "feedback counted, or refused and why"; refusals for a missing key,
        # an oversized body or an invalid one never reached the counter, so key guessing on :feedback went unseen
        from secure_mlops.serve.app import MAX_BODY_BYTES
        self.send({"request_id": "fb-1", "teams": ["shipping", "billing"]}, {"Authorization": "Bearer smk_guess"})
        self.client.post("/v1/models/ticket-router:feedback", content=b"x" * (MAX_BODY_BYTES + 1))
        self.send({"request_id": "fb-1", "teams": []})
        text = self.client.get("/metrics").text
        for outcome in ("no-key", "too-large", "invalid"):
            self.assertIn(f'smlops_feedback_requests_total{{outcome="{outcome}"}} 1.0', text)
        self.assertNotIn('smlops_predict_requests_total{status="401"}', text)    # predictions are counted apart

    def test_feedback_spends_the_clients_ticket_budget(self):
        from secure_mlops.serve.ratelimit import TicketLimiter
        client = TestClient(create_app(self.served, KEYS, limiter=TicketLimiter(per_minute=60, burst=3)),
                            headers=AUTH)
        client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "fb-3"},
                    json={"instances": [{"text": "parcel never arrived"}, {"text": "refund my charge"}]})
        r = client.post("/v1/models/ticket-router:feedback", json={"request_id": "fb-3", "teams": ["shipping", "billing"]})
        self.assertEqual(r.status_code, 429)                                 # 2 predicted + 2 confirmed > 3
        self.assertIn("Retry-After", r.headers)

    def test_a_refused_request_is_audited_with_the_client_whose_key_it_had(self):
        # The rate-limit alert's runbook and the dashboard send on-call to the audit log for the client of a refused
        # request, but only answered requests were written there: a client confirming tickets it never sent (403), or
        # flooding the endpoint (429), was named nowhere
        from secure_mlops.serve.app import MAX_BODY_BYTES
        from secure_mlops.serve.ratelimit import TicketLimiter
        keys = {**KEYS, digest(self.OTHER): "other-client"}
        client = TestClient(create_app(self.served, keys, limiter=TicketLimiter(per_minute=1, burst=3)), headers=AUTH)
        predict, feedback = "/v1/models/ticket-router:predict", "/v1/models/ticket-router:feedback"
        two = {"instances": [{"text": "parcel never arrived"}, {"text": "refund my charge"}]}
        client.post(predict, headers={"X-Request-ID": "fb-9"}, json=two)
        body = {"request_id": "fb-9", "teams": ["shipping", "billing"]}
        for send, named in (
                (lambda: client.post(predict, json=two), ("tester", "predict", 429)),
                (lambda: client.post(feedback, json=body, headers={"Authorization": f"Bearer {self.OTHER}"}),
                 ("other-client", "feedback", 403)),
                (lambda: client.post(predict, json={"instances": []}), ("tester", "predict", 422)),
                (lambda: client.post(feedback, content=b"x" * (MAX_BODY_BYTES + 1)), ("tester", "feedback", 413))):
            with self.subTest(named=named), self.assertLogs("smlops.audit", level="INFO") as logs:
                self.assertEqual(send().status_code, named[2])
                (line,) = [json.loads(r.getMessage()) for r in logs.records]
                self.assertEqual((line["event"], line["client"], line["request"], line["status"]), ("refused", *named))
                self.assertEqual((line["version"], line["digest"]), ("4", self.served.digest))
        with self.assertNoLogs("smlops.audit", level="INFO"):      # no key, no client to name
            self.assertEqual(client.post(predict, json=two, headers={"Authorization": ""}).status_code, 401)

    def test_the_audit_line_records_the_count_never_the_teams_or_text(self):
        with self.assertLogs("smlops.audit", level="INFO") as logs:
            self.send({"request_id": "fb-1", "teams": ["shipping", "billing"]})
        line = json.loads(logs.records[-1].getMessage())
        self.assertEqual((line["event"], line["client"], line["tickets"]), ("feedback", "tester", 2))
        self.assertNotIn("parcel", logs.output[-1])

    def test_feedback_that_crashes_is_counted_as_an_error_and_not_as_counted(self):
        # docs/monitoring.md: every feedback request is counted, or refused and why; one that crashed in the handler
        # was counted under no outcome, or as "counted" when the crash came after the counter
        from secure_mlops.serve.feedback import LiveAccuracy

        class Broken(LiveAccuracy):
            def observe(self, pairs):
                raise RuntimeError("window failed")
        client = TestClient(create_app(self.served, KEYS, accuracy=Broken(None)), headers=AUTH,
                            raise_server_exceptions=False)
        client.post("/v1/models/ticket-router:predict", headers={"X-Request-ID": "fb-5"},
                    json={"instances": [{"text": "parcel never arrived"}]})
        r = client.post("/v1/models/ticket-router:feedback", json={"request_id": "fb-5", "teams": ["shipping"]})
        text = client.get("/metrics").text
        self.assertEqual(r.status_code, 500)
        self.assertIn('smlops_feedback_requests_total{outcome="error"} 1.0', text)
        self.assertIn('smlops_feedback_requests_total{outcome="counted"} 0.0', text)

    def test_feedback_for_another_model_is_counted_with_its_reason(self):
        # a 404 for a model this server does not serve was counted under no outcome: a support tool configured
        # with the wrong model name looked like no feedback at all, not like feedback being refused
        self.assertEqual(self.send({"request_id": "fb-1", "teams": ["shipping", "billing"]}, name="other").status_code,
                         404)
        self.assertIn('smlops_feedback_requests_total{outcome="unknown-model"} 1.0', self.client.get("/metrics").text)

    def test_feedback_whose_body_cannot_be_parsed_is_counted_as_invalid(self):
        # a body that is not UTF-8 (a support tool sending Latin-1) or holds a number Python will not parse is
        # answered 400 by FastAPI, which reached no counter: refused feedback looked like no feedback at all
        for body in (b'{"request_id": "fb-1", "teams": ["caf\xe9"]}', b'{"request_id": "fb-1", "teams": [' + b"9" * 5000 + b"]}"):
            r = self.client.post("/v1/models/ticket-router:feedback", content=body,
                                 headers={"content-type": "application/json"})
            self.assertEqual(r.status_code, 400)
        self.assertIn('smlops_feedback_requests_total{outcome="invalid"} 2.0', self.client.get("/metrics").text)
