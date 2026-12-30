import hashlib
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from secure_mlops.relay import EVENT_TYPE, DispatchError, create_relay, forwarded, github_dispatcher

TOKEN = "relay-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
KEYS = {hashlib.sha256(TOKEN.encode()).hexdigest(): "alertmanager"}


def alert(name, status="firing", **labels):
    return {"status": status, "labels": {"alertname": name, **labels},
            "annotations": {"summary": f"{name} summary", "runbook": "internal notes"},
            "generatorURL": "http://prometheus/graph?g0.expr=secret", "fingerprint": "abc"}


DRIFT = {"alerts": [alert("TicketRouterTeamMixDrifted", action="retrain", severity="critical", gate="G7"),
                    alert("TicketRouterSlow", severity="warning")]}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.sent, self.clock = [], Clock()
        app = create_relay(lambda event, payload: self.sent.append((event, payload)),
                           KEYS, cooldown_seconds=3600, clock=self.clock)
        self.client = TestClient(app)

    def test_a_firing_retrain_alert_dispatches_only_what_the_workflow_needs(self):
        r = self.client.post("/alerts", json=DRIFT, headers=AUTH)
        self.assertEqual(r.json()["dispatched"], True)
        ((event, payload),) = self.sent
        self.assertEqual(event, EVENT_TYPE)
        self.assertEqual(payload, {"alerts": [{"status": "firing", "labels": {
            "alertname": "TicketRouterTeamMixDrifted", "action": "retrain", "severity": "critical", "gate": "G7"},
            "annotations": {"summary": "TicketRouterTeamMixDrifted summary"}}]})

    def test_other_and_resolved_alerts_start_nothing(self):
        payload = {"alerts": [alert("TicketRouterSlow"), alert("TicketRouterNewVocabulary", "resolved",
                                                                action="retrain")]}
        self.assertEqual(self.client.post("/alerts", json=payload, headers=AUTH).json(),
                         {"retrain": False, "dispatched": False})
        self.assertEqual(self.sent, [])

    def test_repeats_within_the_cooldown_are_suppressed(self):
        self.client.post("/alerts", json=DRIFT, headers=AUTH)
        self.clock.now = 1800
        self.assertEqual(self.client.post("/alerts", json=DRIFT, headers=AUTH).json()["reason"], "cooldown")
        self.clock.now = 3601
        self.assertTrue(self.client.post("/alerts", json=DRIFT, headers=AUTH).json()["dispatched"])
        self.assertEqual(len(self.sent), 2)

    def test_the_cooldown_covers_every_alert_and_the_docs_say_so(self):
        # The docs described a cooldown per long-firing alert, but it is one window for the relay: a different retrain
        # alert inside it starts nothing, since the run already started retrains on every recent ticket.
        import secure_mlops.relay as relay
        self.client.post("/alerts", json=DRIFT, headers=AUTH)
        self.clock.now = 600
        other = {"alerts": [alert("TicketRouterAccuracyDropped", action="retrain")]}
        self.assertEqual(self.client.post("/alerts", json=other, headers=AUTH).json()["reason"], "cooldown")
        self.assertEqual(len(self.sent), 1)
        monitoring = " ".join((Path(__file__).resolve().parents[1] / "docs/monitoring.md").read_text().split())
        for text in (monitoring, " ".join(relay.__doc__.split())):
            with self.subTest(doc=text[:40]):
                self.assertTrue("whichever alert asks" in text, "the cooldown is not described as one for every alert")

    def test_a_missing_or_wrong_token_is_refused_before_anything_is_read(self):
        for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": TOKEN}):
            with self.subTest(headers=headers):
                r = self.client.post("/alerts", json=DRIFT, headers=headers)
                self.assertEqual(r.status_code, 401)
        self.assertEqual(self.sent, [])

    def test_garbage_is_a_400_not_a_crash(self):
        for body in (b"not json", b"[1, 2]", b'{"alerts": ["x"]}'):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/alerts", content=body, headers=AUTH).status_code, 400)

    def test_alerts_that_are_not_a_list_of_objects_are_a_400_not_a_500(self):
        # {"alerts": null} raised a TypeError: a 500 with a traceback in the relay's log, while retrain-check
        # refuses the same payload as garbage
        client = TestClient(create_relay(lambda e, p: self.sent.append(e), KEYS), raise_server_exceptions=False)
        for body in (b'{"alerts": null}', b'{"alerts": 3}', b'{"alerts": "firing"}', b'{"alerts": {"a": 1}}',
                     b'{"alerts": [{"status": "firing", "labels": null}]}',
                     b'{"alerts": [{"status": "firing", "labels": {"action": "retrain"}, "annotations": 3}]}'):
            with self.subTest(body=body):
                r = client.post("/alerts", content=body, headers=AUTH)
                self.assertEqual(r.status_code, 400)
                self.assertIn("not an Alertmanager payload", r.json()["detail"])
        self.assertEqual(self.sent, [])

    def test_json_nested_too_deeply_is_a_400_not_a_500(self):
        # Python's parser gives up on deep nesting with a RecursionError, which is no ValueError: a 500 with a
        # traceback in the log, and an answer that tells Alertmanager to send the same payload again
        client = TestClient(create_relay(lambda e, p: self.sent.append(e), KEYS), raise_server_exceptions=False)
        deep = b"[" * 200_000 + b"]" * 200_000
        for body in (deep, b'{"alerts": ' + deep + b"}",
                     b'{"alerts": [{"status": "firing", "labels": {"action": "retrain", "alertname": ' + deep + b"}}]}"):
            with self.subTest(body=body[:40]):
                r = client.post("/alerts", content=body, headers=AUTH)
                self.assertEqual(r.status_code, 400)
                self.assertIn("nested too deeply", r.json()["detail"])
        self.assertEqual(self.sent, [])

    def test_an_alert_that_is_not_encodable_text_is_refused_before_anything_is_dispatched(self):
        # "\\ud800" is valid JSON but no character: the relay started a retraining run and then failed to encode its
        # own answer, so Alertmanager got a 500 for a dispatch that had happened
        client = TestClient(create_relay(lambda e, p: self.sent.append(e), KEYS), raise_server_exceptions=False)
        for alert_json in (b'{"status": "firing", "labels": {"action": "retrain", "alertname": "\\ud800"}}',
                           b'{"status": "firing", "labels": {"action": "retrain", "alertname": "A"}, '
                           b'"annotations": {"summary": "\\ud800"}}'):
            with self.subTest(alert=alert_json[-40:]):
                r = client.post("/alerts", content=b'{"alerts": [' + alert_json + b"]}", headers=AUTH)
                self.assertEqual((r.status_code, self.sent), (400, []))
        emoji = {"alerts": [{"status": "firing", "labels": {"alertname": "A", "action": "retrain"},
                             "annotations": {"summary": "\U0001f525 drift: caf\u00e9"}}]}
        self.assertTrue(client.post("/alerts", json=emoji, headers=AUTH).json()["dispatched"])

    def test_an_oversized_body_is_refused_with_or_without_a_length(self):
        from secure_mlops.relay import MAX_BODY_BYTES
        big = b"x" * (MAX_BODY_BYTES + 1)
        self.assertEqual(self.client.post("/alerts", content=big, headers=AUTH).status_code, 413)
        self.assertEqual(self.client.post("/alerts", content=iter([big]), headers=AUTH).status_code, 413)
        r = self.client.post("/alerts", content=b"{}", headers={**AUTH, "content-length": "abc"})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(self.sent, [])

    def test_forwarded_caps_the_summary(self):
        long = {"alerts": [{"status": "firing", "labels": {"alertname": "A", "action": "retrain"},
                            "annotations": {"summary": "x" * 5000}}]}
        self.assertEqual(len(forwarded(long)[0]["annotations"]["summary"]), 300)

    def test_a_failed_dispatch_is_a_502_and_does_not_start_the_cooldown(self):
        calls = []

        def flaky(event, payload):
            calls.append(event)
            if len(calls) == 1:
                raise DispatchError("GitHub could not be reached")
        client = TestClient(create_relay(flaky, KEYS, clock=self.clock))
        self.assertEqual(client.post("/alerts", json=DRIFT, headers=AUTH).status_code, 502)
        self.assertTrue(client.post("/alerts", json=DRIFT, headers=AUTH).json()["dispatched"])
        client.post("/alerts", json=DRIFT, headers=AUTH)                     # inside the cooldown
        text = client.get("/metrics").text                                    # open, like the model's /metrics
        for outcome in ("dispatched", "suppressed", "failed"):
            self.assertIn(f'smlops_relay_retrain_requests_total{{outcome="{outcome}"}} 1.0', text)

    def test_any_dispatcher_failure_releases_the_cooldown_and_is_counted(self):
        # A dispatcher that raised anything but DispatchError (an unreadable token file) left the cooldown running:
        # the next alert was suppressed for an hour, and the failure was missing from the metrics.
        calls = []

        def broken(event, payload):
            calls.append(event)
            if len(calls) == 1:
                raise FileNotFoundError("/var/run/github/token")
        client = TestClient(create_relay(broken, KEYS, clock=self.clock), raise_server_exceptions=False)
        self.assertEqual(client.post("/alerts", json=DRIFT, headers=AUTH).status_code, 502)
        self.assertTrue(client.post("/alerts", json=DRIFT, headers=AUTH).json()["dispatched"])
        self.assertIn('smlops_relay_retrain_requests_total{outcome="failed"} 1.0', client.get("/metrics").text)


