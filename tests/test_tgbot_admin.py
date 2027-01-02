"""TG Bot 动态后台管理网页：模块随功能卡片自动生成，数据与操作按 Bot 隔离。"""
import json

from app.services.ide import tgbot as tb
from app.services.ide import tgbot_admin as tba


def _node(nid, ntype, **params):
    return {"id": nid, "type": ntype, "x": 0, "y": 0, "label": ntype, "params": params}


def test_schema_modules_follow_graph_cards():
    rich = tb.create_bot({
        "name": "后台测试", "bot_type": "flow",
        "graph": {"nodes": [
            _node("n1", "trigger.command", command="/start"),
            _node("n2", "action.reply", text="hi"),
            _node("n3", "action.save_message", tag="报名"),
            _node("n4", "action.lottery"),
            _node("n5", "action.setmenu", commands="/start 开始\n/help 帮助"),
            _node("n6", "action.user_manage"),
            _node("n7", "action.group_settings"),
            _node("n8", "action.db_query"),
            _node("n9", "action.media_nav", dir_path="/tmp/nonexistent"),
            _node("n10", "action.log", text="{{text}}"),
        ], "edges": []},
    })
    schema = tba.build_schema(tb.get_bot(rich["id"]))
    keys = [m["key"] for m in schema["modules"]]
    assert keys == ["overview", "records", "messages", "users", "lotteries", "menu",
                    "media", "group", "settings", "logs", "db"]
    assert schema["stats"]["cards"] == 10
    assert schema["bot"]["has_token"] is False
    assert "token" not in schema["bot"]

    # 空画布：不生成任何业务模块
    empty = tb.create_bot({"name": "空机器人", "bot_type": "flow",
                           "graph": {"nodes": [], "edges": []}})
    es = tba.build_schema(tb.get_bot(empty["id"]))
    assert [m["key"] for m in es["modules"]] == ["overview", "settings"]
    assert tba.module_payload(tb.get_bot(empty["id"]), "records", {}) is None

    # 只放保存卡片：只多出「数据记录」
    only_save = tb.create_bot({"name": "只保存", "bot_type": "flow",
                               "graph": {"nodes": [_node("s1", "action.save_custom", tag="订单")],
                                         "edges": []}})
    os_ = tba.build_schema(tb.get_bot(only_save["id"]))
    assert [m["key"] for m in os_["modules"]] == ["overview", "records", "settings"]


def test_records_payload_delete_and_csv():
    bot = tb.create_bot({"name": "记录测试", "bot_type": "flow", "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.add_saved(bid, "user_message", "报名", "张三 报名", "1001", "张三", "zhangsan")
    tb.add_saved(bid, "custom", "订单", "=危险公式", "1001", "张三", "zhangsan")
    tb.add_saved(bid, "user_message", "报名", "推演内容", "1001", "张三", "zhangsan", dry_run=True)

    d = tba.records_payload(bid, {"limit": 10})
    assert d["total"] == 3
    assert sum(t["count"] for t in d["tags"]) == 3
    assert any(i["dry_run"] for i in d["items"])

    # 按标签与关键词筛选
    d2 = tba.records_payload(bid, {"tag": "订单"})
    assert d2["total"] == 1 and d2["items"][0]["content"] == "=危险公式"

    raw = tba.records_csv(bid)
    assert raw.startswith("\ufeff时间,类型,标签")
    assert "'=危险公式" in raw  # CSV 公式注入防护

    assert tba.clear_records(bid, "订单") == 1
    assert tba.records_payload(bid, {})["total"] == 2
    rid = tba.records_payload(bid, {})["items"][0]["id"]
    assert tba.delete_records(bid, [rid]) == 1
    assert tba.records_payload(bid, {})["total"] == 1


def test_message_detail_and_realtime_context():
    """消息详情：完整字段 + 同会话上下文 + since 实时增量，且排除系统日志。"""
    bot = tb.create_bot({"name": "消息详情测试", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    rows = [
        ("in", "你好", "100", "来自 Telegram getUpdates", 100.0),
        ("in", "别的群消息", "200", "来自 Telegram getUpdates", 100.5),
        ("out", "你好，我是机器人", "100", "节点流输出", 102.0),
        ("out", "/start 帮助", "100", "节点流输出", 103.0),
    ]
    for direction, text, chat_id, detail, ts in rows:
        tb.add_log(bid, direction, text, chat_id, detail)
    with tb._bot_tx(bid) as conn:
        for direction, text, chat_id, detail, ts in rows:
            conn.execute("UPDATE tgbot_logs SET created_at=? WHERE bot_id=? AND text=? AND chat_id=?",
                         (ts, bid, text, chat_id))

    items = tba.messages_payload(bid, {"limit": 10})["items"]
    by_text = {x["text"]: x for x in items}
    mid = by_text["你好，我是机器人"]["id"]

    d = tba.message_detail(bid, {"id": mid})
    assert d["ok"] is True and d["target_id"] == mid
    assert d["item"]["text"] == "你好，我是机器人" and d["item"]["chat_id"] == "100"
    assert "user_name" in d["item"] and "media_type" in d["item"]
    assert [x["text"] for x in d["items"]] == ["你好", "你好，我是机器人", "/start 帮助"]
    assert d["chat_id"] == "100" and d["chat_total"] == 3
    assert d["latest_ts"] == 103.0

    # 只取某时间之后的新消息（实时模拟轮询）
    live = tba.message_detail(bid, {"id": mid, "since": "102.0"})
    assert live["ok"] is True and live["live"] is True
    assert [x["text"] for x in live["items"]] == ["/start 帮助"]
    assert live["latest_ts"] == 103.0
    empty = tba.message_detail(bid, {"id": mid, "since": "103.0"})
    assert empty["ok"] is True and empty["items"] == []

    # 上下文窗口裁剪 + 会话隔离
    around = tba.message_detail(bid, {"id": mid, "before": 0, "after": 0})
    assert [x["text"] for x in around["items"]] == ["你好，我是机器人"]
    assert all(x["chat_id"] == "100" for x in d["items"])

    assert tba.message_detail(bid, {})["ok"] is False
    assert tba.message_detail(bid, {"id": "nope"})["ok"] is False
    # 系统日志（非收发消息）不能作为消息详情
    tb.add_log(bid, "log", "系统日志", "100", "节点流输出")
    log_id = [x for x in tba.logs_payload(bid, {"limit": 10})["items"] if x["text"] == "系统日志"][0]["id"]
    assert tba.message_detail(bid, {"id": log_id})["ok"] is False

    # 媒体消息：收到图片 / 视频带受控 media 地址与相册分组，发出多图保留 media_url 多行
    media_rows = [
        ("in", "[图片]", "来自 Telegram getUpdates", 104.0,
         {"media_type": "photo", "file_id": "FILE_PHOTO", "media_group_id": "G1", "message_id": "51"}),
        ("in", "合影说明", "来自 Telegram getUpdates", 104.1,
         {"media_type": "video", "file_id": "FILE_VIDEO", "thumb_file_id": "THUMB_VIDEO",
          "media_group_id": "G1", "message_id": "52"}),
        ("out", "发给你", "节点流输出", 105.0,
         {"media_type": "photo", "media_url": "https://example.com/a.jpg\nhttps://example.com/b.jpg"}),
    ]
    for direction, text, detail, ts, extra in media_rows:
        tb.add_log(bid, direction, text, "100", detail, **extra)
    with tb._bot_tx(bid) as conn:
        for direction, text, detail, ts, extra in media_rows:
            conn.execute("UPDATE tgbot_logs SET created_at=? WHERE bot_id=? AND text=? AND chat_id=?",
                         (ts, bid, text, "100"))
    items_m = tba.messages_payload(bid, {"limit": 20})["items"]
    by_m = {x["text"]: x for x in items_m}
    vid = tba.message_detail(bid, {"id": by_m["合影说明"]["id"]})
    assert vid["ok"] is True
    assert vid["item"]["has_media"] is True and vid["item"]["media_type"] == "video"
    assert vid["item"]["media_group_id"] == "G1"
    assert vid["item"]["media_src"].startswith("/api/tgbot/messages/media?bot_id=")
    assert "kind=full" in vid["item"]["media_src"]
    assert ("log_id=" + vid["item"]["id"]) in vid["item"]["media_src"]
    assert "kind=thumb" in vid["item"]["media_thumb_src"]
    img_row = [x for x in vid["items"] if x["text"] == "[图片]"][0]
    assert img_row["has_media"] is True and "kind=full" in img_row["media_src"]
    assert img_row["media_group_id"] == "G1"
    outr = tba.message_detail(bid, {"id": by_m["发给你"]["id"]})
    assert outr["item"]["has_media"] is True
    assert outr["item"]["media_src"] == "https://example.com/a.jpg\nhttps://example.com/b.jpg"
    assert outr["item"]["media_thumb_src"] == outr["item"]["media_src"]
    # 纯文本消息不返回媒体地址
    plain = tba.message_detail(bid, {"id": by_m["你好"]["id"]})
    assert plain["item"]["has_media"] is False and "media_src" not in plain["item"]


def test_user_private_chat_and_send_message(monkeypatch):
    """用户管理：单用户私聊对话（仅私聊、排除群聊/他人/系统日志）+ 以 Bot 身份手动发消息。"""
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp

    bot = tb.create_bot({"name": "用户私聊测试", "bot_type": "flow", "token": "123456:ABCDEF",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.record_bot_user(bid, {"user_id": "100", "first_name": "张三", "username": "zs",
                             "chat_id": "100", "chat_type": "private"}, "/start", "开始")
    rows = [
        ("in", "你好", "100", "来自 Telegram getUpdates", 100.0),
        ("out", "你好，我是机器人", "100", "节点流输出", 101.0),
        ("in", "别人的私聊", "200", "来自 Telegram getUpdates", 102.0),
        ("in", "群里发言", "-100999", "来自 Telegram getUpdates", 103.0),
        ("log", "系统日志", "100", "节点流输出", 104.0),
    ]
    for direction, text, chat_id, detail, ts in rows:
        tb.add_log(bid, direction, text, chat_id, detail)
    with tb._bot_tx(bid) as conn:
        for direction, text, chat_id, detail, ts in rows:
            conn.execute("UPDATE tgbot_logs SET created_at=? WHERE bot_id=? AND text=? AND chat_id=?",
                         (ts, bid, text, chat_id))

    d = tba.user_chat(bid, {"user_id": "100"})
    assert d["ok"] is True and "live" not in d
    assert [x["text"] for x in d["items"]] == ["你好", "你好，我是机器人"]
    assert all(x["chat_id"] == "100" for x in d["items"])
    assert d["total"] == 2 and d["latest_ts"] == 101.0
    assert d["user"]["first_name"] == "张三" and d["user"]["username"] == "zs"
    # 未登记用户也能读取（资料字段缺省）
    other = tba.user_chat(bid, {"user_id": "999"})
    assert other["ok"] is True and other["items"] == [] and other["user"]["user_id"] == "999"
    assert tba.user_chat(bid, {})["ok"] is False

    live = tba.user_chat(bid, {"user_id": "100", "since": "100.0"})
    assert live["ok"] is True and live["live"] is True
    assert [x["text"] for x in live["items"]] == ["你好，我是机器人"]
    assert live["latest_ts"] == 101.0
    empty = tba.user_chat(bid, {"user_id": "100", "since": "101.0"})
    assert empty["ok"] is True and empty["items"] == [] and empty["latest_ts"] == 101.0

    # 发送校验
    assert tba.send_user_message(bid, {"user_id": "100", "text": "  "})["ok"] is False
    assert tba.send_user_message(bid, {"user_id": "abc", "text": "hi"})["ok"] is False
    assert tba.send_user_message(bid, {"text": "hi"})["ok"] is False
    assert tba.send_user_message(bid, {"user_id": "100", "text": "x" * 4000})["ok"] is False
    no_tok = tb.create_bot({"name": "无 Token", "bot_type": "flow", "graph": {"nodes": [], "edges": []}})
    nt = tba.send_user_message(no_tok["id"], {"user_id": "100", "text": "hi"})
    assert nt["ok"] is False and "Token" in nt["error"]

    calls = []

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append((method, dict(payload or {})))
        return {"ok": True, "result": {"message_id": 777}}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    sent = tba.send_user_message(bid, {"user_id": "100", "text": "后台发消息"})
    assert sent["ok"] is True and sent["message_id"] == 777
    assert sent["item"]["text"] == "后台发消息" and sent["item"]["direction"] == "out"
    assert sent["item"]["chat_id"] == "100"
    assert calls == [("sendMessage", {"chat_id": "100", "text": "后台发消息"})]
    after = tba.user_chat(bid, {"user_id": "100"})
    assert [x["text"] for x in after["items"]][-1] == "后台发消息"
    assert after["latest_ts"] > 101.0
    assert after["total"] == 3
    # 其它用户的私聊记录不受影响，群聊 / 系统日志不会混入
    o200 = tba.user_chat(bid, {"user_id": "200"})
    assert o200["total"] == 1 and o200["items"][0]["text"] == "别人的私聊"

    # Telegram 返回失败：透传错误并提示仅能私聊已开始对话的用户，不写日志
    monkeypatch.setattr(tb, "call_api",
                        lambda *a, **kw: {"ok": False, "error": "Forbidden: bot was blocked by the user"})
    bad = tba.send_user_message(bid, {"user_id": "100", "text": "发不出去"})
    assert bad["ok"] is False and "blocked" in bad["error"] and "仅能私聊" in bad["error"]
    assert tba.user_chat(bid, {"user_id": "100"})["total"] == 3

    # 路由层
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    rc = client.get("/api/tgbot/admin/%s/users/chat?user_id=100" % bid)
    rcd = rc.get_json()
    assert rc.status_code == 200 and rcd["ok"] is True and rcd["total"] == 3
    assert client.get("/api/tgbot/admin/%s/users/chat" % bid).get_json()["ok"] is False
    assert client.get("/api/tgbot/admin/not-exist/users/chat?user_id=100").status_code == 404
    monkeypatch.setattr(tb, "call_api", fake_call_api)
    rm = client.post("/api/tgbot/admin/%s/users/message" % bid,
                     json={"user_id": "100", "text": "路由发送"})
    rmd = rm.get_json()
    assert rm.status_code == 200 and rmd["ok"] is True and rmd["item"]["text"] == "路由发送"
    assert client.post("/api/tgbot/admin/%s/users/message" % bid, json={}).get_json()["ok"] is False
    assert client.post("/api/tgbot/admin/not-exist/users/message", json={}).status_code == 404

    html_src = open("app/templates/tgbot/admin.html", encoding="utf-8").read()
    for marker in ("function openUserChat", 'data-act="user-chat"', "/users/chat",
                   "/users/message", "function ucSend", "uc-input-wrap",
                   "function closeUserChat"):
        assert marker in html_src, marker


def test_admin_settings_payload_and_save(monkeypatch):
    """Bot 设置：返回连接/代理字段并可保存（名称 / Token / API / 代理 / 描述 / 启用）。"""
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp

    bot = tb.create_bot({"name": "设置测试", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    d = tba.settings_payload(tb.get_bot(bid))
    assert d["ok"] is True and d["bot"]["name"] == "设置测试"
    assert d["bot"]["api_base"] == "https://api.telegram.org"
    assert d["bot"]["proxy"] == "" and d["bot"]["has_token"] is False
    assert "last_error" in d["bot"] and "worker_running" in d["bot"]

    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    assert client.post("/api/tgbot/admin/not-exist/settings/save", json={}).status_code == 404

    r = client.post("/api/tgbot/admin/%s/settings/save" % bid, json={
        "name": "新名称", "description": "测试说明",
        "api_base": "https://api.example.com", "proxy": "http://127.0.0.1:7890",
        "token": "", "enabled": False})
    rd = r.get_json()
    assert r.status_code == 200 and rd["ok"] is True
    assert rd["bot"]["name"] == "新名称" and rd["bot"]["description"] == "测试说明"
    assert rd["bot"]["api_base"] == "https://api.example.com"
    assert rd["bot"]["proxy"] == "http://127.0.0.1:7890"
    assert rd["bot"]["enabled"] is False
    assert tb.get_bot(bid)["proxy"] == "http://127.0.0.1:7890"

    # 保存 Token（不暴露明文）与留空不修改 Token
    r2 = client.post("/api/tgbot/admin/%s/settings/save" % bid, json={
        "token": "9266811778:AAFAKE", "enabled": False}).get_json()
    assert r2["ok"] is True and r2["bot"]["has_token"] is True
    assert "9266811778:AAFAKE" not in json.dumps(r2, ensure_ascii=False)
    assert tba.settings_payload(tb.get_bot(bid))["bot"]["self_user_id"] == "9266811778"
    r3 = client.post("/api/tgbot/admin/%s/settings/save" % bid, json={
        "token": "", "proxy": "socks5://127.0.0.1:1080", "enabled": False}).get_json()
    assert r3["ok"] is True and r3["bot"]["has_token"] is True
    assert r3["bot"]["proxy"] == "socks5://127.0.0.1:1080"
    assert tba.settings_payload(tb.get_bot(bid))["bot"]["self_user_id"] == "9266811778"

    # 重启轮询：清掉旧的失败标记（避免测试里真正连 Telegram）
    monkeypatch.setattr(tb, "call_api", lambda *a, **kw: {"ok": True, "result": []})
    rec = client.post("/api/tgbot/admin/%s/settings/reconnect" % bid, json={})
    assert rec.status_code == 200 and rec.get_json()["ok"] is True
    assert rec.get_json()["bot"]["last_error"] == ""
    assert client.post("/api/tgbot/admin/not-exist/settings/reconnect", json={}).status_code == 404
    tb.stop_all()

    html_src = open("app/templates/tgbot/admin.html", encoding="utf-8").read()
    for marker in ("settings-grid", "setProxy", "setApiBase", "setToken", "setEnabled",
                   'data-act="settings-save"', 'data-act="settings-verify"', "/settings/save",
                   "setVerifyResult", "verify-res testing", "测试中…",
                   "settings-status", "settings-reconnect", "/settings/reconnect",
                   "getUpdates 轮询异常", "重启轮询"):
        assert marker in html_src, marker


def test_bot_self_user_has_no_private_chat():
    """机器人自己（Token 里的数字 ID）在用户列表里不显示私聊按钮，也不允许以 Bot 身份给自己发消息。"""
    bot = tb.create_bot({"name": "自身识别测试", "bot_type": "flow",
                         "token": "9266811778:AAFAKE",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    assert tb.bot_self_id(tb.get_bot(bid, include_token=True)) == "9266811778"
    assert tb.bot_self_id(tb.get_bot(bid)) == "9266811778"
    schema = tba.build_schema(tb.get_bot(bid))
    assert schema["bot"]["self_user_id"] == "9266811778"

    bad = tba.send_user_message(bid, {"user_id": "9266811778", "text": "发给自己"})
    assert bad["ok"] is False and "机器人自己" in bad["error"]

    html_src = open("app/templates/tgbot/admin.html", encoding="utf-8").read()
    for marker in ("selfUid", "isSelf", "机器人自己", "schema.bot.self_user_id"):
        assert marker in html_src, marker


def test_lottery_payload_and_admin_draw():
    bot = tb.create_bot({"name": "抽奖测试", "bot_type": "flow",
                         "graph": {"nodes": [_node("l1", "action.lottery")], "edges": []}})
    bid = bot["id"]
    k = "lot|%s|0" % bid
    tb._lot_session_save(
        bid, k, chat_id="100", node_id="l1", tag="0", title="测试抽奖", status="open",
        draw_at=0, target_count=0,
        params={"mode": "随机抽取", "count": 1, "title": "测试抽奖", "save_as": "lottery"},
        state={"participants": [{"id": "1", "name": "张三", "w": 1, "n": 1},
                               {"id": "2", "name": "李四", "w": 1, "n": 1}], "winners": []},
        created_at=0, drawn_at=0)

    d = tba.lotteries_payload(bid, {})
    assert d["open_count"] == 1
    assert d["items"][0]["participant_count"] == 2

    res = tba.draw_lottery(bid, k)
    assert res["ok"] is True and len(res["winners"]) == 1
    d2 = tba.lotteries_payload(bid, {})
    assert d2["open_count"] == 0
    assert d2["items"][0]["status"] == "drawn"
    # 已开奖活动不能重复开奖
    again = tba.draw_lottery(bid, k)
    assert again["ok"] is False
    # 侧边导航「抽奖活动」始终显示活动数量（含已开奖）
    sch = tba.build_schema(tb.get_bot(bid))
    lot_mod = [m for m in sch["modules"] if m["key"] == "lotteries"][0]
    assert lot_mod["badge"] == 1


def test_lottery_publish_from_admin(monkeypatch):
    bot = tb.create_bot({"name": "发布测试", "bot_type": "flow",
                         "graph": {"nodes": [
                             _node("l1", "action.lottery", flow="发起抽奖", title="群抽奖",
                                   desc="奖品", join_mode="点击按钮参与",
                                   draw_trigger="手动开奖", admin_only_draw="是",
                                   allow_rejoin="否", mode="随机抽取", count="2",
                                   target_count="5", save_as="lottery"),
                             _node("s1", "action.lottery_setup", title="设置抽奖"),
                         ], "edges": []}})
    bid = bot["id"]

    d = tba.lotteries_payload(bid, {})
    assert [n["node_id"] for n in d["nodes"]] == ["l1", "s1"]
    assert d["nodes"][0]["params"]["title"] == "群抽奖"
    assert d["nodes"][1]["flow"] == "发起抽奖"
    assert d["has_token"] is False
    assert "随机数字" not in d["options"]["mode"]

    # 无 Token：给出明确提示且不创建活动
    res = tba.publish_lottery(bid, {"node_id": "l1", "chat_id": "-1001234567890"})
    assert res["ok"] is False and "Token" in res["error"]
    assert tb._lot_sessions(bid, open_only=False) == []

    tb.update_bot(bid, {"token": "123456:ABCDEF"})
    tb.set_bot_admin(bid, "9001", "管理员")
    calls = []

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append({"method": method, "payload": payload or {}})
        cid = str((payload or {}).get("chat_id"))
        return {"ok": True, "result": {"message_id": 8801 if cid.startswith("-") else 9901}}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    # 参数校验
    assert tba.publish_lottery(bid, {"node_id": "nope", "chat_id": "-1001"})["ok"] is False
    assert tba.publish_lottery(bid, {"node_id": "l1", "chat_id": "abc"})["ok"] is False
    assert tba.publish_lottery(bid, {"node_id": "l1", "chat_id": ""})["ok"] is False

    res = tba.publish_lottery(bid, {"node_id": "l1", "chat_id": "-1001234567890",
                                    "title": "后台发布抽奖",
                                    "prizes": [{"name": "一等奖", "value": "100元", "qty": 1},
                                               {"name": "二等奖", "value": "50元", "qty": 2}]})
    assert res["ok"] is True and res["message_id"] == 8801 and res["admin_sent"] == 1
    k = tb._lottery_session_key("l1", "-1001234567890", "0")
    assert res["k"] == k
    row = tb._lot_session_get(bid, k)
    assert row["status"] == "open" and row["title"] == "后台发布抽奖"
    params = json.loads(row["params"])
    assert params["prizes"] == [{"name": "一等奖", "value": "100元", "qty": 1},
                                {"name": "二等奖", "value": "50元", "qty": 2}]
    state = json.loads(row["state"])
    assert state["announce_msg_id"] == 8801
    # 群公告 + 管理员私聊管理卡
    assert len(calls) == 2
    assert calls[0]["payload"]["chat_id"] == "-1001234567890"
    ann_text = calls[0]["payload"]["text"]
    assert "一等奖 ×1（价值 100元）" in ann_text and "二等奖 ×2（价值 50元）" in ann_text
    kb0 = calls[0]["payload"]["reply_markup"]["inline_keyboard"]
    assert any(b["callback_data"] == "lot:l1:0:join" for r in kb0 for b in r)
    assert all(":draw" not in b["callback_data"] for r in kb0 for b in r)
    assert calls[1]["payload"]["chat_id"] == "9001"
    admin_kb = calls[1]["payload"]["reply_markup"]["inline_keyboard"]
    assert any(b["callback_data"] == "lot:l1:0:draw:-1001234567890" for r in admin_kb for b in r)

    # 进行中的同名活动不可重复发布
    again = tba.publish_lottery(bid, {"node_id": "l1", "chat_id": "-1001234567890"})
    assert again["ok"] is False and "进行中" in again["error"]

    # 公告发送失败时回滚会话
    monkeypatch.setattr(tb, "call_api", lambda *a, **kw: {"ok": False, "error": "chat not found"})
    res2 = tba.publish_lottery(bid, {"node_id": "l1", "chat_id": "-100999",
                                     "session_tag": "second"})
    assert res2["ok"] is False and "发送失败" in res2["error"]
    assert tb._lot_session_get(bid, tb._lottery_session_key("l1", "-100999", "second")) is None

    # 按名单参与：自动写入初始名单，且不改动已有活动
    monkeypatch.setattr(tb, "call_api", fake_call_api)
    res3 = tba.publish_lottery(bid, {"node_id": "l1", "chat_id": "-1001234567890",
                                     "session_tag": "team", "join_mode": "按名单参与",
                                     "participants": "张三\n李四:3", "mode": "权重抽取"})
    assert res3["ok"] is True
    row3 = tb._lot_session_get(bid, tb._lottery_session_key("l1", "-1001234567890", "team"))
    st3 = json.loads(row3["state"])
    assert len(st3["participants"]) == 2
    assert any(p["w"] == 3 for p in st3["participants"])

    # 奖项配置解析：文本行 / 列表均可，并随活动列表返回
    assert tb._lottery_prizes("一等奖,100元,1\n二等奖|50元|2") == [
        {"name": "一等奖", "value": "100元", "qty": 1},
        {"name": "二等奖", "value": "50元", "qty": 2},
    ]
    d2 = tba.lotteries_payload(bid, {})
    hit = [x for x in d2["items"] if x["k"] == k][0]
    assert len(hit["prizes"]) == 2 and hit["prizes"][1]["name"] == "二等奖"


def test_lottery_settings_edit_and_delete(monkeypatch):
    """后台保存抽奖卡片默认、修改进行中活动（保留/重建报名并同步公告）、删除活动。"""
    bot = tb.create_bot({"name": "抽奖编辑测试", "bot_type": "flow",
                         "graph": {"nodes": [
                             _node("l1", "action.lottery", flow="发起抽奖", title="卡片抽奖",
                                   join_mode="点击按钮参与", draw_trigger="手动开奖",
                                   admin_only_draw="是", allow_rejoin="否", mode="随机抽取",
                                   count="1", save_as="lottery"),
                             _node("s1", "action.lottery_setup", title="设置抽奖"),
                         ], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:EDITTOKEN"})
    tb.set_bot_admin(bid, "9001", "管理员")

    # --- 保存为卡片默认设置 ---
    sv = tba.save_lottery_settings(bid, {
        "node_id": "l1", "title": "卡片新标题", "desc": "默认说明",
        "join_mode": "按名单参与", "mode": "权重抽取", "shuffle": "是",
        "participants": "张三:2\n李四", "count": "3", "draw_trigger": "手动开奖",
        "draw_time": "", "prizes": [{"name": "一等奖", "value": "200元", "qty": 3}],
    })
    assert sv["ok"] is True and sv["node_id"] == "l1"
    for kk in ("title", "join_mode", "participants", "shuffle", "prizes"):
        assert kk in sv["saved"], kk
    node = [n for n in tb.get_bot(bid)["graph"]["nodes"] if n["id"] == "l1"][0]
    np_ = node["params"]
    assert np_["title"] == "卡片新标题" and np_["desc"] == "默认说明"
    assert np_["join_mode"] == "按名单参与" and np_["participants"] == "张三:2\n李四"
    assert np_["shuffle"] == "是" and np_["prizes"] == "一等奖,200元,3"
    d = tba.lotteries_payload(bid, {})
    n1 = [x for x in d["nodes"] if x["node_id"] == "l1"][0]
    assert n1["params"]["title"] == "卡片新标题"
    assert n1["params"]["prizes"] == "一等奖,200元,3"

    # 非法 / 缺失节点
    assert tba.save_lottery_settings(bid, {"node_id": "nope", "title": "x"})["ok"] is False
    assert tba.save_lottery_settings(bid, {"title": "x"})["ok"] is False
    assert tba.save_lottery_settings("not-exist", {"node_id": "l1"})["ok"] is False
    # 空表单没有可保存内容
    assert tba.save_lottery_settings(bid, {"node_id": "l1"})["ok"] is False

    # --- 发布一场活动用于修改 ---
    calls = []

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append({"method": method, "payload": payload or {}})
        return {"ok": True, "result": {"message_id": 8811}}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    pub = tba.publish_lottery(bid, {
        "node_id": "l1", "chat_id": "-1001234567890", "session_tag": "m1",
        "title": "活动A", "join_mode": "按名单参与", "mode": "权重抽取",
        "participants": "张三:2\n李四", "draw_trigger": "手动开奖", "draw_time": "",
        "prizes": [{"name": "一等奖", "value": "100元", "qty": 1}],
    })
    assert pub["ok"] is True
    k = pub["k"]
    row = tb._lot_session_get(bid, k)
    st = json.loads(row["state"])
    assert [p["name"] for p in st["participants"]] == ["张三", "李四"]
    # 模拟已有 Telegram 用户报名
    st["participants"].append({"id": "555", "name": "王五", "w": 1, "n": 1})
    tb._lot_session_save(
        bid, k, chat_id=row["chat_id"], node_id=row["node_id"], tag=row["tag"],
        title=row["title"], status="open", draw_at=row["draw_at"],
        target_count=row["target_count"], params=json.loads(row["params"]),
        state=st, created_at=row["created_at"], drawn_at=0)

    calls.clear()
    up = tba.update_lottery(bid, {
        "k": k, "title": "活动A改名", "desc": "新说明", "count": "3",
        "prizes": [{"name": "大奖", "value": "888元", "qty": 3}],
        "join_mode": "按名单参与", "participants": "张三:2\n李四\n赵六",
        "mode": "权重抽取", "shuffle": "是", "draw_trigger": "手动开奖",
        "draw_time": "", "session_tag": "should-be-ignored",
    })
    assert up["ok"] is True and up["title"] == "活动A改名"
    assert up["announce_updated"] is True and "已同步更新" in up["message"]
    row2 = tb._lot_session_get(bid, k)
    assert row2["title"] == "活动A改名" and row2["status"] == "open"
    assert row2["tag"] == "m1"  # 活动标识不可通过编辑修改
    params2 = json.loads(row2["params"])
    assert params2["title"] == "活动A改名" and params2["desc"] == "新说明"
    assert params2["count"] == 3 and params2["shuffle"] is True
    assert params2["tag"] == "m1"
    assert params2["prizes"] == [{"name": "大奖", "value": "888元", "qty": 3}]
    st2 = json.loads(row2["state"])
    assert [p["name"] for p in st2["participants"]] == ["张三", "李四", "赵六"]
    assert [p["w"] for p in st2["participants"]] == [2.0, 1.0, 1.0]
    # 同步群公告：editMessageText
    edits = [c for c in calls if c["method"] == "editMessageText"]
    assert len(edits) == 1
    assert edits[0]["payload"]["message_id"] == 8811
    assert edits[0]["payload"]["chat_id"] == "-1001234567890"
    assert "活动A改名" in edits[0]["payload"]["text"]
    assert "大奖 ×3" in edits[0]["payload"]["text"]

    # 公告同步失败不阻断保存
    monkeypatch.setattr(tb, "call_api", lambda *a, **kw: {"ok": False, "error": "message to edit not found"})
    up2 = tba.update_lottery(bid, {"k": k, "title": "活动A改名2", "join_mode": "按名单参与",
                                   "participants": "张三:2\n李四\n赵六", "mode": "权重抽取",
                                   "draw_trigger": "手动开奖"})
    assert up2["ok"] is True and up2["announce_updated"] is False
    assert "同步失败" in up2["message"]
    assert tb._lot_session_get(bid, k)["title"] == "活动A改名2"

    # 从按名单参与切换为点击按钮参与：无 ID 的预设条目被移除
    up3 = tba.update_lottery(bid, {"k": k, "title": "按钮活动", "join_mode": "点击按钮参与",
                                   "draw_trigger": "手动开奖"})
    assert up3["ok"] is True
    st3 = json.loads(tb._lot_session_get(bid, k)["state"])
    assert st3["participants"] == []

    # 已开奖 / 不存在活动不可修改
    tb._lot_session_save(
        bid, "lot|drawn|1|0", chat_id="1", node_id="l1", tag="0", title="已开奖活动",
        status="drawn", draw_at=0, target_count=0, params={"title": "已开奖活动"}, state={},
        created_at=0, drawn_at=1)
    bad = tba.update_lottery(bid, {"k": "lot|drawn|1|0", "title": "x"})
    assert bad["ok"] is False and "已开奖" in bad["error"]
    assert tba.update_lottery(bid, {"k": "missing"})["ok"] is False

    # --- 删除活动 ---
    before = tba.lotteries_payload(bid, {})["total"]
    dl = tba.delete_lottery(bid, k)
    assert dl["ok"] is True and "按钮活动" in dl["message"]
    assert tb._lot_session_get(bid, k) is None
    after = tba.lotteries_payload(bid, {})["total"]
    assert after == before - 1
    assert tba.delete_lottery(bid, k)["ok"] is False
    assert tba.delete_lottery(bid, "")["ok"] is False
    assert tba.delete_lottery("not-exist", k)["ok"] is False
    # 已开奖活动同样可删除
    assert tba.delete_lottery(bid, "lot|drawn|1|0")["ok"] is True


def test_admin_page_and_api_routes():
    """页面路由与模块接口可正常渲染（用最小 Flask 应用挂载 tgbot 蓝图，跳过登录中间件）。"""
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp

    bot = tb.create_bot({"name": "后台页面测试", "bot_type": "flow",
                         "graph": {"nodes": [_node("s1", "action.save_message", tag="留言"),
                                             _node("t1", "trigger.message")],
                                   "edges": []}})
    tb.add_saved(bot["id"], "user_message", "留言", "你好", "1001", "小明", "xm")
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()

    r = client.get("/tgbot-admin")
    assert r.status_code == 200 and "Bot 管理后台" in r.get_data(as_text=True)
    r2 = client.get("/tgbot-admin/" + bot["id"])
    assert r2.status_code == 200
    body = r2.get_data(as_text=True)
    assert "后台页面测试" in body and "__TGB_ADMIN__" in body
    for cur in ("当前群名称", "当前群简介", "当前邀请链接", "当前全员禁言", "当前置顶消息"):
        assert cur in body, cur
    assert client.get("/tgbot-admin/not-exist").status_code == 404

    d = client.get("/api/tgbot/admin/%s/schema" % bot["id"]).get_json()
    assert d["ok"] and [m["key"] for m in d["modules"]] == ["overview", "records", "messages", "settings"]
    rec = client.get("/api/tgbot/admin/%s/module/records" % bot["id"]).get_json()
    assert rec["ok"] and rec["total"] == 1 and rec["items"][0]["content"] == "你好"
    st = client.get("/api/tgbot/admin/%s/module/settings" % bot["id"]).get_json()
    assert st["ok"] and isinstance(st["admins"], list) and isinstance(st["blocks"], list)
    html_src = open("app/templates/tgbot/admin.html", encoding="utf-8").read()
    assert "function renderSettings" in html_src and "settings: renderSettings" in html_src
    assert "Bot 设置" in html_src and "全局管理员" in html_src and "黑名单" in html_src
    gs = html_src.index("function renderGroup")
    ge = html_src.index("function dbState", gs)
    assert '<div class="panel"' not in html_src[gs:ge]
    csv_resp = client.get("/api/tgbot/admin/%s/records.csv" % bot["id"])
    assert csv_resp.status_code == 200 and "text/csv" in csv_resp.content_type
    del_resp = client.post("/api/tgbot/admin/%s/records/delete" % bot["id"],
                           json={"ids": [rec["items"][0]["id"]]}).get_json()
    assert del_resp["ok"] and del_resp["deleted"] == 1
    # 未生成的模块返回 404
    assert client.get("/api/tgbot/admin/%s/module/lotteries" % bot["id"]).status_code == 404
    # 发布接口存在并按服务层结果返回错误
    pub = client.post("/api/tgbot/admin/%s/lotteries/publish" % bot["id"],
                      json={"node_id": "x", "chat_id": "1"}).get_json()
    assert pub["ok"] is False and "卡片" in pub["error"]
    # 抽奖设置保存 / 修改 / 删除接口
    svr = client.post("/api/tgbot/admin/%s/lotteries/settings/save" % bot["id"],
                      json={}).get_json()
    assert svr["ok"] is False and "卡片" in svr["error"]
    upr = client.post("/api/tgbot/admin/%s/lotteries/update" % bot["id"],
                      json={"k": "missing"}).get_json()
    assert upr["ok"] is False and "不存在" in upr["error"]
    dlr = client.post("/api/tgbot/admin/%s/lotteries/delete" % bot["id"],
                      json={"k": "missing"}).get_json()
    assert dlr["ok"] is False and "不存在" in dlr["error"]
    assert client.post("/api/tgbot/admin/%s/lotteries/delete" % bot["id"],
                       json={}).get_json()["ok"] is False
    for path in ("lotteries/settings/save", "lotteries/update", "lotteries/delete"):
        assert client.post("/api/tgbot/admin/not-exist/" + path, json={}).status_code == 404
    # 后台抽奖模块新增操作入口与字段
    for marker in ('data-act="lot-edit"', 'data-act="lot-del"', 'data-act="lot-save-node"',
                   'data-act="lot-update"', 'id="lotParticipants"', 'id="lotShuffle"',
                   'id="lotUpdateBtn"', 'id="lotPublishBtn"', 'lot-pub-btns'):
        assert marker in html_src, marker
    for path in ("/lotteries/settings/save", "/lotteries/update", "/lotteries/delete"):
        assert path in html_src, path
    # 消息详情 + 实时模拟悬浮框接口与页面入口
    md_miss = client.get("/api/tgbot/admin/%s/messages/detail" % bot["id"]).get_json()
    assert md_miss["ok"] is False and "标识" in md_miss["error"]
    md_bad = client.get("/api/tgbot/admin/%s/messages/detail?id=nope" % bot["id"]).get_json()
    assert md_bad["ok"] is False and "不存在" in md_bad["error"]
    assert client.get("/api/tgbot/admin/not-exist/messages/detail?id=x").status_code == 404
    for marker in ("function openMsgDetail", 'data-act="msg-open"', "消息详情",
                   "实时模拟消息显示", "/messages/detail", "function msgSimReplay",
                   "tr.msg-row", "function msgMediaItems", "function msgGroupVisual",
                   "msg-sim-media-grid", "has-media", "msg-det-media", "data-md-ids"):
        assert marker in html_src, marker
    # 群组 / 频道列表与群管理操作接口
    grp = client.get("/api/tgbot/admin/%s/groups/chats" % bot["id"]).get_json()
    assert grp["ok"] is True and grp["has_token"] is False
    gop = client.post("/api/tgbot/admin/%s/groups/op" % bot["id"],
                      json={"chat_id": "-1001234567890", "action": "rename", "title": "x"}).get_json()
    assert gop["ok"] is False and "Token" in gop["error"]
    assert client.get("/api/tgbot/admin/not-exist/groups/chats").status_code == 404
    assert client.post("/api/tgbot/admin/not-exist/groups/op", json={}).status_code == 404


def test_group_chats_and_manage_ops(monkeypatch):
    """群组 / 频道发现、身份查询与群管理操作的参数与错误处理。"""
    bot = tb.create_bot({
        "name": "群管理测试", "bot_type": "flow",
        "graph": {"nodes": [
            _node("g1", "action.group_settings", chat_id="-1001234567890"),
            _node("g2", "action.group_settings", allowed_chats="-100222, -100333"),
        ], "edges": []},
    })
    bid = bot["id"]

    # 无 Token：仍列出发现的群，但每项给出明确提示，管理操作被拒绝
    d0 = tba.group_chats(bid)
    assert d0["ok"] is True and d0["has_token"] is False
    assert {c["chat_id"] for c in d0["chats"]} == {"-1001234567890", "-100222", "-100333"}
    assert all("Token" in c["error"] for c in d0["chats"])
    no_tok = tba.manage_group(bid, {"chat_id": "-1001234567890", "action": "rename", "title": "x"})
    assert no_tok["ok"] is False and "Token" in no_tok["error"]

    tb.update_bot(bid, {"token": "123456:TESTTOKEN"})
    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append({"method": method, "payload": payload or {}})
        p = payload or {}
        if method == "getMe":
            return {"ok": True, "result": {"id": 999}}
        if method == "getChat":
            cid = p.get("chat_id")
            if cid == -100333:
                return {"ok": False, "error": "Bad Request: chat not found"}
            if cid == -1001234567890:
                return {"ok": True, "result": {
                    "id": cid, "title": "测试群", "type": "supergroup",
                    "description": "这是当前群简介",
                    "pinned_message": {"message_id": 77, "text": "当前置顶内容"},
                    "permissions": {"can_send_messages": False},
                    "invite_link": "https://t.me/+current"}}
            return {"ok": True, "result": {"id": cid, "title": "测试频道", "type": "channel",
                                           "username": "testchan"}}
        if method == "getChatMember":
            if p.get("chat_id") == -100222:
                return {"ok": True, "result": {"status": "member"}}
            return {"ok": True, "result": {"status": "administrator", "can_manage_chat": True,
                                           "can_restrict_members": True}}
        if method == "getChatAdministrators":
            return {"ok": True, "result": [
                {"user": {"id": 1, "first_name": "张三", "username": "zs"}, "status": "creator"},
                {"user": {"id": 2, "first_name": "李四"}, "status": "administrator", "custom_title": "值班"},
            ]}
        if method == "exportChatInviteLink":
            return {"ok": True, "result": "https://t.me/+abc"}
        if method == "sendMessage":
            return {"ok": True, "result": {"message_id": 55}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)

    d1 = tba.group_chats(bid)
    assert d1["ok"] is True and d1["has_token"] is True
    by = {c["chat_id"]: c for c in d1["chats"]}
    main = by["-1001234567890"]
    assert main["title"] == "测试群" and main["type_label"] == "超级群"
    assert main["description"] == "这是当前群简介"
    assert main["pinned_message_id"] == "77" and main["pinned_text"] == "当前置顶内容"
    assert main["muted_all"] is True
    assert main["invite_link"] == "https://t.me/+current"
    assert main["bot_is_admin"] is True and "管理员" in main["bot_role"]
    assert "管理群" in main["permissions"] and "禁言成员" in main["permissions"]
    assert by["-100222"]["bot_status"] == "member" and by["-100222"]["bot_role"] == "成员"
    assert by["-100333"]["bot_status"] == "left" and "不在" in by["-100333"]["bot_role"]

    # 改名 / 改简介（支持 @频道用户名）
    r = tba.manage_group(bid, {"chat_id": "-1001234567890", "action": "rename", "title": "新群名"})
    assert r["ok"] is True and calls[-1]["method"] == "setChatTitle"
    assert calls[-1]["payload"] == {"chat_id": -1001234567890, "title": "新群名"}
    r = tba.manage_group(bid, {"chat_id": "@testchan", "action": "desc", "description": "简介"})
    assert r["ok"] is True and calls[-1]["method"] == "setChatDescription"
    assert calls[-1]["payload"]["chat_id"] == "@testchan"
    assert tba.manage_group(bid, {"chat_id": "-100222", "action": "rename", "title": ""})["ok"] is False

    # 邀请链接 / 全员禁言 / 管理员列表
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "invite"})
    assert r["ok"] is True and r["link"] == "https://t.me/+abc"
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "mute_all"})
    assert r["ok"] is True and calls[-1]["method"] == "setChatPermissions"
    assert calls[-1]["payload"]["permissions"] == {"can_send_messages": False}
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "unmute_all"})
    assert r["ok"] is True and calls[-1]["payload"]["permissions"]["can_send_messages"] is True
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "admins"})
    assert r["ok"] is True and len(r["admins"]) == 2
    assert r["admins"][0]["status_label"] == "群主" and r["admins"][1]["custom_title"] == "值班"

    # 置顶 / 取消置顶 / 发消息
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "pin", "message_id": "88", "silent": True})
    assert r["ok"] is True and calls[-1]["payload"]["message_id"] == 88
    assert calls[-1]["payload"]["disable_notification"] is True
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "unpin", "message_id": "88"})
    assert r["ok"] is True and calls[-1]["method"] == "unpinChatMessage"
    assert tba.manage_group(bid, {"chat_id": "-100222", "action": "pin", "message_id": "abc"})["ok"] is False
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "send", "text": "公告"})
    assert r["ok"] is True and r["message_id"] == 55 and calls[-1]["payload"]["text"] == "公告"

    # 成员管理：禁言 / 移出 / 设为管理员 / 取消管理员 / 非法参数
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "member",
                               "user_id": "7", "op": "禁言", "minutes": "5"})
    assert r["ok"] is True and calls[-1]["method"] == "restrictChatMember"
    assert calls[-1]["payload"]["until_date"] > 0
    assert calls[-1]["payload"]["permissions"] == {"can_send_messages": False}
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "member", "user_id": "7", "op": "移出群聊"})
    assert r["ok"] is True and calls[-2]["method"] == "banChatMember" and calls[-1]["method"] == "unbanChatMember"
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "member",
                               "user_id": "7", "op": "设为管理员"})
    assert r["ok"] is True and calls[-1]["method"] == "promoteChatMember"
    assert calls[-1]["payload"]["can_manage_chat"] is True
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "member",
                               "user_id": "7", "op": "取消管理员"})
    assert r["ok"] is True and calls[-1]["payload"]["can_manage_chat"] is False
    assert tba.manage_group(bid, {"chat_id": "-100222", "action": "member",
                                  "user_id": "abc", "op": "禁言"})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "-100222", "action": "member",
                                  "user_id": "7", "op": "未知"})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "", "action": "rename", "title": "x"})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "-100222", "action": "unknown"})["ok"] is False

    # Telegram 返回失败时原样带出错误
    monkeypatch.setattr(tb, "call_api",
                        lambda *a, **kw: {"ok": False, "error": "Forbidden: not enough rights"})
    bad = tba.manage_group(bid, {"chat_id": "-100222", "action": "rename", "title": "新群名"})
    assert bad["ok"] is False and "修改群名称失败" in bad["error"] and "not enough rights" in bad["error"]
    # 操作日志记录到 Bot 独立库
    logs = tb.list_logs(bid, 50)
    items = logs.get("items") if isinstance(logs, dict) else logs
    assert any("后台网页群管理" in str(x.get("text") or "") for x in items)


