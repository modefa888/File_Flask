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
POST   /api/tgbot/ai_generate          按自然语言描述用系统 AI 生成 Bot 节点图草稿
POST   /api/tgbot/bots/<id>/verify     校验 Token → getMe，并回填 bot 用户名
GET    /api/tgbot/logs                 运行日志（?bot_id=&limit=）
GET    /api/tgbot/saved                保存类节点落库记录（?bot_id=&limit=）
GET    /api/tgbot/db_columns           预览数据库保存卡片的按字段名自动匹配（?conn=&table=&bot_id=）
GET    /api/tgbot/botdb/tables         Bot 独立库数据表清单（含自定义表列结构）
POST   /api/tgbot/botdb/table/create   在 Bot 独立库创建自定义固定字段数据表
POST   /api/tgbot/botdb/table/drop     删除 Bot 独立库的自定义数据表（系统表禁止）
POST   /api/tgbot/hook/<id>            外部 Webhook 入站（可在后台接口模块放通）
POST   /api/tgbot/start                手动唤醒所有已启用 bot 的轮询线程
GET    /tgbot-admin[/<bot_id>]         动态后台管理网页（按 Bot 节点图自动生成管理模块）
GET    /api/tgbot/admin/<id>/schema    后台管理网页的模块清单与统计
GET    /api/tgbot/admin/<id>/module/<key>  按模块读取数据（records/messages/logs/users/...）
POST   /api/tgbot/admin/<id>/records/delete  删除保存记录（单条 / 按标签清空）
GET    /api/tgbot/admin/<id>/records.csv     导出保存记录 CSV
POST   /api/tgbot/admin/<id>/lotteries/draw  后台手动开奖
GET    /api/tgbot/admin/<id>/groups/chats    机器人所在群组 / 频道列表（含身份与权限）
POST   /api/tgbot/admin/<id>/groups/op       网页群管理操作（改名 / 简介 / 邀请 / 禁言 / 置顶 / 发消息 / 成员管理）
GET    /api/tgbot/admin/<id>/users/chat      某个用户与 Bot 的私聊对话（?user_id=&since= 实时增量）
POST   /api/tgbot/admin/<id>/users/message   以 Bot 身份向指定用户私聊发送消息
POST   /api/tgbot/admin/<id>/settings/save   保存 Bot 连接设置（名称 / Token / API 地址 / 代理 / 描述 / 启用）
POST   /api/tgbot/admin/<id>/settings/reconnect  重启该 Bot 的轮询线程（修改代理后立即重连）

