import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from secure_mlops.load import LoadError, ServingObjectives, judge, load_objectives, markdown, run

ROOT = Path(__file__).resolve().parents[1]


class FakeEndpoint(BaseHTTPRequestHandler):
    slow_every = 0          # every nth request sleeps 50 ms
    fail_every = 0          # every nth request answers 500
    throttle_every = 0      # every nth request answers 429, as the server's ticket budget does
    seen = 0
    lock = threading.Lock()

    def do_POST(self):                                   # noqa: N802
        n = int(self.headers["Content-Length"])
        body = json.loads(self.rfile.read(n))
        with FakeEndpoint.lock:
            FakeEndpoint.seen += 1
            i = FakeEndpoint.seen
        if self.headers.get("Authorization") != "Bearer smk_test":
            return self._answer(401, {"detail": "a valid API key is required"})
        if FakeEndpoint.slow_every and i % FakeEndpoint.slow_every == 0:
            time.sleep(0.05)
        if FakeEndpoint.fail_every and i % FakeEndpoint.fail_every == 0:
            return self._answer(500, {"detail": "boom"})
        if FakeEndpoint.throttle_every and i % FakeEndpoint.throttle_every == 0:
            return self._answer(429, {"detail": "rate limit reached"})
        self._answer(200, {"predictions": [{"team": "billing", "confidence": 0.9} for _ in body["instances"]]})

    def _answer(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class RoomyServer(ThreadingHTTPServer):
    """The default listen backlog is 5. Workers that connect together on a busy machine overflow it, the connection is
    dropped and the client records status 0: the healthy-endpoint test failed that way once in a full run."""
    request_queue_size = 128
    daemon_threads = True


class LoadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = RoomyServer(("127.0.0.1", 0), FakeEndpoint)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/v1/models/ticket-router:predict"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        FakeEndpoint.slow_every = FakeEndpoint.fail_every = FakeEndpoint.throttle_every = FakeEndpoint.seen = 0

    def test_a_burst_wider_than_the_default_backlog_is_all_answered(self):
        report = run(self.url, "smk_test", requests_total=400, concurrency=48)
        self.assertEqual((report["requests"], report["errors"], report["status_counts"]), (400, 0, {"200": 400}))

    def test_measures_every_request_and_passes_a_healthy_endpoint(self):
        report = run(self.url, "smk_test", requests_total=60, concurrency=6)
        self.assertEqual((report["requests"], report["errors"], report["status_counts"]), (60, 0, {"200": 60}))
        self.assertLessEqual(report["latency_ms"]["p50"], report["latency_ms"]["p95"])
        self.assertLessEqual(report["latency_ms"]["p95"], report["latency_ms"]["max"])
        verdict = judge(report, ServingObjectives(p95_ms=5000, max_error_rate=0.0, min_requests=50))
        self.assertTrue(verdict["passed"])
        self.assertIn("**passed**", markdown(report, verdict))

    def test_errors_and_slow_tails_fail_the_objectives(self):
        FakeEndpoint.fail_every = 10                      # 10% errors
        FakeEndpoint.slow_every = 7                       # a slow tail above a tight p95
        report = run(self.url, "smk_test", requests_total=50, concurrency=5)
        self.assertEqual(report["status_counts"]["500"], 5)
        verdict = judge(report, ServingObjectives(p95_ms=20, max_error_rate=0.01, min_requests=50))
        self.assertFalse(verdict["passed"])
        self.assertEqual([c["passed"] for c in verdict["checks"]], [False, False])
        self.assertIn("**FAIL**", markdown(report, verdict))

    def test_a_wrong_key_is_refused_not_passed_and_a_dead_endpoint_counts_as_no_answer(self):
        report = run(self.url, "wrong", requests_total=5, concurrency=1)
        self.assertEqual(report["status_counts"], {"401": 5})
        self.assertEqual(report["errors"], 0)             # a 401 is the client's fault, not the server's
        with self.assertRaisesRegex(LoadError, r"5 of 5 requests were refused \(5x 401\)"):
            judge(report, ServingObjectives(min_requests=5))   # and a run of them proves nothing about the server
        dead = run("http://127.0.0.1:9/v1/models/x:predict", "smk_test", requests_total=3, concurrency=1,
                   timeout=1)
        self.assertEqual((dead["errors"], dead["status_counts"]), (3, {"0": 3}))

    def test_a_redirected_run_is_refused_not_judged_on_the_page_it_leads_to(self):
        # requests follows a 302 by turning the POST into a GET: a login page or a proxy's landing page answered 200 to
        # every request, and the run passed as a fast, error-free model that was never asked anything
        class Redirect(FakeEndpoint):
            def do_POST(self):                           # noqa: N802
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self):                            # noqa: N802
                self._answer(200, {"page": "please sign in"})
        server = RoomyServer(("127.0.0.1", 0), Redirect)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        report = run(f"http://127.0.0.1:{server.server_port}/predict", "smk_test", requests_total=6, concurrency=2)
        self.assertEqual(report["status_counts"], {"302": 6})
        with self.assertRaisesRegex(LoadError, r"6 of 6 requests were redirected \(6x 302\)"):
            judge(report, ServingObjectives(min_requests=5))

    def test_a_200_that_is_no_prediction_is_refused_not_timed_as_one(self):
        # A wrong address does not always refuse or redirect: a gateway's sign-in page or another service answers 200 to
        # any POST, and the run passed as a fast, error-free model that was never asked anything
        class Page(FakeEndpoint):
            body = b""

            def do_POST(self):                           # noqa: N802
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Length", str(len(Page.body)))
                self.end_headers()
                self.wfile.write(Page.body)
        server = RoomyServer(("127.0.0.1", 0), Page)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/predict"
        for body in (b"<html>please sign in</html>", b"", b"[]", b'{"status": "ok"}', b'{"predictions": null}',
                     b'{"predictions": [{"team": "billing"}]}', b"[" * 200_000, b"\xff\xfe"):        # one for two tickets
            Page.body = body
            with self.subTest(body=body[:30]), self.assertRaisesRegex(LoadError, "200 without 2 predictions"):
                run(url, "smk_test", requests_total=6, concurrency=2)
        Page.body = b'{"predictions": [{"team": "billing"}, {"team": "shipping"}]}'
        self.assertEqual(run(url, "smk_test", requests_total=6, concurrency=2)["status_counts"], {"200": 6})

    def test_a_key_no_header_can_carry_is_refused_before_any_request(self):
        # a key pasted with a curly quote ended the run in a UnicodeEncodeError traceback from http.client
        for key in ("smk_\u2018test", "smk_te\u015bt"):
            with self.subTest(key=key), self.assertRaisesRegex(LoadError, "API key"):
                run(self.url, key, requests_total=3, concurrency=1)
        self.assertEqual(FakeEndpoint.seen, 0)

    def test_too_few_requests_are_not_judged_and_the_committed_objectives_load(self):
        objectives = load_objectives(ROOT / "configs/serving.yaml")
        self.assertEqual(objectives, ServingObjectives())
        with self.assertRaisesRegex(LoadError, "too few to judge"):
            judge({"requests": 10, "latency_ms": {"p95": 1}, "error_rate": 0}, objectives)
        with tempfile.TemporaryDirectory() as d:
            Path(d, "s.yaml").write_text("p95_ms: 100\nlatency_budget: 1\n")
            with self.assertRaisesRegex(LoadError, "unknown serving objective"):
                load_objectives(Path(d, "s.yaml"))
        with self.assertRaises(LoadError):
            run(self.url, "k", requests_total=0, concurrency=1)

    def test_a_throttled_run_is_refused_not_passed(self):
        FakeEndpoint.throttle_every = 2
        report = run(self.url, "smk_test", requests_total=20, concurrency=4)
        self.assertEqual((report["status_counts"]["429"], report["errors"]), (10, 0))   # not errors, not a pass
        with self.assertRaisesRegex(LoadError, "10 of 20 requests were throttled"):
            judge(report, ServingObjectives(min_requests=10))

    def test_percentiles_are_nearest_rank(self):
        from secure_mlops.load import percentile
        values = [float(v) for v in range(1, 301)]                 # the drill's 300 requests
        self.assertEqual((percentile(values, 50), percentile(values, 95), percentile(values, 99)), (150, 285, 297))
        self.assertEqual((percentile(values[:20], 95), percentile(values[:6], 50), percentile([7.0], 99)), (19, 3, 7))
        self.assertEqual(percentile(values[:199], 95), 190)       # 189.05 ranks up to the 190th

    def test_pacing_spreads_the_run_over_time(self):
        started = time.perf_counter()
        report = run(self.url, "smk_test", requests_total=10, concurrency=4, rate=50)
        self.assertGreaterEqual(time.perf_counter() - started, 0.18)          # 10 requests at 50/s
        self.assertEqual(report["rate"], 50)
        self.assertIn("paced at 50 a second", markdown(report, judge(report, ServingObjectives(min_requests=10))))
        with self.assertRaisesRegex(LoadError, "rate must be positive"):
            run(self.url, "smk_test", requests_total=5, concurrency=1, rate=0)

    def test_bounds_are_checked_before_any_request_is_sent(self):
        for kwargs in ({"concurrency": 0}, {"tickets_per_request": 0}, {"tickets_per_request": 65}):
            with self.subTest(**kwargs), self.assertRaisesRegex(LoadError, "between 1 and 64"):
                run("http://127.0.0.1:9/never-reached", "k", requests_total=5, **{"concurrency": 1, **kwargs})

    def test_more_workers_than_ten_keep_their_connections(self):
        # requests' default pool keeps 10 connections; with more workers, every request beyond them opened a new
        # connection and threw it away, so the run timed connection setup the way no long-lived client pays it
        class KeepAlive(FakeEndpoint):
            protocol_version = "HTTP/1.1"
            connections = 0

            def setup(self):
                with FakeEndpoint.lock:
                    KeepAlive.connections += 1
                super().setup()
        FakeEndpoint.slow_every = 1                       # 50 ms each, so all sixteen are in flight together
        server = RoomyServer(("127.0.0.1", 0), KeepAlive)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1/models/ticket-router:predict"
            report = run(url, "smk_test", requests_total=160, concurrency=16)
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(report["status_counts"], {"200": 160})
        self.assertLessEqual(KeepAlive.connections, 16, f"{KeepAlive.connections} connections for 16 workers")