def test_action_input_works_in_dry_run_simulator(monkeypatch):
    """IDE 模拟聊天窗口以 dry_run=True 推演，等待用户输入也应能保存并续接。"""
    calls = []

    def fake_call_api(*a, **kw):
        calls.append((a, kw))
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    nodes = [
        _node("t", "trigger.command", command="/set"),
        _node("i", "action.input", prompt="请输入名称：", save_as="new_name",
              cancel_text="发送 /cancel 取消"),
        _node("r", "action.reply", text="收到名称：{{vars.new_name}}"),
    ]
    edges = [
        {"id": "e1", "from": "t", "to": "i", "branch": "", "data": ""},
        {"id": "e2", "from": "i", "to": "r", "branch": "", "data": ""},
    ]
    bot = tb.create_bot({"name": "推演输入测试", "bot_type": "flow",
                         "graph": {"nodes": nodes, "edges": edges}})
    bid = bot["id"]
    chat, uid = "模拟用户 10001", "10001"

    r1 = tb.run_graph(bot, {"type": "command", "command": "/set", "text": "/set",
                            "chat_id": chat, "user_id": uid, "first_name": "模拟用户",
                            "username": "sim_user", "source": "test"}, dry_run=True)
    assert [s["type"] for s in r1["steps"]] == ["trigger.command", "action.input"]
    assert "请输入名称" in "\n".join(r1["replies"])
    assert r1["cards"] and "✖ 取消输入" in str(r1["cards"][0].get("markup"))
    assert tb._input_get(bid, chat, uid, dry_run=True) is not None
    assert tb._input_get(bid, chat, uid) is None  # 推演挂起与真实会话隔离

    r2 = tb.run_graph(bot, {"type": "message", "text": "乃是的话",
                            "chat_id": chat, "user_id": uid, "first_name": "模拟用户",
                            "username": "sim_user", "source": "test"}, dry_run=True)
    assert [s["type"] for s in r2["steps"]] == ["action.input", "action.reply"]
    assert "收到名称：乃是的话" in "\n".join(r2["replies"])
    assert tb._input_get(bid, chat, uid, dry_run=True) is None
    assert not calls  # 推演不调用 Telegram 接口

    # 推演模式下取消按钮同样生效
    tb.run_graph(bot, {"type": "command", "command": "/set", "text": "/set",
                       "chat_id": chat, "user_id": uid, "source": "test"}, dry_run=True)
    assert tb._input_get(bid, chat, uid, dry_run=True) is not None
    rc = tb.run_graph(bot, {"type": "callback", "callback": "/cancel",
                            "chat_id": chat, "user_id": uid, "source": "test"}, dry_run=True)
    assert "已取消输入" in "\n".join(rc["replies"])
    assert tb._input_get(bid, chat, uid, dry_run=True) is None


def test_new_group_trigger_cards_events_and_matching():
    """新增群事件触发器：更新解析、类型 / 变动过滤、群 ID 过滤与独立运行包同步。"""
    from app.services.ide import tgbot_export as tge

    # 功能卡片已加入目录且归类在 trigger 组
    types = {n["type"] for n in tb.NODE_CATALOG if n["group"] == "trigger"}
    for nt in ("trigger.chat_member", "trigger.my_chat_member", "trigger.chat_change",
               "trigger.pinned_message", "trigger.group_migrate", "trigger.video_chat",
               "trigger.forum_topic"):
        assert nt in types and nt in tb.NODE_MAP
    assert tge._STANDALONE_BOT_PY
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")

    cid = -1001234567890
    chat = {"id": cid, "type": "supergroup", "title": "测试群"}
    member = {"id": 7, "first_name": "张三", "username": "zs"}
    # chat_member：入群 / 设为管理员 / 被禁言 / 解除禁言 / 被移出
    join_ev = tb.event_from_update({"update_id": 1, "chat_member": {
        "chat": chat, "from": {"id": 99, "first_name": "管理"},
        "old_chat_member": {"status": "left", "user": member},
        "new_chat_member": {"status": "member", "user": member}}})
    assert join_ev["type"] == "chat_member" and join_ev["change"] == "join"
    assert join_ev["chat_id"] == str(cid) and join_ev["first_name"] == "张三"
    assert "成员变动" in join_ev["text"] and join_ev["operator_name"] == "管理"
    n_join = _node("c1", "trigger.chat_member", change="加入群组", chat_filter=str(cid))
    assert tb._match_trigger(n_join, join_ev)
    assert not tb._match_trigger(_node("c2", "trigger.chat_member", change="被禁言"), join_ev)
    assert not tb._match_trigger(_node("c3", "trigger.chat_member", change="任意变动",
                                       chat_filter="-100999"), join_ev)
    assert tb._match_trigger(_node("c4", "trigger.chat_member", change="任意变动"), join_ev)

    def cm_ev(old_st, new_st, old_extra=None, new_extra=None):
        old = {"status": old_st, "user": member}
        new = {"status": new_st, "user": member}
        old.update(old_extra or {})
        new.update(new_extra or {})
        return tb.event_from_update({"chat_member": {
            "chat": chat, "old_chat_member": old, "new_chat_member": new}})

    promote_ev = cm_ev("member", "administrator")
    assert promote_ev["change"] == "promote"
    assert tb._match_trigger(_node("p1", "trigger.chat_member", change="设为管理员"), promote_ev)
    restrict_ev = cm_ev("member", "restricted", new_extra={"can_send_messages": False})
    assert restrict_ev["change"] == "restrict"
    un_ev = cm_ev("restricted", "restricted",
                  old_extra={"can_send_messages": False},
                  new_extra={"can_send_messages": True})
    assert un_ev["change"] == "unrestrict"
    assert tb._match_trigger(_node("r1", "trigger.chat_member", change="解除禁言"), un_ev)
    assert cm_ev("administrator", "member")["change"] == "demote"
    assert cm_ev("member", "kicked")["change"] == "kicked"
    assert cm_ev("member", "left")["change"] == "leave"

    # my_chat_member：机器人被拉群 / 设为管理员 / 被移出
    my_join = tb.event_from_update({"my_chat_member": {
        "chat": chat, "from": {"id": 99},
        "old_chat_member": {"status": "left", "user": {"id": 999, "first_name": "测试Bot"}},
        "new_chat_member": {"status": "member", "user": {"id": 999, "first_name": "测试Bot"}}}})
    assert my_join["type"] == "my_chat_member" and my_join["change"] == "join"
    assert "机器人状态" in my_join["text"]
    assert tb._match_trigger(_node("m1", "trigger.my_chat_member", change="机器人被加入"), my_join)
    assert not tb._match_trigger(_node("m2", "trigger.my_chat_member", change="机器人被移出"), my_join)

    # 群资料变更：群名称 / 头像
    title_ev = tb.event_from_update({"message": {
        "chat": chat, "from": {"id": 99, "first_name": "管理"},
        "message_id": 5, "new_chat_title": "改名后的群"}})
    assert title_ev["type"] == "chat_change" and title_ev["change"] == "title"
    assert title_ev["new_title"] == "改名后的群" and "改名后的群" in title_ev["text"]
    assert tb._match_trigger(_node("k1", "trigger.chat_change", change="群名称变更"), title_ev)
    photo_ev = tb.event_from_update({"message": {
        "chat": chat, "message_id": 6, "new_chat_photo": [{"file_id": "x"}]}})
    assert photo_ev["type"] == "chat_change" and photo_ev["change"] == "photo"
    del_ev = tb.event_from_update({"message": {
        "chat": chat, "message_id": 7, "delete_chat_photo": True}})
    assert del_ev["change"] == "photo_delete"

    # 置顶消息
    pin_ev = tb.event_from_update({"message": {
        "chat": chat, "from": {"id": 99}, "message_id": 8,
        "pinned_message": {"message_id": 66, "text": "重要公告"}}})
    assert pin_ev["type"] == "pinned_message" and pin_ev["pinned_text"] == "重要公告"
    assert pin_ev["pinned_message_id"] == "66"
    assert tb._match_trigger(_node("p1", "trigger.pinned_message", chat_filter=str(cid)), pin_ev)
    assert not tb._match_trigger(_node("p2", "trigger.pinned_message", chat_filter="-1"), pin_ev)

    # 群组升级
    mig_ev = tb.event_from_update({"message": {
        "chat": {"id": -1001, "type": "group"}, "message_id": 9,
        "migrate_to_chat_id": -1002222222222}})
    assert mig_ev["type"] == "group_migrate"
    assert mig_ev["old_chat_id"] == "-1001" and mig_ev["new_chat_id"] == "-1002222222222"
    assert mig_ev["chat_id"] == "-1002222222222"
    assert tb._match_trigger(_node("g1", "trigger.group_migrate"), mig_ev)

    # 视频聊天 / 论坛话题
    vc_ev = tb.event_from_update({"message": {
        "chat": chat, "message_id": 10, "video_chat_started": {}}})
    assert vc_ev["type"] == "video_chat" and vc_ev["change"] == "started"
    assert tb._match_trigger(_node("v1", "trigger.video_chat", change="聊天开始"), vc_ev)
    ft_ev = tb.event_from_update({"message": {
        "chat": chat, "message_id": 11, "forum_topic_created": {"name": "公告"}}})
    assert ft_ev["type"] == "forum_topic" and ft_ev["change"] == "created"
    assert ft_ev["topic_name"] == "公告"
    assert tb._match_trigger(_node("f1", "trigger.forum_topic", change="话题创建"), ft_ev)
    assert not tb._match_trigger(_node("f2", "trigger.forum_topic", change="话题关闭"), ft_ev)

    # 旧入群 / 退群触发器也支持 chat_filter
    nm_ev = tb.event_from_update({"message": {
        "chat": chat, "from": {"id": 7, "first_name": "张三"}, "message_id": 12,
        "new_chat_members": [member]}})
    assert nm_ev["type"] == "newmember"
    assert tb._match_trigger(_node("n1", "trigger.newmember", chat_filter=str(cid)), nm_ev)
    assert not tb._match_trigger(_node("n2", "trigger.newmember", chat_filter="-100999"), nm_ev)

    # 触发器连线执行 + 后台群组模块识别
    bot = tb.create_bot({"name": "群事件流程", "bot_type": "flow", "graph": {"nodes": [
        _node("c1", "trigger.chat_member", change="设为管理员", chat_filter=str(cid)),
        _node("a1", "action.reply", text="新管理员 {{first_name}}"),
    ], "edges": [{"id": "e1", "from": "c1", "to": "a1", "branch": "", "data": ""}]}})
    res = tb.run_graph(bot, promote_ev, dry_run=True)
    assert res["matched"] is True and any("新管理员 张三" in r for r in res["replies"])
    schema = tba.build_schema(tb.get_bot(bot["id"]))
    assert "group" in [m["key"] for m in schema["modules"]]

    # 测试接口透传新事件类型与额外字段
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.post("/api/tgbot/bots/%s/test" % bot["id"], json={
        "type": "chat_member", "text": "成员变动：测试用户 设为管理员",
        "change": "设为管理员", "chat_id": str(cid), "dry_run": True}).get_json()
    assert r["ok"] and r["matched"] is True
    assert any("新管理员" in x for x in (r.get("replies") or []))


def test_interaction_trigger_cards_events_and_matching():
    """按钮 / 交互类触发器：内联查询、投票回答、表情回应、WebApp、共享、支付事件。"""
    from app.services.ide import tgbot_export as tge

    types = {n["type"] for n in tb.NODE_CATALOG if n["group"] == "trigger"}
    for nt in ("trigger.inline_query", "trigger.chosen_inline_result", "trigger.poll_answer",
               "trigger.message_reaction", "trigger.web_app_data", "trigger.users_shared",
               "trigger.chat_shared", "trigger.pre_checkout_query", "trigger.shipping_query"):
        assert nt in types and nt in tb.NODE_MAP
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")

    user = {"id": 42, "first_name": "小李", "username": "lixiao"}
    # 内联查询
    iq_ev = tb.event_from_update({"update_id": 1, "inline_query": {
        "id": "iq1", "from": user, "query": "天气预报", "offset": ""}})
    assert iq_ev["type"] == "inline_query" and iq_ev["query"] == "天气预报"
    assert iq_ev["text"] == "天气预报" and iq_ev["inline_query_id"] == "iq1"
    assert tb._match_trigger(_node("iq1", "trigger.inline_query", mode="contains",
                                   keyword="天气"), iq_ev)
    assert not tb._match_trigger(_node("iq2", "trigger.inline_query", mode="starts",
                                       keyword="预报"), iq_ev)
    assert tb._match_trigger(_node("iq3", "trigger.inline_query", mode="all"), iq_ev)

    # 内联结果选择
    cr_ev = tb.event_from_update({"chosen_inline_result": {
        "result_id": "res-9", "from": user, "query": "天气", "chat_type": "private"}})
    assert cr_ev["type"] == "chosen_inline_result" and cr_ev["result_id"] == "res-9"
    assert tb._match_trigger(_node("cr1", "trigger.chosen_inline_result", result_id="res-9"), cr_ev)
    assert not tb._match_trigger(_node("cr2", "trigger.chosen_inline_result", result_id="other"), cr_ev)
    assert tb._match_trigger(_node("cr3", "trigger.chosen_inline_result"), cr_ev)

    # 投票回答
    pa_ev = tb.event_from_update({"poll_answer": {
        "poll_id": "poll-77", "user": user, "option_ids": [0, 2]}})
    assert pa_ev["type"] == "poll_answer" and pa_ev["option_ids"] == "0,2"
    assert pa_ev["poll_id"] == "poll-77" and pa_ev["first_name"] == "小李"
    assert tb._match_trigger(_node("pa1", "trigger.poll_answer", poll_id="poll-77"), pa_ev)
    assert tb._match_trigger(_node("pa2", "trigger.poll_answer", poll_id="poll-1, poll-77"), pa_ev)
    assert not tb._match_trigger(_node("pa3", "trigger.poll_answer", poll_id="poll-88"), pa_ev)
    assert tb._match_trigger(_node("pa4", "trigger.poll_answer"), pa_ev)

    # 表情回应：添加 / 移除 / 筛选表情与群
    chat = {"id": -100555, "type": "supergroup"}
    rx_add = tb.event_from_update({"message_reaction": {
        "chat": chat, "message_id": 12, "user": user,
        "old_reaction": [], "new_reaction": [{"type": "emoji", "emoji": "👍"}]}})
    assert rx_add["type"] == "message_reaction" and rx_add["change"] == "added"
    assert rx_add["emojis"] == "👍" and rx_add["chat_id"] == str(chat["id"])
    assert tb._match_trigger(_node("rx1", "trigger.message_reaction", change="添加表情",
                                   emoji="👍", chat_filter=str(chat["id"])), rx_add)
    assert not tb._match_trigger(_node("rx2", "trigger.message_reaction", change="移除表情"), rx_add)
    assert not tb._match_trigger(_node("rx3", "trigger.message_reaction", emoji="❤"), rx_add)
    assert not tb._match_trigger(_node("rx4", "trigger.message_reaction", chat_filter="-1"), rx_add)
    rx_del = tb.event_from_update({"message_reaction": {
        "chat": chat, "message_id": 12, "user": user,
        "old_reaction": [{"type": "emoji", "emoji": "👍"}], "new_reaction": []}})
    assert rx_del["change"] == "removed" and rx_del["emojis"] == "👍"
    assert tb._match_trigger(_node("rx5", "trigger.message_reaction", change="移除表情"), rx_del)

    # WebApp 数据
    wad_ev = tb.event_from_update({"message": {
        "chat": {"id": 42, "type": "private"}, "from": user, "message_id": 3,
        "web_app_data": {"data": '{"action":"order","id":7}', "button_text": "立即下单"}}})
    assert wad_ev["type"] == "web_app_data" and wad_ev["button_text"] == "立即下单"
    assert '{"action":"order","id":7}' in wad_ev["web_app_data"]
    assert tb._match_trigger(_node("w1", "trigger.web_app_data", keyword="order"), wad_ev)
    assert not tb._match_trigger(_node("w2", "trigger.web_app_data", keyword="pay"), wad_ev)

    # 用户共享 / 群组共享
    us_ev = tb.event_from_update({"message": {
        "chat": {"id": 42, "type": "private"}, "from": user, "message_id": 4,
        "users_shared": {"request_id": 5, "users": [{"user_id": 1001}, {"user_id": 1002}]}}})
    assert us_ev["type"] == "users_shared" and us_ev["user_ids"] == "1001,1002"
    assert tb._match_trigger(_node("u1", "trigger.users_shared"), us_ev)
    legacy_ev = tb.event_from_update({"message": {
        "chat": {"id": 42, "type": "private"}, "from": user, "message_id": 5,
        "user_shared": {"request_id": 6, "user_id": 2001}}})
    assert legacy_ev["type"] == "users_shared" and legacy_ev["user_ids"] == "2001"
    cs_ev = tb.event_from_update({"message": {
        "chat": {"id": 42, "type": "private"}, "from": user, "message_id": 6,
        "chat_shared": {"request_id": 7, "chat_id": -100888, "title": "分享群"}}})
    assert cs_ev["type"] == "chat_shared" and cs_ev["shared_chat_id"] == "-100888"
    assert "分享群" in cs_ev["text"]
    assert tb._match_trigger(_node("cs1", "trigger.chat_shared"), cs_ev)

    # 支付预结算 / 配送查询
    pc_ev = tb.event_from_update({"pre_checkout_query": {
        "id": "pc1", "from": user, "currency": "USD", "total_amount": 199,
        "invoice_payload": "order-9"}})
    assert pc_ev["type"] == "pre_checkout_query" and pc_ev["total_amount"] == "199"
    assert pc_ev["currency"] == "USD" and pc_ev["pre_checkout_query_id"] == "pc1"
    assert tb._match_trigger(_node("p1", "trigger.pre_checkout_query"), pc_ev)
    sq_ev = tb.event_from_update({"shipping_query": {
        "id": "sq1", "from": user, "invoice_payload": "order-9",
        "shipping_address": {"country_code": "CN", "city": "北京"}}})
    assert sq_ev["type"] == "shipping_query" and sq_ev["shipping_country"] == "CN"
    assert tb._match_trigger(_node("s1", "trigger.shipping_query"), sq_ev)

    # 触发流程 + 测试接口透传
    bot = tb.create_bot({"name": "交互测试", "bot_type": "flow", "graph": {"nodes": [
        _node("w1", "trigger.web_app_data", keyword="order"),
        _node("a1", "action.reply", text="收到 WebApp：{{web_app_data}}"),
        _node("r1", "trigger.message_reaction", change="添加表情", emoji="👍"),
        _node("a2", "action.reply", text="感谢 {{first_name}} 的表情 {{emojis}}"),
    ], "edges": [
        {"id": "e1", "from": "w1", "to": "a1", "branch": "", "data": ""},
        {"id": "e2", "from": "r1", "to": "a2", "branch": "", "data": ""},
    ]}})
    res = tb.run_graph(bot, wad_ev, dry_run=True)
    assert res["matched"] is True and any("收到 WebApp" in r for r in res["replies"])
    res2 = tb.run_graph(bot, rx_add, dry_run=True)
    assert res2["matched"] is True and any("感谢 小李" in r for r in res2["replies"])

    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.post("/api/tgbot/bots/%s/test" % bot["id"], json={
        "type": "message_reaction", "text": "表情回应：👍", "change": "添加表情",
        "emojis": "👍", "chat_id": str(chat["id"]), "dry_run": True}).get_json()
    assert r["ok"] and r["matched"] is True
    assert any("感谢" in x for x in (r.get("replies") or []))


