"""Check and prepare a local source before making any index changes."""

import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import PurePosixPath

from src.kb.connectors import ConnectorError, SourceDocumentRef, stable_id
from src.kb.connectors.local_folder import Catalog, LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.parsing.redaction import DETERMINISTIC, Redaction
from src.kb.parsing.word import PARSER_VERSION, InvalidWord, parse_word


SAMPLE_SIZE = 20
SHINGLE_SIZE = 4


@dataclass(frozen=True)
class PreparedBlock:
    chunk_id: str
    text: str
    position: int


@dataclass
class PreparedDocument:
    ref: SourceDocumentRef
    content_hash: str
    report: dict = field(default_factory=dict)
    issues: set[str] = field(default_factory=set)
    blocks: list[PreparedBlock] = field(default_factory=list)
    signature: frozenset[str] = frozenset()
    duplicates: list[str] = field(default_factory=list)

    @property
    def eligible(self) -> bool:
        return not self.issues and bool(self.blocks)

    def public(self) -> dict:
        return {
            "document_id": self.ref.document_id,
            **self.report,
            "issues": sorted(self.issues),
            "similar_documents": sorted(self.duplicates),
            "eligible": self.eligible,
        }


def approval_id(source: SourcePolicy, catalog: Catalog) -> str:
    value = [source.fingerprint(), PARSER_VERSION,
             [[item.external_id, item.version_hint] for item in catalog.refs]]
    return sha256(json.dumps(value, separators=(",", ":")).encode("utf-8")).hexdigest()


def sample_refs(refs: list[SourceDocumentRef], seed: str) -> list[SourceDocumentRef]:
    if len(refs) <= SAMPLE_SIZE:
        return refs
    rng = random.Random(seed)
    groups = defaultdict(list)
    for ref in refs:
        groups[PurePosixPath(ref.external_id).parent].append(ref)
    groups = list(groups.values())
    rng.shuffle(groups)
    for group in groups:
        rng.shuffle(group)
    picked = []
    while groups and len(picked) < SAMPLE_SIZE:
        for group in groups:
            picked.append(group.pop())
            if len(picked) == SAMPLE_SIZE:
                break
        groups = [group for group in groups if group]
    return sorted(picked, key=lambda ref: ref.external_id)


def shingles(text: str) -> frozenset[str]:
    normalized = re.sub(r"\W+", "", unicodedata.normalize("NFKC", text).casefold())
    if len(normalized) < SHINGLE_SIZE:
        return frozenset({normalized}) if normalized else frozenset()
    return frozenset(normalized[index:index + SHINGLE_SIZE]
                     for index in range(len(normalized) - SHINGLE_SIZE + 1))


def prepare(connector: LocalFolder, source: SourcePolicy, ref: SourceDocumentRef, redaction: Redaction) -> PreparedDocument:
    try:
        raw = connector.fetch(ref)
    except ConnectorError as error:
        if str(error) != "document_too_large":
            raise
        return PreparedDocument(ref, "", issues={"document_too_large"})
    result = PreparedDocument(ref, raw.content_hash)
    try:
        document = parse_word(raw)
    except InvalidWord:
        result.issues.add("word_parse_failed")
        return result
    result.report = {**document.report.public(), "release_status": document.release_status,
                     "doc_type": source.doc_type, "metadata_fields": sorted(document.metadata)}
    result.issues.update(document.report.issues)
    if document.report.unrecognized_headings:
        result.issues.add("unrecognized_heading")
    if len(document.report.placeholders) > len(document.report.release_placeholders):
        result.issues.add("placeholder")
    if document.report.image_positions:
        result.issues.add("image_requires_review")
        result.report["image_status"] = {
            "embedded": len(document.images),
            "unresolved": len(document.report.image_positions) - len(document.images),
            "pending_review": len(document.report.image_positions),
        }
    if document.release_status in {"draft", "archived"} or (
        source.release_gate == "published_only" and document.release_status != "published"
    ):
        result.issues.add("release_gate")
    if source.max_age_days and ref.modified_at < datetime.now(UTC) - timedelta(days=source.max_age_days):
        result.issues.add("expired")

    sensitive = Counter()
    for name, value in document.fields + [("project", source.project or ""), ("system", source.system or "")]:
        _, occurrences = redaction.mask(value, name)
        sensitive.update(occurrences)
    result.report["sensitive_categories"] = dict(sorted(sensitive.items()))
    if sensitive and (source.redaction == "review" or not sensitive.keys() <= DETERMINISTIC):
        result.issues.add("sensitive_requires_review")

    packed = []
    ordinals = Counter()
    for block in document.blocks:
        sanitized, additional = redaction.mask(block.text)
        if additional and (source.redaction == "review" or not additional.keys() <= DETERMINISTIC):
            result.issues.add("sensitive_requires_review")
        ordinals[block.section] += 1
        packed.append(PreparedBlock(
            stable_id(ref.document_id, block.section, ordinals[block.section]), sanitized, block.position,
        ))
    if sum(len(item.text) for item in packed) < source.minimum_chars:
        result.issues.add("minimum_chars")
    result.blocks = packed if not result.issues else []
    if result.blocks:
        result.signature = shingles(" ".join(block.text for block in result.blocks))
    return result


