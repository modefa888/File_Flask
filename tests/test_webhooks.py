"""入站 WebHook 测试：token 摘要存储、HMAC 签名、IP 白名单、动作分发、路由鉴权、
后台测试调用（走真实动作链路但不计入统计）。"""
import hashlib
import hmac
import json

import pytest
from flask import Flask

from app.services.common import secret, store_db, webhooks as wh


@pytest.fixture(autouse=True)
def clean_state():
    with store_db.store_tx() as c:
        c.execute("DELETE FROM webhook_logs")
        c.execute("DELETE FROM webhooks")
    yield
    with store_db.store_tx() as c:
        c.execute("DELETE FROM webhook_logs")
        c.execute("DELETE FROM webhooks")


@pytest.fixture()
def app():
    from app.routes.common.webhooks import bp
    a = Flask(__name__)
    a.config["TESTING"] = True
    a.secret_key = "test"
    a.register_blueprint(bp)
    return a


class TestService:
    def test_token_hashed_and_once(self):
        info, token = wh.create_hook("test", "cron")
        assert token.startswith("wh_")
        assert info["token_prefix"] == token[:12]
        assert "token_hash" not in info and "token" not in info
        row = wh.get_hook(info["id"])
        assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
        assert token not in json.dumps(row)

    def test_signature_required(self):
        info, token = wh.create_hook("signed", "cron", secret_plain="s3cr3t")
        body = b'{"event":"ping"}'
        assert wh.dispatch(token, body, "bad", "1.2.3.4")[1] == 403
        sig = "sha256=" + hmac.new(b"s3cr3t", body, hashlib.sha256).hexdigest()
        # 签名通过后会走到 cron 动作（任务不存在 → fail 400），但绝不是 403 拒绝
        assert wh.dispatch(token, body, sig, "1.2.3.4")[1] != 403

    def test_unsigned_when_no_secret(self):
        info, token = wh.create_hook("open", "cron")
        assert wh.dispatch(token, b"", "", "1.2.3.4")[1] != 403

    def test_ip_whitelist(self):
        info, token = wh.create_hook("iplimit", "cron", allow_ips="10.0.0.0/8, 192.168.1.5")
        assert wh.dispatch(token, b"", "", "1.2.3.4")[1] == 403
        assert wh.dispatch(token, b"", "", "10.1.2.3")[1] != 403

    def test_disable_and_logs(self):
        info, token = wh.create_hook("disabled", "cron")
        wh.update_hook(info["id"], enabled=False)
        assert wh.dispatch(token, b"", "", "1.2.3.4")[1] == 403
        logs = wh.list_logs(info["id"])
        assert logs and logs[0]["status"] == "denied"
        wh.clear_logs(info["id"])
        assert wh.list_logs(info["id"]) == []

    def test_delete_and_rotate(self):
        info, token = wh.create_hook("tmp", "cron")
        new = wh.rotate_token(info["id"])
        assert new != token
        assert wh.dispatch(token, b"", "", "1.2.3.4")[1] == 401
        assert wh.delete_hook(info["id"])
        assert wh.get_hook(info["id"]) is None

    def test_secret_encrypted(self):
        info, _ = wh.create_hook("enc", "cron", secret_plain="plaintext-secret")
        row = wh.get_hook(info["id"])
        assert "plaintext-secret" not in (row["secret"] or "")
        assert secret.decrypt(row["secret"]) == "plaintext-secret"

    def test_execute_action_reindex(self, monkeypatch):
        from app.services.common import indexer
        calls = []
        monkeypatch.setattr(indexer, "_schedule_index_scan", lambda: calls.append(1))
        info, _ = wh.create_hook("reidx", "reindex")
        status, code, result = wh._execute_action(wh.get_hook(info["id"]), b"{}")
        assert (status, code) == ("ok", 200)
        assert "索引" in result
        assert calls == [1]

    def test_execute_action_cron_bad_task(self):
        info, _ = wh.create_hook("badcron", "cron", task_id="no-such-task")
        status, code, result = wh._execute_action(wh.get_hook(info["id"]), b"{}")
        assert status == "fail" and code != 200
        assert result

    def test_test_hook_reindex_logged_not_counted(self, monkeypatch):
        from app.services.common import indexer
        monkeypatch.setattr(indexer, "_schedule_index_scan", lambda: None)
        info, _ = wh.create_hook("demo", "reindex")
        d, code = wh.test_hook(info["id"], b'{"event":"test"}')
        assert code == 200 and d["ok"] and d["test"] is True
        assert d["action"] == "reindex"
        # 测试调用不计入 hits / last_status
        row = wh.get_hook(info["id"])
        assert row["hits"] == 0
        # 日志用 test_ 前缀，payload 保留
        logs = wh.list_logs(info["id"])
        assert logs and logs[0]["status"] == "test_ok"
        assert "test" in logs[0]["payload"]

    def test_test_hook_fail_logged(self):
        info, _ = wh.create_hook("bad", "cron", task_id="missing")
        d, code = wh.test_hook(info["id"], b"{}")
        assert code != 200 and d["ok"] is False
        assert wh.list_logs(info["id"])[0]["status"] == "test_fail"
        assert wh.get_hook(info["id"])["hits"] == 0

    def test_test_hook_notfound_and_disabled(self):
        d, code = wh.test_hook("nope")
        assert code == 404 and "error" in d
        info, _ = wh.create_hook("off", "reindex")
        wh.update_hook(info["id"], enabled=False)
        d, code = wh.test_hook(info["id"])
        assert code == 400 and "停用" in d["error"]

    def test_list_logs_without_hook_id(self):
        """不带 hook_id 的分支曾把 LIMIT 参数写成整数而非元组，导致 500。"""
        info, _ = wh.create_hook("logs", "reindex")
        wh.test_hook(info["id"], b'{"event":"x"}')
        assert wh.list_logs()                       # 全量日志，不按 id 过滤
        assert wh.list_logs(limit=1)