def test_remaining_telegram_update_triggers():
    """其余 Bot API 更新类型：编辑频道帖子、商业消息、投票状态、表情计数、付费媒体、助力等。"""
    from app.services.ide import tgbot_export as tge

    types = {n["type"] for n in tb.NODE_CATALOG if n["group"] == "trigger"}
    for nt in ("trigger.edited_channel_post", "trigger.business_connection",
               "trigger.business_message", "trigger.edited_business_message",
               "trigger.deleted_business_messages", "trigger.message_reaction_count",
               "trigger.poll", "trigger.purchased_paid_media", "trigger.chat_boost",
               "trigger.removed_chat_boost"):
        assert nt in types and nt in tb.NODE_MAP
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")

    user = {"id": 42, "first_name": "小李", "username": "lixiao"}
    chat = {"id": -100777, "type": "supergroup"}

    # 编辑频道帖子
    ecp = tb.event_from_update({"edited_channel_post": {
        "chat": {"id": -100999, "type": "channel"}, "message_id": 8,
        "text": "编辑后的频道帖子"}})
    assert ecp["type"] == "edited_channel_post" and ecp["text"] == "编辑后的频道帖子"
    assert tb._match_trigger(_node("e1", "trigger.edited_channel_post", mode="contains",
                                   keyword="帖子"), ecp)
    assert tb._match_trigger(_node("e3", "trigger.edited_channel_post", mode="starts",
                                   keyword="编辑"), ecp)
    assert not tb._match_trigger(_node("e2", "trigger.edited_channel_post", mode="starts",
                                       keyword="帖子"), ecp)
    assert not tb._match_trigger(_node("e4", "trigger.channel_post"), ecp)

    # 商业连接
    bc_on = tb.event_from_update({"business_connection": {
        "id": "bc-1", "user": user, "user_chat_id": 42,
        "date": 1700000000, "can_reply": True, "is_enabled": True}})
    assert bc_on["type"] == "business_connection" and bc_on["change"] == "enabled"
    assert bc_on["business_connection_id"] == "bc-1" and bc_on["is_enabled"] == "1"
    assert "已连接" in bc_on["text"]
    assert tb._match_trigger(_node("b1", "trigger.business_connection", change="已连接"), bc_on)
    assert not tb._match_trigger(_node("b2", "trigger.business_connection", change="已断开"), bc_on)
    bc_off = tb.event_from_update({"business_connection": {
        "id": "bc-1", "user": user, "can_reply": False, "is_enabled": False}})
    assert bc_off["change"] == "disabled" and tb._match_trigger(
        _node("b3", "trigger.business_connection", change="已断开"), bc_off)

    # 商业消息 / 编辑商业消息 / 删除商业消息
    bm = tb.event_from_update({"business_connection_id": "bc-1", "business_message": {
        "chat": {"id": 42, "type": "private"}, "from": user, "message_id": 10,
        "text": "客户咨询订单"}})
    assert bm["type"] == "business_message" and bm["business_connection_id"] == "bc-1"
    assert bm["text"] == "客户咨询订单"
    assert tb._match_trigger(_node("bm1", "trigger.business_message", mode="contains",
                                   keyword="订单"), bm)
    assert not tb._match_trigger(_node("bm2", "trigger.business_message", mode="contains",
                                       keyword="退款"), bm)
    ebm = tb.event_from_update({"business_connection_id": "bc-1", "edited_business_message": {
        "chat": {"id": 42, "type": "private"}, "from": user, "message_id": 10,
        "text": "客户修改了订单"}})
    assert ebm["type"] == "edited_business_message" and ebm["text"] == "客户修改了订单"
    assert tb._match_trigger(_node("ebm1", "trigger.edited_business_message", mode="all"), ebm)
    dbm = tb.event_from_update({"deleted_business_messages": {
        "business_connection_id": "bc-1", "chat": {"id": 42, "type": "private"},
        "message_ids": [10, 11]}})
    assert dbm["type"] == "deleted_business_messages" and dbm["message_ids"] == "10,11"
    assert tb._match_trigger(_node("dbm1", "trigger.deleted_business_messages"), dbm)

    # 表情计数
    mrc = tb.event_from_update({"message_reaction_count": {
        "chat": chat, "message_id": 5, "date": 1700000000,
        "reactions": [{"type": "emoji", "emoji": "👍", "total_count": 3},
                      {"type": "emoji", "emoji": "❤", "total_count": 1}]}})
    assert mrc["type"] == "message_reaction_count"
    assert mrc["emojis"] == "👍×3, ❤×1"
    assert tb._match_trigger(_node("rc1", "trigger.message_reaction_count", emoji="👍",
                                   chat_filter=str(chat["id"])), mrc)
    assert not tb._match_trigger(_node("rc2", "trigger.message_reaction_count", emoji="😢"), mrc)
    assert not tb._match_trigger(_node("rc3", "trigger.message_reaction"), mrc)

    # 投票状态
    poll_ev = tb.event_from_update({"poll": {
        "id": "poll-9", "question": "晚饭吃什么", "options": [],
        "total_voter_count": 3, "is_closed": True, "is_anonymous": True,
        "type": "regular", "allows_multiple_answers": False}})
    assert poll_ev["type"] == "poll" and poll_ev["poll_id"] == "poll-9"
    assert poll_ev["poll_question"] == "晚饭吃什么" and "已结束" in poll_ev["text"]
    assert tb._match_trigger(_node("pl1", "trigger.poll", poll_id="poll-9"), poll_ev)
    assert not tb._match_trigger(_node("pl2", "trigger.poll", poll_id="poll-8"), poll_ev)
    assert tb._match_trigger(_node("pl3", "trigger.poll"), poll_ev)

    # 付费媒体购买
    ppm = tb.event_from_update({"purchased_paid_media": {
        "from": user, "paid_media_payload": "order-55"}})
    assert ppm["type"] == "purchased_paid_media"
    assert ppm["paid_media_payload"] == "order-55" and ppm["first_name"] == "小李"
    assert tb._match_trigger(_node("pm1", "trigger.purchased_paid_media"), ppm)

    # 群组助力 / 移除助力
    boost = tb.event_from_update({"chat_boost": {
        "chat": chat, "boost": {"boost_id": "boost-1", "add_date": 1700000000,
                                "expiration_date": 1700003600, "source": {}}}})
    assert boost["type"] == "chat_boost" and boost["boost_id"] == "boost-1"
    assert boost["chat_id"] == str(chat["id"])
    assert tb._match_trigger(_node("bo1", "trigger.chat_boost"), boost)
    rboost = tb.event_from_update({"removed_chat_boost": {
        "chat": chat, "boost_id": "boost-1", "remove_date": 1700000100, "source": {}}})
    assert rboost["type"] == "removed_chat_boost" and rboost["boost_id"] == "boost-1"
    assert tb._match_trigger(_node("bo2", "trigger.removed_chat_boost"), rboost)

    # 编辑频道帖子流程 + 测试接口
    bot = tb.create_bot({"name": "其余事件", "bot_type": "flow", "graph": {"nodes": [
        _node("c1", "trigger.edited_channel_post", mode="contains", keyword="帖子"),
        _node("a1", "action.reply", text="新帖：{{text}}"),
    ], "edges": [{"id": "e1", "from": "c1", "to": "a1", "branch": "", "data": ""}]}})
    res = tb.run_graph(bot, ecp, dry_run=True)
    assert res["matched"] is True and any("新帖：编辑后的频道帖子" in r for r in res["replies"])

    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.post("/api/tgbot/bots/%s/test" % bot["id"], json={
        "type": "edited_channel_post", "text": "测试帖子内容", "dry_run": True}).get_json()
    assert r["ok"] and r["matched"] is True
    assert any("新帖：测试帖子内容" in x for x in (r.get("replies") or []))

    # 群助力触发器会让后台生成群组模块
    gbot = tb.create_bot({"name": "助力测试", "bot_type": "flow", "graph": {"nodes": [
        _node("b1", "trigger.chat_boost")], "edges": []}})
    schema = tba.build_schema(tb.get_bot(gbot["id"]))
    assert "group" in [m["key"] for m in schema["modules"]]


def test_logic_control_nodes_and_engine():
    # 卡片齐全：原有 6 个 + 新增 6 个
    logic_types = [c["type"] for c in tb.NODE_CATALOG if c.get("group") == "logic"]
    for t in ("logic.condition", "logic.setvar", "logic.delay", "logic.random",
              "logic.extract", "logic.timewindow", "logic.combo", "logic.math",
              "logic.randomin", "logic.textop", "logic.timecalc", "logic.jget",
              "logic.loop", "logic.break", "logic.array"):
        assert t in logic_types, t
    assert len(logic_types) == 15

    # 原条件分支新增运算符
    def _cond(op, val, target="", field="text"):
        return tb._cond_true(_node("c", "logic.combo",
                                   field=field, op=op, value=target),
                             {"text": val, "vars": {"level": "5"}})
    assert _cond("not_contains", "abc", "xyz")
    assert not _cond("not_contains", "abc", "b")
    assert _cond("ends", "hello.py", ".py")
    assert not _cond("ends", "hello.py", ".js")
    assert _cond("gt", "5", "3") and _cond("gte", "5", "5")
    assert not _cond("lt", "5", "5") and _cond("lte", "5", "5")
    assert _cond("empty", "   ") and not _cond("empty", "x")
    assert _cond("大于等于", "5", "5")  # 中文运算符别名
    assert not _cond("gt", "abc", "3")  # 非数字比较返回 False

    # 组合条件：且 / 或 / 非
    ctx = {"text": "订单 已付款", "vars": {"level": "5"}}
    node = _node("k", "logic.combo", logic="全部满足（且）",
                 conditions="vars.level|gte|3\ntext|contains|订单\ntext|not_contains|退款")
    assert tb._combo_true(node, ctx)
    node["params"]["conditions"] = "vars.level|gte|9\ntext|contains|订单"
    assert not tb._combo_true(node, ctx)
    node["params"]["logic"] = "任一满足（或）"
    assert tb._combo_true(node, ctx)
    node["params"]["logic"] = "全部不满足（非）"
    assert not tb._combo_true(node, ctx)
    node["params"]["conditions"] = "vars.level|lte|1\ntext|contains|退款"
    assert tb._combo_true(node, ctx)
    node["params"]["conditions"] = "   \n# 注释"
    assert not tb._combo_true(node, ctx)

    # 组合条件分支 + 数值计算 + 文本处理 + 时间计算 + JSON 取值 + 随机取值
    import datetime
    expected_day = (datetime.datetime.fromtimestamp(1700000000) +
                    datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    graph = {"nodes": [
        _node("t", "trigger.command", command="/logic"),
        _node("s", "logic.setvar", name="level", value="5"),
        _node("c", "logic.combo", logic="全部满足（且）",
              conditions="vars.level|gte|3\ntext|contains|订单\ntext|not_contains|退款"),
        _node("m", "logic.math", a="10", op="加", b="5", name="sum"),
        _node("x", "logic.math", a="{{vars.sum}}", op="除", b="0", name="bad"),
        _node("p", "logic.textop", source="{{text}}", mode="取第 N 段", param1="|",
              param2="2", name="seg"),
        _node("r", "logic.randomin", kind="随机整数", min="3", max="3", name="rnd"),
        _node("f", "logic.randomin", kind="随机列表项", items="A\nB", name="pick"),
        _node("j", "logic.jget", source='{"data":{"items":[{"name":"苹果","n":2}]}}',
              path="data.items.0.name", name="fruit"),
        _node("u", "logic.jget", source='{"a":1}', path="b.c", default="缺省", name="miss"),
        _node("d", "logic.timecalc", source="1700000000", format="%Y-%m-%d",
              offset="1", unit="天", output="格式化文本", name="day"),
        _node("up", "logic.textop", source="a b&c", mode="URL 编码", name="url"),
        _node("lo", "logic.textop", source="MiXeD", mode="转小写", name="low"),
        _node("ln", "logic.textop", source="中文文本", mode="取长度", name="len"),
        _node("rp", "logic.textop", source="a1b2", mode="正则替换",
              param1=r"\d", param2="#", name="re"),
        _node("a", "action.reply",
              text="{{vars.sum}}|{{vars.seg}}|{{vars.rnd}}|{{vars.fruit}}|{{vars.miss}}|"
                   "{{vars.day}}|{{vars.url}}|{{vars.low}}|{{vars.len}}|{{vars.re}}"),
        _node("no", "action.reply", text="NO"),
    ], "edges": [
        {"id": "e1", "from": "t", "to": "s", "branch": "", "data": ""},
        {"id": "e2", "from": "s", "to": "c", "branch": "", "data": ""},
        {"id": "e3", "from": "c", "to": "m", "branch": "yes", "data": ""},
        {"id": "e4", "from": "m", "to": "x", "branch": "", "data": ""},
        {"id": "e5", "from": "x", "to": "p", "branch": "", "data": ""},
        {"id": "e6", "from": "p", "to": "r", "branch": "", "data": ""},
        {"id": "e7", "from": "r", "to": "f", "branch": "", "data": ""},
        {"id": "e8", "from": "f", "to": "j", "branch": "", "data": ""},
        {"id": "e9", "from": "j", "to": "u", "branch": "", "data": ""},
        {"id": "e10", "from": "u", "to": "d", "branch": "", "data": ""},
        {"id": "e11", "from": "d", "to": "up", "branch": "", "data": ""},
        {"id": "e12", "from": "up", "to": "lo", "branch": "", "data": ""},
        {"id": "e13", "from": "lo", "to": "ln", "branch": "", "data": ""},
        {"id": "e14", "from": "ln", "to": "rp", "branch": "", "data": ""},
        {"id": "e15", "from": "rp", "to": "a", "branch": "", "data": ""},
        {"id": "e16", "from": "c", "to": "no", "branch": "no", "data": ""},
    ]}
    bot = tb.create_bot({"name": "逻辑节点测试", "bot_type": "flow", "graph": graph})
    ev = {"type": "command", "command": "/logic", "text": "订单|第二段|内容",
          "chat_id": "100", "user_id": "200", "first_name": "测试"}
    res = tb.run_graph(bot, ev, dry_run=True)
    assert res["matched"] is True
    joined = "\n".join(res["replies"])
    # 除零节点报错但不阻断后续普通节点
    assert any(s["type"] == "logic.math" and s["status"] == "err" for s in res["steps"])
    assert "15|第二段|3|苹果|缺省|%s|a%%20b%%26c|mixed|4|a#b#" % expected_day in joined, joined
    assert "NO" not in res["replies"]

    # 走「否」分支
    res_no = tb.run_graph(bot, dict(ev, text="退款|第二段"), dry_run=True)
    assert res_no["matched"] is True and "NO" in res_no["replies"]
    assert not any("15|" in r for r in res_no["replies"])

    # 随机小数范围
    rb = tb.create_bot({"name": "随机小数", "bot_type": "flow", "graph": {"nodes": [
        _node("t", "trigger.command", command="/r"),
        _node("r", "logic.randomin", kind="随机小数", min="1.5", max="2.5",
              decimals="2", name="v"),
        _node("a", "action.reply", text="{{vars.v}}"),
    ], "edges": [
        {"id": "e1", "from": "t", "to": "r", "branch": "", "data": ""},
        {"id": "e2", "from": "r", "to": "a", "branch": "", "data": ""},
    ]}})
    rr = tb.run_graph(rb, {"type": "command", "command": "/r", "text": "/r",
                           "chat_id": "1", "user_id": "2"}, dry_run=True)
    v = float(rr["replies"][0])
    assert 1.5 <= v <= 2.5

    # 独立导出包包含同构逻辑节点并可通过编译
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    for key in ("logic.combo", "logic.math", "logic.randomin", "logic.textop",
                "logic.timecalc", "logic.jget"):
        assert key in tge._STANDALONE_BOT_PY


def test_new_action_nodes_cards_and_dry_run(tmp_path):
    acts = [c["type"] for c in tb.NODE_CATALOG if c.get("group") == "action"]
    new_types = [
        "action.copy_message", "action.edit_caption", "action.voice", "action.sticker",
        "action.venue", "action.answer_inline", "action.react", "action.stop_poll",
        "action.quiz", "action.dice", "action.pre_checkout", "action.forum_topic",
        "action.purge_messages", "action.invite_link", "action.leave_chat",
        "action.media_stats", "action.data_stats", "action.translate",
        "action.translate", "action.input", "action.group_members", "action.code",
    ]
    for t in new_types:
        assert t in acts, t
    assert len(acts) == 60

    # 准备媒体统计目录
    (tmp_path / "a.jpg").write_bytes(b"x" * 10)
    (tmp_path / "b.mp4").write_bytes(b"x" * 20)
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "c.mp3").write_bytes(b"x" * 5)
    (tmp_path / "d.txt").write_bytes(b"x" * 1)

    chain = [
        _node("t", "trigger.command", command="/act"),
        _node("n1", "action.copy_message"),
        _node("n2", "action.edit_caption", caption="新说明"),
        _node("n3", "action.voice", voice="https://x/a.ogg", caption="语音"),
        _node("n4", "action.sticker", sticker="stick_id"),
        _node("n5", "action.venue", latitude="39.9", longitude="116.4",
              title="天安门", address="北京市东城区"),
        _node("n6", "action.answer_inline", results="帮助|这是帮助|发送帮助\n价格|100 元|价格表",
              cache_time="60"),
        _node("n7", "action.react", emoji="🔥"),
        _node("n8", "action.stop_poll", message_id="55", save_as="poll_result"),
        _node("n9", "action.quiz", question="1+1=?", options="1\n2\n3",
              correct="2", explanation="基础运算"),
        _node("n10", "action.dice", emoji="🎲", save_as="dice"),
        _node("n11", "action.pre_checkout", ok="拒绝", error_message="库存不足"),
        _node("n12", "action.forum_topic", action="创建话题", name="公告", save_as="topic"),
        _node("n13", "action.purge_messages", message_ids="11, 12\n13 11"),
        _node("n14", "action.invite_link", action="创建邀请链接", save_as="invite_link"),
        _node("n15", "action.leave_chat"),
        _node("n16", "action.media_stats", dir_path=str(tmp_path), recursive="是",
              save_as="media_stats"),
        _node("n17", "action.data_stats", save_as="data_stats"),
        _node("n18", "action.translate", text="hello", target_lang="中文", save_as="translate"),
        _node("n19", "action.reply",
              text="KV|{{vars.topic}}|{{vars.dice}}|{{vars.poll_result}}|"
                   "{{vars.media_stats}}|{{vars.data_stats}}|{{vars.translate}}|{{vars.invite_link}}"),
    ]
    edges = [{"id": "e%d" % i, "from": chain[i]["id"], "to": chain[i + 1]["id"],
              "branch": "", "data": ""} for i in range(len(chain) - 1)]
    bot = tb.create_bot({"name": "动作节点测试", "bot_type": "flow",
                         "graph": {"nodes": chain, "edges": edges}})
    ev = {"type": "command", "command": "/act", "text": "/act", "chat_id": "100",
          "user_id": "200", "message_id": "33", "first_name": "测试"}
    res = tb.run_graph(bot, ev, dry_run=True)
    assert res["matched"] is True and res["ok"] is True, res.get("error")
    steps = {s["type"]: s for s in res["steps"]}
    for t in ("action.copy_message", "action.edit_caption", "action.voice", "action.sticker",
              "action.venue", "action.answer_inline", "action.react", "action.stop_poll",
              "action.quiz", "action.dice", "action.pre_checkout", "action.forum_topic",
              "action.purge_messages", "action.invite_link", "action.leave_chat",
              "action.media_stats", "action.data_stats", "action.translate"):
        assert steps[t]["status"] == "ok", steps[t]
    joined = "\n".join(res["replies"])
    assert "KV|1|4|（模拟）投票已结束|" in joined, joined
    assert "文件总数：4" in joined and "图片 1" in joined and "视频 1" in joined and "音频 1" in joined
    assert "数据统计" in joined and "用户：" in joined
    assert "翻译成中文" in joined
    assert "https://t.me/+EXAMPLE_100" in joined


def test_new_action_nodes_real_api_payloads(monkeypatch):
    calls = []

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append((method, payload or {}))
        if method == "stopPoll":
            return {"ok": True, "result": {"question": "测试投票",
                                           "options": [{"text": "A", "voter_count": 2}],
                                           "total_voter_count": 2}}
        if method == "sendDice":
            return {"ok": True, "result": {"dice": {"value": 5, "emoji": "🎲"}}}
        if method == "createForumTopic":
            return {"ok": True, "result": {"message_thread_id": 77}}
        if method in ("createChatInviteLink", "editChatInviteLink"):
            return {"ok": True, "result": {"invite_link": "https://t.me/+abc"}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    chain = [
        _node("t", "trigger.command", command="/real"),
        _node("a1", "action.copy_message", chat_id="200", message_id="7"),
        _node("a2", "action.edit_caption", message_id="8", caption="新说明",
              keyboard="查看:view"),
        _node("a3", "action.voice", voice="voice_id"),
        _node("a4", "action.sticker", sticker="sticker_id"),
        _node("a5", "action.venue", latitude="39.9", longitude="116.4",
              title="地点", address="地址"),
        _node("a6", "action.answer_inline", results="帮助|内容|描述\n第二|100", cache_time="60"),
        _node("a7", "action.react", emoji="👍", message_id="9"),
        _node("a8", "action.stop_poll", message_id="10", save_as="poll_result"),
        _node("a9", "action.quiz", question="2+2=?", options="3\n4", correct="2",
              explanation="等于 4"),
        _node("a10", "action.dice", emoji="🎲", save_as="dice"),
        _node("a11", "action.pre_checkout", ok="通过"),
        _node("a12", "action.forum_topic", action="创建话题", name="新话题",
              chat_id="-100555", save_as="topic"),
        _node("a13", "action.purge_messages", chat_id="-100555", message_ids="1, 2 3"),
        _node("a14", "action.invite_link", action="创建邀请链接", chat_id="-100555",
              save_as="invite_link", name="活动"),
        _node("a15", "action.leave_chat", chat_id="-100555"),
        _node("a16", "action.reply",
              text="{{vars.topic}}|{{vars.dice}}|{{vars.poll_result}}|{{vars.invite_link}}"),
    ]
    edges = [{"id": "e%d" % i, "from": chain[i]["id"], "to": chain[i + 1]["id"],
              "branch": "", "data": ""} for i in range(len(chain) - 1)]
    bot = tb.create_bot({"name": "动作真实接口测试", "bot_type": "flow", "token": "123456:ABCDEF",
                         "graph": {"nodes": chain, "edges": edges}})
    tb.record_bot_chat(bot["id"], "-100555", title="测试群", chat_type="supergroup")
    ev = {"type": "command", "command": "/real", "text": "/real", "chat_id": "100",
          "user_id": "200", "message_id": "33", "pre_checkout_query_id": "pq1",
          "inline_query_id": "iq1", "first_name": "测试"}
    res = tb.run_graph(bot, ev, dry_run=False)
    assert res["matched"] is True and res["ok"] is True, res.get("error")
    by_method = {}
    for m, payload in calls:
        by_method.setdefault(m, []).append(payload)
    assert by_method["copyMessage"][0]["chat_id"] == 200
    assert by_method["copyMessage"][0]["message_id"] == 7
    assert by_method["editMessageCaption"][0]["caption"] == "新说明"
    assert "reply_markup" in by_method["editMessageCaption"][0]
    assert by_method["sendVoice"][0]["voice"] == "voice_id"
    assert by_method["sendSticker"][0]["sticker"] == "sticker_id"
    assert by_method["sendVenue"][0]["title"] == "地点"
    assert len(by_method["answerInlineQuery"][0]["results"]) == 2
    assert by_method["answerInlineQuery"][0]["inline_query_id"] == "iq1"
    assert by_method["setMessageReaction"][0]["reaction"] == [{"type": "emoji", "emoji": "👍"}]
    assert by_method["sendPoll"][0]["type"] == "quiz"
    assert by_method["sendPoll"][0]["correct_option_id"] == 1
    assert by_method["answerPreCheckoutQuery"][0]["ok"] is True
    assert by_method["createForumTopic"][0]["name"] == "新话题"
    assert by_method["deleteMessages"][0]["message_ids"] == [1, 2, 3]
    assert by_method["createChatInviteLink"][0]["name"] == "活动"
    assert by_method["leaveChat"][0]["chat_id"] == -100555
    joined = "\n".join(res["replies"])
    assert "77|5|投票已结束：测试投票" in joined, joined
    assert "https://t.me/+abc" in joined

    # 错误场景：测验正确选项越界
    bad = tb.create_bot({"name": "测验校验", "bot_type": "flow", "graph": {"nodes": [
        _node("t", "trigger.command", command="/q"),
        _node("q", "action.quiz", question="?", options="A\nB", correct="5"),
    ], "edges": [{"id": "e1", "from": "t", "to": "q", "branch": "", "data": ""}]}})
    r2 = tb.run_graph(bad, {"type": "command", "command": "/q", "text": "/q",
                            "chat_id": "1", "user_id": "2"}, dry_run=True)
    assert r2["ok"] is False and "正确答案序号" in r2["error"]

    # 独立运行包同步了新动作节点并可通过编译
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")


def test_group_members_node_and_permission_presets(monkeypatch):
    """画布节点补齐：群设置权限预设（允许正常发言 / 仅允许文字）与「群成员列表」节点。"""
    gs = tb.NODE_MAP["action.group_settings"]
    act_field = [f for f in gs["fields"] if f["key"] == "action"][0]
    for opt in ("允许正常发言", "仅允许文字"):
        assert opt in act_field["options"]
    gm = tb.NODE_MAP["action.group_members"]
    keys = [f["key"] for f in gm["fields"]]
    for k in ("chat_id", "q", "role", "limit", "reply", "save_as"):
        assert k in keys, k
    role_f = [f for f in gm["fields"] if f["key"] == "role"][0]
    assert role_f["options"] == ["全部", "群主", "管理员", "机器人", "普通用户"]

    bot = tb.create_bot({"name": "成员节点测试", "bot_type": "flow",
                         "token": "123456:NODETOKEN", "graph": {
                             "nodes": [
                                 _node("t", "trigger.command", command="/gm"),
                                 _node("g1", "action.group_settings", action="允许正常发言",
                                       chat_id="-100555"),
                                 _node("g2", "action.group_settings", action="仅允许文字",
                                       chat_id="-100555"),
                                 _node("m", "action.group_members", chat_id="-100555",
                                       q="", role="全部", limit="20", reply="是",
                                       save_as="group_members"),
                                 _node("r", "action.reply", text="成员：{{vars.group_members}}"),
                             ],
                             "edges": [
                                 {"id": "e1", "from": "t", "to": "g1", "branch": "", "data": ""},
                                 {"id": "e2", "from": "g1", "to": "g2", "branch": "", "data": ""},
                                 {"id": "e3", "from": "g2", "to": "m", "branch": "", "data": ""},
                                 {"id": "e4", "from": "m", "to": "r", "branch": "", "data": ""},
                             ]}})
    bid = bot["id"]
    cid = "-100555"
    tb.record_bot_chat(bid, cid, title="测试群", chat_type="supergroup", added_by="777")
    for mid, uid, nm, isb in ((11, 1, "群主", ""), (12, 2, "管理员", ""),
                              (13, 4, "普通用户", ""), (14, 3, "某机器人", "1")):
        assert tb.record_group_message(bid, {
            "type": "message", "chat_id": cid, "chat_type": "supergroup",
            "message_id": str(mid), "user_id": str(uid), "first_name": nm,
            "text": "hi" + str(mid), "media_type": "", "caption": "", "is_bot": isb,
        }) is True
    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append((method, payload or {}))
        if method == "getChatAdministrators":
            return {"ok": True, "result": [
                {"status": "creator", "user": {"id": 1, "first_name": "群主"}},
                {"status": "administrator", "user": {"id": 2, "first_name": "管理员"}},
            ]}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)
    tb._grp_role_cache.clear()
    ev = {"type": "command", "command": "/gm", "text": "/gm", "chat_id": cid,
          "chat_type": "supergroup", "user_id": "777", "source": "telegram"}
    res = tb.run_graph(bot, ev, dry_run=False)
    assert res["matched"] is True and res["ok"] is True, res.get("error")
    assert [s["status"] for s in res["steps"]] == ["ok"] * 5, res["steps"]

    perm_calls = [pl for m, pl in calls if m == "setChatPermissions"]
    assert len(perm_calls) == 2
    full = perm_calls[0]["permissions"]
    assert full["can_send_messages"] is True and full["can_send_photos"] is True
    assert "can_send_videos" in full and full["can_add_web_page_previews"] is True
    text_only = perm_calls[1]["permissions"]
    assert text_only["can_send_messages"] is True
    for k in ("can_send_photos", "can_send_videos", "can_send_polls",
              "can_send_other_messages", "can_add_web_page_previews"):
        assert text_only[k] is False, k

    joined = "\n".join(res["replies"])
    assert "群成员列表：共 4 位" in joined
    assert "群主" in joined and "管理员" in joined and "机器人" in joined and "普通用户" in joined
    assert "[群主]" in joined and "ID 1" in joined
    assert "成员：👥 群成员列表" in joined

    # 身份筛选 + 搜索 + 不直接回复（仅存入变量）；筛选结果为空也可正常输出
    calls.clear()
    bot2 = tb.create_bot({"name": "成员筛选节点", "bot_type": "flow",
                          "token": "123456:NODETOKEN", "graph": {
                              "nodes": [
                                  _node("t", "trigger.command", command="/m"),
                                  _node("m", "action.group_members", chat_id=cid,
                                        q="普通", role="全部", limit="20", reply="否",
                                        save_as="group_members"),
                              ],
                              "edges": [
                                  {"id": "e1", "from": "t", "to": "m", "branch": "", "data": ""},
                              ]}})
    tb.record_bot_chat(bot2["id"], cid, title="测试群", chat_type="supergroup", added_by="777")
    assert tb.record_group_message(bot2["id"], {
        "type": "message", "chat_id": cid, "chat_type": "supergroup",
        "message_id": "21", "user_id": "4", "first_name": "普通用户",
        "text": "hi", "media_type": "", "caption": "", "is_bot": "",
    }) is True
    tb._grp_role_cache.clear()
    res2 = tb.run_graph(bot2, {"type": "command", "command": "/m", "text": "/m",
                               "chat_id": cid, "chat_type": "supergroup",
                               "user_id": "777", "source": "telegram"}, dry_run=False)
    assert res2["ok"] is True
    # 不直接回复：没有 sendMessage；摘要只包含普通用户（同时含机器人？q 命中"普通用户"）
    msgs2 = [pl for m, pl in calls if m == "sendMessage"]
    assert not msgs2
    step_m = [s for s in res2["steps"] if s["type"] == "action.group_members"][0]
    assert step_m["status"] == "ok" and "共 1 位" in step_m["detail"]

    # 推演模式：不调用 Telegram，dry_run 返回模拟列表
    calls.clear()
    res3 = tb.run_graph(bot2, {"type": "command", "command": "/m", "text": "/m",
                               "chat_id": cid, "chat_type": "supergroup",
                               "user_id": "777", "source": "sim"}, dry_run=True)
    assert res3["ok"] is True and not calls
    assert any("群成员列表（模拟）" in str(r) for r in res3["replies"]) or \
        any(s["type"] == "action.group_members" and s["status"] == "ok" for s in res3["steps"])

    # 独立导出包同步支持新节点与权限预设
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    assert "action.group_members" in tge._STANDALONE_BOT_PY
    assert "仅允许文字" in tge._STANDALONE_BOT_PY


def test_chat_info_detail_and_group_query_sync_nodes(monkeypatch):
    """群组/频道信息返回简介 / 邀请链接 / 置顶 / 默认权限；群设置支持「查看当前权限」「同步群设置」。"""
    from app.services.ide import tgbot_admin as tba
    gs = tb.NODE_MAP["action.group_settings"]
    act_field = [f for f in gs["fields"] if f["key"] == "action"][0]
    assert "查看当前权限" in act_field["options"] and "同步群设置" in act_field["options"]
    assert "简介" in tb.NODE_MAP["action.chat_info"]["desc"]

    bot = tb.create_bot({"name": "群资料节点测试", "bot_type": "flow",
                         "token": "123456:DETAILTOKEN", "graph": {
                             "nodes": [
                                 _node("t", "trigger.command", command="/gi"),
                                 _node("n1", "action.chat_info", chat_id="-100555", save_as="ci"),
                                 _node("n2", "action.group_settings", action="查看当前权限",
                                       chat_id="-100555", save_as="perm"),
                                 _node("n3", "action.group_settings", action="同步群设置",
                                       chat_id="-100555", save_as="sync"),
                                 _node("n4", "action.reply",
                                       text="资料={{vars.ci}}\n权限={{vars.perm}}\n同步={{vars.sync}}"),
                             ],
                             "edges": [
                                 {"id": "e1", "from": "t", "to": "n1", "branch": "", "data": ""},
                                 {"id": "e2", "from": "n1", "to": "n2", "branch": "", "data": ""},
                                 {"id": "e3", "from": "n2", "to": "n3", "branch": "", "data": ""},
                                 {"id": "e4", "from": "n3", "to": "n4", "branch": "", "data": ""},
                             ]}})
    bid = bot["id"]
    cid = "-100555"
    tb.record_bot_chat(bid, cid, title="旧标题", chat_type="supergroup", added_by="777")
    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append((method, payload or {}))
        if method == "getChat":
            return {"ok": True, "result": {
                "id": -100555, "title": "资料群", "type": "supergroup",
                "description": "群简介内容", "invite_link": "https://t.me/+inv",
                "pinned_message": {"message_id": 88, "text": "置顶内容"},
                "permissions": {"can_send_messages": True, "can_send_photos": False,
                                "can_send_videos": False, "can_send_documents": False,
                                "can_send_polls": False, "can_send_other_messages": False,
                                "can_add_web_page_previews": False},
            }}
        if method == "getChatMemberCount":
            return {"ok": True, "result": 9}
        if method == "getMe":
            return {"ok": True, "result": {"id": 999}}
        if method == "getChatMember":
            return {"ok": True, "result": {"status": "administrator",
                                            "can_manage_chat": True}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)
    ev = {"type": "command", "command": "/gi", "text": "/gi", "chat_id": cid,
          "chat_type": "supergroup", "user_id": "777", "source": "telegram"}
    res = tb.run_graph(bot, ev, dry_run=False)
    assert res["ok"] is True, res.get("error")
    assert [s["status"] for s in res["steps"]] == ["ok"] * 5, res["steps"]

    joined = "\n".join(res["replies"])
    # 群组/频道信息：简介 / 邀请链接 / 置顶消息 / 默认权限 / 成员数
    assert "资料群（超级群）" in joined
    assert "成员数：9" in joined
    assert "简介：群简介内容" in joined
    assert "邀请链接：https://t.me/+inv" in joined
    assert "置顶消息：#88 置顶内容" in joined
    assert "默认发言权限：仅允许文字消息" in joined
    # 群设置 → 查看当前权限
    assert "当前默认发言权限：仅允许文字消息（媒体 / 链接 / 投票等已关闭）" in joined
    # 群设置 → 同步群设置：返回摘要并刷新后台群缓存
    assert "群设置已同步（群 -100555）" in joined
    assert "名称：资料群（超级群）" in joined
    assert "全员禁言：未开启" in joined
    assert "机器人身份：管理员" in joined
    cached = tba._chat_cache_get(bid, cid)
    assert cached.get("title") == "资料群"
    assert cached.get("description") == "群简介内容"
    assert cached.get("invite_link") == "https://t.me/+inv"
    assert cached.get("pinned_message_id") == "88"
    assert cached.get("muted_all") is False

    # 推演模式：不调用任何 Telegram 接口也能返回模拟结果
    calls.clear()
    res_d = tb.run_graph(bot, {"type": "command", "command": "/gi", "text": "/gi",
                               "chat_id": cid, "chat_type": "supergroup",
                               "user_id": "777", "source": "sim"}, dry_run=True)
    assert res_d["ok"] is True and not calls
    assert "（模拟群简介）" in "\n".join(res_d["replies"])
    assert any(s["type"] == "action.group_settings" and "查看当前权限" in s["detail"]
               for s in res_d["steps"])

    # 独立导出包同步支持新增查询 / 同步逻辑且可编译
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    assert "查看当前权限" in tge._STANDALONE_BOT_PY
    assert "同步群设置" in tge._STANDALONE_BOT_PY
    for t in ("action.copy_message", "action.edit_caption", "action.voice", "action.sticker",
              "action.venue", "action.answer_inline", "action.react", "action.stop_poll",
              "action.quiz", "action.dice", "action.pre_checkout", "action.forum_topic",
              "action.purge_messages", "action.invite_link", "action.leave_chat",
              "action.media_stats", "action.data_stats", "action.translate"):
        assert t in tge._STANDALONE_BOT_PY

    # 前端分类映射包含全部新增动作节点
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    for t in ("action.copy_message", "action.voice", "action.quiz", "action.forum_topic",
              "action.media_stats", "action.data_stats", "action.translate"):
        assert ('"%s":' % t) in js


