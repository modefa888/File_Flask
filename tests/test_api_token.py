"""API 访问令牌测试：令牌服务层 + Bearer Token 鉴权集成。

对应模块：
  - app/services/common/api_token.py（生成 / 校验 / 撤销 / 过期 / 脱敏）
  - app/routes/common/auth.py 的 _require_login（Bearer 免会话鉴权 + 角色权限）
使用最小 Flask 应用 + 桩接口，数据走 conftest 的临时 store.db，绝不污染真实数据。
"""
import time

import pytest
from flask import Flask, jsonify

from app.services.common import api_token
from app.services.common.store_db import store_tx


@pytest.fixture(autouse=True)
def clean_tokens():
    """每个用例前后清空令牌表，避免相互干扰。"""
    with store_tx() as c:
        c.execute("DELETE FROM api_token")
    api_token._fails.clear()
    yield
    with store_tx() as c:
        c.execute("DELETE FROM api_token")
    api_token._fails.clear()


def _make_app():
    """最小应用：注册 auth 全局钩子 + 三个不同访问级别的桩接口。"""
    app = Flask(__name__)
    app.secret_key = "test-secret"
    app.config["TESTING"] = True

    from app.routes.common.auth import bp as auth_bp
    app.register_blueprint(auth_bp)

    @app.get("/api/probe/public")
    def probe_public():
        return jsonify(ok=True)

    @app.get("/api/probe/member")
    def probe_member():
        return jsonify(ok=True)

    @app.get("/api/probe/admin")
    def probe_admin():
        return jsonify(ok=True)

    @app.get("/api/probe/whoami")
    def probe_whoami():
        from app.routes.common.auth import current_role, current_username
        return jsonify(role=current_role(), user=current_username())

    # 让 api_registry 把桩接口当作「未登记」，走代码默认 access_level 兜底。
    # auth.access_level 对 /api/xxx 默认返回 admin，这里用 register 时打补丁改为按路径推断。
    import app.routes.common.auth as auth_mod
    orig_level = auth_mod.access_level

    def level(path, method="GET"):
        if path == "/api/probe/public":
            return auth_mod.ACCESS_PUBLIC
        if path in ("/api/probe/member", "/api/probe/whoami"):
            return auth_mod.ACCESS_MEMBER
        return orig_level(path, method)

    auth_mod.access_level = level
    return app, auth_mod, orig_level


class TestTokenService:
    def test_create_returns_plain_and_stores_only_hash(self):
        r = api_token.create_token("脚本", "admin", "admin")
        plain = r["token"]
        assert plain.startswith(api_token.TOKEN_PREFIX)
        row = api_token.list_tokens()[0]
        assert "token_hash" not in row                      # 列表脱敏
        assert row["prefix"] == plain[:len(api_token.TOKEN_PREFIX) + 6]

        with store_tx() as c:
            stored = c.execute("SELECT token_hash FROM api_token WHERE id=?",
                               (row["id"],)).fetchone()["token_hash"]
        assert stored == api_token._sha256(plain)
        assert stored != plain

    def test_verify_valid_and_invalid(self):
        plain = api_token.create_token("t", "member", "admin")["token"]
        info = api_token.verify_token(plain)
        assert info and info["role"] == "member"
        assert info["use_count"] == 1
        assert api_token.verify_token("fm_live_wrongtoken") is None
        assert api_token.verify_token("") is None

    def test_revoked_token_rejected(self):
        r = api_token.create_token("t", "admin", "admin")
        api_token.revoke_token(r["info"]["id"], True)
        assert api_token.verify_token(r["token"]) is None
        api_token.revoke_token(r["info"]["id"], False)
        assert api_token.verify_token(r["token"]) is not None

    def test_expired_token_rejected(self):
        # 直接改库把到期时间调到过去，避免真等
        r = api_token.create_token("t", "admin", "admin", ttl_days=1)
        past = time.time() - 10
        with store_tx() as c:
            c.execute("UPDATE api_token SET expires_at=? WHERE id=?",
                      (past, r["info"]["id"]))
        assert api_token.verify_token(r["token"]) is None

    def test_rename_and_delete(self):
        r = api_token.create_token("old", "admin", "admin")
        tid = r["info"]["id"]
        assert api_token.rename_token(tid, "new")
        assert api_token.list_tokens()[0]["name"] == "new"
        assert api_token.delete_token(tid)
        assert api_token.list_tokens() == []
        assert not api_token.delete_token(tid)

    def test_module_scopes(self):
        assert api_token.normalize_scopes(["browser", " ai ", "browser"]) == ["browser", "ai"]
        assert api_token.normalize_scopes('["files"]') == ["files"]
        assert api_token.normalize_scopes("") == []
        r = api_token.create_token("scoped", "admin", "admin", scopes=["browser", "ai"])
        info = api_token.verify_token(r["token"])
        assert info["scopes"] == ["browser", "ai"]
        assert api_token.module_allowed(info, "browser") is True
        assert api_token.module_allowed(info, "git") is False
        assert api_token.module_allowed({"scopes": []}, "git") is True
        assert api_token.set_token_scopes(r["info"]["id"], []) is True
        assert api_token.verify_token(r["token"])["scopes"] == []

    def test_role_rank(self):
        assert api_token.role_rank("admin") > api_token.role_rank("member")
        assert api_token.role_rank("bogus") == 0
        assert api_token.max_role_for("member") == "member"


