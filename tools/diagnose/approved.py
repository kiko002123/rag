"""Owner-approved versions only. This local registry never enters Git."""
import json
from pathlib import Path
import os


def approved_source(source,loader):
    registry=Path(os.environ["LOCALAPPDATA"])/"Aiops"/"b11"/"approved-versions.json"
    if source.id!="b11-demo" or not registry.exists():
        return source
    versions=json.loads(registry.read_text(encoding="utf8"))
    refs=loader.list_documents(source)
    hashes={r.external_id:versions[r.document_id] for r in refs if r.document_id in versions}
    if len(hashes)!=len(versions):
        raise ValueError("approved source no longer present")
    loader.approved_large=frozenset(hashes.values())
    return source.model_copy(update={"published_hashes":hashes})
