"""Collect independent retrieval, answer, and citation results for the PRD questions."""

import argparse
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import UUID

PRD_SECTION = "## 首轮评测与验收"


def read_questions(prd: Path) -> dict[int, str]:
    _, separator, section = prd.read_text(encoding="utf-8-sig").partition(PRD_SECTION)
    rows = re.findall(r"^\|\s*(\d+)\s*\|\s*([^|\n]+?)\s*\|", section, re.MULTILINE)
    ids = [int(number) for number, _ in rows]
    if not separator or not ids or ids != list(range(1, len(rows) + 1)):
        raise ValueError("The PRD must have a numbered test-question table")
    return {int(number): question for number, question in rows}


def call(base_url: str, path: str, question: str | None = None) -> dict:
    data = None if question is None else json.dumps({"question": question}).encode("utf-8")
    request = Request(base_url + path, data=data, headers={"Content-Type": "application/json"})
    start = perf_counter()
    try:
        with urlopen(request, timeout=75) as response:
            result = {"status": response.status, "body": json.load(response)}
    except HTTPError as error:
        with error:
            try:
                payload = json.load(error)
            except (ValueError, OSError):
                payload = None
        result = {"status": error.code, "body": payload}
    except (URLError, OSError, ValueError) as error:
        result = {"status": None, "error": type(error).__name__}
    return {**result, "elapsed_ms": round((perf_counter() - start) * 1000)}


def run(base_url: str, questions: dict[int, str], output: Path) -> bool:
    started = datetime.now(UTC).isoformat()
    rows = {number: {"id": number, "question": question} for number, question in questions.items()}
    for route in ("retrieve", "ask"):
        for number, question in questions.items():
            result = call(base_url, f"/{route}", question)
            rows[number][route] = result
            print(f"{route} #{number}: HTTP {result['status']} ({result['elapsed_ms']} ms)", flush=True)

    sources = {}
    for row in rows.values():
        if row["ask"]["status"] != 200:
            continue
        cited = {
            str(UUID(source_id))
            for check in row["ask"]["body"]["checks"]
            for source_id in check["source_ids"]
        }
        for source_id in sorted(cited):
            if source_id not in sources:
                sources[source_id] = call(base_url, f"/sources/{source_id}")

    report = {"started_at": started, "questions": list(rows.values()), "sources": sources}
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(f"Saved {len(rows)} questions and {len(sources)} cited sources", flush=True)
    return all(row[route]["status"] == 200 for row in rows.values() for route in ("retrieve", "ask")) and all(
        result["status"] == 200 for result in sources.values()
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="URL of the isolated evaluation API")
    parser.add_argument("--prd", type=Path, default=Path("PRD.md"))
    parser.add_argument("--output", type=Path, required=True, help="New local JSON report path")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output already exists")
    if not args.output.parent.is_dir():
        parser.error("output directory must exist")
    try:
        questions = read_questions(args.prd)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    raise SystemExit(0 if run(args.base_url.rstrip("/"), questions, args.output) else 1)


if __name__ == "__main__":
    main()
