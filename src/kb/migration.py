"""Prepare a legacy filename-to-source identity map without connecting to a database."""

import json
from collections import defaultdict
from pathlib import Path, PurePosixPath, PureWindowsPath

from src.kb.connectors import ConnectorError, stable_id
from src.kb.connectors.local_folder import LocalFolder
from src.kb.connectors.policy import SourcePolicy


def mapping_plan(
    connector: LocalFolder, sources: list[SourcePolicy], legacy_path: Path, output: Path,
) -> dict:
    names = json.loads(legacy_path.read_bytes())
    if not isinstance(names, list) or not all(
        isinstance(name, str) and 0 < len(name) <= 255 and PurePosixPath(name).name == name
        and PureWindowsPath(name).name == name and PurePosixPath(name).suffix.lower() == ".docx"
        for name in names
    ):
        raise ConnectorError("invalid_legacy_names")
    names = list(dict.fromkeys(names))
    if len({name.casefold() for name in names}) != len(names):
        raise ConnectorError("ambiguous_legacy_keys")
    candidates = defaultdict(list)
    for source in sources:
        for ref in connector.list_documents(source):
            candidates[PurePosixPath(ref.external_id).name.casefold()].append(ref)

    mappings, details = [], []
    counts = dict.fromkeys(("ambiguous", "unmatched"), 0)
    for name in names:
        available = candidates[name.casefold()]
        if len(available) != 1:
            reason = "ambiguous" if available else "unmatched"
            counts[reason] += 1
            details.append({"legacy_id": stable_id("legacy", name), "reason": reason,
                            "candidate_document_ids": [item.document_id for item in available]})
            continue
        ref = available[0]
        mappings.append({"legacy_filename": name, "source_id": ref.source_id,
                         "external_id": ref.external_id, "document_id": ref.document_id})
    if details:
        return {"status": "blocked", "mapped": 0, **counts, "issues": details}
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump({"mappings": mappings}, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    return {"status": "mapped", "mapped": len(mappings), **counts}
