"""Compare shareable development or independent test aggregates locally."""

import argparse
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from eval.compare import Shareable, Summary
from eval.provenance import Commit, Digest


Scope = Literal["dev", "test"]
Dataset = Literal["dev-synthetic", "dev-real-v2", "test"]
Count = Annotated[int, Field(ge=0)]
SCOPE_DATASETS = {"dev": {"dev-synthetic", "dev-real-v2"}, "test": {"test"}}
HARD_FIELDS = ("citation_invalid", "entity_whitelist_invalid")
QUALITY_FIELDS = ("state_correct", "evidence_rank_1", "evidence_top_3", "required_points_hit")
MAX_SUMMARY_BYTES = 16_384


class Counts(Shareable):
    observations: Annotated[int, Field(gt=0)]
    answerable: Count
    state_correct: Count
    evidence_rank_1: Count
    evidence_top_3: Count
    required_points_hit: Count
    required_points_total: Count
    citation_invalid: Count
    entity_whitelist_invalid: Count

    @model_validator(mode="after")
    def validate_totals(self):
        if not (
            self.evidence_rank_1 <= self.evidence_top_3 <= self.answerable <= self.observations
            and self.required_points_hit <= self.required_points_total
            and max(self.state_correct, self.citation_invalid, self.entity_whitelist_invalid) <= self.observations
        ):
            raise ValueError("Inconsistent counts")
        return self


class Aggregate(Shareable):
    schema_version: Literal["p6a-1"]
    dataset: Dataset
    rubric_sha256: Digest
    snapshot_sha256: Digest
    eval_tool_commit: Commit
    sut_commit: Commit
    repeats: Literal[1, 3]
    counts: Counts

    @model_validator(mode="after")
    def validate_rounds(self):
        totals = (self.counts.observations, self.counts.answerable, self.counts.required_points_total)
        if type(self.repeats) is not int or any(total % self.repeats for total in totals):
            raise ValueError("Inconsistent round sizes")
        return self


class IncompleteRun(ValueError):
    """Development results lack observations required for an aggregate."""


def dev_aggregate(summary: Summary, findings: list[dict], snapshot_sha256: str) -> Aggregate:
    """Export from the finalized grader results for this development run."""
    if summary.dataset not in SCOPE_DATASETS["dev"]:
        raise IncompleteRun("p6a_dataset")
    rows = [row for run in summary.runs for row in run]
    if any(row.required_points_hit is None or row.citation_valid is None for row in rows):
        raise IncompleteRun("p6a_incomplete")
    if any(item["result"] == "request_failed" and item["field"] != "citations" for item in findings):
        raise IncompleteRun("p6a_request_failed")

    answerable = [row for row in rows if row.expected_state == "answer"]
    return Aggregate(
        schema_version="p6a-1",
        dataset=summary.dataset,
        rubric_sha256=summary.rubric_sha256,
        snapshot_sha256=snapshot_sha256,
        eval_tool_commit=summary.eval_tool_commit,
        sut_commit=summary.sut_commit,
        repeats=len(summary.runs),
        counts=Counts(
            observations=len(rows),
            answerable=len(answerable),
            state_correct=sum(row.actual_state == row.expected_state for row in rows),
            evidence_rank_1=sum(row.gold_rank == 1 for row in answerable),
            evidence_top_3=sum(row.gold_rank is not None and row.gold_rank <= 3 for row in answerable),
            required_points_hit=sum(row.required_points_hit for row in rows),
            required_points_total=sum(row.required_points_total for row in rows),
            citation_invalid=sum(row.citation_valid is False for row in rows),
            entity_whitelist_invalid=sum(
                item["field"] == "entity_whitelist_valid" and item["result"] == "failed" for item in findings
            ),
        ),
    )


def unique_fields(pairs: list[tuple[str, object]]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Repeated JSON field")
    return fields


def load_aggregate(path: Path) -> Aggregate:
    if path.suffix.lower() != ".json" or not path.is_file():
        raise ValueError("Expected a JSON summary file")
    with path.open("rb") as stream:
        data = stream.read(MAX_SUMMARY_BYTES + 1)
    if len(data) > MAX_SUMMARY_BYTES:
        raise ValueError("Summary too large")
    return Aggregate.model_validate(json.loads(data, object_pairs_hook=unique_fields))


def comparison_issues(scope: Scope, baseline: Aggregate, current: Aggregate) -> list[dict]:
    scopes = [
        {"side": side, "field": "dataset", "reason": "wrong_scope"}
        for side, item in (("baseline", baseline), ("current", current))
        if item.dataset not in SCOPE_DATASETS[scope]
    ]
    if scopes:
        return scopes
    comparable = ("dataset", "rubric_sha256", "snapshot_sha256", "eval_tool_commit", "repeats")
    denominators = ("observations", "answerable", "required_points_total")
    mismatches = [field for field in comparable if getattr(baseline, field) != getattr(current, field)]
    mismatches.extend(f"counts.{field}" for field in denominators
                      if getattr(baseline.counts, field) != getattr(current.counts, field))
    return [{"field": field, "reason": "mismatch"} for field in mismatches]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=SCOPE_DATASETS, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    args = parser.parse_args(argv)

    report = {
        "scope": args.scope, "status": "invalid_input",
        "input_issues": [], "regressions": [], "hard_checks": [],
    }
    inputs = {}
    for side in ("baseline", "current"):
        try:
            inputs[side] = load_aggregate(getattr(args, side))
        except (OSError, ValueError, RecursionError):
            report["input_issues"].append({"side": side, "field": "summary", "reason": "invalid_summary"})
    if not report["input_issues"]:
        report["input_issues"] = comparison_issues(args.scope, **inputs)
    if report["input_issues"]:
        print(json.dumps(report))
        return 2

    counts = {side: item.counts.model_dump() for side, item in inputs.items()}
    before, after = counts["baseline"], counts["current"]
    delta = {field: after[field] - before[field] for field in before}
    report["dataset"] = inputs["baseline"].dataset
    report["metrics"] = {**counts, "delta": delta}
    report["regressions"] = [
        {"field": field, "baseline": before[field], "current": after[field]}
        for field in QUALITY_FIELDS if delta[field] < 0
    ]
    report["hard_checks"] = [
        {"side": side, "field": field, "observations": totals[field]}
        for side, totals in counts.items() for field in HARD_FIELDS if totals[field] > 0
    ]
    if report["hard_checks"]:
        report["status"] = "hard_check_failed"
    elif report["regressions"]:
        report["status"] = "regressed"
    else:
        report["status"] = "passed"
    print(json.dumps(report))
    return int(report["status"] != "passed")


if __name__ == "__main__":
    raise SystemExit(main())