约定：成功 {"ok": true, ...}，失败 {"error": "..."} + 4xx/5xx。
"""
from flask import Blueprint, Response, jsonify, render_template, request, send_file

from ...log import get_logger
from ...services.ide import ailive
from ...services.ide import tgbot as tb
from ...services.ide import tgbot_admin as tba
from ...services.ide import tgbotai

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


@bp.route("/api/tgbot/ai_generate", methods=["POST"])
@ailive.tracked("tgbotgen")
def api_tgbot_ai_generate():
    """AI 一句话生成机器人：按描述返回 Bot 草稿（名称 / 类型 / 节点图 / 说明）。

    使用系统 AI 的 tgbotgen 模块（设置 → 系统 AI 可单独指定模型或停用）。
    入参：{desc, name?}；返回：{ok, draft:{name, bot_type, description, summary,
    graph, warnings, node_count, edge_count}, model, warning}
    """
    data = _body()
    desc = str(data.get("desc") or "").strip()
    if not desc:
        return _fail("请先用一句话描述你想要的机器人功能")
    try:
        draft = tgbotai.generate_bot(desc, str(data.get("name") or "").strip())
        return jsonify({"ok": True, "draft": draft, "model": draft.get("model", ""),
                        "warning": "；".join(draft.get("warnings") or []),
                        "elapsed_ms": draft.get("elapsed_ms", 0)})
    except tgbotai.AiError as e:
        status = 403 if e.disabled else 400
        return jsonify({"ok": False, "error": str(e), "disabled": e.disabled,
                        "need_config": e.need_config}), status
    except Exception as e:                              # noqa: BLE001
        _log.warning("AI 生成 TG Bot 失败：%s", e)
        return _fail("AI 生成失败，请稍后重试", 500)


@bp.route("/api/tgbot/ai_edit", methods=["POST"])
@ailive.tracked("tgbotgen")
def api_tgbot_ai_edit():
    """AI 对话修改画布：按用户要求修改现有节点图并返回完整草稿。

    使用系统 AI 的 tgbotgen 模块。入参：{graph:{nodes,edges}, desc,
    history?:[{role,content}], bot_name?, bot_type?, images?:[dataUrl,...]}；
    返回结构同 ai_generate。images 为可选图片（data:image/...;base64），供多模态模型参考。
    """
    data = _body()
    desc = str(data.get("desc") or "").strip()
    images = data.get("images") if isinstance(data.get("images"), list) else []
    if not desc and not images:
        return _fail("请先描述要新增或修改的功能，或附上一张图片")
    graph = data.get("graph")
    if not isinstance(graph, dict) or not (graph.get("nodes") or []):
        return _fail("当前画布为空，请先拖入功能卡片，或用「新建 Bot」的 AI 生成")
    history = data.get("history") if isinstance(data.get("history"), list) else []
    try:
        draft = tgbotai.edit_bot(graph, desc, history,
                                 str(data.get("bot_name") or "").strip(),
                                 str(data.get("bot_type") or "").strip(),
                                 images=images)
        return jsonify({"ok": True, "draft": draft, "model": draft.get("model", ""),
                        "warning": "；".join(draft.get("warnings") or []),
                        "elapsed_ms": draft.get("elapsed_ms", 0)})
    except tgbotai.AiError as e:
        status = 403 if e.disabled else 400
        return jsonify({"ok": False, "error": str(e), "disabled": e.disabled,
                        "need_config": e.need_config}), status
    except Exception as e:                              # noqa: BLE001
        _log.warning("AI 修改 TG Bot 画布失败：%s", e)
        return _fail("AI 修改失败，请稍后重试", 500)


@bp.route("/api/tgbot/ai_consult", methods=["POST"])
@ailive.tracked("tgbotgen")
def api_tgbot_ai_consult():
    """AI 只读咨询：阅读当前画布并回答 / 给建议，绝不修改画布。

    入参：{graph:{nodes,edges}, desc, history?:[{role,content}], bot_name?, bot_type?,
    images?:[dataUrl,...]}；返回：{ok:true, answer, model, elapsed_ms}
    """
    data = _body()
    desc = str(data.get("desc") or "").strip()
    images = data.get("images") if isinstance(data.get("images"), list) else []
    if not desc and not images:
        return _fail("请输入要咨询的问题，或附上一张图片")
    graph = data.get("graph")
    if not isinstance(graph, dict) or not (graph.get("nodes") or []):
        return _fail("当前画布为空，请先拖入功能卡片，或用「新建 Bot」的 AI 生成")
    history = data.get("history") if isinstance(data.get("history"), list) else []
    try:
        res = tgbotai.consult_bot(graph, desc, history,
                                  str(data.get("bot_name") or "").strip(),
                                  str(data.get("bot_type") or "").strip(),
                                  images=images)
        return jsonify({"ok": True, "readonly": True, "answer": res["answer"],
                        "model": res.get("model", ""), "elapsed_ms": res.get("elapsed_ms", 0)})
    except tgbotai.AiError as e:
        status = 403 if e.disabled else 400
        return jsonify({"ok": False, "error": str(e), "disabled": e.disabled,
                        "need_config": e.need_config}), status
    except Exception as e:                              # noqa: BLE001
        _log.warning("AI 只读咨询 TG Bot 画布失败：%s", e)
        return _fail("AI 咨询失败，请稍后重试", 500)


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
        return _fail("命令列表为空，请按「/命令,说明,作用范围,是否管理员」格式填写，每行一条")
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


@bp.route("/api/tgbot/bots/<bot_id>/node_test", methods=["POST"])
def api_tgbot_node_test(bot_id):
    """单独试运行一个节点（当前支持数据库查询）：不发送消息、不写运行日志。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    data = _body()
    ntype = str(data.get("type") or "")
    if ntype == "action.db_query":
        res = tb.test_db_query(bot, data.get("params") or {}, data.get("sample") or {})
        if not res.get("ok"):
            return jsonify({"ok": False, "error": res.get("error") or "运行失败"})
        return jsonify(res)
    return _fail("该节点类型暂不支持单独运行测试（当前支持：数据库查询）")


