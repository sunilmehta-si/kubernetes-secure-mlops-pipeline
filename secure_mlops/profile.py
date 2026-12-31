"""The reference profile a model carries: what its training traffic looked like.

Stored as MLflow model metadata, so it sits in the model's MLmodel file and is covered by the model's signature: the
server compares live traffic with the profile of exactly the model it serves, and the profile cannot be swapped
without breaking verification. It holds the share of tickets per team in training, and the model's own new-word rate
on held-out tickets: the vectorizer drops rare words, so even training-like text has some, and live traffic is judged
by how far it rises above this baseline rather than against zero. It also holds the model's accuracy on those
held-out tickets, the bar that live accuracy from agents' confirmed teams is held to.
"""
from __future__ import annotations

import math
from pathlib import Path

import pandas as pd
import yaml

KEY = "smlops_reference"


def reference_profile(train_frame: pd.DataFrame, model=None, heldout: pd.DataFrame | None = None) -> dict:
    shares = train_frame["label"].value_counts(normalize=True).sort_index()
    profile = {"tickets": int(len(train_frame)), "teams": {str(k): round(float(v), 6) for k, v in shares.items()}}
    if model is not None and heldout is not None:
        from .serve.live_drift import model_vocabulary, new_word_rate
        profile["new_word_rate"] = round(new_word_rate(heldout["text"], model_vocabulary(model)), 6)
        # Accuracy on the same held-out tickets: the bar live accuracy, from agents' confirmed teams, is held to.
        predicted = model.predict(heldout.drop(columns=["label"]))
        profile["accuracy"] = round(float((predicted == heldout["label"].to_numpy()).mean()), 6)
    return profile


def _share(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= 1


def read_profile(model_dir: str | Path) -> dict | None:
    """The profile in a model directory's MLmodel file; None when it has none. The server builds its live drift and
    accuracy checks from it, so a profile of the wrong shape is refused here, with the file named, rather than
    crashing the server as it loads or failing every later scrape of /metrics."""
    meta = Path(model_dir) / "MLmodel"
    if not meta.is_file():
        return None
    try:
        data = yaml.safe_load(meta.read_text()) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"{meta} is not valid YAML: {' '.join(str(exc).split())}") from None
    except RecursionError:
        raise ValueError(f"{meta} is nested too deeply") from None
    if not isinstance(data, dict):
        raise ValueError(f"{meta} is not a mapping")
    metadata = data.get("metadata") or {}
    if not isinstance(metadata, dict):
        raise ValueError(f"{meta}: metadata must be a mapping")
    profile = metadata.get(KEY)
    if profile is None:
        return None
    if not isinstance(profile, dict):
        raise ValueError(f"{meta}: {KEY} must be a mapping")
    teams = profile.get("teams")
    if teams is not None and not (isinstance(teams, dict) and all(_share(v) for v in teams.values())):
        raise ValueError(f"{meta}: {KEY}.teams must map each team to its share of training tickets, 0 to 1")
    for key in ("new_word_rate", "accuracy"):
        if profile.get(key) is not None and not _share(profile[key]):
            raise ValueError(f"{meta}: {KEY}.{key} must be a number from 0 to 1, not {profile[key]!r}")
    return profile
