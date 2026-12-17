"""文件去重测试：hash 计算、缓存命中/失效、分组、跳过目录。

对应模块：app/services/common/dedup.py。
数据走 conftest 的临时 store.db，扫描在临时目录进行，绝不污染真实文件。
"""
import os
import time

import pytest

from app.services.common import dedup, store_db


@pytest.fixture(autouse=True)
def clean_state():
    with store_tx_safe() as c:
        c.execute("DELETE FROM file_hash")
    with dedup._LOCK:
        dedup._TASKS.clear()
        dedup._CURRENT_TOKEN["id"] = None
        dedup._STOP["flag"] = False
    yield
    with store_tx_safe() as c:
        c.execute("DELETE FROM file_hash")
    with dedup._LOCK:
        dedup._TASKS.clear()
        dedup._CURRENT_TOKEN["id"] = None
        dedup._STOP["flag"] = False


def store_tx_safe():
    from app.services.common.store_db import store_tx
    return store_tx()


@pytest.fixture()
def tree(tmp_path):
    """dup0/dup1 内容相同，other 同尺寸不同内容，small 尺寸不同。"""
    content = b"hello dedup world " * 100
    files = []
    for i in range(2):
        p = tmp_path / ("dup%d.bin" % i)
        p.write_bytes(content)
        files.append(str(p))
    other = tmp_path / "other.bin"
    other.write_bytes(b"X" * len(content))
    files.append(str(other))
    small = tmp_path / "small.bin"
    small.write_bytes(b"tiny")
    files.append(str(small))
    # 一个跳过目录里的同内容文件（不应被统计）
    nd = tmp_path / "node_modules"
    nd.mkdir()
    skipped = nd / "dup_skip.bin"
    skipped.write_bytes(content)
    return str(tmp_path), files


def _wait(token, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        t = dedup.get_task(token)
        if t and t["status"] != "running":
            return t
        time.sleep(0.02)
    return dedup.get_task(token)


class TestFileHash:
    def test_same_content_same_hash(self, tmp_path):
        a = tmp_path / "a.bin"
        b = tmp_path / "b.bin"
        a.write_bytes(b"abc" * 1000)
        b.write_bytes(b"abc" * 1000)
        ha = dedup.file_hash(str(a), a.stat().st_size, a.stat().st_mtime)
        hb = dedup.file_hash(str(b), b.stat().st_size, b.stat().st_mtime)
        assert ha == hb
        assert len(ha) == 64  # SHA-256 hex

    def test_different_content_different_hash(self, tmp_path):
        a = tmp_path / "a.bin"
        b = tmp_path / "b.bin"
        a.write_bytes(b"abc" * 1000)
        b.write_bytes(b"abd" * 1000)
        assert dedup.file_hash(str(a), 1, 0) != dedup.file_hash(str(b), 1, 0)

    def test_missing_file_returns_empty(self, tmp_path):
        assert dedup.file_hash(str(tmp_path / "none"), 1, 0) == ""


class TestCache:
    def test_cache_hit_and_invalidate(self, tmp_path):
        p = tmp_path / "f.bin"
        p.write_bytes(b"content")
        st = p.stat()
        assert dedup._cache_get(str(p), st.st_size, st.st_mtime) == ""
        dedup._cache_put_batch([(str(p), st.st_size, st.st_mtime, "HASH")])
        assert dedup._cache_get(str(p), st.st_size, st.st_mtime) == "HASH"
        # mtime 变化 → 缓存失效
        assert dedup._cache_get(str(p), st.st_size, st.st_mtime + 100) == ""

    def test_reuse_when_mtime_changed(self, tmp_path):
        """复制/同步会刷新 mtime，但内容没变时应靠抽样 hash 复用缓存。"""
        p = tmp_path / "f.bin"
        p.write_bytes(b"content" * 1000)
        st = p.stat()
        q = dedup.quick_hash(str(p), st.st_size)
        dedup._cache_put_batch([(str(p), st.st_size, st.st_mtime, "HASH", q)])
        os.utime(str(p), (st.st_atime, st.st_mtime + 100))
        assert dedup._cache_get(str(p), st.st_size, st.st_mtime + 100) == "HASH"
        # 内容真的变了（同尺寸）→ 抽样不一致，缓存失效
        p.write_bytes(b"X" * (len(b"content") * 1000))
        st2 = p.stat()
        assert dedup._cache_get(str(p), st2.st_size, st2.st_mtime) == ""

    def test_clear_cache(self, tmp_path):
        p = tmp_path / "f.bin"
        p.write_bytes(b"content")
        st = p.stat()
        dedup._cache_put_batch([(str(p), st.st_size, st.st_mtime, "HASH")])
        assert dedup.cache_stats()["cached_files"] == 1
        assert dedup.clear_cache() == 1
        assert dedup.cache_stats()["cached_files"] == 0


class TestScan:
    def test_scan_finds_duplicates(self, tree):
        root, _ = tree
        token = dedup.start_scan(root, min_size=1)
        t = _wait(token)
        assert t["status"] == "done"
        groups = dedup.get_groups(token)
        assert len(groups) == 1
        assert groups[0]["count"] == 2
        assert groups[0]["size"] == 1800
        # 建议保留项存在且合法
        assert 0 <= groups[0]["suggest_keep"] < groups[0]["count"]

    def test_scan_skips_node_modules(self, tree):
        root, _ = tree
        token = dedup.start_scan(root, min_size=1)
        _wait(token)
        groups = dedup.get_groups(token)
        paths = [it["path"] for g in groups for it in g["items"]]
        # 检查相对根的路径里没有 node_modules 子目录（pytest 的 tmp 目录名可能含该字样）
        rels = [os.path.relpath(p, root) for p in paths]
        assert all("node_modules" not in r.split(os.sep) for r in rels)

    def test_min_size_filter(self, tree):
        root, _ = tree
        # 只统计 >= 2000 字节：dup(1800) 被排除 → 无重复
        token = dedup.start_scan(root, min_size=2000)
        _wait(token)
        assert dedup.get_groups(token) == []

    def test_second_scan_uses_cache(self, tree):
        root, _ = tree
        token = dedup.start_scan(root, min_size=1)
        _wait(token)
        token2 = dedup.start_scan(root, min_size=1)
        t2 = _wait(token2)
        assert t2["cache_hits"] >= 2
        assert len(dedup.get_groups(token2)) == 1

    def test_scan_reuses_cache_after_touch(self, tree):
        """重新复制过的同内容文件 mtime 变了，再次扫描仍应命中缓存。"""
        root, files = tree
        _wait(dedup.start_scan(root, min_size=1))
        for f in files[:2]:
            st = os.stat(f)
            os.utime(f, (st.st_atime, st.st_mtime + 100))
        t2 = _wait(dedup.start_scan(root, min_size=1))
        assert t2["cache_hits"] >= 2
        assert len(dedup.get_groups(t2["token"])) == 1

    def test_invalid_root_raises(self, tmp_path):
        with pytest.raises(ValueError):
            dedup.start_scan(str(tmp_path / "nonexistent"))

    def test_cancel(self, tree):
        root, _ = tree
        token = dedup.start_scan(root, min_size=1)
        assert dedup.cancel_scan(token) is True
        t = _wait(token)
        assert t["status"] in ("cancelled", "done")

    def test_should_skip_dir(self):
        assert dedup._should_skip_dir("node_modules")
        assert dedup._should_skip_dir(".GIT")
        assert not dedup._should_skip_dir("myphotos")
