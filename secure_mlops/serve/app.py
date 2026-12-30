"""The HTTP server, speaking KServe's v1 inference protocol, so KServe can run it as a custom predictor.

    GET  /healthz                      liveness
    GET  /metrics                      Prometheus: requests, latency, teams, model identity and live drift
    GET  /v1/models/{name}             readiness and identity of the model being served
    POST /v1/models/{name}:predict     {"instances": [{"text": "..."}]} -> {"predictions": [{"team", "confidence"}]}
    POST /v1/models/{name}:feedback    {"request_id": "...", "teams": ["..."]}: the teams agents confirmed, in order

The app is built around an already verified ServedModel, so it cannot exist without one. Every response names the
model version and the digest of the signed files that produced it.
"""
from __future__ import annotations

import json
import logging
import math
import re
import time
import uuid
from collections import Counter

import pandas as pd
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter as Metric, Gauge, Histogram, generate_latest
from prometheus_client.core import GaugeMetricFamily
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .auth import authenticate
from .bundle import ServedModel
from .feedback import FeedbackError, LiveAccuracy, PredictionLog
from .live_drift import LiveDrift, model_vocabulary
from .ratelimit import TicketLimiter


# Limits on what a caller can send (threat T9): bounded work per request, nothing the model was not built for.
MAX_INSTANCES = 64
MAX_TEXT = 2000
MAX_BODY_BYTES = 256 * 1024
# One JSON line per prediction or feedback request that presented a key: which model answered, for whom, how fast, or
# with which status it was refused. Never the ticket text.
AUDIT = logging.getLogger("smlops.audit")
REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class Instance(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MAX_TEXT)


class PredictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instances: list[Instance] = Field(min_length=1, max_length=MAX_INSTANCES)


class FeedbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(pattern=REQUEST_ID.pattern)
    teams: list[str] = Field(min_length=1, max_length=MAX_INSTANCES)


def _finite(value):
    """NaN and infinities as strings: Python's parser takes them in a request, but they are not JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    return value


class _AsciiJSON(JSONResponse):
    """JSON escaped to ASCII. A caller's JSON may hold a lone surrogate ("\\ud800"), which a refusal echoing it back
    could not encode as UTF-8: the refusal itself failed with a 500. It may also hold NaN or Infinity, which echoed
    back bare made a body no strict JSON parser reads."""

    def render(self, content) -> bytes:
        return json.dumps(_finite(content), separators=(",", ":"), allow_nan=False).encode()


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header[:7].lower() == "bearer " else None


class _DriftGauges:
    """Exports the live drift window at scrape time; a value not yet known (too few tickets) is left out, not 0."""
    GAUGES = {"tickets": ("smlops_live_window_tickets", "Tickets in the live drift window"),
              "psi_predicted_team": ("smlops_live_psi_predicted_team", "PSI of predicted teams against training"),
              "new_word_rate": ("smlops_live_new_word_rate", "Share of words the model's vectorizer does not know"),
              "new_word_ratio": ("smlops_live_new_word_ratio", "New-word rate as a multiple of the model's baseline")}

    def __init__(self, drift: LiveDrift):
        self.drift = drift

    def collect(self):
        for key, value in self.drift.snapshot().items():
            if value is not None:
                name, doc = self.GAUGES[key]
                yield GaugeMetricFamily(name, doc, value=value)


class _AccuracyGauges:
    """Live accuracy from agents' feedback, at scrape time; unknown values (too few labels) are left out."""
    GAUGES = {"labelled": ("smlops_live_labelled_tickets", "Tickets with an agent-confirmed team in the window"),
              "accuracy": ("smlops_live_accuracy", "Share of labelled tickets the model routed correctly"),
              "accuracy_drop": ("smlops_live_accuracy_drop", "Held-out accuracy minus live accuracy")}

    def __init__(self, accuracy: LiveAccuracy):
        self.accuracy = accuracy

    def collect(self):
        for key, value in self.accuracy.snapshot().items():
            if value is not None:
                name, doc = self.GAUGES[key]
                yield GaugeMetricFamily(name, doc, value=value)
        recall = self.accuracy.recall_by_team()
        if recall:
            family = GaugeMetricFamily("smlops_live_recall", "Share of agent-confirmed tickets per team the model "
                                       "routed to that team", labels=["team"])
            for team, value in recall.items():
                family.add_metric([team], value)
            yield family


def default_drift(served: ServedModel) -> LiveDrift:
    reference = served.reference or {}
    return LiveDrift(reference.get("teams"), model_vocabulary(served.model),
                     baseline_new_word_rate=reference.get("new_word_rate"))


