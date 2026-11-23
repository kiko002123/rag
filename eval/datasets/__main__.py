import argparse
from pathlib import Path

import yaml

from eval.datasets.schema import case_id, load_rubrics, print_issues
from eval.datasets.schema import worksheet as blank_worksheet


def lint(paths: list[Path]) -> int:
    issues = []
    for path in paths:
        try:
            _, file_issues = load_rubrics(path.read_bytes())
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
    lint_parser.add_argument("paths", nargs="+", type=Path)
    worksheet_parser = commands.add_parser("worksheet")
    worksheet_parser.add_argument("--output", required=True, type=Path)
    worksheet_parser.add_argument("ids", nargs="+")
    args = parser.parse_args()
    if args.command == "lint":
        return lint(args.paths)
    return worksheet(args.ids, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
