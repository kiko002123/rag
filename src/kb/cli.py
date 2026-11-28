"""Local source policy, preview and P2 verification commands."""

import argparse
import json
import sqlite3
from pathlib import Path

import yaml

from src.kb.connector_check import connector_check
from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder, linked
from src.kb.connectors.policy import SourcePolicy, load_policies
from src.kb.migration import mapping_plan
from src.kb.parsing.word import InvalidWord, parse_word
from src.kb.sync import preview
from src.kb.test_storage import search_test_storage, synchronize


CONNECTORS = {LocalFolder.type: LocalFolder()}
IMAGE_EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
                    "image/bmp": ".bmp", "image/tiff": ".tiff"}


def prompt(label: str, default: str = "") -> str:
    return input(f"{label} [{default}] " if default else f"{label} ").strip() or default


def patterns(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def add_source(output: Path) -> dict:
    source_id = prompt("来源 ID")
    folder = prompt("本地 DOCX 文件夹")
    if not folder:
        raise ConnectorError("source_path_required")
    fields = dict(
        id=source_id, type="local_folder", path=str(Path(folder).absolute()),
        include=patterns(prompt("包含模式，逗号分隔", "*.docx")),
        exclude=patterns(prompt("排除模式，可留空")),
        restricted=patterns(prompt("已知受限范围，可留空")),
        doc_type=prompt("默认文档类型（case/manual/faq/sop/other）", "case"),
        release_gate=prompt("发布闸门（published_only/allow_unknown）"),
        permission_mode="all_visible",
    )
    if prompt("是否填写高级策略（yes/no）", "no").casefold() == "yes":
        fields.update(
            minimum_chars=int(prompt("最少正文字数", "1")),
            max_age_days=int(prompt("最大文件年龄，0 表示不限", "0")) or None,
            redaction=prompt("脱敏方案（review/mask_known）", "review"),
            near_duplicate_percent=int(prompt("近重复相似度百分比", "85")),
            redaction_terms=patterns(prompt("已批准可屏蔽的名称，可留空")),
            source_priority=int(prompt("来源优先级", "0")),
            system=prompt("默认系统，可留空") or None,
            project=prompt("默认项目，可留空") or None,
        )
    fields["confirmed_by"] = prompt("负责人确认所选资料对所有认证用户可见后，请填写签名。"
                                    "留空时仅允许预检。") or None
    source = SourcePolicy.model_validate(fields)
    problems = CONNECTORS[source.type].validate(source)
    if problems:
        raise ConnectorError(problems[0])
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        yaml.safe_dump({"sources": [source.model_dump()]}, stream, sort_keys=False, allow_unicode=True)
    return {"status": "configured", "source_id": source.id, "visibility_confirmed": bool(source.confirmed_by)}


def parse_args(argv: list[str] | None):
    parser = argparse.ArgumentParser(prog="kb", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sources = commands.add_parser("sources").add_subparsers(dest="action", required=True)
    sources.add_parser("add").add_argument("--output", required=True, type=Path)
    connector = commands.add_parser("connector").add_subparsers(dest="action", required=True)
    connector.add_parser("test").add_argument("type", choices=CONNECTORS)
    sync = commands.add_parser("sync", help="preview or apply to explicit local test storage")
    sync.add_argument("--sources", required=True, type=Path)
    sync.add_argument("--source", required=True)
    destination = sync.add_mutually_exclusive_group(required=True)
    destination.add_argument("--dry-run", action="store_true")
    destination.add_argument("--test-state", type=Path)
    sync.add_argument("--approve", help="approval_id from source preview")
    search = commands.add_parser("search", help="search active chunks in local test storage")
    search.add_argument("--test-state", required=True, type=Path)
    search.add_argument("--source", required=True)
    search.add_argument("--query", required=True)
    migrate = commands.add_parser("migrate-legacy", help="map an exported legacy filename list")
    migrate.add_argument("--sources", required=True, type=Path)
    migrate.add_argument("--legacy-names", required=True, type=Path)
    migrate.add_argument("--output", required=True, type=Path)
    media = commands.add_parser("extract-media", help="extract DOCX media to a new private test directory")
    media.add_argument("--sources", required=True, type=Path)
    media.add_argument("--source", required=True)
    media.add_argument("--document-id", required=True)
    media.add_argument("--test-output", required=True, type=Path)
    return parser.parse_args(argv)


def extract_media(connector: LocalFolder, source: SourcePolicy, document_id: str, output: Path) -> dict:
    output = output.absolute()
    refs = connector.list_documents(source)
    if output.drive.startswith("\\\\") or output.resolve().is_relative_to(Path(source.path).resolve()) or any(
        linked(item) for item in (output, *output.parents)
    ):
        raise ConnectorError("invalid_media_output")
    ref = next((item for item in refs if item.document_id == document_id), None)
    if ref is None:
        raise ConnectorError("unknown_document")
    try:
        parsed = parse_word(connector.fetch(ref))
    except InvalidWord as error:
        raise ConnectorError("word_parse_failed") from error
    output.mkdir(mode=0o700)
    for image in parsed.images:
        extension = IMAGE_EXTENSIONS.get(image.mime, ".bin")
        with (output / (image.id + extension)).open("xb") as stream:
            stream.write(image.content)
    return {"status": "extracted", "images": len(parsed.images), "positions": [image.position for image in parsed.images]}


def execute(args) -> dict:
    if args.command == "sources":
        return add_source(args.output)
    if args.command == "connector":
        return connector_check(CONNECTORS[args.type])
    if args.command == "search":
        return {"status": "searched", "hits": search_test_storage(args.test_state, args.source, args.query)}
    policies = load_policies(args.sources)
    if args.command == "migrate-legacy":
        return mapping_plan(CONNECTORS["local_folder"], list(policies.values()), args.legacy_names, args.output)
    if args.source not in policies:
        raise ConnectorError("unknown_source")
    source = policies[args.source]
    connector = CONNECTORS[source.type]
    if args.command == "extract-media":
        return extract_media(connector, source, args.document_id, args.test_output)
    if args.dry_run:
        if args.approve is not None:
            raise ConnectorError("dry_run_cannot_apply")
        return preview(connector, source)
    return synchronize(connector, source, args.test_state, args.approve)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = execute(args)
    except ConnectorError as error:
        result = {"status": "blocked", "reason": str(error)}
    except FileExistsError:
        result = {"status": "blocked", "reason": "output_exists"}
    except (OSError, EOFError, ValueError, sqlite3.Error, yaml.YAMLError, RecursionError):
        result = {"status": "blocked", "reason": "local_input_or_storage_error"}
    print(json.dumps(result, sort_keys=True))
    return {"failed": 1, "blocked": 2}.get(result["status"], 0)