class ObjectivesTests(unittest.TestCase):
    def test_objectives_of_the_wrong_type_or_range_are_refused(self):
        for text in ("250\n", "p95_ms: fast\n", "p95_ms: 0\n", "p95_ms: .nan\n", "p95_ms: .inf\n", "p95_ms: true\n",
                     "max_error_rate: -0.1\n", "max_error_rate: 1.5\n", "max_error_rate: .nan\n",
                     "min_requests: 0\n", "min_requests: 2.5\n", "min_requests: '200'\n"):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as d:
                Path(d, "s.yaml").write_text(text)
                with self.assertRaisesRegex(LoadError, "s.yaml: "):
                    load_objectives(Path(d, "s.yaml"))


    def test_a_rate_that_is_not_a_finite_number_is_refused(self):
        # --rate nan or inf parses as a float; the run would go unpaced while its report says otherwise
        for rate in (float("nan"), float("inf")):
            with self.subTest(rate=rate), self.assertRaisesRegex(LoadError, "rate must be positive"):
                run("http://127.0.0.1:9/never-reached", "k", requests_total=1, concurrency=1, rate=rate)


    def test_a_file_that_is_not_yaml_is_a_load_error(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "s.yaml").write_text("p95_ms: [250\n")
            with self.assertRaisesRegex(LoadError, "s.yaml: "):
                load_objectives(Path(d, "s.yaml"))


    def test_an_error_rate_just_over_the_objective_is_not_rounded_into_a_pass(self):
        report = {"requests": 10050, "errors": 101, "error_rate": round(101 / 10050, 4),    # 1.005%, shown as 0.01
                  "latency_ms": {"p95": 10.0}, "status_counts": {"200": 9949, "500": 101}}
        verdict = judge(report, ServingObjectives())
        self.assertFalse(verdict["passed"])
        self.assertEqual(verdict["checks"][1]["value"], 0.01)          # still shown rounded

    def test_a_p95_just_over_the_objective_is_not_rounded_into_a_pass(self):
        # p95 was judged on the value rounded to 0.1 ms, so 250.04 ms showed as 250.0 and passed a 250 ms objective
        from unittest import mock
        with mock.patch("secure_mlops.load._one", return_value=(0.25004, 200)):
            report = run("http://127.0.0.1:9/never-reached", "k", requests_total=200, concurrency=4)
        self.assertEqual(report["latency_ms"]["p95"], 250.0)                 # still shown rounded
        verdict = judge(report, ServingObjectives())
        self.assertFalse(verdict["checks"][0]["passed"])
        self.assertFalse(verdict["passed"])


