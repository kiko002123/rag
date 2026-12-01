"""Summarize local unsuccessful questions and current OCR alerts."""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

from src.kb.parsing.redaction import Redaction
from src.kb.telemetry import DEFAULT_EVENTS, sanitize_query


NEEDS_FOLLOWUP = {"clarify", "insufficient_evidence"}
ASK_STATUSES = NEEDS_FOLLOWUP | {"answered", "error"}


def build_report(lines, *, top: int) -> dict:
    statuses = Counter()
    question_counts: dict[str, Counter] = {}
    display: dict[str, str] = {}
    ocr_by_source = {}
    ocr_unavailable = False
    invalid_lines = 0
    redaction = Redaction.for_names([])
    for line in lines:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
            if not isinstance(item, dict):
                raise ValueError("unexpected event type")
        except (ValueError, RecursionError):
            invalid_lines += 1
            continue
        if item.get("event") == "ask":
            status, summary = item.get("status"), item.get("query_summary")
            if not isinstance(status, str) or status not in ASK_STATUSES:
                invalid_lines += 1
                continue
            statuses[status] += 1
            if status in NEEDS_FOLLOWUP and isinstance(summary, str):
                label = sanitize_query(summary, redaction)
                if label:
                    key = label.casefold()
                    display.setdefault(key, label)
                    question_counts.setdefault(key, Counter())[status] += 1
        elif item.get("event") == "auto_sync":
            ocr_unavailable = item.get("ocr_unavailable") is True
            sources = item.get("sources", [])
            if not isinstance(sources, list):
                invalid_lines += 1
                continue
            for row in sources:
                if not isinstance(row, dict) or not isinstance(row.get("source"), str):
                    invalid_lines += 1
                    continue
                if row.get("status") not in ("synchronized", "blocked"):
                    continue
                counts = row.get("ocr", {})
                count = counts.get("low_confidence", 0) if isinstance(counts, dict) else None
                if type(count) is int and count >= 0:
                    ocr_by_source[row["source"]] = count
                else:
                    invalid_lines += 1

    ranked = sorted(question_counts, key=lambda key: (-question_counts[key].total(), key))[:top]
    questions = [{"question": display[key], "total": question_counts[key].total(),
                  "clarify": question_counts[key]["clarify"],
                  "insufficient_evidence": question_counts[key]["insufficient_evidence"]} for key in ranked]
    return {"ask_counts": dict(sorted(statuses.items())), "top_questions": questions,
            "ocr": {"low_confidence": sum(ocr_by_source.values()),
                    "by_source": {name: count for name, count in sorted(ocr_by_source.items()) if count},
                    "engine_unavailable": ocr_unavailable}, "invalid_lines": invalid_lines}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path,
                        default=Path(os.environ.get("RAG_TELEMETRY_FILE") or DEFAULT_EVENTS))
    parser.add_argument("--top", type=int, default=10, help="Maximum number of questions in the report.")
    args = parser.parse_args(argv)
    if args.top < 1:
        parser.error("--top must be positive")
    try:
        with args.events.open(encoding="utf-8", errors="replace") as stream:
            report = build_report(stream, top=args.top)
    except FileNotFoundError:
        report = build_report((), top=args.top)
    except OSError:
        print("telemetry_read_failed", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
