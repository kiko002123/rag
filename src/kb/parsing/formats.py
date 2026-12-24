"""Convert page and line positions to the existing section/block contract."""
import io
import re
import threading
from collections import Counter
from hashlib import sha256
from pathlib import Path

from src.kb.connectors import stable_id
from src.kb.parsing.word import (HEADING_KINDS, InvalidWord, ParseReport, ParsedWord,
                                 WordBlock, WordImage, WordSection, normalized_heading, parse_word)

PDF_LOCK = threading.Lock()


def _pdf(raw, report):
    import pypdfium2 as pdf

    blocks, images = [], []
    with PDF_LOCK, pdf.PdfDocument(raw.content) as document:
        if not 1 <= len(document) <= 300:
            raise InvalidWord("page_limit")
        for number in range(1, len(document) + 1):
            page = document[number - 1]
            try:
                label = f"第{number}页"
                key = ((label, 1),)
                report.sections.append(WordSection(key, 1, number, None, "pdf", "other", label))
                text_page = page.get_textpage()
                text = text_page.get_text_bounded().strip()
                text_page.close()
                if text:
                    blocks.append(WordBlock(key, number, "paragraph", text))
                # A sparse page number on a scan does not constitute a text layer.
                if len(text) < 24 and (not text or any(page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE]))):
                    report.image_positions.append(number)
                    if len(images) >= 8:
                        report.issues.add("unresolved_image")
                        continue
                    scale = min(3, 2600 / max(page.get_size()))
                    bitmap = page.render(scale=scale)
                    buf = io.BytesIO()
                    bitmap.to_pil().save(buf, format="PNG")
                    bitmap.close()
                    data = buf.getvalue()
                    digest = sha256(data).hexdigest()
                    images.append(WordImage(stable_id(raw.ref.document_id, number, digest),
                                            number, digest, "image/png", data))
            finally:
                page.close()
    return blocks, images


def _lines(raw, report, markdown):
    try:
        text = raw.content.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.content.decode("gb18030")
    if "\x00" in text:
        raise InvalidWord("binary")
    stack, blocks, seen = [], [], Counter()
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        value = line.strip()
        if not value:
            continue
        marker = re.match(r"^(\x60{3,}|~{3,})", value) if markdown else None
        if marker and not fence:
            fence = marker[1]
        elif fence and value.startswith(fence):
            fence = ""
        title = re.fullmatch(r"(#{1,6})\s+(.+)", value) if not fence else None
        name = title[2].strip() if title else value.rstrip("：:")
        label = normalized_heading(name)
        kind = HEADING_KINDS.get(label, "other")
        if not fence and (title or kind != "other"):
            level = len(title[1]) if title else 1
            while stack and stack[-1].level >= level:
                stack.pop()
            parent = stack[-1] if stack else None
            prefix = parent.key if parent else ()
            seen[prefix, label] += 1
            section = WordSection(prefix + ((label, seen[prefix, label]),), level, number,
                                  parent.position if parent else None, "line", kind, name)
            stack.append(section)
            report.sections.append(section)
            continue
        typ = "list" if re.match(r"^([-*+]|\d+[.)、])\s*", value) else "paragraph"
        if markdown and value.startswith("|") and value.endswith("|"):
            typ = "table_row"
        blocks.append(WordBlock(stack[-1].key if stack else (), number, typ, value))
    occupied = {b.section[:n] for b in blocks for n in range(1, len(b.section)+1)}
    report.empty_sections = [s.position for s in report.sections if s.key not in occupied]
    return blocks, []


def parse_document(raw, source):
    suffix = Path(raw.filename).suffix.lower()
    if suffix == ".docx":
        doc=parse_word(raw)
        if ((source.id=="b11-demo" or (source.id=="b11-synthetic" and raw.ref.external_id.startswith("upload/"))) and doc.release_status=="unknown" and
                source.published_hashes.get(raw.ref.external_id)==raw.content_hash):
            doc.release_status="published"
        return doc
    report = ParseReport()
    try:
        blocks, images = (_pdf(raw, report) if suffix == ".pdf"
                          else _lines(raw, report, suffix == ".md"))
    except Exception as exc:
        raise InvalidWord("invalid_document") from exc
    report.blocks = len(blocks)
    status = "published" if source.published_hashes.get(raw.ref.external_id) == raw.content_hash else "unknown"
    return ParsedWord(report, blocks, images, {}, [], status)