class ObjectivesRepeatTests(unittest.TestCase):
    def test_an_objective_set_twice_is_refused(self):
        import tempfile
        from secure_mlops.load import LoadError, load_objectives
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "serving.yaml"
            p.write_text("p95_ms: 250\nmax_error_rate: 0.01\np95_ms: 5000\n")     # reviewed at 250, run at 5000
            with self.assertRaisesRegex(LoadError, "p95_ms is set twice; keep one"):
                load_objectives(p)


class ObjectivesFileTests(unittest.TestCase):
    def test_an_objectives_file_that_is_not_utf8_is_a_load_error(self):
        # read_text raised UnicodeDecodeError, which smlops load does not catch: a traceback instead of a message
        with tempfile.TemporaryDirectory() as d:
            Path(d, "s.yaml").write_bytes(b"p95_ms: 250\n# \xff\xfe\n")
            with self.assertRaisesRegex(LoadError, r"s.yaml: not UTF-8 text \(byte 14\)"):
                load_objectives(Path(d, "s.yaml"))

    def test_an_objectives_file_that_is_a_scalar_or_a_list_is_refused_not_read_as_the_defaults(self):
        # `250` was refused as not a mapping, but `0`, `false`, `''` and `[]` count as empty and were read as no
        # objectives set: every run was then judged against the defaults
        for text in ("0\n", "false\n", "''\n", "[]\n"):
            with self.subTest(text=text), tempfile.TemporaryDirectory() as d:
                Path(d, "s.yaml").write_text(text)
                with self.assertRaisesRegex(LoadError, "s.yaml: expected a mapping of serving objectives"):
                    load_objectives(Path(d, "s.yaml"))
        with tempfile.TemporaryDirectory() as d:
            for text in ("", "# nothing set\n", "{}\n"):         # no objectives set: the defaults, as before
                Path(d, "s.yaml").write_text(text)
                self.assertEqual(load_objectives(Path(d, "s.yaml")), ServingObjectives())


if __name__ == "__main__":
    unittest.main()