@bp.route("/api/tgbot/bots/<bot_id>/test", methods=["POST"])
def api_tgbot_test(bot_id):
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    data = _body()
    text = str(data.get("text") or "你好")
    dry = data.get("dry_run", True)
    req_type = str(data.get("type") or "").strip()
    ev_types = ("newmember", "join_request", "channel_post", "edited_message", "left_member",
                "chat_member", "my_chat_member", "chat_change", "pinned_message",
                "group_migrate", "video_chat", "forum_topic",
                "inline_query", "chosen_inline_result", "poll_answer", "message_reaction",
                "web_app_data", "users_shared", "chat_shared",
                "pre_checkout_query", "shipping_query",
                "edited_channel_post", "business_connection", "business_message",
                "edited_business_message", "deleted_business_messages",
                "message_reaction_count", "poll", "purchased_paid_media",
                "chat_boost", "removed_chat_boost")
    ev_extra = {}
    for _k in ("change", "new_title", "old_chat_id", "new_chat_id", "pinned_text",
               "pinned_message_id", "topic_name", "old_status", "new_status",
               "operator_id", "operator_name",
               "query", "result_id", "poll_id", "option_ids", "emoji", "emojis",
               "old_emojis", "web_app_data", "button_text",
               "request_id", "user_ids", "shared_chat_id",
               "invoice_payload", "currency", "total_amount",
               "pre_checkout_query_id", "shipping_query_id", "shipping_country",
               "business_connection_id", "is_enabled", "can_reply",
               "message_ids", "poll_question", "paid_media_payload", "boost_id"):
        if data.get(_k) not in (None, ""):
            ev_extra[_k] = str(data.get(_k))[:1000]
    if data.get("source") == "webhook":
        wt = req_type if req_type in ev_types else "message"
        ev_hook = {"type": wt, "source": "webhook", "text": text,
                   "chat_id": str(data.get("chat_id") or ""),
                   "message_id": str(data.get("message_id") or ""),
                   "first_name": "Tester", "username": "tester",
                   "command": "", "args": "",
                   "media_type": str(data.get("media_type") or ""),
                   "file_id": str(data.get("file_id") or ""),
                   "file_name": str(data.get("file_name") or ""),
                   "caption": str(data.get("caption") or ""),
                   "member_names": str(data.get("member_names") or "")}
        ev_hook.update(ev_extra)
        res = tb.run_graph(bot, ev_hook, dry_run=bool(dry))
    else:
        is_cb = req_type == "callback" or str(data.get("callback") or "") != ""
        cmd, args = "", ""
        if text.startswith("/"):
            parts = text.split(None, 1)
            cmd = parts[0].split("@")[0].lower()
            args = parts[1] if len(parts) > 1 else ""
        ev_type = "callback" if is_cb else (req_type if req_type in ev_types else "message")
        ev_test = {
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
        }
        ev_test.update(ev_extra)
        res = tb.run_graph(bot, ev_test, dry_run=bool(dry))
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


@bp.route("/api/tgbot/messages/media", methods=["GET"])
def api_tgbot_messages_media():
    """消息列表里的图片 / 视频预览：按日志 ID 从该 Bot 记录取 file_id 并缓存下载。"""
    bot_id = request.args.get("bot_id", "")
    if not bot_id or not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        path, ctype, err = tb.log_message_media(
            bot_id, request.args.get("log_id", ""), request.args.get("kind") or "full")
    except Exception as e:
        _log.warning("读取消息媒体失败（bot=%s）：%s", bot_id, e)
        return _fail("读取消息媒体失败，请稍后重试", 500)
    if not path:
        return _fail(err or "媒体文件不存在", 404)
    try:
        resp = send_file(path, mimetype=ctype or "application/octet-stream",
                         conditional=True, max_age=3600)
    except Exception as e:
        _log.warning("读取消息媒体文件失败（bot=%s）：%s", bot_id, e)
        return _fail("读取媒体文件失败", 500)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@bp.route("/api/tgbot/saved", methods=["GET"])
def api_tgbot_saved():
    return jsonify({"ok": True,
                    "saved": tb.list_saved(request.args.get("bot_id", ""),
                                           request.args.get("limit", 80))})


