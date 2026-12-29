"""在线更新版本检测：本地有未推送提交时不应误报「发现新版本」。"""
import subprocess

from app.services.adm import updater


def _git(cwd, *args):
    return subprocess.check_output(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=cwd, text=True,
    ).strip()


def _make_repo(tmp_path):
    """造一个本地领先远端 1 个未推送提交的仓库，返回 (目录, 远端SHA, 本地HEAD)。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("1", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c1")
    remote_sha = _git(repo, "rev-parse", "HEAD")
    (repo / "a.txt").write_text("2", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "c2")
    local_sha = _git(repo, "rev-parse", "HEAD")
    return repo, remote_sha, local_sha


def test_local_relations_ahead(tmp_path, monkeypatch):
    repo, remote_sha, local_sha = _make_repo(tmp_path)
    monkeypatch.setattr(updater, "project_root", lambda: str(repo))
    rel = updater._local_relations(remote_sha, local_sha)
    assert rel["ahead"] == 1
    assert rel["behind"] == 0
    assert rel["status"] == "ahead"


def test_local_relations_missing_commit(tmp_path, monkeypatch):
    repo, _remote_sha, _local_sha = _make_repo(tmp_path)
    monkeypatch.setattr(updater, "project_root", lambda: str(repo))
    assert updater._local_relations("0" * 40, None) is None


def test_check_api_compare_404_local_ahead(tmp_path, monkeypatch):
    """GitHub compare 因本地提交未推送返回 404、git fetch 也不通时，不应报有更新。"""
    repo, remote_sha, _local_sha = _make_repo(tmp_path)
    monkeypatch.setattr(updater, "project_root", lambda: str(repo))
    monkeypatch.setattr(updater, "_raw_config", lambda: dict(updater._DEFAULT_CFG))

    def fake_http(url, cfg, timeout=20):
        if "/compare/" in url:
            return None, "仓库 / 分支不存在（404）"
        return [{
            "sha": remote_sha,
            "commit": {"author": {"name": "T", "date": "2026-12-28T00:00:00Z"},
                       "message": "c1"},
            "html_url": "https://github.com/x/y/commit/" + remote_sha,
        }], None

    monkeypatch.setattr(updater, "_http_json", fake_http)
    monkeypatch.setattr(updater, "_git_relations", lambda *a, **k: None)

    res, err = updater._check_api(
        {"api_base": "https://api.github.com"}, {"slug": "x/y"}, "main", updater.local_state())
    assert err is None
    assert res["update_available"] is False
    assert res["status"] == "ahead"
    assert res["ahead"] == 1 and res["behind"] == 0


def test_check_api_unknown_relation_no_false_positive(tmp_path, monkeypatch):
    """既无法 compare 也无法判断两端关系时，保守地不提示更新。"""
    repo, remote_sha, _local_sha = _make_repo(tmp_path)
    monkeypatch.setattr(updater, "project_root", lambda: str(repo))
    monkeypatch.setattr(updater, "_local_relations", lambda *a, **k: None)
    monkeypatch.setattr(updater, "_git_relations", lambda *a, **k: None)

    def fake_http(url, cfg, timeout=20):
        if "/compare/" in url:
            return None, "仓库 / 分支不存在（404）"
        return [{
            "sha": remote_sha,
            "commit": {"author": {"name": "T", "date": "2026-12-28T00:00:00Z"},
                       "message": "c1"},
        }], None

    monkeypatch.setattr(updater, "_http_json", fake_http)
    res, err = updater._check_api(
        {"api_base": "https://api.github.com"}, {"slug": "x/y"}, "main", updater.local_state())
    assert err is None
    assert res["update_available"] is False
    assert "暂不提示更新" in res["hint"]


def test_check_git_local_ahead(tmp_path, monkeypatch):
    """git 方式下 ls-remote 拿到旧远端 SHA 时也能纯本地判断为本地领先。"""
    repo, remote_sha, _local_sha = _make_repo(tmp_path)
    monkeypatch.setattr(updater, "project_root", lambda: str(repo))
    real_git = updater._git

    def fake_git(args, cwd, cfg=None, timeout=60):
        if args and args[0] == "ls-remote":
            return 0, "%s\trefs/heads/main\n" % remote_sha, ""
        return real_git(args, cwd, cfg, timeout)

    monkeypatch.setattr(updater, "_git", fake_git)
    monkeypatch.setattr(updater, "_git_relations", lambda *a, **k: None)

    cfg = dict(updater._DEFAULT_CFG)
    res, err = updater._check_git(cfg, {"https": "https://github.com/x/y.git"}, "main",
                                  updater.local_state())
    assert err is None
    assert res["update_available"] is False
    assert res["status"] == "ahead"
    assert res["ahead"] == 1 and res["behind"] == 0
