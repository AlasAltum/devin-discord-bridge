import asyncio
import subprocess
from pathlib import Path
import pytest
from bridge import repos
from tests.test_channels import ask
from tests.test_handler import send


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def test_folder_name_is_safe_and_stable():
    assert repos.folder_name("My Project!", 42) == "my-project-42"
    assert repos.folder_name("../../etc", 5) == "etc-5"
    assert repos.folder_name(None, 9) == "channel-9"
    assert repos.folder_name("x" * 100, 1) == "x" * 30 + "-1"


@pytest.mark.parametrize("url", ["http://github.com/o/r.git", "https://u:p@github.com/o/r", "https://x/y z", "git@github.com:o/r.git",
                                 "https://github.com/o/r;rm -rf", "file:///etc", "", "https://" + "a" * 400])
def test_bad_urls_rejected(url):
    with pytest.raises(repos.RepoError):
        repos.validate_url(url)


def test_good_url_accepted():
    assert repos.validate_url("https://github.com/owner/repo.git") == "https://github.com/owner/repo.git"


def test_init_repo_makes_a_main_branch_and_is_idempotent(tmp_path):
    path = tmp_path / "a" / "b"
    asyncio.run(repos.init_repo(path))
    assert git("symbolic-ref", "--short", "HEAD", cwd=path) == "main"
    (path / "keep.txt").write_text("x")
    asyncio.run(repos.init_repo(path))
    assert (path / "keep.txt").exists()


def test_clone_repo_and_failed_clone_leaves_nothing(tmp_path):
    src = tmp_path / "src"
    asyncio.run(repos.init_repo(src))
    (src / "f.txt").write_text("hello")
    git("add", ".", cwd=src)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "first", cwd=src)
    dest = tmp_path / "dest"
    asyncio.run(repos.clone_repo(str(src), dest))
    assert (dest / "f.txt").read_text() == "hello"
    with pytest.raises(repos.RepoError):
        asyncio.run(repos.clone_repo(str(src), dest))  # already a repository
    bad = tmp_path / "bad"
    with pytest.raises(repos.RepoError):
        asyncio.run(repos.clone_repo(str(tmp_path / "missing"), bad))
    assert not bad.exists()


def test_describe_reports_branch_remote_and_last_commit(tmp_path):
    path = tmp_path / "r"
    asyncio.run(repos.init_repo(path))
    text = asyncio.run(repos.describe(path))
    assert "Branch: `main`" in text and "Remote: none" in text and "no commits yet" in text


# --- handler ---

def test_enable_creates_a_new_empty_repository_for_the_channel(settings, make_handler):
    h = make_handler()
    from tests.test_handler import Replies
    r = Replies()
    asyncio.run(h.handle(1, 7, 100, False, "alice", "!enable", r, mentioned=True, channel_name="Backend API"))
    assert "a new empty repository" in r.joined and "backend-api-100" in r.joined
    path = settings.channels_dir / "backend-api-100"
    assert (path / ".git").is_dir()
    assert make_handler().state.repos == {"100": "backend-api-100"}


def test_each_channel_runs_devin_in_its_own_repository(settings, make_handler, cwd_log):
    h = make_handler()
    for ch in (100, 200):
        ask(h, "!enable", ch)
    ask(h, "task a", 100)
    a = cwd_log()
    ask(h, "task b", 200)
    b = cwd_log()
    assert a != b
    assert Path(a) == (settings.channels_dir / h.state.repos["100"]).resolve()
    assert Path(b) == (settings.channels_dir / h.state.repos["200"]).resolve()
    assert h.state.sessions == {"100": "sess-1", "200": "sess-2"}


def test_direct_messages_use_the_default_repository(settings, make_handler, cwd_log):
    send(make_handler(), "hi", guild=None, channel=55, mentioned=False)
    assert Path(cwd_log()) == settings.workdir.resolve()


def test_a_thread_uses_its_parent_channels_repository(settings, make_handler, cwd_log):
    h = make_handler()
    ask(h, "!enable", 100)
    ask(h, "in thread", 300, parent=100)
    assert Path(cwd_log()) == (settings.channels_dir / h.state.repos["100"]).resolve()
    assert "300" not in h.state.repos and h.state.sessions == {"300": "sess-1"}


def test_shell_runs_in_the_channel_repository(settings, make_handler):
    h = make_handler()
    ask(h, "!enable", 100)
    out = ask(h, "!shell pwd", 100).joined
    assert Path(out) == (settings.channels_dir / h.state.repos["100"]).resolve()


def test_enable_with_url_clones(monkeypatch, settings, make_handler):
    cloned = []
    async def fake_clone(url, path):
        cloned.append((url, path))
        path.mkdir(parents=True)
        (path / ".git").mkdir()
    monkeypatch.setattr(repos, "clone_repo", fake_clone)
    h = make_handler()
    r = ask(h, "!enable https://github.com/o/r.git", 100)
    assert "Cloning" in r.texts[0] and "a clone" in r.texts[1]
    assert cloned[0][0] == "https://github.com/o/r.git"
    assert "100" in h.state.enabled_channels


def test_enable_with_a_bad_url_or_failed_clone_does_not_enable(monkeypatch, make_handler):
    h = make_handler()
    assert "https://" in ask(h, "!enable http://x.test/r", 100).joined
    async def boom(url, path):
        raise repos.RepoError("`git clone` failed: repository not found")
    monkeypatch.setattr(repos, "clone_repo", boom)
    assert "repository not found" in ask(h, "!enable https://github.com/o/missing.git", 100).joined
    assert h.state.enabled_channels == set() and h.state.repos == {}


