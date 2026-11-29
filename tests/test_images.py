import asyncio
import re
import zlib
import struct
import pytest
from bridge.images import MAX_IMAGE_BYTES, MAX_IMAGES, IncomingFile, prompt_with_images, save_images, sniff_image
from tests.test_handler import Replies


def png(color=(220, 30, 30), size=4):
    raw = b"".join(b"\x00" + bytes(color) * size for _ in range(size))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def incoming(data, name="shot.png", ctype="image/png", size=None):
    async def read():
        return data
    return IncomingFile(name, ctype, len(data) if size is None else size, read)


def failing(name="x.png"):
    async def read():
        raise ConnectionError("secret-url-token")
    return IncomingFile(name, "image/png", 10, read)


def test_sniff_known_formats():
    assert sniff_image(png()) == "png"
    assert sniff_image(b"\xff\xd8\xff\xe0rest") == "jpg"
    assert sniff_image(b"GIF89a....") == "gif"
    assert sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp"
    assert sniff_image(b"<svg></svg>") is None and sniff_image(b"") is None


def test_save_valid_image_uses_generated_name(tmp_path):
    paths, notes = asyncio.run(save_images([incoming(png(), name="../../etc/passwd.png")], tmp_path / "in"))
    assert notes == []
    assert [p.name for p in paths] == ["image-1.png"]
    assert paths[0].parent == tmp_path / "in" and paths[0].read_bytes() == png()


def test_content_is_checked_not_the_claimed_type(tmp_path):
    paths, notes = asyncio.run(save_images([incoming(b"<html>not an image</html>", name="a.png")], tmp_path / "in"))
    assert paths == [] and "not a PNG, JPEG, GIF or WebP image" in notes[0]
    assert not (tmp_path / "in").exists()


def test_non_image_content_type_skipped(tmp_path):
    paths, notes = asyncio.run(save_images([incoming(b"%PDF", name="doc.pdf", ctype="application/pdf")], tmp_path / "in"))
    assert paths == [] and "not an image" in notes[0]


def test_oversize_declared_size_skipped_without_download(tmp_path):
    called = []
    async def read():
        called.append(1)
        return png()
    big = IncomingFile("big.png", "image/png", MAX_IMAGE_BYTES + 1, read)
    paths, notes = asyncio.run(save_images([big], tmp_path / "in"))
    assert paths == [] and called == [] and "larger than" in notes[0]


def test_oversize_real_data_rejected(tmp_path):
    data = png() + b"0" * MAX_IMAGE_BYTES
    paths, notes = asyncio.run(save_images([incoming(data, size=10)], tmp_path / "in"))
    assert paths == [] and notes


def test_at_most_max_images(tmp_path):
    files = [incoming(png(), name=f"{i}.png") for i in range(MAX_IMAGES + 2)]
    paths, notes = asyncio.run(save_images(files, tmp_path / "in"))
    assert len(paths) == MAX_IMAGES and len(notes) == 2


def test_download_error_reports_type_only(tmp_path):
    paths, notes = asyncio.run(save_images([failing()], tmp_path / "in"))
    assert paths == [] and notes == ["x.png: download failed"]
    assert "secret-url-token" not in " ".join(notes)


def test_display_name_is_sanitized(tmp_path):
    _, notes = asyncio.run(save_images([incoming(b"nope", name="@everyone`**x**\n.png")], tmp_path / "in"))
    assert "@" not in notes[0] and "`" not in notes[0] and "*" not in notes[0] and "\n" not in notes[0]


def test_prompt_lists_paths(tmp_path):
    text = prompt_with_images("fix this", [tmp_path / "image-1.png"])
    assert text.startswith("fix this") and str(tmp_path / "image-1.png") in text
    assert "Look at the attached" in prompt_with_images("", [tmp_path / "a.png"])


# --- handler integration (fake devin logs its argv) ---

def run_handler(handler, text, attachments, user=1):
    replies = Replies()
    asyncio.run(handler.handle(user, None, 100, False, "alice", text, replies, attachments))
    return replies


def prompt_argv(argv_log):
    argv = argv_log()
    return argv[argv.index("-p") + 1]


def test_image_path_reaches_devin_and_is_deleted_after(settings, make_handler, argv_log):
    r = run_handler(make_handler(), "what color is this?", [incoming(png())])
    prompt = prompt_argv(argv_log)
    paths = re.findall(r"- (/\S+image-1\.png)", prompt)
    assert len(paths) == 1 and paths[0].startswith(str(settings.inbox))
    assert "what color is this?" in prompt
    assert not settings.inbox.exists() or list(settings.inbox.iterdir()) == []
    assert r.items


def test_image_only_message_runs_devin(make_handler, argv_log):
    run_handler(make_handler(), "", [incoming(png())])
    assert "Look at the attached image" in prompt_argv(argv_log)


def test_unauthorized_user_attachment_ignored(settings, make_handler, argv_log):
    r = run_handler(make_handler(), "hi", [incoming(png())], user=2)
    assert r.items == [] and argv_log() is None and not settings.inbox.exists()


def test_invalid_attachment_only_gets_note_and_no_run(make_handler, argv_log):
    r = run_handler(make_handler(), "", [incoming(b"nope", name="a.png")])
    assert argv_log() is None
    assert len(r.items) == 1 and r.texts[0].startswith("Skipped attachments:")


def test_invalid_attachment_with_text_still_runs(make_handler, argv_log):
    r = run_handler(make_handler(), "do the thing", [incoming(b"nope", name="a.png")])
    assert r.texts[0].startswith("Skipped attachments:")
    prompt = prompt_argv(argv_log)
    assert "do the thing" in prompt and "attached" not in prompt


def test_commands_ignore_attachments(settings, make_handler, argv_log):
    r = run_handler(make_handler(), "!help", [incoming(png())])
    assert "!model" in r.joined
    assert not settings.inbox.exists()


def test_files_deleted_even_when_devin_fails(settings, make_handler, monkeypatch):
    monkeypatch.setenv("FAKE_DEVIN_EXIT", "3")
    r = run_handler(make_handler(), "x", [incoming(png())])
    assert "exited with code 3" in r.joined
    assert not settings.inbox.exists() or list(settings.inbox.iterdir()) == []
