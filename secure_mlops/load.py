"""Load the endpoint the way clients do and hold it to the serving objectives (configs/serving.yaml).

A fixed number of prediction requests, sent concurrently with the client's API key, each timed end to end.
The report gives p50/p95/p99 latency, throughput and the error rate, and the verdict compares p95 and the error
rate with the objectives. A run can be paced (`rate`, requests a second) to stay inside the client's ticket
budget: a throttled request (429) means the run measured the rate limiter and not the server, so the verdict
refuses it instead of passing it (the first cluster run of the drill was 77% 429s and still looked green). So does
any other refusal, a redirect, and a 200 that carries no predictions (a sign-in page): a wrong key, model name or
address would otherwise pass as a fast, error-free server. Prometheus measures the same latencies from inside the
server; the cluster drill checks that the two views agree, so neither the client nor the server can hide a slow path.
"""
from __future__ import annotations

import math
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from pathlib import Path

import requests

from . import yamlfile

TICKETS = ("please refund the $40 charge from last week", "my parcel never arrived",
           "I cannot log in to my account since the update", "the app crashes when I open settings",
           "someone used my card without my permission")


class LoadError(ValueError):
    pass


@dataclass(frozen=True)
class ServingObjectives:
    p95_ms: float = 250.0
    max_error_rate: float = 0.01
    min_requests: int = 200


def load_objectives(path: str | Path) -> ServingObjectives:
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:       # a ValueError, which smlops load would print as a traceback
        raise LoadError(f"{path}: not UTF-8 text (byte {exc.start}); expected YAML serving objectives") from None
    data = yamlfile.parse(text, str(path), LoadError)
    if data is None:                        # an empty file: the defaults; 0, false or [] are refused below
        data = {}
    if not isinstance(data, dict):
        raise LoadError(f"{path}: expected a mapping of serving objectives")
    unknown = sorted(str(k) for k in set(data) - {f.name for f in fields(ServingObjectives)})
    if unknown:
        raise LoadError(f"{path}: unknown serving objective(s) {', '.join(unknown)}")

    def number(name: str) -> bool:
        value = data.get(name, 0.0)
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    # A wrong value would not stop the run, only make the verdict meaningless: p95_ms: .nan or "fast" fails every
    # run (or crashes the comparison), max_error_rate: 1.5 passes every run, min_requests: 0 judges a single request.
    if not number("p95_ms") or data.get("p95_ms", 1) <= 0:
        raise LoadError(f"{path}: p95_ms must be a number of milliseconds above 0")
    if not number("max_error_rate") or not 0 <= data.get("max_error_rate", 0) <= 1:
        raise LoadError(f"{path}: max_error_rate must be a share between 0 and 1")
    requests_needed = data.get("min_requests", 1)
    if not isinstance(requests_needed, int) or isinstance(requests_needed, bool) or requests_needed < 1:
        raise LoadError(f"{path}: min_requests must be a whole number of at least 1")
    return ServingObjectives(**data)


def percentile(ordered: list[float], p: float) -> float:
    """Nearest rank: the smallest value with at least p% of the values at or below it."""
    return ordered[max(0, math.ceil(p * len(ordered) / 100) - 1)]


def _one(session: requests.Session, url: str, headers: dict, body: dict, timeout: float) -> tuple[float, int]:
    """(seconds, status); status 0 means no answer at all. LoadError if the answer shows the URL is not a model's."""
    started = time.perf_counter()
    try:
        # a redirect is an answer, not followed: a 302 turns the POST into a GET, and the page it leads to is no model
        response = session.post(url, json=body, headers=headers, timeout=timeout, allow_redirects=False)
        status = response.status_code
    except requests.RequestException:
        return time.perf_counter() - started, 0
    seconds = time.perf_counter() - started
    if status == 200 and not _predicted(response, len(body["instances"])):
        raise LoadError(f"{url} answered 200 without {len(body['instances'])} predictions: it is not the model's "
                        "address; give the :predict URL of the server itself")
    return seconds, status


def _predicted(response: requests.Response, tickets: int) -> bool:
    """Whether an answer is the server's: one prediction for each ticket."""
    try:
        predictions = response.json()["predictions"]
    except (ValueError, KeyError, TypeError, RecursionError):      # not JSON, or JSON of another service
        return False
    return isinstance(predictions, list) and len(predictions) == tickets


