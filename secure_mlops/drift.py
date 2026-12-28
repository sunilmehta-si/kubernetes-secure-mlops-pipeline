"""Drift check: does a batch of production tickets still look like the training data, and is the model still right?

Compares a current batch with the reference (the training split) on what the model sees and what it does:
- PSI of the channel and tier mix (who is writing, and how);
- PSI of the predicted teams (what the model decides);
- the rate of words never seen in training (new products, new phrasing);
- accuracy, on the tickets agents labelled when they re-routed them, once there are `min_batch` of them.
Each check is ok, warn or alert against configs/drift.yaml. Drift is a reason to look, not proof the model is worse:
on the generator, a fully shifted batch moves the channel PSI to 0.68 while accuracy only falls about two points.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import pandas as pd
from . import yamlfile

from .data import CHANNELS, LABELS, TIERS
from .train import features

# Runs of letters in any script: [a-z]+ found no words at all in a ticket written in another script, so a wave of
# them lowered the new-word rate instead of raising it.
WORD = re.compile(r"[^\W\d_]+")
LEVELS = ("ok", "warn", "alert")
SHARES = ("new_word_rate_warn", "new_word_rate_alert", "max_accuracy_drop")
COLUMNS = ("channel", "tier", "text")       # what a batch and its reference must have; label is optional


@dataclass(frozen=True)
class DriftPolicy:
    psi_warn: float = 0.10
    psi_alert: float = 0.25
    new_word_rate_warn: float = 0.015
    new_word_rate_alert: float = 0.03
    max_accuracy_drop: float = 0.03
    min_batch: int = 200
    live_new_word_ratio_warn: float = 1.15
    live_new_word_ratio_alert: float = 1.30


def load_policy(path: str | Path) -> DriftPolicy:
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:       # a ValueError that names no file, and smlops drift reads three
        raise ValueError(f"{path}: not UTF-8 text (byte {exc.start}); expected a YAML drift policy") from None
    data = yamlfile.parse(text, str(path))
    if data is None:                        # an empty file: the defaults; 0, false, '' or [] are refused below
        data = {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping of drift settings")
    unknown = sorted(str(k) for k in set(data) - {f.name for f in fields(DriftPolicy)})     # keys can be numbers or true
    if unknown:
        raise ValueError(f"{path}: unknown drift key(s) {', '.join(unknown)}")
    for key, value in data.items():
        # a threshold of "high" fails mid-check and NaN passes every comparison, so a check would never fire
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValueError(f"{path}: {key} must be a number of at least 0, not {value!r}")
        if key == "min_batch" and (not isinstance(value, int) or value < 1):
            raise ValueError(f"{path}: min_batch must be a whole number of at least 1, not {value!r}")
        # a rate or an accuracy drop never exceeds 1, so a limit above it (3 meaning three points) silences its check
        if key in SHARES and value > 1:
            raise ValueError(f"{path}: {key} must be a share between 0 and 1, not {value!r}")
    policy = DriftPolicy(**data)
    # a check is warn above its warn level and alert above its alert level: a warn level above the alert one (the two
    # swapped) leaves no warn band, and values between them read as ok
    for check_name in ("psi", "new_word_rate", "live_new_word_ratio"):
        warn, alert = getattr(policy, f"{check_name}_warn"), getattr(policy, f"{check_name}_alert")
        if warn > alert:
            raise ValueError(f"{path}: {check_name}_warn ({warn}) is above {check_name}_alert ({alert})")
    return policy


def psi(reference: Counter, current: Counter, floor: float = 1e-4) -> float:
    """Population stability index between two categorical distributions; empty bins get a small floor."""
    r_total, c_total = sum(reference.values()), sum(current.values())
    if r_total <= 0 or c_total <= 0:
        raise ValueError("PSI needs two non-empty distributions")
    total = 0.0
    for key in set(reference) | set(current):
        r = max(reference.get(key, 0) / r_total, floor)
        c = max(current.get(key, 0) / c_total, floor)
        total += (c - r) * math.log(c / r)
    return total


def words(text: str) -> list[str]:
    """Lowercased, with accents stripped as the model's vectorizer strips them, so "café" is its known word "cafe".
    The batch check and the live one (serve/live_drift.py) both count these, so they agree on what a new word is."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return WORD.findall("".join(ch for ch in decomposed if not unicodedata.combining(ch)))


def _words(texts) -> list[str]:
    return [w for t in texts for w in words(t)]


def _level(value: float, warn: float, alert: float) -> str:
    return "alert" if value > alert else "warn" if value > warn else "ok"


