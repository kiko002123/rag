"""Candidate retrieval, fusion and scope handling for P4."""

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.kb.domain import ProviderUnavailable, RankedChunk, RerankProvider


CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
LEXICON = CONFIG_DIR / "lexicon.txt"
WORD = re.compile(r"\bhttp\s*[1-5][0-9]{2}(?![a-z0-9])|[a-z0-9][a-z0-9_.:/-]*|[\u3400-\u9fff]+")
HTTP_CODE = re.compile(r"http\s*([1-5][0-9]{2})$")
SLOT = re.compile(r"(?<![\w])(?P<key>文档类型|系统|项目)\s*:\s*(?P<value>[\w.-]{1,64})(?![\w.-])")
DOC_TYPES = {"case": "case", "案例": "case", "manual": "manual", "产品手册": "manual",
             "faq": "faq", "常见问题": "faq", "sop": "sop", "操作规程": "sop", "other": "other"}
Profile = Literal["vector", "hybrid", "rerank", "filtered"]
PROFILES = ("vector", "hybrid", "rerank", "filtered")


class RetrievalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    candidate_limit: int = Field(ge=1, le=100)
    result_limit: int = Field(ge=1, le=20)
    rrf_k: int = Field(ge=1, le=120)
    per_case: int = Field(ge=1, le=2)
    nested_companions: int = Field(default=0, ge=0, le=2)
    case_backfill: Literal["off", "steps"] = "off"
    parent_context_chars: int = Field(ge=100, le=4000)
    parent_context: bool
    strict_project: bool

    @model_validator(mode="after")
    def validate_limits(self):
        if self.result_limit > self.candidate_limit:
            raise ValueError("result_limit exceeds candidate_limit")
        return self


@lru_cache(maxsize=1)
def load_retrieval() -> RetrievalConfig:
    return RetrievalConfig.model_validate(yaml.safe_load((CONFIG_DIR / "retrieval.yaml").read_bytes()))


@lru_cache(maxsize=1)
def lexicon() -> tuple[str, ...]:
    return tuple(line for text in LEXICON.read_text(encoding="utf-8").splitlines()
                 if (line := text.strip()) and not line.startswith("#"))


def index_signature() -> str:
    return sha256(b"p4-1\0" + LEXICON.read_bytes()).hexdigest()


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().strip()


@dataclass(frozen=True)
class Terms:
    tokens: tuple[str, ...]
    exact: tuple[str, ...]


def token(prefix: str, text: str) -> str:
    # The tsquery contains encoded lexemes only, including punctuation-bearing identifiers.
    return prefix + text.encode("utf-8").hex()


def index_terms(text: str) -> Terms:
    normalized = normalize(text)
    tokens, exact = [], []
    for match in WORD.finditer(normalized):
        value = match[0].rstrip(".:/-")
        if not value or len(value) > 128:
            continue
        if "\u3400" <= value[0] <= "\u9fff":
            pairs = (value[index:index + 2] for index in range(max(1, len(value) - 1)))
            tokens.extend(token("c", pair) for pair in pairs)
            continue
        value = " ".join(value.split())
        http = HTTP_CODE.fullmatch(value)
        if http:
            value = "http " + http[1]
        encoded = token("a", value)
        tokens.append(encoded)
        if any(character.isdigit() or character in "_.:/-" for character in value):
            exact.append(encoded)
    tokens.extend(token("w", word) for word in lexicon() if word in normalized)
    return Terms(tuple(dict.fromkeys(tokens)), tuple(dict.fromkeys(exact)))


@dataclass(frozen=True)
class QueryScope:
    model: str = ""
    system: str | None = None
    doc_type: str | None = None
    project: str | None = None
    strict_project: bool = False


def analyze_query(query: str) -> QueryScope:
    slots = {entry["key"]: entry["value"] for entry in SLOT.finditer(normalize(query))}
    return QueryScope(system=slots.get("系统"), doc_type=DOC_TYPES.get(slots.get("文档类型", "")),
                      project=slots.get("项目"))


def case_key(hit: RankedChunk) -> tuple:
    meta = hit.metadata
    return (meta.get("kb_source_id"), meta.get("kb_document_id") or hit.id,
            meta.get("source_version"), meta.get("case_id"))


def section_key(hit: RankedChunk) -> tuple:
    # Identically named cases and distinct subscenarios must never share an action.
    return (*case_key(hit), str(hit.metadata.get("section", "")).rpartition(" / ")[0])


