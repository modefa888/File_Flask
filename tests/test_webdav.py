"""WebDAV 测试：Basic 认证、PROPFIND、GET/Range、PUT/MKCOL/DELETE/MOVE/COPY、路径逃逸。"""
import base64
import os

import pytest
from flask import Flask

import app.config as config
from app.services.common import users as users_svc


@pytest.fixture()
def dav_root(tmp_path):
    root = tmp_path / "dav"
    root.mkdir()
    (root / "hello.txt").write_text("hello webdav\n", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "nested.txt").write_text("nested\n", encoding="utf-8")
    return str(root)


@pytest.fixture()
def app(dav_root, monkeypatch):
    import app.routes.common.webdav as webdav
    monkeypatch.setattr(webdav, "DAV_ROOT", os.path.realpath(dav_root))
    a = Flask(__name__)
    a.config["TESTING"] = True
    a.secret_key = "test"
    a.register_blueprint(webdav.bp)
    return a


@pytest.fixture()
def creds(monkeypatch):
    def fake(username, password):
        if username == "admin" and password == "pw":
            return {"username": "admin", "role": "admin", "pw_ver": 0}
        return None
    # webdav 模块在运行时引用 users.verify_user
    import app.routes.common.webdav as webdav
    monkeypatch.setattr(webdav.users, "verify_user", fake)
    return base64.b64encode(b"admin:pw").decode()


def auth(creds):
    return {"Authorization": "Basic " + creds}


class TestWebDAV:
    def test_unauthorized(self, app):
        c = app.test_client()
        r = c.get("/dav/")
        assert r.status_code == 401
        assert "WWW-Authenticate" in r.headers

    def test_options(self, app, creds):
        r = app.test_client().open("/dav/", method="OPTIONS", headers=auth(creds))
        assert r.status_code == 200 and "PROPFIND" in r.headers["Allow"]

    def test_propfind_root(self, app, creds):
        r = app.test_client().open("/dav/", method="PROPFIND", headers=dict(auth(creds), Depth="1"))
        assert r.status_code == 207
        body = r.get_data(as_text=True)
        assert "hello.txt" in body and "sub" in body and "<d:collection/>" in body

    def test_get_and_range(self, app, creds):
        c = app.test_client()
        r = c.get("/dav/hello.txt", headers=auth(creds))
        assert r.status_code == 200 and r.get_data(as_text=True) == "hello webdav\n"
        r = c.get("/dav/hello.txt", headers=dict(auth(creds), Range="bytes=0-4"))
        assert r.status_code == 206 and r.get_data(as_text=True) == "hello"
        assert r.headers["Content-Range"] == "bytes 0-4/13"

    def test_put_mkcol_delete(self, app, creds, dav_root):
        c = app.test_client()
        r = c.open("/dav/new.txt", method="PUT", headers=auth(creds), data=b"new content")
        assert r.status_code == 201
        assert (os.path.join(dav_root, "new.txt")) and open(os.path.join(dav_root, "new.txt"), "rb").read() == b"new content"
        assert c.open("/dav/newdir", method="MKCOL", headers=auth(creds)).status_code == 201
        assert c.delete("/dav/new.txt", headers=auth(creds)).status_code == 204
        assert c.delete("/dav/newdir", headers=auth(creds)).status_code == 204

    def test_move_copy(self, app, creds, dav_root):
        c = app.test_client()
        h = dict(auth(creds), Destination="/dav/moved.txt")
        assert c.open("/dav/hello.txt", method="MOVE", headers=h).status_code == 201
        assert os.path.isfile(os.path.join(dav_root, "moved.txt"))
        h2 = dict(auth(creds), Destination="/dav/copied.txt")
        assert c.open("/dav/moved.txt", method="COPY", headers=h2).status_code == 201
        assert os.path.isfile(os.path.join(dav_root, "copied.txt"))

    def test_path_traversal_blocked(self, app, creds):
        c = app.test_client()
        # %2e%2e 是 Flask 解码前的写法；WebDAV 客户端也可能直接发 ../
        r = c.get("/dav/../../etc/passwd", headers=auth(creds))
        # 405 = Flask 把 .. 归一化后未匹配到路由，同样是拒绝
        assert r.status_code in (401, 403, 404, 405)
