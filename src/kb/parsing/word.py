"""Extract the structure and private contents of a local DOCX document."""

import io
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table
from lxml.etree import XMLSyntaxError

from src.kb.connectors import RawDocument, stable_id


PARSER_VERSION = "p2-word-1"
NUMBER_PREFIX = re.compile(r"^(?:[一二三四五六七八九十]+[、.．]|[0-9]+(?:\.[0-9]+)*[、.．)）]"
                           r"|[0-9]+(?:\.[0-9]+)+(?=\s|[\u3400-\u9fff]))\s*")
PLACEHOLDER = re.compile(r"\{[{]?[^{}\r\n]+\}[}]?|\[\s*(?:待填(?:写)?|todo|tbd)\s*\]|"
                         r"[（(]\s*(?:待填写|待确认|各组组长|请填写|占位)[）)]|已发布\s*[/／]\s*待发布",
                         re.IGNORECASE)
HEADING_KINDS = {
    "文档属性": "metadata", "版本记录": "version", "版本更新记录": "version",
    "问题描述": "symptom", "故障现象": "symptom", "排查思路": "diagnosis",
    "处理步骤": "steps", "问题解决": "steps", "原因分析": "cause", "适用条件": "applicability",
    "优化方案": "prevention", "问题启示": "lesson", "名词解释": "glossary",
}
METADATA_FIELDS = {
    "文档编号": "document_number", "案例编号": "document_number", "文档标题": "title", "案例标题": "title",
    "所属系统": "system", "所属项目": "project", "所属领域": "domain", "标签": "tags",
    "发布状态": "release_status", "修改日期": "updated_at", "客户名称": "customer", "项目名称": "project",
}
SectionKey = tuple[tuple[str, int], ...]


class InvalidWord(ValueError):
    """DOCX could not be parsed safely."""


@dataclass(frozen=True)
class WordSection:
    key: SectionKey
    level: int
    position: int
    parent_position: int | None
    method: str
    kind: str
    title: str


@dataclass(frozen=True)
class WordBlock:
    section: SectionKey
    position: int
    kind: str
    text: str
    list_level: int | None = None


@dataclass(frozen=True)
class WordImage:
    id: str
    position: int
    digest: str
    mime: str
    content: bytes = field(repr=False)


@dataclass
class ParseReport:
    sections: list[WordSection] = field(default_factory=list)
    empty_sections: list[int] = field(default_factory=list)
    unrecognized_headings: list[int] = field(default_factory=list)
    placeholders: list[int] = field(default_factory=list)
    release_placeholders: list[int] = field(default_factory=list)
    tables: int = 0
    image_positions: list[int] = field(default_factory=list)
    blocks: int = 0
    issues: set[str] = field(default_factory=set)

    def structure(self) -> dict:
        return {
            "section_levels": [section.level for section in self.sections],
            "heading_methods": [section.method for section in self.sections],
            "blocks": self.blocks, "tables": self.tables, "images": len(self.image_positions),
            "empty_sections": len(self.empty_sections), "placeholders": len(self.placeholders),
        }

    def public(self) -> dict:
        return {
            **self.structure(),
            "headings": [
                {"position": section.position, "parent": section.parent_position, "level": section.level,
                 "method": section.method, "kind": section.kind}
                for section in self.sections
            ],
            "unrecognized_headings": self.unrecognized_headings,
            "empty_section_positions": self.empty_sections,
            "placeholder_positions": self.placeholders,
            "release_placeholder_positions": self.release_placeholders,
            "image_positions": self.image_positions,
        }


@dataclass
class ParsedWord:
    report: ParseReport
    blocks: list[WordBlock]
    images: list[WordImage]
    metadata: dict[str, str]
    fields: list[tuple[str, str]]
    release_status: str
    reading_tables: dict = field(default_factory=dict,repr=False)


def normalized_heading(text: str) -> str:
    return " ".join(NUMBER_PREFIX.sub("", unicodedata.normalize("NFKC", text).strip()).split()).casefold()


def local_name(element) -> str:
    return element.tag.rsplit("}", 1)[-1] if isinstance(element.tag, str) else ""


def inspect_package(data: bytes) -> set[str]:
    with ZipFile(io.BytesIO(data)) as package:
        entries = package.infolist()
        names = {entry.filename for entry in entries}
        if (
            len(entries) > 4096 or len(names) != len(entries)
            or sum(entry.file_size for entry in entries) > 80 * 1024 * 1024
            or "word/document.xml" not in names or any(entry.flag_bits & 1 for entry in entries)
        ):
            raise InvalidWord("unsupported_package")
        if any(name.startswith("word/embeddings/") or name.endswith("vbaProject.bin") for name in names):
            return {"embedded_object_requires_review"}
    return set()


def integer_value(element, name: str) -> int | None:
    child = element.find(qn(f"w:{name}")) if element is not None else None
    value = child.get(qn("w:val")) if child is not None else None
    return int(value) if value is not None and value.isdecimal() and len(value) < 10 else None