@bp.route("/api/tgbot/vars", methods=["GET"])
def api_tgbot_vars():
    """列出 Bot 全局变量（底部「变量管理」页）+ 卡片模板占位符目录（只读展示）。"""
    bot_id = request.args.get("bot_id", "")
    return jsonify({"ok": True, "vars": tb.list_vars(bot_id),
                    "template_vars": tb.list_template_vars(bot_id)})


@bp.route("/api/tgbot/vars", methods=["POST"])
def api_tgbot_vars_save():
    """新增 / 更新 Bot 全局变量。"""
    d = _body()
    bot_id = str(d.get("bot_id") or "")
    res = tb.save_bot_var(bot_id, str(d.get("name") or ""),
                          d.get("value", ""), str(d.get("note") or ""))
    if not res.get("ok"):
        return _fail(res.get("error") or "保存变量失败")
    return jsonify({"ok": True, "name": res.get("name"),
                    "vars": tb.list_vars(bot_id)})


@bp.route("/api/tgbot/vars/delete", methods=["POST"])
def api_tgbot_vars_delete():
    """删除 Bot 全局变量。"""
    d = _body()
    bot_id = str(d.get("bot_id") or "")
    name = str(d.get("name") or "").strip()
    if not bot_id or not name:
        return _fail("缺少 bot_id 或变量名")
    ok = tb.delete_bot_var(bot_id, name)
    return jsonify({"ok": bool(ok), "vars": tb.list_vars(bot_id)})


@bp.route("/api/tgbot/var_preview", methods=["GET"])
def api_tgbot_var_preview():
    """变量管理点击占位符：返回该字段此刻的真实内容（无内容时 available=False）。"""
    res = tb.preview_template_var(
        request.args.get("bot_id", ""), request.args.get("type", ""),
        request.args.get("var", ""), request.args.get("field", ""))
    if not res.get("ok"):
        return _fail(res.get("error") or "获取变量内容失败")
    return jsonify(res)


@bp.route("/api/tgbot/db_columns", methods=["GET"])
def api_tgbot_db_columns():
    """预览「数据库保存信息」节点按目标表字段名自动匹配的列与示例值。"""
    try:
        return jsonify(tb.preview_db_columns(request.args.get("conn", ""),
                                             request.args.get("table", "tgbot_saved"),
                                             bot_id=request.args.get("bot_id", "")))
    except Exception as e:
        _log.warning("预览 TG Bot 数据库自动字段失败：%s", e)
        return _fail("读取目标表字段失败，请稍后重试", 500)


@bp.route("/api/tgbot/botdb/tables", methods=["GET"])
def api_tgbot_botdb_tables():
    """Bot 独立库全部数据表（含自定义表列结构）：保存节点选表与数据库管理面板使用。"""
    bot = tb.get_bot(str(request.args.get("bot_id") or ""))
    if not bot:
        return _fail("Bot 不存在", 404)
    try:
        return jsonify({"ok": True, "tables": tb.bot_tables(str(bot.get("id") or ""))})
    except Exception as e:
        _log.warning("读取 Bot 数据表清单失败：%s", e)
        return _fail("读取数据表清单失败，请稍后重试", 500)


@bp.route("/api/tgbot/botdb/table/create", methods=["POST"])
def api_tgbot_botdb_table_create():
    """在 Bot 独立库中创建自定义固定字段数据表（底部「数据库管理」新建表）。"""
    d = _body()
    bot = tb.get_bot(str(d.get("bot_id") or ""))
    if not bot:
        return _fail("Bot 不存在", 404)
    res = tb.create_bot_table(str(bot.get("id") or ""), str(d.get("table") or ""),
                              d.get("columns") or [], bool(d.get("auto_id", True)))
    if not res.get("ok"):
        return _fail(res.get("error") or "创建数据表失败")
    return jsonify(res)


@bp.route("/api/tgbot/botdb/table/drop", methods=["POST"])
def api_tgbot_botdb_table_drop():
    """删除 Bot 独立库中的自定义数据表（tgbot_ 内置系统表禁止删除）。"""
    d = _body()
    bot = tb.get_bot(str(d.get("bot_id") or ""))
    if not bot:
        return _fail("Bot 不存在", 404)
    res = tb.drop_bot_table(str(bot.get("id") or ""), str(d.get("table") or ""))
    if not res.get("ok"):
        return _fail(res.get("error") or "删除数据表失败")
    return jsonify(res)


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