def test_announce_group_and_channel_nodes(monkeypatch):
    acts = [c["type"] for c in tb.NODE_CATALOG if c.get("group") == "action"]
    assert "action.announce" in acts and "action.announce_media" in acts

    # 模拟演练：多目标发布 + 图文发布
    chain = [
        _node("t", "trigger.command", command="/ann"),
        _node("a1", "action.announce", chat_id="111, -100222", text="📢 群公告",
              parse_mode="HTML", keyboard="查看:view", silent="是", pin="置顶",
              save_as="ann_id"),
        _node("a2", "action.announce_media", chat_id="-100333", media_type="视频",
              media="https://x/v.mp4", caption="📹 视频公告", parse_mode="HTML",
              keyboard="了解:info", silent="否", pin="不置顶", save_as="media_id"),
        _node("r", "action.reply", text="ANN|{{vars.ann_id}}|{{vars.media_id}}"),
    ]
    edges = [{"id": "e%d" % i, "from": chain[i]["id"], "to": chain[i + 1]["id"],
              "branch": "", "data": ""} for i in range(len(chain) - 1)]
    bot = tb.create_bot({"name": "公告测试", "bot_type": "flow",
                         "graph": {"nodes": chain, "edges": edges}})
    ev = {"type": "command", "command": "/ann", "text": "/ann", "chat_id": "100",
          "user_id": "200", "first_name": "测试"}
    res = tb.run_graph(bot, ev, dry_run=True)
    assert res["matched"] and res["ok"], res.get("error")
    steps = {s["type"]: s for s in res["steps"]}
    assert steps["action.announce"]["status"] == "ok"
    assert "已置顶" in steps["action.announce"]["detail"]
    assert steps["action.announce_media"]["status"] == "ok"
    assert "发布图文公告（视频）" in steps["action.announce_media"]["detail"]
    joined = "\n".join(res["replies"])
    assert "ANN|测试消息,测试消息|测试消息" in joined
    assert "📢 群公告" in joined and "📹 视频公告" in joined

    # 真实 API：校验发送参数、多目标、自动置顶（静默）与消息 ID 写入变量
    calls = []
    counter = [900]

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append((method, payload or {}))
        if method in ("sendMessage", "sendPhoto", "sendVideo", "sendDocument"):
            counter[0] += 1
            return {"ok": True, "result": {"message_id": counter[0]}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    chain2 = [
        _node("t", "trigger.command", command="/realann"),
        _node("a1", "action.announce", chat_id="-100111, @mychannel", text="公告内容",
              parse_mode="HTML", keyboard="按钮:btn", silent="是", pin="置顶", save_as="ids"),
        _node("a2", "action.announce_media", chat_id="@mychannel", media_type="图片",
              media="photo_id", caption="图文公告", parse_mode="HTML",
              keyboard="看看:look", silent="否", pin="不置顶", save_as="mids"),
        _node("r", "action.reply", text="{{vars.ids}}|{{vars.mids}}"),
    ]
    edges2 = [{"id": "e%d" % i, "from": chain2[i]["id"], "to": chain2[i + 1]["id"],
               "branch": "", "data": ""} for i in range(len(chain2) - 1)]
    bot2 = tb.create_bot({"name": "公告真实接口", "bot_type": "flow", "token": "123456:ABCDEF",
                          "graph": {"nodes": chain2, "edges": edges2}})
    tb.record_bot_chat(bot2["id"], "-100111", title="公告群", chat_type="supergroup")
    tb.record_bot_chat(bot2["id"], "-100222", title="公告频道", username="mychannel",
                       chat_type="channel")
    ev2 = {"type": "command", "command": "/realann", "text": "/realann", "chat_id": "100",
           "user_id": "200", "first_name": "测试"}
    res2 = tb.run_graph(bot2, ev2, dry_run=False)
    assert res2["matched"] and res2["ok"], res2.get("error")
    by_method = {}
    for m, payload in calls:
        by_method.setdefault(m, []).append(payload)
    sends = by_method.get("sendMessage") or []
    # 2 条公告消息 + 1 条回复节点消息
    assert len(sends) >= 3
    assert sends[0]["chat_id"] == -100111 and sends[0]["parse_mode"] == "HTML"
    assert "reply_markup" in sends[0] and sends[0]["disable_notification"] is True
    assert sends[1]["chat_id"] == "@mychannel"
    pins = by_method.get("pinChatMessage") or []
    assert len(pins) == 2
    assert pins[0]["chat_id"] == -100111 and pins[0]["message_id"] == 901
    assert pins[0]["disable_notification"] is True
    photos = by_method.get("sendPhoto") or []
    assert len(photos) == 1
    assert photos[0]["chat_id"] == "@mychannel" and photos[0]["photo"] == "photo_id"
    assert photos[0]["caption"] == "图文公告" and "reply_markup" in photos[0]
    assert "disable_notification" not in photos[0]
    assert any("901,902|903" in x for x in res2["replies"]), res2["replies"]

    # 独立包与前端映射同步
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    assert "action.announce" in tge._STANDALONE_BOT_PY
    assert "action.announce_media" in tge._STANDALONE_BOT_PY
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert '"action.announce":' in js and '"action.announce_media":' in js


def test_bot_chat_tracking_and_group_target_guard(monkeypatch):
    """机器人所在群 / 频道跟踪：my_chat_member 登记 / 移出，群管动作仅允许目标白名单。"""
    # 1) my_chat_member：被拉入记录拉入者，被移出后不再允许
    bot = tb.create_bot({"name": "群组跟踪", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    upd_join = {"update_id": 1, "my_chat_member": {
        "chat": {"id": -100777, "title": "新群", "type": "supergroup"},
        "from": {"id": 42, "first_name": "张三"},
        "old_chat_member": {"status": "left", "user": {"id": 999}},
        "new_chat_member": {"status": "administrator", "user": {"id": 999}}}}
    ev_join = tb.event_from_update(upd_join)
    assert ev_join["type"] == "my_chat_member" and ev_join["change"] == "join"
    tb.sync_bot_chat_from_event(bid, ev_join)
    rec = tb.bot_chat_allowed(bid, "-100777")
    assert rec and rec["title"] == "新群" and rec["added_by"] == "42"
    assert rec["status"] == "administrator" and rec["chat_type"] == "supergroup"

    # 频道 @username 也能命中；未登记的群 / 私聊 ID 一律拒绝
    tb.record_bot_chat(bid, "-100778", title="频道", username="mychan", chat_type="channel",
                       added_by="42")
    assert tb.bot_chat_allowed(bid, "@mychan")["chat_id"] == "-100778"
    assert tb.bot_chat_allowed(bid, "-100999") is None
    assert tb.bot_chat_allowed(bid, "555") is None

    upd_kick = {"update_id": 2, "my_chat_member": {
        "chat": {"id": -100777, "title": "新群", "type": "supergroup"},
        "from": {"id": 42, "first_name": "张三"},
        "old_chat_member": {"status": "administrator", "user": {"id": 999}},
        "new_chat_member": {"status": "kicked", "user": {"id": 999}}}}
    tb.sync_bot_chat_from_event(bid, tb.event_from_update(upd_kick))
    assert tb.bot_chat_allowed(bid, "-100777") is None
    assert len(tb.list_bot_chats(bid)) == 1

    # 群消息自动登记（机器人早已在群内但没收到 my_chat_member 时兜底）
    upd_msg = {"update_id": 3, "message": {
        "chat": {"id": -100888, "title": "自动登记群", "type": "group"},
        "from": {"id": 7, "first_name": "李四"}, "message_id": 5, "text": "hi"}}
    tb.sync_bot_chat_from_event(bid, tb.event_from_update(upd_msg))
    assert tb.bot_chat_allowed(bid, "-100888")["title"] == "自动登记群"

    # 2) 群管动作守卫：未拉入的群 / 私聊 ID 一律拦截且不调用 Telegram API
    calls = []

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append((method, payload or {}))
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    flow = tb.create_bot({"name": "目标校验", "bot_type": "flow", "token": "123456:ABCDEF",
                          "graph": {"nodes": [
                              _node("t", "trigger.command", command="/op"),
                              _node("a", "action.group_settings", action="全员禁言",
                                    chat_id="{{args}}"),
                              _node("t2", "trigger.command", command="/ann"),
                              _node("a2", "action.announce", chat_id="-100555, -100666",
                                    text="公告"),
                          ], "edges": [
                              {"id": "e1", "from": "t", "to": "a", "branch": "", "data": ""},
                              {"id": "e2", "from": "t2", "to": "a2", "branch": "", "data": ""},
                          ]}})
    fid = flow["id"]
    tb.record_bot_chat(fid, "-100555", title="已加入群", chat_type="supergroup", added_by="777")

    def run(args, uid="777"):
        calls.clear()
        res = tb.run_graph(flow, {"type": "command", "command": "/op",
                                  "text": "/op " + args, "args": args, "chat_id": "555",
                                  "chat_type": "private", "user_id": uid,
                                  "source": "telegram"}, dry_run=False)
        return res, [(s["type"], s["status"], s.get("detail", "")) for s in res["steps"]]

    # 拉入者操作已加入群 → 放行
    res, st = run("-100555")
    assert [x[1] for x in st if x[0] == "action.group_settings"] == ["ok"]
    assert calls and calls[0][0] == "setChatPermissions"
    # 非拉入者 / 非管理员 → 权限拦截
    res, st = run("-100555", uid="888")
    assert [x[1] for x in st if x[0] == "action.group_settings"] == ["blocked"]
    assert "权限拦截" in [x[2] for x in st if x[0] == "action.group_settings"][0]
    assert "setChatPermissions" not in [m for m, _ in calls]
    # 未拉入的群 / 私聊 ID（即使填了 chat_id）→ 目标群拦截
    for bad in ("-100999", "555"):
        res, st = run(bad)
        st_a = [x for x in st if x[0] == "action.group_settings"][0]
        assert st_a[1] == "blocked" and "仅可操作已将机器人拉入的群组 / 频道" in st_a[2]
        assert "setChatPermissions" not in [m for m, _ in calls]
    # 多目标公告只要有一个不在白名单内就整体拦截（只发拦截提示，不向任何目标发公告）
    calls.clear()
    res = tb.run_graph(flow, {"type": "command", "command": "/ann", "text": "/ann",
                              "chat_id": "-100555", "chat_type": "supergroup",
                              "user_id": "777", "source": "telegram"}, dry_run=False)
    assert [s["status"] for s in res["steps"] if s["type"] == "action.announce"] == ["blocked"]
    assert not any(m == "sendMessage" and pl.get("text") == "公告" for m, pl in calls)
    assert not any(m == "pinChatMessage" for m, _ in calls)

    # 退出群后从白名单移除
    res = tb.run_graph(flow, {"type": "command", "command": "/op", "text": "/op -100555",
                              "args": "-100555", "chat_id": "555", "chat_type": "private",
                              "user_id": "777", "source": "telegram"}, dry_run=False)
    assert res["steps"][-1]["status"] == "ok"
    tb.mark_bot_chat_left(fid, "-100555")
    res, st = run("-100555")
    assert [x[1] for x in st if x[0] == "action.group_settings"] == ["blocked"]


def test_group_manager_template_and_chat_picker_flow(monkeypatch):
    """群管理模板：私聊只列机器人被拉入的群 / 频道，按所选群操作；群内 /group 管理当前群。"""
    tpl = tb.template_graph("group")
    ids = [n["id"] for n in tpl["nodes"]]
    assert len(ids) == len(set(ids))
    types = {n["type"] for n in tpl["nodes"]}
    for req in ("action.chat_picker", "action.announce", "action.announce_media",
                "action.forum_topic", "action.purge_messages", "action.invite_link",
                "action.member_manage", "action.group_settings", "action.chat_info",
                "action.pin_message", "action.input",
                "trigger.my_chat_member",
                "trigger.command"):
        assert req in types, req
    # 所有出边都指向存在的节点
    for e in tpl["edges"]:
        assert e["from"] in ids and e["to"] in ids
    assert any(n["type"] == "action.chat_picker" and n["params"].get("prefix") == "gm_sel"
               for n in tpl["nodes"])
    # 面板回调统一使用 gm_xxx:chat_id，动作节点不能把私聊 chat_id 写死
    for n in tpl["nodes"]:
        cbk = str(n["params"].get("callback", ""))
        if n["type"] == "trigger.callback" and cbk.startswith("gm_") and cbk != "gm_sel_back":
            assert ":" in cbk
    action_text = " ".join(str(n["params"].get("chat_id", "")) for n in tpl["nodes"]
                           if n["type"] in ("action.group_settings", "action.chat_info",
                                            "action.member_manage", "action.announce"))
    assert "{{cb_p1}}" in action_text

    bot = tb.create_bot({"name": "群管模板", "bot_type": "group", "graph": tpl})
    bid = bot["id"]

    def run(ev):
        return tb.run_graph(bot, ev, dry_run=True)

    # 私聊 /group：还没有拉入任何群时给出引导
    priv = {"type": "command", "command": "/group", "text": "/group", "chat_type": "private",
            "chat_id": "555", "user_id": "777", "source": "sim"}
    r = run(priv)
    steps = {s["type"]: s for s in r["steps"]}
    assert steps["action.chat_picker"]["status"] == "ok"
    assert "还没有可管理的群组" in "\n".join(r["replies"])

    # 拉入两个群：777 拉入的 + 其他人拉入的（同一会话里应过滤）
    tb.record_bot_chat(bid, "-100999", title="我的测试群", chat_type="supergroup",
                       added_by="777", added_by_name="管理员")
    tb.record_bot_chat(bid, "-100888", title="他人拉入群", chat_type="group",
                       added_by="888")
    r2 = run(priv)
    kb = r2["cards"][0]["markup"]["inline_keyboard"]
    datas = [b["callback_data"] for row in kb for b in row]
    assert "gm_sel:-100999" in datas
    assert "gm_sel:-100888" not in datas
    assert "-100999" in r2["replies"][0] and "我的测试群" in r2["replies"][0]

    # 全局管理员可看到全部已加入群
    tb.set_bot_admin(bid, "777", "管理员")
    r2b = run(priv)
    datas2 = [b["callback_data"] for row in r2b["cards"][0]["markup"]["inline_keyboard"]
              for b in row]
    assert "gm_sel:-100999" in datas2 and "gm_sel:-100888" in datas2

    # 点击群组按钮 → 进入面板：按钮回调携带所选群 ID
    sel = {"type": "callback", "callback": "gm_sel:-100999", "chat_type": "private",
           "chat_id": "555", "user_id": "777", "source": "sim"}
    r3 = run(sel)
    panel = r3["replies"][-1]
    assert "-100999" in panel
    pkb = r3["cards"][-1]["markup"]["inline_keyboard"]
    pdata = [b["callback_data"] for row in pkb for b in row]
    assert "gm_info:-100999" in pdata and "gm_announce:-100999" in pdata
    assert "gm_info:-100888" not in pdata

    # 面板动作作用于所选群而不是私聊 ID
    r4 = run({"type": "callback", "callback": "gm_info:-100999", "chat_type": "private",
              "chat_id": "555", "user_id": "777", "source": "sim"})
    info = [s for s in r4["steps"] if s["type"] == "action.chat_info"][0]
    assert info["status"] == "ok" and "-100999" in info["detail"]
    # 发布公告改为先在聊天里动态输入公告内容，不再写死
    r5 = run({"type": "callback", "callback": "gm_announce:-100999", "chat_type": "private",
              "chat_id": "555", "user_id": "777", "source": "sim"})
    inp5 = [s for s in r5["steps"] if s["type"] == "action.input"]
    assert inp5 and inp5[0]["status"] == "ok", r5["steps"]
    assert not [s for s in r5["steps"] if s["type"] == "action.announce"]
    assert "请发送公告内容" in "\n".join(r5["replies"])

    # 真实模式：动态输入 → 保存待续会话 → 用户下一条消息写入变量 → 执行公告动作
    calls = []

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append((method, payload or {}))
        if method == "getChat":
            return {"ok": True, "result": {"id": -100999, "title": "我的测试群",
                                           "type": "supergroup", "username": "testgrp"}}
        if method == "sendMessage":
            return {"ok": True, "result": {"message_id": 1}}
        if method == "createForumTopic":
            return {"ok": True, "result": {"message_thread_id": 66}}
        if method == "createChatInviteLink":
            return {"ok": True, "result": {"invite_link": "https://t.me/+live"}}
        if method == "getChatAdministrators":
            return {"ok": True, "result": [
                {"user": {"id": 10, "first_name": "张三"}, "status": "creator"},
                {"user": {"id": 20, "first_name": "李四"}, "status": "administrator",
                 "custom_title": "值班"}]}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_call_api)

    # 1) 发布公告：点击按钮 → 提示输入 → 文本消息 → 发布到所选群
    calls.clear()
    r_ann1 = tb.run_graph(bot, {"type": "callback", "callback": "gm_announce:-100999",
                                "chat_type": "private", "chat_id": "555",
                                "user_id": "901", "source": "sim", "message_id": 1},
                          dry_run=False)
    assert [s["type"] for s in r_ann1["steps"]] == ["trigger.callback", "action.input"]
    assert any(m == "sendMessage" and "请发送公告内容" in str(pl.get("text", ""))
               for m, pl in calls)
    assert tb._input_get(bid, "555", "901") is not None
    calls.clear()
    r_ann2 = tb.run_graph(bot, {"type": "message", "text": "今晚八点开会", "chat_type": "private",
                                "chat_id": "555", "user_id": "901", "source": "sim",
                                "message_id": 2}, dry_run=False)
    assert [s["type"] for s in r_ann2["steps"]] == ["action.input", "action.announce"], r_ann2
    ann = r_ann2["steps"][1]
    assert ann["status"] == "ok" and "-100999" in ann["detail"]
    assert any(m == "sendMessage" and "今晚八点开会" in str(pl.get("text", ""))
               for m, pl in calls)
    assert tb._input_get(bid, "555", "901") is None

    # 2) 修改群名称：动态输入后调用 setChatTitle
    calls.clear()
    r_t1 = tb.run_graph(bot, {"type": "callback", "callback": "gm_settitle:-100999",
                              "chat_type": "private", "chat_id": "555",
                              "user_id": "902", "source": "sim"}, dry_run=False)
    assert [s["type"] for s in r_t1["steps"]] == ["trigger.callback", "action.input"]
    r_t2 = tb.run_graph(bot, {"type": "message", "text": "改名后的群", "chat_type": "private",
                              "chat_id": "555", "user_id": "902", "source": "sim",
                              "message_id": 3}, dry_run=False)
    assert [s["type"] for s in r_t2["steps"]] == ["action.input", "action.group_settings"]
    gs = r_t2["steps"][1]
    assert gs["status"] == "ok"
    assert any(m == "setChatTitle" and pl.get("title") == "改名后的群"
               and str(pl.get("chat_id")) == "-100999" for m, pl in calls)

    # 3) 群设置里的「管理员列表」「邀请链接」必须在聊天里返回实际内容（不能只弹 操作成功）
    calls.clear()
    r_adm = tb.run_graph(bot, {"type": "callback", "callback": "gm_admins:-100999",
                               "chat_type": "private", "chat_id": "555",
                               "user_id": "908", "source": "sim"}, dry_run=False)
    adm_step = [s for s in r_adm["steps"] if s["type"] == "action.group_settings"][0]
    assert adm_step["status"] == "ok"
    assert any(m == "sendMessage" and "管理员列表（2 人）" in str(pl.get("text", ""))
               and "张三" in str(pl.get("text", "")) and "李四" in str(pl.get("text", ""))
               for m, pl in calls)
    calls.clear()
    r_inv1 = tb.run_graph(bot, {"type": "callback", "callback": "gm_invite:-100999",
                                "chat_type": "private", "chat_id": "555",
                                "user_id": "908", "source": "sim"}, dry_run=False)
    assert [s["type"] for s in r_inv1["steps"]] == ["trigger.callback", "action.input"]
    r_inv2 = tb.run_graph(bot, {"type": "message", "text": "活动链接", "chat_type": "private",
                                "chat_id": "555", "user_id": "908", "source": "sim",
                                "message_id": 8}, dry_run=False)
    assert [s["type"] for s in r_inv2["steps"]] == ["action.input", "action.invite_link"]
    assert any(m == "createChatInviteLink" and pl.get("name") == "活动链接"
               for m, pl in calls)
    assert any(m == "sendMessage" and "https://t.me/+live" in str(pl.get("text", ""))
               for m, pl in calls)

    # 4) 成员管理：动态输入用户 ID → 禁言所选群成员
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_mute:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "903",
                       "source": "sim"}, dry_run=False)
    r_m2 = tb.run_graph(bot, {"type": "message", "text": "12345", "chat_type": "private",
                              "chat_id": "555", "user_id": "903", "source": "sim",
                              "message_id": 4}, dry_run=False)
    assert [s["type"] for s in r_m2["steps"]] == ["action.input", "action.member_manage"]
    mm = r_m2["steps"][1]
    assert mm["status"] == "ok"
    assert any(m == "restrictChatMember" and str(pl.get("chat_id")) == "-100999"
               and str(pl.get("user_id")) == "12345" for m, pl in calls)

    # 4) 批量删除：动态输入消息 ID 列表
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_purgemenu:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "904",
                       "source": "sim"}, dry_run=False)
    r_p2 = tb.run_graph(bot, {"type": "message", "text": "11 12 13", "chat_type": "private",
                              "chat_id": "555", "user_id": "904", "source": "sim",
                              "message_id": 5}, dry_run=False)
    ptypes = [s["type"] for s in r_p2["steps"]]
    assert ptypes == ["action.input", "action.purge_messages", "action.reply"], r_p2["steps"]
    pg2 = r_p2["steps"][1]
    assert pg2["status"] == "ok"
    assert any(m == "deleteMessages" and str(pl.get("chat_id")) == "-100999"
               and list(pl.get("message_ids") or []) == [11, 12, 13]
               for m, pl in calls)

    # 5) 图文公告：连续两次动态输入（媒体地址 + 说明，说明输入 - 表示不带说明）
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_announce_media:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "905",
                       "source": "sim"}, dry_run=False)
    r_med2 = tb.run_graph(bot, {"type": "message", "text": "https://x/a.jpg",
                                "chat_type": "private", "chat_id": "555", "user_id": "905",
                                "source": "sim", "message_id": 6}, dry_run=False)
    assert [s["type"] for s in r_med2["steps"]] == ["action.input", "action.input"], r_med2
    assert "图文公告的说明文字" in "\n".join(r_med2["replies"])
    r_med3 = tb.run_graph(bot, {"type": "message", "text": "-", "chat_type": "private",
                                "chat_id": "555", "user_id": "905", "source": "sim",
                                "message_id": 7}, dry_run=False)
    assert [s["type"] for s in r_med3["steps"]] == ["action.input", "action.announce_media"]
    am = r_med3["steps"][1]
    assert am["status"] == "ok"
    assert any(m == "sendPhoto" and pl.get("photo") == "https://x/a.jpg"
               and not pl.get("caption") and str(pl.get("chat_id")) == "-100999"
               for m, pl in calls)

    # 6) 取消输入：点取消按钮不执行后续动作且清除待续会话
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_topic:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "906",
                       "source": "sim"}, dry_run=False)
    assert tb._input_get(bid, "555", "906") is not None
    r_cancel = tb.run_graph(bot, {"type": "callback", "callback": "/cancel",
                                  "chat_type": "private", "chat_id": "555",
                                  "user_id": "906", "source": "sim"}, dry_run=False)
    assert r_cancel["steps"][0]["detail"] == "用户取消输入"
    assert "已取消输入" in "\n".join(r_cancel["replies"])
    assert tb._input_get(bid, "555", "906") is None
    assert not any(m == "createForumTopic" for m, _ in calls)

    # 7) 新命令放弃等待输入并交由正常触发器继续处理
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_topic:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "907",
                       "source": "sim"}, dry_run=False)
    assert tb._input_get(bid, "555", "907") is not None
    r_abandon = tb.run_graph(bot, {"type": "command", "command": "/group", "text": "/group",
                                   "chat_type": "private", "chat_id": "555",
                                   "user_id": "907", "source": "sim"}, dry_run=False)
    assert tb._input_get(bid, "555", "907") is None
    assert any(s["type"] == "action.chat_picker" for s in r_abandon["steps"])

    # 群内 /group：直接管理当前群（不经过私聊列表）
    r6 = run({"type": "command", "command": "/group", "text": "/group",
              "chat_type": "supergroup", "chat_id": "-100888", "user_id": "777",
              "source": "sim"})
    assert "action.chat_picker" not in [s["type"] for s in r6["steps"]]
    assert "-100888" in r6["replies"][-1]

    # 新卡片命令：/purge 批量删除、/mute 禁言、/topic 等回调同理
    r7 = run({"type": "command", "command": "/purge", "text": "/purge 11 12 13",
              "args": "11 12 13", "chat_type": "supergroup", "chat_id": "-100888",
              "user_id": "777", "source": "sim"})
    pg = [s for s in r7["steps"] if s["type"] == "action.purge_messages"][0]
    assert pg["status"] == "ok" and "11, 12, 13" in pg["detail"]
    r8 = run({"type": "command", "command": "/mute", "text": "/mute 12345",
              "args": "12345", "chat_type": "supergroup", "chat_id": "-100888",
              "user_id": "777", "source": "sim"})
    mm = [s for s in r8["steps"] if s["type"] == "action.member_manage"][0]
    assert mm["status"] == "ok" and "12345" in mm["detail"] and "-100888" in mm["detail"]

    # 独立导出包与前端同步
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    for key in ("tgbot_bot_chats", "action.chat_picker", "sync_bot_chat",
                "仅可操作已将机器人拉入的群组",
                "tgbot_input_pending", "action.input", "等待用户输入"):
        assert key in tge._STANDALONE_BOT_PY, key
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert '"action.chat_picker": "action:groupmgr"' in js
    assert 'type: "action.chat_picker"' in js
    assert '"action.input": "action:interact"' in js
    assert 'type: "action.input"' in js


def test_template_overlay_ui_and_meta_templates():
    # 后端 meta 为全部 Bot 类型下发模板节点图（大悬浮框展示与一键应用的数据来源）
    m = tb.meta()
    ids = [t["id"] for t in tb.BOT_TYPES]
    assert m["templates"] and set(m["templates"].keys()) == set(ids)
    for tid in ids:
        g = m["templates"][tid]
        assert isinstance(g.get("nodes"), list) and isinstance(g.get("edges"), list)
    assert "group" in ids and "test_all" in ids

    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    for key in ("tgbTplAllBtn", "function tgbTplOpen", "function tgbTplRender",
                "function tgbTplApply", "function tgbTplAddCat", "function tgbTplDelCat",
                "function tgbTplAssign", "ide.tgbot.tplCats", "tgbTplFloat", "tgbTplNewCatName",
                "tgb-tpl-ghost", "tgb-tpl-drop-on", "tgb-tpl-group", "tplDrag",
                "自定义分类", "全部模板", "tgbTplNewCatRow", "on(\"tgbTplAllBtn\", \"click\", tgbTplOpen)"):
        assert key in js, key
    # 前端脚本必须通过语法校验，避免卡片的重复片段导致整页脚本报 SyntaxError
    try:
        import esprima
    except Exception:
        esprima = None
    if esprima:
        esprima.parseScript(js)
    # 分类归属改为拖拽，卡片上不再提供分类下拉框
    assert "tgb-tpl-cat-sel" not in js
    assert "<select" not in js[js.index("function tgbTplRender"):js.index("function tgbRenderApp")]
    css = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "css",
                            "65_TG_Bot_可视化编排.css"), encoding="utf-8").read()
    for key in (".tgb-tpl-float", ".tgb-tpl-addcat", ".tgb-tpl-ghost", ".tgb-tpl-drop-on",
                ".tgb-tpl-newcat-row", ".tgb-tpl-empty-cat"):
        assert key in css, key
    assert ".tgb-tpl-cat-sel" not in css


def test_node_contextmenu_opens_float_editor():
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    start = js.index('nbox.addEventListener("contextmenu"')
    block = js[start:start + 900]
    assert 'if (!nodeEl) return;' in block
    assert "e.preventDefault();" in block
    assert "TGB.selectedId = n.id" in block
    assert "tgbRenderInspector();" in block
    assert "if (!TGB.floatOpen) tgbFloatOpen();" in block
    assert "右键打开悬浮编辑窗口" in js
    try:
        import esprima
    except Exception:
        esprima = None
    if esprima:
        esprima.parseScript(js)


def test_group_module_badge_counts_groups_and_channels():
    """「群组与权限」侧栏角标显示机器人所在群组与频道数量。"""
    bot = tb.create_bot({
        "name": "群角标测试", "bot_type": "flow",
        "graph": {"nodes": [_node("g1", "action.group_settings", chat_id="-100111")], "edges": []},
    })
    bid = bot["id"]
    tb.record_bot_chat(bid, "-100222", title="普通群", chat_type="group")
    tb.record_bot_chat(bid, "-100333", title="测试频道", chat_type="channel")
    sch = tba.build_schema(tb.get_bot(bid))
    grp = [m for m in sch["modules"] if m["key"] == "group"][0]
    assert grp["badge"] == "2群·1频道"
    assert sch["stats"]["groups"] == 2 and sch["stats"]["channels"] == 1
    # 没有群 / 频道时不显示角标
    empty = tb.create_bot({
        "name": "群角标空", "bot_type": "flow",
        "graph": {"nodes": [_node("g1", "action.group_settings")], "edges": []},
    })
    sch2 = tba.build_schema(tb.get_bot(empty["id"]))
    grp2 = [m for m in sch2["modules"] if m["key"] == "group"][0]
    assert grp2["badge"] == 0


def test_group_chats_cached_in_db_and_static_ui_update(monkeypatch):
    """群组详情写入独立库缓存：重复进入不再请求 Telegram；操作后缓存同步更新。"""
    bot = tb.create_bot({
        "name": "群缓存测试", "bot_type": "flow",
        "graph": {"nodes": [_node("g1", "action.group_settings", chat_id="-100555666")], "edges": []},
    })
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:CACHETOKEN"})
    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append({"method": method, "payload": payload or {}})
        p = payload or {}
        if method == "getMe":
            return {"ok": True, "result": {"id": 999}}
        if method == "getChat":
            return {"ok": True, "result": {
                "id": p.get("chat_id"), "title": "实时群名", "type": "supergroup",
                "description": "实时简介", "permissions": {"can_send_messages": True},
                "pinned_message": {"message_id": 1, "text": "旧置顶"}}}
        if method == "getChatMember":
            return {"ok": True, "result": {"status": "administrator", "can_manage_chat": True}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)

    # 首次：没有缓存 -> 实时请求 Telegram 并写入数据库
    d1 = tba.group_chats(bid)
    assert d1["ok"] and d1["cached"] is False and d1["synced_at"] > 0
    assert calls and d1["chats"][0]["title"] == "实时群名"
    conn = tb._bot_conn(bid)
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM tgbot_bot_chat_cache WHERE bot_id=?", (bid,)).fetchone()[0]
    finally:
        conn.close()
    assert cnt == 1

    # 再次进入：直接读数据库缓存，不再请求 Telegram
    n1 = len(calls)
    d2 = tba.group_chats(bid)
    assert len(calls) == n1 and d2["cached"] is True
    assert d2["chats"][0]["title"] == "实时群名" and d2["chats"][0]["description"] == "实时简介"

    # 群管理操作只更新缓存，不额外触发群信息查询
    r = tba.manage_group(bid, {"chat_id": "-100555666", "action": "rename", "title": "改名后的群"})
    assert r["ok"] and r.get("title") == "改名后的群"
    n2 = len(calls)
    d3 = tba.group_chats(bid)
    assert len(calls) == n2 and d3["cached"] is True and d3["chats"][0]["title"] == "改名后的群"

    r = tba.manage_group(bid, {"chat_id": "-100555666", "action": "desc", "description": "新简介"})
    assert r["ok"] and r.get("description") == "新简介"
    r = tba.manage_group(bid, {"chat_id": "-100555666", "action": "mute_all"})
    assert r["ok"]
    r = tba.manage_group(bid, {"chat_id": "-100555666", "action": "pin", "message_id": "88"})
    assert r["ok"]
    n3 = len(calls)
    d4 = tba.group_chats(bid)
    c0 = d4["chats"][0]
    assert len(calls) == n3 and d4["cached"] is True
    assert c0["description"] == "新简介" and c0["muted_all"] is True
    assert c0["pinned_message_id"] == "88"
    tba.manage_group(bid, {"chat_id": "-100555666", "action": "unpin", "message_id": "88"})
    d5 = tba.group_chats(bid)
    assert d5["chats"][0]["pinned_message_id"] == ""

    # 手动刷新：重新实时查询 Telegram 并更新缓存
    n4 = len(calls)
    d6 = tba.group_chats(bid, refresh=True)
    assert len(calls) > n4 and d6["cached"] is False

    # 路由支持 ?refresh=1 强制刷新
    import os
    html = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "tgbot",
                             "admin.html"), encoding="utf-8").read()
    assert "/groups/chats" in html and "?refresh=1" in html
    assert "grpLoadChats(true)" in html and "grpLoadChats(false)" in html
    assert "正在读取已缓存的群组 / 频道" in html and "正在从 Telegram 刷新群组 / 频道" in html
    assert 'data-grp-cur="title"' in html and "grpSetCur" in html
    start = html.index("function grpRunOp")
    end = html.index("function renderGroup", start)
    assert "grpLoadChats(" not in html[start:end]
    assert "该分类" not in html[start:end]