def paragraph_properties(paragraph):
    yield paragraph._p.pPr
    style = paragraph.style
    seen = set()
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        yield style.element.find(qn("w:pPr"))
        style = style.base_style


def numbering(paragraph) -> tuple[int | None, int | None]:
    number = level = None
    for props in paragraph_properties(paragraph):
        node = props.find(qn("w:numPr")) if props is not None else None
        if node is not None:
            if number is None:
                number = integer_value(node, "numId")
            if level is None:
                level = integer_value(node, "ilvl")
    if number in (None, 0):
        return None, None
    return number, level if level is not None and 0 <= level <= 8 else 0


def numbered_style_levels(word) -> dict[tuple[int, int], int]:
    try:
        part = word.part.part_related_by(RT.NUMBERING)
    except KeyError:
        return {}
    abstract_levels = {}
    for abstract in part.element.findall(qn("w:abstractNum")):
        levels = {}
        for level in abstract.findall(qn("w:lvl")):
            style = level.find(qn("w:pStyle"))
            match = re.fullmatch(r"Heading([1-9])", style.get(qn("w:val"), "") if style is not None else "")
            depth = level.get(qn("w:ilvl"), "")
            if match and depth.isdecimal() and len(depth) < 2:
                levels[int(depth)] = int(match[1])
        abstract_levels[abstract.get(qn("w:abstractNumId"))] = levels
    return {
        (int(number.get(qn("w:numId"))), depth): heading
        for number in part.element.findall(qn("w:num"))
        if number.get(qn("w:numId"), "").isdecimal() and len(number.get(qn("w:numId"))) < 10
        for depth, heading in abstract_levels.get(str(integer_value(number, "abstractNumId")), {}).items()
    }


def heading(paragraph, text: str, style_levels: dict) -> tuple[int, str, str] | None:
    kind = HEADING_KINDS.get(normalized_heading(text), "heading")
    style = paragraph.style.style_id
    match = re.fullmatch(r"Heading([1-9])", style)
    if match:
        return int(match[1]), "style", kind
    for props in paragraph_properties(paragraph):
        outline = integer_value(props, "outlineLvl")
        if outline is not None:
            if 0 <= outline <= 8:
                return outline + 1, "outline", kind
            break
    number, depth = numbering(paragraph)
    if number is not None:
        assigned = style_levels.get((number, depth))
        if assigned or kind != "heading":
            return assigned or depth + 1, "numbering", kind
    if kind != "heading":
        return 1, "template", kind
    runs = [run for run in paragraph.runs if run.text.strip()]
    if len(text) <= 24 and text[-1] not in "。！？.!?；;" and runs and all(run.bold is True for run in runs):
        return 1, "bold", kind
    return None


def table_rows(table: Table) -> list[list[str]]:
    return [[" ".join(cell.text.split()) for cell in row.cells] for row in table.rows]


def release_status(values: list[str]) -> str:
    states = {
        "published" if value in {"已发布", "正式发布", "published"}
        else "draft" if value in {"未发布", "待发布", "草稿", "draft"}
        else "archived" if value in {"归档", "已归档", "archived"}
        else "unknown"
        for value in values
    }
    if states & {"archived", "draft"}:
        return "archived" if "archived" in states else "draft"
    return "published" if states == {"published"} else "unknown"


def metadata_table(rows: list[list[str]], kind: str, metadata: dict, fields: list, stages: list) -> set | None:
    paired_keys = {METADATA_FIELDS.get(row[0].strip("：:")) for row in rows if row}
    if kind not in {"metadata", "version"} and (
        len(paired_keys - {None}) < 2 and "release_status" not in paired_keys
    ):
        return None
    release_cells = set()
    version_columns = (
        [index for index, name in enumerate(rows[0]) if name in {"发布状态", "状态"}]
        if kind == "version" and rows and any(name in {"版本", "版本号", "变更日期", "版本日期"} for name in rows[0])
        else []
    )
    for row_index, row in enumerate(rows):
        if version_columns:
            for index in version_columns:
                if row_index and index < len(row) and row[index]:
                    stages.append(row[index].casefold())
                    release_cells.add((row_index, index))
            continue
        for offset in range(0, len(row) - 1, 2):
            field_name = METADATA_FIELDS.get(row[offset].strip("：:"))
            if field_name and row[offset + 1]:
                value = row[offset + 1]
                metadata[field_name] = value
                fields.append((field_name, value))
                if field_name == "release_status":
                    stages.append(value.casefold())
                    release_cells.add((row_index, offset + 1))
    return release_cells


def extract_images(word, element, document_id: str, position: int, report: ParseReport) -> list[WordImage]:
    images = []
    for node in element.iter():
        if local_name(node) not in {"blip", "imagedata"}:
            continue
        report.image_positions.append(position)
        rel_id = node.get(qn("r:embed")) or node.get(qn("r:id")) or node.get(qn("r:link"))
        relationship = word.part.rels.get(rel_id)
        if relationship is None or relationship.is_external or not relationship.target_part.content_type.startswith("image/"):
            report.issues.add("unresolved_image")
            continue
        part = relationship.target_part
        content_hash = sha256(part.blob).hexdigest()
        images.append(WordImage(
            stable_id(document_id, position, len(images), content_hash), position, content_hash, part.content_type, part.blob,
        ))
    return images


