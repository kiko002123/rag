"""Check and prepare a local source before making any index changes."""

import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import PurePosixPath

from src.kb.chunking import cut_section
from src.kb.connectors import ConnectorError, SourceDocumentRef, stable_id
from src.kb.connectors.local_folder import Catalog, LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import (IMAGE_REVIEW_NOTICE, PRIVILEGED_REPLY, VERSION, Processing, Review, action_risk,
                           conditions, decorative, reviewed_action_risk)
from src.kb.ocr import automatic_ocr_status
from src.kb.parsing.redaction import DETERMINISTIC, Redaction, BusinessRedaction
from src.kb.parsing.word import (PARSER_VERSION, InvalidWord, ParsedWord, SectionKey, WordBlock,
                                 normalized_heading)
from src.kb.parsing.formats import parse_document
from src.kb.retrieval import index_signature, normalize


SAMPLE_SIZE = 20
SHINGLE_SIZE = 4
AUTO_APPROVAL_ACTOR = "system:auto-sync"
AUTO_PARSE_BLOCKERS = {"embedded_object_requires_review", "unparsed_content"}


def automatic_source(source: SourcePolicy) -> SourcePolicy:
    return source.model_copy(update={"confirmed_by": AUTO_APPROVAL_ACTOR, "release_gate": "published_only"})


@dataclass(frozen=True)
class PreparedBlock:
    chunk_id: str
    text: str
    position: int
    metadata: dict = field(default_factory=dict)
    embedding_text: str | None = None


@dataclass
class PreparedDocument:
    ref: SourceDocumentRef
    content_hash: str
    report: dict = field(default_factory=dict)
    issues: set[str] = field(default_factory=set)
    blocks: list[PreparedBlock] = field(default_factory=list)
    signature: frozenset[str] = frozenset()
    duplicates: list[str] = field(default_factory=list)
    parents: dict[str, str] = field(default_factory=dict)
    edition_redaction: Redaction | None = field(default=None,repr=False)
    edition: dict = field(default_factory=dict,repr=False)
    reading_blocks: list = field(default_factory=list, repr=False)
    reading_headings: dict = field(default_factory=dict, repr=False)
    ocr_drafts: dict[str, dict] = field(default_factory=dict, repr=False)
    quarantined: list[dict] = field(default_factory=list)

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


def approval_id(source: SourcePolicy, catalog: Catalog, processing: Processing | None = None) -> str:
    value = [source.fingerprint(), PARSER_VERSION,
             [[item.external_id, item.version_hint] for item in catalog.refs]]
    if processing is not None:
        value.extend((processing.fingerprint, index_signature()))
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


def needs_review(hits: Counter, source: SourcePolicy) -> bool:
    return bool(hits) and (source.redaction == "review" or not hits.keys() <= DETERMINISTIC)


