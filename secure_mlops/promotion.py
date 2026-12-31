"""The promotion request: the pull request body an approver reviews before a model goes to production (gate G4).

Built from the files a run leaves behind (release.json, gate.json, evaluation.json, model_card.md), so the approver
reviews exactly what was decided, not a summary someone typed. A model that failed the gate has no promotion request.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

CHECKLIST = [
    "I am not the author of this model or of the changes that produced it.",
    "The evaluation gate passed, and the failures-first table shows nothing I would block on.",
    "The model card's intended use and limits are still true for where this model will run.",
    "The data fingerprints match a dataset that was approved for training (gate G1).",
    "Nothing in this change widens what the model sees or decides (new data sources, new teams, new users).",
]


class PromotionError(ValueError):
    pass


def _read(run: Path, name: str, keys: tuple[str, ...], numbers: tuple[str, ...] = ()) -> dict:
    """One of the run's JSON files, with the keys the request is built from; anything else is refused by name."""
    path = run / name
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError as exc:
        raise PromotionError(f"{run} is not a finished training run: missing {name}") from exc
    except ValueError as exc:
        raise PromotionError(f"{path} is not valid JSON ({exc})") from exc
    except RecursionError:
        raise PromotionError(f"{path} is nested too deeply to be what a training run writes") from None
    if not isinstance(data, dict) or any(k not in data for k in keys) or \
            not all(_number(data[k]) for k in numbers):
        raise PromotionError(f"{path} is not what a training run writes: it needs {', '.join(keys)}")
    return data


def _number(value) -> bool:
    """A score to show an approver: Python's JSON also reads NaN and Infinity, which are numbers of no size."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _check_gate(path: Path, decision: dict) -> None:
    """The fields of gate.json the request is built from, as gate.decide writes them: failed is a list of check
    names, checks a list of objects, each with a name and a kind, and a regression check with its number."""
    failed, checks, champion = decision["failed"], decision["checks"], decision.get("champion_version")
    if not isinstance(failed, list) or not all(isinstance(name, str) for name in failed) or \
            not isinstance(checks, list) or \
            not all(isinstance(c, dict) and isinstance(c.get("name"), str) and isinstance(c.get("kind"), str)
                    and (c["kind"] != "regression" or _number(c.get("value"))) for c in checks) or \
            not (champion is None or isinstance(champion, str) or (_number(champion) and isinstance(champion, int))):
        raise PromotionError(f"{path} is not what a training run writes: failed must list check names, and checks "
                             "must be objects with a name, a kind and, for a regression, a number")
    # decide() writes passed from the checks it lists; a pass beside a failed check, or beside no check at all, is a
    # file edited or cut after the gate ran, and which half to believe is not for an approver to guess
    blocked = sorted({*failed, *(c["name"] for c in checks if c.get("passed") is not True)})
    if decision["passed"] and (blocked or not checks):
        raise PromotionError(f"{path} contradicts itself: passed is true, but "
                             + (f"these checks did not pass: {', '.join(blocked)}" if blocked else "it lists no checks"))


def promotion_request(run_dir: str | Path) -> str:
    run = Path(run_dir)
    release = _read(run, "release.json", ("name", "version", "run_id"))
    name, version, run_id = release["name"], release["version"], release["run_id"]
    if not (isinstance(name, str) and name and isinstance(run_id, str) and run_id and not isinstance(version, bool)
            and isinstance(version, (str, int)) and str(version)):       # as the server reads release.json
        raise PromotionError(f"{run / 'release.json'} is not what a training run writes: the name and run_id must be "
                             "text and the version text or an integer")
    decision = _read(run, "gate.json", ("passed", "failed", "checks"))
    if not isinstance(decision["passed"], bool):      # "false" or 1 would read as a pass
        raise PromotionError(f"{run / 'gate.json'} is not what a training run writes: passed must be true or false, "
                             f"got {decision['passed']!r:.40}")
    _check_gate(run / "gate.json", decision)
    metrics = ("accuracy", "macro_f1", "calibration_error")
    evaluation = _read(run, "evaluation.json", metrics, numbers=metrics)
    try:
        card = (run / "model_card.md").read_text()
    except FileNotFoundError as exc:
        raise PromotionError(f"{run} is not a finished training run: missing model_card.md") from exc
    heading = next((line.strip() for line in card.splitlines() if line.strip()), "")
    if heading != f"# Model card: {name} v{version}":          # how card.model_card begins
        raise PromotionError(f"{run / 'model_card.md'} is not the card of {name} v{version} (it begins "
                             f"{heading[:60]!r}); the run directory mixes files from different runs")
    if not decision["passed"]:
        raise PromotionError(f"{name} v{version} failed the evaluation gate ({', '.join(decision['failed'])}); "
                             "there is nothing to promote")
    champion = decision.get("champion_version")
    drops = {c["name"]: c["value"] for c in decision["checks"] if c["kind"] == "regression"}
    lines = [f"# Promote {name} v{version} to production", "",
             f"- MLflow run: `{release['run_id']}`",
             f"- Replaces: {f'champion v{champion}' if champion not in (None, '') else 'nothing (first model)'}",
             f"- Test accuracy {evaluation['accuracy']:.4f}, macro F1 {evaluation['macro_f1']:.4f}, "
             f"calibration error {evaluation['calibration_error']:.4f}"]
    if drops:
        worst = max(drops.items(), key=lambda kv: kv[1])
        lines.append(f"- Largest drop against the champion: {worst[0][len('drop in '):]} {worst[1]:+.4f} "
                     "(positive means worse)")
    lines += ["", "## Approver checklist", ""] + [f"- [ ] {item}" for item in CHECKLIST]
    lines += ["", "<details><summary>Model card</summary>", "", card.strip(), "", "</details>", ""]
    return "\n".join(lines)
