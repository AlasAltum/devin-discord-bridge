import pytest

from bridge.text import chunk_text, command_rest, parse_command, scrub, strip_ansi


@pytest.mark.parametrize("name", ["help", "model", "models", "new", "status", "doctor", "version", "cancel", "shell", "mcp"])
def test_known_commands(name):
    assert parse_command(f"!{name}") == (name, [])


def test_case_insensitive_and_args():
    assert parse_command("  !MoDeL   swe-2-1-high  extra ") == ("model", ["swe-2-1-high", "extra"])


@pytest.mark.parametrize("text", ["!foo bar", "!", "hello !help", "model", "", "   ", "!helpme"])
def test_not_commands(text):
    assert parse_command(text) is None


def test_chunk_empty():
    assert chunk_text("") == []
    assert chunk_text("\n\n  \n") == []


def test_chunk_exact_limit_is_one_chunk():
    assert chunk_text("a" * 2000) == ["a" * 2000]


def test_chunk_one_over_limit_splits():
    chunks = chunk_text("a" * 2001)
    assert [len(c) for c in chunks] == [2000, 1]


def test_chunk_prefers_newlines():
    text = "\n".join(["b" * 900] * 5)
    chunks = chunk_text(text, 2000)
    assert all(len(c) <= 2000 for c in chunks)
    assert len(chunks) == 3
    assert all(c.startswith("b") for c in chunks)
    assert "".join(chunks) == text


def test_chunk_long_line_among_short_lines():
    text = "short\n" + "x" * 5000 + "\ntail\n"
    chunks = chunk_text(text)
    assert all(0 < len(c) <= 2000 for c in chunks)
    assert "".join(chunks) == text


def test_chunk_small_limit_never_exceeds():
    text = "ab cd\nefghij\n\nk"
    chunks = chunk_text(text, 4)
    assert all(0 < len(c) <= 4 for c in chunks)
    assert "".join(chunks).replace("\n", "") == text.replace("\n", "")


def test_strip_ansi():
    assert strip_ansi("\x1b[1;32mgreen\x1b[0m plain \x1b]0;title\x07end") == "green plain end"


def test_shell_is_a_command():
    assert parse_command("!shell ls -l")[0] == "shell"


@pytest.mark.parametrize("text, rest", [
    ("!shell echo hi", "echo hi"),
    ("  !SHELL   printf '%s' \"a  b\" | wc -c  ", "printf '%s' \"a  b\" | wc -c"),
    ("!shell a\nb", "a\nb"),
    ("!shell", ""),
    ("!shell   ", ""),
])
def test_command_rest_keeps_spacing(text, rest):
    assert command_rest(text) == rest


def test_mcp_rest_keeps_quotes():
    assert parse_command("!mcp add-stdio x -- cmd 'a b'") == ("mcp", ["add-stdio", "x", "--", "cmd", "'a", "b'"])
    assert command_rest("!mcp add-stdio x -- cmd 'a b'") == "add-stdio x -- cmd 'a b'"


def test_scrub_longest_first_and_repeated():
    assert scrub("abcdef abc abcdef", ["abc", "abcdef"]) == "*** *** ***"


def test_scrub_ignores_empty_secret():
    assert scrub("keep this", ["", ""]) == "keep this"