def prepare(connector: LocalFolder, source: SourcePolicy, ref: SourceDocumentRef, redaction: Redaction,
            processing: Processing | None = None) -> PreparedDocument:
    try:
        raw = connector.fetch(ref)
    except ConnectorError as error:
        if str(error) != "document_too_large":
            raise
        return PreparedDocument(ref, "", issues={"document_too_large"})
    result = PreparedDocument(ref, raw.content_hash)
    try:
        document = parse_document(raw, source)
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
    if processing is None and document.report.image_positions:
        result.issues.add("image_requires_review")
        result.report["image_status"] = {
            "embedded": len(document.images),
            "unresolved": len(document.report.image_positions) - len(document.images),
            "pending_review": len(document.report.image_positions),
        }
    auto = processing is not None and processing.auto_admission
    published_only = auto or source.release_gate == "published_only"
    if document.release_status in {"draft", "archived"} or (published_only and document.release_status != "published"):
        result.issues.add("release_gate")
    if source.max_age_days and ref.modified_at < datetime.now(UTC) - timedelta(days=source.max_age_days):
        result.issues.add("expired")
    block_review = processing is not None and processing.block_review
    if block_review:
        if result.issues & {"release_gate", "expired"}:
            return result
        if auto and result.issues & AUTO_PARSE_BLOCKERS:
            return result
        # Supported Word text remains usable when optional structures cannot be resolved.
        result.report["pending_issues"] = sorted(result.issues - {"unresolved_image"})
        result.issues.clear()

    sensitive = Counter()
    for name, value in document.fields + [("project", source.project or ""), ("system", source.system or "")]:
        _, occurrences = redaction.mask(value, name)
        sensitive.update(occurrences)
    result.report["sensitive_categories"] = dict(sorted(sensitive.items()))
    if not block_review and needs_review(sensitive, source):
        result.issues.add("sensitive_requires_review")

    scrubbed = []
    for ordinal, block in enumerate(document.blocks, 1):
        sanitized, additional = redaction.mask(block.text)
        if needs_review(additional, source):
            if block_review:
                result.quarantined.append({"block_id": stable_id(ref.document_id, "quarantined", ordinal),
                                           "position": block.position, "state": "quarantined",
                                           "reasons": sorted(additional)})
                continue
            result.issues.add("sensitive_requires_review")
        if block_review:
            risk = reviewed_action_risk(sanitized, processing)
            if risk == "needs_privilege" or (auto and risk == "external_contact"):
                sanitized = PRIVILEGED_REPLY
        if sanitized.strip():
            scrubbed.append(replace(block, text=sanitized))
    if auto:
        if scrubbed and all(block.text == PRIVILEGED_REPLY for block in scrubbed):
            result.issues.add("high_risk_action")
        if not scrubbed and result.quarantined:
            result.issues.add("sensitive_requires_review")
    if processing is not None:
        packed = prepare_chunks(result, source, document, scrubbed, redaction, processing)
    else:
        packed = prepare_p2_blocks(ref, scrubbed)
    suffix = PurePosixPath(raw.filename).suffix.lower()
    if suffix != ".docx":
        for item in packed:
            item.metadata["parser_version"] = "b11-" + suffix[1:] + "-1"
            item.metadata["location_unit"] = "page" if suffix == ".pdf" else "line"
    if sum(len(item.text) for item in packed) < source.minimum_chars:
        result.issues.add("minimum_chars")
    result.blocks = packed if not result.issues else []
    if result.blocks:
        result.signature = shingles(" ".join(block.text for block in result.blocks))
    return result


def prepare_p2_blocks(ref: SourceDocumentRef, blocks: list[WordBlock]) -> list[PreparedBlock]:
    packed = []
    ordinals = Counter()
    for block in blocks:
        ordinals[block.section] += 1
        packed.append(PreparedBlock(
            stable_id(ref.document_id, block.section, ordinals[block.section]), block.text, block.position,
        ))
    return packed


def safe_image_text(result: PreparedDocument, source: SourcePolicy, redaction: Redaction, processing: Processing,
                    text: str) -> tuple[str | None, str]:
    sanitized, hits = redaction.mask(text)
    categories = Counter(result.report["sensitive_categories"])
    categories.update(hits)
    result.report["sensitive_categories"] = dict(sorted(categories.items()))
    if needs_review(hits, source):
        if not processing.block_review:
            result.issues.add("sensitive_requires_review")
        return None, "sensitive"
    risk = reviewed_action_risk(sanitized, processing) if processing.block_review else action_risk(sanitized, processing)
    if risk in {"needs_privilege", "external_contact"}:
        if not processing.block_review:
            result.issues.add("high_risk_action" if risk == "needs_privilege" else "external_contact_action")
        return None, "high_risk"
    return sanitized, "clean"


