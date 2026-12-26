"""The data contract: what every batch of tickets must satisfy before a model trains on it.

Row checks come from a pandera schema; dataset checks (enough examples of every team, no team swamping the rest,
no duplicated tickets, no personal data) are what make a training set usable, not just well-typed. Validation reports every failure
at once, row and dataset checks alike, so a broken export is fixed in one pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
import pandera.pandas as pa

from .data import CHANNELS, LABELS, TIERS
from .dataset import _same_to_the_model
from .pii import scan, summary as pii_summary


def _not_blank(min_length: int) -> pa.Check:
    """At least min_length characters besides surrounding whitespace: a blank id or ticket is not one."""
    return pa.Check(lambda s: s.str.strip().str.len() >= min_length, name=f"str_length({min_length}) without whitespace")


SCHEMA = pa.DataFrameSchema(
    {
        "ticket_id": pa.Column(str, _not_blank(1), unique=True),
        "text": pa.Column(str, [_not_blank(5), pa.Check.str_length(max_value=2000)]),
        "channel": pa.Column(str, pa.Check.isin(CHANNELS)),
        "tier": pa.Column(str, pa.Check.isin(TIERS)),
        "label": pa.Column(str, pa.Check.isin(LABELS)),
    },
    strict=True,        # an unexpected column usually means an export changed upstream
    coerce=False,
)
MIN_PER_LABEL = 20
MAX_LABEL_SHARE = 0.6
MAX_DUPLICATE_TEXT_SHARE = 0.25


@dataclass
class Report:
    rows: int
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def row_problems(frame: pd.DataFrame) -> list[str]:
    """The schema's checks alone: the columns, and what each row must hold. A part of a dataset, such as the recent
    tickets a retrain adds, must meet these even when it is too small for the dataset checks."""
    problems = []
    try:
        SCHEMA.validate(frame, lazy=True)
    except pa.errors.SchemaErrors as exc:
        cases = exc.failure_cases.fillna("")
        for (column, check), group in cases.groupby(["column", "check"], sort=True):
            values = group["failure_case"].astype(str).unique()[:3]
            # A ticket's text may hold personal data, and a report must not become a copy of it: give its length. So
            # for any value that holds some, such as an email used as a ticket id or a phone shifted into channel
            examples = ", ".join(f"{len(v)} characters" if column == "text" or _personal(column, v) else repr(v)
                                 for v in values)
            problems.append(f"{column or 'table'}: {check} failed for {len(group)} row(s), e.g. {examples}")
    return problems


def validate(frame: pd.DataFrame) -> Report:
    report = Report(rows=len(frame), problems=row_problems(frame))
    # Dataset checks run even when some rows failed, on every column that is there and holds text, so a broken export
    # is fixed in one pass: a bad channel in one row must not hide personal data in another.
    if _text_column(frame, "label"):
        counts = frame["label"].value_counts()
        for label in LABELS:
            if counts.get(label, 0) < MIN_PER_LABEL:
                report.problems.append(f"label: only {counts.get(label, 0)} '{label}' tickets (need {MIN_PER_LABEL})")
        if len(frame) and counts.max() / len(frame) > MAX_LABEL_SHARE:
            report.problems.append(f"label: '{counts.idxmax()}' is {counts.max() / len(frame):.0%} of tickets "
                                   f"(more than {MAX_LABEL_SHARE:.0%})")
    if _text_column(frame, "ticket_id"):
        # the id is free text, kept in every split file: an export keyed by the customer's email address
        # counted in Python: over no rows, pandas sums a text column's map to '' and not to 0
        emails = sum(_personal("ticket_id", v) for v in frame["ticket_id"])
        if emails:
            report.problems.append(f"ticket_id: {emails} ticket(s) contain personal data (email: {emails})")
    if _text_column(frame, "text"):
        rows, kinds, examples = pii_summary(frame["text"])
        if rows:
            found = ", ".join(f"{kind}: {n}" for kind, n in sorted(kinds.items()))
            report.problems.append(f"text: {rows} ticket(s) contain personal data ({found}), e.g. {'; '.join(examples)}")
        # as the model reads them (and as the leakage measure compares them): a copy in capitals is still a copy
        dup = _same_to_the_model(frame["text"]).duplicated().mean() if len(frame) else 0.0
        if dup > MAX_DUPLICATE_TEXT_SHARE:
            report.problems.append(f"text: {dup:.0%} of tickets duplicate another ticket's text "
                                   f"(more than {MAX_DUPLICATE_TEXT_SHARE:.0%})")
    return report


def _personal(column: str, value: str) -> bool:
    """Whether a value holds personal data. In a ticket id only an email address counts: a numeric id passes the
    card checksum one time in ten."""
    return any(f.kind == "email" or column != "ticket_id" for f in scan(value))


def _text_column(frame: pd.DataFrame, column: str) -> bool:
    return column in frame.columns and bool(frame[column].map(lambda v: isinstance(v, str)).all())
