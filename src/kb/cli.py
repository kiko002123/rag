"""Local source policy, preview and P2 verification commands."""

import argparse
import asyncio
import json
import math
import os
import sqlite3
from pathlib import Path

import yaml
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from app.pilot_config import CONFIG, ROOT, check_embedding_dimension
from app.settings import Settings
from src.kb.connector_check import connector_check
from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder, linked
from src.kb.connectors.policy import SourcePolicy, load_policies
from src.kb.domain import ProviderUnavailable
from src.kb.enrich import load_processing
from src.kb.migration import mapping_plan
from src.kb.ocr import Tesseract
from src.kb.parsing.word import InvalidWord
from src.kb.parsing.formats import parse_document
from src.kb.postgres_sync import database_url, synchronize_postgres
from src.kb.providers.pg_hybrid import PgHybridIndex
from src.kb.providers.replay import Recording, ReplayProvider
from src.kb.retrieval import PROFILES, HybridRetriever, load_retrieval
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
    dump = commands.add_parser("config").add_subparsers(dest="action", required=True).add_parser("dump")
    dump.add_argument("--effective", action="store_true", required=True)
    sources = commands.add_parser("sources").add_subparsers(dest="action", required=True)
    sources.add_parser("add").add_argument("--output", required=True, type=Path)
    connector = commands.add_parser("connector").add_subparsers(dest="action", required=True)
    connector.add_parser("test").add_argument("type", choices=CONNECTORS)
    sync = commands.add_parser("sync", help="preview or apply to explicitly selected test storage")
    sync.add_argument("--sources", required=True, type=Path)
    sync.add_argument("--source", required=True)
    destination = sync.add_mutually_exclusive_group(required=True)
    destination.add_argument("--dry-run", action="store_true")
    destination.add_argument("--test-state", type=Path)
    destination.add_argument("--postgres-test", action="store_true")
    sync.add_argument("--p3", action="store_true", help="apply the P3 enrichment policy and chunking rules")
    sync.add_argument("--review-file", type=Path, help="local P3 review decisions bound to document hashes")
    sync.add_argument("--ocr", action="store_true", help="recognize embedded images locally during a P3 dry-run")
    sync.add_argument("--ocr-review-output", type=Path, help="new local YAML file for redacted, unapproved OCR drafts")
    provider = sync.add_mutually_exclusive_group()
    provider.add_argument("--replay", type=Path, help="offline model recording for PostgreSQL test sync")
    provider.add_argument("--approved-provider", action="store_true",
                          help="use the holder's approved configured model for PostgreSQL assessment")
    sync.add_argument("--approve", help="approval_id from source preview")
    search = commands.add_parser("search", help="search active chunks in isolated test storage")
    lookup = search.add_mutually_exclusive_group(required=True)
    lookup.add_argument("--test-state", type=Path)
    lookup.add_argument("--postgres-test", action="store_true")
    search.add_argument("--source")
    search.add_argument("--profile", choices=PROFILES)
    search.add_argument("--replay", type=Path)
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
        parsed = parse_document(connector.fetch(ref), source)
    except InvalidWord as error:
        raise ConnectorError("word_parse_failed") from error
    output.mkdir(mode=0o700)
    for image in parsed.images:
        extension = IMAGE_EXTENSIONS.get(image.mime, ".bin")
        with (output / (image.id + extension)).open("xb") as stream:
            stream.write(image.content)
    return {"status": "extracted", "images": len(parsed.images), "positions": [image.position for image in parsed.images]}


def ocr_preview(args, connector: LocalFolder, source: SourcePolicy) -> dict:
    output = args.ocr_review_output
    if output is not None:
        output = output.absolute()
        resolved = output.resolve()
        if (output.drive.startswith("\\\\") or output.suffix.lower() not in {".yaml", ".yml"}
                or resolved.is_relative_to(ROOT.resolve()) or resolved.is_relative_to(Path(source.path).resolve())
                or not output.parent.is_dir() or any(linked(item) for item in (output, *output.parents))):
            raise ConnectorError("invalid_ocr_review_output")
        if output.exists():
            raise FileExistsError(output)
    drafts = {} if output else None
    processing = load_processing(args.review_file, ocr=Tesseract.from_environment())
    report = preview(connector, source, processing, ocr_drafts=drafts)
    if drafts:
        with os.fdopen(os.open(output, flags=os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode=0o600),
                       "w", encoding="utf-8", newline="\n") as handle:
            yaml.safe_dump({"ocr_drafts": drafts}, handle, sort_keys=False, allow_unicode=True)
    if output is not None:
        report["ocr_draft_documents"] = len(drafts)
    return report