class TestBearerAuth:
    def test_no_credential_rejected(self):
        app, mod, orig = _make_app()
        try:
            c = app.test_client()
            assert c.get("/api/probe/admin").status_code == 401
        finally:
            mod.access_level = orig

    def test_invalid_token_rejected(self):
        app, mod, orig = _make_app()
        try:
            c = app.test_client()
            r = c.get("/api/probe/admin", headers={"Authorization": "Bearer fm_live_bad"})
            assert r.status_code == 401
            assert r.get_json()["token_invalid"] is True
        finally:
            mod.access_level = orig

    def test_admin_token_accesses_admin_api(self):
        app, mod, orig = _make_app()
        try:
            plain = api_token.create_token("a", "admin", "admin")["token"]
            c = app.test_client()
            r = c.get("/api/probe/admin", headers={"Authorization": "Bearer " + plain})
            assert r.status_code == 200
        finally:
            mod.access_level = orig

    def test_member_token_denied_on_admin_api(self):
        app, mod, orig = _make_app()
        try:
            plain = api_token.create_token("m", "member", "admin")["token"]
            c = app.test_client()
            r = c.get("/api/probe/admin", headers={"Authorization": "Bearer " + plain})
            assert r.status_code == 403
            assert r.get_json()["forbidden"] is True
        finally:
            mod.access_level = orig

    def test_member_token_allows_member_api(self):
        app, mod, orig = _make_app()
        try:
            plain = api_token.create_token("m", "member", "admin")["token"]
            c = app.test_client()
            assert c.get("/api/probe/member", headers={"X-API-Token": plain}).status_code == 200
        finally:
            mod.access_level = orig

    def test_scoped_token_denied_on_other_module(self):
        app, mod, orig = _make_app()
        try:
            plain = api_token.create_token("scoped", "admin", "admin",
                                           scopes=["probe_member"])["token"]
            c = app.test_client()
            assert c.get("/api/probe/member", headers={"X-API-Token": plain}).status_code == 200
            r = c.get("/api/probe/admin", headers={"X-API-Token": plain})
            assert r.status_code == 403
            assert "probe_admin" in (r.get_json()["error"] or "")
        finally:
            mod.access_level = orig

    def test_token_role_visible_to_request(self):
        app, mod, orig = _make_app()
        try:
            plain = api_token.create_token("m", "member", "admin")["token"]
            c = app.test_client()
            d = c.get("/api/probe/whoami",
                      headers={"Authorization": "Bearer " + plain}).get_json()
            assert d["role"] == "member"
            assert d["user"].startswith("token:")
        finally:
            mod.access_level = orig