def test_group_topic_failure_feedback_and_new_panel_ops(monkeypatch):
    """创建话题失败必须在聊天里明确提示；面板补齐取消置顶 / 发消息 / 解除封禁。"""
    tpl = tb.template_graph("group")
    cbs = {str(n.get("params", {}).get("callback") or "") for n in tpl["nodes"]
           if n["type"] == "trigger.callback"}
    for req in ("gm_unpin:", "gm_send:", "gm_unban:"):
        assert req in cbs, req
    bot = tb.create_bot({"name": "话题测试", "bot_type": "group", "graph": tpl})
    bid = bot["id"]
    tb.record_bot_chat(bid, "-100999", title="话题群", chat_type="supergroup",
                       added_by="777")
    calls = []
    topic_ok = {"value": False}

    def fake_call_api(token, method, payload=None, api_base="", proxy="", timeout=0):
        calls.append((method, dict(payload or {})))
        if method == "sendMessage":
            return {"ok": True, "result": {"message_id": 1}}
        if method == "createForumTopic":
            if not topic_ok["value"]:
                return {"ok": False, "error": "该群未开启「话题」功能：请在群设置中开启「话题」"}
            return {"ok": True, "result": {"message_thread_id": 88}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_call_api)
    r1 = tb.run_graph(bot, {"type": "callback", "callback": "gm_topic:-100999",
                            "chat_type": "private", "chat_id": "555", "user_id": "777",
                            "source": "telegram", "message_id": 1}, dry_run=False)
    assert [s["type"] for s in r1["steps"]] == ["trigger.callback", "action.input"]
    calls.clear()
    r2 = tb.run_graph(bot, {"type": "message", "text": "新话题", "chat_type": "private",
                            "chat_id": "555", "user_id": "777", "source": "telegram",
                            "message_id": 2}, dry_run=False)
    assert [s["type"] for s in r2["steps"]] == ["action.input", "action.forum_topic"], r2
    assert r2["error"] and "话题" in r2["error"]
    assert any(m == "sendMessage" and "创建话题失败" in str(pl.get("text", ""))
               and "话题" in str(pl.get("text", "")) for m, pl in calls), calls
    assert tb._input_get(bid, "555", "777") is None
    # 成功后回复话题 ID
    topic_ok["value"] = True
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_topic:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "777",
                       "source": "telegram"}, dry_run=False)
    r3 = tb.run_graph(bot, {"type": "message", "text": "成功话题", "chat_type": "private",
                            "chat_id": "555", "user_id": "777", "source": "telegram",
                            "message_id": 3}, dry_run=False)
    assert [s["type"] for s in r3["steps"]] == ["action.input", "action.forum_topic"]
    assert not r3["error"] and "ID 88" in "\n".join(r3["replies"])
    assert any(m == "createForumTopic" and pl.get("name") == "成功话题"
               and str(pl.get("chat_id")) == "-100999" for m, pl in calls)

    # 面板发送普通消息：不置顶、发到目标群而不是私聊
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_send:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "777",
                       "source": "telegram"}, dry_run=False)
    r4 = tb.run_graph(bot, {"type": "message", "text": "大家好", "chat_type": "private",
                            "chat_id": "555", "user_id": "777", "source": "telegram",
                            "message_id": 4}, dry_run=False)
    assert [s["type"] for s in r4["steps"]] == ["action.input", "action.announce"], r4
    assert any(m == "sendMessage" and pl.get("text") == "大家好"
               and str(pl.get("chat_id")) == "-100999" for m, pl in calls)
    assert not any(m == "pinChatMessage" for m, _ in calls)

    # 取消置顶
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_unpin:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "777",
                       "source": "telegram"}, dry_run=False)
    r5 = tb.run_graph(bot, {"type": "message", "text": "150", "chat_type": "private",
                            "chat_id": "555", "user_id": "777", "source": "telegram",
                            "message_id": 5}, dry_run=False)
    assert [s["type"] for s in r5["steps"]] == ["action.input", "action.pin_message"]
    assert any(m == "unpinChatMessage" and pl.get("message_id") == 150
               and str(pl.get("chat_id")) == "-100999" for m, pl in calls)

    # 解除封禁
    calls.clear()
    tb.run_graph(bot, {"type": "callback", "callback": "gm_unban:-100999",
                       "chat_type": "private", "chat_id": "555", "user_id": "777",
                       "source": "telegram"}, dry_run=False)
    r6 = tb.run_graph(bot, {"type": "message", "text": "12345", "chat_type": "private",
                            "chat_id": "555", "user_id": "777", "source": "telegram",
                            "message_id": 6}, dry_run=False)
    assert [s["type"] for s in r6["steps"]] == ["action.input", "action.member_manage"]
    assert any(m == "unbanChatMember" and pl.get("user_id") == 12345
               and str(pl.get("chat_id")) == "-100999" for m, pl in calls)


def test_backend_group_announce_media_topic_purge(monkeypatch):
    """后台群卡片补齐解析模式 / 置顶公告、图文公告、论坛话题、批量删除。"""
    bot = tb.create_bot({
        "name": "后台新功能", "bot_type": "flow",
        "graph": {"nodes": [_node("g1", "action.group_settings", chat_id="-100777888")],
                  "edges": []},
    })
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:BACKENDTOKEN"})
    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append({"method": method, "payload": payload or {}})
        if method in ("sendMessage", "sendPhoto", "sendVideo", "sendDocument",
                      "createForumTopic"):
            return {"ok": True, "result": {"message_id": 66, "message_thread_id": 88}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)

    # 解析模式 + 置顶 + 静音
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "send",
                               "text": "<b>公告</b>", "parse_mode": "HTML",
                               "pin": True, "silent": True})
    assert r["ok"] and r["pinned"] is True and r["message_id"] == 66
    sm = calls[-2]
    assert sm["method"] == "sendMessage" and sm["payload"]["parse_mode"] == "HTML"
    assert sm["payload"]["disable_notification"] is True
    assert calls[-1]["method"] == "pinChatMessage" and calls[-1]["payload"]["message_id"] == 66
    # 非法解析模式被忽略
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "send",
                               "text": "x", "parse_mode": "Evil"})
    assert r["ok"] and "parse_mode" not in calls[-1]["payload"]

    # 图文公告（图片 + Markdown 说明 + 置顶）
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "send_media",
                               "media_type": "图片", "media": "https://x/a.jpg",
                               "caption": "*图文*", "parse_mode": "Markdown", "pin": True})
    assert r["ok"] and r["pinned"] is True
    sp = calls[-2]
    assert sp["method"] == "sendPhoto" and sp["payload"]["photo"] == "https://x/a.jpg"
    assert sp["payload"]["caption"] == "*图文*" and sp["payload"]["parse_mode"] == "Markdown"
    assert calls[-1]["method"] == "pinChatMessage"
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "send_media",
                               "media_type": "视频", "media": "file_id_1", "caption": ""})
    assert r["ok"] and calls[-1]["method"] == "sendVideo"
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "send_media",
                                  "media_type": "图片", "media": ""})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "send_media",
                                  "media_type": "未知", "media": "x"})["ok"] is False

    # 论坛话题：创建 / 编辑 / 关闭 / 重开 / 删除
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "topic",
                               "op": "创建话题", "name": "新话题"})
    assert r["ok"] and r["topic_id"] == "88"
    assert calls[-1]["method"] == "createForumTopic" and calls[-1]["payload"]["name"] == "新话题"
    for op, method in (("编辑话题", "editForumTopic"), ("关闭话题", "closeForumTopic"),
                       ("重开话题", "reopenForumTopic"), ("删除话题", "deleteForumTopic")):
        r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "topic",
                                   "op": op, "topic_id": "88", "name": "改名话题"})
        assert r["ok"], (op, r)
        assert calls[-1]["method"] == method and calls[-1]["payload"]["message_thread_id"] == 88
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "topic",
                                  "op": "创建话题", "name": ""})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "topic",
                                  "op": "关闭话题", "topic_id": "abc"})["ok"] is False

    # 批量删除消息
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "purge",
                               "message_ids": "11 12,13，14"})
    assert r["ok"] and r["deleted"] == 4
    assert calls[-1]["method"] == "deleteMessages" and calls[-1]["payload"]["message_ids"] == [11, 12, 13, 14]
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "purge",
                                  "message_ids": "11 abc"})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "purge",
                                  "message_ids": ""})["ok"] is False
    assert tba.manage_group(bid, {"chat_id": "-100777888", "action": "purge",
                                  "message_ids": " ".join(str(x) for x in range(1, 102))})["ok"] is False

    # 解除封禁成员操作
    r = tba.manage_group(bid, {"chat_id": "-100777888", "action": "member",
                               "user_id": "7", "op": "解除封禁"})
    assert r["ok"] and calls[-1]["method"] == "unbanChatMember"

    # 后台页面包含新卡片与交互
    import os
    html = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "tgbot",
                             "admin.html"), encoding="utf-8").read()
    for key in ("图文公告", "论坛话题", "批量删除消息", 'data-op="send_media"',
                'data-op="topic"', 'data-op="purge"', "parse_mode", "send_pin"):
        assert key in html, key
    # 独立导出包仍可编译
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")


def test_group_messages_recorded_paginated_and_routed():
    """机器人加入群后收到的用户消息写入独立库，后台按群分页读取并支持编辑更新 / 媒体占位。"""
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp

    bot = tb.create_bot({"name": "群消息记录", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    cid = "-100999000"
    for i in range(1, 13):
        ev = {"type": "message", "chat_id": cid, "chat_type": "supergroup",
              "message_id": str(100 + i), "user_id": str(20 + i),
              "first_name": "用户" + str(i), "username": "u" + str(i),
              "text": "" if i == 3 else ("群消息 " + str(i)),
              "media_type": "photo" if i == 3 else "", "caption": ""}
        assert tb.record_group_message(bid, ev) is True

    # 私聊消息 / 非消息事件不记录
    assert tb.record_group_message(bid, {"type": "message", "chat_id": "7",
                                         "chat_type": "private", "message_id": "1",
                                         "text": "私聊", "user_id": "2"}) is False
    assert tb.record_group_message(bid, {"type": "newmember", "chat_id": cid,
                                         "chat_type": "supergroup", "message_id": "1"}) is False

    # 编辑消息更新原记录内容，不新增行
    assert tb.record_group_message(bid, {"type": "edited_message", "chat_id": cid,
                                         "chat_type": "supergroup", "message_id": "101",
                                         "user_id": "21", "first_name": "用户1",
                                         "username": "u1", "text": "已编辑",
                                         "media_type": ""}) is True

    d = tba.group_messages(bid, {"chat_id": cid, "limit": 5, "offset": 0})
    assert d["ok"] and d["total"] == 12 and len(d["items"]) == 5
    assert d["items"][0]["message_id"] == "112" and d["items"][4]["message_id"] == "108"
    all_items = tba.group_messages(bid, {"chat_id": cid, "limit": 20, "offset": 0})["items"]
    assert any(x["message_id"] == "101" and x["text"] == "已编辑" for x in all_items)
    media = [x for x in all_items if x["message_id"] == "103"]
    assert media and media[0]["text"] == "[图片]"
    page3 = tba.group_messages(bid, {"chat_id": cid, "limit": 5, "offset": 10})
    assert len(page3["items"]) == 2

    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.get("/api/tgbot/admin/%s/groups/messages?chat_id=%s&limit=5&offset=0"
                   % (bid, cid)).get_json()
    assert r["ok"] and r["total"] == 12 and len(r["items"]) == 5
    bad = client.get("/api/tgbot/admin/%s/groups/messages" % bid).get_json()
    assert bad["ok"] is False


def test_group_message_forward_origin_recorded():
    """转发消息记录转发来源（forward_origin / 旧 forward_* 字段），后台列表返回该字段。"""
    bot = tb.create_bot({"name": "转发来源", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    cid = "-100999111"

    # Bot API 7.0+：频道转发（带作者签名）
    upd_ch = {"message": {
        "message_id": 301, "date": 1700000000,
        "chat": {"id": cid, "type": "supergroup"},
        "from": {"id": 5, "first_name": "张三", "username": "zs"},
        "video": {"file_id": "vid-1", "file_unique_id": "vu1", "file_name": "a.mp4"},
        "caption": "转发视频",
        "forward_origin": {"type": "channel", "date": 1699999999,
                           "chat": {"id": -100123, "type": "channel",
                                    "title": "资源频道", "username": "reschan"},
                           "message_id": 9, "author_signature": "小编"},
    }}
    ev = tb.event_from_update(upd_ch)
    assert ev["forward_from"] == "资源频道 @reschan（小编）"
    assert tb.record_group_message(bid, ev) is True

    # 隐藏转发用户
    upd_hidden = {"message": {
        "message_id": 302, "date": 1700000001,
        "chat": {"id": cid, "type": "supergroup"},
        "from": {"id": 6, "first_name": "李四"},
        "text": "匿名转发",
        "forward_origin": {"type": "hidden_user", "date": 1700000000,
                           "sender_user_name": "神秘人"},
    }}
    ev2 = tb.event_from_update(upd_hidden)
    assert ev2["forward_from"] == "神秘人"
    assert tb.record_group_message(bid, ev2) is True

    # 普通用户转发
    upd_user = {"message": {
        "message_id": 303, "date": 1700000002,
        "chat": {"id": cid, "type": "supergroup"},
        "from": {"id": 7, "first_name": "王五"},
        "text": "用户转发",
        "forward_from": {"id": 99, "first_name": "曹操", "username": "caocao"},
    }}
    ev3 = tb.event_from_update(upd_user)
    assert ev3["forward_from"] == "曹操 @caocao"
    assert tb.record_group_message(bid, ev3) is True

    # 非转发消息为空
    upd_plain = {"message": {
        "message_id": 304, "date": 1700000003,
        "chat": {"id": cid, "type": "supergroup"},
        "from": {"id": 8, "first_name": "赵六"},
        "text": "普通消息",
    }}
    ev4 = tb.event_from_update(upd_plain)
    assert ev4.get("forward_from", "") == ""
    assert tb.record_group_message(bid, ev4) is True

    items = {x["message_id"]: x for x in tba.group_messages(bid, {"chat_id": cid, "limit": 20})["items"]}
    assert items["301"]["forward_from"] == "资源频道 @reschan（小编）"
    assert items["302"]["forward_from"] == "神秘人"
    assert items["303"]["forward_from"] == "曹操 @caocao"
    assert items["304"]["forward_from"] == ""


def test_group_messages_purge_soft_deletes_records(monkeypatch):
    """后台批量删除群消息成功后，本地记录做软删除（deleted=1）：列表隐藏但数据保留。"""
    import sqlite3
    from app.services.common import bot_db

    bot = tb.create_bot({"name": "软删除", "bot_type": "flow",
                         "graph": {"nodes": [_node("g1", "action.group_settings",
                                                   chat_id="-100777888")],
                                   "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:SOFTDELTOKEN"})
    cid = "-100777888"
    for mid in (501, 502, 503):
        assert tb.record_group_message(bid, {
            "type": "message", "chat_id": cid, "chat_type": "supergroup",
            "message_id": str(mid), "user_id": "9", "first_name": "群友",
            "username": "u9", "text": "消息" + str(mid), "media_type": "", "caption": "",
        }) is True

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "deleteMessages":
            return {"ok": True, "result": True}
        return {"ok": True, "result": {}}

    monkeypatch.setattr(tb, "call_api", fake_api)

    d0 = tba.group_messages(bid, {"chat_id": cid, "limit": 20})
    assert d0["total"] == 3

    r = tba.manage_group(bid, {"chat_id": cid, "action": "purge",
                               "message_ids": "501 503"})
    assert r["ok"] and r["deleted"] == 2 and r["soft_deleted"] == 2

    d = tba.group_messages(bid, {"chat_id": cid, "limit": 20})
    assert d["total"] == 1 and [x["message_id"] for x in d["items"]] == ["502"]

    # 被软删除的记录仍在库中，仅 deleted 标记为 1
    conn = sqlite3.connect(bot_db.bot_db_path(bid))
    try:
        rows = dict(conn.execute(
            "SELECT message_id, deleted FROM tgbot_group_messages WHERE chat_id=?",
            (cid,)).fetchall())
    finally:
        conn.close()
    assert rows == {"501": 1, "502": 0, "503": 1}

    # 软删除的媒体记录也不再可读
    pm, _, err = tb.group_message_media(bid, cid, "501", "full")
    assert pm is None and "不存在" in err


def test_group_media_album_grouped_in_list():
    """同一相册（media_group_id）的多条消息组合为一个条目返回，文案取真实说明，分页按组合条目计。"""
    bot = tb.create_bot({"name": "相册组合", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    cid = "-100999222"
    gid = "album-xyz"
    for i, mid in enumerate((701, 702, 703, 704)):
        upd = {"message": {
            "message_id": mid, "date": 1700000100 + i,
            "chat": {"id": cid, "type": "supergroup"},
            "from": {"id": 5, "first_name": "张三", "username": "zs"},
            "video": {"file_id": "vid" + str(mid), "file_unique_id": "vu" + str(mid),
                      "thumbnail": {"file_id": "th" + str(mid)}},
            "media_group_id": gid,
            **({"caption": "组合说明"} if i == 0 else {}),
        }}
        ev = tb.event_from_update(upd)
        assert ev.get("media_group_id") == gid
        assert tb.record_group_message(bid, ev) is True
    # 单独一条普通消息
    assert tb.record_group_message(bid, {
        "type": "message", "chat_id": cid, "chat_type": "supergroup",
        "message_id": "705", "user_id": "6", "first_name": "李四",
        "text": "单独消息", "media_type": "", "caption": "",
    }) is True

    d = tba.group_messages(bid, {"chat_id": cid, "limit": 20})
    assert d["total"] == 2 and len(d["items"]) == 2
    assert d["items"][0]["message_id"] == "705" and d["items"][0]["message_ids"] == ["705"]
    alb = d["items"][1]
    assert alb["message_ids"] == ["701", "702", "703", "704"]
    assert alb["media_count"] == 4 and alb["text"] == "组合说明"
    assert [x["message_id"] for x in alb["items"]] == ["701", "702", "703", "704"]
    assert all(x["media_type"] == "video" and x["has_full"] for x in alb["items"])

    # 分页以组合条目为单位
    p1 = tba.group_messages(bid, {"chat_id": cid, "limit": 1, "offset": 0})
    p2 = tba.group_messages(bid, {"chat_id": cid, "limit": 1, "offset": 1})
    assert p1["total"] == 2 and p1["items"][0]["message_id"] == "705"
    assert p2["items"][0]["message_ids"] == ["701", "702", "703", "704"]

    # 相册内某条被软删除后，其余成员仍组合显示
    assert tb.mark_group_messages_deleted(bid, cid, ["702"]) == 1
    d2 = tba.group_messages(bid, {"chat_id": cid, "limit": 20})
    alb2 = [x for x in d2["items"] if x["message_id"] != "705"][0]
    assert alb2["message_ids"] == ["701", "703", "704"] and alb2["media_count"] == 3


def test_group_message_roles_resolved_for_owner_admin_bot_member(monkeypatch):
    """群消息发送者身份：群主 / 管理员（getChatAdministrators） / 机器人（is_bot） / 普通用户。"""
    bot = tb.create_bot({"name": "身份显示", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:ROLETOKEN"})
    cid = "-100999333"

    # 事件层记录 is_bot
    ev_bot = tb.event_from_update({"message": {
        "message_id": 802, "date": 1700000000,
        "chat": {"id": cid, "type": "supergroup"},
        "from": {"id": 3, "first_name": "某机器人", "is_bot": True},
        "text": "bot msg",
    }})
    assert ev_bot.get("is_bot") == "1"

    for mid, uid, name, is_bot in ((801, 1, "群主", ""), (802, 3, "某机器人", "1"),
                                   (803, 2, "管理员", ""), (804, 4, "普通用户", "")):
        assert tb.record_group_message(bid, {
            "type": "message", "chat_id": cid, "chat_type": "supergroup",
            "message_id": str(mid), "user_id": str(uid), "first_name": name,
            "text": "消息" + str(mid), "media_type": "", "caption": "", "is_bot": is_bot,
        }) is True

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getChatAdministrators":
            return {"ok": True, "result": [
                {"status": "creator", "user": {"id": 1, "first_name": "群主"}},
                {"status": "administrator", "user": {"id": 2, "first_name": "管理员"}},
            ]}
        return {"ok": True, "result": {}}

    monkeypatch.setattr(tb, "call_api", fake_api)
    tb._grp_role_cache.clear()

    d = tba.group_messages(bid, {"chat_id": cid, "limit": 20})
    roles = {x["user_id"]: x["role"] for x in d["items"]}
    assert roles == {"1": "owner", "2": "admin", "3": "bot", "4": "member"}


def test_group_members_list_aggregates_search_filter_paginate(monkeypatch):
    """成员列表：群消息记录 + 管理表合并身份，支持搜索、身份筛选与分页。"""
    bot = tb.create_bot({"name": "成员列表", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:MEMTOKEN"})
    cid = "-100999777"

    recs = [
        (901, 1, "群主", "", "", ""),
        (902, 2, "管理员甲", "adm2", "", ""),
        (903, 3, "某机器人", "", "1", ""),
        (904, 4, "普通用户", "user4", "", ""),
        (905, 4, "普通用户", "user4", "", ""),
        (906, 4, "普通用户", "user4", "", ""),
    ]
    for mid, uid, name, un, isb, _ in recs:
        assert tb.record_group_message(bid, {
            "type": "message", "chat_id": cid, "chat_type": "supergroup",
            "message_id": str(mid), "user_id": str(uid), "first_name": name,
            "username": un, "text": "消息" + str(mid), "media_type": "",
            "caption": "", "is_bot": isb,
        }) is True

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getChatAdministrators":
            return {"ok": True, "result": [
                {"status": "creator", "user": {"id": 1, "first_name": "群主"}},
                {"status": "administrator",
                 "user": {"id": 2, "first_name": "管理员甲", "username": "adm2"},
                 "custom_title": "值班"},
                {"status": "administrator", "user": {"id": 5, "first_name": "未发言管理员"}},
            ]}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)
    tb._grp_role_cache.clear()

    r = tba.manage_group(bid, {"chat_id": cid, "action": "members"})
    assert r["ok"] is True and r["has_token"] is True
    assert r["total"] == 5 and r["role_counts"] == {"owner": 1, "admin": 2, "bot": 1, "member": 1}
    by_id = {x["user_id"]: x for x in r["items"]}
    assert by_id["1"]["role"] == "owner" and by_id["1"]["messages"] == 1
    assert by_id["2"]["role"] == "admin" and by_id["2"]["username"] == "adm2"
    assert by_id["2"]["messages"] == 1
    assert by_id["5"]["role"] == "admin" and by_id["5"]["messages"] == 0
    assert by_id["3"]["role"] == "bot"
    assert by_id["4"]["role"] == "member" and by_id["4"]["messages"] == 3
    # 排序：群主 → 管理员（有发言的在前） → 机器人 → 普通用户
    assert [x["user_id"] for x in r["items"]] == ["1", "2", "5", "3", "4"]
    assert all(x["last_time"] > 0 for x in r["items"] if x["messages"])

    # 按昵称搜索
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "q": "群主"})
    assert r["total"] == 1 and r["items"][0]["user_id"] == "1"
    # 按用户名搜索（忽略大小写）
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "q": "ADM2"})
    assert [x["user_id"] for x in r["items"]] == ["2"]
    # 按用户 ID 搜索
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "q": "3"})
    assert [x["user_id"] for x in r["items"]] == ["3"]

    # 按身份筛选
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "role": "member"})
    assert r["total"] == 1 and r["items"][0]["user_id"] == "4"
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "role": "admin"})
    assert [x["user_id"] for x in r["items"]] == ["2", "5"]
    assert r["role_counts"] == {"owner": 1, "admin": 2, "bot": 1, "member": 1}

    # 分页：limit 2，第二页为管理员无发言 + 机器人
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "limit": 2, "offset": 0})
    assert r["total"] == 5 and r["limit"] == 2 and r["offset"] == 0
    assert [x["user_id"] for x in r["items"]] == ["1", "2"]
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "limit": 2, "offset": 2})
    assert [x["user_id"] for x in r["items"]] == ["5", "3"]
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members", "limit": 999, "offset": -5})
    assert r["limit"] == 200 and r["offset"] == 0 and r["total"] == 5


