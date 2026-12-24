"""List and fetch supported documents from a configured local source."""

import os
import stat
from dataclasses import dataclass, field
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname

from src.kb.connectors import ConnectorError, RawDocument, SourceDocumentRef
from src.kb.connectors.policy import SourcePolicy


DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
FORMATS = {".docx": DOCX_MIME, ".md": "text/markdown", ".txt": "text/plain", ".pdf": "application/pdf"}
MAX_DOCX_BYTES = 16 * 1024 * 1024


@dataclass
class Catalog:
    refs: list[SourceDocumentRef] = field(default_factory=list)
    excluded: int = 0
    unsupported: int = 0
    restricted: int = 0
    issues: list[str] = field(default_factory=list)


def fingerprint(info: os.stat_result) -> tuple[int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def matches(name: str, patterns: list[str]) -> bool:
    return any(fnmatchcase(name.casefold(), pattern.casefold()) for pattern in patterns)


def linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


class LocalFolder:
    # A larger input is permitted only for an explicitly approved DOCX digest.
    approved_large: frozenset[str] = frozenset()
    type = "local_folder"

    def capabilities(self) -> frozenset[str]:
        return frozenset({"incremental", "deletes"})

    def validate(self, source: SourcePolicy) -> list[str]:
        root = Path(source.path)
        if root.drive.startswith("\\\\") or not root.is_absolute() or not root.is_dir() or any(
            linked(item) for item in (root, *root.parents)
        ):
            return ["invalid_source_root"]
        if not source.include:
            return ["empty_include"]
        return []

    def scan(self, source: SourcePolicy) -> Catalog:
        catalog = Catalog(issues=self.validate(source))
        if catalog.issues:
            return catalog
        root = Path(source.path)

        def listing_error(_):
            catalog.issues.append("source_listing_failed")

        try:
            for parent, folders, files in root.walk(on_error=listing_error, follow_symlinks=False):
                for name in list(folders):
                    directory = parent / name
                    external_id = directory.relative_to(root).as_posix()
                    if matches(external_id + "/", source.exclude) or matches(external_id, source.exclude):
                        folders.remove(name)
                        catalog.excluded += 1
                    elif linked(directory) or matches(external_id, source.restricted):
                        folders.remove(name)
                        catalog.restricted += 1
                for name in files:
                    path = parent / name
                    external_id = path.relative_to(root).as_posix()
                    if matches(external_id, source.exclude):
                        catalog.excluded += 1
                    elif linked(path) or (
                        matches(external_id, source.include) and matches(external_id, source.restricted)
                    ):
                        catalog.restricted += 1
                    elif path.suffix.lower() not in FORMATS:
                        if matches(external_id, source.include):
                            catalog.unsupported += 1
                    elif matches(external_id, source.include):
                        info = path.stat(follow_symlinks=False)
                        if not stat.S_ISREG(info.st_mode) or not info.st_mode & 0o444:
                            catalog.restricted += 1
                            continue
                        catalog.refs.append(SourceDocumentRef(
                            source.id, external_id, path.as_uri(), datetime.fromtimestamp(info.st_mtime, UTC),
                            fingerprint(info),
                        ))
        except OSError:
            catalog.issues.append("source_listing_failed")
        catalog.refs.sort(key=lambda item: item.external_id)
        if len({ref.external_id.casefold() for ref in catalog.refs}) != len(catalog.refs):
            catalog.issues.append("ambiguous_source_paths")
        if catalog.restricted:
            catalog.issues.append("restricted_entries")
        catalog.issues = list(dict.fromkeys(catalog.issues))
        return catalog

    def list_documents(self, source: SourcePolicy, since: datetime | None = None) -> list[SourceDocumentRef]:
        catalog = self.scan(source)
        if catalog.issues:
            raise ConnectorError(catalog.issues[0])
        return [ref for ref in catalog.refs if since is None or ref.modified_at > since]

    def fetch(self, ref: SourceDocumentRef) -> RawDocument:
        uri = urlsplit(ref.uri)
        if uri.scheme != "file" or uri.netloc or uri.query or uri.fragment:
            raise ConnectorError("invalid_document_reference")
        path = Path(url2pathname(uri.path))
        if path.drive.startswith("\\\\") or not path.is_absolute() or path.suffix.lower() not in FORMATS:
            raise ConnectorError("invalid_document_reference")
        extended = bool(self.approved_large and ref.source_id=="b11-demo" and path.suffix.lower()==".docx")
        limit = 32*1024*1024 if extended else MAX_DOCX_BYTES
        if ref.version_hint[2] > limit:
            raise ConnectorError("document_too_large")
        try:
            if any(linked(item) for item in (path, *path.parents)):
                raise ConnectorError("restricted_entries")
            with path.open("rb") as stream:
                if fingerprint(os.fstat(stream.fileno())) != ref.version_hint:
                    raise ConnectorError("source_changed")
                content = stream.read(limit + 1)
                if len(content)>MAX_DOCX_BYTES and sha256(content).hexdigest() not in self.approved_large:
                    raise ConnectorError("document_too_large")
                if len(content) != ref.version_hint[2] or fingerprint(os.fstat(stream.fileno())) != ref.version_hint:
                    raise ConnectorError("source_changed")
        except PermissionError as error:
            raise ConnectorError("restricted_entries") from error
        except OSError as error:
            raise ConnectorError("source_changed") from error
        return RawDocument(ref, content, FORMATS[path.suffix.lower()], path.name, {}, datetime.now(UTC), sha256(content).hexdigest())
