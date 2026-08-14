"""Artifact storage — the one seam between job artifacts and where they live.

Every durable artifact a job produces (``status.json``, page images,
prediction JSONs, ``manifest.json``, ``error.log``) goes through a
:class:`Storage`. Two backends exist:

* :class:`SpacesStorage` — DigitalOcean Spaces (S3-compatible, via boto3).
  The real backend, used in **both** local development and production.
  Environments are separated by key prefix inside one bucket (``dev/``
  vs ``prod/``), so the deployed code path is never the first time the
  S3 code runs.
* :class:`LocalStorage` — plain filesystem, laid out identically to the
  pre-Spaces on-disk tree. Kept for the offline case: the test suite and
  ``make dev`` with no credentials configured.

Keys are always **relative to the backend's prefix** — callers write
``jobs/{id}/status.json`` and the backend prepends ``dev/`` (Spaces) or
the data root (local). Callers never see the prefix, which is what makes
the dev/prod split a pure config change.

Local disk does not disappear: the pipeline still needs a scratch
directory to hand real ``Path`` objects to ``svr.download`` and the
detectors. Scratch is ephemeral — Storage is the durable record.
"""

from __future__ import annotations

import mimetypes
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol, runtime_checkable

from svr_api.config import Settings


class StorageError(RuntimeError):
    """Backend failure (missing key, transport error, bad credentials)."""


@runtime_checkable
class Storage(Protocol):
    """Durable artifact store, keyed by ``/``-separated relative paths."""

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None: ...

    def put_file(self, key: str, path: Path, content_type: str | None = None) -> None:
        """Upload ``path``. ``content_type`` is guessed from the suffix if omitted."""

    def get_bytes(self, key: str) -> bytes:
        """Return the object's contents. Raises :class:`KeyError` if absent."""

    def download_to(self, key: str, path: Path) -> None:
        """Write the object to a local ``path``, creating parents."""

    def exists(self, key: str) -> bool: ...

    def list_prefix(self, prefix: str) -> Iterator[str]:
        """Yield every key under ``prefix``, prefix-relative-to-root form."""

    def delete_prefix(self, prefix: str) -> None:
        """Delete every key under ``prefix``. Used by retention sweeps."""

    def presigned_url(self, key: str, ttl_seconds: int) -> str | None:
        """A time-limited public URL for ``key``.

        Returns ``None`` when the backend cannot presign (i.e. local
        disk) — callers must then serve the bytes themselves. Making
        this a nullable return rather than a raised error keeps the page
        endpoint free of backend ``isinstance`` checks.
        """


def _guess_type(path_or_key: str) -> str:
    return mimetypes.guess_type(path_or_key)[0] or "application/octet-stream"


# ── Local filesystem ─────────────────────────────────────────────────────