# ---------------------------------------------------------------------------
# 万能动态后台管理网页（根据 Bot 节点图中的功能卡片自动生成模块）
# ---------------------------------------------------------------------------
@bp.route("/tgbot-admin")
@bp.route("/tgbot-admin/<bot_id>")
def tgbot_admin_page(bot_id=""):
    """独立的后台管理网页：不带 bot_id 为 Bot 选择页，带 bot_id 为对应 Bot 的动态后台。"""
    bot = tb.get_bot(bot_id) if bot_id else None
    if bot_id and not bot:
        return render_template("tgbot/admin.html", bot_id="", bot_name="",
                               missing_id=bot_id), 404
    return render_template("tgbot/admin.html", bot_id=bot_id if bot else "",
                           bot_name=(bot or {}).get("name") or "", missing_id="")


@bp.route("/api/tgbot/admin/<bot_id>/schema", methods=["GET"])
def api_tgbot_admin_schema(bot_id):
    bot = tb.get_bot(bot_id)
    if not bot:
        return _fail("Bot 不存在", 404)
    return jsonify(tba.build_schema(bot))


@bp.route("/api/tgbot/admin/<bot_id>/module/<key>", methods=["GET"])
def api_tgbot_admin_module(bot_id, key):
    bot = tb.get_bot(bot_id)
    if not bot:
        return _fail("Bot 不存在", 404)
    try:
        data = tba.module_payload(bot, key, request.args)
    except Exception as e:
        _log.warning("读取 Bot 后台模块失败（bot=%s module=%s）：%s", bot_id, key, e)
        return _fail("读取模块数据失败，请稍后重试", 500)
    if data is None:
        return _fail("该 Bot 未生成此管理模块", 404)
    return jsonify(data)


@bp.route("/api/tgbot/admin/<bot_id>/menu/save", methods=["POST"])
def api_tgbot_admin_menu_save(bot_id):
    """后台网页修改某张「菜单设置」卡片的命令 / 生效范围（所有聊天 / 仅私聊 / 仅群聊 / 仅群管理员）。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    d = _body()
    node_id = str(d.get("node_id") or "")
    if not node_id:
        return _fail("缺少菜单卡片 ID")
    res = tb.update_menu_node(bot_id, node_id, d.get("commands"), d.get("scope"))
    if res is None:
        return _fail("未找到对应的菜单设置卡片", 404)
    if not res.get("ok"):
        return jsonify(res)
    sync = None
    if d.get("sync"):
        sync = tb.sync_all_menus(bot_id)
    tb.add_log(bot_id, "log", "后台网页更新命令菜单（范围：%s）：%s" % (
        res.get("scope") or "所有聊天",
        "、".join("/" + c["command"] for c in (res.get("commands") or [])[:6])), "", "菜单设置")
    return jsonify({"ok": True, "node_id": node_id, "scope": res.get("scope"),
                    "scope_key": res.get("scope_key"),
                    "commands": res.get("commands") or [],
                    "cleanup_error": res.get("cleanup_error") or "", "sync": sync})


@bp.route("/api/tgbot/admin/<bot_id>/menu/add", methods=["POST"])
def api_tgbot_admin_menu_add(bot_id):
    """后台网页新增权限范围菜单卡片（写入主画布，可选择立即同步到 Telegram）。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    d = _body()
    res = tb.add_menu_node(bot_id, d.get("commands"), d.get("scope"), d.get("label"))
    if res is None:
        return _fail("Bot 不存在", 404)
    if not res.get("ok"):
        return jsonify(res)
    sync = tb.sync_all_menus(bot_id) if d.get("sync") else None
    tb.add_log(bot_id, "log", "后台网页新增命令菜单（范围：%s）：%s" % (
        res.get("scope") or "所有聊天",
        "、".join("/" + c["command"] for c in (res.get("commands") or [])[:6])), "", "菜单设置")
    return jsonify({"ok": True, "node_id": res.get("node_id"), "label": res.get("label"),
                    "scope": res.get("scope"), "scope_key": res.get("scope_key"),
                    "commands": res.get("commands") or [], "sync": sync})


