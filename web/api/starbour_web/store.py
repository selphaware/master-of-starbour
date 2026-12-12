"""Where each player's save lives: one gzipped save document (C6) per player in S3, ``saves/<uid>.json.gz``."""
from __future__ import annotations

import gzip
import json


def pack(doc: dict) -> bytes:
    return gzip.compress(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), compresslevel=6)


def unpack(blob: bytes) -> dict:
    return json.loads(gzip.decompress(blob).decode("utf-8"))


class MemoryStore:
    """For tests."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def load(self, uid: str) -> dict | None:
        blob = self.blobs.get(uid)
        return unpack(blob) if blob is not None else None

    def save(self, uid: str, doc: dict) -> None:
        self.blobs[uid] = pack(doc)

    def delete(self, uid: str) -> None:
        self.blobs.pop(uid, None)


class S3Store:
    def __init__(self, bucket: str, client=None) -> None:
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.s3 = client
        self.bucket = bucket

    def _key(self, uid: str) -> str:
        return f"saves/{uid}.json.gz"

    def load(self, uid: str) -> dict | None:
        try:
            got = self.s3.get_object(Bucket=self.bucket, Key=self._key(uid))
        except self.s3.exceptions.NoSuchKey:
            return None
        return unpack(got["Body"].read())

    def save(self, uid: str, doc: dict) -> None:
        self.s3.put_object(Bucket=self.bucket, Key=self._key(uid), Body=pack(doc), ContentType="application/json",
                           ContentEncoding="gzip")

    def delete(self, uid: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=self._key(uid))
