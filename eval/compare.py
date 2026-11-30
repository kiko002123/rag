"""Compare only the four P0 metrics from shareable summaries."""

import argparse
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from eval.datasets.paths import PILOT_BASELINE_COMMIT
from eval.datasets.schema import CaseType, ID, Issue, State, print_issues
from eval.provenance import Trace


class Shareable(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, strict=True)


class Row(Shareable):
    id: ID
    type: CaseType
    expected_state: State
    actual_state: State | None
    gold_rank: int | None = Field(ge=1)
    citation_valid: bool | None
    required_points_hit: int | None = Field(ge=0)
    required_points_total: int = Field(ge=0, le=6)
    elapsed_ms: int = Field(ge=0)
    failure_category: Literal[
        "parsing", "chunking", "retrieval", "reranking", "generation", "citation", "missing_material",
    ] | None


class Summary(Trace):
    runs: list[Annotated[list[Row], Field(min_length=1)]] = Field(min_length=1, max_length=3)


class Decisions(Shareable):
    flaky_ids: list[ID] = Field(default_factory=list)
    adjacent_rank_ids: list[ID] = Field(default_factory=list)


def complete_rows(summary: Summary) -> tuple[dict[str, list[Row]], list[Issue]]:
    entries = {row.id: [] for row in summary.runs[0]}
    issues = []
    for run in summary.runs:
        actual = {row.id for row in run}
        issues.extend((number, "id") for number in sorted(actual ^ entries.keys()))
        if len(actual) != len(run):
            issues.append(("-", "id"))
        for row in run:
            if row.id in entries:
                entries[row.id].append(row)
            if row.actual_state is None:
                issues.append((row.id, "actual_state"))
            if row.citation_valid is None:
                issues.append((row.id, "citation_valid"))
            if row.required_points_total < 3:
                issues.append((row.id, "required_points_total"))
            if row.required_points_hit is None or row.required_points_hit > row.required_points_total:
                issues.append((row.id, "required_points_hit"))
    return entries, issues


def stable_ranks(ranks: list[int | None], adjacent_approved: bool) -> bool:
    if len(set(ranks)) == 1:
        return True
    return adjacent_approved and None not in ranks and max(ranks) - min(ranks) <= 1


def regressions(reference: list[Row], current: Row) -> list[str]:
    fields = []
    if current.expected_state == "answer":
        baseline_rank = max(row.gold_rank if row.gold_rank is not None else float("inf") for row in reference)
        if current.gold_rank is None or current.gold_rank > min(3, baseline_rank):
            fields.append("gold_rank")
    if all(row.actual_state == row.expected_state for row in reference) and current.actual_state != current.expected_state:
        fields.append("actual_state")
    if current.required_points_hit < min(row.required_points_hit for row in reference):
        fields.append("required_points_hit")
    if all(row.citation_valid for row in reference) and not current.citation_valid:
        fields.append("citation_valid")
    return fields


def compare(baseline: Summary, current: Summary, decisions: Decisions | None = None) -> list[Issue]:
    if baseline.dataset == "dev-real-v2" or baseline.dataset != current.dataset:
        return [("-", "dataset")]
    if baseline.suite != current.suite:
        return [("-", "suite")]
    if baseline.dataset == "baseline-historical" and baseline.sut_commit != PILOT_BASELINE_COMMIT:
        return [("-", "sut_commit")]
    if baseline.rubric_sha256 != current.rubric_sha256:
        return [("-", "rubric_sha256")]
    if len(baseline.runs) != 3 or len(current.runs) not in (1, 3):
        return [("-", "runs")]
    reference, baseline_issues = complete_rows(baseline)
    observed, current_issues = complete_rows(current)
    issues = baseline_issues + current_issues
    issues.extend((number, "id") for number in sorted(reference.keys() ^ observed.keys()))
    if issues:
        return list(dict.fromkeys(issues))

    decisions = decisions or Decisions()
    for number, reference_rows in reference.items():
        current_rows = observed[number]
        metadata = ("type", "expected_state", "required_points_total")
        mismatches = [field for field in metadata
                      if len({getattr(row, field) for row in reference_rows + current_rows}) != 1]
        if mismatches:
            issues.extend((number, field) for field in mismatches)
            continue
        ranks = [row.gold_rank for row in reference_rows]
        if reference_rows[0].expected_state == "answer" and not stable_ranks(ranks, number in decisions.adjacent_rank_ids):
            issues.append((number, "gold_rank"))
            continue
        flaky = len({(row.actual_state, row.required_points_hit) for row in reference_rows}) != 1
        if flaky and number not in decisions.flaky_ids:
            issues.append((number, "flaky"))
            continue
        if flaky and len(current_rows) != 3:
            issues.append((number, "runs"))
            continue
        failures = [regressions(reference_rows, row) for row in current_rows]
        if flaky and sum(not fields for fields in failures) >= 2:
            continue
        issues.extend((number, field) for field in dict.fromkeys(field for fields in failures for field in fields))
    return issues


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--decisions", type=Path, default=Path("eval/baselines/p0/flaky.yaml"))
    args = parser.parse_args()
    try:
        baseline = Summary.model_validate_json(args.baseline.read_bytes())
        current = Summary.model_validate_json(args.current.read_bytes())
    except (OSError, ValidationError, ValueError):
        print_issues([("-", "summary")])
        return 1
    try:
        document = yaml.safe_load(args.decisions.read_bytes()) if args.decisions.exists() else {}
        decisions = Decisions.model_validate(document.get(baseline.rubric_sha256, {}))
    except (OSError, ValidationError, ValueError, yaml.YAMLError, AttributeError):
        print_issues([("-", "flaky")])
        return 1
    issues = compare(baseline, current, decisions)
    print_issues(issues)
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