@bp.route("/api/tgbot/admin/<bot_id>/menu/sync_all", methods=["POST"])
def api_tgbot_admin_menu_sync_all(bot_id):
    """把该 Bot 全部生效范围的命令菜单强制重新同步到 Telegram（setMyCommands）。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return _fail("Bot 不存在", 404)
    res = tb.sync_all_menus(bot_id)
    if res.get("registered"):
        tb.add_log(bot_id, "log", "后台网页同步全部命令菜单：%d 条命令" % res["registered"],
                   "", "菜单设置")
    return jsonify(res)


@bp.route("/api/tgbot/admin/<bot_id>/records/delete", methods=["POST"])
def api_tgbot_admin_records_delete(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    d = _body()
    if d.get("clear"):
        n = tba.clear_records(bot_id, str(d.get("tag") or ""))
        tb.add_log(bot_id, "log", "后台网页清空保存记录（%d 条%s）" % (
            n, "，标签：" + str(d.get("tag")) if d.get("tag") else ""), "", "后台管理")
    else:
        ids = d.get("ids") if isinstance(d.get("ids"), list) else []
        n = tba.delete_records(bot_id, [str(x) for x in ids])
        tb.add_log(bot_id, "log", "后台网页删除保存记录 %d 条" % n, "", "后台管理")
    return jsonify({"ok": True, "deleted": n})


@bp.route("/api/tgbot/admin/<bot_id>/records.csv", methods=["GET"])
def api_tgbot_admin_records_csv(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    raw = tba.records_csv(bot_id, request.args.get("tag", ""), request.args.get("q", ""))
    fname = "tgbot-records-%s.csv" % bot_id
    return Response(raw, mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="%s"' % fname})


@bp.route("/api/tgbot/admin/<bot_id>/messages/detail", methods=["GET"])
def api_tgbot_admin_message_detail(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify(tba.message_detail(bot_id, request.args))


@bp.route("/api/tgbot/admin/<bot_id>/users/chat", methods=["GET"])
def api_tgbot_admin_user_chat(bot_id):
    """某个用户与 Bot 的私聊对话（只含该用户私聊，?since= 返回增量）。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        return jsonify(tba.user_chat(bot_id, request.args))
    except Exception as e:
        _log.warning("读取用户私聊对话失败（bot=%s）：%s", bot_id, e)
        return _fail("读取用户对话失败，请稍后重试", 500)


@bp.route("/api/tgbot/admin/<bot_id>/users/message", methods=["POST"])
def api_tgbot_admin_user_message(bot_id):
    """以 Bot 身份手动给指定用户发私聊消息。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        return jsonify(tba.send_user_message(bot_id, _body()))
    except Exception as e:
        _log.warning("后台发送用户私聊消息失败（bot=%s）：%s", bot_id, e)
        return _fail("发送消息失败，请稍后重试", 500)


@bp.route("/api/tgbot/admin/<bot_id>/settings/save", methods=["POST"])
def api_tgbot_admin_settings_save(bot_id):
    """后台网页保存 Bot 连接设置（名称 / Token / API 地址 / 代理 / 描述 / 启用）。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    d = _body()
    # 只透传 update_bot 支持的白名单字段，token 留空 / 掩码时由 update_bot 保留原值
    fields = ("name", "description", "api_base", "proxy", "token", "avatar")
    payload = {k: d[k] for k in fields if k in d}
    try:
        bot = tb.update_bot(bot_id, payload)
        if not bot:
            return _fail("Bot 不存在", 404)
        if "enabled" in d:
            bot = tb.set_enabled(bot_id, bool(d.get("enabled"))) or bot
        tb.add_log(bot_id, "log", "后台网页保存 Bot 设置（API：%s，代理：%s，状态：%s）" % (
            str(bot.get("api_base") or "默认"),
            "已设置" if str(bot.get("proxy") or "").strip() else "未设置",
            "启用" if bot.get("enabled") else "停用"), "", "Bot 设置")
        return jsonify({"ok": True, "bot": tb.get_bot(bot_id), "workers": tb.worker_status()})
    except Exception as e:
        _log.warning("后台保存 Bot 设置失败（bot=%s）：%s", bot_id, e)
        return _fail("保存设置失败，请稍后重试", 500)


