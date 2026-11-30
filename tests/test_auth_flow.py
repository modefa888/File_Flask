"""认证与访问控制测试：登录流程、强制改密、开放重定向防护、member 越权拦截、单设备登录。

对应模块：app/routes/common/auth.py + app/services/common/users.py。
使用最小 Flask 应用（注册 auth 蓝图 + 桩页面），模板用 DictLoader 假模板，
不依赖真实前端页面。
"""
import json

import pytest
from flask import Flask
from jinja2 import DictLoader

import app.config as config
from app.routes.common.auth import (
    access_level, ACCESS_ADMIN, ACCESS_MEMBER, ACCESS_PUBLIC, _safe_next,
)
from app.services.common import users

DUMMY_TEMPLATES = {
    "login.html": "LOGIN_PAGE {{ error }}",
    "register.html": "REGISTER_PAGE {{ error }}",
    "change_password.html": "CHANGE_PW_PAGE {{ error }}",
}


@pytest.fixture()
def fresh_users():
    """每个用例重置 users 表并重新播种管理员（must_change=1、初始密码）。"""
    from app.services.common.store_db import store_tx
    with store_tx() as c:
        c.execute("DELETE FROM users")
    users._table_ready = False
    users._seed_admin()
    yield
    users._table_ready = False


@pytest.fixture()
def app(fresh_users):
    app = Flask(__name__, template_folder="unused")
    app.secret_key = "test-secret"
    app.jinja_loader = DictLoader(DUMMY_TEMPLATES)
    app.config["TESTING"] = True

    # 桩页面：url_for("pages.index") 需要这个端点
    app.add_url_rule("/", endpoint="pages.index", view_func=lambda: "INDEX_OK")

    from app.routes.common.auth import bp as auth_bp
    app.register_blueprint(auth_bp)
    return app


@pytest.fixture()
def client(app):
    return app.test_client()


def _login(client, username=None, password=None, **extra):
    data = {"username": username, "password": password}
    data.update(extra)
    return client.post("/login", data=data, follow_redirects=False)


class TestAccessLevelLogic:
    @pytest.mark.parametrize("path", ["/share/abc", "/login", "/register",
                                      "/static/app.js", "/api/scraper/preview/1"])
    def test_public_paths(self, path):
        assert access_level(path) == ACCESS_PUBLIC

    @pytest.mark.parametrize("path,method", [
        ("/api/shared/files", "GET"),
        ("/api/shared/files", "HEAD"),
        ("/collab", "GET"),
    ])
    def test_member_paths(self, path, method):
        assert access_level(path, method) == ACCESS_MEMBER

    @pytest.mark.parametrize("path,method", [
        ("/api/files", "GET"),
        ("/", "GET"),
        ("/api/shared/files", "POST"),   # POST 不在白名单，写操作必须是管理员
    ])
    def test_admin_paths(self, path, method):
        assert access_level(path, method) == ACCESS_ADMIN

    def test_collab_prefix_is_public(self):
        """/api/collab/ 前缀整体按 public 处理（含 DELETE，房间级鉴权由业务层做）。"""
        assert access_level("/api/collab/rooms", "GET") == ACCESS_PUBLIC
        assert access_level("/api/collab/rooms", "DELETE") == ACCESS_PUBLIC


class TestSafeNext:
    """开放重定向防护：next 只接受站内相对路径。"""

    def test_relative_ok(self, app):
        with app.test_request_context("/login?next=/dashboard"):
            assert _safe_next() == "/dashboard"

    def test_relative_with_query_ok(self, app):
        with app.test_request_context("/login?next=/ide?id=1"):
            assert _safe_next() == "/ide?id=1"

    @pytest.mark.parametrize("value", [
        "http://evil.com",           # 外部绝对地址
        "https://evil.com",
        "//evil.com",                # 协议相对地址
        "/login",                    # 回到登录页自身
        "/login?x=1",
        "/login/sub",
        "/a%0d%0aSet-Cookie:%20x=1",  # 头注入（URL 编码的 CRLF）
        "/a%5Cevil",                  # 反斜杠绕过（URL 编码）
        "",
    ])
    def test_rejected(self, app, value):
        with app.test_request_context("/login?next=" + value):
            assert _safe_next() == ""


class TestUnauthenticatedAccess:
    def test_page_redirects_to_login(self, client):
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]

    def test_api_returns_401_json(self, client):
        resp = client.get("/api/files")
        assert resp.status_code == 401
        payload = json.loads(resp.data)
        assert payload.get("login_required") is True

    def test_api_run_tasks_returns_401(self, client):
        resp = client.get("/api/run/tasks")
        assert resp.status_code == 401