def step_map(anchors: list[RankedChunk], steps: list[RankedChunk]) -> dict:
    wanted = {section_key(row) for row in anchors if row.metadata.get("kb_document_id")}
    result = {}
    for row in steps:
        if row.metadata.get("section_kind") == "steps" and section_key(row) in wanted:
            result.setdefault(section_key(row), row)
    return result


def nested_evidence(anchor: RankedChunk, rows: list[RankedChunk]) -> list[RankedChunk]:
    """B1.1 only. Require one unambiguous child group under a named scenario."""
    from src.kb.parsing.word import HEADING_KINDS, normalized_heading

    root = section_key(anchor)[-1]
    if not root or not all(case_key(anchor)) or anchor.metadata.get("section_kind") != "symptom":
        return []
    groups = {}
    for row in rows:
        if case_key(row) != case_key(anchor):
            continue
        parent = section_key(row)[-1]
        ancestor, _, group = parent.rpartition(" / ")
        if ancestor != root or not group:
            continue
        kind = row.metadata.get("section_kind")
        if kind == "symptom":
            return []
        if kind in ("steps", "diagnosis"):
            groups.setdefault(group, {}).setdefault(kind, row)
    if len(groups) != 1:
        return []
    group, kinds = next(iter(groups.items()))
    if HEADING_KINDS.get(normalized_heading(group)) != "steps" and len(kinds) != 2:
        return []
    return [kinds[k] for k in ("steps", "diagnosis") if k in kinds]


class CandidateIndex(Protocol):
    async def vector(self, vector: list[float], scope: QueryScope, limit: int) -> list[RankedChunk]: ...
    async def keyword(self, terms: Terms, scope: QueryScope, limit: int) -> list[RankedChunk]: ...
    async def parents(self, chunks: list[RankedChunk]) -> dict[str, str]: ...
    async def related_steps(self, anchors: list[RankedChunk], scope: QueryScope) -> list[RankedChunk]: ...
    async def related_sections(self, anchors: list[RankedChunk], scope: QueryScope) -> list[RankedChunk]: ...
    async def source(self, chunk_id: UUID, model: str): ...


@dataclass(frozen=True)
class SearchResult:
    chunks: list[RankedChunk]
    parents: dict[str, str]
    relaxed_filters: tuple[str, ...]
    vector_ids: tuple[str | None, ...]
    vector_distances: dict[str, float]
    keyword_ids: tuple[str | None, ...]
    rerank_scores: dict[str, float]


def fuse(vector: list[RankedChunk], keyword: list[RankedChunk], k: int, *, prefer_keyword: bool = False
         ) -> list[RankedChunk]:
    scores: Counter = Counter()
    records = {}
    for pathway in (keyword, vector):
        for rank, hit in enumerate(pathway, 1):
            records[hit.id] = hit
            scores[hit.id] += 1 / (k + rank)
    keyword_ranks = {hit.id: rank for rank, hit in enumerate(keyword)} if prefer_keyword else {}
    return [records[chunk_id] for chunk_id in sorted(records, key=lambda item: (
        -scores[item], keyword_ranks.get(item, len(keyword)), item or ""))]


