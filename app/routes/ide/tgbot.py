"""TG Bot 模块接口（IDE 左侧「TG Bot 机器人」面板与可视化编排工作台）。

端点一览
--------
GET    /api/tgbot/meta                 类型清单、节点目录、模板变量、轮询状态
GET    /api/tgbot/bots                 所有 bot（Token 脱敏）
POST   /api/tgbot/bots                 新建 bot（可带 graph）
GET    /api/tgbot/bots/<id>            单个 bot 详情
PUT    /api/tgbot/bots/<id>            保存 bot 配置 / 节点图
DELETE /api/tgbot/bots/<id>            删除 bot 及其日志
POST   /api/tgbot/bots/<id>/toggle     启用 / 停用 getUpdates 轮询
POST   /api/tgbot/bots/<id>/duplicate  复制 bot
POST   /api/tgbot/bots/<id>/test       模拟一条消息 / 回调 / Webhook，推演或真实发送
POST   /api/tgbot/bots/<id>/verify     校验 Token → getMe，并回填 bot 用户名
GET    /api/tgbot/logs                 运行日志（?bot_id=&limit=）
GET    /api/tgbot/saved                保存类节点落库记录（?bot_id=&limit=）
GET    /api/tgbot/db_columns           预览数据库保存卡片的按字段名自动匹配（?conn=&table=）
POST   /api/tgbot/hook/<id>            外部 Webhook 入站（可在后台接口模块放通）
POST   /api/tgbot/start                手动唤醒所有已启用 bot 的轮询线程

约定：成功 {"ok": true, ...}，失败 {"error": "..."} + 4xx/5xx。
"""
from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.ide import tgbot as tb

bp = Blueprint("tgbot", __name__)
_log = get_logger()


def _body():
    return request.get_json(silent=True) or {}


def _fail(msg, code=400):
    return jsonify({"ok": False, "error": str(msg)}), code


@bp.route("/api/tgbot/meta", methods=["GET"])
def api_tgbot_meta():
    return jsonify({"ok": True, **tb.meta(), "workers": tb.worker_status(),
                    "bots_count": len(tb.list_bots())})


@bp.route("/api/tgbot/bots", methods=["GET"])
def api_tgbot_list():
    return jsonify({"ok": True, "bots": tb.list_bots(), "workers": tb.worker_status()})


@bp.route("/api/tgbot/bots", methods=["POST"])
def api_tgbot_create():
    data = _body()
    if not str(data.get("name") or "").strip():
        return _fail("请填写 Bot 名称")
    try:
        bot = tb.create_bot(data)
        return jsonify({"ok": True, "bot": bot, "workers": tb.worker_status()})
    except Exception as e:
        _log.warning("新建 TG Bot 失败：%s", e)
        return _fail("新建失败，请稍后重试", 500)


@bp.route("/api/tgbot/bots/<bot_id>", methods=["GET"])
def api_tgbot_get(bot_id):
    bot = tb.get_bot(bot_id)
    if not bot:
        return _fail("Bot 不存在", 404)
    return jsonify({"ok": True, "bot": bot})


@bp.route("/api/tgbot/bots/<bot_id>", methods=["PUT", "POST"])
def api_tgbot_update(bot_id):
    try:
        bot = tb.update_bot(bot_id, _body())
    except Exception as e:
        _log.warning("保存 TG Bot 失败：%s", e)
        return _fail("保存失败，请稍后重试", 500)
    if not bot:
        return _fail("Bot 不存在", 404)
    return jsonify({"ok": True, "bot": bot, "workers": tb.worker_status()})


@bp.route("/api/tgbot/bots/<bot_id>", methods=["DELETE"])
def api_tgbot_delete(bot_id):
    if not tb.delete_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify({"ok": True, "workers": tb.worker_status()})


@bp.route("/api/tgbot/bots/<bot_id>/toggle", methods=["POST"])
def api_tgbot_toggle(bot_id):
    data = _body()
    enabled = bool(data.get("enabled"))
    bot = tb.set_enabled(bot_id, enabled)
    if not bot:
        return _fail("Bot 不存在", 404)
    return jsonify({"ok": True, "bot": bot, "workers": tb.worker_status()})


@bp.route("/api/tgbot/bots/<bot_id>/duplicate", methods=["POST"])
def api_tgbot_duplicate(bot_id):
    bot = tb.duplicate_bot(bot_id)
    if not bot:
        return _fail("Bot 不存在", 404)
    return jsonify({"ok": True, "bot": bot, "workers": tb.worker_status()})