def test_group_admins_snapshot_survives_api_failure(monkeypatch):
    """管理员表接口超时 / 失败时回退本地快照，不把空结果当身份；恢复后自动重试成功。"""
    bot = tb.create_bot({"name": "管理员快照", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:SNAPTOKEN"})
    cid = "-100999888"
    assert tb.record_group_message(bid, {
        "type": "message", "chat_id": cid, "chat_type": "supergroup",
        "message_id": "701", "user_id": "1", "first_name": "群主",
        "text": "hi", "media_type": "", "caption": "", "is_bot": "",
    }) is True

    state = {"fail": False}

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getChatAdministrators":
            if state["fail"]:
                return {"ok": False, "error": "连接超时"}
            return {"ok": True, "result": [
                {"status": "creator", "user": {"id": 1, "first_name": "群主"}},
            ]}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)
    tb._grp_role_cache.clear()

    # 「管理员列表」成功读取后写入缓存与本地快照
    r = tba.manage_group(bid, {"chat_id": cid, "action": "admins"})
    assert r["ok"] is True and len(r["admins"]) == 1
    assert r["admins"][0]["status_label"] == "群主"

    # 模拟进程重启（清内存缓存）+ 代理超时：成员列表仍能从本地快照识别群主
    tb._grp_role_cache.clear()
    state["fail"] = True
    r = tba.manage_group(bid, {"chat_id": cid, "action": "members"})
    assert r["ok"] is True and r["admins_known"] is True
    by_id = {x["user_id"]: x for x in r["items"]}
    assert by_id["1"]["role"] == "owner"
    assert r["role_counts"]["owner"] == 1

    # 从未成功读取过管理员表的群：标记 admins_known=False，且失败结果只做短暂退避
    cid2 = "-100999889"
    assert tb.record_group_message(bid, {
        "type": "message", "chat_id": cid2, "chat_type": "supergroup",
        "message_id": "702", "user_id": "2", "first_name": "普通用户",
        "text": "hi", "media_type": "", "caption": "", "is_bot": "",
    }) is True
    r2 = tba.manage_group(bid, {"chat_id": cid2, "action": "members"})
    assert r2["ok"] is True and r2["admins_known"] is False
    assert r2["items"][0]["role"] == "member"
    # 45 秒退避到期后自动重试，接口恢复即识别出群主
    ent = tb._grp_role_cache[(bid, cid2)]
    tb._grp_role_cache[(bid, cid2)] = (ent[0] - tb._GRP_ROLE_TTL - 1, ent[1])
    state["fail"] = False
    r3 = tba.manage_group(bid, {"chat_id": cid2, "action": "members"})
    assert r3["ok"] is True and r3["admins_known"] is True
    assert r3["items"][0]["role"] == "owner"


def test_group_permission_presets_and_timed_mute(monkeypatch):
    """群默认权限预设（正常/仅文字/全员禁言）与成员时段禁言（分钟 / 小时 / 永久）。"""
    import time
    bot = tb.create_bot({"name": "权限与时段禁言", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:PERMTOKEN"})
    cid = "-100999555"
    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append({"method": method, "payload": payload or {}})
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)

    # 默认权限：仅允许文字
    r = tba.manage_group(bid, {"chat_id": cid, "action": "set_perms", "preset": "text"})
    assert r["ok"] and r["preset"] == "text" and r["muted_all"] is False
    p = calls[-1]["payload"]["permissions"]
    assert p["can_send_messages"] is True
    assert p["can_send_photos"] is False and p["can_add_web_page_previews"] is False
    # 允许正常发言
    r = tba.manage_group(bid, {"chat_id": cid, "action": "set_perms", "preset": "all"})
    assert r["ok"] and calls[-1]["payload"]["permissions"]["can_send_messages"] is True
    assert calls[-1]["payload"]["permissions"]["can_send_videos"] is True
    # 全员禁言预设
    r = tba.manage_group(bid, {"chat_id": cid, "action": "set_perms", "preset": "muted"})
    assert r["ok"] and r["muted_all"] is True
    assert calls[-1]["payload"]["permissions"] == {"can_send_messages": False}
    assert tba.manage_group(bid, {"chat_id": cid, "action": "set_perms",
                                  "preset": "evil"})["ok"] is False

    # 成员时段禁言：90 分钟 → 1 小时 30 分钟，权限全部禁止发送
    now = int(time.time())
    r = tba.manage_group(bid, {"chat_id": cid, "action": "member", "user_id": "7",
                               "op": "禁言", "minutes": "90"})
    assert r["ok"] and r["minutes"] == 90
    assert "1 小时 30 分钟" in r["message"]
    restrict = calls[-1]
    assert restrict["method"] == "restrictChatMember"
    until = restrict["payload"]["until_date"]
    assert now + 89 * 60 <= until <= now + 91 * 60
    assert restrict["payload"]["permissions"] == {"can_send_messages": False}

    # 1440 分钟 → 1 天
    r = tba.manage_group(bid, {"chat_id": cid, "action": "member", "user_id": "7",
                               "op": "禁言", "minutes": "1440"})
    assert r["ok"] and "1 天" in r["message"]

    # 0 → 永久禁言（until_date=0）
    r = tba.manage_group(bid, {"chat_id": cid, "action": "member", "user_id": "7",
                               "op": "禁言", "minutes": "0"})
    assert r["ok"] and "永久" in r["message"]
    assert calls[-1]["payload"]["until_date"] == 0

    # 解除禁言恢复发送权限
    r = tba.manage_group(bid, {"chat_id": cid, "action": "member", "user_id": "7",
                               "op": "解除禁言"})
    assert r["ok"] and calls[-1]["payload"]["permissions"]["can_send_messages"] is True
    assert "禁言" in r["message"] or "解除" in r["message"]


def test_group_sync_refreshes_pinned_message(monkeypatch):
    """单群「同步群设置」重新拉取 getChat，缓存里已取消的置顶会同步清空 / 更新。"""
    import time
    bot = tb.create_bot({"name": "同步群设置", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:SYNCTOKEN"})
    cid = "-100999444"
    tba._chat_cache_write(bid, cid, {"title": "旧群名", "pinned_message_id": "355",
                                     "pinned_text": "旧置顶"}, time.time())
    state = {"pinned": None}

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getMe":
            return {"ok": True, "result": {"id": 999}}
        if method == "getChat":
            chat = {"id": int(cid), "title": "新群名", "type": "supergroup"}
            if state["pinned"]:
                chat["pinned_message"] = state["pinned"]
            return {"ok": True, "result": chat}
        if method == "getChatMember":
            return {"ok": True, "result": {"status": "administrator", "can_pin_messages": True}}
        return {"ok": True, "result": {}}

    monkeypatch.setattr(tb, "call_api", fake_api)

    # 用户已在 Telegram 手动取消置顶：同步后缓存清空置顶信息
    r = tba.manage_group(bid, {"chat_id": cid, "action": "sync"})
    assert r["ok"] and r["chat"]["title"] == "新群名"
    assert r["chat"]["pinned_message_id"] == "" and r["chat"]["pinned_text"] == ""
    info = tba._chat_cache_all(bid)[cid]["info"]
    assert info["title"] == "新群名" and info["pinned_message_id"] == ""
    assert info["pinned_text"] == ""

    # 重新置顶后同步能拿到新置顶
    state["pinned"] = {"message_id": 366, "text": "新置顶公告"}
    r2 = tba.manage_group(bid, {"chat_id": cid, "action": "sync"})
    assert r2["ok"] and r2["chat"]["pinned_message_id"] == "366"
    assert r2["chat"]["pinned_text"] == "新置顶公告"
    assert tba._chat_cache_all(bid)[cid]["info"]["pinned_text"] == "新置顶公告"


def test_group_topic_only_forum_supergroup_and_capability(monkeypatch):
    """论坛话题仅支持开启话题的超级群组；频道 / 普通群 / 未开启话题给出明确原因，Telegram 错误做友好映射。"""
    bot = tb.create_bot({
        "name": "话题能力测试", "bot_type": "flow",
        "graph": {"nodes": [_node("g1", "action.group_settings",
                                 chat_ids="-100111,-100222,-100333,-100444")],
                  "edges": []},
    })
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:TOPICTOKEN"})
    chats = {
        -100111: {"id": -100111, "title": "测试频道", "type": "channel"},
        -100222: {"id": -100222, "title": "普通群", "type": "group"},
        -100333: {"id": -100333, "title": "未开话题", "type": "supergroup"},
        -100444: {"id": -100444, "title": "论坛群", "type": "supergroup", "is_forum": True},
    }
    topic_err = {"msg": ""}

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        p = payload or {}
        if method == "getMe":
            return {"ok": True, "result": {"id": 999}}
        if method == "getChat":
            c = chats.get(p.get("chat_id"))
            return {"ok": True, "result": c} if c else {"ok": False, "error": "Bad Request: chat not found"}
        if method == "getChatMember":
            return {"ok": True, "result": {"status": "administrator", "can_manage_topics": True}}
        if method in ("createForumTopic", "editForumTopic"):
            if topic_err["msg"]:
                return {"ok": False, "error": topic_err["msg"]}
            return {"ok": True, "result": {"message_thread_id": 88}}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)
    d = tba.group_chats(bid)
    by = {c["chat_id"]: c for c in d["chats"]}
    assert by["-100444"]["is_forum"] is True and by["-100333"]["is_forum"] is False
    assert "管理话题" in by["-100444"]["permissions"]

    r = tba.manage_group(bid, {"chat_id": "-100111", "action": "topic", "op": "创建话题", "name": "T"})
    assert r["ok"] is False and "频道不支持" in r["error"]
    r = tba.manage_group(bid, {"chat_id": "-100222", "action": "topic", "op": "创建话题", "name": "T"})
    assert r["ok"] is False and "普通群组不支持" in r["error"]
    r = tba.manage_group(bid, {"chat_id": "-100333", "action": "topic", "op": "创建话题", "name": "T"})
    assert r["ok"] is False and "未开启" in r["error"] and "Topics" in r["error"]

    r = tba.manage_group(bid, {"chat_id": "-100444", "action": "topic", "op": "创建话题", "name": "T"})
    assert r["ok"] and r["topic_id"] == "88"

    topic_err["msg"] = "Bad Request: chat is not a forum"
    r = tba.manage_group(bid, {"chat_id": "-100444", "action": "topic", "op": "创建话题", "name": "T"})
    assert r["ok"] is False and "未开启" in r["error"]
    topic_err["msg"] = "Bad Request: CHAT_ADMIN_REQUIRED"
    r = tba.manage_group(bid, {"chat_id": "-100444", "action": "topic", "op": "创建话题", "name": "T"})
    assert r["ok"] is False and "管理话题" in r["error"]
    topic_err["msg"] = "Bad Request: TOPIC_NOT_MODIFIED"
    r = tba.manage_group(bid, {"chat_id": "-100444", "action": "topic", "op": "编辑话题",
                               "topic_id": "88", "name": "T"})
    assert r["ok"] is False and "未发生变化" in r["error"]


def test_group_message_media_recording_and_proxy(monkeypatch):
    """群消息图片 / 视频保存 file_id / 缩略图并可通过后台代理按消息读取（带缓存）。"""
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp

    bot = tb.create_bot({"name": "群媒体测试", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:MEDIATOKEN"})
    cid = "-100555111"

    assert tb.record_group_message(bid, {
        "type": "message", "chat_id": cid, "chat_type": "supergroup", "message_id": "201",
        "user_id": "7", "first_name": "张三", "username": "zs", "text": "",
        "media_type": "photo", "file_id": "photo_big", "thumb_file_id": "photo_small"})
    assert tb.record_group_message(bid, {
        "type": "message", "chat_id": cid, "chat_type": "supergroup", "message_id": "202",
        "user_id": "7", "first_name": "张三", "username": "zs", "text": "视频说明",
        "media_type": "video", "file_id": "video_big", "thumb_file_id": "video_thumb"})

    d = tba.group_messages(bid, {"chat_id": cid, "limit": 10, "offset": 0})
    by = {x["message_id"]: x for x in d["items"]}
    assert by["201"]["has_full"] is True and by["201"]["has_thumb"] is True
    assert by["202"]["has_full"] is True and by["202"]["has_thumb"] is True

    files = {"photo_big": "photos/big.jpg", "photo_small": "photos/small.jpg",
             "video_big": "videos/clip.mp4", "video_thumb": "videos/thumb.jpg"}
    counters = {"getFile": 0, "download": 0}

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getFile":
            counters["getFile"] += 1
            fid = (payload or {}).get("file_id")
            if fid in files:
                return {"ok": True, "result": {"file_path": files[fid]}}
            return {"ok": False, "error": "Bad Request: invalid file_id"}
        return {"ok": True, "result": True}

    class FakeResp:
        def __init__(self, data, ctype):
            self._data = data
            self.headers = {"Content-Type": ctype}
        def read(self):
            return self._data
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False

    def fake_urlopen(req, proxy="", timeout=0):
        counters["download"] += 1
        url = getattr(req, "full_url", str(req))
        if url.endswith(".mp4"):
            return FakeResp(b"fakevideo", "video/mp4")
        return FakeResp(b"fakeimage", "image/jpeg")

    monkeypatch.setattr(tb, "call_api", fake_api)
    monkeypatch.setattr(tb, "_urlopen", fake_urlopen)

    p, ctype, err = tb.group_message_media(bid, cid, "201", "thumb")
    assert p and ctype == "image/jpeg" and err == ""
    with open(p, "rb") as f:
        assert f.read() == b"fakeimage"
    assert counters == {"getFile": 1, "download": 1}
    # 再次读取命中本地缓存，不再请求 getFile / 重复下载文件内容
    p2, ctype2, _ = tb.group_message_media(bid, cid, "201", "thumb")
    assert p2 == p and ctype2 == "image/jpeg"
    assert counters == {"getFile": 1, "download": 1}

    pv, ctypev, errv = tb.group_message_media(bid, cid, "202", "full")
    assert pv and ctypev == "video/mp4" and errv == ""
    pbad, _, errbad = tb.group_message_media(bid, cid, "999", "full")
    assert pbad is None and errbad

    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.get("/api/tgbot/admin/%s/groups/media?chat_id=%s&message_id=201&kind=thumb"
                   % (bid, cid))
    assert r.status_code == 200 and r.data == b"fakeimage"
    rv = client.get("/api/tgbot/admin/%s/groups/media?chat_id=%s&message_id=202&kind=full"
                    % (bid, cid))
    assert rv.status_code == 200 and rv.data == b"fakevideo"


def test_message_list_media_fields_and_log_media_proxy(monkeypatch):
    """消息列表记录媒体字段（含旧库自动补列）、相册分组字段，并可按日志代理预览。"""
    import sqlite3
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp
    from app.services.common import bot_db

    bot = tb.create_bot({"name": "消息媒体测试", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:MSGBOTTOKEN"})

    # 旧版数据文件缺少媒体列，ensure_bot_db 自动补列
    old_bid = "legacy_logs_test"
    path = bot_db.bot_db_path(old_bid)
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE tgbot_logs (id TEXT PRIMARY KEY, bot_id TEXT NOT NULL, "
        "bot_name TEXT NOT NULL DEFAULT '', direction TEXT NOT NULL DEFAULT 'info', "
        "chat_id TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '', "
        "detail TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL DEFAULT 0)")
    conn.commit()
    conn.close()
    bot_db.ensure_bot_db(old_bid)
    conn = sqlite3.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tgbot_logs)").fetchall()}
    conn.close()
    assert {"media_type", "file_id", "thumb_file_id", "file_name",
            "media_group_id", "message_id", "media_url",
            "chat_type", "chat_title", "user_id", "user_name", "username", "forward_from"} <= cols
    bot_db.remove_bot_db(old_bid)

    tb.add_log(bid, "in", "", "-100777", "来自 Telegram getUpdates",
               media_type="photo", file_id="photo_big", thumb_file_id="photo_small",
               media_group_id="g1", message_id="301",
               chat_type="supergroup", chat_title="测试群")
    tb.add_log(bid, "in", "视频说明", "-100777", "来自 Telegram getUpdates",
               media_type="video", file_id="video_big", thumb_file_id="video_thumb",
               file_name="clip.mp4", media_group_id="g1", message_id="302")
    out_media = tb._reply_log_media(
        [{"text": "[图片] a", "kind": "photo",
          "media_items": [{"url": "https://x/a.jpg"}]}], 0, "[图片] a")
    tb.add_log(bid, "out", "[图片] a", "-100777", "节点流输出", **out_media)

    rows = tb.list_messages(bid, 20)
    photo = [r for r in rows if r["media_type"] == "photo" and r["direction"] == "in"][0]
    assert photo["media_group_id"] == "g1" and photo["message_id"] == "301"
    assert photo["chat_type"] == "supergroup" and photo["chat_title"] == "测试群"
    assert photo["media_src"].startswith("/api/tgbot/messages/media?")
    assert ("log_id=" + photo["id"]) in photo["media_src"]
    assert "kind=full" in photo["media_src"]
    assert "kind=thumb" in photo["media_thumb_src"]
    vid = [r for r in rows if r["media_type"] == "video"][0]
    assert vid["text"] == "视频说明" and vid["file_name"] == "clip.mp4"
    out = [r for r in rows if r["direction"] == "out"][0]
    assert out["media_type"] == "photo" and out["media_url"] == "https://x/a.jpg"
    assert out["media_src"] == "https://x/a.jpg"

    # 旧记录未存群名时，从该 Bot 群组列表补全群名
    tb.record_bot_chat(bid, "-100888", title="标题群", chat_type="supergroup")
    tb.add_log(bid, "in", "旧群消息", "-100888", "来自 Telegram getUpdates",
               chat_type="supergroup")
    row_old = [r for r in tb.list_messages(bid, 30) if r["text"] == "旧群消息"][0]
    assert row_old["chat_title"] == "标题群"

    files = {"photo_big": "photos/big.jpg", "photo_small": "photos/small.jpg",
             "video_big": "videos/clip.mp4", "video_thumb": "videos/thumb.jpg"}
    counters = {"getFile": 0, "download": 0}

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getFile":
            counters["getFile"] += 1
            fid = (payload or {}).get("file_id")
            if fid in files:
                return {"ok": True, "result": {"file_path": files[fid]}}
            return {"ok": False, "error": "Bad Request: invalid file_id"}
        return {"ok": True, "result": True}

    class FakeResp:
        def __init__(self, data, ctype):
            self._data = data
            self.headers = {"Content-Type": ctype}

        def read(self):
            return self._data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, proxy="", timeout=0):
        counters["download"] += 1
        url = getattr(req, "full_url", str(req))
        if url.endswith(".mp4"):
            return FakeResp(b"fakevideo", "video/mp4")
        return FakeResp(b"fakeimage", "image/jpeg")

    monkeypatch.setattr(tb, "call_api", fake_api)
    monkeypatch.setattr(tb, "_urlopen", fake_urlopen)

    p, ctype, err = tb.log_message_media(bid, photo["id"], "thumb")
    assert p and ctype == "image/jpeg" and err == ""
    with open(p, "rb") as f:
        assert f.read() == b"fakeimage"
    assert counters == {"getFile": 1, "download": 1}
    p2, ctype2, _ = tb.log_message_media(bid, photo["id"], "thumb")
    assert p2 == p and ctype2 == "image/jpeg"
    assert counters == {"getFile": 1, "download": 1}
    pv, ctypev, errv = tb.log_message_media(bid, vid["id"], "full")
    assert pv and ctypev == "video/mp4" and errv == ""
    before_fail = dict(counters)

    # 失败结果也缓存：超过 20MB 等错误重复请求时不再反复调用 Telegram getFile
    tb.add_log(bid, "in", "[视频]", "-100777", "来自 Telegram getUpdates",
               media_type="video", file_id="huge_video")
    huge = [r for r in tb.list_messages(bid, 20) if r["file_id"] == "huge_video"][0]

    def fake_api_big(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        if method == "getFile":
            counters["getFile"] += 1
            return {"ok": False, "error": "Bad Request: file is too big"}
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api_big)
    ph1, _, er1 = tb.log_message_media(bid, huge["id"], "full")
    ph2, _, er2 = tb.log_message_media(bid, huge["id"], "full")
    assert ph1 is None and ph2 is None and "20MB" in er1 and er2 == er1
    assert counters["getFile"] == before_fail["getFile"] + 1

    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.get("/api/tgbot/messages/media?bot_id=%s&log_id=%s&kind=thumb"
                   % (bid, photo["id"]))
    assert r.status_code == 200 and r.data == b"fakeimage"
    r404 = client.get("/api/tgbot/messages/media?bot_id=%s&log_id=nope&kind=full" % bid)
    assert r404.status_code == 404


def test_handle_update_logs_in_out_media(monkeypatch):
    """真实收到带媒体 Update 与节点流发出媒体时，消息列表日志带上媒体字段。"""
    bot = tb.create_bot({"name": "媒体日志测试", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:MEDIALOG"})
    upd = {"update_id": 9001, "message": {
        "message_id": 77, "chat": {"id": -100123456, "type": "supergroup", "title": "测试群"},
        "from": {"id": 9, "first_name": "A", "username": "alice"},
        "forward_origin": {"type": "channel", "chat": {"title": "来源频道", "username": "srcch"}},
        "photo": [{"file_id": "small_1"}, {"file_id": "big_1"}],
        "media_group_id": "mg9"}}
    ev = tb.event_from_update(upd)
    assert ev["media_type"] == "photo" and ev["file_id"] == "big_1"
    assert ev["thumb_file_id"] == "small_1" and ev["media_group_id"] == "mg9"
    res = tb.handle_update(tb.get_bot(bid, include_token=True), upd)
    assert res.get("ok") is True
    rows = tb.list_messages(bid, 10)
    inc = [r for r in rows if r["direction"] == "in"][0]
    assert inc["text"] == "[图片]" and inc["media_type"] == "photo"
    assert inc["file_id"] == "big_1" and inc["thumb_file_id"] == "small_1"
    assert inc["media_group_id"] == "mg9" and inc["message_id"] == "77"
    assert inc["chat_type"] == "supergroup" and inc["chat_title"] == "测试群"
    assert inc["user_id"] == "9"
    assert inc["user_name"] == "A" and inc["username"] == "alice"
    assert "来源频道" in inc["forward_from"] and "srcch" in inc["forward_from"]

    monkeypatch.setattr(tb, "run_graph", lambda b, e: {
        "ok": True, "matched": True, "steps": [], "menus": [],
        "replies": ["[图片] a.jpg"],
        "cards": [{"text": "[图片] a.jpg", "kind": "photo",
                   "media_items": [{"url": "https://x/a.jpg"}]}]})
    tb.handle_update(tb.get_bot(bid, include_token=True), upd)
    rows = tb.list_messages(bid, 20)
    outs = [r for r in rows if r["direction"] == "out"]
    assert outs and outs[0]["media_type"] == "photo"
    assert outs[0]["media_url"] == "https://x/a.jpg"
    assert outs[0]["media_src"] == "https://x/a.jpg"
    assert outs[0]["chat_type"] == "supergroup" and outs[0]["chat_title"] == "测试群"


def test_callback_buttons_logged_for_realtime_highlight(monkeypatch):
    """发出的内联按钮写入日志，回调点击记录按钮文字与回调数据，后台聊天窗可还原按钮并高亮。"""
    bot = tb.create_bot({"name": "按钮日志测试", "bot_type": "flow",
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    tb.update_bot(bid, {"token": "123456:BTNLOG"})
    monkeypatch.setattr(tb, "call_api", lambda *a, **kw: {"ok": True, "result": {}})
    picker_kb = {"inline_keyboard": [
        [{"text": "livekks", "callback_data": "gm_sel:5422465638"}],
        [{"text": "彩票", "callback_data": "gm_sel:-1003956017542"}],
    ]}
    panel_kb = {"inline_keyboard": [[
        {"text": "ℹ️ 群信息", "callback_data": "gm_info:-1003956017542"},
        {"text": "📢 发布公告", "callback_data": "gm_announce:-1003956017542"},
    ]]}
    monkeypatch.setattr(tb, "run_graph", lambda b, e: {
        "ok": True, "matched": True, "steps": [], "menus": [],
        "replies": ["选择要管理的群组 / 频道", "群管理面板"],
        "cards": [{"text": "选择要管理的群组 / 频道", "kind": "text", "markup": picker_kb},
                  {"text": "群管理面板", "kind": "text", "markup": panel_kb}]})
    msg_upd = {"update_id": 9101, "message": {
        "message_id": 88, "chat": {"id": 100, "type": "private"},
        "from": {"id": 100, "first_name": "张三", "username": "zs"},
        "text": "/group"}}
    tb.handle_update(tb.get_bot(bid, include_token=True), msg_upd)
    d = tba.user_chat(bid, {"user_id": "100"})
    outs = [x for x in d["items"] if x["direction"] == "out"]
    assert len(outs) == 2
    assert outs[0]["buttons"][0][0]["text"] == "livekks"
    assert outs[0]["buttons"][0][0]["callback_data"] == "gm_sel:5422465638"
    assert outs[0]["buttons"][1][0]["text"] == "彩票"
    assert outs[1]["buttons"][0][1]["callback_data"] == "gm_announce:-1003956017542"
    # 没有任何按钮的消息返回空按钮列表
    tb.add_log(bid, "out", "普通回复", "100", "节点流输出")
    plain = [x for x in tba.user_chat(bid, {"user_id": "100"})["items"]
             if x["text"] == "普通回复"][0]
    assert plain["buttons"] == [] and plain["callback_data"] == ""

    # 用户点击按钮（callback_query）：日志记录按钮文字与回调数据，不再重复整段菜单文字
    monkeypatch.setattr(tb, "run_graph", lambda b, e: {
        "ok": True, "matched": False, "steps": [], "menus": [], "replies": [], "cards": []})
    cb_upd = {"update_id": 9102, "callback_query": {
        "id": "cb1", "from": {"id": 100, "first_name": "张三", "username": "zs"},
        "data": "gm_sel:5422465638",
        "message": {"message_id": 88, "chat": {"id": 100, "type": "private"},
                    "text": "选择要管理的群组 / 频道", "reply_markup": picker_kb}}}
    tb.handle_update(tb.get_bot(bid, include_token=True), cb_upd)
    d2 = tba.user_chat(bid, {"user_id": "100"})
    cbs = [x for x in d2["items"] if x["direction"] == "in" and x["callback_data"]]
    assert len(cbs) == 1
    assert cbs[0]["text"] == "[按钮] livekks"
    assert cbs[0]["callback_data"] == "gm_sel:5422465638"
    # 消息详情接口同样返回按钮与回调数据
    mid = outs[0]["id"]
    detail = tba.message_detail(bid, {"id": mid})
    assert detail["ok"] is True
    assert detail["item"]["buttons"][0][0]["callback_data"] == "gm_sel:5422465638"

    html_src = open("app/templates/tgbot/admin.html", encoding="utf-8").read()
    for marker in ("function msgButtonsHtml", "function msgMarkClicks", "function msgApplyClicks",
                   "msg-kb-btn.active", "msgMarkClicks(st.items)", "msgApplyClicks(list, st.items)",
                   "function tgRichHtml", "tgRichHtml(cap)", ".msg-sim-caption pre",
                   "msg-sim-chat.tg-chat", "msg-sim-chat tg-chat", ".tg-chat .msg-kb-btn.active"):
        assert marker in html_src, marker


def test_multi_canvas_crud_and_run():
    """同一 Bot 多画布：保存 / 读取 / 按画布顺序匹配执行 / 旧 graph 更新兼容。"""
    c1 = {"id": "cv1", "name": "命令画布", "graph": {"nodes": [
        _node("a1", "trigger.command", command="/a"),
        _node("a2", "action.reply", text="来自画布A"),
        _node("m1", "action.setmenu", commands="/a 画布A命令"),
    ], "edges": [{"id": "e1", "from": "a1", "to": "a2", "branch": ""}]}}
    c2 = {"id": "cv2", "name": "第二画布", "graph": {"nodes": [
        _node("b1", "trigger.command", command="/b"),
        _node("b2", "action.reply", text="来自画布B"),
        _node("s1", "action.save_custom", tag="画布B记录"),
        _node("m2", "action.setmenu", commands="/b 画布B命令"),
    ], "edges": [{"id": "e2", "from": "b1", "to": "b2", "branch": ""}]}}
    bot = tb.create_bot({"name": "多画布测试", "bot_type": "flow", "canvases": [c1, c2],
                         "graph": {"nodes": [], "edges": []}})
    bid = bot["id"]
    full = tb.get_bot(bid)
    assert [c["id"] for c in full["canvases"]] == ["cv1", "cv2"]
    assert [c["name"] for c in full["canvases"]] == ["命令画布", "第二画布"]
    assert full["graph"] == full["canvases"][0]["graph"]

    # 菜单跨画布合并
    cmds = [c["command"] for m in full["menus"] for c in m["commands"]]
    assert "a" in cmds and "b" in cmds
    # 后台管理网页模块扫描全部画布节点
    schema = tba.build_schema(full)
    keys = [m["key"] for m in schema["modules"]]
    assert "records" in keys and "menu" in keys

    r_a = tb.run_graph(full, {"type": "command", "command": "/a", "text": "/a"}, dry_run=True)
    assert r_a["matched"] and r_a["replies"] == ["来自画布A"]
    assert r_a.get("canvas_id") == "cv1"
    r_b = tb.run_graph(full, {"type": "command", "command": "/b", "text": "/b"}, dry_run=True)
    assert r_b["matched"] and r_b["replies"] == ["来自画布B"]
    assert r_b.get("canvas_id") == "cv2"
    r_none = tb.run_graph(full, {"type": "command", "command": "/zzz", "text": "/zzz"}, dry_run=True)
    assert r_none["matched"] is False

    # 只传 graph 的旧客户端：更新主画布并保留其余画布
    new_primary = {"nodes": [_node("a1", "trigger.command", command="/a"),
                             _node("a2", "action.reply", text="主画布已更新")],
                   "edges": [{"id": "e1", "from": "a1", "to": "a2", "branch": ""}]}
    upd = tb.update_bot(bid, {"graph": new_primary})
    assert len(upd["canvases"]) == 2
    assert upd["canvases"][1]["id"] == "cv2"
    assert upd["graph"]["nodes"][1]["params"]["text"] == "主画布已更新"
    assert upd["canvases"][0]["graph"]["nodes"][1]["params"]["text"] == "主画布已更新"

    # 前端传 canvases：整体替换（含新增 / 删除 / 改名）
    c3 = {"id": "cv3", "name": "消息画布", "graph": {"nodes": [
        _node("n1", "trigger.message", mode="all"),
        _node("n2", "action.reply", text="来自画布C"),
    ], "edges": [{"id": "e3", "from": "n1", "to": "n2", "branch": ""}]}}
    upd2 = tb.update_bot(bid, {"canvases": [c2, c3]})
    assert [c["id"] for c in upd2["canvases"]] == ["cv2", "cv3"]
    assert upd2["graph"] == upd2["canvases"][0]["graph"]
    r_c = tb.run_graph(upd2, {"type": "message", "text": "你好"}, dry_run=True)
    assert r_c["matched"] and r_c["replies"] == ["来自画布C"] and r_c.get("canvas_id") == "cv3"

    # 首个命中的画布执行：两个画布都命中 /cmd 时只执行第一个
    d1 = {"id": "d1", "name": "第一", "graph": {"nodes": [
        _node("x1", "trigger.command", command="/cmd"),
        _node("x2", "action.reply", text="第一命中")],
        "edges": [{"id": "ex1", "from": "x1", "to": "x2", "branch": ""}]}}
    d2 = {"id": "d2", "name": "第二", "graph": {"nodes": [
        _node("y1", "trigger.command", command="/cmd"),
        _node("y2", "action.reply", text="第二命中")],
        "edges": [{"id": "ey1", "from": "y1", "to": "y2", "branch": ""}]}}
    dbot = tb.update_bot(bid, {"canvases": [d1, d2]})
    r_hit = tb.run_graph(dbot, {"type": "command", "command": "/cmd", "text": "/cmd"}, dry_run=True)
    assert r_hit["replies"] == ["第一命中"] and r_hit.get("canvas_id") == "d1"

    # 旧数据（只有 graph，无 canvases）自动生成默认主画布
    legacy = tb.create_bot({"name": "旧格式", "bot_type": "flow",
                            "graph": {"nodes": [_node("z1", "trigger.command", command="/z"),
                                                _node("z2", "action.reply", text="旧数据")],
                                      "edges": [{"id": "ez", "from": "z1", "to": "z2", "branch": ""}]}})
    assert len(legacy["canvases"]) == 1 and legacy["canvases"][0]["id"] == "main"
    r_legacy = tb.run_graph(legacy, {"type": "command", "command": "/z", "text": "/z"}, dry_run=True)
    assert r_legacy["matched"] and r_legacy["replies"] == ["旧数据"]


def test_multi_canvas_export_and_frontend_hooks():
    """多画布导出（JSON / 独立运行包）与前端「新建画布」入口。"""
    import io
    import os
    import zipfile
    from app.services.ide import tgbot_export as tge
    c1 = {"id": "c1", "name": "画布一", "graph": {
        "nodes": [_node("t1", "trigger.command", command="/one")], "edges": []}}
    c2 = {"id": "c2", "name": "画布二", "graph": {
        "nodes": [_node("t2", "trigger.command", command="/two")], "edges": []}}
    bot = tb.create_bot({"name": "导出多画布", "bot_type": "flow", "canvases": [c1, c2]})

    payload = tge.build_export_payload(bot["id"], ["base", "graph"])
    assert [c["id"] for c in payload["canvases"]] == ["c1", "c2"]
    assert payload["graph"] == payload["canvases"][0]["graph"]

    _fname, blob = tge.build_python_package(bot["id"], include_token=False)
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        cfg = json.loads(z.read("bot_config.json").decode("utf-8"))
        assert [c["id"] for c in cfg["canvases"]] == ["c1", "c2"]
        src = z.read("bot.py").decode("utf-8")
    assert "def _standalone_canvases" in src
    compile(src, "bot.py", "exec")

    base = os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide")
    js = open(os.path.join(base, "js", "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert 'id="tgbCanvasNew"' in js and 'id="tgbCanvasSelect"' in js
    assert 'id="tgbCanvasRename"' in js and "function tgbCanvasRename" in js
    assert "function tgbCanvasNewDialog" in js and "function tgbCanvasPayload" in js
    assert "function tgbCanvasRekey" in js and "function tgbCanvasSwitch" in js
    assert "const wantMarquee" in js and "clearOnClick" in js
    assert 'id="tgbSelectMode"' in js and "selectMode" in js
    assert 'id="tgbType"' not in js
    assert "canvases: tgbCanvasPayload()" in js
    css = open(os.path.join(base, "css", "65_TG_Bot_可视化编排.css"), encoding="utf-8").read()
    assert "#tgbSelectMode.on" in css and ".tgb-stage.select-mode" in css
    assert ".tgb-cv-dialog .tgb-cv-tip" in css


def test_menu_scope_permissions_and_admin_api(monkeypatch):
    """命令菜单按私聊 / 群聊 / 群管理员等权限范围设置、同步与后台编辑接口。"""
    import os
    import app.config as config
    from flask import Flask
    from app.routes.ide.tgbot import bp as tgbot_bp

    calls = []

    def fake_api(token, method, payload=None, api_base="", proxy="", timeout=None, **kw):
        calls.append((method, dict(payload or {})))
        return {"ok": True, "result": True}

    monkeypatch.setattr(tb, "call_api", fake_api)
    monkeypatch.setattr(tb, "schedule_auto_register_menus", lambda bid: None)

    assert tb.menu_scope_key("仅私聊") == "all_private_chats"
    assert tb.menu_scope_key("all_group_chats") == "all_group_chats"
    assert tb.menu_scope_label("all_chat_administrators") == "仅群管理员"
    assert [o["label"] for o in tb.menu_scope_options()] == ["所有聊天", "仅私聊", "仅群聊", "仅群管理员"]

    graph = {"nodes": [
        _node("m1", "action.setmenu", commands="/start 开始\n/help 帮助", scope="所有聊天"),
        _node("m2", "action.setmenu", commands="/start 私聊开始\n/me 我的信息", scope="仅私聊"),
        _node("m3", "action.setmenu", commands="/rank 排行", scope="all_group_chats"),
        _node("m4", "action.setmenu", commands="/ban 踢人", scope="仅群管理员"),
    ], "edges": []}
    bot = tb.create_bot({"name": "权限菜单测试", "bot_type": "flow",
                         "token": "123456:MENU", "graph": graph})
    bid = bot["id"]
    menus = {m["scope"]: m for m in bot["menus"]}
    assert menus["所有聊天"]["scope_key"] == ""
    assert menus["仅私聊"]["scope_key"] == "all_private_chats"
    assert menus["仅群聊"]["scope_key"] == "all_group_chats"
    assert [c["command"] for c in menus["仅群管理员"]["commands"]] == ["ban"]

    payload = tba.menu_payload(tb.get_bot(bid), {})
    assert [o["label"] for o in payload["scope_options"]] == ["所有聊天", "仅私聊", "仅群聊", "仅群管理员"]
    by_id = {m["node_id"]: m for m in payload["menus"]}
    assert by_id["m2"]["scope"] == "仅私聊" and by_id["m2"]["scope_key"] == "all_private_chats"
    assert sum(x["cards"] for x in payload["scope_summary"]) == 4

    # 同步全部范围：按 scope 分别调用 setMyCommands（默认范围不带 scope）
    calls.clear()
    res = tb.sync_all_menus(bid)
    assert res["ok"] and res["registered"] == sum(len(m["commands"]) for m in res["menus"])
    set_calls = [p for m, p in calls if m == "setMyCommands"]
    scope_types = sorted((p.get("scope") or {}).get("type", "") for p in set_calls)
    assert scope_types == ["", "all_chat_administrators", "all_group_chats", "all_private_chats"]

    # 后台修改卡片范围：所有聊天 → 仅私聊；旧范围无卡片后清理 deleteMyCommands
    calls.clear()
    upd = tb.update_menu_node(bid, "m1", commands="/start 新版\n/new 新命令", scope="仅私聊")
    assert upd["ok"] and upd["scope"] == "仅私聊" and upd["scope_key"] == "all_private_chats"
    fresh = tb.get_bot(bid)
    n1 = [n for n in fresh["graph"]["nodes"] if n["id"] == "m1"][0]
    assert n1["params"]["scope"] == "仅私聊" and "/new 新命令" in n1["params"]["commands"]
    assert [p for m, p in calls if m == "deleteMyCommands"] == [{}]
    bad = tb.update_menu_node(bid, "m1", commands="   ", scope="所有聊天")
    assert bad and bad["ok"] is False and "为空" in bad["error"]

    # 后台新增权限菜单卡片
    add = tb.add_menu_node(bid, "/vip 会员命令", scope="all_private_chats", label="私聊VIP菜单")
    assert add["ok"] and add["scope_key"] == "all_private_chats"
    fresh2 = tb.get_bot(bid)
    assert any(n["id"] == add["node_id"] and n["label"] == "私聊VIP菜单" and
               n["params"]["scope"] == "仅私聊" for n in fresh2["graph"]["nodes"])

    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.post("/api/tgbot/admin/%s/menu/save" % bid, json={
        "node_id": "m3", "commands": "/rank 排行\n/top 榜单", "scope": "仅群聊", "sync": False})
    d = r.get_json()
    assert d["ok"] and d["scope"] == "仅群聊" and len(d["commands"]) == 2
    r_add = client.post("/api/tgbot/admin/%s/menu/add" % bid, json={
        "commands": "/x 测试", "scope": "仅群管理员", "sync": False})
    da = r_add.get_json()
    assert da["ok"] and da["scope_key"] == "all_chat_administrators"
    r_sync = client.post("/api/tgbot/admin/%s/menu/sync_all" % bid, json={})
    ds = r_sync.get_json()
    assert ds["ok"] and ds["registered"] > 0 and len(ds["scopes"]) >= 3

    admin_html = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "tgbot", "admin.html"),
                      encoding="utf-8").read()
    assert 'data-act="menu-save"' in admin_html and 'data-act="menu-add"' in admin_html
    assert 'data-act="menu-sync-all"' in admin_html and "/menu/sync_all" in admin_html


def test_menu_command_line_format_and_enforcement(monkeypatch):
    """菜单命令一行一个：/命令,说明,作用范围,是否管理员；权限字段实际生效，不包含关键字。"""
    from app.services.ide import tgbot_export as tge

    monkeypatch.setattr(tb, "schedule_auto_register_menus", lambda bid: None)

    cmds = tb._parse_bot_commands(
        "/ban,封禁用户,仅群聊,是\n"
        "/start 开始使用\n"
        "/me，我的信息，仅私聊，否\n"
        "/help,查看帮助\n"
        "/kick,踢出成员,all_group_chats,admin")
    by = {c["command"]: c for c in cmds}
    assert by["ban"]["description"] == "封禁用户"
    assert "keywords" not in by["ban"]
    assert by["ban"]["scope"] == "仅群聊" and by["ban"]["scope_key"] == "all_group_chats"
    assert by["ban"]["admin_only"] is True
    # 旧写法兼容
    assert by["start"]["description"] == "开始使用"
    assert by["start"]["scope"] == "" and by["start"]["admin_only"] is False
    # 中文逗号 + 部分字段
    assert by["me"]["description"] == "我的信息"
    assert by["me"]["scope"] == "仅私聊" and by["me"]["admin_only"] is False
    assert by["help"]["description"] == "查看帮助"
    assert by["kick"]["scope_key"] == "all_group_chats" and by["kick"]["admin_only"] is True
    # 表格序列化产生的空说明位置字段不能错位
    pos = tb._parse_bot_commands("/ban,,仅群聊,是\n/start,开始使用,,")
    assert pos[0]["description"] == "" and pos[0]["scope_key"] == "all_group_chats"
    assert pos[0]["admin_only"] is True
    assert pos[1]["description"] == "开始使用" and pos[1]["scope"] == "" and pos[1]["admin_only"] is False

    # 传给 Telegram setMyCommands 的载荷只保留 command / description
    stripped = tb._tg_bot_commands(cmds)
    assert all(set(x.keys()) == {"command", "description"} for x in stripped)
    assert stripped[0] == {"command": "ban", "description": "封禁用户"}

    # 命令行作用范围优先于卡片范围
    gen = {"nodes": [
        _node("m1", "action.setmenu", scope="所有聊天", commands=(
            "/start,开始,所有聊天,否\n/ban,封禁用户,仅群聊,是\n/me,我的信息,仅私聊,否"))],
        "edges": []}
    gbot = tb.create_bot({"name": "菜单解析测试", "bot_type": "flow", "graph": gen})
    gmenus = {m["scope"]: m for m in gbot["menus"]}
    assert sorted(c["command"] for c in gmenus["所有聊天"]["commands"]) == ["start"]
    assert [c["command"] for c in gmenus["仅私聊"]["commands"]] == ["me"]
    assert [c["command"] for c in gmenus["仅群聊"]["commands"]] == ["ban"]
    # 侧边导航「命令菜单」显示命令总数
    sch = tba.build_schema(tb.get_bot(gbot["id"]))
    menu_mod = [m for m in sch["modules"] if m["key"] == "menu"][0]
    assert menu_mod["badge"] == 3 and sch["stats"]["menu_commands"] == 3

    # 真实消息运行：作用范围 / 管理员 / 仅群管理员校验
    graph = {"nodes": [
        _node("t1", "trigger.command", command="/ban"),
        _node("r1", "action.reply", text="已封禁 {{args}}"),
        _node("t2", "trigger.command", command="/start"),
        _node("r2", "action.reply", text="欢迎"),
        _node("t3", "trigger.command", command="/vip"),
        _node("r3", "action.reply", text="VIP"),
        _node("t4", "trigger.command", command="/kick"),
        _node("r4", "action.reply", text="已踢出"),
        _node("m1", "action.setmenu", scope="所有聊天", commands=(
            "/ban,封禁用户,仅群聊,是\n"
            "/start,开始使用,所有聊天,否\n"
            "/vip,会员,仅私聊,否\n"
            "/kick,踢出成员,仅群管理员,否")),
    ], "edges": [
        {"id": "e1", "from": "t1", "to": "r1", "branch": ""},
        {"id": "e2", "from": "t2", "to": "r2", "branch": ""},
        {"id": "e3", "from": "t3", "to": "r3", "branch": ""},
        {"id": "e4", "from": "t4", "to": "r4", "branch": ""},
    ]}
    bot = tb.create_bot({"name": "菜单权限执行测试", "bot_type": "flow", "graph": graph})
    bid = bot["id"]
    tb.set_bot_admin(bid, "200", "管理员")
    bot = tb.get_bot(bid)

    def ev(**kw):
        base = {"type": "message", "source": "telegram", "chat_id": "-1001",
                "chat_type": "supergroup", "user_id": "100", "text": ""}
        base.update(kw)
        return base

    # /ban 管理员使用标记：非管理员被拦截
    r = tb.run_graph(bot, ev(text="/ban 123456", command="/ban", args="123456"), dry_run=True)
    assert r["matched"] is False
    assert any(s.get("status") == "blocked" and "仅管理员" in (s.get("detail") or "")
               for s in r.get("steps") or [])
    # 管理员在群聊使用 /ban → 放行并注入 args
    r = tb.run_graph(bot, ev(text="/ban 123456", command="/ban", args="123456", user_id="200"), dry_run=True)
    assert r["matched"] is True and r["replies"] == ["已封禁 123456"]
    # 管理员但私聊：作用范围「仅群聊」拦截
    r = tb.run_graph(bot, ev(text="/ban 1", command="/ban", args="1", chat_type="private", user_id="200"), dry_run=True)
    assert r["matched"] is False
    assert any("群聊" in (s.get("detail") or "") for s in r.get("steps") or [])
    # /vip 仅私聊：群聊拦截，私聊普通用户放行
    r = tb.run_graph(bot, ev(text="/vip", command="/vip"), dry_run=True)
    assert r["matched"] is False and any("私聊" in (s.get("detail") or "") for s in r.get("steps") or [])
    r = tb.run_graph(bot, ev(text="/vip", command="/vip", chat_type="private"), dry_run=True)
    assert r["matched"] is True and r["replies"] == ["VIP"]
    # 仅群管理员：普通群成员拦截，管理员放行
    r = tb.run_graph(bot, ev(text="/kick", command="/kick"), dry_run=True)
    assert r["matched"] is False and any("群管理员" in (s.get("detail") or "") for s in r.get("steps") or [])
    r = tb.run_graph(bot, ev(text="/kick", command="/kick", user_id="200"), dry_run=True)
    assert r["matched"] is True and r["replies"] == ["已踢出"]
    # 普通命令 /start 不限制
    r = tb.run_graph(bot, ev(text="/start", command="/start", chat_type="private"), dry_run=True)
    assert r["matched"] is True and r["replies"] == ["欢迎"]
    # 普通消息文本不再按关键字别名触发命令
    r = tb.run_graph(bot, ev(text="封人 123456", user_id="200"), dry_run=True)
    assert r["matched"] is False
    # 模拟区 source=sim 按设计者身份放行（与触发器使用权限一致）
    r = tb.run_graph(bot, ev(text="/ban 1", command="/ban", args="1", source="sim"), dry_run=True)
    assert r["matched"] is True and r["replies"] == ["已封禁 1"]

    # 独立运行包：同一套解析 / 权限逻辑（无关键字）
    src = tge._STANDALONE_BOT_PY
    compile(src, "bot.py", "exec")
    ns = {"__name__": "standalone_menu_test", "__file__": "/tmp/bot.py"}
    exec(compile(src, "bot.py", "exec"), ns)
    sc = ns["parse_bot_commands"]("/ban,封禁用户,仅群聊,是\n/start 开始")
    assert sc[0]["description"] == "封禁用户" and "keywords" not in sc[0]
    assert sc[0]["scope_key"] == "all_group_chats" and sc[0]["admin_only"] is True
    assert sc[1]["description"] == "开始"
    assert ns["tg_bot_commands"](sc)[0] == {"command": "ban", "description": "封禁用户"}
    assert "resolve_menu_keyword" not in ns
    rules = ns["menu_command_rules"]([{"graph": graph}])
    ns["list_admins"] = lambda: [{"user_id": "200"}]
    assert ns["menu_rule_denied"](rules, ev(text="/ban", command="/ban", user_id="200"), {}, "/ban") == ""
    assert "群聊" in ns["menu_rule_denied"](rules, ev(text="/ban", command="/ban", chat_type="private",
                                                      user_id="200"), {}, "/ban")
    assert "管理员" in ns["menu_rule_denied"](rules, ev(text="/kick", command="/kick"), {}, "/kick")

    # 前端脚本使用新格式（不含关键字）并渲染表格
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert "function tgbParseMenuLine" in js
    assert "是否管理员" in js and "admin_only" in js
    assert "/ban,封禁用户,仅群聊,是" in js
    assert "/命令,说明,作用范围,是否管理员" in js
    admin_html = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "tgbot",
                                   "admin.html"), encoding="utf-8").read()
    assert "menuTableHtml" in admin_html and "menuRowsCollect" in admin_html
    assert 'data-menu-row' in admin_html and 'data-act="menu-row-add"' in admin_html
    assert 'data-act="menu-row-del"' in admin_html and 'data-mf="command"' in admin_html
    assert 'data-mf="desc"' in admin_html and 'data-mf="scope"' in admin_html and 'data-mf="admin"' in admin_html
    assert 'data-mf="keywords"' not in admin_html and "关键字（别名）" not in admin_html
    # 发布抽奖弹窗固定高度，切换标签页不跳动，内容区独立滚动
    assert "height: min(620px, calc(100vh - 44px))" in admin_html
    assert ".lot-pub-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; }" in admin_html


def test_chat_picker_type_icons_and_template():
    """已加入群组列表：群组 / 频道类型前带图标；支持自定义消息模板并保留选择按钮。"""
    bot = tb.create_bot({
        "name": "群组列表模板测试", "bot_type": "flow",
        "graph": {"nodes": [
            _node("t", "trigger.command", command="/pick"),
            _node("p", "action.chat_picker", prefix="gm_sel", mode="全部已加入",
                  title="我的群组 / 频道",
                  template="📋 {{title}}（共 {{total}} 个）\n{{list}}\n请选择："),
        ], "edges": [{"from": "t", "to": "p"}]},
    })
    bid = bot["id"]
    tb.record_bot_chat(bid, "-1001", title="通知频道", chat_type="channel", added_by="1")
    tb.record_bot_chat(bid, "-1002", title="测试超级群", chat_type="supergroup", added_by="1")
    tb.record_bot_chat(bid, "-1003", title="普通小群", chat_type="group", added_by="1")
    res = tb.run_graph(bot, {"type": "command", "command": "/pick", "text": "/pick",
                             "chat_type": "private", "chat_id": "9", "user_id": "1",
                             "source": "sim"}, dry_run=True)
    text = res["replies"][0]
    assert "📋 我的群组 / 频道（共 3 个）" in text
    assert "• 通知频道（📢 频道 · -1001）" in text
    assert "• 测试超级群（👥 超级群 · -1002）" in text
    assert "• 普通小群（👥 群组 · -1003）" in text
    kb = res["cards"][0]["markup"]["inline_keyboard"]
    assert sorted(b["callback_data"] for row in kb for b in row) == [
        "gm_sel:-1001", "gm_sel:-1002", "gm_sel:-1003"]

    # 默认模板（留空）也带类型图标与引导语
    tpl = tb.template_graph("group")
    bot2 = tb.create_bot({"name": "群管模板2", "bot_type": "group", "graph": tpl})
    tb.record_bot_chat(bot2["id"], "-1009", title="默认样式群", chat_type="supergroup",
                       added_by="1")
    r2 = tb.run_graph(bot2, {"type": "command", "command": "/group", "text": "/group",
                             "chat_type": "private", "chat_id": "9", "user_id": "1",
                             "source": "sim"}, dry_run=True)
    assert "• 默认样式群（👥 超级群 · -1009）" in r2["replies"][0]


def test_save_db_template_as_content():
    """数据库保存信息：消息模板渲染结果写入入库内容（content），留空仍保存用户消息正文。"""
    bot = tb.create_bot({
        "name": "数据库模板测试", "bot_type": "flow",
        "graph": {"nodes": [
            _node("t", "trigger.command", command="/save"),
            _node("s", "action.save_db", conn="", table="tgbot_saved", tag="模板入库",
                  template="订单：{{text}} / 来自 {{first_name}}（{{vars.extra}}）"),
        ], "edges": [{"from": "t", "to": "s"}]},
    })
    res = tb.run_graph(bot, {"type": "command", "command": "/save", "text": "/save 测试内容",
                             "chat_type": "private", "chat_id": "88", "user_id": "99",
                             "first_name": "张三", "vars": {"extra": "VIP"},
                             "source": "sim"}, dry_run=True)
    sv = [s for s in res["steps"] if s["type"] == "action.save_db"][0]
    assert sv["status"] == "ok", sv
    rows = tb.list_saved(bot["id"], 10)
    assert rows and rows[0]["content"] == "订单：/save 测试内容 / 来自 张三（VIP）", rows

    # 留空模板：回退保存用户消息正文
    bot2 = tb.create_bot({
        "name": "数据库默认测试", "bot_type": "flow",
        "graph": {"nodes": [
            _node("t", "trigger.command", command="/save"),
            _node("s", "action.save_db", conn="", table="tgbot_saved", tag="默认入库",
                  template=""),
        ], "edges": [{"from": "t", "to": "s"}]},
    })
    tb.run_graph(bot2, {"type": "command", "command": "/save", "text": "/save 原文",
                        "chat_type": "private", "chat_id": "88", "user_id": "99",
                        "source": "sim"}, dry_run=True)
    rows2 = tb.list_saved(bot2["id"], 10)
    assert rows2 and rows2[0]["content"] == "/save 原文", rows2

    # 独立导出包引擎语法与模板字段
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    assert 'tpl_db_text' in tge._STANDALONE_BOT_PY
    # schema 含模板与格式字段，前端富文本映射同步
    spec = next(n for n in tb.NODE_CATALOG if n["type"] == "action.save_db")
    keys = [f["key"] for f in spec["fields"]]
    assert "template" in keys and "parse_mode" in keys
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert '"action.save_db": ["template"]' in js


def test_list_cards_template_fields(tmp_path):
    """列表类卡片（数据库查询/媒体导航/视频管理/频道审批/用户管理）支持自定义模板。"""
    spec_map = {n["type"]: n for n in tb.NODE_CATALOG}
    for nt in ("action.db_query", "action.media_nav", "action.video_manage",
               "action.channel_manage", "action.user_manage", "action.save_db"):
        keys = [f["key"] for f in spec_map[nt]["fields"]]
        if nt == "action.user_manage":
            assert "tpl_list" in keys
        else:
            assert "template" in keys and "parse_mode" in keys, nt

    def run_cmd(bot, cmd):
        return tb.run_graph(bot, {"type": "command", "command": cmd, "text": cmd,
                                  "chat_type": "private", "chat_id": "55", "user_id": "66",
                                  "first_name": "测试员", "source": "sim"}, dry_run=True)

    # 数据库查询：{{count}} / {{columns}} / {{list}}
    b1 = tb.create_bot({"name": "查询模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/q"),
                  _node("q", "action.db_query", sql="SELECT 1 AS aa, 'x' AS bb",
                        template="共{{count}}行｜{{columns}}｜\n{{list}}")],
        "edges": [{"from": "t", "to": "q"}]}})
    r1 = run_cmd(b1, "/q")
    assert r1["replies"][-1].startswith("共1行｜aa | bb｜"), r1["replies"]

    # 媒体导航：分类总览与文件列表模板
    d = tmp_path / "media"
    d.mkdir()
    (d / "a.mp4").write_bytes(b"12345")
    (d / "b.jpg").write_bytes(b"123")
    b2 = tb.create_bot({"name": "媒体模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/m"),
                  _node("m", "action.media_nav", dir_path=str(d), mode="按扩展名分类",
                        template="{{title}}|{{view}}|{{total}}|{{list}}")],
        "edges": [{"from": "t", "to": "m"}]}})
    r2 = run_cmd(b2, "/m")
    txt2 = r2["replies"][-1]
    assert txt2.startswith("🎬 媒体导航|分类总览|2|"), txt2
    assert "jpg" in txt2 and "mp4" in txt2

    # 视频管理：{{list}} / {{page}} / {{pages}} / {{total}}
    b3 = tb.create_bot({"name": "视频模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/v"),
                  _node("v", "action.video_manage", dir_path=str(d),
                        template="{{title}} 共{{total}} 第{{page}}/{{pages}}页\n{{list}}")],
        "edges": [{"from": "t", "to": "v"}]}})
    r3 = run_cmd(b3, "/v")
    txt3 = r3["replies"][-1]
    assert "📹 视频管理 共1 第1/1页" in txt3 and "• a.mp4（" in txt3, txt3

    # 频道与加群管理：{{mode}} / {{total}} / {{list}}
    b4 = tb.create_bot({"name": "频道模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/c"),
                  _node("c", "action.channel_manage", mode="手动审批",
                        template="模式={{mode}} 待审批={{total}}\n{{list}}")],
        "edges": [{"from": "t", "to": "c"}]}})
    r4 = run_cmd(b4, "/c")
    assert r4["replies"][-1].startswith("模式=手动审批 待审批=0"), r4["replies"]

    # 独立导出包引擎包含新增模板逻辑
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    for key in ("tpl_by_mode", "apply_tpl", "nav_vals", "channels_txt", "tpl_dq"):
        assert key in tge._STANDALONE_BOT_PY, key


