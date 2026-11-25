"""Pure text helpers: command parsing, chunking, ANSI stripping."""

import re

COMMANDS = {"help", "model", "models", "new", "status", "doctor", "version", "cancel"}
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def parse_command(text: str) -> tuple[str, list[str]] | None:
    parts = text.split()
    if not parts or not parts[0].startswith("!"):
        return None
    name = parts[0][1:].lower()
    if name not in COMMANDS:
        return None
    return name, parts[1:]


def chunk_text(text: str, limit: int = 2000) -> list[str]:
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        if len(current) + len(line) > limit:
            chunks.append(current)
            current = ""
        current += line
    if current:
        chunks.append(current)
    return [c for c in chunks if c.strip()]


def strip_ansi(text: str) -> str:
    return _ANSI.sub("", text)
