"""Deterministic enrichment and locally reviewed overrides for P3."""

import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from src.kb.ocr import MAX_OCR_CHARS, OcrEngine, image_dimensions
from src.kb.parsing.word import WordImage


CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "chunking.yaml"
VERSION = "p3-1"
SENTENCES = re.compile(r"[。！？；\r\n]+")
EXCLUDED = re.compile(r"不适用|不适合|不得用于|仅限以外|排除条件")
APPLIES = re.compile(r"适用于|适用条件|仅适用|仅限|前提是|前提条件")


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    applies_when: list[str] | None = None
    not_applicable_when: list[str] | None = None
    captions: dict[str, str] = Field(default_factory=dict)
    ocr_text: dict[Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")],
                   Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_OCR_CHARS)]] = (
        Field(default_factory=dict)
    )
    doc_type: Literal["case", "manual", "faq", "sop", "other"] | None = None
    accept_low_confidence: bool = False


class Reviews(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    documents: dict[str, Review] = Field(default_factory=dict)
    batch_low_confidence_sources: list[str] = Field(default_factory=list)


class Rules(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    target_chars: int = Field(ge=300, le=1000)
    soft_limit: int = Field(le=1000)
    atomic_limit: int = Field(le=2500)
    decorative_max_px: int = Field(ge=0, le=200)
    decorative_min_aspect: float = Field(gt=0, le=1)
    section_aliases: dict[str, str]
    risk_words: dict[Literal["needs_privilege", "external_contact", "read_only"], list[str]]

    @model_validator(mode="after")
    def validate_limits(self):
        if not self.target_chars <= self.soft_limit <= self.atomic_limit:
            raise ValueError("Invalid chunk limits")
        if set(self.risk_words) != {"needs_privilege", "external_contact", "read_only"} or any(
            not words or any(not word.strip() for word in words) for words in self.risk_words.values()
        ):
            raise ValueError("Missing risk vocabulary")
        return self


@dataclass(frozen=True)
class Processing:
    rules: Rules
    reviews: Reviews
    fingerprint: str
    ocr: OcrEngine | None = None

    def review(self, document_id: str, content_hash: str) -> Review | None:
        review = self.reviews.documents.get(document_id)
        return review if review and review.content_hash == content_hash else None


def load_processing(review_file: Path | None = None, *, ocr: OcrEngine | None = None) -> Processing:
    settings = CONFIG_PATH.read_bytes()
    raw_reviews = review_file.read_bytes() if review_file else b"{}"
    rules = Rules.model_validate(yaml.safe_load(settings))
    reviews = Reviews.model_validate(yaml.safe_load(raw_reviews))
    inputs = [VERSION.encode(), settings, raw_reviews]
    if ocr is not None:
        inputs.append(ocr.signature.encode())
    fingerprint = sha256(b"\0".join(inputs)).hexdigest()
    return Processing(rules, reviews, fingerprint, ocr)


def action_risk(text: str, processing: Processing) -> str:
    for risk in ("needs_privilege", "external_contact", "read_only"):
        if any(word in text for word in processing.rules.risk_words[risk]):
            return risk
    return "none"


def conditions(chunks, *, all_applies: bool = False) -> tuple[tuple[str, ...], tuple[str, ...]]:
    applicable, excluded = [], []
    for chunk in chunks:
        for sentence in SENTENCES.split(chunk.text):
            sentence = sentence.strip()
            if not sentence:
                continue
            if EXCLUDED.search(sentence):
                excluded.append(sentence)
            elif all_applies or APPLIES.search(sentence):
                applicable.append(sentence)
    return tuple(dict.fromkeys(applicable)), tuple(dict.fromkeys(excluded))


def decorative(image: WordImage, processing: Processing, *, allow_text_strip: bool = False) -> bool:
    dimensions = image_dimensions(image)
    if dimensions is None:
        return False
    shorter, longer = sorted(dimensions)
    return (longer <= processing.rules.decorative_max_px
            or (not allow_text_strip and shorter / longer < processing.rules.decorative_min_aspect))