def test_poll_quiz_stop_poll_lottery_templates():
    """投票 / 测验 / 结束投票 / 抽奖 支持自定义消息模板（含数组占位符）。"""
    # 投票
    b1 = tb.create_bot({"name": "投票模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/poll"),
                  _node("p", "action.poll", question="选哪个", options="A\nB",
                        template="{{question}}（共{{count}}项）\n{{list}}\n选项原文:{{options}}")],
        "edges": [{"from": "t", "to": "p"}]}})
    r1 = tb.run_graph(b1, {"type": "command", "command": "/poll", "text": "/poll",
                           "chat_type": "private", "chat_id": "1", "user_id": "2",
                           "source": "sim"}, dry_run=True)
    txt1 = r1["replies"][-1]
    assert txt1 == "选哪个（共2项）\n1. A\n2. B\n选项原文:A\nB", txt1

    # 测验
    b2 = tb.create_bot({"name": "测验模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/quiz"),
                  _node("p", "action.quiz", question="1+1?", options="1\n2\n3", correct="2",
                        explanation="基础算术",
                        template="题目：{{question}}\n{{list}}\n答案：{{answer}}（序号{{correct}}）\n解析：{{explanation}}")],
        "edges": [{"from": "t", "to": "p"}]}})
    r2 = tb.run_graph(b2, {"type": "command", "command": "/quiz", "text": "/quiz",
                           "chat_type": "private", "chat_id": "1", "user_id": "2",
                           "source": "sim"}, dry_run=True)
    txt2 = r2["replies"][-1]
    assert "答案：2（序号2）" in txt2 and "解析：基础算术" in txt2, txt2

    # 结束投票（模拟模式 + 模板）
    b3 = tb.create_bot({"name": "结束投票模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/endpoll"),
                  _node("p", "action.stop_poll", message_id="99",
                        template="结果：{{question}}／选项={{count}}／{{list}}")],
        "edges": [{"from": "t", "to": "p"}]}})
    r3 = tb.run_graph(b3, {"type": "command", "command": "/endpoll", "text": "/endpoll",
                           "chat_type": "private", "chat_id": "1", "user_id": "2",
                           "source": "sim"}, dry_run=True)
    txt3 = r3["replies"][-1]
    assert txt3.startswith("结果：／选项=0／"), txt3

    # 抽奖：即时开奖模板（{{winners}} / {{list}}）
    b4 = tb.create_bot({"name": "抽奖模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/lot"),
                  _node("l", "action.lottery", flow="即时开奖", mode="随机抽取",
                        participants="张三\n李四", count="1",
                        template="🎯 {{title}}｜共{{total}}人｜抽中：{{winners}}\n{{list}}")],
        "edges": [{"from": "t", "to": "l"}]}})
    r4 = tb.run_graph(b4, {"type": "command", "command": "/lot", "text": "/lot",
                           "chat_type": "private", "chat_id": "1", "user_id": "2",
                           "source": "sim"}, dry_run=True)
    txt4 = r4["replies"][-1]
    assert "🎯" in txt4 and "共2人" in txt4 and "抽中：" in txt4 and "• " in txt4, txt4

    # 抽奖：发起活动模板（{{title}} / {{prizes}} / {{join}} / {{draw}}）
    b5 = tb.create_bot({"name": "发起抽奖模板测试", "bot_type": "flow", "graph": {
        "nodes": [_node("t", "trigger.command", command="/lc"),
                  _node("l", "action.lottery", flow="发起抽奖", join_mode="点击按钮参与",
                        draw_trigger="满足人数开奖", target_count="5", count="1",
                        prizes="一等奖,100元,1",
                        template="活动：{{title}}\n说明：{{desc}}\n奖品：\n{{prizes}}\n参与：{{join}}\n开奖：{{draw}}")],
        "edges": [{"from": "t", "to": "l"}]}})
    r5 = tb.run_graph(b5, {"type": "command", "command": "/lc", "text": "/lc",
                           "chat_type": "group", "chat_id": "-100", "user_id": "2",
                           "first_name": "测试", "source": "sim"}, dry_run=True)
    txt5 = r5["replies"][-1]
    assert "奖品：\n🏅 一等奖 ×1（价值 100元）" in txt5, txt5
    assert "参与：" in txt5 and "开奖：" in txt5, txt5

    # 独立导出包引擎语法与模板逻辑
    from app.services.ide import tgbot_export as tge
    compile(tge._STANDALONE_BOT_PY, "bot.py", "exec")
    for key in ("lottery_tpl_resolve", "tpl_pl", "tpl_qz", "tpl_sp", "tpl_lr"):
        assert key in tge._STANDALONE_BOT_PY, key
    # schema 均含模板与格式字段
    spec_map = {n["type"]: n for n in tb.NODE_CATALOG}
    for nt in ("action.poll", "action.quiz", "action.stop_poll", "action.lottery"):
        keys = [f["key"] for f in spec_map[nt]["fields"]]
        assert "template" in keys and "parse_mode" in keys, nt
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    for nt in ("action.poll", "action.quiz", "action.stop_poll", "action.lottery"):
        assert '"%s": ["template"]' % nt in js, nt


def test_bot_vars_manage_and_runtime_injection():
    """变量管理：Bot 全局变量增删改，运行时自动注入 {{vars.名称}}，事件同名变量优先。"""
    import os
    bot = tb.create_bot({
        "name": "变量管理测试", "bot_type": "flow",
        "graph": {"nodes": [
            _node("t", "trigger.command", command="/send"),
            _node("r", "action.reply",
                  text="等级={{vars.vip_level}} 昵称={{vars.nick}} 事件={{vars.ev}} 缺省={{vars.none_var}}"),
        ], "edges": [{"from": "t", "to": "r"}]},
    })
    bid = bot["id"]
    assert tb.list_vars(bid) == []
    assert tb.save_bot_var(bid, "vip_level", "黄金")["ok"]
    assert tb.save_bot_var(bid, "nick", "小明", "测试备注")["ok"]
    # 非法变量名拦截
    assert not tb.save_bot_var(bid, "bad name", "x")["ok"]
    assert not tb.save_bot_var(bid, "", "x")["ok"]
    assert not tb.save_bot_var(bid, "a..b", "x")["ok"]
    rows = tb.list_vars(bid)
    assert [r["name"] for r in rows] == ["nick", "vip_level"]
    assert rows[0]["note"] == "测试备注"
    assert tb.get_bot_vars(bid) == {"nick": "小明", "vip_level": "黄金"}

    base_ev = {"type": "command", "command": "/send", "text": "/send",
               "chat_type": "private", "chat_id": "1", "user_id": "2", "source": "sim"}
    # 未显式传 vars：使用 Bot 全局变量
    r1 = tb.run_graph(bot, dict(base_ev), dry_run=True)
    reply1 = r1["replies"][-1]
    assert "等级=黄金" in reply1 and "昵称=小明" in reply1, reply1
    assert "缺省=" in reply1, reply1
    # 事件同名变量优先覆盖
    ev2 = dict(base_ev, vars={"vip_level": "铂金", "ev": "来自事件"})
    r2 = tb.run_graph(bot, ev2, dry_run=True)
    reply2 = r2["replies"][-1]
    assert "等级=铂金" in reply2 and "事件=来自事件" in reply2, reply2
    assert "昵称=小明" in reply2, reply2
    # 覆盖不回写持久化值
    assert tb.get_bot_vars(bid)["vip_level"] == "黄金"
    # 更新与删除
    assert tb.save_bot_var(bid, "vip_level", "钻石", "已升级")["ok"]
    rows2 = tb.list_vars(bid)
    assert [r for r in rows2 if r["name"] == "vip_level"][0]["value"] == "钻石"
    assert [r for r in rows2 if r["name"] == "vip_level"][0]["note"] == "已升级"
    assert tb.delete_bot_var(bid, "nick")
    assert [r["name"] for r in tb.list_vars(bid)] == ["vip_level"]
    r3 = tb.run_graph(bot, dict(base_ev), dry_run=True)
    assert "等级=钻石" in r3["replies"][-1] and "昵称=" in r3["replies"][-1]

    # 前端标签页与样式
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert 'id="tgbTabVars"' in js and 'id="tgbVarsPane"' in js
    assert "tgbLoadVars" in js and "/api/tgbot/vars" in js


def test_template_vars_catalog_and_api():
    """变量管理：卡片模板内置占位符目录（只读展示），覆盖所有已模板化的卡片字段。"""
    meta = tb.list_template_vars()
    assert any(v["name"] == "vars.名称" for v in meta["common"]), meta["common"]
    common_names = {v["name"] for v in meta["common"]}
    assert {"text", "first_name", "chat_id", "user_id", "cb_p1"} <= common_names
    cards = {c["type"]: c for c in meta["cards"]}
    # 每张卡片都来自真实节点目录，带中文名 / 图标 / 模板字段及占位符说明
    for t, c in cards.items():
        node = tb.NODE_MAP.get(t)
        assert node, t
        assert c["name"] == node["name"] and c["icon"] and c["fields"], t
        for f in c["fields"]:
            assert f["label"] and f["vars"], (t, f)
            for v in f["vars"]:
                assert v["name"] and v["desc"], (t, v)
    # 抽奖卡片：默认模板里的 {{title}} {{mode}} {{total}} {{count}} {{winners}} {{list}} 等
    lv = {v["name"] for f in cards["action.lottery"]["fields"] for v in f["vars"]}
    assert {"title", "mode", "total", "count", "winners", "list",
            "desc", "join", "draw", "prizes", "range", "error", "status"} <= lv
    # 节点目录中所有模板字段都要纳入目录，避免新增模板卡片后漏显示
    tpl_cards = {}
    for n in tb.NODE_CATALOG:
        for f in n.get("fields") or []:
            if f.get("key") in ("template", "template_html", "tpl_list", "tpl_home",
                                "admins_template"):
                tpl_cards.setdefault(n["type"], set()).add(f["key"])
    missing = {t: sorted(keys - {f["key"] for f in cards[t]["fields"]})
               for t, keys in tpl_cards.items() if t not in cards}
    assert not missing, missing
    for t, keys in tpl_cards.items():
        got = {f["key"] for f in cards[t]["fields"]}
        assert keys <= got, (t, sorted(keys - got))

    # 路由返回每个 Bot 的自定义变量 + 内置占位符目录
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp

    # 画布上实际存在哪些卡片，目录就只显示哪些卡片的变量
    bot = tb.create_bot({"name": "占位符目录测试", "bot_type": "flow",
                         "graph": {"nodes": [
                             _node("t", "trigger.command", command="/go"),
                             _node("l", "action.lottery", title="抽奖", template="tpl"),
                             _node("p", "action.poll", question="q", template="tpl"),
                             # 不带模板字段的卡片不应出现在目录里
                         ], "edges": []}})
    tb.save_bot_var(bot["id"], "vip_level", "黄金")
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.get("/api/tgbot/vars?bot_id=" + bot["id"])
    d = r.get_json()
    assert r.status_code == 200 and d["ok"] is True
    assert d["vars"] and d["vars"][0]["name"] == "vip_level"
    tv = d["template_vars"]
    assert tv["canvas_only"] is True
    assert tv["common"], tv["common"]
    got_types = [c["type"] for c in tv["cards"]]
    assert set(got_types) == {"action.lottery", "action.poll"}, got_types
    # 画布上的触发器 / 无模板字段卡片不进目录
    assert "trigger.command" in tv["node_types"]

    # 空画布：不显示任何卡片变量（前端提示先拖入卡片），但仍返回通用变量
    empty = tb.create_bot({"name": "空画布", "bot_type": "flow",
                           "graph": {"nodes": [], "edges": []}})
    r2 = client.get("/api/tgbot/vars?bot_id=" + empty["id"]).get_json()
    assert r2["template_vars"]["canvas_only"] is True
    assert r2["template_vars"]["cards"] == []
    assert r2["template_vars"]["common"]
    # 不带 bot_id（或 Bot 不存在）时保留完整目录（供旧调用 / 测试兜底）
    r3 = client.get("/api/tgbot/vars").get_json()
    assert r3["template_vars"]["canvas_only"] is False
    assert len(r3["template_vars"]["cards"]) == len(tb.TEMPLATE_VAR_CARDS)
    r4 = client.get("/api/tgbot/vars?bot_id=nope").get_json()
    assert len(r4["template_vars"]["cards"]) == len(tb.TEMPLATE_VAR_CARDS)
    # 多画布：任意画布上的卡片都算「画布存在」
    multi = tb.create_bot({"name": "多画布", "bot_type": "flow", "canvases": [
        {"id": "c1", "name": "画布 1", "graph": {"nodes": [
            _node("p", "action.poll", question="q", template="tpl")], "edges": []}},
        {"id": "c2", "name": "画布 2", "graph": {"nodes": [
            _node("l", "action.lottery", title="抽奖", template="tpl")], "edges": []}},
    ]})
    r5 = client.get("/api/tgbot/vars?bot_id=" + multi["id"]).get_json()
    assert {c["type"] for c in r5["template_vars"]["cards"]} == {
        "action.poll", "action.lottery"}

    # 前端：变量管理页展示占位符目录（搜索 / 展开 / 点击复制）
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert "tgb-vm-ph-var" in js and "tgbRenderPhBody" in js and "tgbVarsPhSearch" in js
    assert "template_vars" in js and "卡片模板变量" in js
    assert "已放置的卡片" in js and "当前画布上还没有带消息模板的卡片" in js
    css = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "css",
                            "65_TG_Bot_可视化编排.css"), encoding="utf-8").read()
    assert ".tgb-vm-ph-var" in css and ".tgb-vm-ph-search" in css


def test_template_var_preview_real_content_and_api(tmp_path, monkeypatch):
    """变量管理：点击占位符弹出悬浮框，返回字段此刻的真实内容；无内容时 available=False。"""
    d = tmp_path / "pv_media"
    d.mkdir()
    (d / "a.mp4").write_bytes(b"12345")
    (d / "b.jpg").write_bytes(b"123")
    bot = tb.create_bot({"name": "变量预览测试", "bot_type": "flow", "token": "123:ABC",
                         "graph": {"nodes": [
                             _node("t", "trigger.command", command="/go"),
                             _node("p", "action.poll", question="今晚吃啥",
                                   options="火锅\n烧烤\n拉面", template="tpl"),
                             _node("m", "action.media_nav", dir_path=str(d),
                                   mode="按扩展名分类", template="tpl"),
                             _node("c", "action.chat_picker", title="我的群组",
                                   prefix="gm_sel", template="tpl"),
                             _node("um", "action.user_manage", title="用户管理",
                                   tpl_home="tpl", tpl_list="tpl"),
                             _node("sd", "action.save_db", template="tpl"),
                             _node("ci", "action.chat_info", chat_id="-1001234567890",
                                   template="tpl"),
                             _node("il", "action.invite_link", action="创建邀请链接",
                                   chat_id="-1009", name="活动链接", template="tpl"),
                         ], "edges": []}})
    bid = bot["id"]

    def pv(ctype, var, field="template"):
        return tb.preview_template_var(bid, ctype, var, field)

    # 变量管理自定义变量 + 最近一条消息上下文
    assert tb.save_bot_var(bid, "vip_level", "黄金")["ok"]
    tb.add_log(bid, "in", text="/go 你好", chat_id="100", chat_type="private",
               user_id="200", user_name="小明", username="xm", message_id="55")
    assert pv("__common", "vars.名称")["value"] == "vip_level = 黄金"
    assert pv("__common", "vars.vip_level")["value"] == "黄金"
    assert pv("__common", "text")["value"] == "/go 你好"
    assert pv("__common", "first_name")["value"] == "小明"
    assert pv("__common", "command")["value"] == "/go"

    # 卡片配置 / 本地数据驱动的真实内容
    assert pv("action.poll", "question")["value"] == "今晚吃啥"
    assert pv("action.poll", "list")["value"] == "1. 火锅\n2. 烧烤\n3. 拉面"
    assert pv("action.poll", "count")["value"] == "3"
    assert pv("action.media_nav", "total")["value"] == "2"
    assert pv("action.media_nav", "names")["value"] == "jpg、mp4"
    assert pv("action.save_db", "text")["value"] == "/go 你好"
    assert pv("action.save_db", "first_name")["value"] == "小明"
    # save_db 预览不能产生写库副作用
    assert tb.list_saved(bid, 5) == []

    tb.record_bot_user(bid, {"user_id": "200", "first_name": "小明", "username": "xm",
                             "chat_id": "100", "chat_type": "private"}, "/go", "hi")
    assert pv("action.user_manage", "total", "tpl_home")["value"] == "1"
    rl = pv("action.user_manage", "list", "tpl_list")
    assert rl["available"] and "小明" in rl["value"]
    assert pv("action.user_manage", "view", "tpl_list")["value"] == "用户列表"
    tb.record_bot_chat(bid, "-1001", title="通知频道", chat_type="channel", added_by="200")
    assert pv("action.chat_picker", "total")["value"] == "1"
    assert "通知频道" in pv("action.chat_picker", "list")["value"]

    # 群信息：通过 Telegram API 读取实时内容（模拟）；拿不到时 available=False
    monkeypatch.setattr(tb, "call_api", lambda *a, **k: {
        "ok": True, "result": {
            "id": -1001234567890, "title": "真实测试群", "type": "supergroup",
            "description": "群简介", "permissions": {"can_send_messages": True}}}
        if (a[1] if len(a) > 1 else k.get("method")) == "getChat" else
        {"ok": True, "result": 42})
    tb._PV_CACHE.clear()
    assert pv("action.chat_info", "title")["value"] == "真实测试群"
    assert pv("action.chat_info", "member_count")["value"] == "42"
    assert pv("action.chat_info", "chat_id")["value"] == "-1001234567890"
    assert pv("action.chat_info", "user_status")["available"] is False  # 未配置查询成员
    monkeypatch.setattr(tb, "call_api", lambda *a, **k: {"ok": False, "error": "Forbidden"})
    tb._PV_CACHE.clear()
    rb = pv("action.chat_info", "title")
    assert rb["available"] is False and rb["value"] == ""
    assert "Forbidden" in rb["hint"]
    # 未执行过的卡片 / 空字段 -> available=False（前端显示「暂未获取」）
    assert pv("action.invite_link", "link")["available"] is False
    assert pv("action.invite_link", "name")["value"] == "活动链接"
    assert pv("action.question", "title")["available"] is False  # 卡型不存在
    assert pv("action.poll", "list")["available"] is True
    # 画布里没有该卡片 -> 暂未获取
    bot2 = tb.create_bot({"name": "无卡片", "bot_type": "flow",
                          "graph": {"nodes": [], "edges": []}})
    rn = tb.preview_template_var(bot2["id"], "action.poll", "question", "template")
    assert rn["available"] is False and "画布" in rn["hint"]

    # 路由
    from flask import Flask
    import app.config as config
    from app.routes.ide.tgbot import bp as tgbot_bp
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()
    r = client.get("/api/tgbot/var_preview?bot_id=%s&type=action.poll&field=template&var=question" % bid)
    rd = r.get_json()
    assert r.status_code == 200 and rd["ok"] is True and rd["available"] is True
    assert rd["value"] == "今晚吃啥"
    assert client.get("/api/tgbot/var_preview?bot_id=&type=x&var=y").status_code == 400

    # 前端：点击变量打开悬浮框并显示真实内容 / 暂未获取，含浮层样式
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert "tgbShowVarPreview" in js and "tgbCloseVarPop" in js
    assert "/api/tgbot/var_preview" in js and "暂未获取" in js
    assert "data-type=" in js and "data-field=" in js
    css = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "css",
                            "65_TG_Bot_可视化编排.css"), encoding="utf-8").read()
    assert ".tgb-vm-pop" in css and ".tgb-vm-pop-pre" in css


