"""Training configuration: a small YAML file, validated, with a hash that identifies the exact parameters.

Unknown keys are errors rather than silently ignored: a typo such as `max_featurs` would otherwise train a
different model than the one the reviewer approved.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, fields
from pathlib import Path

import yaml


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class TrainConfig:
    ngram_max: int = 3              # word n-grams from 1 to this
    min_df: int = 2                 # ignore terms seen in fewer tickets
    max_features: int = 20000
    sublinear_tf: bool = True
    c: float = 4.0                  # inverse regularisation strength of the logistic regression
    class_weight: str | None = "balanced"
    max_iter: int = 2000
    seed: int = 7

    def __post_init__(self):
        # YAML gives whatever type was written: min_df: 1.0 is a float, which sklearn reads as a share of tickets
        # (all of them), and true would pass as 1. Every value must have the type its parameter means.
        for name in ("ngram_max", "min_df", "max_features", "max_iter", "seed"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ConfigError(f"{name} must be a whole number, not {value!r}")
        if not isinstance(self.sublinear_tf, bool):
            raise ConfigError(f"sublinear_tf must be true or false, not {self.sublinear_tf!r}")
        if not isinstance(self.c, (int, float)) or isinstance(self.c, bool) or not math.isfinite(self.c):
            raise ConfigError(f"c must be a finite number, not {self.c!r}")
        object.__setattr__(self, "c", float(self.c))   # c: 4 and c: 4.0 train the same model: one hash for both
        if self.seed < 0:
            raise ConfigError("seed must be 0 or more")
        if self.ngram_max < 1 or self.min_df < 1 or self.max_features < 1 or self.max_iter < 1:
            raise ConfigError("ngram_max, min_df, max_features and max_iter must be at least 1")
        if self.c <= 0:
            raise ConfigError("c must be > 0")
        if self.class_weight not in (None, "balanced"):
            raise ConfigError("class_weight must be null or 'balanced'")

    def params_hash(self) -> str:
        canonical = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _top_level_keys(text: str) -> list:
    """The keys of the top-level mapping as written, repeats included (yaml.safe_load keeps only the last)."""
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(node, yaml.MappingNode):
        return []
    return [yaml.safe_load(yaml.serialize(key)) for key, _ in node.value]


def parse(text: str, source: str = "config") -> TrainConfig:
    try:
        data = yaml.safe_load(text) or {}
        keys = _top_level_keys(text) if isinstance(data, dict) else []
    except yaml.YAMLError as exc:            # not a ValueError: smlops train would print a traceback
        raise ConfigError(f"{source}: not valid YAML: {exc}") from exc
    repeated = sorted({str(k) for k in keys if keys.count(k) > 1})
    if repeated:        # the last one would win silently, while a reviewer may have read the first
        raise ConfigError(f"{source}: {', '.join(repeated)} is set twice; keep one")
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: expected a mapping of training parameters")
    known = {f.name for f in fields(TrainConfig)}
    unknown = sorted((str(k) for k in data if k not in known))     # YAML keys can be numbers, true or null
    if unknown:
        raise ConfigError(f"{source}: unknown key(s) {', '.join(unknown)}; known: {', '.join(sorted(known))}")
    try:
        return TrainConfig(**data)
    except TypeError as exc:
        raise ConfigError(f"{source}: {exc}") from exc


def load(path: str | Path) -> TrainConfig:
    return parse(Path(path).read_text(), str(path))