def execute(args) -> dict:
    if args.command == "config":
        from app.dialogue import effective
        return effective()
    if args.command == "sources":
        return add_source(args.output)
    if args.command == "connector":
        return connector_check(CONNECTORS[args.type])
    if args.command == "search":
        if args.postgres_test:
            if not args.replay or not args.profile or args.source:
                raise ConnectorError("postgres_search_requires_profile_and_replay")
            return asyncio.run(postgres_search(args), loop_factory=asyncio.SelectorEventLoop)
        if not args.source or args.profile or args.replay:
            raise ConnectorError("sqlite_search_requires_source")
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
    if (args.review_file and not args.p3) or ((args.replay or args.approved_provider) and not args.postgres_test):
        raise ConnectorError("p3_options_require_matching_mode")
    if (args.ocr and not (args.p3 and args.dry_run)) or (args.ocr_review_output and not args.ocr):
        raise ConnectorError("ocr_requires_p3_dry_run")
    if args.dry_run:
        if args.approve is not None:
            raise ConnectorError("dry_run_cannot_apply")
        if args.ocr:
            return ocr_preview(args, connector, source)
        return preview(connector, source, load_processing(args.review_file) if args.p3 else None)
    if args.postgres_test:
        if not args.p3 or not (args.replay or args.approved_provider):
            raise ConnectorError("postgres_test_requires_p3_and_provider")
        return asyncio.run(postgres_test(args, connector, source), loop_factory=asyncio.SelectorEventLoop)
    if args.p3:
        raise ConnectorError("p3_requires_postgres_test_storage")
    return synchronize(connector, source, args.test_state, args.approve)


async def postgres_test(args, connector: LocalFolder, source: SourcePolicy) -> dict:
    url = database_url(os.environ.get("RAG_P3_TEST_DATABASE_URL", ""))
    if args.approved_provider:
        settings = Settings()
        provider = settings.embeddings()
        model, dimensions = settings.embedding_model, check_embedding_dimension(settings.embedding_dimensions)
    else:
        provider = ReplayProvider(Recording.load(args.replay))
        model, dimensions = CONFIG["embedding"]["model"], check_embedding_dimension()
    engine = create_async_engine(url, hide_parameters=True)
    try:
        return await synchronize_postgres(engine, connector, source, load_processing(args.review_file), args.approve,
                                          embeddings=provider, model=model, dimensions=dimensions)
    finally:
        await engine.dispose()


async def postgres_search(args) -> dict:
    if not args.query.strip():
        raise ConnectorError("empty_search")
    provider = ReplayProvider(Recording.load(args.replay))
    vector = await provider.aembed_query(args.query)
    if len(vector) != check_embedding_dimension() or not any(vector) or not all(math.isfinite(x) for x in vector):
        raise ConnectorError("invalid_query_embedding")
    engine = create_async_engine(database_url(os.environ.get("RAG_P3_TEST_DATABASE_URL", "")), hide_parameters=True)
    try:
        retrieve = HybridRetriever(PgHybridIndex(engine), load_retrieval(), args.profile,
                                   CONFIG["embedding"]["model"], provider)
        found = await retrieve.search(args.query, vector)
        return {"status": "searched", "profile": args.profile, "hits": [hit.id for hit in found.chunks],
                "vector_ids": found.vector_ids, "vector_distances": found.vector_distances,
                "keyword_ids": found.keyword_ids,
                "relaxed_filters": found.relaxed_filters, "rerank_scores": found.rerank_scores}
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = execute(args)
    except ConnectorError as error:
        result = {"status": "blocked", "reason": str(error)}
    except FileExistsError:
        result = {"status": "blocked", "reason": "output_exists"}
    except ProviderUnavailable:
        result = {"status": "blocked", "reason": "p3_model_replay_unavailable"}
    except SQLAlchemyError:
        result = {"status": "blocked", "reason": "postgres_test_error"}
    except (OSError, EOFError, ValueError, sqlite3.Error, yaml.YAMLError, RecursionError):
        result = {"status": "blocked", "reason": "local_input_or_storage_error"}
    print(json.dumps(result, sort_keys=True))
    return {"failed": 1, "blocked": 2}.get(result["status"], 0)
