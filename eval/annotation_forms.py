"""Convert owner-written historical annotations to the existing rubric contract."""

import re
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from eval.datasets.paths import HISTORICAL_SUITES, REAL_SUITE_SIZE, HistoricalSuite
from eval.datasets.schema import Issue, State, load_rubrics


IDS = tuple(str(number) for number in range(1, REAL_SUITE_SIZE + 1))
QUESTION_HEADER = ("编号", "测试问题", "预期行为与判定要点")
PILOT_HEADER = ("PRD 题号", "预期状态", "应命中的证据", "人工判分要点")
POINT_PREFIXES = {
    "核对": "action", "适用": "applicability", "判断": "interpretation",
    "交接": "escalation", "追问": "clarify_option",
}
DEFAULT_POINT_KIND = {"answer": "action", "clarify": "clarify_option", "insufficient": "interpretation"}
STATE_TYPES = {"answer": "direct", "clarify": "clarify", "insufficient": "insufficient"}
BULLET = re.compile(r"^\s*(?:[-*•]\s+|\d+[、．]\s*|\d+\.\s+|\d+\.(?!\d))")
KEYWORDS = re.compile(r"^(.*?)\s*【关键词[：:]\s*(.*?)】$")


class FormModel(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class SourceDraft(FormModel):
    doc: str = ""
    heading: str = ""


class CaseDraft(FormModel):
    state: State | None = None
    points: str = ""
    sources: list[SourceDraft] = Field(default_factory=list)
    applicability: str = ""
    exclusions: str = ""
    forbidden: str = ""
    known: str = ""
    missing: str = ""
    followups: str = ""
    legacy_ids: str = ""
    similar: bool = False
    note: str = ""


class SuiteDraft(FormModel):
    annotator: str = ""
    date: str = ""
    cases: dict[str, CaseDraft] = Field(default_factory=dict)


def markdown_cells(line: str) -> tuple[str, ...]:
    line = line.strip()
    if not (line.startswith("|") and line.endswith("|")):
        return ()
    return tuple(cell.strip().replace(r"\|", "|") for cell in re.split(r"(?<!\\)\|", line[1:-1]))


def historical_table(path: Path, header: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    for index, line in enumerate(lines[:-1]):
        if markdown_cells(line) != header:
            continue
        divider = markdown_cells(lines[index + 1])
        if len(divider) != len(header) or not all(re.fullmatch(r":?-{3,}:?", item) for item in divider):
            continue
        rows = {}
        for row in lines[index + 2:]:
            cells = markdown_cells(row)
            if not cells:
                break
            if len(cells) != len(header) or cells[0] in rows:
                raise ValueError("Invalid historical table")
            rows[cells[0]] = cells[1:]
        if set(rows) == set(IDS):
            return rows
    raise ValueError("Historical table is incomplete")


def historical_reference(root: Path, suite: HistoricalSuite) -> dict[str, dict[str, str]]:
    if suite not in HISTORICAL_SUITES:
        raise ValueError("Unknown historical suite")
    docs = root / "docs"
    if suite == "expanded":
        rows = historical_table(docs / "evaluation-expansion.md", QUESTION_HEADER)
        return {number: {"question": row[0], "guidance": row[1]} for number, row in rows.items()}
    questions = historical_table(root / "PRD.md", QUESTION_HEADER)
    decisions = historical_table(docs / "evaluation-pilot.md", PILOT_HEADER)
    return {
        number: {"question": questions[number][0], "state": decisions[number][0],
                 "evidence": decisions[number][1], "guidance": decisions[number][2]}
        for number in IDS
    }


def natural_lines(text: str) -> list[str]:
    return [line for raw in text.splitlines() if (line := BULLET.sub("", raw).strip())]


def locate_sources(sources: list[SourceDraft]) -> list[dict] | None:
    locators = []
    for source in sources:
        doc = source.doc.strip()
        heading = source.heading.strip()
        if not doc and not heading:
            continue
        path = [part.strip() for part in re.split(r"[>＞→]", heading)]
        if not doc or not all(path):
            return None
        locators.append({"doc": doc, "heading_path": path})
    return locators


def point_entry(index: int, line: str, state: State | None) -> dict:
    matched = KEYWORDS.fullmatch(line)
    text, words = matched.groups() if matched else (line, "")
    prefix = re.match(r"^(核对|适用|判断|交接|追问)[：:]\s*", text)
    kind = POINT_PREFIXES[prefix[1]] if prefix else DEFAULT_POINT_KIND.get(state, "interpretation")
    if prefix:
        text = text[prefix.end():]
    elif matched and state != "clarify":
        kind = None
    point = {"id": f"p{index}", "kind": kind, "text": text, "check": "keywords" if matched else "manual"}
    if matched:
        point["all_of"] = [{"any_of": [word.strip() for word in re.split(r"[、，,]", group)]}
                           for group in re.split(r"[；;]", words)]
    return point


def compile_case(number: str, draft: CaseDraft, reference: dict[str, str], owner: SuiteDraft) -> tuple[dict, list[Issue]]:
    statement = reference.get("question", "")
    followups = [line.strip() for line in draft.followups.splitlines() if line.strip()]
    points = [point_entry(index, line, draft.state) for index, line in enumerate(natural_lines(draft.points), 1)]
    locators = locate_sources(draft.sources)
    kind = STATE_TYPES.get(draft.state)
    if followups:
        kind = "multi_turn"
    if draft.similar:
        kind = "similar_confusion"
    row = {
        "id": number, "type": kind, "turns": [{"user": line} for line in (statement, *followups)],
        "expected_state": draft.state,
        "gold": {"locators": locators or [], "legacy_chunk_ids": natural_lines(draft.legacy_ids)},
        "required_points": points,
        "applicability": {"must_state": natural_lines(draft.applicability), "must_not_apply": natural_lines(draft.exclusions)},
        "forbidden": [{"kind": "manual", "text": line, "check": "manual"} for line in natural_lines(draft.forbidden)],
        "annotator": owner.annotator, "date": owner.date, "note": draft.note,
    }
    if draft.state == "clarify":
        row["clarify"] = {"must_cover": [point["text"] for point in points], "must_not_ask": natural_lines(draft.known)}
    if draft.state == "insufficient":
        row["insufficient"] = {"must_say_missing": natural_lines(draft.missing)}
    issues = [(number, "gold.locators")] if locators is None else []
    return row, issues


def compile_suite(owner: SuiteDraft, references: dict[str, dict[str, str]]) -> tuple[bytes | None, list[Issue]]:
    if (set(owner.cases) - set(IDS)) or set(references) != set(IDS):
        return None, [("-", "dataset")]
    rows = []
    issues = []
    for number in IDS:
        row, field_issues = compile_case(number, owner.cases.get(number, CaseDraft()), references[number], owner)
        rows.append(row)
        issues.extend(field_issues)
    data = yaml.safe_dump(rows, allow_unicode=True, sort_keys=False).encode("utf-8")
    _, lint = load_rubrics(data)
    issues = list(dict.fromkeys(issues + lint))
    return (None if issues else data), issues
