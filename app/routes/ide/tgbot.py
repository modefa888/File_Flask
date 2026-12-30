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
POST   /api/tgbot/bots/<id>/export     按勾选内容导出 Bot 配置 JSON（附件下载）
POST   /api/tgbot/bots/<id>/export_py  导出可独立运行的 Python 项目包 zip（附件下载）
GET    /api/tgbot/bots/<id>/avatar          Bot 真实头像代理
GET    /api/tgbot/bots/<id>/media           模拟聊天窗口读取 Bot 媒体目录内的图片/视频/音频/文件
POST   /api/tgbot/bots/<id>/test       模拟一条消息 / 回调 / Webhook，推演或真实发送
POST   /api/tgbot/bots/<id>/menu       把「菜单设置」卡片的命令列表注册到 Telegram 底部菜单
POST   /api/tgbot/bots/<id>/verify     校验 Token → getMe，并回填 bot 用户名
GET    /api/tgbot/logs                 运行日志（?bot_id=&limit=）
GET    /api/tgbot/saved                保存类节点落库记录（?bot_id=&limit=）
GET    /api/tgbot/db_columns           预览数据库保存卡片的按字段名自动匹配（?conn=&table=）
POST   /api/tgbot/hook/<id>            外部 Webhook 入站（可在后台接口模块放通）
POST   /api/tgbot/start                手动唤醒所有已启用 bot 的轮询线程

约定：成功 {"ok": true, ...}，失败 {"error": "..."} + 4xx/5xx。
"""
from flask import Blueprint, Response, jsonify, request, send_file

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


@bp.route("/api/tgbot/bots/<bot_id>/export", methods=["POST"])
def api_tgbot_export(bot_id):
    """按勾选内容导出 Bot 配置 JSON（附件下载）。

    parts 可选值：base（基础信息）/ token（明文 Token）/ graph（节点图）/ data（运行数据）。
    """
    import json as _json
    import datetime as _dt
    from ...services.ide import tgbot_export as tge
    data = _body()
    parts = data.get("parts") if isinstance(data.get("parts"), list) else ["base", "graph"]
    payload = tge.build_export_payload(bot_id, [str(p) for p in parts])
    if not payload:
        return _fail("Bot 不存在", 404)
    raw = _json.dumps(payload, ensure_ascii=False, indent=2)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
    name = tge.safe_name((payload.get("base") or {}).get("name") or bot_id, bot_id)
    fname = "tgbot-%s-%s.json" % (name, stamp)
    return Response(raw, mimetype="application/json; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % fname})


@bp.route("/api/tgbot/bots/<bot_id>/export_py", methods=["POST"])
def api_tgbot_export_py(bot_id):
    """导出可独立运行的 Python 项目包 zip（bot.py 引擎 + 配置 + 说明）。"""
    from ...services.ide import tgbot_export as tge
    data = _body()
    fname, blob = tge.build_python_package(bot_id,
                                           include_token=bool(data.get("include_token", True)))
    if not blob:
        return _fail("Bot 不存在", 404)
    return Response(blob, mimetype="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % fname})


@bp.route("/api/tgbot/bots/<bot_id>/menu", methods=["POST"])
def api_tgbot_menu(bot_id):
    """把「菜单设置」卡片的命令列表注册为 Telegram 底部菜单（setMyCommands）。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    data = _body()
    raw = data.get("commands", "")
    cmds = tb._parse_bot_commands(raw)
    if not cmds:
        return _fail("命令列表为空，请按「/命令 说明」格式填写，每行一条")
    scope = str(data.get("scope") or "").strip()
    res = tb.register_menu(bot, raw, scope)
    if not res.get("ok"):
        return jsonify({"ok": False, "commands": cmds,
                        "error": res.get("error") or "设置命令菜单失败"})
    tb.add_log(bot_id, "log", "已注册底部命令菜单（%d 条）：%s" % (
        len(cmds), "、".join("/" + c["command"] for c in cmds[:6])), "", "菜单设置")
    return jsonify({"ok": True, "commands": cmds, "count": len(cmds)})


@bp.route("/api/tgbot/bots/<bot_id>/verify", methods=["POST"])
def api_tgbot_verify(bot_id):
    """用当前 Token 调 getMe 验证连通性，成功返回 bot 用户信息。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    from app.services.common import secret
    res = tb.call_api(secret.decrypt(bot["token"]), "getMe", {}, bot["api_base"], bot["proxy"])
    if not res.get("ok"):
        return jsonify({"ok": False, "error": res.get("error") or "验证失败"})
    info = res.get("result") or {}
    return jsonify({"ok": True, "username": info.get("username", ""),
                    "first_name": info.get("first_name", ""), "bot": info})


@bp.route("/api/tgbot/bots/<bot_id>/avatar", methods=["GET"])
def api_tgbot_avatar(bot_id):
    """返回 Bot 真实头像图片（自定义头像 URL 优先，否则从 Telegram 拉取）。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    custom = str(bot.get("avatar") or "").strip()
    if custom.startswith(("http://", "https://")) and "api.telegram.org" not in custom:
        import urllib.request
        from ...services.common import proxyutil
        try:
            req = urllib.request.Request(custom, headers={"User-Agent": "Mozilla/5.0"})
            opener = proxyutil.build_opener(bot.get("proxy") or "")
            with opener.open(req, timeout=8) as resp:
                data = resp.read()
                ctype = (resp.headers.get("Content-Type") or "image/png").split(";")[0].strip()
            if data and ctype.startswith("image/"):
                return Response(data, mimetype=ctype,
                                headers={"Cache-Control": "private, max-age=600"})
        except Exception:
            pass
    got = tb.fetch_bot_avatar(bot)
    if got:
        data, ctype = got
        return Response(data, mimetype=ctype,
                        headers={"Cache-Control": "private, max-age=600"})
    return _fail("暂无可用头像（可配置头像 URL 或验证 Token 后自动获取 Telegram 头像）", 404)