def test_enable_url_on_a_channel_that_has_a_repository_does_not_clone(monkeypatch, make_handler):
    h = make_handler()
    ask(h, "!enable", 100)
    async def never(url, path):
        raise AssertionError("must not clone")
    monkeypatch.setattr(repos, "clone_repo", never)
    assert "already has a repository" in ask(h, "!enable https://github.com/o/r.git", 100).joined


def test_disable_keeps_the_folder_and_enable_reuses_it(settings, make_handler):
    h = make_handler()
    ask(h, "!enable", 100)
    path = settings.channels_dir / h.state.repos["100"]
    (path / "work.txt").write_text("keep me")
    ask(h, "!disable", 100)
    assert (path / "work.txt").exists() and 100 not in h.state.enabled_channels
    assert "an existing repository" in ask(h, "!enable", 100).joined
    assert (path / "work.txt").read_text() == "keep me"


def test_a_channel_enabled_before_repositories_existed_gets_one_lazily(settings, make_handler, cwd_log):
    settings.state_file.parent.mkdir(parents=True, exist_ok=True)
    settings.state_file.write_text('{"model": "swe-2-1-high", "enabled_channels": [100], "sessions": {}}')
    h = make_handler()
    ask(h, "do it", 100)
    assert (settings.channels_dir / h.state.repos["100"] / ".git").is_dir()
    assert Path(cwd_log()) == (settings.channels_dir / h.state.repos["100"]).resolve()


def test_repo_command_describes_the_repository(make_handler):
    h = make_handler()
    ask(h, "!enable", 100)
    out = ask(h, "!repo", 100).joined
    assert "Branch: `main`" in out and "channel-100" in out


def test_queued_prompt_runs_in_its_channel_repository(settings, make_handler, monkeypatch, cwd_log):
    monkeypatch.setenv("FAKE_DEVIN_SLEEP", "0.5")
    h = make_handler()
    for ch in (100, 200):
        ask(h, "!enable", ch)
    from tests.test_handler import Replies
    async def scenario():
        t = asyncio.create_task(h.handle(1, 7, 100, False, "alice", "slow", Replies(), mentioned=True))
        await asyncio.sleep(0.3)
        await h.handle(1, 7, 200, False, "bob", "!queue in b", Replies(), mentioned=True)
        await t
        await h.wait_idle()
    asyncio.run(scenario())
    assert Path(cwd_log()) == (settings.channels_dir / h.state.repos["200"]).resolve()


# --- !git-clone ---

def _source_repo(tmp_path):
    src = tmp_path / "src"
    asyncio.run(repos.init_repo(src))
    (src / "README.md").write_text("project")
    git("add", ".", cwd=src)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "first", cwd=src)
    return src


def test_git_clone_downloads_into_the_channel_folder_and_enables_it(monkeypatch, tmp_path, settings, make_handler):
    monkeypatch.setattr(repos, "validate_url", lambda u: u)  # allow a local path as the "URL"
    src = _source_repo(tmp_path)
    h = make_handler()
    out = ask(h, f"!git-clone {src}", 100).joined
    assert "Cloning" in out and "Cloned into" in out and "first" in out
    path = settings.channels_dir / h.state.repos["100"]
    assert (path / "README.md").read_text() == "project"
    assert "100" in h.state.enabled_channels


def test_git_clone_replaces_the_empty_repository_from_enable_and_resets_the_session(monkeypatch, tmp_path, settings, make_handler):
    monkeypatch.setattr(repos, "validate_url", lambda u: u)
    src = _source_repo(tmp_path)
    h = make_handler()
    ask(h, "!enable", 100)
    h.state.sessions["100"] = "old-session"
    ask(h, f"!git-clone {src}", 100)
    assert (settings.channels_dir / h.state.repos["100"] / "README.md").exists()
    assert "100" not in h.state.sessions


def test_git_clone_never_overwrites_a_channel_that_has_work(monkeypatch, tmp_path, settings, make_handler):
    monkeypatch.setattr(repos, "validate_url", lambda u: u)
    src = _source_repo(tmp_path)
    h = make_handler()
    ask(h, "!enable", 100)
    path = settings.channels_dir / h.state.repos["100"]
    (path / "mine.txt").write_text("my work")
    out = ask(h, f"!git-clone {src}", 100).joined
    assert "already has a repository with work in it" in out
    assert (path / "mine.txt").read_text() == "my work"
    # a committed repository is protected too
    ask(h, "!enable", 200)
    other = settings.channels_dir / h.state.repos["200"]
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "--allow-empty", "-m", "x", cwd=other)
    assert "work in it" in ask(h, f"!git-clone {src}", 200).joined


def test_git_clone_usage_bad_url_and_direct_messages(make_handler):
    h = make_handler()
    assert "Usage" in ask(h, "!git-clone", 100).joined
    assert "https://" in ask(h, "!git-clone http://x.test/r", 100).joined
    assert h.state.enabled_channels == set()
    dm = send(h, "!git-clone https://github.com/o/r.git", guild=None, channel=55, mentioned=False)
    assert "server channel" in dm.joined


def test_git_clone_failure_enables_nothing(monkeypatch, make_handler):
    async def boom(url, path):
        raise repos.RepoError("`git clone` failed: repository not found")
    monkeypatch.setattr(repos, "clone_repo", boom)
    h = make_handler()
    assert "repository not found" in ask(h, "!git-clone https://github.com/o/missing.git", 100).joined
    assert h.state.enabled_channels == set()


def test_unlisted_user_cannot_clone(make_handler):
    h = make_handler()
    assert ask(h, "!git-clone https://github.com/o/r.git", 100, user=2).items == []


def test_pristine_check(tmp_path):
    path = tmp_path / "p"
    asyncio.run(repos.init_repo(path))
    assert asyncio.run(repos.is_pristine(path)) is True
    (path / "f").write_text("x")
    assert asyncio.run(repos.is_pristine(path)) is False