def test_loop_card_catalog_engine_nested_and_export(tmp_path):
    """循环卡片：逻辑控制目录 + 在线引擎（遍历/次数/空列表/上限/嵌套）+ 导出独立引擎同步支持。"""
    # 1) 目录：logic 分组，字段齐全，归类到前端「流程控制」子类
    spec = tb.NODE_MAP.get("logic.loop")
    assert spec and spec["group"] == "logic" and spec["name"] == "循环"
    keys = {f["key"] for f in spec["fields"]}
    assert {"mode", "items", "count", "var_item", "var_index", "max_loop"} <= keys
    assert any(n["type"] == "logic.loop" and n["group"] == "logic" for n in tb.NODE_CATALOG)

    def edge(eid, a, b, branch=""):
        return {"id": eid, "from": a, "to": b, "branch": branch}

    def mk(name, nodes, edges):
        bot = tb.create_bot({"name": name, "bot_type": "flow",
                             "graph": {"nodes": nodes, "edges": edges}})
        return bot

    ev = {"type": "command", "command": "/loop", "text": "/loop",
          "chat_id": "100", "user_id": "200", "source": "test"}

    # 2) 遍历列表：循环体里用 {{vars.xxx}} 取当前项，累加变量可跨轮保留；结束分支继续后续节点
    nodes = [
        _node("t", "trigger.command", command="/loop"),
        _node("l", "logic.loop", mode="遍历列表", items="苹果\n香蕉\n橘子",
              var_item="fruit", var_index="idx", max_loop="10"),
        _node("s", "logic.setvar", name="acc", value="{{vars.acc}}{{vars.idx}}.{{vars.fruit}};"),
        _node("r", "action.reply", text="第{{vars.idx}}项：{{vars.fruit}}"),
        _node("e", "action.reply", text="循环结束，共{{vars.idx}}项：{{vars.acc}}"),
    ]
    edges = [
        edge("e1", "t", "l"), edge("e2", "l", "s", "yes"), edge("e3", "s", "r"),
        edge("e4", "r", "l"), edge("e5", "l", "e", "no"),
    ]
    bot = mk("循环·遍历列表", nodes, edges)
    res = tb.run_graph(bot, ev, dry_run=True)
    assert res.get("error") in (None, "")
    assert res["replies"] == ["第1项：苹果", "第2项：香蕉", "第3项：橘子",
                              "循环结束，共3项：1.苹果;2.香蕉;3.橘子;"]
    # 步骤里能看到每轮循环与结束
    details = [str(s.get("detail") or "") for s in res["steps"] if s.get("type") == "logic.loop"]
    assert details[0].startswith("循环 1/3") and details[-1].startswith("循环结束（共 3 次）")

    # 3) 按次数：{{vars.item}} 为 1..N
    nodes2 = [
        _node("t", "trigger.command", command="/loop"),
        _node("l", "logic.loop", mode="按次数", count="3", var_item="times",
              var_index="n", max_loop="10"),
        _node("r", "action.reply", text="{{vars.n}}/{{vars.times}}"),
        _node("e", "action.reply", text="done"),
    ]
    edges2 = [edge("e1", "t", "l"), edge("e2", "l", "r", "yes"), edge("e3", "r", "l"),
              edge("e4", "l", "e", "no")]
    bot2 = mk("循环·按次数", nodes2, edges2)
    r2 = tb.run_graph(bot2, ev, dry_run=True)
    assert r2["replies"] == ["1/1", "2/2", "3/3", "done"]
    # 次数支持变量
    nodes2[1]["params"]["count"] = "{{vars.n}}"
    bot2b = mk("循环·次数变量", nodes2, edges2)
    r2b = tb.run_graph(bot2b, dict(ev, vars={"n": "2"}), dry_run=True)
    assert r2b["replies"] == ["1/1", "2/2", "done"]

    # 4) 空列表 / 0 次：不执行循环体，直接走结束分支
    nodes3 = [dict(x) for x in nodes2]
    nodes3[1] = _node("l", "logic.loop", mode="遍历列表", items="\n  \n", max_loop="5")
    bot3 = mk("循环·空列表", nodes3, edges2)
    assert tb.run_graph(bot3, ev, dry_run=True)["replies"] == ["done"]
    nodes3[1] = _node("l", "logic.loop", mode="按次数", count="0", max_loop="5")
    bot3b = mk("循环·零次", nodes3, edges2)
    assert tb.run_graph(bot3b, ev, dry_run=True)["replies"] == ["done"]

    # 5) 最大循环次数上限：列表 10 项、上限 3 -> 只跑 3 轮（防死循环）
    nodes4 = [dict(x) for x in nodes]
    nodes4[1] = _node("l", "logic.loop", mode="遍历列表",
                      items="\n".join("项%d" % i for i in range(1, 11)),
                      var_item="fruit", var_index="idx", max_loop="3")
    bot4 = mk("循环·上限", nodes4, edges)
    r4 = tb.run_graph(bot4, ev, dry_run=True)
    assert r4["replies"][-1] == "循环结束，共3项：1.项1;2.项2;3.项3;"
    # 上限字段最大 100，防止配置超大死循环
    nodes4[1]["params"]["max_loop"] = "99999"
    nodes4[1]["params"]["items"] = "x\ny"
    bot4b = mk("循环·上限钳制", nodes4, edges)
    assert "共2项" in tb.run_graph(bot4b, ev, dry_run=True)["replies"][-1]

    # 6) 嵌套循环：外层每轮重新从头跑内层
    nodes5 = [
        _node("t", "trigger.command", command="/loop"),
        _node("lo", "logic.loop", mode="遍历列表", items="A\nB",
              var_item="o", var_index="oi", max_loop="5"),
        _node("li", "logic.loop", mode="遍历列表", items="1\n2",
              var_item="i", var_index="ii", max_loop="5"),
        _node("r", "action.reply", text="{{vars.oi}}{{vars.o}}-{{vars.ii}}{{vars.i}}"),
        _node("e", "action.reply", text="end"),
    ]
    edges5 = [
        edge("e1", "t", "lo"), edge("e2", "lo", "li", "yes"), edge("e3", "li", "r", "yes"),
        edge("e4", "r", "li"), edge("e5", "li", "lo", "no"), edge("e6", "lo", "e", "no"),
    ]
    bot5 = mk("嵌套循环", nodes5, edges5)
    r5 = tb.run_graph(bot5, ev, dry_run=True)
    assert r5["replies"] == ["1A-11", "1A-22", "2B-11", "2B-22", "end"]

    # 7) 导出独立引擎：同一份图在导出的 bot.py 里同样按循环执行
    import os
    from app.services.ide import tgbot_export as tge
    src = tge._STANDALONE_BOT_PY
    compile(src, "bot.py", "exec")
    assert "logic.loop" in src and "def _loop_epoch" in src
    ns = {"__name__": "standalone_loop_test", "__file__": "/tmp/bot.py"}
    exec(compile(src, "bot.py", "exec"), ns)
    ns["DATA_DIR"] = str(tmp_path / "tgel")
    ns["DB_PATH"] = str(tmp_path / "tgel" / "bot.db")
    graph = {"nodes": [
        _node("t", "trigger.command", command="/loop"),
        _node("l", "logic.loop", mode="遍历列表", items="x\ny", var_item="it",
              var_index="idx", max_loop="5"),
        _node("r", "action.reply", text="{{vars.idx}}:{{vars.it}}"),
        _node("e", "action.reply", text="ok"),
    ], "edges": [
        edge("e1", "t", "l"), edge("e2", "l", "r", "yes"), edge("e3", "r", "l"),
        edge("e4", "l", "e", "no"),
    ]}
    ns["CONFIG"] = {"name": "导出循环", "token": "", "graph": graph,
                    "canvases": [{"id": "main", "name": "主画布", "graph": graph}]}
    out = []
    ns["say"] = lambda d, t="", chat_id="", detail="": out.append(t) if d == "out" else None
    ns["call_api"] = lambda *a, **k: {"ok": True, "result": {}}
    res_e = ns["_run_single_graph"](ev, graph=graph)
    assert out == ["1:x", "2:y", "ok"] and not res_e.get("error"), res_e

    # 8) 前端：逻辑控制分类映射、循环端口标签（循环体 / 结束）、隐藏多余 out 端口与连线说明
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert '"logic.loop": "logic:flow"' in js
    assert "TGB_BRANCH_LABELS" in js and '"logic.loop": { yes: "循环体", no: "结束" }' in js
    assert 'isLoop ? "" :' in js
    css = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "css",
                            "65_TG_Bot_可视化编排.css"), encoding="utf-8").read()
    assert ".tgb-port-tag { white-space: nowrap; }" in css


def test_loop_empty_and_variable_array_break_and_array_ops(tmp_path):
    """循环卡片：空列表试跑、从上游数组变量循环、中途退出循环、嵌套 break、数组处理算法与导出引擎同步。"""
    def edge(eid, a, b, branch=""):
        return {"id": eid, "from": a, "to": b, "branch": branch}

    def mk(name, nodes, edges):
        return tb.create_bot({"name": name, "bot_type": "flow",
                              "graph": {"nodes": nodes, "edges": edges}})

    ev = {"type": "command", "command": "/go", "text": "/go",
          "chat_id": "100", "user_id": "200", "source": "test"}

    # 1) 卡片目录：退出循环 / 数组处理
    bk = tb.NODE_MAP.get("logic.break")
    ar = tb.NODE_MAP.get("logic.array")
    assert bk and bk["name"] == "退出循环" and {f["key"] for f in bk["fields"]} == {"when"}
    assert ar and ar["name"] == "数组处理"
    assert {"source", "op", "field", "param", "name"} <= {f["key"] for f in ar["fields"]}
    ops = [f for f in ar["fields"] if f["key"] == "op"][0]["options"]
    assert {"排序（升序）", "排序（降序）", "去重", "反转", "筛选包含", "取前 N 项",
            "求和", "平均值", "最大值", "最小值", "拼接文本", "追加元素"} <= set(ops)

    # 2) 空列表试跑：不执行循环体，直接走「结束」分支，流程正常继续
    nodes0 = [
        _node("t", "trigger.command", command="/go"),
        _node("l", "logic.loop", mode="遍历列表", items="\n  \n", max_loop="5"),
        _node("b", "action.reply", text="循环体不应执行"),
        _node("e", "action.reply", text="空列表直接结束"),
    ]
    edges0 = [edge("e1", "t", "l"), edge("e2", "l", "b", "yes"), edge("e3", "b", "l"),
              edge("e4", "l", "e", "no")]
    r0 = tb.run_graph(mk("空列表试跑", nodes0, edges0), ev, dry_run=True)
    print("EMPTY STEPS", [(x.get("type"), x.get("detail")) for x in r0["steps"]])
    assert r0["replies"] == ["空列表直接结束"]
    ls0 = [x for x in r0["steps"] if x.get("type") == "logic.loop"]
    assert ls0 and ls0[0]["detail"] == "循环结束（共 0 次）"
    assert not any(x.get("id") == "b" for x in r0["steps"])
    # 按次数 0 次同样直接结束
    nodes0[1] = _node("l", "logic.loop", mode="按次数", count="0", max_loop="5")
    r0b = tb.run_graph(mk("按次数0次", nodes0, edges0), ev, dry_run=True)
    assert r0b["replies"] == ["空列表直接结束"]

    # 3) 从上游数组变量循环：JSON 取值得到数组对象（非字符串），循环对象项用 {{vars.row.字段}}
    jnodes = [
        _node("t", "trigger.command", command="/go"),
        _node("j", "logic.jget",
              source='{"data":[{"name":"苹果","score":30},{"name":"香蕉","score":10},{"name":"橙子","score":20}]}',
              path="data", name="rows"),
        _node("l", "logic.loop", items="{{vars.rows}}", var_item="row", max_loop="10"),
        _node("r", "action.reply", text="{{vars.index}}:{{vars.row.name}}={{vars.row.score}}"),
        _node("e", "action.reply", text="done"),
    ]
    jedges = [edge("e1", "t", "j"), edge("e2", "j", "l"), edge("e3", "l", "r", "yes"),
              edge("e4", "r", "l"), edge("e5", "l", "e", "no")]
    rj = tb.run_graph(mk("JSON数组循环", jnodes, jedges), ev, dry_run=True)
    print("JGET ARRAY", rj["replies"])
    assert rj["replies"] == ["1:苹果=30", "2:香蕉=10", "3:橙子=20", "done"]

    # 3b) 变量值是 Python 单引号列表文本（如 ['CC','MM']）时同样按数组解析
    py_bot = mk("单引号列表循环", [
        _node("t", "trigger.command", command="/go"),
        _node("l", "logic.loop", items="{{vars.list}}", var_item="o", var_index="oi", max_loop="5"),
        _node("r", "action.reply", text="{{vars.oi}}{{vars.o}}"),
        _node("e", "action.reply", text="end"),
    ], [edge("e1", "t", "l"), edge("e2", "l", "r", "yes"), edge("e3", "r", "l"),
        edge("e4", "l", "e", "no")])
    tb.save_bot_var(py_bot["id"], "list", "['CC','MM']")
    rp = tb.run_graph(py_bot, ev, dry_run=True)
    print("PY LIST LOOP", rp["replies"])
    assert rp["replies"] == ["1CC", "2MM", "end"]

    # 4) 从数据库查询卡片获取数组循环：db_rows_list（对象数组，列名->值）
    db_bot = mk("数据库数组上游", [
        _node("t", "trigger.command", command="/go"),
        _node("d", "action.db_query", sql="SELECT name, score FROM loop_items ORDER BY score DESC",
              save_as="db_rows"),
        _node("l", "logic.loop", items="{{vars.db_rows_list}}", var_item="it", max_loop="9"),
        _node("r", "action.reply", text="{{vars.it.name}}:{{vars.it.score}}"),
        _node("e", "action.reply", text="db done"),
    ], [edge("e1", "t", "d"), edge("e2", "d", "l"), edge("e3", "l", "r", "yes"),
        edge("e4", "r", "l"), edge("e5", "l", "e", "no")])
    tb._ensure_bot_data(db_bot["id"])
    conn = tb._bot_conn(db_bot["id"])
    conn.execute("CREATE TABLE IF NOT EXISTS loop_items (name TEXT, score INTEGER)")
    conn.execute("DELETE FROM loop_items")
    conn.executemany("INSERT INTO loop_items(name, score) VALUES(?,?)",
                     [("甲", 3), ("乙", 9), ("丙", 5)])
    conn.commit()
    conn.close()
    rd = tb.run_graph(db_bot, ev, dry_run=True)
    print("DB ARRAY", rd["replies"])
    assert [x for x in rd["replies"] if ":" in x][-3:] == ["乙:9", "丙:5", "甲:3"]
    assert rd["replies"][-1] == "db done"

    # 5) 中途退出循环：条件分支 → 退出循环（无条件）提前结束并走「结束」分支
    nodesb = [
        _node("t", "trigger.command", command="/go"),
        _node("z", "logic.setvar", name="acc", value="0"),
        _node("l", "logic.loop", mode="按次数", count="10", var_item="n", var_index="i", max_loop="20"),
        _node("m", "logic.math", a="{{vars.acc}}", op="加", b="{{vars.i}}", name="acc"),
        _node("c", "logic.condition", field="vars.acc", op="gte", value="6"),
        _node("k", "logic.break"),
        _node("e", "action.reply", text="提前结束 acc={{vars.acc}} i={{vars.i}}"),
    ]
    bedges = [edge("e1", "t", "z"), edge("e2", "z", "l"), edge("e3", "l", "m", "yes"),
              edge("e4", "m", "c"), edge("e5", "c", "k", "yes"), edge("e6", "c", "l", "no"),
              edge("e7", "l", "e", "no")]
    rb = tb.run_graph(mk("中途退出", nodesb, bedges), ev, dry_run=True)
    print("BREAK REPLIES", rb["replies"], [x.get("detail") for x in rb["steps"] if x.get("type") == "logic.loop"])
    assert rb["replies"] == ["提前结束 acc=6 i=3"]
    lsb = [x for x in rb["steps"] if x.get("type") == "logic.loop"]
    assert lsb[-1]["detail"] == "循环结束（共 3 次，中途退出）"
    assert any(x.get("type") == "logic.break" and "中途退出循环" in str(x.get("detail")) for x in rb["steps"])

    # 退出循环自带条件：不满足时从出边继续（连回循环卡片），满足时退出
    nodesw = [dict(x) for x in nodesb]
    nodesw[5] = _node("k", "logic.break", when="vars.acc|gte|6")
    edgesw = [edge("e1", "t", "z"), edge("e2", "z", "l"), edge("e3", "l", "m", "yes"),
              edge("e4", "m", "k"), edge("e5", "k", "l"), edge("e6", "l", "e", "no")]
    rw = tb.run_graph(mk("退出条件", nodesw, edgesw), ev, dry_run=True)
    print("BREAK WHEN", rw["replies"])
    assert rw["replies"] == ["提前结束 acc=6 i=3"]
    assert sum(1 for x in rw["steps"]
               if x.get("type") == "logic.break" and "未满足退出条件" in str(x.get("detail"))) == 2

    # 6) 嵌套循环里内层 break：只退出内层，外层继续下一轮
    nodesn = [
        _node("t", "trigger.command", command="/go"),
        _node("lo", "logic.loop", items="A\nB", var_item="o", var_index="oi", max_loop="5"),
        _node("li", "logic.loop", mode="按次数", count="5", var_item="n", var_index="ni", max_loop="9"),
        _node("kb", "logic.break", when="vars.ni|gte|2"),
        _node("r", "action.reply", text="{{vars.o}}/{{vars.ni}}"),
        _node("e", "action.reply", text="outer end"),
    ]
    edgesn = [edge("e1", "t", "lo"), edge("e2", "lo", "li", "yes"), edge("e3", "li", "kb", "yes"),
              edge("e4", "kb", "r"), edge("e5", "r", "li"), edge("e6", "li", "lo", "no"),
              edge("e7", "lo", "e", "no")]
    rn = tb.run_graph(mk("嵌套break", nodesn, edgesn), ev, dry_run=True)
    print("NESTED BREAK", rn["replies"])
    assert rn["replies"] == ["A/1", "B/1", "outer end"]

    # 7) 数组处理算法：排序 / 去重 / 筛选 / 取前N / 统计 / 拼接 / 追加 / 打乱
    arrjson = ('[{"name":"苹果","score":30,"tag":"水果"},{"name":"香蕉","score":10,"tag":"水果"},'
               '{"name":"橙子","score":20,"tag":"水果"},{"name":"苹果","score":30,"tag":"水果"}]')
    anodes = [
        _node("t", "trigger.command", command="/go"),
        _node("j", "logic.jget", source=arrjson, path="", name="rows"),
        _node("u", "logic.array", source="{{vars.rows}}", op="去重", name="uniq"),
        _node("s", "logic.array", source="{{vars.uniq}}", op="排序（降序）", field="score", name="sorted"),
        _node("f", "logic.array", source="{{vars.sorted}}", op="取前 N 项", param="2", name="top2"),
        _node("sm", "logic.array", source="{{vars.sorted}}", op="求和", field="score", name="total"),
        _node("av", "logic.array", source="{{vars.sorted}}", op="平均值", field="score", name="avg"),
        _node("mx", "logic.array", source="{{vars.sorted}}", op="最大值", field="score", name="mx"),
        _node("mn", "logic.array", source="{{vars.sorted}}", op="最小值", field="score", name="mn"),
        _node("ct", "logic.array", source="{{vars.uniq}}", op="计数", name="cnt"),
        _node("fl", "logic.array", source="{{vars.uniq}}", op="筛选包含", field="name", param="香", name="flt"),
        _node("rv", "logic.array", source="{{vars.sorted}}", op="反转", name="rev"),
        _node("jn", "logic.array", source="{{vars.top2}}", op="拼接文本", field="name", param="、", name="joined"),
        _node("ad", "logic.array", op="追加元素", param="新项", name="extra"),
        _node("sf", "logic.array", source="{{vars.uniq}}", op="随机打乱", name="shuf"),
        _node("out", "action.reply",
              text="{{vars.cnt}}|{{vars.total}}|{{vars.avg}}|{{vars.mx}}|{{vars.mn}}|{{vars.joined}}|"
                   "{{vars.top2}}|{{vars.flt}}|{{vars.rev}}|{{vars.extra}}|{{vars.shuf}}"),
    ]
    aedges = [edge("e%d" % i, anodes[i - 1]["id"], anodes[i]["id"]) for i in range(1, len(anodes))]
    ra = tb.run_graph(mk("数组算法", anodes, aedges), ev, dry_run=True)
    rep = ra["replies"][0]
    print("ARRAY REPLY", rep[:400])
    assert rep.startswith("3|60|20|30|10|苹果、橙子|"), rep[:80]
    assert "香蕉" in rep and rep.count("苹果") >= 2
    # top2 升序为空的去重结果排序（降序）前两项 = 苹果 30、橙子 20
    assert '"score": 30' in rep and '"score": 20' in rep and '"score": 10' not in rep.split("|")[6]
    assert rep.split("|")[9] == '["新项"]'
    # 随机打乱后仍为 3 项，且包含三种水果
    shuf = rep.split("|")[10]
    assert shuf.count('"name"') == 3 and all(x in shuf for x in ("苹果", "香蕉", "橙子"))
    # 数组结果保留为 list 类型，可供后续循环 / 模板引用
    assert isinstance(ra["replies"], list)

    # 8) 导出独立引擎同步：数组循环 + 中途退出 + 数组追加/排序
    from app.services.ide import tgbot_export as tge
    src = tge._STANDALONE_BOT_PY
    compile(src, "bot.py", "exec")
    assert "logic.break" in src and "logic.array" in src and "def _src_items" in src
    ns = {"__name__": "standalone_loop2_test", "__file__": "/tmp/bot.py"}
    exec(compile(src, "bot.py", "exec"), ns)
    ns["DATA_DIR"] = str(tmp_path / "tge2")
    ns["DB_PATH"] = str(tmp_path / "tge2" / "bot.db")
    graph = {"nodes": [
        _node("t", "trigger.command", command="/go"),
        _node("j", "logic.jget",
              source='[{"name":"甲"},{"name":"乙"},{"name":"丙"}]', path="", name="rows"),
        _node("l", "logic.loop", items="{{vars.rows}}", var_item="row", max_loop="9"),
        _node("a", "logic.array", op="追加元素", param="{{vars.row.name}}", name="acc"),
        _node("c", "logic.condition", field="vars.index", op="gte", value="2"),
        _node("k", "logic.break"),
        _node("s", "logic.array", source="{{vars.acc}}", op="排序（降序）", name="sorted"),
        _node("r", "action.reply", text="{{vars.sorted}}"),
    ], "edges": [
        edge("e1", "t", "j"), edge("e2", "j", "l"), edge("e3", "l", "a", "yes"),
        edge("e4", "a", "c"), edge("e5", "c", "k", "yes"), edge("e6", "c", "l", "no"),
        edge("e7", "l", "s", "no"), edge("e8", "s", "r"),
    ]}
    ns["CONFIG"] = {"name": "导出循环数组", "token": "", "graph": graph,
                    "canvases": [{"id": "main", "name": "主画布", "graph": graph}]}
    out = []
    ns["say"] = lambda d, t="", chat_id="", detail="": out.append(t) if d == "out" else None
    ns["call_api"] = lambda *a, **k: {"ok": True, "result": {}}
    res_e = ns["_run_single_graph"](ev, graph=graph)
    print("EXPORT LOOP2", out, res_e.get("error"))
    assert not res_e.get("error"), res_e
    assert len(out) == 1 and out[0] == '["甲", "乙"]', out

    # 9) 前端：分类映射、退出循环摘要与提示
    import os
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide", "js",
                           "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert '"logic.break": "logic:flow", "logic.array": "logic:var"' in js
    assert 'n.type === "logic.break"' in js and "中途退出当前循环" in js


def test_ai_generate_bot_uses_system_ai(monkeypatch):
    """AI 一句话生成机器人：服务端清洗/排版 + tgbotgen 系统 AI 模块 + 向导界面入口。"""
    import os
    from flask import Flask
    from app import config
    from app.routes.ide import ai as ai_routes
    from app.routes.ide.tgbot import bp as tgbot_bp
    from app.services.ide import tgbotai

    assert "tgbotgen" in ai_routes._SYS_MODULES

    raw = {
        "name": "循环问候",
        "bot_type": "flow",
        "description": "依次问候名单",
        "summary": "命令 /greet 触发，循环发送问候后结束",
        "nodes": [
            {"id": "cmd", "type": "trigger.command", "label": "命令 · /greet",
             "params": {"command": "/greet", "evil_key": "应被过滤"}},
            {"id": "loop", "type": "logic.loop", "label": "循环",
             "params": {"mode": "遍历列表", "items": "A\nB", "var_item": "name"}},
            {"id": "say", "type": "action.reply", "label": "问候", "params": {"text": "Hi {{vars.name}}"}},
            {"id": "done", "type": "action.reply", "label": "完成", "params": {"text": "完成"}},
            {"id": "bad", "type": "not.a.node", "params": {}},
        ],
        "edges": [
            {"from": "cmd", "to": "loop"},
            {"from": "loop", "to": "say", "branch": "yes"},
            {"from": "say", "to": "loop"},
            {"from": "loop", "to": "done", "branch": "no"},
            {"from": "cmd", "to": "ghost"},
            {"from": "loop", "to": "say", "branch": "yes"},
        ],
    }
    d = tgbotai.sanitize_draft(raw, "做个循环问候机器人")
    assert d["name"] == "循环问候" and d["bot_type"] == "flow"
    assert d["node_count"] == 4 and d["edge_count"] == 4, d
    assert any("无效" in w for w in d["warnings"])
    nodes = {n["id"]: n for n in d["graph"]["nodes"]}
    assert "evil_key" not in nodes["cmd"]["params"]
    assert nodes["cmd"]["params"]["match"] == "exact"  # 目录默认值已补齐
    assert nodes["loop"]["params"]["items"] == "A\nB"
    # 循环回边不参与分层：cmd < loop < say/done 横向递增
    assert nodes["cmd"]["x"] < nodes["loop"]["x"] < nodes["say"]["x"]
    assert nodes["done"]["x"] == nodes["say"]["x"]
    assert nodes["say"]["y"] != nodes["done"]["y"]
    # 估算高度不与其它卡片重叠
    boxes = []
    for n in d["graph"]["nodes"]:
        h = 148 + min(len(n["params"]), 6) * 26
        boxes.append((n["x"], n["y"], 208, h, n["id"]))
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            ov = (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and
                  a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
            assert not ov, (a[4], b[4])

    # 没有触发器时自动补默认入口并提示
    d2 = tgbotai.sanitize_draft({
        "name": "纯动作", "bot_type": "unknown_type",
        "nodes": [{"id": "r1", "type": "action.reply", "params": {"text": "hi"}}],
        "edges": [],
    }, "只发一条消息")
    assert d2["bot_type"] == "flow"
    assert any("触发器" in w for w in d2["warnings"])
    assert d2["node_count"] == 2
    auto = [n for n in d2["graph"]["nodes"] if n["type"] == "trigger.message"]
    assert auto and d2["graph"]["edges"][0]["from"] == auto[0]["id"]

    # 路由：使用系统 AI 模块 tgbotgen（monkeypatch 掉真实网络请求）
    app = Flask(__name__, template_folder=config.TEMPLATE_FOLDER,
                static_folder=config.STATIC_FOLDER)
    app.config["TESTING"] = True
    app.register_blueprint(tgbot_bp)
    client = app.test_client()

    bad = client.post("/api/tgbot/ai_generate", json={"desc": "  "})
    assert bad.status_code == 400 and bad.get_json()["ok"] is False

    calls = []

    def fake_ai(sys_prompt, user_text, timeout=150):
        calls.append((sys_prompt, user_text))
        assert "trigger.command" in sys_prompt and "action.reply" in sys_prompt
        assert "循环问候" in user_text
        return "```json\n" + json.dumps(raw, ensure_ascii=False) + "\n```", "fake-model", 88

    monkeypatch.setattr(tgbotai, "_call_ai", fake_ai)
    r = client.post("/api/tgbot/ai_generate", json={"desc": "做个循环问候机器人"})
    j = r.get_json()
    assert r.status_code == 200 and j["ok"] is True, j
    assert j["model"] == "fake-model" and j["draft"]["node_count"] == 4
    assert j["draft"]["graph"]["nodes"]
    assert calls and "现在时间" in calls[0][1]

    # 用返回的草稿直接创建 Bot，节点图可保存、可推演
    cr = client.post("/api/tgbot/bots", json={
        "name": j["draft"]["name"], "bot_type": j["draft"]["bot_type"],
        "description": j["draft"]["description"], "graph": j["draft"]["graph"],
    }).get_json()
    assert cr["ok"] and cr["bot"]["id"]
    bid = cr["bot"]["id"]
    saved = tb.get_bot(bid)
    assert len(saved["graph"]["nodes"]) == 4 and saved["graph"]["edges"]
    tb.delete_bot(bid)

    # 模块停用 / 未配置接口：分别返回 403 / 400 带提示
    def fake_disabled(sp, up, timeout=150):
        raise tgbotai.AiError("该功能已在「设置 → 系统 AI」中关闭，如需使用请在那里重新开启",
                              disabled=True)
    monkeypatch.setattr(tgbotai, "_call_ai", fake_disabled)
    r403 = client.post("/api/tgbot/ai_generate", json={"desc": "测试"})
    assert r403.status_code == 403 and r403.get_json()["disabled"] is True
    monkeypatch.setattr(tgbotai, "_call_ai", lambda sp, up, timeout=150: ("不是 JSON", "m", 1))
    r400 = client.post("/api/tgbot/ai_generate", json={"desc": "测试"})
    assert r400.status_code == 400 and r400.get_json()["ok"] is False

    # 前端：向导里的 AI 入口、AI 画布创建、样式与系统 AI 设置项
    root = os.path.join(os.path.dirname(__file__), "..", "app", "templates", "ide")
    js69 = open(os.path.join(root, "js", "69_TG_Bot_可视化拖动编排.js"), encoding="utf-8").read()
    assert 'id="tgbWizAiDesc"' in js69 and 'id="tgbWizAiGen"' in js69
    assert "/api/tgbot/ai_generate" in js69 and "创建并进入编排（AI 画布）" in js69
    assert "payload.graph = aiDraft.graph" in js69
    # AI 生成成功后自动创建 Bot 并进入画布编排（无需手动点创建）
    assert "doCreate(true)" in js69 and "aiAutoTimer" in js69
    assert "is-ai-loading" in js69 and "is-ai-done" in js69
    # 分步向导：AI 创建与手动选模板分属两步，AI 步骤不展示模板卡片
    assert 'id="tgbWizPaneAi"' in js69 and 'id="tgbWizPaneTpl"' in js69
    assert 'id="tgbWizManual"' in js69 and 'id="tgbWizBack"' in js69
    assert "tgb-wiz-step" in js69 and "showStep(2)" in js69 and "showStep(1)" in js69
    css65 = open(os.path.join(root, "css", "65_TG_Bot_可视化编排.css"), encoding="utf-8").read()
    assert ".tgb-wiz-ai-gen" in css65 and ".tgb-wiz-ai-res.ok" in css65
    # AI 区块动态效果：呼吸光晕 / 流光 / 扫描 / 加载点 / 入场动画
    assert "tgbWizAiGlow" in css65 and "tgbWizAiSweep" in css65 and "tgbWizAiScan" in css65
    assert "tgbWizDot" in css65 and "is-ai-loading" in css65 and "prefers-reduced-motion" in css65
    js15 = open(os.path.join(root, "js",
                             "15_设置页_仿_Trae_VS_Code_以_设置_标签页形式打开_可与文件标签并存.js"),
                encoding="utf-8").read()
    assert 'data-mod="tgbotgen"' in js15 and "/api/tgbot/ai_generate" in js15
