"""Run the localhost A-page trial or import the five published Word cases locally."""

import argparse
import asyncio
import json
import os
import sys
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import psycopg
import uvicorn
from psycopg import sql
from sqlalchemy.ext.asyncio import create_async_engine

from app.pilot_config import CONFIG, ROOT
from app.store import CaseStore
from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.enrich import load_processing
from src.kb.ocr import Tesseract
from src.kb.postgres_sync import bootstrap, database_url, synchronize_postgres
from src.kb.providers.local_preview import MODEL, LocalPreview
from src.kb.providers.pg_hybrid import PgHybridIndex
from src.kb.sync import approval_id


DIMENSIONS = CONFIG["embedding"]["dim"]
TRIAL_PORT = 18086
ADMIN_DATABASE = "postgresql+psycopg://p3_local@127.0.0.1:55487/postgres"
OWNER_DB = "rag_p3_test_p2b_owner"
OWNER_SOURCE = ROOT.parent / "demo"
OWNER_SUMMARY = ROOT.parent / "p0-private" / "P2b-trial" / "import-summary.json"


@dataclass(frozen=True)
class PreviewSettings:
    provider: LocalPreview
    embedding_model: str = MODEL
    embedding_dimensions: int = DIMENSIONS

    def embeddings(self):
        return self.provider


def run_async(coroutine):
    factory = asyncio.SelectorEventLoop if os.name == "nt" else None
    return asyncio.run(coroutine, loop_factory=factory)


def local_db(name: str):
    from sqlalchemy.engine import make_url

    admin = make_url(os.environ.get("RAG_P2B_POSTGRES_ADMIN", ADMIN_DATABASE))
    if admin.host not in {"localhost", "127.0.0.1", "::1"} or admin.query:
        raise ConnectorError("p2b_requires_loopback_postgres")
    return database_url(admin.set(database=name).render_as_string(hide_password=False))


def pg_dsn(url) -> str:
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


def ensure_database(url) -> None:
    with psycopg.connect(pg_dsn(url.set(database="postgres")), autocommit=True) as conn:
        try:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(url.database)))
        except psycopg.errors.DuplicateDatabase:
            pass
    with psycopg.connect(pg_dsn(url)) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('rag-p2b-schema', 0))")
        if not conn.execute("SELECT to_regclass('rag_chunks') IS NOT NULL").fetchone()[0]:
            conn.execute((ROOT / "db/init.sql").read_text(encoding="utf-8"))


@asynccontextmanager
async def preview_lifespan(app, url):
    engine = create_async_engine(url, hide_parameters=True)
    from app.dialogue import install, profile_from_env
    settings = PreviewSettings(LocalPreview(DIMENSIONS))
    try:
        async with engine.begin() as conn:
            await bootstrap(conn)
        app.state.cases = CaseStore(engine, settings)
        install(app.state, PgHybridIndex(engine), MODEL, profile_from_env(), storage="postgres")
        app.state.diagnostic_inspector = True
        app.state.chat = settings.provider
        app.state.local_preview = True
        await app.state.cases.initialize_feedback()
        yield
    finally:
        await engine.dispose()


def preview_app(url):
    from app.api import create_app

    @asynccontextmanager
    async def lifespan(app):
        async with preview_lifespan(app, url):
            yield

    return create_app(lifespan)


async def sync_source(url, folder: Path, source_id: str, *, expected: int | None = None, ocr=None,
                      terms: list[str] | None = None) -> dict:
    source = SourcePolicy(id=source_id, type="local_folder", path=str(folder), doc_type="case",
                          permission_mode="all_visible", confirmed_by="local operator", release_gate="published_only",
                          redaction_terms=terms or [])
    connector = LocalFolder()
    rules = load_processing(ocr=ocr, block_review=True)
    catalog = connector.scan(source)
    if catalog.issues:
        raise ConnectorError(catalog.issues[0])
    engine = create_async_engine(url, hide_parameters=True)
    try:
        report = await synchronize_postgres(engine, connector, source, rules, approval_id(source, catalog, rules),
                                            embeddings=LocalPreview(DIMENSIONS), model=MODEL, dimensions=DIMENSIONS,
                                            expected_published=expected)
    finally:
        await engine.dispose()
    if report["status"] != "synchronized":
        raise ConnectorError("source_not_synchronized")
    return report


def import_owner(source: Path, summary: Path, redaction_terms: Path | None) -> dict:
    started = perf_counter()
    source = source.absolute()
    summary = summary.resolve()
    if source.resolve().is_relative_to(ROOT) or summary.is_relative_to(source.resolve()) or summary.is_relative_to(ROOT):
        raise ConnectorError("owner_files_require_separate_local_paths")
    terms = []
    if redaction_terms is not None:
        terms = [line.strip() for line in redaction_terms.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    ocr = Tesseract.from_environment()
    url = local_db(OWNER_DB)
    ensure_database(url)
    report = run_async(sync_source(url, source, "p2b-owner", expected=5, ocr=ocr, terms=terms))
    totals = report["published_summary"]
    amounts = {**totals, "total_blocks": totals["indexed_blocks"] + totals["quarantined_blocks"],
               "trial_required_operations": 1, "import_elapsed_seconds": round(perf_counter() - started, 2),
               "review_items": totals["quarantined_blocks"] + totals["images_pending_review"],
               "review_elapsed_seconds": None}
    summary.parent.mkdir(parents=True, exist_ok=True)
    temporary = summary.with_suffix(".tmp")
    temporary.write_text(json.dumps(amounts, indent=2) + "\n", encoding="utf-8")
    temporary.replace(summary)
    return amounts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True, dest="action")
    serve = actions.add_parser("serve")
    serve.add_argument("--port", type=int, default=TRIAL_PORT)
    owner = actions.add_parser("import")
    owner.add_argument("--source", type=Path, default=OWNER_SOURCE)
    owner.add_argument("--summary", type=Path, default=OWNER_SUMMARY)
    owner.add_argument("--redaction-terms", type=Path)
    args = parser.parse_args()
    try:
        if args.action == "import":
            print(json.dumps(import_owner(args.source, args.summary, args.redaction_terms), indent=2))
        else:
            url = local_db(OWNER_DB)
            ensure_database(url)
            server = uvicorn.Server(uvicorn.Config(preview_app(url), host="127.0.0.1", port=args.port, access_log=False))
            run_async(server.serve())
    except ConnectorError as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception as error:
        # Case files, query text and connection details must stay off the import console.
        print(type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
