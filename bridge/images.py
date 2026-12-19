"""Platform-independent handling of image attachments sent to the bot.

Files are validated by their content (magic bytes), never by the name or content type
the sender claims, and saved under generated names, so a sender cannot choose a path.
"""
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

log = logging.getLogger("bridge.images")

MAX_IMAGES = 5
MAX_IMAGE_BYTES = 10 * 1024 * 1024
UNSAFE = re.compile(r"[^A-Za-z0-9._ -]")


@dataclass
class IncomingFile:
    name: str
    content_type: str | None
    size: int
    read: Callable[[], Awaitable[bytes]]


def sniff_image(data: bytes) -> str | None:
    """File extension for PNG, JPEG, GIF and WebP content, else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _label(name: str) -> str:
    return UNSAFE.sub("_", name)[:40] or "file"


async def save_images(files: list[IncomingFile], dest: Path) -> tuple[list[Path], list[str]]:
    """Download and save the valid images. Returns (paths, notes about skipped files)."""
    paths: list[Path] = []
    notes: list[str] = []
    for f in files:
        label = _label(f.name)
        if len(paths) >= MAX_IMAGES:
            notes.append(f"{label}: only the first {MAX_IMAGES} images are used")
            continue
        if f.content_type and not f.content_type.lower().startswith("image/"):
            notes.append(f"{label}: not an image")
            continue
        if f.size > MAX_IMAGE_BYTES:
            notes.append(f"{label}: larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MiB")
            continue
        try:
            data = await f.read()
        except Exception as e:  # network or Discord error: report the type only
            log.warning("attachment download failed: %s", type(e).__name__)
            notes.append(f"{label}: download failed")
            continue
        ext = sniff_image(data) if len(data) <= MAX_IMAGE_BYTES else None
        if ext is None:
            notes.append(f"{label}: not a PNG, JPEG, GIF or WebP image")
            continue
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / f"image-{len(paths) + 1}.{ext}"
        path.write_bytes(data)
        paths.append(path)
    return paths, notes


def prompt_with_images(prompt: str, paths: list[Path]) -> str:
    lines = "\n".join(f"- {p}" for p in paths)
    base = prompt or "Look at the attached image(s) and respond."
    return f"{base}\n\nThe user attached {len(paths)} image(s), saved at these absolute paths (open them with your file tools):\n{lines}"