class TestLoginFlow:
    def test_wrong_password(self, client):
        resp = _login(client, config.AUTH_USERNAME, "totally-wrong")
        assert resp.status_code == 200          # 回到登录页并带错误信息
        assert b"LOGIN_PAGE" in resp.data

    def test_unknown_user(self, client):
        resp = _login(client, "ghost", "whatever1")
        assert resp.status_code == 200

    def test_admin_first_login_forces_change_password(self, client):
        """初始密码播种的 must_change=1：登录后强制先改密。"""
        resp = _login(client, config.AUTH_USERNAME, config.AUTH_PASSWORD)
        assert resp.status_code == 302
        assert "/change-password" in resp.headers["Location"]

        # 未改密前访问首页被拦回改密页
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 302
        assert "/change-password" in resp.headers["Location"]

        # 未改密前访问 API 返回 403
        resp = client.get("/api/files")
        assert resp.status_code == 403
        assert json.loads(resp.data).get("password_change_required") is True

    def test_change_password_flow(self, client):
        _login(client, config.AUTH_USERNAME, config.AUTH_PASSWORD)
        # 旧密码错误 → 拒绝
        resp = client.post("/change-password", data={
            "old_password": "wrong-old", "new_password": "NewPass123",
            "confirm": "NewPass123",
        })
        assert resp.status_code == 200          # 仍在改密页

        # 改密成功 → 回首页
        resp = client.post("/change-password", data={
            "old_password": config.AUTH_PASSWORD, "new_password": "NewPass123",
            "confirm": "NewPass123",
        }, follow_redirects=False)
        assert resp.status_code == 302

        # 新密码可登录，旧密码失效
        assert users.verify_user(config.AUTH_USERNAME, "NewPass123") is not None
        assert users.verify_user(config.AUTH_USERNAME, config.AUTH_PASSWORD) is None

        # 改密后不再被强制改密，首页可访问
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 200
        assert b"INDEX_OK" in resp.data

    def test_change_password_mismatch_confirm(self, client):
        _login(client, config.AUTH_USERNAME, config.AUTH_PASSWORD)
        resp = client.post("/change-password", data={
            "old_password": config.AUTH_PASSWORD, "new_password": "NewPass123",
            "confirm": "Different999",
        })
        assert resp.status_code == 200          # 两次不一致，留在改密页
        assert users.verify_user(config.AUTH_USERNAME, config.AUTH_PASSWORD) is not None


class TestRegistrationAndMemberAccess:
    def test_register_creates_member(self, client):
        resp = client.post("/register", data={
            "username": "member1", "password": "secret123", "confirm": "secret123",
        }, follow_redirects=False)
        assert resp.status_code == 302
        assert users.user_exists("member1")

    def test_register_mismatch(self, client):
        resp = client.post("/register", data={
            "username": "member2", "password": "secret123", "confirm": "nope1234",
        })
        assert resp.status_code == 200
        assert not users.user_exists("member2")

    def test_register_closed_rejected(self, client):
        from app.services.common.store_db import set_meta
        set_meta("auth.allow_register", "0")
        try:
            resp = client.post("/register", data={
                "username": "member3", "password": "secret123", "confirm": "secret123",
            })
            assert resp.status_code == 403
            assert not users.user_exists("member3")
        finally:
            set_meta("auth.allow_register", "1")

    def test_member_denied_admin_page(self, client):
        client.post("/register", data={
            "username": "member4", "password": "secret123", "confirm": "secret123",
        })
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 302
        assert resp.headers["Location"].startswith("/collab")

    def test_member_denied_admin_api(self, client):
        client.post("/register", data={
            "username": "member5", "password": "secret123", "confirm": "secret123",
        })
        resp = client.get("/api/files")
        assert resp.status_code == 403
        assert json.loads(resp.data).get("forbidden") is True


class TestLogout:
    def test_logout_clears_session(self, client):
        _login(client, config.AUTH_USERNAME, config.AUTH_PASSWORD)
        client.post("/change-password", data={
            "old_password": config.AUTH_PASSWORD, "new_password": "NewPass123",
            "confirm": "NewPass123",
        })
        assert client.get("/").status_code == 200

        resp = client.get("/logout", follow_redirects=False)
        assert resp.status_code == 302
        assert client.get("/", follow_redirects=False).status_code == 302


class TestSingleDeviceLogin:
    def test_second_device_gets_kick_confirm_then_takes_over(self, client):
        """同一账号第二处登录：先弹「退出另一处」确认，确认后顶掉旧会话。"""
        _login(client, config.AUTH_USERNAME, config.AUTH_PASSWORD)
        client.post("/change-password", data={
            "old_password": config.AUTH_PASSWORD, "new_password": "NewPass123",
            "confirm": "NewPass123",
        })
        # 设备 A 已在线；设备 B 用同一账号登录 → 收到确认页
        client_b = client.application.test_client()
        resp = _login(client_b, config.AUTH_USERNAME, "NewPass123")
        assert resp.status_code == 200
        assert b"LOGIN_PAGE" in resp.data

        # B 确认接管 → 登录成功
        resp = client_b.post("/login", data={"kick": "1"}, follow_redirects=False)
        assert resp.status_code == 302

        # A 的旧会话立即失效
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 302
        assert "/login" in resp.headers["Location"]
        # B 正常使用
        assert client_b.get("/", follow_redirects=False).status_code == 200