def parse_word(raw: RawDocument) -> ParsedWord:
    try:
        report = ParseReport(issues=inspect_package(raw.content))
        word = Document(io.BytesIO(raw.content))
        return walk_word(raw, word, report)
    except (BadZipFile, PackageNotFoundError, XMLSyntaxError, KeyError, ValueError, TypeError, AttributeError,
            OSError, NotImplementedError, RuntimeError) as error:
        raise InvalidWord("word_parse_failed") from error


def generated_toc(element,body):
    if local_name(element)!="sdt" or element.getparent() is not body:
        return False
    children=list(element.iter())
    if any(local_name(x) in {"drawing","tbl","pict","object"} for x in children):
        return False
    codes=[(x.text or "").strip().split() for x in children if local_name(x)=="instrText"]
    return bool(codes and codes[0] and codes[0][0]=="TOC")


def walk_word(raw: RawDocument, word, report: ParseReport) -> ParsedWord:
    stack: list[WordSection] = []
    occurrence = Counter()
    occupied = set()
    fields = [("filename", raw.filename)]
    stages, blocks, images, metadata = [], [], [], {}
    reading_tables = {}
    style_levels = numbered_style_levels(word)
    opaque = {"ins", "del", "moveFrom", "moveTo", "object", "altChunk", "txbxContent", "sdt", "subDoc",
              "chart", "vanish"}
    if any(local_name(element) in opaque and not generated_toc(element,word.element.body)
           for element in word.element.body.iter()):
        report.issues.add("unparsed_content")
    for position, item in enumerate(word.iter_inner_content(), 1):
        element = item._element
        images.extend(extract_images(word, element, raw.ref.document_id, position, report))
        if position in report.image_positions:
            occupied.update(section.position for section in stack)
        for node in element.iter():
            if local_name(node) in {"docPr", "cNvPr"}:
                fields.extend(("image_description", node.get(key)) for key in ("descr", "title") if node.get(key))
        parent = stack[-1] if stack else None
        section = parent.key if parent else ()
        if isinstance(item, Table):
            report.tables += 1
            rows = table_rows(item)
            if element.xpath(".//w:tbl") or len({len(row) for row in rows}) > 1:
                report.issues.add("irregular_table")
            metadata_kind = next((entry.kind for entry in reversed(stack) if entry.kind in {"metadata", "version"}), "")
            release_cells = metadata_table(rows, metadata_kind, metadata, fields, stages)
            for row_index, row in enumerate(rows):
                fields.append(("table", "｜".join(row)))
                for column, value in enumerate(row):
                    matches = [position] * len(PLACEHOLDER.findall(value))
                    report.placeholders.extend(matches)
                    if release_cells is not None and (row_index, column) in release_cells:
                        report.release_placeholders.extend(matches)
            if release_cells is not None:
                occupied.update(entry.position for entry in stack)
                continue
            if not rows:
                continue
            reading_tables[position]=[row for row in rows if any(row)]
            headers, *data = rows
            texts = ["表头｜" + "｜".join(headers)] if any(headers) else []
            texts.extend("｜".join(f"{label or f'第{index}列'}：{value}"
                                  for index, (label, value) in enumerate(zip(headers, row), 1) if value)
                         for row in data if any(row))
            blocks.extend(WordBlock(section, position, "table_row", text) for text in texts)
            if texts:
                occupied.update(entry.position for entry in stack)
            continue
        text = item.text.strip()
        if not text:
            continue
        fields.append(("paragraph", text))
        report.placeholders.extend([position] * len(PLACEHOLDER.findall(text)))
        if item.style.style_id == "Title":
            metadata.setdefault("title", text)
            continue
        identified = heading(item, text, style_levels)
        if identified:
            level, method, kind = identified
            while stack and stack[-1].level >= level:
                stack.pop()
            anchor = stack[-1] if stack else None
            prefix = anchor.key if anchor else ()
            normalized = normalized_heading(text) or unicodedata.normalize("NFKC", text)
            occurrence[prefix, normalized] += 1
            entry = WordSection(prefix + ((normalized, occurrence[prefix, normalized]),), level, position,
                                anchor.position if anchor else None, method, kind, text)
            stack.append(entry)
            report.sections.append(entry)
            if method == "bold":
                report.issues.add("heuristic_heading")
            continue
        _, depth = numbering(item)
        if depth is None and len(text) <= 24 and NUMBER_PREFIX.match(text) and text[-1] not in "。！？.!?；;":
            report.unrecognized_headings.append(position)
        if not any(entry.kind in {"metadata", "version"} for entry in stack):
            blocks.append(WordBlock(section, position, "list" if depth is not None else "paragraph", text, depth))
        occupied.update(entry.position for entry in stack)
    report.empty_sections = [section.position for section in report.sections if section.position not in occupied]
    report.blocks = len(blocks)
    return ParsedWord(report, blocks, images, metadata, fields, release_status(stages),reading_tables)
