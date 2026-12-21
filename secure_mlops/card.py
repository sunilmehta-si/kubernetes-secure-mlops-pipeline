"""A model card for every registered version: what it is for, what it was trained on, how it did, and its limits.

Written from the run's own records, so the card cannot drift from the evidence behind it.
"""
from __future__ import annotations

from .config import TrainConfig

LIMITS = [
    "Trained on synthetic tickets (secure_mlops/data.py); scores describe that distribution, not a real help desk.",
    "English only. Tickets that mention two teams are labelled by the first topic, so recall on mixed tickets is lower.",
    "Not a decision about people: it routes tickets to a queue, and a human handles every ticket.",
]


def model_card(name: str, version: str, config: TrainConfig, fingerprints: dict, evaluation: dict, decision: dict,
               provenance: dict | None = None, risk=None) -> str:
    gate = "passed" if decision["passed"] else "failed: " + ", ".join(decision["failed"])
    # the use the risk register approved (gate G0), when there is an entry; the teams are the ones it was scored on
    intended = risk.intended_use.strip() if risk is not None else "Route customer support tickets to the owning team."
    lines = [f"# Model card: {name} v{version}", "",
             f"**Intended use:** {intended} Teams: {', '.join(evaluation['recall_by_label'])}.", "",
             "## Provenance", "",
             f"- Parameters: `{config.params_hash()}` (TF-IDF 1-{config.ngram_max} grams, logistic regression, C={config.c})"]
    if risk is not None:
        lines += [f"- Risk register: tier **{risk.risk_tier}**, owner {risk.owner}, "
                  f"human in the loop: {'yes' if risk.human_in_the_loop else 'no'}, review due {risk.review_by}"]
        lines += [f"- Not for: {item}" for item in risk.out_of_scope]
    lines += [f"- Data, {split}: `{fp}`" for split, fp in sorted(fingerprints.items())]
    if provenance:
        commit, state = provenance.get("code.git_commit", "unknown"), provenance.get("code.git_dirty")
        # "unknown" when git status failed or there was no checkout: a check that was not made does not prove it clean
        dirty = {"true": " (uncommitted changes: not reproducible from the commit)", "false": ""}.get(
            state, "" if commit == "unknown" else " (not known whether it had uncommitted changes)")
        lines += [f"- Code: commit `{commit}`{dirty}",
                  f"- Environment: Python {provenance.get('env.python')}, image `{provenance.get('env.image')}`, "
                  f"packages `{provenance.get('env.deps_hash')}`"]
    if not decision["compared_with_champion"]:            # what the gate did, as the gate report reads it
        judged = " (first model, floors only)"
    elif decision.get("champion_version"):
        judged = f" (against champion v{decision['champion_version']})"
    else:
        judged = " (against the champion)"
    lines += [f"- Evaluation gate: {gate}{judged}",
              "", "## Results on the test split", "",
              # four decimals, as evaluate rounds and the gate judges: three would show 0.8996 as 0.900 beside a failed
              # 0.90 floor
              f"{evaluation['n']} tickets: accuracy {evaluation['accuracy']:.4f}, macro F1 {evaluation['macro_f1']:.4f}, "
              f"calibration error {evaluation['calibration_error']:.4f}"
              + (f", p95 latency {evaluation['latency_ms']['p95']:.2f} ms." if "latency_ms" in evaluation else "."),
              "", "| Team | Recall |", "|---|---|"]
    lines += [f"| {lab} | {r:.4f} |" for lab, r in evaluation["recall_by_label"].items()]
    lines += ["", "| Slice | Tickets | Macro F1 |", "|---|---|---|"]
    lines += [f"| {s} | {v['n']} | {v['macro_f1']:.4f} |" for s, v in sorted(evaluation["slices"].items())]
    lines += ["", "## Limits", ""] + [f"- {item}" for item in LIMITS]
    return "\n".join(lines) + "\n"
