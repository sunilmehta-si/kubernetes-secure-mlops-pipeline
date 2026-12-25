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

from . import yamlfile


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
        if not 0 <= self.seed < 2**32:   # what numpy, and so sklearn's random_state, can take
            raise ConfigError(f"seed must be from 0 to {2**32 - 1}, not {self.seed}")
        if self.ngram_max < 1 or self.min_df < 1 or self.max_features < 1 or self.max_iter < 1:
            raise ConfigError("ngram_max, min_df, max_features and max_iter must be at least 1")
        if self.c <= 0:
            raise ConfigError("c must be > 0")
        if self.class_weight not in (None, "balanced"):
            raise ConfigError("class_weight must be null or 'balanced'")

    def params_hash(self) -> str:
        canonical = json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))
        return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def parse(text: str, source: str = "config") -> TrainConfig:
    data = yamlfile.parse(text, source, ConfigError)
    if data is None:                       # an empty file: the defaults; 0, false or [] are refused below
        data = {}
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
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:       # a ValueError that names no file, and smlops train reads three
        raise ConfigError(f"{path}: not UTF-8 text (byte {exc.start}); expected a YAML training config") from None
    return parse(text, str(path))