class RefusedAlertTests(unittest.TestCase):
    def test_an_alert_the_relay_turns_away_is_counted_and_logged(self):
        # Alertmanager does not send a notification again after a 4xx answer. With a token the relay does not know (one of
        # the two Secrets rotated) every drift alert was answered 401, retraining never started, and the metrics stayed
        # at 0 with the relay up: neither relay alert could fire.
        client = TestClient(create_relay(lambda e, p: None, KEYS))
        counted = 'smlops_relay_retrain_requests_total{outcome="refused"}'
        self.assertIn(f"{counted} 0.0", client.get("/metrics").text)       # from the start, so increase() works
        from secure_mlops.relay import MAX_BODY_BYTES
        cases = (({"Authorization": "Bearer old"}, b"{}", 401), (AUTH, b"not json", 400),
                 (AUTH, b"[" * 200_000 + b"]" * 200_000, 400), (AUTH, b"x" * (MAX_BODY_BYTES + 1), 413),
                 (AUTH, iter([b"x" * (MAX_BODY_BYTES + 1)]), 413))
        for n, (headers, body, status) in enumerate(cases, 1):
            with self.subTest(status=status, n=n), self.assertLogs("smlops.relay", "WARNING") as logs:
                self.assertEqual(client.post("/alerts", content=body, headers=headers).status_code, status)
                self.assertIn(f"{counted} {n}.0", client.get("/metrics").text)
                self.assertIn(f'"status": {status}', logs.output[0])
        for harmless in ({"alerts": []}, {"alerts": [alert("TicketRouterSlow", severity="warning")]}):
            self.assertEqual(client.post("/alerts", json=harmless, headers=AUTH).status_code, 200)
        self.assertIn(f"{counted} {len(cases)}.0", client.get("/metrics").text)