def prepare_images(result: PreparedDocument, source: SourcePolicy, document: ParsedWord, redaction: Redaction,
                   processing: Processing, review: Review | None) -> tuple[dict, dict, dict]:
    clues: dict[SectionKey, list[str]] = defaultdict(list)
    ocr_locations: dict[SectionKey, list[dict]] = defaultdict(list)
    generated: dict[SectionKey, list[int]] = defaultdict(list)
    seen = set()
    ignored = attempts = 0
    pending = []
    ocr_statuses = Counter()
    section_order = sorted(document.report.sections, key=lambda section: section.position, reverse=True)
    previous_review = processing.reviews.documents.get(result.ref.document_id)
    allow_text_strip = processing.ocr is not None or bool(previous_review and previous_review.ocr_text)
    for image in document.images:
        if image.digest in seen:
            continue
        seen.add(image.digest)
        accepted_ocr = review.ocr_text.get(image.digest) if review else None
        if decorative(image, processing, allow_text_strip=allow_text_strip):
            ignored += 1
            continue
        image_ref = {"digest": image.digest, "position": image.position}
        section = next((entry.key for entry in section_order if entry.position <= image.position), ())
        caption = review.captions.get(image.digest) if review else None

        if accepted_ocr:
            safe, status = safe_image_text(result, source, redaction, processing, accepted_ocr)
            if safe:
                clues[section].append(safe)
                ocr_locations[section].append(image_ref)
                ocr_statuses["reviewed"] += 1
            else:
                pending.append({**image_ref, "ocr_status": status})
                ocr_statuses[status] += 1
            continue

        if processing.ocr is not None:
            status = "document_limit"
            if attempts < processing.ocr.max_images:
                attempts += 1
                found = processing.ocr.recognize(image)
                status = (automatic_ocr_status(found, processing.ocr_auto_approve_confidence)
                          if processing.auto_admission else found.status)
                if isinstance(redaction,BusinessRedaction) and found.text and redaction.mask(found.text)[1]:
                    status = "sensitive"
                elif found.text and (not processing.auto_admission or status == "auto_approved"):
                    safe, check = safe_image_text(result, source, redaction, processing, found.text)
                    if safe is None:
                        status = check
                    elif not processing.auto_admission and found.status == "recognized":
                        status = "ready_for_review"
                    if safe:
                        if processing.block_review:
                            clues[section].append(safe)
                            generated[section].append(image.position)
                            result.reading_blocks.append(WordBlock(section,image.position,"ocr",safe))
                        else:
                            result.ocr_drafts[image.digest] = {"position": image.position, "text": safe,
                                                             "confidence": found.confidence, "status": status}
            ocr_statuses[status] += 1
            if status != "auto_approved":
                pending.append({**image_ref, "ocr_status": status})
            continue

        if caption and caption.strip():
            safe, _ = safe_image_text(result, source, redaction, processing, caption)
            if safe:
                clues[section].append(safe)
                continue
        pending.append(image_ref)

    if pending and not processing.block_review:
        result.issues.add("image_requires_review")
    unresolved = len(document.report.image_positions) - len(document.images)
    result.report["image_status"] = {
        "embedded": len(document.images), "deduplicated": len(seen), "filtered_decoration": ignored,
        "unresolved": unresolved, "pending_review": len(pending) + (unresolved if processing.block_review else 0),
        "review_items": pending,
    }
    if processing.ocr is not None or ocr_statuses:
        result.report["image_status"]["ocr_counts"] = dict(ocr_statuses)
    return clues, ocr_locations, generated


