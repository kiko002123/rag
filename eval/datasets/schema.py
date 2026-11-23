"""The P0 rubric contract, also the source of field names used in lint output."""

import re
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, ValidationError


CaseType = Literal["direct", "clarify", "insufficient", "similar_confusion", "multi_turn"]
State = Literal["answer", "clarify", "insufficient"]
PointKind = Literal["action", "applicability", "interpretation", "escalation", "clarify_option"]
CASE_ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}"
NonEmpty = Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1)]
Issue = tuple[str, str]


def case_id(value: object) -> str:
    if type(value) is int and value > 0:
        value = str(value)
    if isinstance(value, str) and re.fullmatch(CASE_ID_PATTERN, value):
        return value
    raise ValueError("Invalid ID")


ID = Annotated[str, BeforeValidator(case_id)]


class RubricField(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Turn(RubricField):
    user: Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"\S")]


class Locator(RubricField):
    doc: NonEmpty
    heading_path: list[NonEmpty] = Field(min_length=1)


class Gold(RubricField):
    locators: list[Locator]
    legacy_chunk_ids: list[UUID] = Field(default_factory=list)


class Synonyms(RubricField):
    any_of: list[NonEmpty] = Field(min_length=1)


class KeywordRule(RubricField):
    text: NonEmpty
    check: Literal["keywords", "manual"]
    all_of: list[Synonyms] = Field(default_factory=list, max_length=3)


class RequiredPoint(KeywordRule):
    id: ID
    kind: PointKind
    evidence: Literal["missing"] | None = None


class ForbiddenRule(KeywordRule):
    kind: NonEmpty
    check: Literal["keywords", "manual"] = "manual"


class Applicability(RubricField):
    must_state: list[NonEmpty] = Field(default_factory=list)
    must_not_apply: list[NonEmpty] = Field(default_factory=list)


class Clarification(RubricField):
    must_cover: list[NonEmpty] = Field(min_length=1)
    must_not_ask: list[NonEmpty] = Field(default_factory=list)


class Insufficiency(RubricField):
    must_say_missing: list[NonEmpty] = Field(min_length=1)


class Rubric(RubricField):
    id: ID
    type: CaseType
    turns: list[Turn] = Field(min_length=1)
    expected_state: State
    gold: Gold
    required_points: list[RequiredPoint] = Field(min_length=3, max_length=6)
    applicability: Applicability = Field(default_factory=Applicability)
    forbidden: list[ForbiddenRule]
    clarify: Clarification | None = None
    insufficient: Insufficiency | None = None
    annotator: NonEmpty
    date: date
    note: Annotated[str, StringConstraints(strict=True)]


FIELDS = frozenset().union(*(model.model_fields for model in (
    Rubric, Turn, Gold, Locator, RequiredPoint, Synonyms, ForbiddenRule, Applicability,
    Clarification, Insufficiency,
)))
STATES_BY_TYPE = {"direct": "answer", "clarify": "clarify", "insufficient": "insufficient"}


def invalid_fields(rubric: Rubric, *, allow_missing_evidence: bool = False) -> list[str]:
    fields = []
    if rubric.type in STATES_BY_TYPE and rubric.expected_state != STATES_BY_TYPE[rubric.type]:
        fields.append("expected_state")
    if rubric.expected_state == "answer" and not rubric.gold.locators:
        fields.append("gold.locators")
    if rubric.type == "multi_turn" and len(rubric.turns) < 2:
        fields.append("turns")
    if rubric.type == "similar_confusion" and not rubric.applicability.must_not_apply:
        fields.append("applicability.must_not_apply")
    if rubric.expected_state == "clarify" and rubric.clarify is None:
        fields.append("clarify.must_cover")
    if rubric.expected_state != "clarify" and rubric.clarify is not None:
        fields.append("clarify")
    if rubric.expected_state == "insufficient" and rubric.insufficient is None:
        fields.append("insufficient.must_say_missing")
    if rubric.expected_state != "insufficient" and rubric.insufficient is not None:
        fields.append("insufficient")

    seen = set()
    for index, point in enumerate(rubric.required_points):
        if point.id in seen:
            fields.append(f"required_points.{index}.id")
        seen.add(point.id)
        if point.evidence == "missing":
            if not allow_missing_evidence:
                fields.append(f"required_points.{index}.evidence")
        elif point.check == "keywords" and not point.all_of:
            fields.append(f"required_points.{index}.all_of")
    for index, rule in enumerate(rubric.forbidden):
        if rule.check == "keywords" and not rule.all_of:
            fields.append(f"forbidden.{index}.all_of")
    return fields


def load_rubrics(data: bytes, *, allow_missing_evidence: bool = False) -> tuple[list[Rubric], list[Issue]]:
    try:
        rows = yaml.safe_load(data)
    except (yaml.YAMLError, ValueError, RecursionError):
        return [], [("-", "dataset")]
    if not isinstance(rows, list) or not rows:
        return [], [("-", "dataset")]

    seen = set()
    cases = []
    issues = []
    for row in rows:
        try:
            number = case_id(row.get("id")) if isinstance(row, dict) else "-"
        except ValueError:
            number = "-"
        if number != "-":
            if number in seen:
                issues.append((number, "id"))
            seen.add(number)

        try:
            rubric = Rubric.model_validate(row)
        except ValidationError as error:
            for problem in error.errors(include_input=False, include_context=False, include_url=False):
                location = problem["loc"]
                if problem["type"] == "extra_forbidden":
                    location = location[:-1]
                field = ".".join(str(part) for part in location if isinstance(part, int) or part in FIELDS)
                issues.append((number, field or "schema"))
            continue
        issues.extend((number, field) for field in invalid_fields(rubric, allow_missing_evidence=allow_missing_evidence))
        cases.append(rubric)
    return ([] if issues else cases), list(dict.fromkeys(issues))


def print_issues(issues: list[Issue]) -> None:
    for number, field in issues:
        print(f"{number}\t{field}")


def worksheet(ids: list[str]) -> list[dict]:
    return [
        {
            "id": number,
            "type": None,
            "turns": [{"user": None}],
            "expected_state": None,
            "gold": {"locators": [{"doc": None, "heading_path": [None]}], "legacy_chunk_ids": []},
            "required_points": [
                {"id": None, "kind": None, "text": None, "check": None, "all_of": [{"any_of": [None]}]}
                for _ in range(3)
            ],
            "applicability": {"must_state": [], "must_not_apply": []},
            "forbidden": [],
            "clarify": None,
            "insufficient": None,
            "annotator": None,
            "date": None,
            "note": None,
        }
        for number in ids
    ]