class TestRoute:
    def test_management_flow(self, app):
        c = app.test_client()
        assert c.get("/api/hooks").get_json()["hooks"] == []
        r = c.post("/api/hooks", json={"name": "CI", "action": "cron", "task_id": "missing"})
        assert r.status_code == 200
        d = r.get_json()
        assert d["url"].endswith("/hook/" + d["token"])
        hid = d["hook"]["id"]
        assert len(c.get("/api/hooks").get_json()["hooks"]) == 1
        assert c.post("/api/hooks/update", json={"id": hid, "name": "CI2"}).get_json()["ok"]
        assert c.get("/api/hooks/actions").get_json()["actions"]
        assert c.post("/api/hooks/delete", json={"id": hid}).get_json()["ok"]

    def test_public_endpoint_bad_token(self, app):
        c = app.test_client()
        assert c.post("/hook/wrong", data=b"{}").status_code == 401

    def test_logs_route_without_id(self, app):
        """后台「调用日志」按钮：GET /api/hooks/logs（无 id）必须 200。"""
        c = app.test_client()
        r = c.get("/api/hooks/logs?limit=100")
        assert r.status_code == 200
        assert "logs" in r.get_json()

    def test_test_endpoint(self, app, monkeypatch):
        from app.services.common import indexer
        monkeypatch.setattr(indexer, "_schedule_index_scan", lambda: None)
        c = app.test_client()
        r = c.post("/api/hooks", json={"name": "demo", "action": "reindex"})
        hid = r.get_json()["hook"]["id"]
        r = c.post("/api/hooks/test", json={"id": hid, "payload": {"event": "test"}})
        assert r.status_code == 200
        assert r.get_json()["ok"] is True
        assert c.get("/api/hooks/logs?id=" + hid).get_json()["logs"][0]["status"] == "test_ok"
        assert c.post("/api/hooks/test", json={"id": "missing"}).status_code == 404

    def test_test_endpoint_bad_payload_json(self, app):
        c = app.test_client()
        r = c.post("/api/hooks", json={"name": "demo", "action": "cron", "task_id": "missing"})
        hid = r.get_json()["hook"]["id"]
        # payload 是字符串时按原样发，动作执行失败但接口不应 500
        r = c.post("/api/hooks/test", json={"id": hid, "payload": "not-json"})
        assert r.status_code in (200, 400)