def prepare_chunks(result: PreparedDocument, source: SourcePolicy, document: ParsedWord,
                   blocks: list[WordBlock], redaction: Redaction, processing: Processing) -> list[PreparedBlock]:
    document_id = result.ref.document_id
    review = processing.review(document_id, result.content_hash)

    def scrub(text: str, fallback: str = "") -> str:
        sanitized, hits = redaction.mask(text)
        if needs_review(hits, source):
            if processing.block_review:
                return fallback
            result.issues.add("sensitive_requires_review")
        if processing.block_review and reviewed_action_risk(sanitized, processing) == "needs_privilege":
            return fallback
        return sanitized

    stem = PurePosixPath(result.ref.external_id).stem
    title = scrub(document.metadata.get("title") or stem, "案例 " + document_id[:8])
    if document.release_status == "unknown":
        title = "[发布状态待确认] " + title
    system = scrub(document.metadata.get("system") or source.system or "")
    case_id = scrub(document.metadata.get("document_number") or stem, document_id[:8])
    sections = {section.key: section for section in document.report.sections}
    result.edition_redaction = redaction
    result.reading_blocks = list(blocks)
    result.reading_headings = {k: (v.position, scrub(v.title, "待复核标题")) for k,v in sections.items()}
    groups = defaultdict(list)
    for block in blocks:
        groups[block.section].append(block)
    kinds = {key: (processing.rules.section_aliases.get(normalized_heading(section.title), section.kind)
                   if section.kind == "other" else section.kind) for key, section in sections.items()}
    possible_types = {"常见问题": "faq", "操作规程": "sop", "产品手册": "manual", "运维案例": "case"}
    recognized = {possible_types[key[-1][0]] for key in sections if key[-1][0] in possible_types}
    if len(recognized) > 1 and not (review and review.doc_type):
        if processing.block_review:
            result.report["pending_issues"].append("document_type_conflict")
        else:
            result.issues.add("document_type_conflict")
    doc_type = (review.doc_type if review and review.doc_type else
                next(iter(recognized)) if len(recognized) == 1 else source.doc_type)
    result.report["doc_type"] = doc_type
    result.report["review_content_hash"] = result.content_hash
    applies, excluded = [], []
    for key, group in groups.items():
        yes, no = conditions(group, all_applies=kinds.get(key) == "applicability")
        applies.extend(yes)
        excluded.extend(no)
    if review:
        if review.applies_when is not None:
            applies = [scrub(text) for text in review.applies_when]
        if review.not_applicable_when is not None:
            excluded = [scrub(text) for text in review.not_applicable_when]

    captions, ocr_locations, generated = prepare_images(result, source, document, redaction, processing, review)
    for key, positions in generated.items():
        if key not in groups:
            groups[key].append(WordBlock(key, positions[0], "paragraph", IMAGE_REVIEW_NOTICE))

    result_chunks = []
    risk_counts = Counter()
    for key, group in groups.items():
        heading = " / ".join(scrub(sections[key[:index]].title, "待复核标题")
                             for index in range(1, len(key) + 1)) or "正文"
        section_kind = kinds.get(key, "other")
        context = " > ".join(part for part in (title, heading, system) if part)
        children = cut_section(document_id, key, group, processing)
        if children:
            result.parents[children[0].parent_id] = "\n".join(block.text for block in group)
        for chunk in children:
            risk = ("needs_privilege" if processing.block_review and PRIVILEGED_REPLY in chunk.text else
                    reviewed_action_risk(chunk.text, processing) if processing.block_review else
                    action_risk(chunk.text, processing))
            risk_counts[risk] += 1
            if not processing.block_review and risk in {"needs_privilege", "external_contact"}:
                result.issues.add("high_risk_action" if risk == "needs_privilege" else "external_contact_action")
            image_clues = captions.get(key, [])
            metadata = {
                "case_id": case_id, "title": title, "section": heading, "section_kind": section_kind,
                "block_start": chunk.start, "block_end": chunk.end, "parent_id": chunk.parent_id,
                "applies_when": list(dict.fromkeys(applies)), "not_applicable_when": list(dict.fromkeys(excluded)),
                "action_risk": risk, "split_reason": chunk.split_reason, "doc_type": doc_type,
                "release_status": document.release_status, "parser_version": PARSER_VERSION,
                "chunker_version": VERSION, "system": normalize(system) or None,
                "project_key": source.project_search_key,
            }
            if image_clues:
                metadata["machine_generated_image_clues"] = len(image_clues)
            if key in ocr_locations:
                metadata["ocr_image_clues"] = ocr_locations[key]
            display = chunk.text
            if key in generated and IMAGE_REVIEW_NOTICE not in display:
                display = f"{display}\n{IMAGE_REVIEW_NOTICE}"
            embedding_text = "\n".join((context, chunk.text, *image_clues))
            result_chunks.append(PreparedBlock(chunk.id, display, chunk.start, metadata, embedding_text))
    low_confidence = {"heuristic_heading", "unrecognized_heading"}
    if result.issues and result.issues <= low_confidence and (
        (review and review.accept_low_confidence) or source.id in processing.reviews.batch_low_confidence_sources
    ):
        result.report["resolved_issues"] = sorted(result.issues)
        result.issues.clear()
    result.report["action_risks"] = dict(risk_counts)
    return result_chunks