class LocalStorage:
    """Filesystem backend rooted at ``root``.

    Writes are atomic (``tempfile`` → :func:`os.replace`) so a crash
    mid-write leaves the previous version intact — the property the job
    registry has always relied on for ``status.json``.
    """

    def __init__(self, root: Path) -> None:
        self._root = root

    def _path(self, key: str) -> Path:
        return self._root / key

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)

    def put_file(self, key: str, path: Path, content_type: str | None = None) -> None:
        dest = self._path(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        shutil.copyfile(path, tmp)
        os.replace(tmp, dest)

    def get_bytes(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as e:
            raise KeyError(key) from e

    def download_to(self, key: str, path: Path) -> None:
        src = self._path(key)
        if not src.is_file():
            raise KeyError(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, path)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list_prefix(self, prefix: str) -> Iterator[str]:
        base = self._path(prefix)
        if not base.exists():
            return
        for p in sorted(base.rglob("*")):
            # .tmp files are half-written artifacts from an interrupted
            # put_bytes; they are not real keys.
            if p.is_file() and not p.name.endswith(".tmp"):
                yield p.relative_to(self._root).as_posix()

    def delete_prefix(self, prefix: str) -> None:
        target = self._path(prefix)
        if target.is_dir():
            shutil.rmtree(target)
        elif target.is_file():
            target.unlink()

    def presigned_url(self, key: str, ttl_seconds: int) -> str | None:
        return None  # no such thing on a local disk — caller serves bytes


# ── DigitalOcean Spaces ──────────────────────────────────────────────────


class SpacesStorage:
    """S3-compatible backend for DigitalOcean Spaces.

    ``prefix`` isolates environments inside a single bucket (``dev/``,
    ``prod/``). It is prepended to every key and stripped from every key
    returned by :meth:`list_prefix`, so callers work in prefix-relative
    terms throughout.

    boto3 is imported lazily so the module stays importable — and the
    test suite stays hermetic — without the dependency installed.
    """

    def __init__(
        self,
        *,
        bucket: str,
        region: str,
        endpoint_url: str,
        access_key: str,
        secret_key: str,
        prefix: str = "",
    ) -> None:
        import boto3  # lazy: keeps `import svr_api.storage` dependency-free

        self._bucket = bucket
        self._prefix = prefix
        self._client = boto3.client(
            "s3",
            region_name=region,
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
        )

    def _key(self, key: str) -> str:
        return f"{self._prefix}{key}"

    def put_bytes(self, key: str, data: bytes, content_type: str) -> None:
        self._client.put_object(
            Bucket=self._bucket,
            Key=self._key(key),
            Body=data,
            ContentType=content_type,
        )

    def put_file(self, key: str, path: Path, content_type: str | None = None) -> None:
        self._client.upload_file(
            str(path),
            self._bucket,
            self._key(key),
            ExtraArgs={"ContentType": content_type or _guess_type(path.name)},
        )

    def get_bytes(self, key: str) -> bytes:
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=self._key(key))
        except self._client.exceptions.NoSuchKey as e:
            raise KeyError(key) from e
        return resp["Body"].read()

    def download_to(self, key: str, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._client.download_file(self._bucket, self._key(key), str(path))
        except Exception as e:  # botocore raises ClientError(404) here, not NoSuchKey
            raise KeyError(key) from e

    def exists(self, key: str) -> bool:
        try:
            self._client.head_object(Bucket=self._bucket, Key=self._key(key))
        except Exception:
            return False
        return True

    def list_prefix(self, prefix: str) -> Iterator[str]:
        paginator = self._client.get_paginator("list_objects_v2")
        full = self._key(prefix)
        for page in paginator.paginate(Bucket=self._bucket, Prefix=full):
            for obj in page.get("Contents", []):
                yield obj["Key"][len(self._prefix) :]

    def delete_prefix(self, prefix: str) -> None:
        # S3 DeleteObjects caps at 1000 keys per call.
        batch: list[dict[str, str]] = []
        for key in self.list_prefix(prefix):
            batch.append({"Key": self._key(key)})
            if len(batch) == 1000:
                self._client.delete_objects(
                    Bucket=self._bucket, Delete={"Objects": batch}
                )
                batch = []
        if batch:
            self._client.delete_objects(Bucket=self._bucket, Delete={"Objects": batch})

    def presigned_url(self, key: str, ttl_seconds: int) -> str | None:
        return self._client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self._bucket, "Key": self._key(key)},
            ExpiresIn=ttl_seconds,
        )


# ── Factory ──────────────────────────────────────────────────────────────


def build_storage(settings: Settings, *, prefix: str | None = None) -> Storage:
    """Construct the backend named by ``settings.storage``.

    ``prefix`` overrides ``settings.storage_prefix``. Pass ``""`` for
    content that is deliberately shared across environments rather than
    isolated by it — model weights being the case that exists: one
    ~1 GB checkpoint serves dev and prod, and duplicating it per
    environment would double storage cost for no benefit.

    Credentials are required up-front for Spaces rather than discovered
    on the first failed PUT — a misconfigured deploy should refuse to
    boot, not accept jobs it cannot persist.
    """
    if settings.storage == "spaces":
        if not settings.spaces_key or not settings.spaces_secret:
            raise StorageError(
                "SVR_STORAGE=spaces requires SVR_SPACES_KEY and SVR_SPACES_SECRET."
            )
        return SpacesStorage(
            bucket=settings.spaces_bucket,
            region=settings.spaces_region,
            endpoint_url=settings.spaces_endpoint,
            access_key=settings.spaces_key,
            secret_key=settings.spaces_secret,
            prefix=settings.storage_prefix if prefix is None else prefix,
        )
    return LocalStorage(settings.data_dir)
