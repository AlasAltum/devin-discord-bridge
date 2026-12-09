from bridge.slack_adapter import _escape_mrkdwn, _message_text


def test_slack_link_markup_is_unwrapped_to_its_url():
    text = "!git-clone <https://github.com/owner/repo.git> and <!not-a-link>"
    assert _message_text(text) == "!git-clone https://github.com/owner/repo.git and <!not-a-link>"


def test_slack_labelled_link_markup_uses_the_target_url():
    text = "read <https://example.com/docs|the docs> first"
    assert _message_text(text) == "read https://example.com/docs first"


def test_slack_message_text_decodes_entities_inside_link_urls():
    text = "read <https://example.com/?a=1&amp;b=2|query> &amp; compare"
    assert _message_text(text) == "read https://example.com/?a=1&b=2 & compare"


def test_slack_output_escapes_mentions_links_and_ampersands():
    raw = "<!channel> <@U123> <https://evil.example|click> & <b>"
    assert _escape_mrkdwn(raw) == (
        "&lt;!channel&gt; &lt;@U123&gt; &lt;https://evil.example|click&gt; &amp; &lt;b&gt;"
    )


def test_slack_output_preserves_bridge_channel_references():
    assert _escape_mrkdwn("Enabled channels: <#C123ABC>") == "Enabled channels: <#C123ABC>"
