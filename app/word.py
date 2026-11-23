import re
from pathlib import Path

from docx import Document as WordDocument
from docx.table import Table
from langchain_core.documents import Document

from app.pilot_config import CONFIG


WORD = CONFIG["word"]
MAX_CHUNK_CHARS = WORD["max_chunk_chars"]


def table_lines(table: Table) -> list[str]:
    rows = [[cell.text.strip().replace("\n", " ") for cell in row.cells] for row in table.rows]
    if not rows:
        return []
    headers, *entries = rows
    lines = ["表头｜" + "｜".join(headers)]
    for row in entries:
        values = [
            f"{header or f'第{number}列'}：{value}"
            for number, (header, value) in enumerate(zip(headers, row), start=1)
            if value
        ]
        if values:
            lines.append("｜".join(values))
    return lines


def parse_word(path: Path) -> list[Document]:
    word = WordDocument(path)
    sections: list[tuple[str, list[tuple[int, str]]]] = [("正文", [])]
    headings: list[tuple[int, str]] = []
    title = path.stem
    for position, block in enumerate(word.iter_inner_content(), start=1):
        if isinstance(block, Table):
            sections[-1][1].extend((position, line) for line in table_lines(block))
            continue
        text = block.text.strip()
        if not text:
            continue
        style = block.style.name
        if style == "Title":
            title = text
            continue
        heading = re.fullmatch(r"Heading ([1-9])", style)
        if heading:
            level = int(heading[1])
            headings = [(depth, label) for depth, label in headings if depth < level]
            headings.append((level, text))
            sections.append((" / ".join(label for _, label in headings), []))
            continue
        sections[-1][1].append((position, text))

    documents: list[Document] = []
    for section, blocks in sections:
        prefix = f"{title[:WORD['title_max_chars']]}｜{section[:WORD['section_max_chars']]}\n"
        budget = MAX_CHUNK_CHARS - len(prefix)
        packed: list[tuple[int, str]] = []
        size = 0
        for position, text in blocks:
            for start in range(0, len(text), budget):
                part = text[start:start + budget]
                if packed and size + 1 + len(part) > budget:
                    documents.append(make_document(path, title, section, prefix, packed))
                    packed = []
                    size = 0
                size += len(part) + bool(packed)
                packed.append((position, part))
        if packed:
            documents.append(make_document(path, title, section, prefix, packed))
    return documents


def make_document(
    path: Path,
    title: str,
    section: str,
    prefix: str,
    blocks: list[tuple[int, str]],
) -> Document:
    return Document(
        page_content=prefix + "\n".join(text for _, text in blocks),
        metadata={
            "case_id": path.stem,
            "title": title,
            "section": section,
            "block_start": blocks[0][0],
            "block_end": blocks[-1][0],
        },
    )
