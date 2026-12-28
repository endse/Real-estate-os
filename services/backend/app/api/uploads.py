"""One uploaded file, refused as soon as the body is too large."""

from collections.abc import AsyncIterator

from fastapi import Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.domain.common import DomainError

# Room for the multipart headers, boundaries and small fields around the largest file.
_OVERHEAD = 16 * 1024


async def read_upload(
    request: Request,
    *,
    max_bytes: int,
    too_large: DomainError,
    missing: DomainError,
    max_fields: int = 0,
) -> tuple[bytes, dict[str, str]]:
    """The "file" part of a multipart body, and the text fields sent with it."""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise missing
    limit = max_bytes + _OVERHEAD
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise too_large

    async def capped() -> AsyncIterator[bytes]:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > limit:
                raise too_large
            yield chunk

    parser = MultiPartParser(request.headers, capped(), max_files=1, max_fields=max_fields)
    try:
        form = await parser.parse()
    except (MultiPartException, ValueError):
        raise missing from None
    try:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise missing
        data = await upload.read(max_bytes + 1)
        fields = {key: value for key, value in form.multi_items() if isinstance(value, str)}
    finally:
        await form.close()
    if len(data) > max_bytes:
        raise too_large
    return data, fields