def create_app(served: ServedModel, api_keys: dict[str, str], limiter: TicketLimiter | None = None,
               drift: LiveDrift | None = None, predictions: PredictionLog | None = None,
               accuracy: LiveAccuracy | None = None) -> FastAPI:
    """api_keys: {sha256 of key: client id}; every prediction must present one of the keys. limiter: tickets per
    client; defaults to TicketLimiter() (600 per minute, bursts of 120). drift: the live drift window; defaults to
    one built from the model's signed reference profile. predictions and accuracy: the log feedback confirms
    against, and the live accuracy window measured against the profile's held-out accuracy."""
    limiter = limiter or TicketLimiter()
    drift = drift or default_drift(served)
    predictions = predictions or PredictionLog()
    accuracy = accuracy or LiveAccuracy((served.reference or {}).get("accuracy"))
    app = FastAPI(title=f"{served.name} v{served.version}", docs_url=None, redoc_url=None, openapi_url=None)
    metrics = CollectorRegistry()           # per app: what Prometheus scrapes from /metrics
    requests = Metric("smlops_predict_requests", "Prediction requests by HTTP status", ["status"], registry=metrics)
    tickets = Metric("smlops_tickets_routed", "Tickets routed, by predicted team", ["team"], registry=metrics)
    latency = Histogram("smlops_predict_latency_seconds", "Time to answer a prediction, refused requests left out",
                        registry=metrics,
                        buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5))
    Gauge("smlops_model_info", "The model being served (always 1)", ["name", "version", "digest"],
          registry=metrics).labels(served.name, served.version, served.digest).set(1)
    metrics.register(_DriftGauges(drift))
    metrics.register(_AccuracyGauges(accuracy))
    feedback_requests = Metric("smlops_feedback_requests", "Feedback requests by outcome", ["outcome"],
                               registry=metrics)
    for outcome in ("counted", "unknown-team", "other-client", "unknown-request", "repeated", "wrong-count",
                    "rate-limited", "no-key", "too-large", "invalid", "unknown-model", "error"):
        feedback_requests.labels(outcome)            # exported as 0 from the start, so "no feedback" can alert

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        """Refuse oversized bodies before parsing them; a missing or false Content-Length is checked on the body.
        A caller without a key is refused before its body is parsed or validated, so it learns nothing about the
        request format: not even whether its JSON was well formed."""
        predicting = request.url.path.endswith(":predict")
        feeding = request.method == "POST" and request.url.path.endswith(":feedback")

        keyed = request.method == "POST" and request.url.path.endswith((":predict", ":feedback"))
        client = request.state.client = authenticate(api_keys, _bearer(request)) if keyed else None

        def audit_refusal(status: int) -> None:
            """Name the client of a request that got no answer: who is over its budget, or confirms tickets it never
            sent, can only be read here. A request without a valid key has no client to name."""
            if client is not None:
                AUDIT.info(json.dumps({"event": "refused", "request": "feedback" if feeding else "predict",
                                       "status": status, "client": client, "model": served.name,
                                       "version": served.version, "digest": served.digest}, sort_keys=True))

        def refuse(status: int, detail: str, headers: dict | None = None) -> JSONResponse:
            if predicting:                       # every refused prediction is counted, whichever check refused it
                requests.labels(str(status)).inc()
            if feeding:                          # and every refused feedback, with why: key guessing shows here too
                feedback_requests.labels({401: "no-key", 413: "too-large"}[status]).inc()
            audit_refusal(status)
            return JSONResponse({"detail": detail}, status_code=status, headers=headers)

        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
            return refuse(413, f"request body over {MAX_BODY_BYTES} bytes")
        if keyed and client is None:           # before a byte of the body is read
            return refuse(401, "a valid API key is required", {"WWW-Authenticate": "Bearer"})
        if request.method == "POST":
            # Read at most MAX_BODY_BYTES + 1: a body sent without a Content-Length (chunked) used to be read in full
            # before its size was checked, so one request could fill the server's memory.
            chunks, size = [], 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_BODY_BYTES:
                    return refuse(413, f"request body over {MAX_BODY_BYTES} bytes")
                chunks.append(chunk)
            request._body = b"".join(chunks)   # what request.body() caches; the route reads it from there
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            if predicting:                   # answered 500 by the server; the error-rate alert must see it
                requests.labels("500").inc()
                latency.observe(time.perf_counter() - started)
            if feeding:                      # neither counted nor refused for a reason: it failed
                feedback_requests.labels("error").inc()
            audit_refusal(500)
            raise
        if predicting:
            requests.labels(str(response.status_code)).inc()
            # A refusal (429, 422, 404) takes a millisecond: a client over its budget would otherwise fill the
            # histogram with them, and hide slow predictions from the latency alert.
            if not 400 <= response.status_code < 500:
                latency.observe(time.perf_counter() - started)
        if response.status_code >= 400:
            audit_refusal(response.status_code)
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> JSONResponse:
        if request.method == "POST" and request.url.path.endswith(":feedback"):
            feedback_requests.labels("invalid").inc()
        try:
            return _AsciiJSON({"detail": jsonable_encoder(exc.errors())}, status_code=422)
        except RecursionError:       # input nested deeper than it can be echoed: say what is wrong without it
            errors = [{k: v for k, v in error.items() if k != "input"} for error in exc.errors()]
            return _AsciiJSON({"detail": jsonable_encoder(errors)}, status_code=422)

    @app.exception_handler(StarletteHTTPException)       # FastAPI's own HTTPException is a subclass of it
    async def refused(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        # FastAPI answers 400, with Starlette's HTTPException, for a body it cannot parse at all (not UTF-8, a number
        # too long for Python); the route's own refusals are counted where they are raised
        if exc.status_code == 400 and request.method == "POST" and request.url.path.endswith(":feedback"):
            feedback_requests.labels("invalid").inc()
        return _AsciiJSON({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    def identity() -> dict:
        return {"name": served.name, "version": served.version, "digest": served.digest}

    def known(name: str) -> None:
        if name != served.name:
            raise HTTPException(status_code=404, detail=f"no model named {name}; this server serves {served.name}")

    @app.get("/metrics")
    def scrape() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(metrics).decode(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/v1/models/{name}")
    def model_ready(name: str) -> dict:
        known(name)
        return {**identity(), "ready": True}

    @app.post("/v1/models/{name}:predict")
    def predict(name: str, request: PredictRequest, raw: Request, response: Response) -> dict:
        client = raw.state.client                  # checked by the middleware, before the body was read
        known(name)
        allowed, wait = limiter.take(client, len(request.instances))
        if not allowed:
            if wait < 0:
                raise HTTPException(status_code=413, detail=f"more tickets than this client may send at once ({limiter.burst:g})")
            raise HTTPException(status_code=429, detail="rate limit reached", headers={"Retry-After": str(wait)})
        started = time.perf_counter()
        supplied = raw.headers.get("x-request-id", "")
        request_id = supplied if REQUEST_ID.match(supplied) else uuid.uuid4().hex
        frame = pd.DataFrame({"text": [i.text for i in request.instances]})
        teams = served.predict(frame)
        confidence = served.predict_proba(frame).max(axis=1)
        for team, n in Counter(map(str, teams)).items():
            tickets.labels(team).inc(n)
        drift.observe(frame["text"], teams)
        while not predictions.record(request_id, client, [str(t) for t in teams]):     # for the agents' feedback
            request_id = uuid.uuid4().hex          # a caller's id already in use: answer under a fresh one
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Model-Digest"] = served.digest
        AUDIT.info(json.dumps({"event": "predict", "request_id": request_id, "client": client, "model": served.name,
                               "version": served.version, "digest": served.digest, "tickets": len(frame),
                               "teams": dict(sorted(Counter(map(str, teams)).items())),
                               "latency_ms": round((time.perf_counter() - started) * 1000, 2)}, sort_keys=True))
        return {"predictions": [{"team": str(t), "confidence": round(float(c), 4)} for t, c in zip(teams, confidence)],
                "model": identity()}

    known_teams = set(map(str, getattr(served.model, "classes_", []))) or set((served.reference or {}).get("teams", {}))

    @app.post("/v1/models/{name}:feedback")
    def feedback(name: str, request: FeedbackRequest, raw: Request) -> dict:
        client = raw.state.client                  # checked by the middleware, before the body was read
        if name != served.name:
            feedback_requests.labels("unknown-model").inc()
            known(name)
        allowed, wait = limiter.take(client, len(request.teams))     # feedback spends the same ticket budget
        if not allowed:
            feedback_requests.labels("rate-limited").inc()
            if wait < 0:          # more than the burst: waiting would never help, as for predictions
                raise HTTPException(status_code=413,
                                    detail=f"more tickets than this client may send at once ({limiter.burst:g})")
            raise HTTPException(status_code=429, detail="rate limit reached", headers={"Retry-After": str(wait)})
        unknown = sorted(set(request.teams) - known_teams)
        if unknown:
            feedback_requests.labels("unknown-team").inc()
            raise HTTPException(status_code=422, detail=f"not a team this model routes to: {', '.join(unknown)}")
        try:
            pairs = predictions.confirm(request.request_id, client, request.teams)
        except FeedbackError as exc:
            feedback_requests.labels({403: "other-client", 404: "unknown-request", 409: "repeated",
                                      422: "wrong-count"}[exc.status]).inc()
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        accuracy.observe(pairs)
        correct = sum(p == c for p, c in pairs)
        AUDIT.info(json.dumps({"event": "feedback", "request_id": request.request_id, "client": client,
                               "model": served.name, "version": served.version, "digest": served.digest,
                               "tickets": len(pairs), "correct": correct}, sort_keys=True))
        feedback_requests.labels("counted").inc()  # last: feedback that failed on the way must not count as counted
        return {"counted": len(pairs), "correct": correct}

    return app