@bp.route("/api/tgbot/bots/<bot_id>/verify", methods=["POST"])
def api_tgbot_verify(bot_id):
    """用当前 Token 调 getMe 验证连通性，成功返回 bot 用户信息。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    res = tb.call_api(bot["token"], "getMe", {}, bot["api_base"], bot["proxy"])
    if not res.get("ok"):
        return jsonify({"ok": False, "error": res.get("error") or "验证失败"})
    info = res.get("result") or {}
    return jsonify({"ok": True, "username": info.get("username", ""),
                    "first_name": info.get("first_name", ""), "bot": info})


@bp.route("/api/tgbot/bots/<bot_id>/test", methods=["POST"])
def api_tgbot_test(bot_id):
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    data = _body()
    text = str(data.get("text") or "你好")
    dry = data.get("dry_run", True)
    if data.get("source") == "webhook":
        res = tb.run_graph(bot, {"type": "newmember" if data.get("type") == "newmember" else "message",
                                 "source": "webhook", "text": text,
                                 "chat_id": str(data.get("chat_id") or ""),
                                 "message_id": str(data.get("message_id") or ""),
                                 "first_name": "Tester", "username": "tester",
                                 "command": "", "args": "",
                                 "media_type": str(data.get("media_type") or ""),
                                 "file_id": str(data.get("file_id") or ""),
                                 "file_name": str(data.get("file_name") or ""),
                                 "caption": str(data.get("caption") or ""),
                                 "member_names": str(data.get("member_names") or "")},
                           dry_run=bool(dry))
    else:
        is_cb = data.get("type") == "callback" or str(data.get("callback") or "") != ""
        cmd, args = "", ""
        if text.startswith("/"):
            parts = text.split(None, 1)
            cmd = parts[0].split("@")[0].lower()
            args = parts[1] if len(parts) > 1 else ""
        ev_type = "callback" if is_cb else (
            "newmember" if data.get("type") == "newmember" else "message")
        res = tb.run_graph(bot, {
            "type": ev_type,
            "source": "test", "text": text, "chat_id": str(data.get("chat_id") or ""),
            "message_id": str(data.get("message_id") or ""),
            "first_name": str(data.get("first_name") or "测试用户"),
            "username": str(data.get("username") or "tester"),
            "command": cmd, "args": args,
            "callback": str(data.get("callback") or ""),
            "media_type": str(data.get("media_type") or ""),
            "file_id": str(data.get("file_id") or ""),
            "file_name": str(data.get("file_name") or ""),
            "caption": str(data.get("caption") or ""),
            "member_names": str(data.get("member_names") or ""),
        }, dry_run=bool(dry))
    tb.add_log(bot_id, "test", text, str(data.get("chat_id") or ""),
               "推演完成" if dry else "真实发送完成")
    return jsonify({"ok": True, "dry_run": bool(dry), **res})


@bp.route("/api/tgbot/logs", methods=["GET"])
def api_tgbot_logs():
    return jsonify({"ok": True,
                    "logs": tb.list_logs(request.args.get("bot_id", ""),
                                         request.args.get("limit", 80))})


@bp.route("/api/tgbot/saved", methods=["GET"])
def api_tgbot_saved():
    return jsonify({"ok": True,
                    "saved": tb.list_saved(request.args.get("bot_id", ""),
                                           request.args.get("limit", 80))})


@bp.route("/api/tgbot/db_columns", methods=["GET"])
def api_tgbot_db_columns():
    """预览「数据库保存信息」节点按目标表字段名自动匹配的列与示例值。"""
    try:
        return jsonify(tb.preview_db_columns(request.args.get("conn", ""),
                                             request.args.get("table", "tgbot_saved")))
    except Exception as e:
        _log.warning("预览 TG Bot 数据库自动字段失败：%s", e)
        return _fail("读取目标表字段失败，请稍后重试", 500)


@bp.route("/api/tgbot/hook/<bot_id>", methods=["POST", "GET"])
def api_tgbot_hook(bot_id):
    """外部 Webhook 入口。GET 用于健康检查，POST 接收 JSON。"""
    if request.method == "GET":
        return jsonify({"ok": True, "bot": tb.get_bot(bot_id) is not None})
    body = request.get_json(silent=True)
    if body is None:
        body = {"text": request.get_data(as_text=True)[:3900]}
    try:
        res = tb.handle_webhook(bot_id, body or {})
    except Exception as e:
        _log.warning("TG Bot Webhook 处理异常：%s", e)
        return _fail("处理失败，请稍后重试", 500)
    return jsonify(res)


@bp.route("/api/tgbot/start", methods=["POST"])
def api_tgbot_start():
    return jsonify({"ok": True, "workers": tb.sync_workers()})
