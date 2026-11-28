"""Group text by subsection, preserving Word positions and atomic steps."""

import re
from dataclasses import dataclass
from itertools import groupby

from src.kb.connectors import stable_id
from src.kb.enrich import Processing
from src.kb.parsing.word import SectionKey, WordBlock


SENTENCE_BOUNDARY = re.compile(r"(?<=[。；！？｜])|\n")


@dataclass(frozen=True)
class Chunk:
    id: str
    parent_id: str
    start: int
    end: int
    text: str
    split_reason: str | None


def split_long(text: str, limit: int) -> list[str]:
    output = []
    remaining = text
    while len(remaining) > limit:
        boundary = max((match.end() for match in SENTENCE_BOUNDARY.finditer(remaining[:limit])
                        if match.end() > 0), default=limit)
        output.append(remaining[:boundary].rstrip())
        remaining = remaining[boundary:].lstrip()
    if remaining:
        output.append(remaining)
    return output


def units(blocks: list[WordBlock], soft_limit: int, atomic_limit: int):
    for is_list, records in groupby(blocks, lambda block: block.kind == "list"):
        group = list(records)
        if is_list:
            full = "\n".join(block.text for block in group)
            if len(full) <= atomic_limit:
                yield full, group[0].position, group[-1].position, None
                continue
        for block in group:
            limit = atomic_limit if is_list or block.kind == "table_row" else soft_limit
            parts = split_long(block.text, limit)
            reason = "oversize_atomic" if is_list or (block.kind == "table_row" and len(parts) > 1) else None
            for part in parts:
                yield part, block.position, block.position, reason


def cut_section(document_id: str, key: SectionKey, blocks: list[WordBlock], processing: Processing) -> list[Chunk]:
    rules = processing.rules
    parent_id = stable_id(document_id, key, "parent")
    pending = []
    size = 0
    output = []

    def flush():
        nonlocal size
        output.append(Chunk(stable_id(document_id, key, len(output) + 1), parent_id,
                            pending[0][1], pending[-1][2], "\n".join(item[0] for item in pending),
                            next((item[3] for item in pending if item[3]), None)))
        pending.clear()
        size = 0

    for unit in units(blocks, rules.soft_limit, rules.atomic_limit):
        length = len(unit[0])
        if pending and (size >= rules.target_chars or size + length + 1 > rules.soft_limit):
            flush()
        size += length + bool(pending)
        pending.append(unit)
    if pending:
        flush()
    return output