@bp.route("/api/tgbot/admin/<bot_id>/settings/reconnect", methods=["POST"])
def api_tgbot_admin_settings_reconnect(bot_id):
    """重启 Bot 轮询线程并清空旧的失败标记（保存代理 / Token 后立即重连）。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        workers = tb.restart_worker(bot_id)
        return jsonify({"ok": True, "bot": tb.get_bot(bot_id), "workers": workers})
    except Exception as e:
        _log.warning("重启 Bot 轮询失败（bot=%s）：%s", bot_id, e)
        return _fail("重启轮询失败，请稍后重试", 500)


@bp.route("/api/tgbot/admin/<bot_id>/lotteries/draw", methods=["POST"])
def api_tgbot_admin_lottery_draw(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify(tba.draw_lottery(bot_id, str(_body().get("k") or "")))


@bp.route("/api/tgbot/admin/<bot_id>/lotteries/publish", methods=["POST"])
def api_tgbot_admin_lottery_publish(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify(tba.publish_lottery(bot_id, _body()))


@bp.route("/api/tgbot/admin/<bot_id>/lotteries/settings/save", methods=["POST"])
def api_tgbot_admin_lottery_settings_save(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify(tba.save_lottery_settings(bot_id, _body()))


@bp.route("/api/tgbot/admin/<bot_id>/lotteries/update", methods=["POST"])
def api_tgbot_admin_lottery_update(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify(tba.update_lottery(bot_id, _body()))


@bp.route("/api/tgbot/admin/<bot_id>/lotteries/delete", methods=["POST"])
def api_tgbot_admin_lottery_delete(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    return jsonify(tba.delete_lottery(bot_id, str(_body().get("k") or "")))


@bp.route("/api/tgbot/admin/<bot_id>/groups/chats", methods=["GET"])
def api_tgbot_admin_group_chats(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        refresh = str(request.args.get("refresh") or "").strip().lower() in ("1", "true", "yes")
        return jsonify(tba.group_chats(bot_id, refresh=refresh))
    except Exception as e:
        _log.warning("读取机器人所在群组 / 频道失败（bot=%s）：%s", bot_id, e)
        return _fail("读取群组 / 频道信息失败，请稍后重试", 500)


@bp.route("/api/tgbot/admin/<bot_id>/groups/messages", methods=["GET"])
def api_tgbot_admin_group_messages(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        args = {"chat_id": request.args.get("chat_id") or "",
                "limit": request.args.get("limit") or 10,
                "offset": request.args.get("offset") or 0}
        return jsonify(tba.group_messages(bot_id, args))
    except Exception as e:
        _log.warning("读取群消息记录失败（bot=%s）：%s", bot_id, e)
        return _fail("读取群消息记录失败，请稍后重试", 500)


@bp.route("/api/tgbot/admin/<bot_id>/groups/media", methods=["GET"])
def api_tgbot_admin_group_media(bot_id):
    """群消息图片 / 视频预览代理：按 chat_id + message_id 从该 Bot 记录中取文件并缓存。"""
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        path, ctype, err = tb.group_message_media(
            bot_id, request.args.get("chat_id") or "",
            request.args.get("message_id") or "", request.args.get("kind") or "full")
    except Exception as e:
        _log.warning("读取群消息媒体失败（bot=%s）：%s", bot_id, e)
        return _fail("读取群消息媒体失败，请稍后重试", 500)
    if not path:
        return _fail(err or "媒体文件不存在", 404)
    try:
        resp = send_file(path, mimetype=ctype or "application/octet-stream",
                         conditional=True, max_age=3600)
    except Exception as e:
        _log.warning("读取群消息媒体文件失败（bot=%s）：%s", bot_id, e)
        return _fail("读取媒体文件失败", 500)
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@bp.route("/api/tgbot/admin/<bot_id>/groups/op", methods=["POST"])
def api_tgbot_admin_group_op(bot_id):
    if not tb.get_bot(bot_id):
        return _fail("Bot 不存在", 404)
    try:
        return jsonify(tba.manage_group(bot_id, _body()))
    except Exception as e:
        _log.warning("网页群管理操作失败（bot=%s）：%s", bot_id, e)
        return _fail("群管理操作失败，请稍后重试", 500)
