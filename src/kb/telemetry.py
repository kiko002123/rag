"""Append small, local diagnostics without coupling requests to a database table."""

import json
import logging
import math
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

from src.kb.parsing.redaction import Redaction


DEFAULT_EVENTS = Path("var/rag/events.jsonl")
SUMMARY_CHARS = 160
UNSAFE_TEXT = (
    (re.compile(r"(?i)\b(?:https?|file|postgres(?:ql)?|redis|amqp|s3)://[^\s，；,;]+"), "[URL]"),
    (re.compile(r"(?i)\b(?:bearer|basic)\s+[a-z0-9._~+/=-]+"), "[CREDENTIAL]"),
    (re.compile(r"""(?i)(?:\b(?:authorization|password|passwd|token|secret|api[_ -]?key)\b|密码|口令|密钥|账号|用户名)
                  ["']?\s*[:=]\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s，；,;]+)""", re.VERBOSE), "[CREDENTIAL]"),
    (re.compile(r"(?i)(?<![\w])(?:sk-[a-z0-9_-]{8,}|gh[pousr]_[a-z0-9]{10,}|github_pat_[a-z0-9_]{10,})"),
     "[CREDENTIAL]"),
    (re.compile(r"(?i)\b[A-Z0-9.!#$%&'*+/=?^_{|}~-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b"), "[EMAIL]"),
)
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
logger = logging.getLogger(__name__)


def sanitize_query(question: str, redaction: Redaction) -> str:
    clean = unicodedata.normalize("NFKC", question)
    for pattern, replacement in UNSAFE_TEXT:
        clean = pattern.sub(replacement, clean)
    clean, _ = redaction.mask(clean)
    return " ".join(CONTROL.sub(" ", clean).split())[:SUMMARY_CHARS]


def elapsed_ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)


@dataclass
class AskMetrics:
    retrieval_ms: float | None = None
    highest_recall_score: float | None = None

    def observe_distances(self, distances) -> None:
        self.highest_recall_score = max((round(1 - value, 6) for value in distances
                                         if value is not None and math.isfinite(value)), default=None)


class EventLog:
    def __init__(self, path: Path, redaction_file: Path | None = None):
        self.path = path
        self.redaction: Redaction | None
        try:
            names = [] if redaction_file is None else [
                name for line in redaction_file.read_text(encoding="utf-8-sig").splitlines()
                if (name := line.strip()) and not name.startswith("#")
            ]
            self.redaction = Redaction.for_names(names)
        except (OSError, ValueError, re.error):
            logger.warning("telemetry_redaction_unavailable")
            self.redaction = None

    def write(self, event: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = (json.dumps({**event, "timestamp": datetime.now(UTC).isoformat()}, ensure_ascii=False,
                                  allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8")
            mode = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0)
            descriptor = os.open(self.path, mode, 0o600)
            try:
                if os.write(descriptor, payload) != len(payload):
                    raise OSError("short telemetry append")
            finally:
                os.close(descriptor)
        except (OSError, TypeError, ValueError):
            logger.warning("telemetry_write_failed")

    def record_ask(self, question: str, status: str, profile: str, metrics: AskMetrics, duration: float) -> None:
        summary = sanitize_query(question, self.redaction) if self.redaction is not None else None
        self.write({"event": "ask", "status": status, "retrieval_profile": profile, "query_summary": summary,
                    "retrieval_ms": metrics.retrieval_ms, "highest_recall_score": metrics.highest_recall_score,
                    "elapsed_ms": duration})