@bp.route("/api/tgbot/bots/<bot_id>/media", methods=["GET"])
def api_tgbot_media(bot_id):
    """模拟聊天窗口读取媒体：仅允许读取该 Bot 节点配置的媒体目录内的文件，支持 Range（视频进度拖动）。"""
    import mimetypes
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    fp = tb.resolve_bot_media(bot, request.args.get("path", ""))
    if not fp:
        return _fail("文件不存在或不在该 Bot 配置的媒体目录内", 404)
    ctype = mimetypes.guess_type(fp)[0] or "application/octet-stream"
    try:
        resp = send_file(fp, mimetype=ctype, conditional=True, max_age=3600)
    except Exception as e:
        _log.warning("读取 Bot 媒体失败：%s", e)
        return _fail("读取媒体文件失败", 500)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@bp.route("/api/tgbot/bots/<bot_id>/test", methods=["POST"])
def api_tgbot_test(bot_id):
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    data = _body()
    text = str(data.get("text") or "你好")
    dry = data.get("dry_run", True)
    req_type = str(data.get("type") or "").strip()
    ev_types = ("newmember", "join_request", "channel_post", "edited_message", "left_member")
    if data.get("source") == "webhook":
        wt = req_type if req_type in ev_types else "message"
        res = tb.run_graph(bot, {"type": wt, "source": "webhook", "text": text,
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
        is_cb = req_type == "callback" or str(data.get("callback") or "") != ""
        cmd, args = "", ""
        if text.startswith("/"):
            parts = text.split(None, 1)
            cmd = parts[0].split("@")[0].lower()
            args = parts[1] if len(parts) > 1 else ""
        ev_type = "callback" if is_cb else (req_type if req_type in ev_types else "message")
        res = tb.run_graph(bot, {
            "type": ev_type,
            "source": "test", "text": text, "chat_id": str(data.get("chat_id") or ""),
            "message_id": str(data.get("message_id") or ""),
            "first_name": str(data.get("first_name") or "测试用户"),
            "username": str(data.get("username") or "tester"),
            "user_id": str(data.get("user_id") or ""),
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
    # 真实发送同步写入收发消息，供「消息列表」查看（推演只留 test 日志，不污染消息列表）
    if not dry:
        tb.add_log(bot_id, "in", text, str(data.get("chat_id") or ""), "测试区真实发送 · 模拟入站")
        for reply in res.get("replies") or []:
            tb.add_log(bot_id, "out", reply, str(data.get("chat_id") or ""), "测试区真实发送 · 节点流输出")
    return jsonify({"ok": True, "dry_run": bool(dry), **res})


@bp.route("/api/tgbot/logs", methods=["GET"])
def api_tgbot_logs():
    return jsonify({"ok": True,
                    "logs": tb.list_logs(request.args.get("bot_id", ""),
                                         request.args.get("limit", 80))})


@bp.route("/api/tgbot/users", methods=["GET"])
def api_tgbot_users():
    bot_id = request.args.get("bot_id", "")
    d = tb.list_bot_users(bot_id, request.args.get("limit", 200))
    return jsonify({"ok": True, "users": d["users"], "total": d["total"],
                    "admins": tb.list_bot_admins(bot_id),
                    "blocks": tb.list_bot_blocks(bot_id)})


@bp.route("/api/tgbot/users/manage", methods=["POST"])
def api_tgbot_users_manage():
    """底部用户统计页的管理操作：设/删管理员、拉黑/解封。"""
    d = _body()
    bot_id = str(d.get("bot_id") or "")
    uid = str(d.get("user_id") or "").strip()
    op = str(d.get("op") or "")
    if not bot_id or not uid:
        return _fail("缺少 bot_id 或 user_id")
    fn = str(d.get("first_name") or "")[:80]
    un = str(d.get("username") or "")[:80]
    ops = {
        "set_admin": lambda: tb.set_bot_admin(bot_id, uid, fn, un),
        "remove_admin": lambda: tb.remove_bot_admin(bot_id, uid),
        "set_block": lambda: tb.set_bot_block(bot_id, uid, fn, un, str(d.get("reason") or "")[:200]),
        "remove_block": lambda: tb.remove_bot_block(bot_id, uid),
    }
    if op not in ops:
        return _fail("未知操作：" + op)
    if not ops[op]():
        return _fail("操作失败，请稍后重试", 500)
    labels = {"set_admin": "设为管理员", "remove_admin": "取消管理员",
              "set_block": "拉黑用户", "remove_block": "解封用户"}
    tb.add_log(bot_id, "log", "用户管理（后台）：%s %s" % (labels[op], uid), "", "用户管理")
    return jsonify({"ok": True, "op": op, "user_id": uid,
                    "admins": tb.list_bot_admins(bot_id),
                    "blocks": tb.list_bot_blocks(bot_id)})


@bp.route("/api/tgbot/messages", methods=["GET", "DELETE"])
def api_tgbot_messages():
    bot_id = request.args.get("bot_id", "")
    if request.method == "DELETE":
        return jsonify({"ok": True, "deleted": tb.clear_messages(bot_id)})
    return jsonify({"ok": True,
                    "total": tb.count_messages(bot_id),
                    "new_count": tb.count_messages(bot_id, request.args.get("after_ts", 0)),
                    "messages": tb.list_messages(bot_id,
                                                 request.args.get("limit", 100),
                                                 request.args.get("direction", ""),
                                                 request.args.get("q", ""))})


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