def mark_duplicates(documents: list[PreparedDocument], percent: int) -> None:
    indexed = defaultdict(list)
    for document in documents:
        if not document.signature:
            continue
        candidates = {}
        for shingle in document.signature:
            for old in indexed[shingle]:
                candidates[old.ref.document_id] = old
        for old in candidates.values():
            common = len(old.signature & document.signature)
            total = len(old.signature) + len(document.signature) - common
            if common * 100 >= percent * total:
                for current, similar in ((document, old), (old, document)):
                    current.issues.add("near_duplicate")
                    current.duplicates.append(similar.ref.document_id)
        for shingle in document.signature:
            indexed[shingle].append(document)
    for document in documents:
        if document.duplicates:
            document.blocks.clear()


def prepare_source(connector: LocalFolder, source: SourcePolicy, refs: list[SourceDocumentRef]) -> list[PreparedDocument]:
    redaction = Redaction.for_names(source.redaction_terms)
    documents = [prepare(connector, source, ref, redaction) for ref in refs]
    mark_duplicates(documents, source.near_duplicate_percent)
    return documents


def source_report(
    source: SourcePolicy, catalog: Catalog, documents: list[PreparedDocument], *, sampled: bool,
) -> dict:
    eligible = [item for item in documents if item.eligible]
    sensitive = Counter()
    for item in documents:
        sensitive.update(item.report.get("sensitive_categories", {}))
    parsed = [item for item in documents if item.report]
    headings = sum(len(item.report["headings"]) for item in parsed)
    unknown = sum(len(item.report["unrecognized_headings"]) for item in parsed)
    duplicate_count = sum(bool(item.duplicates) for item in documents)
    result = {
        "source_id": source.id,
        "status": "blocked" if catalog.issues else "ready_for_review",
        "source_issues": catalog.issues,
        "approval_id": approval_id(source, catalog) if source.confirmed_by and not catalog.issues else None,
        "visibility_confirmed": bool(source.confirmed_by),
        "sampled": sampled,
        "counts": {
            "documents": len(catalog.refs), "inspected": len(documents), "parsed": len(parsed),
            "excluded": catalog.excluded, "restricted": catalog.restricted, "unsupported": catalog.unsupported,
            "eligible": len(eligible), "quarantined": len(documents) - len(eligible),
            "estimated_blocks": sum(len(item.blocks) for item in eligible),
            "sections": headings,
            "tables": sum(item.report["tables"] for item in parsed),
            "images": sum(item.report["images"] for item in parsed),
            "empty_sections": sum(item.report["empty_sections"] for item in parsed),
            "placeholders": sum(item.report["placeholders"] for item in parsed),
            "unrecognized_headings": unknown,
            "near_duplicates": duplicate_count,
        },
        "quality": {
            "parse_success": {"count": len(parsed), "total": len(documents)},
            "recognized_headings": {"count": headings, "total": headings + unknown},
            "documents_with_placeholders": {"count": sum(item.report["placeholders"] > 0 for item in parsed),
                                            "total": len(parsed)},
            "near_duplicate_documents": {"count": duplicate_count, "total": len(parsed)},
        },
        "doc_types": dict(Counter(item.report["doc_type"] for item in parsed)),
        "sensitive_categories": dict(sorted(sensitive.items())),
        "documents": [item.public() for item in documents],
    }
    return result


def preview(connector: LocalFolder, source: SourcePolicy) -> dict:
    catalog = connector.scan(source)
    if catalog.issues:
        return source_report(source, catalog, [], sampled=False)
    sampled = sample_refs(catalog.refs, approval_id(source, catalog))
    try:
        documents = prepare_source(connector, source, sampled)
    except ConnectorError as error:
        catalog.issues.append(str(error))
        return source_report(source, catalog, [], sampled=False)
    return source_report(source, catalog, documents, sampled=len(sampled) < len(catalog.refs))
