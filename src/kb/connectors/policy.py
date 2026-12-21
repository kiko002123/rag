"""Source configuration for local ingestion."""

import json
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


SourceID = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]


class SourcePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, frozen=True)

    id: SourceID
    type: Literal["local_folder"]
    path: ShortText
    permission_mode: Literal["all_visible"]
    confirmed_by: ShortText | None = None
    doc_type: Literal["case", "manual", "faq", "sop", "other"]
    release_gate: Literal["published_only", "allow_unknown"] = "published_only"
    include: list[ShortText] = Field(default_factory=lambda: ["*.docx"])
    published_hashes: dict[str, str] = Field(default_factory=dict)
    exclude: list[ShortText] = Field(default_factory=list)
    restricted: list[ShortText] = Field(default_factory=list)
    minimum_chars: int = Field(default=1, ge=1)
    max_age_days: int | None = Field(default=None, ge=1)
    redaction: Literal["review", "mask_known"] = "review"
    redaction_terms: list[ShortText] = Field(default_factory=list)
    near_duplicate_percent: int = Field(default=85, ge=1, le=100)
    source_priority: int = Field(default=0, ge=0)
    system: ShortText | None = None
    project: ShortText | None = None
    project_search_key: SourceID | None = None

    @field_validator("include", "exclude", "restricted")
    @classmethod
    def relative_patterns(cls, values):
        if any(value.startswith("/") or "\\" in value or ":" in value or ".." in value.split("/") for value in values):
            raise ValueError("Expected relative POSIX patterns")
        return values

    def fingerprint(self) -> str:
        excluded = {"project_search_key"} if self.project_search_key is None else set()
        if not self.published_hashes:
            excluded.add("published_hashes")
        value = json.dumps(self.model_dump(exclude=excluded), sort_keys=True, ensure_ascii=False).encode("utf-8")
        return sha256(value).hexdigest()


def load_policies(path: Path) -> dict[str, SourcePolicy]:
    envelope = yaml.safe_load(path.read_bytes())
    if not isinstance(envelope, dict) or set(envelope) != {"sources"} or not isinstance(envelope["sources"], list):
        raise ValueError("invalid_sources")
    result = {}
    for entry in envelope["sources"]:
        source = SourcePolicy.model_validate(entry)
        if source.id in result:
            raise ValueError("duplicate_source")
        if not Path(source.path).is_absolute():
            source = source.model_copy(update={"path": str((path.absolute().parent / source.path).absolute())})
        result[source.id] = source
    if not result:
        raise ValueError("empty_sources")
    return result
