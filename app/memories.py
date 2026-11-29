from __future__ import annotations

import os
import re
import uuid
from pathlib import Path
from typing import Any

from starlette.responses import JSONResponse

from .config import ROOT
from . import store

MAX_MEMORY_FILE_BYTES = 50 * 1024 * 1024
MAX_MEMORY_REQUEST_BYTES = MAX_MEMORY_FILE_BYTES + 1024 * 1024
MAX_USER_MEMORY_COUNT = 250
MAX_USER_MEMORY_BYTES = 500 * 1024 * 1024
CHUNK_BYTES = 64 * 1024

_configured_dir = Path(os.getenv("GACHA_MEMORIES_DIR", str(ROOT / "data" / "memories"))).expanduser()
if not _configured_dir.is_absolute():
    _configured_dir = ROOT / _configured_dir
MEMORIES_DIR = _configured_dir.resolve()
_STATIC_DIR = (ROOT / "app" / "static").resolve()
if MEMORIES_DIR == _STATIC_DIR or _STATIC_DIR in MEMORIES_DIR.parents:
    raise RuntimeError("GACHA_MEMORIES_DIR must not be inside the public static directory")

_FILE_RE = re.compile(r"^[0-9a-f]{32}\.(?:jpg|png|gif|webp|mp4|webm)$")


class MemoryUploadError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class _UploadBodyTooLarge(Exception):
    pass


class MemoryUploadLimitMiddleware:
    """Bound multipart request bytes before Starlette spools an uploaded file."""

    def __init__(self, app, max_bytes: int = MAX_MEMORY_REQUEST_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send):
        if (scope.get("type") != "http" or scope.get("method") != "POST"
                or scope.get("path") != "/api/memories"):
            await self.app(scope, receive, send)
            return

        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    await JSONResponse(
                        {"detail": "Tệp tải lên vượt giới hạn 50 MB."}, status_code=413
                    )(scope, receive, send)
                    return
            except ValueError:
                pass

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _UploadBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _UploadBodyTooLarge:
            await JSONResponse(
                {"detail": "Tệp tải lên vượt giới hạn 50 MB."}, status_code=413
            )(scope, receive, send)


def detect_media(header: bytes) -> tuple[str, str, str] | None:
    """Return (MIME, extension, kind) from file signatures, never client claims."""
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg", "image"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png", "image"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif", "image"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp", ".webp", "image"
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return "video/mp4", ".mp4", "video"
    if header.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm", ".webm", "video"
    return None


async def validate_upload(upload: Any) -> tuple[str, str, str, int]:
    """Validate multipart bytes and rewind the parser's temporary spool for SQLite."""
    header = await upload.read(32)
    media = detect_media(header)
    if media is None:
        raise MemoryUploadError(
            "Định dạng chưa hỗ trợ. Hãy chọn JPEG, PNG, GIF, WebP, MP4 hoặc WebM.", 415
        )
    mime, extension, kind = media
    minimum_size = {"image/png": 24, "image/gif": 13, "image/webp": 20,
                    "video/mp4": 12, "video/webm": 4}.get(mime, 4)

    size = 0
    chunk = header
    while chunk:
        size += len(chunk)
        if size > MAX_MEMORY_FILE_BYTES:
            raise MemoryUploadError("Mỗi tệp tối đa 50 MB.", 413)
        chunk = await upload.read(CHUNK_BYTES)
    if size < minimum_size:
        raise MemoryUploadError("Tệp media không đầy đủ hoặc bị lỗi.", 415)
    await upload.seek(0)
    return f"{uuid.uuid4().hex}{extension}", mime, kind, size


def media_path(stored_name: str) -> Path | None:
    if not isinstance(stored_name, str) or not _FILE_RE.fullmatch(stored_name):
        return None
    path = (MEMORIES_DIR / stored_name).resolve()
    if MEMORIES_DIR not in path.parents:
        return None
    return path


def parse_byte_range(header: str | None, size: int) -> tuple[int, int, int]:
    """Return (offset, length, status); malformed or multi-range headers are ignored."""
    if not header or not header.startswith("bytes=") or "," in header:
        return 0, size, 200
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if match is None or not (match.group(1) or match.group(2)):
        return 0, size, 200
    first, last = match.groups()
    if not first:
        suffix = int(last)
        if suffix <= 0 or size <= 0:
            raise ValueError("unsatisfiable byte range")
        start = max(0, size - suffix)
        end = size - 1
    else:
        start = int(first)
        end = int(last) if last else size - 1
        if start >= size or end < start:
            raise ValueError("unsatisfiable byte range")
        end = min(end, size - 1)
    return start, end - start + 1, 206


def stream_blob(connection: Any, blob: Any, offset: int, length: int):
    try:
        blob.seek(offset)
        remaining = length
        while remaining:
            chunk = blob.read(min(CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        blob.close()
        connection.close()


def delete_owned_memory(player: str, memory_id: int) -> bool:
    row = store.get_memory(player, memory_id)
    if row is None:
        return False

    path = media_path(row.get("storage_name", ""))
    tombstone = None
    if path is not None:
        tombstone = path.with_name(f".{path.name}.{uuid.uuid4().hex}.deleting")
        try:
            path.replace(tombstone)
        except FileNotFoundError:
            tombstone = None

    try:
        deleted = store.delete_memory(player, memory_id)
    except Exception:
        if tombstone is not None and tombstone.exists():
            tombstone.replace(path)
        raise

    if not deleted:
        if tombstone is not None and tombstone.exists():
            tombstone.replace(path)
        return False

    if tombstone is not None:
        tombstone.unlink(missing_ok=True)
    return True