class SlowDispatchTests(unittest.TestCase):
    def test_the_relay_answers_its_probe_and_scrape_while_a_dispatch_waits_for_github(self):
        # The dispatch, up to 10 seconds of waiting, ran on the server's only event loop: meanwhile /healthz and
        # /metrics went unanswered, so a slow GitHub made the relay look down. A second alert still waits its turn: a
        # dispatch in progress may fail, and then the second one must start the run, not be dropped as a repeat.
        waiting, release, sent = threading.Event(), threading.Event(), []

        def slow_then_failing(event, payload):
            sent.append(event)
            if len(sent) == 1:
                waiting.set()
                release.wait(20)
                raise DispatchError("GitHub could not be reached")
        app = create_relay(slow_then_failing, KEYS)
        with TestClient(app) as client, ThreadPoolExecutor(3) as pool:
            try:
                first = pool.submit(client.post, "/alerts", json=DRIFT, headers=AUTH)
                self.assertTrue(waiting.wait(10))
                second = pool.submit(client.post, "/alerts", json=DRIFT, headers=AUTH)
                probe = pool.submit(client.get, "/healthz")
                try:
                    self.assertEqual(probe.result(timeout=5).status_code, 200)
                except TimeoutError:
                    self.fail("/healthz was not answered while a dispatch was in progress")
                self.assertFalse(second.done())
            finally:
                release.set()
            self.assertEqual(first.result(10).status_code, 502)
            self.assertTrue(second.result(10).json()["dispatched"])
        self.assertEqual(len(sent), 2)


class FakeGitHub(BaseHTTPRequestHandler):
    status = 204
    received: list = []

    def do_POST(self):                                  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeGitHub.received.append((self.path, self.headers["Authorization"], body))
        self.send_response(FakeGitHub.status)
        self.end_headers()

    def log_message(self, *args):
        pass


