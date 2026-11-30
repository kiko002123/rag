import argparse
import asyncio
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from app.settings import Settings
from app.store import CaseStore
from src.kb.domain import ProviderUnavailable


async def ingest(path: Path) -> None:
    settings = Settings()
    engine = create_async_engine(settings.database_url(), hide_parameters=True)
    try:
        count = await CaseStore(engine, settings).ingest(path)
    finally:
        await engine.dispose()
    print(f"{path.name}: {count} chunks indexed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Index an approved Word document in the RAG pilot.")
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.path.suffix.lower() != ".docx" or not args.path.is_file():
        parser.error("path must be an existing .docx file")
    try:
        asyncio.run(ingest(args.path))
    except (ProviderUnavailable, SQLAlchemyError, ValueError) as error:
        parser.exit(1, f"Import failed ({type(error.__cause__ or error).__name__}).\n")
