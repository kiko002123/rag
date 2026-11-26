"""Run the offline P0 checks and prepare historical evaluation handoffs."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError

from eval.compare import Decisions, Summary, compare, complete_rows
from eval.datasets.paths import (
    HISTORICAL_SUITES, PILOT_BASELINE_COMMIT, REAL_SUITE_SIZE, REPO, outside_repo,
)
from eval.provenance import Provenance


SNAPSHOT = re.compile(r"[a-zA-Z0-9][.a-zA-Z0-9_-]{0,79}")


def run_module(module: str, *args: str) -> int:
    return subprocess.run(
        [sys.executable, "-B", "-m", module, *args], cwd=REPO, check=False,
    ).returncode


def verify() -> int:
    checks = (
        ("app.pilot_config",),
        ("eval.datasets", "lint", "fixtures/synthetic/judge.yaml", "eval/datasets/dev-synthetic.yaml"),
        ("unittest", "discover", "-s", "tests"),
    )
    for check in checks:
        result = run_module(*check)
        if result:
            return result
    return 0


def snapshots(document: dict) -> dict[str, str]:
    if not isinstance(document, dict) or document.keys() != set(HISTORICAL_SUITES):
        raise ValueError("snapshot_ids")
    if any(not isinstance(value, str) or not SNAPSHOT.fullmatch(value) for value in document.values()):
        raise ValueError("snapshot_ids")
    return document


def load_snapshots(folder: Path, original: str | None, expanded: str | None) -> dict[str, str]:
    path = folder / "snapshot-ids.json"
    recorded = snapshots(json.loads(path.read_bytes())) if path.is_file() else None
    if original is None and expanded is None and recorded is not None:
        return recorded
    stated = snapshots({"original": original, "expanded": expanded})
    if recorded is not None and recorded != stated:
        raise ValueError("snapshot_ids.mismatch")
    return stated


def collect(args: argparse.Namespace) -> int:
    if not args.authorized:
        raise ValueError("collect_requires_approved_local_evaluation")
    snapshot_ids = snapshots({"original": args.original_snapshot, "expanded": args.expanded_snapshot})
    run_dir = outside_repo(args.run_dir)
    inputs = [
        (suite, getattr(args, f"{suite}_url"), outside_repo(getattr(args, f"{suite}_provenance")))
        for suite in HISTORICAL_SUITES
    ]
    commits = set()
    for suite, url, path in inputs:
        try:
            parsed = urlsplit(url)
            if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not parsed.port
                    or parsed.username is not None or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment):
                raise ValueError
            trace = Provenance.model_validate_json(path.read_bytes())
        except (OSError, ValueError):
            raise ValueError(f"{suite}.provenance_or_url") from None
        commits.add((trace.sut_commit, trace.eval_tool_commit))
    if len(commits) != 1 or (args.kind == "baseline" and next(iter(commits))[0] != PILOT_BASELINE_COMMIT):
        raise ValueError("sut_commit")
    if run_dir.exists():
        raise ValueError("run_dir.already_exists")
    for suite in HISTORICAL_SUITES:
        result = run_module("eval.datasets", "lint", "--real-suite", suite)
        if result:
            return result
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    write_json(run_dir / "snapshot-ids.json", snapshot_ids)
    for suite, url, provenance in inputs:
        print(f"{suite}\tcollect", flush=True)
        result = run_module(
            "scripts.evaluate", "collect", "--real-suite", suite, "--base-url", url,
            "--output", str(run_dir), "--repeat", str(args.repeat), "--provenance", str(provenance),
        )
        if result:
            return result
    print("collection_complete")
    return 0


def finalize(run_dir: Path) -> int:
    run_dir = outside_repo(run_dir)
    status = 0
    for suite in HISTORICAL_SUITES:
        print(f"{suite}\tfinalize", flush=True)
        result = run_module("scripts.evaluate", "finalize", "--real-suite", suite, "--output", str(run_dir))
        status = status or result
    if not status:
        print("summaries_finalized")
    return status


def write_json(path: Path, data: dict) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(data, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def load_summaries(folder: Path, baseline: bool) -> dict[str, Summary]:
    result = {}
    for suite in HISTORICAL_SUITES:
        try:
            summary = Summary.model_validate_json((folder / "summary" / f"{suite}.json").read_bytes())
        except (OSError, ValidationError):
            raise ValueError(f"{suite}.summary_missing_or_invalid") from None
        if summary.dataset != "baseline-historical" or summary.suite != suite:
            raise ValueError(f"{suite}.dataset")
        if baseline and summary.sut_commit != PILOT_BASELINE_COMMIT:
            raise ValueError(f"{suite}.sut_commit")
        if baseline and len(summary.runs) != 3:
            raise ValueError(f"{suite}.runs")
        if len(summary.runs) not in (1, 3) or any(len(run) != REAL_SUITE_SIZE for run in summary.runs):
            raise ValueError(f"{suite}.rubric_count")
        _, issues = complete_rows(summary)
        if issues:
            for number, field in issues:
                print(f"{suite}\t{number}\t{field}\tincomplete", file=sys.stderr)
            raise ValueError(f"{suite}.not_finalized")
        result[suite] = summary
    if len({(value.sut_commit, value.eval_tool_commit) for value in result.values()}) != 1:
        raise ValueError("suite_commits")
    return result


def baseline_findings(summary: Summary) -> list[dict]:
    entries, _ = complete_rows(summary)
    findings = []
    for number, rows in entries.items():
        measurements = {
            "gold_rank": [row.gold_rank for row in rows],
            "actual_state": [row.actual_state for row in rows],
            "required_points_hit": [row.required_points_hit for row in rows],
            "citation_valid": [row.citation_valid for row in rows],
        }
        for field, values in measurements.items():
            if len(set(values)) > 1:
                findings.append({"id": number, "field": field, "result": "unstable", "runs": values})
        if not all(measurements["citation_valid"]):
            findings.append({"id": number, "field": "citation_valid", "result": "invalid",
                             "runs": measurements["citation_valid"]})
    return findings


def handoff(args: argparse.Namespace) -> int:
    baseline_dir = outside_repo(args.baseline)
    baseline_ids = load_snapshots(baseline_dir, args.original_snapshot, args.expanded_snapshot)
    baseline = load_summaries(baseline_dir, baseline=True)
    current = None
    if args.current is not None:
        current_dir = outside_repo(args.current)
        current_ids = load_snapshots(current_dir, args.current_original_snapshot, args.current_expanded_snapshot)
        if current_ids != baseline_ids:
            raise ValueError("snapshot_ids.mismatch")
        current = load_summaries(current_dir, baseline=False)
    decisions = yaml.safe_load(outside_repo(args.decisions).read_bytes()) if args.decisions else {}
    if not isinstance(decisions, dict):
        raise ValueError("decisions")
    comparisons = {}
    for suite, summary in baseline.items():
        if current is not None:
            adjudication = Decisions.model_validate(decisions.get(summary.rubric_sha256, {}))
            comparisons[suite] = [
                {"id": number, "field": field, "result": "failed"}
                for number, field in compare(summary, current[suite], adjudication)
            ]
    output = outside_repo(args.output)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    for label, summaries in (("baseline", baseline), ("current", current)):
        if summaries is None:
            continue
        folder = output / label
        folder.mkdir(mode=0o700)
        for suite, summary in summaries.items():
            write_json(folder / f"{suite}.json", summary.model_dump())
    failed = any(comparisons.values())
    report = {
        "snapshot_ids": baseline_ids,
        "baseline_findings": {name: baseline_findings(value) for name, value in baseline.items()},
        "compare": "not_run" if current is None else ("failed" if failed else "passed"),
        "comparison_findings": comparisons,
        "p0_signoff": "owner_review_required",
    }
    write_json(output / "report.json", report)
    print(f"handoff_ready\tcompare={report['compare']}\tp0_signoff=owner_review_required")
    return int(failed)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="run the offline checks with synthetic fixtures")
    collect_cli = commands.add_parser("collect", help="collect both suites against approved loopback instances")
    collect_cli.add_argument("--kind", choices=("baseline", "current"), required=True)
    collect_cli.add_argument("--run-dir", type=Path, required=True)
    collect_cli.add_argument("--repeat", type=int, choices=(1, 3), default=3)
    collect_cli.add_argument("--authorized", action="store_true")
    for suite in HISTORICAL_SUITES:
        collect_cli.add_argument(f"--{suite}-url", required=True)
        collect_cli.add_argument(f"--{suite}-provenance", type=Path, required=True)
        collect_cli.add_argument(f"--{suite}-snapshot", required=True)
    finalize_cli = commands.add_parser("finalize", help="after local review, export both shareable summaries")
    finalize_cli.add_argument("--run-dir", type=Path, required=True)
    handoff_cli = commands.add_parser("handoff", help="bundle existing summaries and optionally compare")
    handoff_cli.add_argument("--baseline", type=Path, required=True)
    handoff_cli.add_argument("--current", type=Path)
    handoff_cli.add_argument("--output", type=Path, required=True)
    handoff_cli.add_argument("--decisions", type=Path)
    for suite in HISTORICAL_SUITES:
        handoff_cli.add_argument(f"--{suite}-snapshot")
        handoff_cli.add_argument(f"--current-{suite}-snapshot")
    args = parser.parse_args(argv)
    if args.command == "verify":
        return verify()
    try:
        if args.command == "collect":
            if args.kind == "baseline" and args.repeat != 3:
                raise ValueError("baseline.runs")
            return collect(args)
        if args.command == "finalize":
            return finalize(args.run_dir)
        return handoff(args)
    except (OSError, ValidationError, yaml.YAMLError, json.JSONDecodeError):
        print("p0_workflow\tfile_or_schema_error", file=sys.stderr)
    except ValueError as error:
        print(f"p0_workflow\t{error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
