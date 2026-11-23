import argparse
from pathlib import Path

import yaml

from eval.datasets.schema import case_id, load_rubrics, print_issues
from eval.datasets.schema import worksheet as blank_worksheet
from eval.datasets.paths import REAL_SUITE_SIZE, REAL_SUITES, real_rubric


def lint(paths: list[Path], *, real_suite: str | None = None) -> int:
    issues = []
    for path in paths:
        try:
            rubrics, file_issues = load_rubrics(path.read_bytes(), allow_missing_evidence=real_suite == "dev-real-v2")
            if real_suite and not file_issues and len(rubrics) != REAL_SUITE_SIZE:
                file_issues = [("-", "dataset")]
        except (ValueError, OSError):
            file_issues = [("-", "dataset")]
        issues.extend(file_issues)
    print_issues(list(dict.fromkeys(issues)))
    return int(bool(issues))


def worksheet(ids: list[str], output: Path) -> int:
    try:
        numbers = [case_id(number) for number in ids]
    except ValueError:
        print_issues([("-", "id")])
        return 1
    if len(numbers) != len(set(numbers)):
        print_issues([(number, "id") for number in dict.fromkeys(numbers) if numbers.count(number) > 1])
        return 1
    try:
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            yaml.safe_dump(blank_worksheet(numbers), stream, sort_keys=False, allow_unicode=True)
    except (ValueError, OSError):
        print_issues([("-", "worksheet")])
        return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate rubrics or generate a blank marking worksheet.")
    commands = parser.add_subparsers(dest="command", required=True)
    lint_parser = commands.add_parser("lint")
    lint_parser.add_argument("paths", nargs="*", type=Path)
    lint_parser.add_argument("--real-suite", choices=REAL_SUITES)
    worksheet_parser = commands.add_parser("worksheet")
    worksheet_parser.add_argument("--output", required=True, type=Path)
    worksheet_parser.add_argument("ids", nargs="+")
    args = parser.parse_args()
    if args.command == "lint":
        if args.real_suite and not args.paths:
            try:
                return lint([real_rubric(args.real_suite)], real_suite=args.real_suite)
            except (ValueError, OSError, RuntimeError):
                print_issues([("-", "KB_EVAL_REAL_DIR")])
                return 1
        if not args.paths or args.real_suite:
            print_issues([("-", "dataset")])
            return 1
        return lint(args.paths)
    return worksheet(args.ids, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