def mark_duplicates(documents: list[PreparedDocument], percent: int, *, block: bool = True) -> None:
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
                    if block:
                        current.issues.add("near_duplicate")
                    current.duplicates.append(similar.ref.document_id)
        for shingle in document.signature:
            indexed[shingle].append(document)
    if block:
        for document in documents:
            if document.duplicates:
                document.blocks.clear()


def prepare_source(connector: LocalFolder, source: SourcePolicy, refs: list[SourceDocumentRef],
                   processing: Processing | None = None, *, business=False) -> list[PreparedDocument]:
    redaction = BusinessRedaction(None) if business else Redaction.for_names(source.redaction_terms)
    documents = [prepare(connector, source, ref, redaction, processing) for ref in refs]
    if processing is None or not processing.block_review:
        mark_duplicates(documents, source.near_duplicate_percent)
    elif processing.auto_admission:
        mark_duplicates(documents, source.near_duplicate_percent, block=False)
        for item in documents:
            if not item.eligible:
                continue
            pending = item.report["pending_issues"]
            if item.duplicates:
                pending.append("near_duplicate")
            if pending:
                for block in item.blocks:
                    block.metadata["review_status"] = "published" if business else "pending"
                    if not business:
                        block.metadata["title"] += "［待复核］"
    else:
        identical = defaultdict(list)
        for item in documents:
            if item.eligible:
                identical[tuple(block.text for block in item.blocks)].append(item)
        for items in identical.values():
            for item in items:
                pending = item.report["pending_issues"]
                if len(items) > 1:
                    pending.append("complete_duplicate")
                if pending:
                    for block in item.blocks:
                        block.metadata["review_status"] = "pending"
                        block.metadata["title"] += "［待复核］"
    return documents


def source_report(
    source: SourcePolicy, catalog: Catalog, documents: list[PreparedDocument], *, sampled: bool,
    processing: Processing | None = None,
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
        "approval_id": approval_id(source, catalog, processing) if source.confirmed_by and not catalog.issues else None,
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
    if processing is not None:
        priority = (
            ("sensitive", {"sensitive_requires_review"}),
            ("action_risk", {"high_risk_action", "external_contact_action"}),
            ("conflict", {"near_duplicate", "document_type_conflict"}),
        )
        queue = []
        for item in documents:
            reasons = item.issues - {"release_gate", "expired", "minimum_chars"}
            if processing.auto_admission:
                reasons |= set(item.report.get("pending_issues", ())) & {"near_duplicate", "document_type_conflict"}
                ocr = item.report.get("image_status", {}).get("ocr_counts", {})
                if item.quarantined or ocr.get("sensitive") or needs_review(
                    Counter(item.report.get("sensitive_categories", {})), source
                ):
                    reasons.add("sensitive_requires_review")
            if reasons:
                rank, kind = next(((rank, kind) for rank, (kind, names) in enumerate(priority)
                                   if reasons & names), (len(priority), "parse_or_low_confidence"))
                queue.append((rank, item.ref.document_id, kind, sorted(reasons)))
        result["review_queue"] = {"total": len(queue), "items": [
            {"document_id": document_id, "kind": kind, "reasons": reasons}
            for _, document_id, kind, reasons in sorted(queue)[:SAMPLE_SIZE]
        ]}
    return result


def preview(connector: LocalFolder, source: SourcePolicy, processing: Processing | None = None, *,
            ocr_drafts: dict[str, dict] | None = None) -> dict:
    if processing is not None and processing.auto_admission:
        source = automatic_source(source)
    catalog = connector.scan(source)
    if catalog.issues:
        return source_report(source, catalog, [], sampled=False, processing=processing)
    sampled = sample_refs(catalog.refs, approval_id(source, catalog, processing))
    try:
        documents = prepare_source(connector, source, sampled, processing)
    except ConnectorError as error:
        catalog.issues.append(str(error))
        return source_report(source, catalog, [], sampled=False, processing=processing)
    if ocr_drafts is not None:
        ocr_drafts.update({item.ref.document_id: {"content_hash": item.content_hash, "images": item.ocr_drafts}
                           for item in documents if item.ocr_drafts})
    return source_report(source, catalog, documents, sampled=len(sampled) < len(catalog.refs), processing=processing)
