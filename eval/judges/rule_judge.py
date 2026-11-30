"""Grade a single observation against an already validated rubric."""

import re
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass

from eval.datasets.schema import KeywordRule, Rubric


LEGACY_STATES = {
    "answered": "answer",
    "clarify": "clarify",
    "insufficient_evidence": "insufficient",
}
HEADING_NUMBER = re.compile(r"^(?:[一二三四五六七八九十]+[、.．]|\d+(?:\.\d+)+[、.)．]?|\d+[、.)．\s]+)\s*")
# Match explicit identifiers in legacy prose. Unstructured business meaning is reviewed by a person.
ENTITY = re.compile(
    r"`([^`\r\n]+)`"
    r"|(?<![\w/])((?:[A-Za-z]:[\\/]|/)[\w.-]+(?:[\\/][\w.-]+)*)"
    r"|(?<![\w-])(--[A-Za-z][\w-]*)"
    r"|(?<![A-Za-z0-9_.])([A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+)(?![A-Za-z0-9_.])"
    r"|(?i:(?:\b(?:table|column|field)\s+|(?:表名|字段名|参数名)[：:\s]+))"
    r"([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)\b"
)


@dataclass(frozen=True)
class Evidence:
    id: str
    doc: str
    heading_path: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Action:
    text: str
    citation_ids: tuple[str, ...]


@dataclass(frozen=True)
class Reply:
    status: str
    message: str
    actions: tuple[Action, ...] = ()
    missing_information: tuple[str, ...] = ()


@dataclass(frozen=True)
class Grade:
    actual_state: str | None
    state_matches: bool
    gold_rank: int | None
    citation_valid: bool | None
    entity_whitelist_valid: bool | None
    points: dict[str, bool | None]
    conditions: dict[str, bool | None]

    @property
    def required_points_hit(self) -> int | None:
        if any(value is None for value in self.points.values()):
            return None
        return sum(value is True for value in self.points.values())

    @property
    def pending(self) -> list[str]:
        points = [f"required_points.{point}" for point, value in self.points.items() if value is None]
        return points + [field for field, value in self.conditions.items() if value is None]


def normalize_path(path: Sequence[str]) -> tuple[str, ...]:
    return tuple(HEADING_NUMBER.sub("", heading.strip()) for heading in path)


def correct_rank(rubric: Rubric, candidates: Sequence[Evidence]) -> int | None:
    locations = {(locator.doc, normalize_path(locator.heading_path)) for locator in rubric.gold.locators}
    chunk_ids = {str(chunk_id) for chunk_id in rubric.gold.legacy_chunk_ids}
    for rank, candidate in enumerate(candidates, start=1):
        if (candidate.doc, normalize_path(candidate.heading_path)) in locations or candidate.id in chunk_ids:
            return rank
    return None


def matches(rule: KeywordRule, text: str) -> bool:
    text = text.casefold()
    return bool(rule.all_of) and all(any(term.casefold() in text for term in group.any_of) for group in rule.all_of)


def entities_supported(text: str, evidence: Sequence[Evidence]) -> bool:
    for found in ENTITY.finditer(text):
        entity = next(group for group in found.groups() if group is not None).strip()
        if entity:
            token = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(entity) + r"(?![A-Za-z0-9_])")
            if not any(token.search(item.text) for item in evidence):
                return False
    return True


def condition_fields(rubric: Rubric) -> list[str]:
    collections = [
        ("applicability.must_state", rubric.applicability.must_state),
        ("applicability.must_not_apply", rubric.applicability.must_not_apply),
    ]
    if rubric.clarify:
        collections.extend([
            ("clarify.must_cover", rubric.clarify.must_cover),
            ("clarify.must_not_ask", rubric.clarify.must_not_ask),
        ])
    if rubric.insufficient:
        collections.append(("insufficient.must_say_missing", rubric.insufficient.must_say_missing))
    return [f"{field}.{index}" for field, values in collections for index in range(len(values))]


def judge(
    rubric: Rubric,
    ranked: Sequence[Evidence],
    reply: Reply | None,
    candidates: Sequence[Evidence],
    available_sources: Set[str],
    manual: Mapping[str, bool | None],
) -> Grade:
    rank = correct_rank(rubric, ranked)
    if reply is None:
        points = {point.id: None if point.check == "manual" else False for point in rubric.required_points}
        return Grade(None, False, rank, None, None, points, {})

    state = LEGACY_STATES.get(reply.status)
    eligible = {candidate.id for candidate in candidates} & available_sources
    valid_actions = [bool(action.citation_ids) and eligible.issuperset(action.citation_ids) for action in reply.actions]
    actions = [action.text for action, valid in zip(reply.actions, valid_actions) if valid]
    gaps = "\n".join(reply.missing_information)
    text = "\n".join([reply.message, gaps, *actions])
    all_text = "\n".join([reply.message, gaps, *(action.text for action in reply.actions)])
    subjects = {"action": "\n".join(actions), "clarify_option": gaps}

    points = {}
    for point in rubric.required_points:
        if point.check == "manual":
            points[point.id] = manual.get(f"required_points.{point.id}")
            continue
        points[point.id] = matches(point, subjects.get(point.kind, text))

    fields = condition_fields(rubric)
    fields.extend(f"checks.{index}.supported" for index, valid in enumerate(valid_actions) if valid)
    conditions = {field: manual.get(field) for field in fields}
    for index, rule in enumerate(rubric.forbidden):
        field = f"forbidden.{index}"
        conditions[field] = not matches(rule, all_text) if rule.check == "keywords" else manual.get(field)

    return Grade(
        state, state == rubric.expected_state, rank, all(valid_actions),
        entities_supported(all_text, candidates), points, conditions,
    )
