"""Reduce Playwright observations without treating viewport repeats as new conversations."""
import json
import math
from collections import Counter
from pathlib import Path
from statistics import median

from tools.diagnose.history import history, total

HERE = Path(__file__).with_name("evidence")


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8-sig"))


def times(rows, key):
    series = sorted(row[key] for row in rows if row.get(key) is not None)
    return [len(series), round(median(series), 3), round(series[math.ceil(len(series) * .95) - 1], 3)]


def browser_stats(view):
    dialogs = view["dialogs"]
    turns = [row for dialog in dialogs for row in dialog["turns"]]
    first = [dialog["turns"][0] for dialog in dialogs]
    follow = [(a, b) for dialog in dialogs for a, b in zip(dialog["turns"], dialog["turns"][1:])]
    clarifications = [t for t in turns if t["status"] == "clarify"]
    repeated = [b for a, b in follow if a["body"] == b["body"]]
    answered = [b for a, b in follow if a["actions"] and b["actions"]]
    screens = view["screens"]
    return {
        "sessions": len(first), "turns": len(turns), "first": Counter(r["status"] for r in first),
        "states": Counter(t["status"] for t in turns), "clarify_questions": Counter(r["gaps"] for r in clarifications),
        "average_clarify": len(clarifications) / len(first),
        "free_follow": sum(not b["selected"] and b["http"] == 200 for _, b in follow),
        "free_after_clarify": sum(a["status"] == "clarify" and not b["selected"] for a, b in follow),
        "identical_neighbors": len(repeated), "neighbors": len(follow),
        "same_action": sum(bool(a["actions"]) and a["actions"] == b["actions"] for a, b in follow),
        "answered_neighbors": len(answered), "messages": len({r["message"] for r in turns}),
        "message_max": Counter(r["message"] for r in turns).most_common(1)[0][1],
        "answer_without_explicit_condition": sum(r["message"].startswith("找到可核对") for r in turns),
        "non_200": sum(r["http"] != 200 for r in turns),
        "max_overflow": max(r["overflow"] for r in turns + screens),
        "send_below_view": sum(not r["sendVisible"] for r in turns),
        "min_control_height": min(r["minHeight"] for r in screens),
        "axe_violations": sum(len(r["violations"]) for r in screens),
        "first_ms": times(turns, "first"), "frame_ms": times(turns, "total"),
        "faults": {r["failure"]: [r["row"]["http"], round(r["row"]["first"], 2),
                                  round(r["row"]["total"], 2), r.get("retry", {}).get("http")] for r in view["faults"]},
    }


def summarize():
    mobile, desktop = read("360.json"), read("1280.json")
    for a, b in zip(mobile["dialogs"], desktop["dialogs"], strict=True):
        for x, y in zip(a["turns"], b["turns"], strict=True):
            assert x["payload"] == y["payload"] and x["body"] == y["body"]
    requests = read("timings.json")
    n = sum(len(d["turns"]) for d in mobile["dialogs"])
    assert len(requests) == 2 * (n + 5)
    baseline = []
    for start in (0, n + 5):
        series = requests[start:start + n]
        assert all(not r["fault"] and r["http"] == 200 for r in series)
        baseline.extend(series)
    commits = history()
    results = {
        "mobile": browser_stats(mobile), "desktop": browser_stats(desktop),
        "timings": {k: times(baseline if k == "backend" else [r for r in baseline if "generation" in r], k)
                    for k in ("retrieval", "generation", "validation", "backend")},
        "checks": {k: sum(r[k] for r in baseline) for k in ("citations", "valid", "unsupported", "unsafe")},
        "all": total(commits), "recent": total(commits[:30]),
    }
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    summarize()
