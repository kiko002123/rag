"""Explicit, local test storage for P2. Production continues to use pgvector."""

import contextlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder, linked
from src.kb.connectors.policy import SourcePolicy
from src.kb.parsing.word import PARSER_VERSION
from src.kb.sync import PreparedDocument, approval_id, prepare_source, source_report


APPLICATION_ID = 0x4B425032
SCHEMA = f"""
    BEGIN IMMEDIATE;
    CREATE TABLE sources (
        id TEXT PRIMARY KEY,
        policy_hash TEXT NOT NULL,
        enabled INTEGER NOT NULL
    );
    CREATE TABLE versions (
        document_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        source_id TEXT NOT NULL REFERENCES sources(id),
        external_id TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        parser_version TEXT NOT NULL,
        policy_hash TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('active', 'superseded')),
        PRIMARY KEY (document_id, version)
    );
    CREATE UNIQUE INDEX one_active_version ON versions(document_id) WHERE status = 'active';
    CREATE INDEX versions_by_source ON versions(source_id);
    CREATE TABLE blocks (
        document_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        chunk_id TEXT NOT NULL,
        position INTEGER NOT NULL,
        text TEXT NOT NULL,
        PRIMARY KEY (document_id, version, chunk_id),
        FOREIGN KEY (document_id, version) REFERENCES versions(document_id, version) ON DELETE CASCADE
    );
    CREATE TABLE tombstones (
        document_id TEXT NOT NULL,
        version INTEGER NOT NULL,
        chunk_id TEXT NOT NULL,
        withdrawn_at TEXT NOT NULL,
        PRIMARY KEY (document_id, version, chunk_id)
    );
    CREATE TABLE holds (
        source_id TEXT NOT NULL REFERENCES sources(id),
        document_id TEXT NOT NULL,
        reasons TEXT NOT NULL,
        PRIMARY KEY (source_id, document_id)
    );
    PRAGMA application_id = {APPLICATION_ID};
    PRAGMA user_version = 1;
    COMMIT;
"""


@contextlib.contextmanager
def open_test_storage(path: Path, *, create: bool = False):
    path = path.absolute()
    if path.drive.startswith("\\\\") or path.suffix != ".sqlite3" or any(
        linked(item) for item in (path, *path.parents)
    ):
        raise ConnectorError("invalid_test_storage_path")
    new = False
    if create and not path.exists():
        try:
            with path.open("xb"):
                new = True
        except FileExistsError:
            pass
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        if new:
            db.executescript(SCHEMA)
        if (db.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
                or db.execute("PRAGMA user_version").fetchone()[0] != 1):
            raise ConnectorError("not_p2_test_storage")
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")
        with db:
            yield db


def suspend_source(path: Path, source_id: str) -> None:
    if path.exists():
        with open_test_storage(path) as db:
            db.execute("UPDATE sources SET enabled = 0 WHERE id = ?", (source_id,))


def withdraw(db, document_id: str, timestamp: str) -> None:
    db.execute(
        """INSERT INTO tombstones
           SELECT document_id, version, chunk_id, ? FROM blocks WHERE document_id = ?""",
        (timestamp, document_id),
    )
    db.execute("DELETE FROM versions WHERE document_id = ?", (document_id,))


def store_document(db, item: PreparedDocument, active, policy_hash: str) -> str:
    doc_id = item.ref.document_id
    if active and (
        active["content_hash"], active["parser_version"], active["policy_hash"]
    ) == (item.content_hash, PARSER_VERSION, policy_hash):
        return "unchanged"
    version = db.execute(
        """SELECT coalesce(max(version), 0) + 1 FROM (
               SELECT version FROM versions WHERE document_id = ?
               UNION ALL
               SELECT version FROM tombstones WHERE document_id = ?
           ) AS past_versions""", (doc_id, doc_id),
    ).fetchone()[0]
    db.execute("UPDATE versions SET status = 'superseded' WHERE document_id = ? AND status = 'active'", (doc_id,))
    db.execute(
        """INSERT INTO versions (document_id, version, source_id, external_id, content_hash,
                                 parser_version, policy_hash, status)
           VALUES (?, ?, ?, ?, ?, ?, ?, 'active')""",
        (doc_id, version, item.ref.source_id, item.ref.external_id, item.content_hash, PARSER_VERSION, policy_hash),
    )
    db.executemany(
        "INSERT INTO blocks (document_id, version, chunk_id, position, text) VALUES (?, ?, ?, ?, ?)",
        ((doc_id, version, block.chunk_id, block.position, block.text) for block in item.blocks),
    )
    return "updated" if active else "created"


