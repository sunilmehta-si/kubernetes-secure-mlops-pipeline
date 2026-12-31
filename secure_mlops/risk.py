"""The risk register (gate G0): one reviewed entry per model, saying what it is for and how much harm it could do.

A model is only promoted if its entry exists, is valid, has not passed its review date, and is not retired.
High-risk entries must keep a human in the loop. The entry is versioned next to the code, so a change of use case,
or retiring the model (gate G7), is a reviewed change.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
import os
from pathlib import Path

from . import yamlfile

TIERS = ("minimal", "limited", "high")
PERSONAL_DATA = ("none", "pseudonymised", "personal")
REQUIRED = ("name", "owner", "intended_use", "out_of_scope", "risk_tier", "affected_people", "human_in_the_loop",
            "personal_data", "reviewed", "review_by")
OPTIONAL = ("retired", "retired_reason")       # both or neither: the date the model was retired, and why


class RiskError(ValueError):
    pass


@dataclass(frozen=True)
class RiskEntry:
    name: str
    owner: str
    intended_use: str
    out_of_scope: tuple[str, ...]
    risk_tier: str
    affected_people: str
    human_in_the_loop: bool
    personal_data: str
    reviewed: dt.date
    review_by: dt.date
    retired: dt.date | None = None
    retired_reason: str = ""

    def check_current(self, today: dt.date | None = None) -> None:
        today = today or dt.datetime.now(dt.timezone.utc).date()     # UTC, as retire records it: one answer everywhere
        if self.retired is not None and today >= self.retired:
            raise RiskError(f"{self.name} was retired on {self.retired} ({self.retired_reason}); nothing is trained "
                            f"or promoted for it")
        if today > self.review_by:
            raise RiskError(f"{self.name}: risk review was due by {self.review_by}; review the entry before promoting")


def _is_date(value) -> bool:
    """A calendar day. YAML reads `2027-04-18 12:00` as a datetime, which is a date subclass that cannot be compared
    with today's date."""
    return isinstance(value, dt.date) and not isinstance(value, dt.datetime)


def parse(data: dict, source: str = "risk entry") -> RiskEntry:
    if not isinstance(data, dict):
        raise RiskError(f"{source}: expected a mapping")
    missing = [k for k in REQUIRED if data.get(k) in (None, "", [])]
    unknown = sorted(str(k) for k in set(data) - set(REQUIRED) - set(OPTIONAL))     # keys can be numbers or true
    if missing or unknown:
        raise RiskError(f"{source}: " + "; ".join(filter(None, [missing and f"missing {', '.join(missing)}",
                                                                   unknown and f"unknown {', '.join(unknown)}"])))
    # the card and the gate's messages print these: a number or a list is not a use, an owner or a name
    blank = [k for k in ("name", "owner", "intended_use", "affected_people")
             if not isinstance(data[k], str) or not data[k].strip()]
    if blank:
        raise RiskError(f"{source}: {', '.join(blank)} must be text")
    if data["risk_tier"] not in TIERS:
        raise RiskError(f"{source}: risk_tier must be one of {', '.join(TIERS)}")
    if data["personal_data"] not in PERSONAL_DATA:
        raise RiskError(f"{source}: personal_data must be one of {', '.join(PERSONAL_DATA)}")
    scope = data["out_of_scope"]
    if not isinstance(scope, list) or not all(isinstance(item, str) and item.strip() for item in scope):
        raise RiskError(f"{source}: out_of_scope must be a list of uses, one per line")
    if not isinstance(data["human_in_the_loop"], bool):       # a quoted "no" would otherwise read as yes
        raise RiskError(f"{source}: human_in_the_loop must be true or false")
    if data["risk_tier"] == "high" and data["human_in_the_loop"] is not True:
        raise RiskError(f"{source}: a high-risk model must keep a human in the loop")
    reviewed, review_by = data["reviewed"], data["review_by"]
    if not _is_date(reviewed) or not _is_date(review_by) or review_by <= reviewed:
        raise RiskError(f"{source}: reviewed and review_by must be dates (YYYY-MM-DD), review_by after reviewed")
    retired, reason = data.get("retired"), str(data.get("retired_reason") or "").strip()
    if (retired is None) != (not reason):
        raise RiskError(f"{source}: retired and retired_reason go together")
    if retired is not None and not _is_date(retired):
        raise RiskError(f"{source}: retired must be a date")
    return RiskEntry(data["name"], str(data["owner"]), data["intended_use"], tuple(data["out_of_scope"]),
                     data["risk_tier"], data["affected_people"], data["human_in_the_loop"],
                     data["personal_data"], reviewed, review_by, retired, reason)


def register_dir() -> Path:
    """configs/models in a checkout; the pipeline image sets SMLOPS_RISK_DIR to its copy of the register. Empty is
    unset, as for the other SMLOPS_ settings: Path("") is the working directory, not a reviewed register."""
    return Path(os.environ.get("SMLOPS_RISK_DIR", "").strip() or "configs/models")


def load(model_name: str, directory: str | Path | None = None) -> RiskEntry:
    register = Path(directory or register_dir())
    # the entry must come from the reviewed register itself: a name with a path in it would read one from elsewhere
    if model_name in ("", ".", "..") or "/" in model_name or "\\" in model_name:
        raise RiskError(f"{model_name!r} is not a model name: a risk entry is a file in the register, {register}")
    path = register / f"{model_name}.yaml"
    if not path.exists():
        raise RiskError(f"{model_name} has no risk register entry ({path}); add one before promoting")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError as exc:       # a ValueError that names no file, and no flag names the risk entry
        raise RiskError(f"{path}: not UTF-8 text (byte {exc.start}); expected a YAML risk entry") from None
    entry = parse(yamlfile.parse(text, str(path), RiskError), str(path))
    if entry.name != model_name:
        raise RiskError(f"{path}: entry is for {entry.name}, not {model_name}")
    return entry


def require_current(model_name: str, directory: str | Path | None = None) -> RiskEntry:
    """Gate G0: a valid entry whose review is not overdue, or a RiskError."""
    entry = load(model_name, directory)
    entry.check_current()
    return entry
