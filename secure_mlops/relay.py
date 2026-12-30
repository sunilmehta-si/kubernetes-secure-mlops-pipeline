"""The alert relay: turns a firing drift alert into a retraining run (gate G7).

Alertmanager posts its webhook here; the relay keeps only firing alerts labelled action=retrain (the same rule as
`smlops retrain-check`) and asks GitHub to start the retrain workflow with a repository dispatch of type
drift-alert. Everything else is acknowledged and dropped.

- Alertmanager must present a bearer token from the same kind of key file the model server uses
  (`smlops api-keys add`): only hashes are stored, compared in constant time.
- Only what the workflow needs is forwarded: alert name, labels and summary, never the whole payload.
- A cooldown (default one hour) follows every dispatch, whichever alert asks: a long-firing alert, which
  Alertmanager repeats, does not start a run each time, and neither does a second retrain alert in the window,
  since one run retrains on all recent tickets and so answers both.
- The dispatcher is injected: GitHub in production, a log line on the CI cluster, where no token exists.
- /metrics counts what happened to every retrain request (dispatched, suppressed, failed, or refused before it was
  read), so a relay that cannot reach GitHub, or no longer knows Alertmanager's token, is itself an alert rather
  than silence.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, generate_latest

from .retrain import retrain_reasons
from .serve.auth import authenticate

EVENT_TYPE = "drift-alert"
LOG = logging.getLogger("smlops.relay")
Dispatch = Callable[[str, dict], None]          # (event type, client payload)
REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
# Alertmanager's webhook for a group of alerts is a few KB; refuse anything far larger before holding it in memory.
MAX_BODY_BYTES = 1024 * 1024


class DispatchError(RuntimeError):
    pass


def github_dispatcher(repo: str, token_file: str | Path, api: str = "https://api.github.com",
                      timeout: float = 10) -> Dispatch:
    """POST /repos/{repo}/dispatches. The token (fine-grained, Contents: write on this one repository) is read from
    a file at each call, so a rotated Secret takes effect without a restart, and never appears in arguments."""
    if not REPO.fullmatch(repo) or any(part in (".", "..") for part in repo.split("/")):
        raise ValueError(f"repository must be owner/name, got {repo!r}")
    url = f"{api.rstrip('/')}/repos/{repo}/dispatches"

    def dispatch(event_type: str, client_payload: dict) -> None:
        try:
            token = Path(token_file).read_text().strip()
        except OSError as exc:                       # a Secret not mounted yet, or mid-rotation
            raise DispatchError(f"the GitHub token could not be read: {exc.strerror or exc}") from None
        if not token:
            raise DispatchError("the GitHub token file is empty")
        if not token.isascii() or not token.isprintable() or " " in token:
            # http.client would refuse the header and quote it, token included, in an error that ends up in the log
            raise DispatchError("the GitHub token file holds something that is not one GitHub token (a space, a line "
                                "break or a character no token has)")
        body = json.dumps({"event_type": event_type, "client_payload": client_payload}).encode()
        request = urllib.request.Request(url, data=body, method="POST", headers={
            "Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:     # noqa: S310 (https URL built above)
                if response.status != 204:
                    raise DispatchError(f"GitHub answered {response.status}, expected 204")
        except urllib.error.HTTPError as exc:
            raise DispatchError(f"GitHub refused the dispatch: HTTP {exc.code}") from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            # a dropped connection surfaces as http.client.RemoteDisconnected, which urllib does not wrap
            raise DispatchError(f"GitHub could not be reached: {exc!r}") from None

    return dispatch


def log_dispatcher(event_type: str, client_payload: dict) -> None:
    """For clusters without a GitHub token (CI): record what would have been sent."""
    LOG.info(json.dumps({"event": "dry-run-dispatch", "event_type": event_type, "payload": client_payload},
                        sort_keys=True))


def forwarded(payload: dict) -> list[dict]:
    """The firing retrain alerts, reduced to what the retrain workflow reads."""
    alerts = payload.get("alerts", [])
    if not isinstance(alerts, list):                 # the rule retrain-check applies to the same payload
        raise ValueError("alerts must be a list")
    keep = []
    for alert in alerts:
        labels = alert.get("labels", {})
        if alert.get("status") == "firing" and labels.get("action") == "retrain":
            keep.append({"status": "firing",
                         "labels": {k: str(v) for k, v in labels.items() if k in ("alertname", "action", "severity",
                                                                                   "gate")},
                         "annotations": {"summary": str(alert.get("annotations", {}).get("summary", ""))[:300]}})
    # A lone surrogate ("\\ud800") is valid JSON but no text: refused here, as a ValueError, not after the dispatch
    # when the answer naming the alert cannot be encoded.
    json.dumps(keep, ensure_ascii=False).encode("utf-8")
    return keep


def create_relay(dispatch: Dispatch, api_keys: dict[str, str], cooldown_seconds: float = 3600,
                 clock: Callable[[], float] = time.monotonic) -> FastAPI:
    """api_keys: {sha256 of token: client id}, as loaded by serve.auth.load."""
    app = FastAPI(title="smlops alert relay", docs_url=None, redoc_url=None, openapi_url=None)
    state = {"last": None}
    lock = asyncio.Lock()
    metrics = CollectorRegistry()
    outcomes = Counter("smlops_relay_retrain_requests", "Retrain requests from Alertmanager, by outcome", ["outcome"],
                       registry=metrics)
    for outcome in ("dispatched", "suppressed", "failed", "refused"):
        outcomes.labels(outcome)                     # exported as 0 from the start, so increase() works at once

    def refuse(status: int, detail: str, headers: dict | None = None) -> HTTPException:
        """The refusal to raise, counted and logged: Alertmanager does not repeat a notification after a 4xx answer, so
        a drift alert refused here (one side's token rotated without the other's) starts no retraining at all."""
        outcomes.labels("refused").inc()
        LOG.warning(json.dumps({"event": "alert-refused", "status": status, "detail": detail}))
        return HTTPException(status_code=status, detail=detail, headers=headers)

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok"}

    @app.get("/metrics")
    def scrape() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(metrics).decode(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/alerts")
    async def alerts(request: Request) -> dict:
        header = request.headers.get("authorization", "")
        presented = header[7:].strip() if header[:7].lower() == "bearer " else ""
        if authenticate(api_keys, presented) is None:
            raise refuse(401, "a valid token is required", {"WWW-Authenticate": "Bearer"})
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > MAX_BODY_BYTES):
            raise refuse(413, f"request body over {MAX_BODY_BYTES} bytes")
        body, size = [], 0
        async for chunk in request.stream():          # a chunked body is cut off at the limit, not read in full
            size += len(chunk)
            if size > MAX_BODY_BYTES:
                raise refuse(413, f"request body over {MAX_BODY_BYTES} bytes")
            body.append(chunk)
        try:
            payload = json.loads(b"".join(body))
            if not isinstance(payload, dict):
                raise ValueError("not a JSON object")
            alerts = forwarded(payload)
        except RecursionError:                        # from json.loads, or str() of a label: not a ValueError
            raise refuse(400, "not an Alertmanager payload: nested too deeply") from None
        except (ValueError, AttributeError) as exc:
            raise refuse(400, f"not an Alertmanager payload: {exc}") from None
        if not alerts:
            return {"retrain": False, "dispatched": False}
        reasons = retrain_reasons({"alerts": alerts})
        async with lock:                 # one at a time: a repeat waits to learn whether the run it repeats started
            now = clock()
            if state["last"] is not None and now - state["last"] < cooldown_seconds:
                LOG.info(json.dumps({"event": "retrain-suppressed", "reasons": reasons}))
                outcomes.labels("suppressed").inc()
                return {"retrain": True, "dispatched": False, "reason": "cooldown"}
            try:
                # in a thread: waiting for GitHub on the event loop would leave the probe and the scrape unanswered
                await run_in_threadpool(dispatch, EVENT_TYPE, {"alerts": alerts})
            except Exception as exc:             # noqa: BLE001 - whatever failed, count it and answer 502
                # and start no cooldown: a failed dispatch must not hold back the next alert
                LOG.error(json.dumps({"event": "retrain-dispatch-failed", "error": str(exc)}))
                outcomes.labels("failed").inc()
                raise HTTPException(status_code=502, detail="the retraining trigger failed; Alertmanager will retry") \
                    from None
            state["last"] = now
        outcomes.labels("dispatched").inc()
        LOG.info(json.dumps({"event": "retrain-dispatched", "reasons": reasons}))
        return {"retrain": True, "dispatched": True, "reasons": reasons}

    return app
