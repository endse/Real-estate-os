"""Turns an uploaded picture into our own WebP files. The uploaded bytes are never kept."""

import asyncio
import io
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from PIL import Image, ImageOps

from app.domain.common import DomainError

MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
FULL_SIDE = 1600
THUMB_SIDE = 480
_FORMATS = ("JPEG", "PNG", "WEBP")

# Decoding takes much memory, so only a few run at once. The rest wait for a thread.
_DECODERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="image")


@dataclass(frozen=True)
class Rendered:
    full: bytes
    thumb: bytes
    width: int
    height: int
    """Of the full file."""


def too_large() -> DomainError:
    return DomainError("too_large", "The image is larger than 8 MB.")


def _invalid(message: str = "That file is not a usable JPEG, PNG or WebP image.") -> DomainError:
    return DomainError("invalid_image", message)


def _rgb_on_white(image: Image.Image) -> Image.Image:
    if image.mode.startswith("I"):
        # 16-bit grey: converting directly would clip nearly every pixel to white.
        image = image.convert("I").point(lambda value: value * (1 / 256)).convert("L")
    if image.has_transparency_data:
        layer = image.convert("RGBA")
        flat = Image.new("RGB", layer.size, "white")
        flat.paste(layer, mask=layer.getchannel("A"))
        return flat
    return image.convert("RGB")


def _webp(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "WEBP", quality=82)
    return buffer.getvalue()


def render(data: bytes) -> Rendered:
    """Upright, on white, without any metadata. Only the first frame of an animation."""
    if len(data) > MAX_BYTES:
        raise too_large()
    try:
        with Image.open(io.BytesIO(data), formats=_FORMATS) as source:
            # From the header, before any pixel is decoded.
            if source.width * source.height > MAX_PIXELS:
                raise _invalid("The image has more than 40 megapixels.")
            source.load()
            flat = _rgb_on_white(ImageOps.exif_transpose(source))
        # EXIF, colour profiles and comments travel in info.
        flat.info.clear()
        flat.thumbnail((FULL_SIDE, FULL_SIDE), Image.Resampling.LANCZOS)
        full = _webp(flat)
        width, height = flat.size
        flat.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.Resampling.LANCZOS)
        return Rendered(full, _webp(flat), width, height)
    except DomainError:
        raise
    except Exception:
        # Decompression bombs, truncated files and whatever else a decoder throws.
        raise _invalid() from None


async def render_off_loop(data: bytes) -> Rendered:
    return await asyncio.get_running_loop().run_in_executor(_DECODERS, render, data)
