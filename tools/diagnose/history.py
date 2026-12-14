"""Git numstat only. Never read patches, subject lines, messages or case data."""
import json
import subprocess
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LABELS = ["产品功能", "界面", "知识接入", "评测与治理", "文档"]


def classify(path):
    if path.endswith(".md") or path.startswith("docs/") or path == "LICENSE":
        return "文档"
    if path.startswith(("app/web/", "prototype/")):
        return "界面"
    if path.startswith(("src/kb/connectors/", "src/kb/parsing/", "src/kb/chunking", "src/kb/enrich",
                        "src/kb/ocr", "src/kb/migration", "src/kb/sync", "src/kb/postgres_sync",
                        "scripts/auto_sync", "scripts/p2b-import", "app/word", "app/ingest",
                        "config/chunking", "config/sources", "db/")):
        return "知识接入"
    if path.startswith(("src/kb/test_storage", "src/kb/providers/replay", "src/kb/telemetry",
                        "src/kb/connector_check", "scripts/knowledge_gap_report")):
        return "评测与治理"
    if path.startswith(("app/", "src/kb/", "scripts/p2b_preview", "config/", "compose.", "Dockerfile",
                        "requirements.", ".env.")):
        return "产品功能"
    return "评测与治理"


def history():
    raw = subprocess.check_output(["git", "-c", "core.quotepath=false", "log", "HEAD",
                                   "--format=@%h", "--numstat", "-M"], cwd=ROOT).decode("utf8")
    commits = []
    for line in raw.splitlines():
        if line.startswith("@"):
            commits.append((line[1:], Counter(), Counter(), Counter()))
        elif line:
            plus, minus, path = line.split("\t", 2)
            if plus == "-":
                continue
            _, lines, code, areas = commits[-1]
            topic = classify(path)
            delta = int(plus) + int(minus)
            lines[topic] += delta
            if path.endswith((".py", ".js", ".css", ".html", ".sql", ".ps1", ".cmd", ".sh", ".ts")) or path == "Makefile":
                code[topic] += delta
            if path.startswith("app/web/"):
                areas["a_page"] += delta
    return commits


def total(commits):
    counts = Counter()
    changed = Counter()
    code = Counter()
    web = []
    for key, change, program, area in commits:
        winner = max(LABELS, key=lambda item: change[item]) if change.total() else "评测与治理"
        counts[winner] += 1
        changed.update(change)
        code.update(program)
        if area["a_page"]:
            web.append(key)
    return {"commits": len(commits), "lines": changed.total(), "code": code.total(), "page_commits": web,
            "themes": {name: [counts[name], changed[name], code[name]] for name in LABELS}}


if __name__ == "__main__":
    commits = history()
    print(json.dumps({"all": total(commits), "recent": total(commits[:30]),
                      "after_A": total(commits[:next(i for i, c in enumerate(commits) if c[0] == "e5e9bb8")])},
                     ensure_ascii=False, indent=2))