def run(url: str, api_key: str, requests_total: int, concurrency: int, tickets_per_request: int = 2,
        timeout: float = 10.0, rate: float | None = None) -> dict:
    """Send requests_total predictions with `concurrency` workers, at most `rate` a second if given; returns
    the measurements. A 200 that holds no predictions ends the run with a LoadError: something else answers there."""
    if requests_total < 1 or concurrency < 1 or not 1 <= tickets_per_request <= 64:
        raise LoadError("requests and concurrency must be positive, tickets per request between 1 and 64")
    if rate is not None and not (math.isfinite(rate) and rate > 0):
        raise LoadError("rate must be positive (requests a second), or left unset to go as fast as the workers go")
    if not api_key.isascii():       # http.client cannot send it, or sends bytes no key hashes to
        raise LoadError("the API key holds a character no key has (a curly quote from a paste?); give the client's key")
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    bodies = [{"instances": [{"text": TICKETS[(i + j) % len(TICKETS)]} for j in range(tickets_per_request)]}
              for i in range(requests_total)]
    started = time.perf_counter()

    def paced(i: int) -> tuple[float, int]:
        if rate:                                       # request i is due i/rate seconds after the start
            time.sleep(max(0.0, started + i / rate - time.perf_counter()))
        return _one(session, url, headers, bodies[i], timeout)
    with requests.Session() as session, ThreadPoolExecutor(max_workers=concurrency) as pool:
        # one kept connection per worker: requests keeps 10 by default, and a worker beyond them would open and
        # throw away a connection for every request, timing a setup a long-lived client does not pay
        adapter = requests.adapters.HTTPAdapter(pool_maxsize=concurrency)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        results = list(pool.map(paced, range(requests_total)))
    elapsed = time.perf_counter() - started
    latencies = sorted(seconds * 1000 for seconds, _ in results)
    statuses = [status for _, status in results]
    errors = sum(1 for s in statuses if s == 0 or s >= 500)

    def pct(p: float) -> float:
        return round(percentile(latencies, p), 1)
    return {"requests": requests_total, "concurrency": concurrency, "tickets_per_request": tickets_per_request,
            "rate": rate,
            "seconds": round(elapsed, 2), "requests_per_second": round(requests_total / elapsed, 1),
            "latency_ms": {"p50": pct(50), "p95": pct(95), "p99": pct(99), "max": round(latencies[-1], 1),
                           "mean": round(statistics.fmean(latencies), 1)},
            "p95_ms_unrounded": percentile(latencies, 95),      # what judge() compares; latency_ms is for reading
            "errors": errors, "error_rate": round(errors / requests_total, 4),
            "status_counts": {str(s): statuses.count(s) for s in sorted(set(statuses))}}


def judge(report: dict, objectives: ServingObjectives) -> dict:
    """{passed, checks: [{name, value, limit, passed}]} against the objectives."""
    if report["requests"] < objectives.min_requests:
        raise LoadError(f"{report['requests']} requests are too few to judge; the objectives need "
                        f"{objectives.min_requests}")
    throttled = report.get("status_counts", {}).get("429", 0)
    if throttled:
        raise LoadError(f"{throttled} of {report['requests']} requests were throttled (429): the run measured the "
                        "client's ticket budget, not the server; pace it with a rate the budget allows")
    refused = {s: n for s, n in report.get("status_counts", {}).items() if s.startswith("4") and s != "429"}
    if refused:
        raise LoadError(f"{sum(refused.values())} of {report['requests']} requests were refused ("
                        + ", ".join(f"{n}x {s}" for s, n in sorted(refused.items())) + "): the run measured how the "
                        "server turns a request away, not how it answers one; check the key, the model name and the "
                        "body")
    redirected = {s: n for s, n in report.get("status_counts", {}).items() if s.startswith("3")}
    if redirected:
        raise LoadError(f"{sum(redirected.values())} of {report['requests']} requests were redirected ("
                        + ", ".join(f"{n}x {s}" for s, n in sorted(redirected.items())) + "): the URL is not the "
                        "model's own; give the address the server answers at, with its scheme")
    p95 = report.get("p95_ms_unrounded", report["latency_ms"]["p95"])    # judged unrounded, as the error rate is
    checks = [{"name": "p95 latency (ms)", "value": report["latency_ms"]["p95"], "limit": objectives.p95_ms,
               "passed": p95 <= objectives.p95_ms},
              {"name": "error rate", "value": report["error_rate"], "limit": objectives.max_error_rate,
               # judged on the count: the reported rate is rounded, and 101 errors in 10,050 requests show as 0.01
               "passed": report.get("errors", report["error_rate"] * report["requests"]) / report["requests"]
               <= objectives.max_error_rate}]
    return {"passed": all(c["passed"] for c in checks), "checks": checks}


def markdown(report: dict, verdict: dict) -> str:
    lines = [f"## Load: {report['requests']} requests, {report['concurrency']} at a time, "
             f"{report['tickets_per_request']} tickets each"
             + (f", paced at {report['rate']:g} a second" if report.get("rate") else "") + f", {report['seconds']} s "
             f"({report['requests_per_second']} req/s) **{'passed' if verdict['passed'] else 'failed'}**", "",
             "| Check | Value | Limit | Result |", "|---|---|---|---|"]
    for c in verdict["checks"]:
        lines.append(f"| {c['name']} | {c['value']} | <= {c['limit']} | {'pass' if c['passed'] else '**FAIL**'} |")
    lat = report["latency_ms"]
    lines += ["", f"Latency ms: p50 {lat['p50']}, p95 {lat['p95']}, p99 {lat['p99']}, max {lat['max']}, "
                  f"mean {lat['mean']}. Status codes: "
                  + ", ".join(f"{k}: {v}" for k, v in report["status_counts"].items())]
    return "\n".join(lines) + "\n"