def publish(db, source: SourcePolicy, documents: list[PreparedDocument]) -> dict:
    policy_hash = source.fingerprint()
    db.execute(
        """INSERT INTO sources (id, policy_hash, enabled) VALUES (?, ?, 1)
           ON CONFLICT(id) DO UPDATE SET policy_hash = excluded.policy_hash, enabled = 1""",
        (source.id, policy_hash),
    )
    active = {item["document_id"]: item for item in db.execute(
        "SELECT * FROM versions WHERE source_id = ? AND status = 'active'", (source.id,),
    )}
    db.execute("DELETE FROM holds WHERE source_id = ?", (source.id,))
    totals = dict.fromkeys(("created", "updated", "unchanged", "withdrawn", "quarantined"), 0)
    timestamp = datetime.now(UTC).isoformat()
    for item in documents:
        current = active.pop(item.ref.document_id, None)
        if item.eligible:
            totals[store_document(db, item, current, policy_hash)] += 1
        else:
            db.execute("INSERT INTO holds VALUES (?, ?, ?)",
                       (source.id, item.ref.document_id, json.dumps(sorted(item.issues))))
            totals["quarantined"] += 1
            if current:
                withdraw(db, item.ref.document_id, timestamp)
                totals["withdrawn"] += 1
    for document_id in active:
        withdraw(db, document_id, timestamp)
        totals["withdrawn"] += 1
    totals["active_blocks"] = db.execute(
        """SELECT count(*) FROM blocks JOIN versions USING (document_id, version)
           WHERE source_id = ? AND status = 'active'""", (source.id,),
    ).fetchone()[0]
    return totals


def synchronize(connector: LocalFolder, source: SourcePolicy, state_path: Path, approval: str | None) -> dict:
    catalog = connector.scan(source)
    if state_path.drive.startswith("\\\\"):
        raise ConnectorError("invalid_test_storage_path")
    if not catalog.issues and state_path.resolve().is_relative_to(Path(source.path).resolve()):
        raise ConnectorError("test_storage_inside_source")
    if catalog.issues or not source.confirmed_by:
        if not source.confirmed_by:
            catalog.issues.append("visibility_confirmation_required")
        suspend_source(state_path, source.id)
        return source_report(source, catalog, [], sampled=False)

    ticket = approval_id(source, catalog)
    if not state_path.exists() and approval != ticket:
        raise ConnectorError("source_approval_required")
    with open_test_storage(state_path, create=approval == ticket) as db:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT policy_hash, enabled FROM sources WHERE id = ?", (source.id,)).fetchone()
        if approval is not None and approval != ticket:
            raise ConnectorError("source_approval_mismatch")
        if not saved or not saved["enabled"] or saved["policy_hash"] != source.fingerprint():
            if approval != ticket:
                raise ConnectorError("source_approval_required")
        try:
            documents = prepare_source(connector, source, catalog.refs)
        except ConnectorError as error:
            if str(error) != "restricted_entries":
                raise
            db.execute("UPDATE sources SET enabled = 0 WHERE id = ?", (source.id,))
            catalog.issues.append("restricted_entries")
            return source_report(source, catalog, [], sampled=False)
        final_catalog = connector.scan(source)
        if final_catalog.issues:
            db.execute("UPDATE sources SET enabled = 0 WHERE id = ?", (source.id,))
            return source_report(source, final_catalog, [], sampled=False)
        if ticket != approval_id(source, final_catalog):
            raise ConnectorError("source_changed")
        report = source_report(source, catalog, documents, sampled=False)
        report.update(status="synchronized", sync=publish(db, source, documents))
        return report


def search_test_storage(path: Path, source_id: str, query: str) -> list[dict]:
    if not query.strip():
        raise ConnectorError("empty_search")
    with open_test_storage(path) as db:
        result = db.execute(
            """SELECT blocks.document_id, blocks.version, chunk_id, position FROM blocks
               JOIN versions USING (document_id, version)
               JOIN sources ON sources.id = versions.source_id
               WHERE source_id = ? AND sources.enabled = 1 AND versions.status = 'active'
                 AND instr(lower(blocks.text), lower(?)) > 0
               ORDER BY blocks.document_id, blocks.position, chunk_id""",
            (source_id, query),
        )
        return [dict(row) for row in result]
