"""目录对比测试：四类差异、相对路径对齐、跳过目录、缓存复用、任务生命周期。

数据走 conftest 的临时 store.db，对比在 tmp_path 里进行，绝不污染真实文件。
"""
import os
import time

import pytest
from flask import Flask

from app.services.common import dircompare, store_db


@pytest.fixture()
def app():
    """最小 Flask app：只挂目录对比蓝图，避开真实页面的登录钩子。"""
    from app.routes.common.dircompare import bp
    a = Flask(__name__)
    a.config["TESTING"] = True
    a.register_blueprint(bp)
    return a


@pytest.fixture(autouse=True)
def clean_state():
    with store_db.store_tx() as c:
        c.execute("DELETE FROM file_hash")
    with dircompare._LOCK:
        dircompare._TASKS.clear()
        dircompare._CURRENT_TOKEN["id"] = None
        dircompare._STOP["flag"] = False
    yield
    with store_db.store_tx() as c:
        c.execute("DELETE FROM file_hash")
    with dircompare._LOCK:
        dircompare._STOP["flag"] = True
        dircompare._TASKS.clear()
        dircompare._CURRENT_TOKEN["id"] = None


@pytest.fixture()
def trees(tmp_path):
    left = tmp_path / "left"
    right = tmp_path / "right"
    left.mkdir()
    right.mkdir()

    def w(root, rel, data):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    w(left, "same.txt", b"identical content" * 20)      # 内容相同
    w(right, "same.txt", b"identical content" * 20)
    w(left, "only_left.txt", b"L" * 100)                # 仅左侧
    w(right, "only_right.txt", b"R" * 100)              # 仅右侧
    w(left, "diff_size.txt", b"short")                  # 同路径，大小不同
    w(right, "diff_size.txt", b"much longer content")
    w(left, "diff_content.txt", b"AAAA" * 64)           # 同路径同大小，内容不同
    w(right, "diff_content.txt", b"BBBB" * 64)
    w(left, "sub/nested.txt", b"nested value" * 10)     # 子目录对齐
    w(right, "sub/nested.txt", b"nested value" * 10)
    w(left, "node_modules/skip.txt", b"skip" * 50)      # 应跳过
    w(right, "node_modules/skip.txt", b"other" * 50)
    return str(left), str(right)


def _wait(token, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        t = dircompare.get_task(token)
        if t and t["status"] != "running":
            return t
        time.sleep(0.02)
    return dircompare.get_task(token)


class TestCompareDirs:
    def test_four_categories(self, trees):
        left, right = trees
        result = dircompare.compare_dirs(left, right, 0, "test-token")
        assert result is not None
        assert result["counts"] == {
            "only_left": 1, "only_right": 1, "different": 2, "same": 2,
        }
        assert result["only_left"][0]["rel"] == "only_left.txt"
        assert result["only_right"][0]["rel"] == "only_right.txt"
        assert {x["rel"] for x in result["different"]} == {"diff_size.txt", "diff_content.txt"}
        assert not result["truncated"]

    def test_same_size_different_content(self, trees):
        left, right = trees
        result = dircompare.compare_dirs(left, right, 0, "t2")
        d = next(x for x in result["different"] if x["rel"] == "diff_content.txt")
        assert d["left"]["size"] == d["right"]["size"] == 256
        assert d["left"]["path"].startswith(left)
        assert d["right"]["path"].startswith(right)

    def test_min_size_filter(self, trees):
        left, right = trees
        result = dircompare.compare_dirs(left, right, 200, "t3")
        # only_left/only_right 各 100B 被过滤；diff_size 左侧 5B 被过滤 -> 整体不进入 common
        assert result["counts"]["only_left"] == 0
        assert result["counts"]["only_right"] == 0
        assert "diff_size.txt" not in {x["rel"] for x in result["different"]}

    def test_second_run_uses_hash_cache(self, trees):
        left, right = trees
        first = dircompare.start_scan(left, right, 0)
        assert _wait(first)["status"] == "done"
        # 第一次已把 6 个同名同尺寸文件的指纹写进缓存（diff_size 大小不同，不算）
        conn = store_db.store_conn()
        try:
            assert conn.execute("SELECT COUNT(*) FROM file_hash").fetchone()[0] == 6
        finally:
            conn.close()
        second = dircompare.start_scan(left, right, 0)
        t = _wait(second)
        assert t["status"] == "done"
        assert t["cache_hits"] >= 6

    def test_same_dir_has_no_diff(self, trees):
        left, _ = trees
        result = dircompare.compare_dirs(left, left, 0, "t5")
        assert result["counts"]["different"] == 0
        assert result["counts"]["only_left"] == 0
        assert result["counts"]["same"] > 0

    def test_cancel(self, trees):
        left, right = trees
        token = dircompare.start_scan(left, right, 0)
        assert dircompare.cancel_scan(token)
        t = _wait(token)
        assert t["status"] == "cancelled"


class TestRoute:
    def test_scan_progress_result(self, app, trees):
        left, right = trees
        c = app.test_client()
        r = c.post("/api/dircompare/scan",
                   json={"left": left, "right": right, "min_size": 0})
        assert r.status_code == 200
        token = r.get_json()["token"]
        t = _wait(token)
        assert t["status"] == "done"

        p = c.get("/api/dircompare/progress?token=" + token)
        assert p.status_code == 200
        assert p.get_json()["status"] == "done"

        res = c.get("/api/dircompare/result?token=" + token)
        assert res.status_code == 200
        assert res.get_json()["result"]["counts"]["different"] == 2

    def test_bad_dir(self, tmp_path, app):
        c = app.test_client()
        r = c.post("/api/dircompare/scan", json={"left": str(tmp_path), "right": "/no/such/dir"})
        assert r.status_code == 400
