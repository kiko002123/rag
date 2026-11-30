"""Capture pilot observations and export a shareable summary without raw evidence."""

import argparse
import json
import os
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from eval import p6a
from eval.compare import Summary
from eval.datasets.paths import HISTORICAL_SUITES, REAL_SUITE_SIZE, REAL_SUITES, dataset_name, outside_repo, real_rubric
from eval.datasets.schema import Rubric, load_rubrics, print_issues
from eval.judges.rule_judge import Action, Evidence, Grade, Reply, judge
from eval.provenance import Digest, Provenance, Trace


LEGACY_CONTEXT_LIMIT = 5


class LegacySource(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    chunk_id: UUID
    case_id: str
    section: str
    text: str

    def evidence(self) -> Evidence:
        return Evidence(str(self.chunk_id), self.case_id, tuple(self.section.split(" / ")), self.text)


class LegacyCheck(BaseModel):
    action: str
    source_ids: list[UUID]


class LegacyResponse(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    status: str
    message: str
    missing_information: list[str]
    checks: list[LegacyCheck]
    candidates: list[LegacySource]

    def reply(self) -> Reply:
        return Reply(
            self.status, self.message,
            tuple(Action(check.action, tuple(map(str, check.source_ids))) for check in self.checks),
            tuple(self.missing_information),
        )


@dataclass(frozen=True)
class OutputPaths:
    full: Path
    summary: Path

    @property
    def capture(self) -> Path:
        return self.full / "capture.json"

    @property
    def manual(self) -> Path:
        return self.full / "manual.yaml"


def response_data(response):
    try:
        return json.load(response)
    except (ValueError, OSError, RecursionError):
        return None


def call(base_url: str, path: str, payload: dict | None = None) -> dict:
    start = perf_counter()
    status = body = None
    try:
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        request = Request(f"{base_url.rstrip('/')}{path}", data=data, headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=60) as response:
            status, body = response.status, response_data(response)
    except HTTPError as error:
        with error:
            status, body = error.code, response_data(error)
    except (URLError, OSError, ValueError):
        pass
    return {"status": status, "body": body, "elapsed_ms": round((perf_counter() - start) * 1000)}


def ask_result(response: dict) -> LegacyResponse | None:
    if response["status"] != 200:
        return None
    try:
        return LegacyResponse.model_validate(response["body"])
    except ValidationError:
        return None


def evidence_list(data: object) -> list[Evidence] | None:
    if not isinstance(data, list):
        return None
    try:
        return [LegacySource.model_validate(candidate).evidence() for candidate in data]
    except ValidationError:
        return None


def capture(base_url: str, rubric: Rubric) -> dict:
    start = perf_counter()
    messages = [turn.user for turn in rubric.turns]
    retrieval = call(base_url, "/retrieve", {"question": messages[0]}) if len(messages) == 1 else None
    responses = []
    for index, message in enumerate(messages):
        context = messages[:index]
        if len(context) > LEGACY_CONTEXT_LIMIT:
            context = [context[0], *context[-(LEGACY_CONTEXT_LIMIT - 1):]]
        responses.append(call(base_url, "/ask", {"question": message, "context": context}))
    final = ask_result(responses[-1])
    source_ids = set()
    if final:
        candidates = {source.chunk_id for source in final.candidates}
        source_ids = {str(chunk_id) for check in final.checks for chunk_id in check.source_ids if chunk_id in candidates}
    return {
        "id": rubric.id, "turns": messages, "retrieve": retrieval, "ask": responses,
        "sources": {chunk_id: call(base_url, f"/sources/{chunk_id}") for chunk_id in sorted(source_ids)},
        "elapsed_ms": round((perf_counter() - start) * 1000),
    }


def source_exists(chunk_id: str, response: dict) -> bool:
    if response["status"] != 200:
        return False
    try:
        return str(LegacySource.model_validate(response["body"]).chunk_id) == chunk_id
    except ValidationError:
        return False


def retrieval_candidates(observation: dict, final: LegacyResponse | None) -> list[Evidence]:
    retrieval = observation["retrieve"]
    if retrieval is not None:
        return (evidence_list(retrieval["body"]) or []) if retrieval["status"] == 200 else []
    if final:
        return [candidate.evidence() for candidate in final.candidates]
    body = observation["ask"][-1]["body"]
    detail = body.get("detail") if isinstance(body, dict) else None
    return (evidence_list(detail.get("candidates")) or []) if isinstance(detail, dict) else []


def score(rubric: Rubric, observation: dict, manual: dict) -> Grade:
    final = ask_result(observation["ask"][-1])
    active_points = [point for point in rubric.required_points if point.evidence != "missing"]
    return judge(
        rubric.model_copy(update={"required_points": active_points}),
        retrieval_candidates(observation, final), final.reply() if final else None,
        [source.evidence() for source in final.candidates] if final else [],
        {chunk_id for chunk_id, result in observation["sources"].items() if source_exists(chunk_id, result)},
        manual,
    )


def request_failures(observation: dict) -> list[str]:
    failures = []
    retrieval = observation["retrieve"]
    if retrieval is not None and (retrieval["status"] != 200 or evidence_list(retrieval["body"]) is None):
        failures.append("retrieve")
    failures.extend(f"turns.{index}" for index, response in enumerate(observation["ask"]) if not ask_result(response))
    if any(not source_exists(chunk_id, result) for chunk_id, result in observation["sources"].items()):
        failures.append("citations")
    return failures


def failure_category(rubric: Rubric, grade: Grade, failures: list[str]) -> str | None:
    if "retrieve" in failures or (rubric.expected_state == "answer" and grade.gold_rank is None):
        return "retrieval"
    if "citations" in failures or grade.citation_valid is False:
        return "citation"
    if (failures or not grade.state_matches or grade.entity_whitelist_valid is False
            or any(hit is False for hit in grade.points.values())
            or any(confirmed is False for confirmed in grade.conditions.values())):
        return "generation"
    return None


def summary_row(rubric: Rubric, observation: dict, grade: Grade, failures: list[str]) -> dict:
    return {
        "id": rubric.id, "type": rubric.type,
        "expected_state": rubric.expected_state, "actual_state": grade.actual_state,
        "gold_rank": grade.gold_rank, "citation_valid": grade.citation_valid,
        "required_points_hit": None if grade.pending else grade.required_points_hit,
        "required_points_total": len(grade.points), "elapsed_ms": observation["elapsed_ms"],
        "failure_category": failure_category(rubric, grade, failures),
    }


def evaluation_findings(grade: Grade, failures: list[str], expected_state: str) -> list[tuple[str, str]]:
    findings = [(field, "request_failed") for field in failures]
    if not grade.state_matches:
        findings.append(("actual_state", "failed"))
    if expected_state == "answer" and grade.gold_rank is None:
        findings.append(("gold_rank", "missing"))
    if grade.citation_valid is False:
        findings.append(("citation_valid", "failed"))
    if grade.entity_whitelist_valid is False:
        findings.append(("entity_whitelist_valid", "failed"))
    checks = {**{f"required_points.{point}": value for point, value in grade.points.items()}, **grade.conditions}
    for field, value in checks.items():
        if value is None:
            findings.append((field, "pending"))
        elif value is False:
            findings.append((field, "failed"))
    return findings


def export(
    rubrics: list[Rubric], capture_data: dict, reviews: dict,
) -> tuple[dict, dict, list[tuple[str, str]], list[dict]]:
    summary = {**Trace.model_validate(capture_data["trace"]).model_dump(), "runs": []}
    template = {}
    pending = []
    findings = []
    for index, observations in enumerate(capture_data["runs"], start=1):
        rows, review_run = [], {}
        for rubric, observation in zip(rubrics, observations, strict=True):
            if observation["id"] != rubric.id:
                raise ValueError("Capture ID does not match rubric")
            initial_grade = score(rubric, observation, {})
            fields = dict.fromkeys(initial_grade.pending)
            if fields:
                review_run[rubric.id] = fields
            review = reviews.get(index, {}).get(rubric.id, {})
            if not isinstance(review, dict) or any(
                field not in fields or (value is not None and type(value) is not bool) for field, value in review.items()
            ):
                raise ValueError("Invalid manual judgment")
            grade = score(rubric, observation, review) if review else initial_grade
            pending.extend((rubric.id, field) for field in grade.pending)
            failures = request_failures(observation)
            rows.append(summary_row(rubric, observation, grade, failures))
            findings.extend({"id": rubric.id, "run": index, "field": field, "result": result}
                            for field, result in evaluation_findings(grade, failures, rubric.expected_state))
        if review_run:
            template[index] = review_run
        summary["runs"].append(rows)
    return summary, template, list(dict.fromkeys(pending)), findings


def write_initial(path: Path, text: str) -> None:
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def write_summary(path: Path, summary: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", newline="\n", delete=False) as stream:
        temporary = Path(stream.name)
        json.dump(summary, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def collect(args, paths: OutputPaths, rubrics: list[Rubric], trace: Trace) -> int:
    paths.full.mkdir(mode=0o700, parents=True, exist_ok=False)
    capture_data = {
        "trace": trace.model_dump(),
        "runs": [[capture(args.base_url, rubric) for rubric in rubrics] for _ in range(args.repeat)],
    }
    summary, template, _, _ = export(rubrics, capture_data, {})
    write_initial(paths.capture, json.dumps(capture_data, ensure_ascii=False, indent=2) + "\n")
    write_initial(paths.manual, yaml.safe_dump(template, sort_keys=False))
    write_summary(paths.summary, summary)
    failures = list(dict.fromkeys((row["id"], field) for run in capture_data["runs"] for row in run
                                  for field in request_failures(row)))
    print_issues(failures)
    return int(bool(failures))


def finalize(
    paths: OutputPaths, rubrics: list[Rubric], digest: str, real_suite: str | None,
    *, p6a_snapshot_sha256: str | None = None,
) -> int:
    aggregate_path = paths.summary.parent / "p6a" / paths.summary.name
    if p6a_snapshot_sha256 is not None:
        if real_suite is not None:
            outside_repo(aggregate_path)
        if aggregate_path.exists() or aggregate_path.is_symlink():
            print_issues([("-", "p6a_summary_exists")])
            return 1
    capture_data = json.loads(paths.capture.read_bytes())
    try:
        trace = Trace.model_validate(capture_data["trace"])
    except (KeyError, TypeError, ValidationError):
        print_issues([("-", "provenance")])
        return 1
    if trace.dataset != dataset_name(real_suite) or (trace.suite is not None and trace.suite != real_suite):
        print_issues([("-", "dataset")])
        return 1
    if digest != trace.rubric_sha256:
        print_issues([("-", "rubric_sha256")])
        return 1
    reviews = yaml.safe_load(paths.manual.read_bytes())
    if not isinstance(reviews, dict) or any(not isinstance(run, dict) for run in reviews.values()):
        raise ValueError("Invalid manual sheet")
    summary, template, pending, findings = export(rubrics, capture_data, reviews)
    if any(index not in template or not template[index].keys() >= review.keys() for index, review in reviews.items()):
        raise ValueError("Invalid manual sheet")
    write_summary(paths.full / "findings.json", {"findings": findings})
    print_issues(pending)
    if pending:
        return 1
    write_summary(paths.summary, summary)
    if p6a_snapshot_sha256 is not None:
        try:
            aggregate = p6a.dev_aggregate(Summary.model_validate(summary), findings, p6a_snapshot_sha256)
        except p6a.IncompleteRun as error:
            print_issues([("-", str(error))])
            return 1
        except ValidationError:
            print_issues([("-", "p6a_summary_incomplete")])
            return 1
        write_summary(aggregate_path, aggregate.model_dump())
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    collector = commands.add_parser("collect")
    collector.add_argument("--base-url", default="http://127.0.0.1:18080")
    collector.add_argument("--repeat", type=int, choices=(1, 3), default=1)
    collector.add_argument("--provenance", type=Path)
    finalizer = commands.add_parser("finalize")
    finalizer.add_argument("--p6a-snapshot-sha256", help="also write a P6a aggregate for a development run")
    for command in (collector, finalizer):
        paths = command.add_mutually_exclusive_group(required=True)
        paths.add_argument("--rubric", type=Path)
        paths.add_argument("--real-suite", choices=REAL_SUITES)
        command.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    snapshot = getattr(args, "p6a_snapshot_sha256", None)
    if snapshot is not None:
        if args.real_suite in HISTORICAL_SUITES:
            print_issues([("-", "p6a_dataset")])
            return 1
        try:
            snapshot = TypeAdapter(Digest).validate_python(snapshot)
        except ValidationError:
            print_issues([("-", "p6a_snapshot_sha256")])
            return 1
    if args.command == "collect":
        try:
            provenance = Provenance.model_validate_json(args.provenance.read_bytes()) if args.provenance else None
        except (OSError, ValueError):
            provenance = None
        if provenance is None:
            print_issues([("-", "provenance")])
            return 1
    try:
        rubric_path = real_rubric(args.real_suite) if args.real_suite else args.rubric
        output = outside_repo(args.output) if args.real_suite else args.output
        suite_name = args.real_suite or rubric_path.stem
        paths = OutputPaths(output / "full" / suite_name, output / "summary" / f"{suite_name}.json")
        if args.real_suite:
            outside_repo(paths.full)
            outside_repo(paths.summary)
        data = rubric_path.read_bytes()
    except (OSError, RuntimeError, ValueError):
        print_issues([("-", "dataset")])
        return 1
    dataset = dataset_name(args.real_suite)
    rubrics, issues = load_rubrics(data, allow_missing_evidence=dataset == "dev-real-v2")
    if issues:
        print_issues(issues)
        return 1
    if args.real_suite and len(rubrics) != REAL_SUITE_SIZE:
        print_issues([("-", "dataset")])
        return 1
    digest = sha256(data).hexdigest()
    try:
        if args.command == "collect":
            trace = Trace(**provenance.model_dump(), run_date=date.today().isoformat(), rubric_sha256=digest,
                          dataset=dataset, suite=args.real_suite if dataset == "baseline-historical" else None)
            return collect(args, paths, rubrics, trace)
        return finalize(paths, rubrics, digest, args.real_suite, p6a_snapshot_sha256=snapshot)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError, RecursionError):
        print_issues([("-", "manual" if args.command == "finalize" else "output")])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
