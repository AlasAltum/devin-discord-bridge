import pytest

from bridge.mcp import McpInputError, parse_form, parse_text


@pytest.mark.parametrize(
    "rest, argv",
    [
        ("list", ["mcp", "list"]),
        ("get fetch", ["mcp", "get", "fetch"]),
        ("add-http docs https://example.com/mcp", ["mcp", "add", "-s", "user", "--transport", "http", "docs", "https://example.com/mcp"]),
        ("add-stdio fetch -- uvx mcp-server-fetch", ["mcp", "add", "-s", "user", "fetch", "--", "uvx", "mcp-server-fetch"]),
        (
            "add-stdio f -- pnpm dlx @scope/pkg '/data/my dir'",
            ["mcp", "add", "-s", "user", "f", "--", "pnpm", "dlx", "@scope/pkg", "/data/my dir"],
        ),
        ("add-stdio f -- cmd -e K=V", ["mcp", "add", "-s", "user", "f", "--", "cmd", "-e", "K=V"]),
        ("remove x", ["mcp", "remove", "-s", "user", "x"]),
        ("enable x", ["mcp", "enable", "-s", "user", "x"]),
        ("DISABLE x", ["mcp", "disable", "-s", "user", "x"]),
    ],
)
def test_parse_text_argv(rest, argv):
    assert parse_text(rest) == argv


@pytest.mark.parametrize("name", ["-x", "a b", "a" * 41, "../x", "_x"])
def test_parse_text_bad_names(name):
    for rest in (f"get {name}", f"remove {name}"):
        with pytest.raises(McpInputError):
            parse_text(rest)
    with pytest.raises(McpInputError):
        parse_text(f"add-http '{name}' https://x.example/m")


def test_parse_text_name_of_40_chars_ok():
    assert parse_text("get " + "a" * 40)[-1] == "a" * 40


@pytest.mark.parametrize("url", ["ftp://x", "http://example.com/mcp", "javascript:x", "https://x y", "x.example/mcp", "https://" + "a" * 2000])
def test_parse_text_bad_urls(url):
    with pytest.raises(McpInputError):
        parse_text(f"add-http docs '{url}'")


@pytest.mark.parametrize(
    "rest",
    [
        "",
        "   ",
        "bogus",
        "list extra",
        "get",
        "add-http docs",
        "add-stdio x uvx fetch",  # missing --
        "add-stdio x --",  # no command
        "add-stdio x -e K=V -- cmd",
        "add-stdio x --env K=V -- cmd",
        "add-stdio x -H 'A: b' -- cmd",
        "add-stdio x --header 'A: b' -- cmd",
        "add-stdio x -- --flag",  # flag-looking command
        "add-stdio x -- " + " ".join(["a"] * 52),
        "add-stdio x -- cmd " + "a" * 501,
        "add-stdio x -- cmd 'unbalanced",
    ],
)
def test_parse_text_rejected(rest):
    with pytest.raises(McpInputError):
        parse_text(rest)


def test_usage_mentions_mcp_add_form():
    with pytest.raises(McpInputError, match="/mcp-add"):
        parse_text("")


def test_form_stdio_with_env_and_headers():
    form = parse_form(
        " srv ",
        "npx -y @scope/pkg",
        "API_KEY=abc=def\n\n  TOKEN=-dash  \n",
        "Authorization: Bearer -x:y\nX-Other: v",
    )
    assert form.argv == [
        "mcp", "add", "-s", "user", "srv",
        "--env=API_KEY=abc=def", "--env=TOKEN=-dash",
        "--header=Authorization: Bearer -x:y", "--header=X-Other: v",
        "--", "npx", "-y", "@scope/pkg",
    ]
    assert form.env_keys == ["API_KEY", "TOKEN"]
    assert form.header_names == ["Authorization", "X-Other"]
    assert set(form.secrets) == {"abc=def", "-dash", "Bearer -x:y", "v"}


def test_form_url_target_and_secrets_from_url():
    form = parse_form("docs", "https://user:pw@example.com/mcp?key=SECRETQ", "", "")
    assert form.argv == ["mcp", "add", "-s", "user", "docs", "https://user:pw@example.com/mcp?key=SECRETQ"]
    assert set(form.secrets) == {"key=SECRETQ", "user", "pw"}
    assert form.env_keys == [] and form.header_names == []


def test_form_url_without_secrets_has_no_empty_secret():
    assert parse_form("docs", "HTTPS://example.com/mcp", "", "").secrets == []


@pytest.mark.parametrize(
    "name, target, env, headers, field",
    [
        ("-bad", "https://x.example/m", "", "", "name"),
        ("ok", "https://x y", "", "", "target"),
        ("ok", "--flag x", "", "", "target"),
        ("ok", "cmd 'open", "", "", "target"),
        ("ok", "", "", "", "target"),
        ("ok", "cmd", "NOEQUALS", "", "env line 1"),
        ("ok", "cmd", "A=1\n1BAD=2", "", "env line 2"),
        ("ok", "cmd", "A=", "", "env line 1"),
        ("ok", "cmd", "A=" + "v" * 2001, "", "env line 1"),
        ("ok", "cmd", "", "nocolon", "headers line 1"),
        ("ok", "cmd", "", "Bad Name: v", "headers line 1"),
        ("ok", "cmd", "", "A:", "headers line 1"),
        ("ok", "cmd", "", "A: v\x07w", "headers line 1"),
        ("ok", "cmd", "\n".join(f"K{i}=v" for i in range(21)), "", "env"),
        ("ok", "cmd", "", "\n".join(f"H{i}: v" for i in range(21)), "headers"),
    ],
)
def test_form_rejected_with_field_in_message(name, target, env, headers, field):
    with pytest.raises(McpInputError) as e:
        parse_form(name, target, env, headers)
    assert field in str(e.value)


def test_form_error_message_never_repeats_content():
    for env, headers in (("K SECRETVALUE", ""), ("", "Bad Name: SECRETVALUE"), ("1K=SECRETVALUE", "")):
        with pytest.raises(McpInputError) as e:
            parse_form("ok", "cmd", env, headers)
        assert "SECRETVALUE" not in str(e.value)


def test_form_twenty_lines_allowed():
    form = parse_form("ok", "cmd", "\n".join(f"K{i}=v{i}" for i in range(20)), "")
    assert len(form.env_keys) == 20

@pytest.mark.parametrize("url", [
    "https://host.example/mcp?token=abc",
    "https://user:pw@host.example/mcp",
    "https://host.example/mcp#frag",
])
def test_add_http_rejects_urls_with_secrets(url):
    with pytest.raises(McpInputError) as e:
        parse_text(f"add-http docs '{url}'")
    assert "/mcp-add" in str(e.value)
    assert "abc" not in str(e.value) and "pw" not in str(e.value)


@pytest.mark.parametrize("target", ["http://example.com/mcp", "HTTP://example.com/mcp"])
def test_form_rejects_plaintext_http_targets(target):
    with pytest.raises(McpInputError, match="https://"):
        parse_form("docs", target, "", "")
