"""Synchronize configured local Word sources to the application's managed index."""

import argparse
import asyncio
import json
import math
import os
from collections import Counter
from pathlib import Path

import yaml
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from app.settings import IndexSettings
from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import load_policies
from src.kb.domain import ProviderUnavailable
from src.kb.enrich import load_processing
from src.kb.ocr import DEFAULT_AUTO_APPROVE_CONFIDENCE, Tesseract, auto_approval_threshold
from src.kb.postgres_sync import synchronize_postgres
from src.kb.telemetry import EventLog


def summary_for_source(source_id: str, report: dict) -> dict:
    sync, counts = report.get("sync", {}), report.get("counts", {})
    ocr = Counter()
    for document in report.get("documents", []):
        ocr.update(document.get("image_status", {}).get("ocr_counts", {}))
    alerts = len(report.get("source_issues", [])) + report.get("review_queue", {}).get("total", 0)
    alerts += sum(value for key, value in ocr.items() if key not in {"reviewed", "auto_approved"})
    created = sync.get("created", 0)
    return {"source": source_id, "status": report["status"], "cached": report.get("cached", False),
            "created": created, "updated": sync.get("updated", 0) - created,
            "skipped": sync.get("unchanged", 0) + counts.get("inspected", 0) - counts.get("eligible", 0),
            "withdrawn": sync.get("withdrawn", 0), "alerts": alerts, "ocr": dict(sorted(ocr.items()))}


async def run_batch(engine, settings, sources, processing, *, production_database: str | None,
                    approval: str | None = None, ocr_unavailable: bool = False) -> dict:
    rows = []
    connector = LocalFolder()
    embeddings = settings.embeddings()
    from src.kb.providers.objects import ObjectStore
    objects = ObjectStore.configured() if os.getenv("RAG_MINIO_ENABLED") == "true" else None
    for source in sources:
        try:
            report = await synchronize_postgres(engine, connector, source, processing, approval,
                                                embeddings=embeddings, model=settings.embedding_model,
                                                dimensions=int(settings.embedding_dimensions),
                                                production_database=production_database, objects=objects)
            row = summary_for_source(source.id, report)
        except (ConnectorError, ProviderUnavailable, SQLAlchemyError, OSError, ValueError) as error:
            row = {"source": source.id, "status": "error", "code": type(error).__name__,
                   "created": 0, "updated": 0, "skipped": 0, "withdrawn": 0, "alerts": 1, "ocr": {}}
        rows.append(row)
    totals = {key: sum(row[key] for row in rows) for key in ("created", "updated", "skipped", "withdrawn", "alerts")}
    if ocr_unavailable:
        totals["alerts"] += 1
    return {"event": "auto_sync", "status": "synchronized" if all(row["status"] == "synchronized" for row in rows)
            else "incomplete", "sources": rows, "totals": totals, "ocr_unavailable": ocr_unavailable}


async def schedule(batch, interval: float | None) -> int:
    while True:
        result = await batch()
        if interval is None:
            return result
        await asyncio.sleep(interval)


async def serve(args, settings, processing, *, ocr_unavailable: bool) -> int:
    url = settings.database_url()
    engine = create_async_engine(url, hide_parameters=True)
    telemetry = EventLog(settings.telemetry_file)

    async def poll():
        try:
            sources = load_policies(args.sources)
            selection = [sources[args.source]] if args.source else list(sources.values())
        except (OSError, KeyError, ValueError, yaml.YAMLError):
            print(json.dumps({"event": "auto_sync", "status": "source_configuration_invalid"}), flush=True)
            return 1
        result = await run_batch(engine, settings, selection, processing, production_database=url.database,
                                 approval=args.approval_id, ocr_unavailable=ocr_unavailable)
        await asyncio.to_thread(telemetry.write, result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return int(result["status"] != "synchronized")

    try:
        return await schedule(poll, args.interval)
    finally:
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", required=True, type=Path, help="Approved all-visible source configuration.")
    parser.add_argument("--source", help="Process one configured source ID.")
    parser.add_argument("--approval-id", help="Use an explicit approval from the existing manual dry run.")
    parser.add_argument("--reviews", type=Path, help="Local reviewed overrides, if supplied.")
    parser.add_argument("--allow-cloud", action="store_true", help="Allow the configured embedding endpoint.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Run one batch (default).")
    mode.add_argument("--interval", type=float, help="Seconds between completed batches.")
    args = parser.parse_args(argv)
    if args.interval is not None and (not math.isfinite(args.interval) or args.interval <= 0):
        parser.error("--interval must be a positive number of seconds")
    if args.approval_id and (not args.source or args.interval is not None):
        parser.error("--approval-id requires --source and a single run")
    if not args.allow_cloud and os.environ.get("RAG_SYNC_ALLOW_CLOUD", "false").strip().lower() not in {
        "1", "true", "yes", "on",
    }:
        parser.error("set RAG_SYNC_ALLOW_CLOUD=true or use --allow-cloud for the approved embedding endpoint")

    try:
        settings = IndexSettings()
        auto = args.approval_id is None
        ocr = None
        ocr_unavailable = False
        if auto:
            try:
                ocr = Tesseract.from_environment()
            except ConnectorError:
                ocr_unavailable = True
        threshold = auto_approval_threshold(os.environ.get("RAG_OCR_AUTO_APPROVE_CONFIDENCE",
                                                            DEFAULT_AUTO_APPROVE_CONFIDENCE))
        processing = load_processing(args.reviews, ocr=ocr, auto_admission=auto,
                                     ocr_auto_approve_confidence=threshold)
        factory = asyncio.SelectorEventLoop if os.name == "nt" else None
        return asyncio.run(serve(args, settings, processing, ocr_unavailable=ocr_unavailable), loop_factory=factory)
    except KeyboardInterrupt:
        return 130
    except (OSError, ProviderUnavailable, SQLAlchemyError, ValueError, yaml.YAMLError) as error:
        print(json.dumps({"event": "auto_sync", "status": "error", "code": type(error).__name__}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
