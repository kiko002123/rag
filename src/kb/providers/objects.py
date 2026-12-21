"""Private, content-addressed source attachments. Never return credentials or signed URLs."""
from io import BytesIO
import os

from minio.error import S3Error
from urllib.parse import urlsplit

from src.kb.connectors import ConnectorError


class ObjectStore:
    def __init__(self, client, bucket):
        self.client, self.bucket = client, bucket

    @classmethod
    def configured(cls):
        from minio import Minio
        u = urlsplit(os.environ["MINIO_ENDPOINT"])
        if (u.scheme not in {"http", "https"} or not u.hostname or u.username or u.password
                or u.path not in ("", "/") or u.query or u.fragment):
            raise ConnectorError("invalid_object_endpoint")
        client = Minio(u.netloc, access_key=os.environ["MINIO_ACCESS_KEY"],
                       secret_key=os.environ["MINIO_SECRET_KEY"], secure=u.scheme == "https")
        return cls(client, os.environ["MINIO_BUCKET"])

    def archive(self, raw, images):
        prefix = f"rag-b11/{raw.ref.source_id}/{raw.ref.document_id}/{raw.content_hash}/"
        paths = {}
        for name, content, mime in [("source", raw.content, raw.mime),
                                    *((image.digest, image.content, image.mime) for image in images)]:
            if name in paths:
                continue
            key = prefix + name
            try:
                try:
                    record = self.client.stat_object(self.bucket, key)
                except S3Error as error:
                    if error.code not in ("NoSuchKey", "NoSuchObject"):
                        raise
                    self.client.put_object(self.bucket, key, BytesIO(content), len(content), content_type=mime)
                    record = self.client.stat_object(self.bucket, key)
                if record.size != len(content):
                    raise ValueError
            except Exception:
                raise ConnectorError("attachment_upload_failed") from None
            paths[name] = key
        return paths
