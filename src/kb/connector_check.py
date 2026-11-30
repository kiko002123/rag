"""Run the source connector contract against a temporary synthetic catalog."""

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document

from src.kb.connectors import ConnectorError
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy
from src.kb.sync import preview
from src.kb.test_storage import search_test_storage, synchronize


def connector_check(connector: LocalFolder) -> dict:
    with TemporaryDirectory(prefix="kb-contract-") as temporary:
        root = Path(temporary)
        documents = root / "source"
        documents.mkdir()
        source = SourcePolicy(
            id="connector-contract", type=connector.type, path=str(documents), permission_mode="all_visible",
            confirmed_by="Synthetic owner", doc_type="case", release_gate="allow_unknown",
        )
        checks = {
            "invalid_config": connector.validate(source.model_copy(update={"path": str(root / "absent")}))
            == ["invalid_source_root"],
        }
        word = Document()
        word.add_heading("处理步骤", 1)
        word.add_paragraph("A synthetic relay is available.")
        fixture = documents / "relay.docx"
        word.save(fixture)
        refs = connector.list_documents(source)
        fetched = connector.fetch(refs[0])
        checks["fetch_bytes_and_hash"] = (
            fetched.content == fixture.read_bytes() and sha256(fetched.content).hexdigest() == fetched.content_hash
        )
        checks["incremental"] = (
            connector.list_documents(source, refs[0].modified_at - timedelta(seconds=1)) == refs
            and connector.list_documents(source, datetime.now(UTC) + timedelta(seconds=1)) == []
        )
        report = preview(connector, source)
        state = root / "contract.sqlite3"
        first = synchronize(connector, source, state, report["approval_id"])
        hits = search_test_storage(state, source.id, "synthetic relay")
        repeated = synchronize(connector, source, state, None)
        checks["idempotent_sync"] = (
            first["sync"]["created"] == 1 and repeated["sync"]["unchanged"] == 1
            and len(hits) == 1 and search_test_storage(state, source.id, "synthetic relay") == hits
        )
        restricted = preview(connector, source.model_copy(update={"restricted": ["relay.docx"]}))
        checks["restricted_source"] = restricted["status"] == "blocked" and restricted["counts"]["restricted"] == 1
        fixture.unlink()
        deleted = synchronize(connector, source, state, None)
        checks["deletes"] = (
            connector.list_documents(source) == [] and deleted["sync"]["withdrawn"] == 1
            and search_test_storage(state, source.id, "synthetic relay") == []
        )
        try:
            connector.fetch(refs[0])
        except ConnectorError as error:
            checks["failure_code"] = str(error) == "source_changed"
        else:
            checks["failure_code"] = False
        declared = connector.capabilities()
        checks["capabilities"] = declared == {"incremental", "deletes"} and all(checks[key] for key in declared)
    return {"status": "passed" if all(checks.values()) else "failed", "checks": checks}