class HybridRetriever:
    def __init__(self, index: CandidateIndex, config: RetrievalConfig, profile: Profile, model: str,
                 reranker: RerankProvider | None = None):
        self.index = index
        self.config = config
        self.profile = profile
        self.model = model
        self.reranker = reranker

    async def search(self, question: str, embedding: list[float], *, limit: int | None = None,
                     chosen: RankedChunk | None = None) -> SearchResult:
        if limit is not None and limit < 1:
            raise ValueError("Retrieval limit must be positive")
        scope = analyze_query(question) if self.profile == "filtered" else QueryScope()
        scope = replace(scope, model=self.model, strict_project=self.config.strict_project)
        terms = index_terms(question) if self.profile != "vector" else Terms((), ())
        vector, keyword = await self.recall(embedding, terms, scope)
        relaxed = ()
        if not (vector or keyword) and (scope.system or scope.doc_type):
            relaxed = tuple(name for name in ("system", "doc_type") if getattr(scope, name))
            scope = replace(scope, system=None, doc_type=None)
            vector, keyword = await self.recall(embedding, terms, scope)
        ranked = fuse(vector, keyword, self.config.rrf_k, prefer_keyword=bool(terms.exact))
        count = self.config.result_limit if limit is None else min(limit, self.config.result_limit)
        ranked, rerank_scores = await self.rerank(question, ranked[:self.config.candidate_limit])
        if scope.project and not scope.strict_project:
            ranked = [hit for _, hit in sorted(enumerate(ranked), key=lambda entry: (
                entry[0] - (1.1 if entry[1].metadata.get("project_key") == scope.project else 0), entry[0]))]
        if self.config.case_backfill == "steps" and self.profile != "vector":
            if chosen and not relaxed:
                restricted = scope.system or scope.doc_type or (scope.project and scope.strict_project)
                if not restricted or any(hit.id == chosen.id for hit in ranked):
                    ranked = [chosen, *(hit for hit in ranked if hit.id != chosen.id)]
            selected = await self.by_case(ranked, count, scope)
        else:
            counts: Counter = Counter()
            selected = []
            for hit in ranked:
                case = hit.metadata.get("kb_document_id") or hit.metadata.get("case_id") or hit.id
                if counts[case] < self.config.per_case:
                    counts[case] += 1
                    selected.append(hit)
                if len(selected) == count:
                    break
        parents = {} if not self.config.parent_context else {
            id: body[:self.config.parent_context_chars] for id, body in (await self.index.parents(selected)).items()
        }
        distances = {hit.id: hit.distance for hit in vector if hit.id is not None and hit.distance is not None}
        return SearchResult(selected, parents, relaxed, tuple(hit.id for hit in vector), distances,
                            tuple(hit.id for hit in keyword), rerank_scores)

    async def by_case(self, ranked: list[RankedChunk], count: int, scope: QueryScope):
        # Keep the winning rank of each case. Never infer a link by title.
        heads = {}
        for hit in ranked:
            heads.setdefault(case_key(hit), hit)
            if len(heads) == count:
                break
        if self.config.per_case == 1:
            return list(heads.values())
        symptoms = [hit for hit in heads.values() if hit.metadata.get("section_kind") == "symptom"
                    and hit.metadata.get("kb_document_id")]
        steps = step_map(symptoms, ranked)
        missing = [hit for hit in symptoms if section_key(hit) not in steps]
        if missing:
            steps.update(step_map(missing, await self.index.related_steps(missing, scope)))
        nested = {}
        if self.config.nested_companions:
            unresolved = [h for h in missing if section_key(h) not in steps]
            if unresolved:
                rows = await self.index.related_sections(unresolved, scope)
                for h in unresolved:
                    if evidence := nested_evidence(h, rows):
                        nested[section_key(h)] = evidence[:self.config.nested_companions]
        selected = []
        for head in heads.values():
            selected.append(head)
            selected.extend(nested.get(section_key(head), ()))
            if step := steps.get(section_key(head)):
                selected.append(step)
        # A nested companion follows its own anchor, even outside initial recall.
        if nested:
            return selected
        # Membership is by case. Keep the fusion order for all independently
        # recalled chunks so a companion does not outrank a stronger action.
        positions = {hit.id: n for n, hit in enumerate(ranked)}
        return sorted(selected, key=lambda hit: positions.get(hit.id, len(ranked)))

    async def recall(self, embedding, terms: Terms, scope: QueryScope):
        size = self.config.candidate_limit
        vector = await self.index.vector(embedding, scope, size)
        keyword = await self.index.keyword(terms, scope, size) if terms.tokens else []
        return vector, keyword

    async def rerank(self, query: str, ranked: list[RankedChunk]) -> tuple[list[RankedChunk], dict[str, float]]:
        if self.profile not in {"rerank", "filtered"} or not self.reranker or not ranked:
            return ranked, {}
        try:
            scores = await self.reranker.arerank(query, [hit.page_content for hit in ranked])
        except (ProviderUnavailable, TimeoutError):
            return ranked, {}
        try:
            unique = dict(scores)
            if not unique or len(unique) != len(scores) or any(
                type(index) is not int or not 0 <= index < len(ranked) or not math.isfinite(score)
                for index, score in unique.items()
            ):
                return ranked, {}
        except (TypeError, ValueError, OverflowError):
            return ranked, {}
        order = sorted(unique, key=lambda index: (-unique[index], index))
        order.extend(index for index in range(len(ranked)) if index not in unique)
        return [ranked[index] for index in order], {ranked[index].id: unique[index] for index in unique
                                                   if ranked[index].id is not None}

    async def source(self, chunk_id: UUID):
        return await self.index.source(chunk_id, self.model)