class Hangup(BaseHTTPRequestHandler):
    def do_POST(self):                                  # noqa: N802
        self.close_connection = True                    # read the request, answer nothing

    def log_message(self, *args):
        pass


class GitHubDispatcherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeGitHub)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.api = f"http://127.0.0.1:{cls.server.server_port}"
        cls.dir = tempfile.TemporaryDirectory()
        cls.token = Path(cls.dir.name, "token")
        cls.token.write_text("ghp_test\n")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.dir.cleanup()

    def setUp(self):
        FakeGitHub.received, FakeGitHub.status = [], 204

    def test_posts_the_dispatch_with_the_token_from_the_file(self):
        github_dispatcher("sunilmehta-si/kubernetes-secure-mlops-pipeline", self.token, api=self.api)(
            EVENT_TYPE, {"alerts": []})
        ((path, auth, body),) = FakeGitHub.received
        self.assertEqual(path, "/repos/sunilmehta-si/kubernetes-secure-mlops-pipeline/dispatches")
        self.assertEqual(auth, "Bearer ghp_test")
        self.assertEqual(body, {"event_type": "drift-alert", "client_payload": {"alerts": []}})

    def test_a_dropped_connection_is_a_dispatch_error(self):
        server = HTTPServer(("127.0.0.1", 0), Hangup)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with self.assertRaisesRegex(DispatchError, "could not be reached"):
                github_dispatcher("a/b", self.token, api=f"http://127.0.0.1:{server.server_port}", timeout=5)(
                    EVENT_TYPE, {})
        finally:
            server.shutdown()
            server.server_close()

    def test_refusals_and_bad_repositories_are_errors(self):
        FakeGitHub.status = 404
        with self.assertRaisesRegex(DispatchError, "HTTP 404"):
            github_dispatcher("a/b", self.token, api=self.api)(EVENT_TYPE, {})
        with self.assertRaisesRegex(DispatchError, "could not be reached"):
            github_dispatcher("a/b", self.token, api="http://127.0.0.1:9", timeout=2)(EVENT_TYPE, {})
        sent = len(FakeGitHub.received)
        with self.assertRaisesRegex(DispatchError, "token could not be read"):
            github_dispatcher("a/b", Path(self.dir.name, "missing"), api=self.api)(EVENT_TYPE, {})
        empty = Path(self.dir.name, "empty")
        empty.write_text("\n")
        with self.assertRaisesRegex(DispatchError, "token file is empty"):
            github_dispatcher("a/b", empty, api=self.api)(EVENT_TYPE, {})
        self.assertEqual(len(FakeGitHub.received), sent)                    # nothing sent without a token
        with self.assertRaisesRegex(ValueError, "owner/name"):
            github_dispatcher("a/b/../c", self.token)

    def test_a_token_file_that_is_not_one_token_is_refused_without_showing_it(self):
        # http.client refuses a header holding a line break and quotes the whole header in its error, which the relay
        # logs: a Secret with a second line in it wrote the GitHub token to the relay's log at every alert
        secret = "ghp_" + "s" * 12
        for content in (f"{secret}\n# rotated in June\n", f"{secret} {secret}", f"{secret}\u2019"):
            with self.subTest(content=content[16:]):
                path = Path(self.dir.name, "malformed")
                path.write_text(content, encoding="utf-8")
                dispatch = github_dispatcher("a/b", path, api=self.api)
                with self.assertRaisesRegex(DispatchError, "not one GitHub token"):
                    dispatch(EVENT_TYPE, {})
                with self.assertLogs("smlops.relay", "ERROR") as logs:
                    r = TestClient(create_relay(dispatch, KEYS)).post("/alerts", json=DRIFT, headers=AUTH)
                self.assertEqual(r.status_code, 502)
                self.assertFalse(secret in "".join(logs.output) + r.text, "the token is in the log")
        self.assertEqual(FakeGitHub.received, [])

    def test_a_repository_with_a_dot_segment_or_a_trailing_newline_is_refused_at_start(self):
        # REPO.match let "a/b\n" through ($ matches before a final newline) and "a/.." or "../b" made the dispatch
        # URL climb out of /repos/<owner>/<name>/
        for repo in ("a/b\n", "a/..", "../b", "./b", "a/."):
            with self.subTest(repo=repo), self.assertRaisesRegex(ValueError, "owner/name"):
                github_dispatcher(repo, self.token)
        github_dispatcher("a.b/c..d", self.token)                    # dots inside a name are fine


if __name__ == "__main__":
    unittest.main()
