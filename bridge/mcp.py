"""Discord-free MCP input parsing: builds `devin mcp ...` argv lists from user text.

Secrets (env values, header values) are only accepted by `parse_form`. Error messages
name the field and line number, never the content of a line.
"""
import re
import shlex
from dataclasses import dataclass
from urllib.parse import urlsplit

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
URL = re.compile(r"^https://\S+$", re.I)
ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HEADER_NAME = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_URL = 2000
MAX_ARGS = 50
MAX_ARG_LEN = 500
MAX_VALUE = 2000
MAX_LINES = 20

USAGE = """Usage:
`!mcp list`
`!mcp get <name>`
`!mcp add-http <name> <url>`
`!mcp add-stdio <name> -- <command> [args...]`
`!mcp remove|enable|disable <name>`
Servers that need secrets (API keys, tokens) must be added with the `/mcp-add` form, never with `!mcp`."""


class McpInputError(Exception):
    pass


@dataclass
class FormAdd:
    argv: list[str]
    secrets: list[str]
    env_keys: list[str]
    header_names: list[str]


def _name(name: str, field: str = "name") -> str:
    if not NAME.match(name):
        raise McpInputError(f"{field}: use 1-40 letters, digits, `_` or `-`, starting with a letter or digit.")
    return name


def _url(url: str, field: str = "url") -> str:
    if len(url) > MAX_URL or not URL.match(url) or CONTROL.search(url):
        raise McpInputError(f"{field}: must be an https:// URL without spaces (max {MAX_URL} characters). Plaintext http:// MCP servers are not accepted.")
    return url


def _plain_url(url: str) -> str:
    """URL for `!mcp add-http`: no query, fragment or credentials (those are secrets; use /mcp-add)."""
    _url(url)
    try:
        parts = urlsplit(url)
    except ValueError:
        raise McpInputError("url: invalid URL.")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise McpInputError("url: must not contain a query string, fragment or credentials. Servers that need a token must be added with the `/mcp-add` form.")
    return url
def _command(tokens: list[str], field: str) -> list[str]:
    if not tokens:
        raise McpInputError(f"{field}: the command is missing.")
    if tokens[0].startswith("-"):
        raise McpInputError(f"{field}: the command must not start with `-`.")
    if len(tokens) - 1 > MAX_ARGS or any(len(t) > MAX_ARG_LEN or "\0" in t for t in tokens):
        raise McpInputError(f"{field}: at most {MAX_ARGS} arguments of {MAX_ARG_LEN} characters, no NUL.")
    return tokens


def _split(text: str, field: str) -> list[str]:
    try:
        return shlex.split(text)
    except ValueError:
        raise McpInputError(f"{field}: unbalanced quote.")


def parse_text(rest: str) -> list[str]:
    """Turn the text after `!mcp` into the `devin` argv. Raises McpInputError with the usage text."""
    tokens = _split(rest, "command")
    if not tokens:
        raise McpInputError(USAGE)
    sub, args = tokens[0].lower(), tokens[1:]
    if sub == "list" and not args:
        return ["mcp", "list"]
    if sub == "get" and len(args) == 1:
        return ["mcp", "get", _name(args[0])]
    if sub == "add-http" and len(args) == 2:
        return ["mcp", "add", "-s", "user", "--transport", "http", _name(args[0]), _plain_url(args[1])]
    if sub == "add-stdio" and len(args) >= 3 and args[1] == "--":
        return ["mcp", "add", "-s", "user", _name(args[0]), "--", *_command(args[2:], "command")]
    if sub in ("remove", "enable", "disable") and len(args) == 1:
        return ["mcp", sub, "-s", "user", _name(args[0])]
    raise McpInputError(USAGE)


def _lines(text: str, field: str) -> list[tuple[int, str]]:
    found = [(n, line.strip()) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
    if len(found) > MAX_LINES:
        raise McpInputError(f"{field}: at most {MAX_LINES} lines.")
    return found


def parse_form(name: str, target: str, env_text: str, headers_text: str) -> FormAdd:
    name = _name(name.strip())
    target = target.strip()
    secrets: list[str] = []
    if target.lower().startswith("http://"):
        raise McpInputError("target: must be an https:// URL. Plaintext http:// MCP servers are not accepted.")
    if target.lower().startswith("https://"):
        tail = [_url(target, "target")]
        try:
            parts = urlsplit(target)
            secrets += [parts.query, parts.username or "", parts.password or ""]
        except ValueError:
            raise McpInputError("target: invalid URL.")
    else:
        tail = ["--", *_command(_split(target, "target"), "target")]
    flags: list[str] = []
    env_keys: list[str] = []
    for n, line in _lines(env_text, "env"):
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not ENV_KEY.match(key) or not 1 <= len(value) <= MAX_VALUE:
            raise McpInputError(f"env line {n}: use KEY=VALUE (key of letters, digits, `_`; value of 1-{MAX_VALUE} characters).")
        flags.append(f"--env={key}={value}")
        env_keys.append(key)
        secrets.append(value)
    header_names: list[str] = []
    for n, line in _lines(headers_text, "headers"):
        hname, sep, value = line.partition(":")
        hname, value = hname.strip(), value.strip()
        if not sep or not HEADER_NAME.match(hname) or not 1 <= len(value) <= MAX_VALUE or CONTROL.search(value):
            raise McpInputError(f"headers line {n}: use `Name: value` (value of 1-{MAX_VALUE} characters, no control characters).")
        flags.append(f"--header={hname}: {value}")
        header_names.append(hname)
        secrets.append(value)
    return FormAdd(
        argv=["mcp", "add", "-s", "user", name, *flags, *tail],
        secrets=[s for s in secrets if s],
        env_keys=env_keys,
        header_names=header_names,
    )
