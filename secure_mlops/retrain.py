"""Retraining (gate G7 to gate G3): when live drift alerts, train again on what the model already knew plus what
traffic has become, and let the evaluation gate decide.

- combine(): the data for a retrain. Train and validation are the existing data plus recent labelled tickets; test is
  recent tickets only, so champion and challenger are judged on today's traffic. Recent test texts are removed from
  the training side, ignoring case and spacing as the vectorizer does, so the comparison cannot be inflated by
  leakage. Recent tickets alone are not enough: on the
  generator, a model trained only on shifted tickets lost 6.6 points of account recall and the gate blocked it;
  trained on both it scored 0.964 against the champion's 0.942 on the same recent tickets.
- retrain_reasons(): reads an Alertmanager webhook payload and returns the firing alerts that call for retraining
  (label action=retrain). Anything else, resolved alerts included, starts nothing.

Retraining never promotes on its own authority: the gate judges the challenger against the champion, and a person
approves promotion (gate G4).
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .dataset import Splits, _same_to_the_model, read, write
from .steps import StepError, validate_splits
from .validate import row_problems


def _read(directory: str | Path, name: str):
    """A split to combine, refused by its file if a row breaks the data contract: the combined splits are checked
    again, but a column dropped on the way would go unseen, and a fault would be blamed on the combined data."""
    frame = read(directory, name)
    problems = row_problems(frame)
    if problems:
        raise StepError(f"{Path(directory) / f'{name}.csv'}: " + "; ".join(problems))
    return frame


def combine(base_dir: str | Path, recent_dir: str | Path, out_dir: str | Path) -> dict:
    base = {name: _read(base_dir, name) for name in ("train", "validation")}
    recent = {name: _read(recent_dir, name) for name in ("train", "validation", "test")}
    held_out = set(_same_to_the_model(recent["test"]["text"]))      # case and spacing do not hide a test ticket
    sides = {}
    for name in ("train", "validation"):
        frame = pd.concat([base[name], recent[name]], ignore_index=True)
        if frame["ticket_id"].duplicated().any():
            raise StepError(f"{name}: the base and recent data share ticket ids; they must be different tickets")
        sides[name] = frame[~_same_to_the_model(frame["text"]).isin(held_out)].sort_values("ticket_id").reset_index(drop=True)
    split_of: dict[str, str] = {}
    for name, frame in (("train", sides["train"]), ("validation", sides["validation"]), ("test", recent["test"])):
        for ticket in frame["ticket_id"]:
            if split_of.setdefault(ticket, name) != name:
                raise StepError(f"ticket {ticket} is in both {split_of[ticket]} and {name}; "
                                f"a ticket belongs to one split only")
    fingerprints = write(Splits(sides["train"], sides["validation"], recent["test"]), out_dir)
    validate_splits(out_dir)
    manifest = {"combined": {"base": str(base_dir), "recent": str(recent_dir),
                             "removed_for_overlap_with_test": {n: len(base[n]) + len(recent[n]) - len(sides[n])
                                                               for n in sides}},
                "fingerprints": fingerprints,
                "rows": {"train": len(sides["train"]), "validation": len(sides["validation"]),
                         "test": len(recent["test"])}}
    (Path(out_dir) / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def retrain_reasons(payload: dict) -> list[str]:
    """Firing alerts labelled action=retrain, as 'AlertName: summary', from an Alertmanager webhook payload."""
    alerts = payload.get("alerts", [])
    if not isinstance(alerts, list):
        raise ValueError("alerts must be a list")
    reasons = []
    for alert in alerts:
        labels = alert.get("labels", {})
        if alert.get("status") == "firing" and labels.get("action") == "retrain":
            summary = alert.get("annotations", {}).get("summary", "")
            reasons.append(f"{labels.get('alertname', 'unnamed alert')}: {summary}".rstrip(": "))
    return sorted(set(reasons))