def check(model, reference: pd.DataFrame, current: pd.DataFrame, policy: DriftPolicy,
          reference_accuracy: float | None = None) -> dict:
    # every check reads these; a missing one would stop the check with a bare KeyError naming only the column
    for side, frame in (("reference", reference), ("batch", current)):
        missing = [c for c in COLUMNS if c not in frame.columns]
        if missing:
            raise ValueError(f"the {side} has no {', '.join(missing)} column{'s' if len(missing) > 1 else ''}")
    if len(reference) == 0:
        raise ValueError("the reference has no tickets to compare the batch with")
    if len(current) < policy.min_batch:
        raise ValueError(f"batch has {len(current)} tickets; at least {policy.min_batch} are needed to judge drift")
    checks = []
    for column, allowed in (("channel", CHANNELS), ("tier", TIERS)):
        # A value the data contract does not allow ("Chat", "premium") is a broken export, as a label that is no team
        # is: counted as a new category it scores a PSI of 16 and starts retraining. Spaces around it, as around a
        # label, do not make it another value.
        values = {side: frame[column].fillna("").astype(str).str.strip() for side, frame in
                  (("reference", reference), ("batch", current))}
        for side, series in values.items():
            unknown = series[~series.isin(allowed)]
            if len(unknown):
                names = ", ".join(repr(v) for v in sorted(set(unknown))[:5])
                raise ValueError(f"{side} {column} value(s) {names} on {len(unknown)} ticket(s) are not among "
                                 f"{', '.join(allowed)}")
        value = psi(Counter(values["reference"]), Counter(values["batch"]))
        checks.append({"name": f"psi[{column}]", "value": round(value, 4),
                       "level": _level(value, policy.psi_warn, policy.psi_alert)})
    # A ticket without text is an export that lost the column, or part of it: the model routes every blank to the same
    # team, so the predicted-team PSI would alert and start retraining, while no words at all read as no new ones.
    for side, frame in (("reference", reference), ("batch", current)):
        blank = int((frame["text"].fillna("").astype(str).str.strip() == "").sum())
        if blank:
            raise ValueError(f"the {side} has no text on {blank} of {len(frame)} ticket(s); drift is judged on what "
                             "tickets say")
    pred_ref, pred_cur = Counter(model.predict(features(reference))), Counter(model.predict(features(current)))
    value = psi(pred_ref, pred_cur)
    checks.append({"name": "psi[predicted team]", "value": round(value, 4),
                   "level": _level(value, policy.psi_warn, policy.psi_alert)})
    vocab = set(_words(reference["text"]))
    found = _words(current["text"])
    rate = sum(w not in vocab for w in found) / max(1, len(found))
    checks.append({"name": "new word rate", "value": round(rate, 4),
                   "level": _level(rate, policy.new_word_rate_warn, policy.new_word_rate_alert)})
    labels = current["label"].fillna("").astype(str).str.strip() if "label" in current else pd.Series("", current.index)
    labelled = current[labels != ""]
    # as feedback to the server is: a label that is no team the model routes to is a broken export, not a ticket the
    # model got wrong, and counting it as one would raise an accuracy alert and start retraining
    teams = set(map(str, getattr(model, "classes_", LABELS)))
    unknown = labels[(labels != "") & ~labels.isin(teams)]
    if len(unknown):
        names = ", ".join(repr(v) for v in sorted(set(unknown))[:5])
        raise ValueError(f"batch labels {names} on {len(unknown)} ticket(s) are not teams the model routes to "
                         f"({', '.join(sorted(teams))})")
    # Agents re-route only some tickets: accuracy is measured on the labelled ones, and only once there are as many
    # as a batch needs, since a blank label is not a wrong prediction and a few labels are not a measurement. The
    # label is compared without surrounding spaces, as it is judged blank without them.
    if reference_accuracy is not None and len(labelled) >= policy.min_batch:
        accuracy = float((model.predict(features(labelled)) == labels[labels != ""].to_numpy()).mean())
        # 0.97 - 0.94 is 0.030000000000000027 in floating point: a drop of exactly the limit is not above it
        drop = round(reference_accuracy - accuracy, 9)
        checks.append({"name": "accuracy drop", "value": round(drop, 4),
                       "level": "alert" if drop > policy.max_accuracy_drop else "ok"})
    level = max((c["level"] for c in checks), key=LEVELS.index)
    return {"level": level, "batch": len(current), "labelled": len(labelled), "checks": checks,
            "policy": asdict(policy), "retrain": level == "alert"}


def markdown(report: dict, model: str) -> str:
    mark = {"ok": "ok", "warn": "**warn**", "alert": "**ALERT**"}
    labelled = report.get("labelled", 0)
    lines = [f"## Drift check: {model} on {report['batch']} tickets"
             + (f" ({labelled} labelled)" if labelled else "") + f": {mark[report['level']]}", "",
             "Retraining recommended." if report["retrain"] else "No action needed.", "",
             "| Check | Value | Level |", "|---|---|---|"]
    lines += [f"| {c['name']} | {c['value']:.4f} | {mark[c['level']]} |" for c in report["checks"]]
    return "\n".join(lines) + "\n"
