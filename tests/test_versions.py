"""通用版本历史测试：自动/手动快照、内容寻址去重、恢复、清理、路由。

数据走 conftest 的临时 store.db 与临时 DATA_ROOT，绝不污染真实文件。
"""
import os
import time

import pytest
from flask import Flask

from app.services.common import file_versions as fv, store_db


@pytest.fixture(autouse=True)
def clean_state():
    with store_db.store_tx() as c:
        c.execute("DELETE FROM file_versions")
    yield
    with store_db.store_tx() as c:
        c.execute("DELETE FROM file_versions")


@pytest.fixture()
def app():
    from app.routes.common.versions import bp
    a = Flask(__name__)
    a.config["TESTING"] = True
    a.secret_key = "test"
    a.register_blueprint(bp)
    return a


@pytest.fixture()
def target(tmp_path):
    p = tmp_path / "note.txt"
    p.write_text("line one\nline two\n", encoding="utf-8")
    return str(p)


class TestService:
    def test_manual_snapshot_and_list(self, target):
        v = fv.create_version(target, user="tester")
        assert v and v["ver"] == 1
        p = target
        with open(p, "a", encoding="utf-8") as f:
            f.write("line three\n")
        v2 = fv.create_version(target, source="manual", note="before edit")
        assert v2["ver"] == 2
        rows = fv.list_versions(target)
        assert [r["ver"] for r in rows] == [2, 1]
        assert rows[0]["note"] == "before edit"
        assert os.path.isfile(rows[0]["blob"])

    def test_content_addressed_dedup(self, target):
        a = fv.create_version(target)
        b = fv.create_version(target)
        assert a["hash"] == b["hash"]
        assert fv.get_version(a["id"])["blob"] == fv.get_version(b["id"])["blob"]
        fv.delete_version(a["id"])
        # 同 hash 还有一行引用 → blob 不能删
        assert os.path.isfile(fv.get_version(b["id"])["blob"])
        fv.delete_version(b["id"])
        assert not os.path.isfile(fv._blob_path(b["hash"]))

    def test_auto_snapshot_skips_unchanged(self, target):
        assert fv.auto_snapshot(target) is not None
        assert fv.auto_snapshot(target) is None  # 内容未变不重复留

    def test_restore_keeps_current(self, target):
        v1 = fv.create_version(target)
        with open(target, "a", encoding="utf-8") as f:
            f.write("changed\n")
        assert fv.restore_version(v1["id"])[0]
        assert open(target, encoding="utf-8").read() == "line one\nline two\n"
        # 恢复前当前内容被保到了 restore 版本
        rows = fv.list_versions(target)
        assert any(r["source"] == "restore" for r in rows)

    def test_prune(self, target):
        for i in range(5):
            with open(target, "a", encoding="utf-8") as f:
                f.write("change %d\n" % i)
            fv.create_version(target)
        assert len(fv.list_versions(target)) == 5
        assert fv.prune(target, keep=2) == 3
        assert len(fv.list_versions(target)) == 2

    def test_skip_large_file(self, tmp_path):
        p = tmp_path / "big.bin"
        with open(p, "wb") as f:
            f.write(b"x" * 1024)
        old = fv._MAX_BLOB
        fv._MAX_BLOB = 10
        try:
            assert fv.create_version(str(p)) is None
        finally:
            fv._MAX_BLOB = old


class TestRoute:
    def test_flow(self, app, target):
        c = app.test_client()
        assert c.post("/api/versions/snapshot", json={"path": target}).get_json()["ok"]
        with open(target, "a", encoding="utf-8") as f:
            f.write("edited\n")
        rows = c.get("/api/versions/list?path=" + target).get_json()["versions"]
        assert len(rows) == 1
        vid = rows[0]["id"]

        r = c.get("/api/versions/content?id=" + vid)
        assert r.status_code == 200 and "line one" in r.get_json()["content"]

        d = c.get("/api/versions/compare?id=" + vid)
        assert d.status_code == 200
        assert any("+" in x for x in d.get_json()["diff"])

        assert c.post("/api/versions/restore", json={"id": vid}).get_json()["ok"]
        assert open(target, encoding="utf-8").read() == "line one\nline two\n"

        assert c.post("/api/versions/delete", json={"id": vid}).get_json()["ok"]
        # 恢复前自动留了一个 restore 版本，删掉 v1 后它仍在
        left = c.get("/api/versions/list?path=" + target).get_json()["versions"]
        assert len(left) == 1 and left[0]["source"] == "restore"

    def test_no_path(self, app):
        c = app.test_client()
        assert c.get("/api/versions/list").status_code == 400
