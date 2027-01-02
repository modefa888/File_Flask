"""TG Bot 动态后台管理网页：根据 Bot 节点图中的功能卡片，自动生成管理模块与数据视图。

设计要点
--------
* 不维护固定菜单：每次请求都从该 Bot 的节点图（graph.nodes）推导有哪些管理能力，
  例如出现「保存用户消息 / 自定义保存信息 / 数据库保存信息」才生成「数据记录」，
  出现「抽奖 / 抽奖设置」才生成「抽奖活动」，出现「菜单设置」才生成「命令菜单」，
  出现「用户管理 / 群成员管理」或已有用户 / 管理员 / 黑名单数据才生成「用户管理」等。
* 页面本身只有一套通用渲染器，模块列表与初始统计由 build_schema() 下发；
  各模块数据按需由 module_payload() 读取该 Bot 独立 sqlite（data/tgbot/<id>.db），
  不涉及外部数据库密码、Bot Token 等敏感信息。
* 所有操作都限定在当前 bot_id 内，SQL 全部参数化；群组配置仅汇总节点中已填写的
  chat_id / admin_ids 等字段，不返回 AI Key、提示词等其它参数。
"""
import csv
import io
import json
import os
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional

from ...log import get_logger
from ..common import bot_db
from . import tgbot as tb

_log = get_logger()

_SAVE_TYPES = ("action.save_message", "action.save_custom", "action.save_db")
_SEND_TYPES = ("action.reply", "action.forward", "action.keyboard", "action.edit_message",
               "action.delete_message", "action.pin_message", "action.photo", "action.video",
               "action.audio", "action.document", "action.answer_callback", "action.location",
               "action.contact")
_LOG_TYPES = ("action.log", "action.query_logs")
_USER_TYPES = ("action.user_manage", "action.member_manage")
_LOTTERY_TYPES = ("action.lottery", "action.lottery_setup")
_LOTTERY_PUBLISH_KEYS = (
    "title", "desc", "join_mode", "keyword", "keyword_match", "min_messages",
    "message_scope", "join_btn", "draw_trigger", "target_count", "draw_time",
    "draw_btn", "admin_only_draw", "allow_rejoin", "session_tag", "mode",
    "count", "range", "shuffle", "save_as", "participants", "prizes",
    "admin_only_setup",
)
_MEDIA_TYPES = ("action.media_nav", "action.video_manage")
_DB_TYPES = ("action.db_query", "action.save_db", "action.create_table")
_GROUP_TYPES = ("action.group_settings", "action.member_manage", "action.channel_manage",
                "action.chat_info", "action.user_manage", "trigger.newmember",
                "trigger.join_request", "trigger.left_member", "trigger.channel_post",
                "trigger.chat_member", "trigger.my_chat_member", "trigger.chat_change",
                "trigger.pinned_message", "trigger.group_migrate", "trigger.video_chat",
                "trigger.forum_topic", "trigger.chat_boost", "trigger.removed_chat_boost")

_GROUP_NAMES = {"trigger": "触发器", "logic": "逻辑控制", "action": "动作节点"}
_KIND_LABELS = {
    "user_message": "保存用户消息",
    "custom": "自定义保存信息",
    "database": "数据库保存信息",
}
_MENU_KEYS = ("chat_id", "chat_ids", "chat_filter", "allowed_chats", "allowed_roles",
              "admin_ids", "user_id", "change")


def _nodes(bot: Dict[str, Any]) -> List[Dict[str, Any]]:
    if not isinstance(bot, dict):
        return []
    out: List[Dict[str, Any]] = []
    canvases = bot.get("canvases")
    if isinstance(canvases, list) and canvases:
        for c in canvases:
            g = c.get("graph") if isinstance(c, dict) else None
            for n in ((g or {}).get("nodes") or []):
                if isinstance(n, dict):
                    out.append(n)
        return out
    graph = bot.get("graph")
    raw = graph.get("nodes") if isinstance(graph, dict) else []
    return [n for n in (raw or []) if isinstance(n, dict)]


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return default


def _truthy(v: Any) -> bool:
    if isinstance(v, bool):
        return v
    return str(v or "").strip().lower() in ("1", "true", "yes", "on", "是", "置顶")


def _paging(args: Any, default_limit: int = 40) -> tuple:
    limit = max(1, min(_int(args.get("limit"), default_limit), 200))
    offset = max(0, _int(args.get("offset"), 0))
    return limit, offset


def _safe_count(bot_id: str, table: str, extra_where: str = "",
                args: tuple = ()) -> int:
    try:
        tb._ensure_bot_data(bot_id)
        conn = tb._bot_conn(bot_id)
        try:
            sql = "SELECT COUNT(*) FROM %s WHERE bot_id=?" % table
            if extra_where:
                sql += " AND " + extra_where
            row = conn.execute(sql, (bot_id,) + tuple(args)).fetchone()
            return int(row[0] if row else 0)
        finally:
            conn.close()
    except Exception as e:
        _log.warning("统计 Bot 后台数据失败（bot=%s table=%s）：%s", bot_id, table, e)
        return 0


def _card_names(nodes: List[Dict[str, Any]], types) -> List[str]:
    tset = set(types)
    out: List[str] = []
    for n in nodes:
        if str(n.get("type") or "") not in tset:
            continue
        spec = tb.NODE_MAP.get(str(n.get("type") or "")) or {}
        nm = str(spec.get("name") or n.get("label") or n.get("type") or "").strip()
        if nm and nm not in out:
            out.append(nm)
    return out


def _has_admin_ids(nodes: List[Dict[str, Any]]) -> bool:
    for n in nodes:
        p = n.get("params") or {}
        if str(p.get("admin_ids") or "").strip():
            return True
    return False


def _lottery_sessions(bot_id: str, open_only: bool = False) -> List[Dict[str, Any]]:
    try:
        return tb._lot_sessions(bot_id, open_only=open_only) or []
    except Exception:
        return []


def _group_chat_counts(bot: Dict[str, Any]) -> Dict[str, int]:
    """统计机器人所在群组与频道数量（供「群组与权限」侧栏角标使用，不请求 Telegram）。"""
    bid = str(bot.get("id") or "")
    groups: set = set()
    channels: set = set()
    if not bid:
        return {"groups": 0, "channels": 0}
    try:
        cache = _chat_cache_all(bid)
    except Exception:
        cache = {}
    try:
        recs = {str(c.get("chat_id") or "").strip(): c
                for c in tb.list_bot_chats(bid, only_member=True, limit=500)}
    except Exception as e:
        _log.warning("读取群组 / 频道记录失败（bot=%s）：%s", bid, e)
        recs = {}
    ids = set(cache.keys())
    try:
        ids |= {str(it.get("chat_id") or "").strip() for it in _discover_chats(bid, bot)}
    except Exception as e:
        _log.warning("汇总群组 / 频道失败（bot=%s）：%s", bid, e)
    for cid in ids:
        if not re.match(r"^-\d{5,}$", cid):
            continue
        info = (cache.get(cid) or {}).get("info") or {}
        ctype = str(info.get("type") or (recs.get(cid) or {}).get("chat_type") or "").strip().lower()
        if ctype == "channel":
            channels.add(cid)
        else:
            groups.add(cid)
    return {"groups": len(groups), "channels": len(channels)}


# ---------------------------------------------------------------------------
# 模块自动发现（根据节点图）
# ---------------------------------------------------------------------------
def build_schema(bot: Dict[str, Any]) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    nodes = _nodes(bot)
    types = {str(n.get("type") or "") for n in nodes}

    msg_count = _safe_count(bid, "tgbot_logs", "direction IN ('in','out')")
    logs_count = _safe_count(bid, "tgbot_logs")
    saved_count = _safe_count(bid, "tgbot_saved")
    try:
        users_total = int(tb.list_bot_users(bid, 1).get("total", 0))
    except Exception:
        users_total = 0
    try:
        admins = tb.list_bot_admins(bid)
        blocks = tb.list_bot_blocks(bid)
    except Exception:
        admins, blocks = [], []
    lot_all = _lottery_sessions(bid, open_only=False)
    lot_open = len([r for r in lot_all if str(r.get("status") or "") == "open"])
    grp_counts = {"groups": 0, "channels": 0}
    try:
        menu_cmds = sum(len(m.get("commands") or [])
                        for m in tb.collect_canvas_menus(bot.get("canvases") or bot.get("graph")))
    except Exception:
        menu_cmds = 0

    modules: List[Dict[str, Any]] = []

    def add_mod(key, label, icon, desc, from_names=None, badge=0):
        bv = badge if isinstance(badge, str) else int(badge or 0)
        modules.append({"key": key, "label": label, "icon": icon, "desc": desc,
                        "from": from_names or [], "badge": bv})

    add_mod("overview", "总览", "bi-speedometer2",
            "Bot 运行概览、功能卡片清单与自动生成的管理模块")
    if (types & set(_SAVE_TYPES)) or saved_count > 0:
        add_mod("records", "数据记录", "bi-database-fill-down",
                "保存类卡片写入的数据记录，支持标签筛选、搜索、删除与导出 CSV",
                _card_names(nodes, _SAVE_TYPES), saved_count)
    if any(t.startswith("trigger.") for t in types) or (types & set(_SEND_TYPES)) or msg_count > 0:
        from_names = _card_names(nodes, [t for t in types if t.startswith("trigger.")] + list(_SEND_TYPES))
        add_mod("messages", "消息记录", "bi-chat-dots",
                "Bot 真实收到的用户消息与发出的回复", from_names, msg_count)
    if (types & set(_USER_TYPES)) or users_total > 0 or admins or blocks or _has_admin_ids(nodes):
        add_mod("users", "用户管理", "bi-people-fill",
                "用户列表、全局管理员与黑名单管理", _card_names(nodes, _USER_TYPES), users_total)
    if (types & set(_LOTTERY_TYPES)) or lot_all:
        add_mod("lotteries", "抽奖活动", "bi-gift",
                "后台发布抽奖、活动进度、报名名单与手动开奖",
                _card_names(nodes, _LOTTERY_TYPES), len(lot_all))
    if "action.setmenu" in types:
        add_mod("menu", "命令菜单", "bi-list-task",
                "按私聊 / 群聊 / 群管理员等权限范围设置命令菜单并一键同步到 Telegram 底部菜单",
                _card_names(nodes, ("action.setmenu",)), menu_cmds)
    if types & set(_MEDIA_TYPES):
        add_mod("media", "媒体库", "bi-collection-play",
                "媒体导航 / 视频管理卡片配置的目录扫描与文件概览",
                _card_names(nodes, _MEDIA_TYPES))
    if (types & set(_GROUP_TYPES)) or _has_admin_ids(nodes):
        grp_counts = _group_chat_counts(bot)
        grp_badge = ("%d群·%d频道" % (grp_counts.get("groups", 0), grp_counts.get("channels", 0))
                     if (grp_counts.get("groups", 0) or grp_counts.get("channels", 0)) else 0)
        add_mod("group", "群组与权限", "bi-shield-lock",
                "汇总节点图中的群组 / 频道 ID 与管理员 ID 配置",
                _card_names(nodes, _GROUP_TYPES), grp_badge)
    add_mod("settings", "Bot 设置", "bi-sliders",
            "Bot 全局设置：全局管理员与黑名单管理")
    if (types & set(_LOG_TYPES)) or bool(bot.get("enabled")) or logs_count > 0:
        add_mod("logs", "运行日志", "bi-journal-text",
                "Bot 运行日志（收发消息 / 推演 / 系统记录 / 错误）",
                _card_names(nodes, _LOG_TYPES), logs_count)
    if types & set(_DB_TYPES):
        add_mod("db", "数据库查询", "bi-database",
                "浏览本 Bot 独立 sqlite 数据表，并执行只读 SQL 查询",
                _card_names(nodes, _DB_TYPES))

    cards: List[Dict[str, Any]] = []
    for n in nodes:
        ntype = str(n.get("type") or "")
        spec = tb.NODE_MAP.get(ntype) or {}
        grp = str(spec.get("group") or "")
        cards.append({
            "id": str(n.get("id") or ""),
            "label": str(n.get("label") or spec.get("name") or ntype),
            "type": ntype,
            "name": str(spec.get("name") or ntype),
            "desc": str(spec.get("desc") or ""),
            "group": grp,
            "group_name": _GROUP_NAMES.get(grp, "其他"),
            "icon": str(spec.get("icon") or "bi-grid"),
            "color": str(spec.get("color") or "#52b6ff"),
        })

    stats = {
        "messages": msg_count,
        "logs": logs_count,
        "saved": saved_count,
        "users": users_total,
        "admins": len(admins),
        "blocks": len(blocks),
        "lotteries": len(lot_all),
        "lotteries_open": lot_open,
        "menu_commands": menu_cmds,
        "groups": grp_counts.get("groups", 0),
        "channels": grp_counts.get("channels", 0),
        "cards": len(cards),
        "modules": len(modules),
    }
    info = {
        "id": bid,
        "name": str(bot.get("name") or "未命名 Bot"),
        "bot_type": str(bot.get("bot_type") or ""),
        "bot_type_name": str(bot.get("bot_type_name") or "自定义流程"),
        "description": str(bot.get("description") or ""),
        "enabled": bool(bot.get("enabled")),
        "has_token": bool(bot.get("has_token")),
        "last_error": str(bot.get("last_error") or ""),
        "msg_count": _int(bot.get("msg_count"), 0),
        "avatar": "/api/tgbot/bots/%s/avatar" % bid,
        "self_user_id": tb.bot_self_id(bot),
    }
    return {"ok": True, "bot": info, "modules": modules, "stats": stats,
            "cards": cards, "generated_at": time.time()}


# ---------------------------------------------------------------------------
# 数据记录（保存类卡片）
# ---------------------------------------------------------------------------
def _record_where(bot_id: str, tag: str, q: str) -> tuple:
    where = ["bot_id=?"]
    args: List[Any] = [bot_id]
    if tag:
        where.append("tag=?")
        args.append(tag)
    kw = str(q or "").strip()
    if kw:
        like = "%" + kw + "%"
        where.append("(content LIKE ? OR tag LIKE ? OR first_name LIKE ? OR username LIKE ? "
                     "OR extra LIKE ? OR target LIKE ? OR chat_id LIKE ?)")
        args.extend([like] * 7)
    return " AND ".join(where), args


def records_payload(bot_id: str, args: Any) -> Dict[str, Any]:
    limit, offset = _paging(args, 30)
    tag = str(args.get("tag") or "").strip()
    q = str(args.get("q") or "").strip()
    tb._ensure_bot_data(bot_id)
    where, wargs = _record_where(bot_id, tag, q)
    conn = tb._bot_conn(bot_id)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM tgbot_saved WHERE " + where,
                                 wargs).fetchone()[0])
        rows = conn.execute(
            "SELECT id, kind, tag, chat_id, first_name, username, content, extra, target, "
            "created_at FROM tgbot_saved WHERE " + where +
            " ORDER BY created_at DESC LIMIT ? OFFSET ?", wargs + [limit, offset]).fetchall()
        tag_rows = conn.execute(
            "SELECT tag, COUNT(*) AS n FROM tgbot_saved WHERE bot_id=? "
            "GROUP BY tag ORDER BY n DESC LIMIT 60", (bot_id,)).fetchall()
    finally:
        conn.close()
    items: List[Dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        d["kind_label"] = _KIND_LABELS.get(str(d.get("kind") or ""), str(d.get("kind") or "记录"))
        extra_obj: Any = None
        try:
            extra_obj = json.loads(str(d.get("extra") or ""))
        except Exception:
            extra_obj = None
        d["dry_run"] = bool(isinstance(extra_obj, dict) and extra_obj.get("dry_run"))
        items.append(d)
    return {"ok": True, "items": items, "total": total,
            "tags": [{"tag": str(r[0] or ""), "count": int(r[1] or 0)} for r in tag_rows],
            "limit": limit, "offset": offset}


def delete_records(bot_id: str, ids: List[str]) -> int:
    tb._ensure_bot_data(bot_id)
    n = 0
    with bot_db.bot_tx(bot_id) as conn:
        for rid in (ids or [])[:200]:
            cur = conn.execute("DELETE FROM tgbot_saved WHERE bot_id=? AND id=?",
                               (bot_id, str(rid)))
            n += max(0, int(cur.rowcount or 0))
    return n


def clear_records(bot_id: str, tag: str = "") -> int:
    tb._ensure_bot_data(bot_id)
    with bot_db.bot_tx(bot_id) as conn:
        if tag:
            cur = conn.execute("DELETE FROM tgbot_saved WHERE bot_id=? AND tag=?",
                               (bot_id, str(tag)))
        else:
            cur = conn.execute("DELETE FROM tgbot_saved WHERE bot_id=?", (bot_id,))
        return max(0, int(cur.rowcount or 0))


def records_csv(bot_id: str, tag: str = "", q: str = "") -> str:
    tb._ensure_bot_data(bot_id)
    where, wargs = _record_where(bot_id, str(tag or "").strip(), str(q or "").strip())
    conn = tb._bot_conn(bot_id)
    try:
        rows = conn.execute(
            "SELECT created_at, kind, tag, chat_id, first_name, username, content, extra, "
            "target FROM tgbot_saved WHERE " + where +
            " ORDER BY created_at DESC LIMIT 5000", wargs).fetchall()
    finally:
        conn.close()
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    w.writerow(["时间", "类型", "标签", "Chat ID", "昵称", "用户名", "内容", "附加字段", "目标"])
    for r in rows:
        ts = float(r[0] or 0)
        tstr = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""
        content = str(r[6] or "")
        if content.startswith(("=", "+", "-", "@")):
            content = "'" + content          # 避免 CSV 公式注入
        w.writerow([tstr, _KIND_LABELS.get(str(r[1] or ""), str(r[1] or "")),
                    r[2] or "", r[3] or "", r[4] or "", r[5] or "", content,
                    r[7] or "", r[8] or ""])
    return buf.getvalue()


# ---------------------------------------------------------------------------
# 消息记录 / 运行日志
# ---------------------------------------------------------------------------
def messages_payload(bot_id: str, args: Any) -> Dict[str, Any]:
    limit, offset = _paging(args, 40)
    direction = str(args.get("direction") or "").strip().lower()
    q = str(args.get("q") or "").strip()
    where = ["bot_id=?", "direction IN ('in','out')"]
    wargs: List[Any] = [bot_id]
    if direction in ("in", "out"):
        where.append("direction=?")
        wargs.append(direction)
    if q:
        like = "%" + q + "%"
        where.append("(text LIKE ? OR chat_id LIKE ? OR detail LIKE ?)")
        wargs.extend([like, like, like])
    tb._ensure_bot_data(bot_id)
    conn = tb._bot_conn(bot_id)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM tgbot_logs WHERE " + " AND ".join(where),
                                 wargs).fetchone()[0])
        rows = conn.execute(
            "SELECT id, direction, chat_id, text, detail, created_at FROM tgbot_logs WHERE " +
            " AND ".join(where) + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
            wargs + [limit, offset]).fetchall()
    finally:
        conn.close()
    return {"ok": True, "items": [dict(r) for r in rows], "total": total,
            "limit": limit, "offset": offset}


def _markup_buttons(raw: Any) -> List[List[Dict[str, Any]]]:
    """把日志里存的 reply_markup JSON 解析为二维按钮数组（inline_keyboard / keyboard）。"""
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            raw = json.loads(s)
        except Exception:
            return []
    if not isinstance(raw, dict):
        return []
    rows = raw.get("inline_keyboard")
    if not isinstance(rows, list):
        rows = raw.get("keyboard")
    if not isinstance(rows, list):
        return []
    out: List[List[Dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, list):
            continue
        clean: List[Dict[str, Any]] = []
        for b in row:
            if not isinstance(b, dict):
                continue
            item: Dict[str, Any] = {}
            for k in ("text", "callback_data", "url", "web_app", "switch_inline_query",
                      "switch_inline_query_current_chat", "login_url"):
                if k in b and b[k] not in (None, ""):
                    item[k] = b[k]
            if item:
                clean.append(item)
        if clean:
            out.append(clean)
    return out


def _message_media_view(row: Dict[str, Any], bot_id: str) -> Dict[str, Any]:
    """给消息记录补充可预览的媒体地址（发出消息取 media_url，收到消息走受控 media 接口）。"""
    mt = str(row.get("media_type") or "").strip()
    raw = str(row.get("media_url") or "").strip()
    if raw:
        row["media_src"] = raw
        row["media_thumb_src"] = raw
        row["has_media"] = True
    elif mt:
        base = "/api/tgbot/messages/media?bot_id=%s&log_id=%s" % (
            urllib.parse.quote(str(bot_id or ""), safe=""),
            urllib.parse.quote(str(row.get("id") or ""), safe=""))
        fid = str(row.get("file_id") or "")
        tfid = str(row.get("thumb_file_id") or "")
        if fid:
            row["media_src"] = base + "&kind=full"
        if tfid or (mt in ("photo", "sticker") and fid):
            row["media_thumb_src"] = base + "&kind=thumb"
        row["has_media"] = bool(row.get("media_src") or row.get("media_thumb_src"))
    else:
        row["has_media"] = False
    # 真实按钮（内联键盘）与按钮回调数据：供后台聊天窗还原按钮并高亮被点击项
    row["buttons"] = _markup_buttons(row.get("buttons"))
    row["callback_data"] = str(row.get("callback_data") or "")
    return row


def message_detail(bot_id: str, args: Any) -> Dict[str, Any]:
    """单条收发消息的完整详情与同会话上下文；传 since 时只返回该时间之后的新消息（供实时模拟刷新）。"""
    mid = str(args.get("id") or "").strip()
    if not mid:
        return {"ok": False, "error": "缺少消息记录标识"}
    cols = ("id, direction, chat_id, text, detail, created_at, media_type, file_id, "
            "thumb_file_id, file_name, media_group_id, media_url, message_id, chat_type, "
            "chat_title, user_id, user_name, username, forward_from, buttons, callback_data")
    tb._ensure_bot_data(bot_id)
    conn = tb._bot_conn(bot_id)
    try:
        row = conn.execute(
            "SELECT " + cols + " FROM tgbot_logs WHERE bot_id=? AND id=? "
            "AND direction IN ('in','out')", (bot_id, mid)).fetchone()
        if not row:
            return {"ok": False, "error": "消息记录不存在或已被清空"}
        target = _message_media_view(dict(row), bot_id)
        chat_id = str(target.get("chat_id") or "")
        since_raw = args.get("since")
        if since_raw is not None and str(since_raw).strip() != "":
            try:
                since_ts = float(since_raw)
            except (TypeError, ValueError):
                since_ts = 0.0
            rows = conn.execute(
                "SELECT " + cols + " FROM tgbot_logs WHERE bot_id=? AND chat_id=? "
                "AND direction IN ('in','out') AND created_at > ? "
                "ORDER BY created_at ASC, id ASC LIMIT 80",
                (bot_id, chat_id, since_ts)).fetchall()
            items = [_message_media_view(dict(r), bot_id) for r in rows]
            last = max([since_ts] + [float(x.get("created_at") or 0) for x in items])
            return {"ok": True, "live": True, "item": target, "items": items,
                    "target_id": mid, "chat_id": chat_id, "latest_ts": last}
        before_n = max(0, min(_int(args.get("before"), 15), 40))
        after_n = max(0, min(_int(args.get("after"), 15), 40))
        t_ts = float(target.get("created_at") or 0)
        prev_rows = conn.execute(
            "SELECT " + cols + " FROM tgbot_logs WHERE bot_id=? AND chat_id=? "
            "AND direction IN ('in','out') "
            "AND (created_at < ? OR (created_at = ? AND id < ?)) "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (bot_id, chat_id, t_ts, t_ts, mid, before_n)).fetchall()
        next_rows = conn.execute(
            "SELECT " + cols + " FROM tgbot_logs WHERE bot_id=? AND chat_id=? "
            "AND direction IN ('in','out') "
            "AND (created_at > ? OR (created_at = ? AND id > ?)) "
            "ORDER BY created_at ASC, id ASC LIMIT ?",
            (bot_id, chat_id, t_ts, t_ts, mid, after_n)).fetchall()
        items = ([_message_media_view(dict(r), bot_id) for r in reversed(prev_rows)] +
                 [target] +
                 [_message_media_view(dict(r), bot_id) for r in next_rows])
        total = int(conn.execute(
            "SELECT COUNT(*) FROM tgbot_logs WHERE bot_id=? AND chat_id=? "
            "AND direction IN ('in','out')", (bot_id, chat_id)).fetchone()[0])
        latest = conn.execute(
            "SELECT MAX(created_at) FROM tgbot_logs WHERE bot_id=? AND chat_id=? "
            "AND direction IN ('in','out')", (bot_id, chat_id)).fetchone()[0]
        latest_ts = float(latest or t_ts)
        return {"ok": True, "item": target, "items": items, "target_id": mid,
                "chat_id": chat_id, "chat_total": total, "latest_ts": latest_ts,
                "before": before_n, "after": after_n}
    finally:
        conn.close()


def logs_payload(bot_id: str, args: Any) -> Dict[str, Any]:
    limit, offset = _paging(args, 80)
    kind = str(args.get("kind") or "").strip().lower()
    q = str(args.get("q") or "").strip()
    where = ["bot_id=?"]
    wargs: List[Any] = [bot_id]
    if kind == "real":
        # 真实运行日志：真实收到的 Telegram 更新（in）与真实节点发送输出（out），
        # 不含推演（test）与轮询报错 / 系统日志等噪声
        where.append("direction IN ('in','out')")
    elif kind:
        where.append("direction=?")
        wargs.append(kind)
    if q:
        like = "%" + q + "%"
        where.append("(text LIKE ? OR detail LIKE ? OR chat_id LIKE ?)")
        wargs.extend([like, like, like])
    tb._ensure_bot_data(bot_id)
    conn = tb._bot_conn(bot_id)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM tgbot_logs WHERE " + " AND ".join(where),
                                 wargs).fetchone()[0])
        rows = conn.execute(
            "SELECT id, direction, chat_id, text, detail, created_at FROM tgbot_logs WHERE " +
            " AND ".join(where) + " ORDER BY created_at DESC LIMIT ? OFFSET ?",
            wargs + [limit, offset]).fetchall()
        krows = conn.execute(
            "SELECT direction, COUNT(*) AS n FROM tgbot_logs WHERE bot_id=? "
            "GROUP BY direction ORDER BY n DESC", (bot_id,)).fetchall()
    finally:
        conn.close()
    kinds = [{"kind": str(r[0] or ""), "count": int(r[1] or 0)} for r in krows]
    real_cnt = sum(int(k["count"]) for k in kinds if k["kind"] in ("in", "out"))
    kinds.insert(0, {"kind": "real", "count": real_cnt})
    return {"ok": True, "items": [dict(r) for r in rows], "total": total,
            "kinds": kinds,
            "limit": limit, "offset": offset}


# ---------------------------------------------------------------------------
# 用户管理
# ---------------------------------------------------------------------------
def users_payload(bot_id: str, args: Any) -> Dict[str, Any]:
    d = tb.list_bot_users(bot_id, 500)
    return {"ok": True, "users": d.get("users") or [], "total": d.get("total") or 0,
            "admins": tb.list_bot_admins(bot_id), "blocks": tb.list_bot_blocks(bot_id)}


# ---------- 用户管理：单个用户的私聊对话（点击用户弹出的实时聊天框） ----------
_UC_COLS = ("id, direction, chat_id, text, detail, created_at, media_type, file_id, "
            "thumb_file_id, file_name, media_group_id, media_url, message_id, chat_type, "
            "chat_title, user_id, user_name, username, forward_from, buttons, callback_data")
# 私聊对话条件：Telegram 私聊的 chat_id 就是对方的用户 ID，群 / 频道 chat_id 为负数，
# 所以按 chat_id = user_id 过滤即可，天然排除其它用户与该用户在群里的发言。
_UC_WHERE = "bot_id=? AND chat_id=? AND direction IN ('in','out')"


def user_chat(bot_id: str, args: Any) -> Dict[str, Any]:
    """读取某个用户与 Bot 的私聊对话；传 since 时只返回该时间之后的新消息（供实时刷新）。"""
    uid = str(args.get("user_id") or "").strip()
    if not uid:
        return {"ok": False, "error": "缺少用户 ID"}
    tb._ensure_bot_data(bot_id)
    conn = tb._bot_conn(bot_id)
    try:
        urow = conn.execute(
            "SELECT user_id, first_name, username, chat_id, chat_type, msg_count, "
            "last_action, last_text, first_seen, last_seen FROM tgbot_users "
            "WHERE bot_id=? AND user_id=?", (bot_id, uid)).fetchone()
        user = (dict(urow) if urow else
                {"user_id": uid, "first_name": "", "username": "", "msg_count": 0})
        since_raw = args.get("since")
        if since_raw is not None and str(since_raw).strip() != "":
            try:
                since_ts = float(since_raw)
            except (TypeError, ValueError):
                since_ts = 0.0
            rows = conn.execute(
                "SELECT " + _UC_COLS + " FROM tgbot_logs WHERE " + _UC_WHERE +
                " AND created_at > ? ORDER BY created_at ASC, id ASC LIMIT 80",
                (bot_id, uid, since_ts)).fetchall()
            items = [_message_media_view(dict(r), bot_id) for r in rows]
            last = max([since_ts] + [float(x.get("created_at") or 0) for x in items])
            return {"ok": True, "live": True, "user": user, "items": items, "latest_ts": last}
        limit = max(1, min(_int(args.get("limit"), 100), 200))
        rows = conn.execute(
            "SELECT " + _UC_COLS + " FROM tgbot_logs WHERE " + _UC_WHERE +
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            (bot_id, uid, limit)).fetchall()
        items = [_message_media_view(dict(r), bot_id) for r in reversed(rows)]
        total = int(conn.execute(
            "SELECT COUNT(*) FROM tgbot_logs WHERE " + _UC_WHERE,
            (bot_id, uid)).fetchone()[0] or 0)
        latest = conn.execute(
            "SELECT MAX(created_at) FROM tgbot_logs WHERE " + _UC_WHERE,
            (bot_id, uid)).fetchone()[0]
        return {"ok": True, "user": user, "items": items, "total": total,
                "latest_ts": float(latest or 0)}
    finally:
        conn.close()


def send_user_message(bot_id: str, data: Any) -> Dict[str, Any]:
    """以 Bot 身份给指定用户私聊发送一条文本消息（后台手动发送）。

    经 Telegram sendMessage 真实下发；成功后写入 tgbot_logs（direction=out，
    detail=后台手动发送），私聊窗口与「消息记录」里都能立即看到。
    """
    data = data if isinstance(data, dict) else {}
    uid = str(data.get("user_id") or "").strip()
    text = str(data.get("text") or "").strip()
    if not uid:
        return {"ok": False, "error": "缺少用户 ID"}
    if not re.fullmatch(r"\d+", uid):
        return {"ok": False, "error": "用户 ID 必须是 Telegram 数字 ID"}
    if not text:
        return {"ok": False, "error": "请输入要发送的消息内容"}
    if len(text) > 3900:
        return {"ok": False, "error": "消息过长（最多 3900 字）"}
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    self_id = tb.bot_self_id(bot)
    if self_id and uid == self_id:
        return {"ok": False, "error": "这是机器人自己，不能给自己发送私聊消息"}
    token = str(bot.get("token") or "")
    if not token:
        return {"ok": False, "error": "该 Bot 未配置 Token，无法发送消息"}
    api_base = str(bot.get("api_base") or "https://api.telegram.org")
    proxy = str(bot.get("proxy") or "")
    try:
        res = tb.call_api(token, "sendMessage", {"chat_id": uid, "text": text},
                          api_base, proxy, timeout=15)
    except Exception as e:
        return {"ok": False, "error": "发送失败：%s" % e}
    if not res.get("ok"):
        err = str(res.get("error") or "发送失败")
        # 常见原因提示：用户没私聊过 Bot / 拉黑了 Bot / chat 不存在
        low = err.lower()
        if any(k in low for k in ("blocked", "can't initiate", "chat not found",
                                  "user not found", "禁止", "找不到")):
            err += "（仅能私聊已与 Bot 开始对话的用户）"
        return {"ok": False, "error": err}
    result = res.get("result") if isinstance(res.get("result"), dict) else {}
    mid = _int(result.get("message_id"), 0)

    first_name = username = ""
    try:
        conn = tb._bot_conn(bot_id)
        try:
            urow = conn.execute(
                "SELECT first_name, username FROM tgbot_users WHERE bot_id=? AND user_id=?",
                (bot_id, uid)).fetchone()
        finally:
            conn.close()
        if urow:
            first_name, username = str(urow["first_name"] or ""), str(urow["username"] or "")
    except Exception:
        pass

    log_id = tb.add_log(bot_id, "out", text, uid, "后台手动发送",
                        message_id=str(mid or ""), chat_type="private",
                        user_id=uid, user_name=first_name, username=username)
    item = None
    if log_id:
        try:
            conn = tb._bot_conn(bot_id)
            try:
                row = conn.execute(
                    "SELECT " + _UC_COLS + " FROM tgbot_logs WHERE bot_id=? AND id=?",
                    (bot_id, log_id)).fetchone()
            finally:
                conn.close()
            if row:
                item = _message_media_view(dict(row), bot_id)
        except Exception:
            item = None
    return {"ok": True, "message": "已发送给用户", "message_id": mid, "item": item}


def settings_payload(bot: Dict[str, Any]) -> Dict[str, Any]:
    """Bot 级全局设置模块：连接 / 代理配置、全局管理员与黑名单。"""
    bid = str(bot.get("id") or "")
    return {"ok": True,
            "bot": {"id": bid, "name": str(bot.get("name") or ""),
                    "bot_type": str(bot.get("bot_type") or ""),
                    "bot_type_name": str(bot.get("bot_type_name") or ""),
                    "description": str(bot.get("description") or ""),
                    "token": str(bot.get("token") or ""),
                    "has_token": bool(bot.get("has_token")),
                    "api_base": str(bot.get("api_base") or "https://api.telegram.org"),
                    "proxy": str(bot.get("proxy") or ""),
                    "enabled": bool(bot.get("enabled")),
                    "status": str(bot.get("status") or ""),
                    "last_error": str(bot.get("last_error") or ""),
                    "fail_count": _int(bot.get("fail_count"), 0),
                    "worker_running": bid in (tb.worker_status().get("ids") or []),
                    "self_user_id": tb.bot_self_id(bot)},
            "admins": tb.list_bot_admins(bid),
            "blocks": tb.list_bot_blocks(bid)}


# ---------------------------------------------------------------------------
# 抽奖活动
# ---------------------------------------------------------------------------
def _lottery_node_params(node: Dict[str, Any]) -> Dict[str, str]:
    """汇总卡片的默认字段值与该节点已保存的参数（仅抽奖相关字段）。"""
    ntype = str(node.get("type") or "")
    spec = tb.NODE_MAP.get(ntype) or {}
    out: Dict[str, str] = {}
    for f in (spec.get("fields") or []):
        key = str(f.get("key") or "")
        if key == "prizes":
            continue
        if key in _LOTTERY_PUBLISH_KEYS and f.get("value") is not None:
            out[key] = str(f.get("value"))
    p = node.get("params") or {}
    for key in _LOTTERY_PUBLISH_KEYS:
        if key in p and p.get(key) is not None:
            v = p.get(key)
            if key in ("prizes", "participants") and not isinstance(v, str):
                out[key] = json.dumps(v, ensure_ascii=False)
            else:
                out[key] = str(v)
    return out


def _lottery_publish_nodes(bot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """后台可用来发布抽奖的卡片：抽奖（发起抽奖）与抽奖设置。"""
    out: List[Dict[str, Any]] = []
    for n in _nodes(bot):
        ntype = str(n.get("type") or "")
        if ntype not in _LOTTERY_TYPES:
            continue
        spec = tb.NODE_MAP.get(ntype) or {}
        params = _lottery_node_params(n)
        flow = str((n.get("params") or {}).get("flow") or "")
        if ntype == "action.lottery_setup":
            flow = "发起抽奖"
        elif flow not in ("即时开奖", "发起抽奖"):
            flow = "即时开奖"
        out.append({
            "node_id": str(n.get("id") or ""),
            "label": str(n.get("label") or spec.get("name") or ntype),
            "card": str(spec.get("name") or ntype),
            "type": ntype,
            "flow": flow,
            "params": params,
        })
    return out


def lotteries_payload(bot_id: str, args: Any) -> Dict[str, Any]:
    rows = _lottery_sessions(bot_id, open_only=False)
    bot = tb.get_bot(bot_id) or {}
    items: List[Dict[str, Any]] = []
    for r in rows:
        params = tb._json_loads(r.get("params"), {}) or {}
        state = tb._json_loads(r.get("state"), {}) or {}
        participants = []
        for x in (state.get("participants") or []):
            if not isinstance(x, dict):
                continue
            try:
                weight = float(x.get("w") or 1)
            except (TypeError, ValueError):
                weight = 1.0
            participants.append({
                "name": str(x.get("name") or ""),
                "user_id": str(x.get("id") or ""),
                "times": _int(x.get("n"), 1),
                "weight": weight,
            })
        p_view = dict(params)
        p_view["session_tag"] = str(r.get("tag") or params.get("tag") or "")
        p_view["draw_at"] = float(r.get("draw_at") or 0)
        p_view["participants_text"] = str(params.get("participants") or "")
        items.append({
            "k": str(r.get("k") or ""),
            "title": str(r.get("title") or params.get("title") or "抽奖活动"),
            "chat_id": str(r.get("chat_id") or ""),
            "node_id": str(r.get("node_id") or ""),
            "tag": str(r.get("tag") or ""),
            "status": str(r.get("status") or "open"),
            "draw_at": float(r.get("draw_at") or 0),
            "target_count": _int(r.get("target_count"), 0),
            "created_at": float(r.get("created_at") or 0),
            "drawn_at": float(r.get("drawn_at") or 0),
            "join_mode": str(params.get("join_mode") or ""),
            "draw_trigger": str(params.get("draw_trigger") or ""),
            "count": params.get("count") or 1,
            "mode": str(params.get("mode") or ""),
            "prizes": tb._lottery_prizes(params.get("prizes")),
            "participants": participants,
            "participant_count": len(participants),
            "winners": [str(w) for w in (state.get("winners") or [])],
            "params": p_view,
        })
    return {"ok": True, "items": items,
            "open_count": sum(1 for x in items if x["status"] == "open"),
            "total": len(items),
            "nodes": _lottery_publish_nodes(bot),
            "has_token": bool(bot.get("has_token")),
            "options": {
                "join_mode": list(tb.LOTTERY_JOIN_MODES),
                "draw_trigger": list(tb.LOTTERY_DRAW_TRIGGERS),
                "mode": [m for m in tb.LOTTERY_MODES if m != "随机数字"],
                "keyword_match": ["包含", "精确", "开头", "正则"],
            }}


def draw_lottery(bot_id: str, k: str) -> Dict[str, Any]:
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    row = tb._lot_session_get(bot_id, str(k or ""))
    if not row:
        return {"ok": False, "error": "抽奖活动不存在或已过期"}
    if str(row.get("status") or "") != "open":
        return {"ok": False, "error": "该活动已开奖或已结束，不能重复开奖"}
    state = tb._json_loads(row.get("state"), {}) or {}
    if not (state.get("participants") or []):
        return {"ok": False, "error": "当前 0 人报名，暂不能开奖"}
    token = str(bot.get("token") or "")
    try:
        res = tb._lottery_finish(
            bot_id, row, "后台网页手动开奖", dry_run=False, token=token,
            api_base=str(bot.get("api_base") or "https://api.telegram.org"),
            proxy=str(bot.get("proxy") or ""), state_override=state,
            send_msg=bool(token))
    except Exception as e:
        _log.warning("Bot 后台手动开奖失败（bot=%s）：%s", bot_id, e)
        return {"ok": False, "error": "开奖失败，请稍后重试"}
    if not res.get("ok"):
        return {"ok": False, "error": res.get("error") or "开奖失败"}
    winners = res.get("winners") or []
    try:
        tb.add_log(bot_id, "log",
                   "后台网页手动开奖：%s → %s" % (row.get("title") or "抽奖活动",
                                                 "、".join(winners) or "已完成"),
                   str(row.get("chat_id") or ""), "抽奖")
    except Exception:
        pass
    return {"ok": True, "winners": winners}


def publish_lottery(bot_id: str, data: Any) -> Dict[str, Any]:
    """后台网页发布一场抽奖：按选中卡片的配置创建会话，并立即向目标群发送公告。"""
    data = data if isinstance(data, dict) else {}
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}

    nid = str(data.get("node_id") or "").strip()
    node = None
    for n in _nodes(bot):
        if str(n.get("id") or "") == nid and str(n.get("type") or "") in _LOTTERY_TYPES:
            node = n
            break
    if not node:
        return {"ok": False, "error": "请选择当前 Bot 画布中的「抽奖」或「抽奖设置」卡片"}

    chat_id = str(data.get("chat_id") or "").strip()
    if not chat_id:
        return {"ok": False, "error": "请填写目标群 / 频道的 Chat ID"}
    if not re.match(r"^-?\d+$", chat_id) and not re.match(r"^@[A-Za-z0-9_]{3,}$", chat_id):
        return {"ok": False, "error": "Chat ID 格式有误，请填写数字群 ID（如 -1001234567890）或 @频道用户名"}

    token = str(bot.get("token") or "")
    if not token:
        return {"ok": False,
                "error": "该 Bot 未配置 Token，无法向 Telegram 发送抽奖公告；请先在 IDE 中填写 Bot Token 并保存"}

    raw = _lottery_node_params(node)
    for key in _LOTTERY_PUBLISH_KEYS:
        if key in data and data.get(key) is not None:
            v = data.get(key)
            raw[key] = v if key == "prizes" else (v if isinstance(v, str) else str(v))
    raw["flow"] = "发起抽奖"
    try:
        cfg = tb._lot_campaign_params(raw, {"chat_id": chat_id, "user_id": "", "vars": {}})
    except Exception as e:
        _log.warning("后台发布抽奖参数解析失败（bot=%s）：%s", bot_id, e)
        return {"ok": False, "error": "抽奖参数解析失败，请检查填写内容"}

    k = tb._lottery_session_key(nid, chat_id, cfg["tag"])
    old = tb._lot_session_get(bot_id, k)
    if old and str(old.get("status") or "") == "open":
        return {"ok": False,
                "error": "该卡片在目标群已有进行中的抽奖（活动标识：%s），请先开奖或更换活动标识" % (cfg["tag"] or "0")}

    state: Dict[str, Any] = {"participants": [], "msg_counts": {}}
    if cfg["join_mode"] == "按名单参与":
        for nm, wt in tb._lottery_entries(cfg["participants"], cfg["mode"] == "权重抽取"):
            state["participants"].append({"id": "", "name": nm, "w": wt, "n": 1})
    created = time.time()
    save_kw = dict(chat_id=chat_id, node_id=nid, tag=cfg["tag"], title=cfg["title"],
                   status="open", draw_at=cfg["draw_at"], target_count=cfg["target_count"],
                   params=cfg, state=state, created_at=created)
    tb._lot_session_save(bot_id, k, **save_kw)

    txt = tb._lottery_desc_text(cfg, state, "open")
    kb = tb._lottery_markup(cfg, nid)
    api_base = str(bot.get("api_base") or "https://api.telegram.org")
    proxy = str(bot.get("proxy") or "")
    try:
        sent = tb.call_api(token, "sendMessage",
                           {"chat_id": chat_id, "text": txt, "reply_markup": kb},
                           api_base, proxy)
    except Exception as e:
        sent = {"ok": False, "error": str(e)}
    if not sent.get("ok"):
        # 公告没发出去则撤销本次会话，避免后台出现群成员看不到的活动
        try:
            with tb._bot_tx(bot_id) as c:
                tb._lottery_ensure_table(c)
                c.execute("DELETE FROM tgbot_lottery_sessions WHERE k=?", (k,))
        except Exception:
            pass
        return {"ok": False,
                "error": "抽奖公告发送失败：" + str(sent.get("error") or "Telegram 接口返回异常")}

    result = sent.get("result") if isinstance(sent.get("result"), dict) else {}
    mid = _int(result.get("message_id"), 0)
    if mid:
        state["announce_msg_id"] = mid
        state["announce_chat_id"] = chat_id
        save_kw["state"] = state
        tb._lot_session_save(bot_id, k, **save_kw)

    admin_sent = 0
    if cfg.get("admin_only_draw"):
        admin_kb = tb._lottery_markup(cfg, nid, admin=True, origin_chat=chat_id)
        admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
        for aid in tb.ctx_admins(bot):
            try:
                r2 = tb.call_api(token, "sendMessage",
                                 {"chat_id": aid, "text": admin_txt, "reply_markup": admin_kb},
                                 api_base, proxy)
                if r2.get("ok"):
                    admin_sent += 1
            except Exception as e:
                _log.warning("后台发布抽奖管理卡发送异常(%s)：%s", aid, e)

    try:
        tb.add_log(bot_id, "log",
                   "后台网页发布抽奖：%s（群 %s%s）" % (
                       cfg["title"], chat_id,
                       "，管理卡已私发 %d 位管理员" % admin_sent if admin_sent else ""),
                   chat_id, "抽奖")
    except Exception:
        pass

    msg = "抽奖已发布，公告已发送到群 %s" % chat_id
    if admin_sent:
        msg += "，管理卡已私发 %d 位管理员" % admin_sent
    return {"ok": True, "k": k, "title": cfg["title"], "chat_id": chat_id,
            "tag": cfg["tag"], "message_id": mid, "admin_sent": admin_sent,
            "draw_at": cfg["draw_at"], "message": msg}


def _lottery_form_payload(data: Dict[str, Any], base: Dict[str, Any]) -> Dict[str, Any]:
    """把后台表单提交的抽奖字段合并进已有参数（仅限抽奖相关字段）。"""
    raw = dict(base or {})
    for key in _LOTTERY_PUBLISH_KEYS:
        if key in data and data.get(key) is not None:
            v = data.get(key)
            if key == "prizes" and isinstance(v, list):
                lines = []
                for it in v:
                    if not isinstance(it, dict):
                        continue
                    nm = str(it.get("name") or it.get("title") or "").strip()[:60]
                    val = str(it.get("value") or "").strip()[:60]
                    try:
                        qty = max(1, min(int(float(it.get("qty") or it.get("count") or 1)), 100000))
                    except (TypeError, ValueError):
                        qty = 1
                    if nm:
                        lines.append("%s,%s,%d" % (nm, val, qty))
                raw["prizes"] = "\n".join(lines[:20])
            else:
                raw[key] = v if isinstance(v, str) else str(v)
    return raw


def save_lottery_settings(bot_id: str, data: Any) -> Dict[str, Any]:
    """把后台抽奖表单保存为所选「抽奖 / 抽奖设置」卡片的默认参数（写回 Bot 画布）。"""
    data = data if isinstance(data, dict) else {}
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    nid = str(data.get("node_id") or "").strip()
    canvases = tb._bot_canvases(bot)
    node = None
    for c in canvases:
        for n in (c.get("graph") or {}).get("nodes") or []:
            if isinstance(n, dict) and str(n.get("id") or "") == nid and \
                    str(n.get("type") or "") in _LOTTERY_TYPES:
                node = n
                break
        if node is not None:
            break
    if node is None:
        return {"ok": False, "error": "请选择当前 Bot 画布中的「抽奖」或「抽奖设置」卡片"}
    raw = _lottery_form_payload(data, {})
    saved: List[str] = []
    p = node.setdefault("params", {})
    for key in _LOTTERY_PUBLISH_KEYS:
        if key in raw:
            p[key] = raw[key][:4000] if key == "prizes" else str(raw[key])[:2000]
            saved.append(key)
    if not saved:
        return {"ok": False, "error": "没有可保存的抽奖设置"}
    updated = tb.update_bot(bot_id, {"canvases": canvases})
    if not updated:
        return {"ok": False, "error": "保存卡片设置失败"}
    try:
        tb.add_log(bot_id, "log", "后台保存抽奖卡片设置：%s（%s）" % (
            node.get("label") or nid, "、".join(saved[:8])), "", "抽奖")
    except Exception:
        pass
    return {"ok": True, "node_id": nid, "saved": saved,
            "message": "已保存为卡片默认设置（%d 项）" % len(saved)}


def update_lottery(bot_id: str, data: Any) -> Dict[str, Any]:
    """后台修改进行中抽奖活动的设置；已发送公告时尝试同步更新群内公告文本与按钮。"""
    data = data if isinstance(data, dict) else {}
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    k = str(data.get("k") or "").strip()
    row = tb._lot_session_get(bot_id, k)
    if not row:
        return {"ok": False, "error": "抽奖活动不存在或已过期"}
    if str(row.get("status") or "") != "open":
        return {"ok": False, "error": "该活动已开奖或已结束，不能修改设置"}
    old_params = tb._json_loads(row.get("params"), {}) or {}
    old_state = tb._json_loads(row.get("state"), {}) or {}
    tag_key = str(row.get("tag") or old_params.get("tag") or "0")
    raw = _lottery_form_payload(data, old_params)
    raw["session_tag"] = tag_key
    raw["flow"] = "发起抽奖"
    chat_id = str(row.get("chat_id") or "")
    nid = str(row.get("node_id") or "")
    try:
        cfg = tb._lot_campaign_params(raw, {"chat_id": chat_id, "user_id": "", "vars": {}})
    except Exception as e:
        _log.warning("后台修改抽奖参数解析失败（bot=%s）：%s", bot_id, e)
        return {"ok": False, "error": "抽奖参数解析失败，请检查填写内容"}
    cfg["tag"] = tag_key
    state = dict(old_state)
    try:
        state["participants"] = list(old_state.get("participants") or [])
        state["msg_counts"] = dict(old_state.get("msg_counts") or {})
    except Exception:
        pass
    old_join = str(old_params.get("join_mode") or "")
    if cfg["join_mode"] == "按名单参与":
        list_changed = (
            old_join != "按名单参与"
            or str(old_params.get("participants") or "") != str(cfg.get("participants") or "")
            or str(old_params.get("mode") or "") != str(cfg.get("mode") or "")
        )
        if list_changed:
            old_by_name: Dict[str, Dict[str, Any]] = {}
            for x in (old_state.get("participants") or []):
                if isinstance(x, dict) and x.get("name"):
                    old_by_name.setdefault(str(x.get("name")), x)
            rebuilt = []
            for nm, wt in tb._lottery_entries(cfg["participants"], cfg["mode"] == "权重抽取"):
                prev = old_by_name.get(nm) or {}
                rebuilt.append({
                    "id": str(prev.get("id") or ""),
                    "name": nm,
                    "w": wt,
                    "n": max(1, _int(prev.get("n"), 1)),
                })
            state["participants"] = rebuilt
    elif old_join == "按名单参与":
        # 从按名单参与切换为其他报名方式时，移除名单里没有用户 ID 的预设条目
        state["participants"] = [
            x for x in (old_state.get("participants") or [])
            if isinstance(x, dict) and str(x.get("id") or "")
        ]
    tb._lot_session_save(
        bot_id, k, chat_id=chat_id, node_id=nid, tag=tag_key, title=cfg["title"],
        status="open", draw_at=cfg["draw_at"], target_count=cfg["target_count"],
        params=cfg, state=state, created_at=float(row.get("created_at") or time.time()),
        drawn_at=0)
    announce_updated = False
    token = str(bot.get("token") or "")
    if token and state.get("announce_msg_id"):
        try:
            r = tb.call_api(
                token, "editMessageText",
                {"chat_id": state.get("announce_chat_id") or chat_id,
                 "message_id": _int(state.get("announce_msg_id"), 0),
                 "text": tb._lottery_desc_text(cfg, state, "open"),
                 "reply_markup": tb._lottery_markup(cfg, nid)},
                str(bot.get("api_base") or "https://api.telegram.org"),
                str(bot.get("proxy") or ""))
            announce_updated = bool(r.get("ok"))
        except Exception as e:
            _log.warning("后台同步抽奖公告失败（bot=%s）：%s", bot_id, e)
    try:
        tb.add_log(bot_id, "log", "后台修改抽奖设置：%s（群 %s）" % (cfg["title"], chat_id),
                   chat_id, "抽奖")
    except Exception:
        pass
    msg = "抽奖设置已保存"
    if state.get("announce_msg_id"):
        msg += "，群公告已同步更新" if announce_updated else "（群公告同步失败，可在群内手动查看）"
    return {"ok": True, "k": k, "title": cfg["title"], "chat_id": chat_id,
            "announce_updated": announce_updated, "message": msg}


def delete_lottery(bot_id: str, k: str) -> Dict[str, Any]:
    """删除一条抽奖活动记录（含已开奖 / 已结束活动）。"""
    bot = tb.get_bot(bot_id)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    k = str(k or "").strip()
    if not k:
        return {"ok": False, "error": "缺少抽奖活动标识"}
    row = tb._lot_session_get(bot_id, k)
    if not row:
        return {"ok": False, "error": "抽奖活动不存在或已删除"}
    try:
        with tb._bot_tx(bot_id) as c:
            tb._lottery_ensure_table(c)
            c.execute("DELETE FROM tgbot_lottery_sessions WHERE k=?", (k,))
    except Exception as e:
        _log.warning("后台删除抽奖活动失败（bot=%s）：%s", bot_id, e)
        return {"ok": False, "error": "删除抽奖活动失败，请稍后重试"}
    try:
        tb.add_log(bot_id, "log", "后台删除抽奖活动：%s" % (row.get("title") or k),
                   str(row.get("chat_id") or ""), "抽奖")
    except Exception:
        pass
    return {"ok": True, "k": k, "message": "已删除抽奖活动「%s」" % (row.get("title") or "未命名")}


# ---------------------------------------------------------------------------
# 命令菜单 / 媒体库 / 群组与权限 / 数据库
# ---------------------------------------------------------------------------
def menu_payload(bot: Dict[str, Any], args: Any) -> Dict[str, Any]:
    menus: List[Dict[str, Any]] = []
    for n in _nodes(bot):
        if n.get("type") != "action.setmenu":
            continue
        p = n.get("params") or {}
        raw = str(p.get("commands") or "")
        scope_raw = str(p.get("scope") or "").strip()
        menus.append({
            "node_id": str(n.get("id") or ""),
            "label": str(n.get("label") or "菜单设置"),
            "scope": tb.menu_scope_label(scope_raw),
            "scope_key": tb.menu_scope_key(scope_raw),
            "scope_raw": scope_raw,
            "raw": raw,
            "commands": tb._parse_bot_commands(raw),
        })
    summary: Dict[str, Dict[str, Any]] = {}
    for m in menus:
        k = m["scope_key"]
        item = summary.setdefault(k, {"scope": m["scope"], "scope_key": k,
                                      "cards": 0, "commands": 0})
        item["cards"] += 1
        item["commands"] += len(m["commands"])
    return {"ok": True, "menus": menus,
            "scope_options": tb.menu_scope_options(),
            "scope_summary": list(summary.values()),
            "total": sum(len(m["commands"]) for m in menus)}


def media_payload(bot: Dict[str, Any], args: Any) -> Dict[str, Any]:
    dirs: List[Dict[str, Any]] = []
    for n in _nodes(bot):
        ntype = str(n.get("type") or "")
        if ntype not in _MEDIA_TYPES:
            continue
        spec = tb.NODE_MAP.get(ntype) or {}
        p = n.get("params") or {}
        dp = str(p.get("dir_path") or "").strip()
        item: Dict[str, Any] = {
            "node_id": str(n.get("id") or ""),
            "label": str(n.get("label") or spec.get("name") or "媒体目录"),
            "card": str(spec.get("name") or ntype),
            "dir": dp,
            "exists": False,
            "error": "",
            "total": 0,
            "truncated": False,
            "files": [],
        }
        if not dp or "{{" in dp:
            item["error"] = "目录路径为空或在运行时动态生成，无法静态扫描"
            dirs.append(item)
            continue
        if not os.path.isabs(dp):
            item["error"] = "目录路径不是绝对路径，无法扫描"
            dirs.append(item)
            continue
        if not os.path.isdir(dp):
            item["error"] = "目录不存在或不可读"
            dirs.append(item)
            continue
        item["exists"] = True
        files: List[Dict[str, Any]] = []
        total = 0
        try:
            for root, subdirs, names in os.walk(dp):
                subdirs.sort()
                for nm in sorted(names):
                    fp = os.path.join(root, nm)
                    if not os.path.isfile(fp):
                        continue
                    total += 1
                    if len(files) < 200:
                        try:
                            st = os.stat(fp)
                            size, mtime = st.st_size, st.st_mtime
                        except OSError:
                            size, mtime = 0, 0
                        files.append({
                            "name": nm,
                            "rel": os.path.relpath(fp, dp),
                            "size": size,
                            "mtime": mtime,
                        })
                    if total >= 1000:
                        item["truncated"] = True
                        break
                if total >= 1000:
                    break
            if total > 200:
                item["truncated"] = True
        except OSError as e:
            item["error"] = "读取目录失败：" + str(e)
        item["total"] = total
        item["files"] = files
        dirs.append(item)
    return {"ok": True, "dirs": dirs}


def group_payload(bot: Dict[str, Any], args: Any) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    configs: List[Dict[str, Any]] = []
    for n in _nodes(bot):
        ntype = str(n.get("type") or "")
        spec = tb.NODE_MAP.get(ntype) or {}
        p = n.get("params") or {}
        fields: List[Dict[str, str]] = []
        for f in (spec.get("fields") or []):
            k = str(f.get("key") or "")
            if k not in _MENU_KEYS:
                continue
            v = str(p.get(k) or "").strip()
            if not v:
                continue
            fields.append({"key": k, "label": str(f.get("label") or k), "value": v})
        if fields:
            configs.append({
                "node_id": str(n.get("id") or ""),
                "label": str(n.get("label") or spec.get("name") or ntype),
                "card": str(spec.get("name") or ntype),
                "icon": str(spec.get("icon") or "bi-grid"),
                "color": str(spec.get("color") or "#52b6ff"),
                "fields": fields,
            })
    return {"ok": True, "configs": configs,
            "has_token": bool(bot.get("has_token"))}


# ---------------------------------------------------------------------------
# 群管理 / 机器人加入的群组与频道
# ---------------------------------------------------------------------------
_GROUP_TYPE_LABELS = {"group": "群组", "supergroup": "超级群", "channel": "频道"}
_TG_FULL_SEND_PERMS = {
    "can_send_messages": True, "can_send_audios": True, "can_send_documents": True,
    "can_send_photos": True, "can_send_videos": True, "can_send_video_notes": True,
    "can_send_voice_notes": True, "can_send_polls": True,
    "can_send_other_messages": True, "can_add_web_page_previews": True,
}
_ADMIN_STATUS_LABELS = {"creator": "群主", "administrator": "管理员", "member": "成员",
                        "restricted": "受限", "left": "已离开", "kicked": "已移除"}


def _fmt_dur_minutes(m: int) -> str:
    """把分钟数格式化为「1 天 2 小时」这类易读时长；0 表示永久。"""
    m = int(m or 0)
    if m <= 0:
        return ""
    if m < 60:
        return "%d 分钟" % m
    if m < 1440:
        h, mm = divmod(m, 60)
        return ("%d 小时" % h) + (" %d 分钟" % mm if mm else "")
    d, rem = divmod(m, 1440)
    h = rem // 60
    return ("%d 天" % d) + (" %d 小时" % h if h else "")


def _chat_info_base() -> Dict[str, Any]:
    return {
        "title": "", "username": "", "type": "", "type_label": "",
        "bot_status": "", "bot_role": "", "bot_is_admin": False, "error": "",
        "description": "", "pinned_message_id": "", "pinned_text": "",
        "muted_all": None, "invite_link": "", "permissions": [],
        "is_forum": None, "can_manage_topics": None,
    }


def _chat_cache_all(bot_id: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    try:
        tb._ensure_bot_data(bot_id)
        conn = tb._bot_conn(bot_id)
        try:
            rows = conn.execute(
                "SELECT chat_id, info_json, synced_at FROM tgbot_bot_chat_cache WHERE bot_id=?",
                (bot_id,)).fetchall()
        finally:
            conn.close()
        for r in rows:
            cid = str(r[0] or "").strip()
            if not cid:
                continue
            try:
                info = json.loads(r[1] or "{}")
            except Exception:
                info = {}
            out[cid] = {"info": info if isinstance(info, dict) else {},
                        "synced_at": float(r[2] or 0)}
    except Exception as e:
        _log.warning("读取群组 / 频道缓存失败（bot=%s）：%s", bot_id, e)
    return out


def _chat_cache_get(bot_id: str, chat_id: str) -> Dict[str, Any]:
    try:
        tb._ensure_bot_data(bot_id)
        conn = tb._bot_conn(bot_id)
        try:
            row = conn.execute(
                "SELECT info_json FROM tgbot_bot_chat_cache WHERE bot_id=? AND chat_id=?",
                (bot_id, str(chat_id or "").strip())).fetchone()
        finally:
            conn.close()
        if row:
            info = json.loads(row[0] or "{}")
            if isinstance(info, dict):
                return dict(info)
    except Exception as e:
        _log.warning("读取群组 / 频道缓存详情失败（bot=%s, chat=%s）：%s", bot_id, chat_id, e)
    return {}


def _chat_cache_write(bot_id: str, chat_id: str, info: Dict[str, Any],
                      synced_at: Optional[float] = None) -> None:
    if not bot_id or not chat_id:
        return
    ts = float(synced_at if synced_at is not None else time.time())
    try:
        tb._ensure_bot_data(bot_id)
        with tb._bot_tx(bot_id) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO tgbot_bot_chat_cache "
                "(bot_id, chat_id, info_json, synced_at) VALUES (?,?,?,?)",
                (bot_id, str(chat_id).strip(), json.dumps(info or {}, ensure_ascii=False), ts))
    except Exception as e:
        _log.warning("保存群组 / 频道缓存失败（bot=%s, chat=%s）：%s", bot_id, chat_id, e)


def _chat_cache_patch(bot_id: str, chat_id: str, updates: Dict[str, Any]) -> None:
    info = _chat_cache_get(bot_id, chat_id)
    info.update(updates or {})
    _chat_cache_write(bot_id, chat_id, info)


def _chat_cache_resolve(bot_id: str, raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if re.match(r"^-\d+$", s):
        return s
    if s.startswith("@"):
        un = s[1:].lower()
        for cid, ent in _chat_cache_all(bot_id).items():
            info = ent.get("info") or {}
            if str(info.get("username") or "").lower() == un:
                return cid
    return ""


def _tg_chat_ref(raw: Any) -> Any:
    s = str(raw or "").strip()
    if re.match(r"^-?\d+$", s):
        return int(s)
    if re.match(r"^@[A-Za-z0-9_]{3,}$", s):
        return s
    return None


def _discover_chats(bot_id: str, bot: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从节点配置与 Bot 运行数据中收集出现过的群 / 频道 Chat ID（负数）。"""
    found: Dict[str, Dict[str, Any]] = {}

    def add(cid: Any, source: str) -> None:
        s = str(cid or "").strip()
        if not re.match(r"^-\d{5,}$", s):
            return
        ent = found.get(s)
        if ent is None:
            found[s] = {"chat_id": s, "sources": [source] if source else []}
        elif source and source not in ent["sources"]:
            ent["sources"].append(source)

    for n in _nodes(bot):
        p = n.get("params") or {}
        for key in ("chat_id", "chat_ids", "allowed_chats"):
            v = str(p.get(key) or "")
            for m in re.findall(r"-\d{5,}", v):
                add(m, "节点配置")
    try:
        tb._ensure_bot_data(bot_id)
        conn = tb._bot_conn(bot_id)
        try:
            for table, label in (("tgbot_logs", "消息记录"), ("tgbot_users", "用户记录"),
                                 ("tgbot_saved", "保存记录")):
                try:
                    rows = conn.execute(
                        "SELECT DISTINCT chat_id FROM %s WHERE bot_id=? AND chat_id!=''" % table,
                        (bot_id,)).fetchall()
                except Exception:
                    rows = []
                for r in rows:
                    add(r[0], label)
            try:
                for r in conn.execute(
                        "SELECT DISTINCT chat_id FROM tgbot_lottery_sessions WHERE chat_id!=''").fetchall():
                    add(r[0], "抽奖活动")
            except Exception:
                pass
        finally:
            conn.close()
    except Exception as e:
        _log.warning("汇总 Bot 群组 / 频道失败（bot=%s）：%s", bot_id, e)
    try:
        for c in tb.list_bot_chats(bot_id, only_member=True, limit=200):
            add(c.get("chat_id"), "群组记录")
    except Exception as e:
        _log.warning("读取已加入群组记录失败（bot=%s）：%s", bot_id, e)
    return list(found.values())[:80]


def _fetch_chat_live(token: str, api_base: str, proxy: str, me_id: int,
                     chat_id: str) -> Dict[str, Any]:
    """实时向 Telegram 查询单个群 / 频道信息（仅刷新或首次发现时调用）。"""
    info = _chat_info_base()
    info["title"] = chat_id
    chat_ref = _tg_chat_ref(chat_id) or chat_id
    try:
        r = tb.call_api(token, "getChat", {"chat_id": chat_ref}, api_base, proxy, timeout=8)
    except Exception as e:
        r = {"ok": False, "error": str(e)}
    if not r.get("ok"):
        err = str(r.get("error") or "读取群信息失败")
        low = err.lower()
        if "not found" in low or "kicked" in low or "not a member" in low or "left" in low:
            info["bot_status"] = "left"
            info["bot_role"] = "已不在该群 / 频道或无权访问"
        else:
            info["bot_status"] = "error"
            info["bot_role"] = "查询失败"
        info["error"] = err
        return info
    c = r.get("result") or {}
    ctype = str(c.get("type") or "")
    info["title"] = str(c.get("title") or c.get("first_name") or c.get("username") or chat_id)
    info["username"] = str(c.get("username") or "")
    info["type"] = ctype
    info["type_label"] = _GROUP_TYPE_LABELS.get(ctype, ctype or "会话")
    info["is_forum"] = bool(c.get("is_forum")) if ctype == "supergroup" else False
    info["description"] = str(c.get("description") or "")
    info["invite_link"] = str(c.get("invite_link") or "")
    perm = c.get("permissions")
    if isinstance(perm, dict) and "can_send_messages" in perm:
        info["muted_all"] = (perm.get("can_send_messages") is False)
    pm = c.get("pinned_message")
    if isinstance(pm, dict):
        info["pinned_message_id"] = str(pm.get("message_id") or "")
        ptext = str(pm.get("text") or pm.get("caption") or "")
        if not ptext:
            if pm.get("photo"):
                ptext = "[图片]"
            elif pm.get("video"):
                ptext = "[视频]"
            elif pm.get("document"):
                ptext = "[文件]"
            elif pm.get("poll"):
                ptext = "[投票]"
        info["pinned_text"] = ptext
    if not me_id:
        info["bot_status"] = "unknown"
        info["bot_role"] = "未知（无法获取机器人自身 ID）"
        return info
    try:
        m = tb.call_api(token, "getChatMember",
                        {"chat_id": chat_ref, "user_id": me_id}, api_base, proxy, timeout=8)
    except Exception as e:
        m = {"ok": False, "error": str(e)}
    if not m.get("ok"):
        info["error"] = str(m.get("error") or "读取机器人成员身份失败")
        info["bot_status"] = "unknown"
        info["bot_role"] = "无法读取机器人权限"
        return info
    mres = m.get("result") or {}
    st = str(mres.get("status") or "")
    info["bot_status"] = st
    info["bot_is_admin"] = (st == "administrator")
    info["can_manage_topics"] = bool(mres.get("can_manage_topics")) or st == "creator"
    if st == "administrator":
        perms: List[str] = []
        for key, label in (("can_manage_chat", "管理群"), ("can_delete_messages", "删消息"),
                           ("can_restrict_members", "禁言成员"), ("can_promote_members", "管理管理员"),
                           ("can_change_info", "改群资料"), ("can_pin_messages", "置顶消息"),
                           ("can_invite_users", "邀请成员"), ("can_post_messages", "发帖"),
                           ("can_manage_topics", "管理话题"),
                           ("can_manage_video_chats", "管理视频聊天")):
            if mres.get(key):
                perms.append(label)
        info["permissions"] = perms
        info["bot_role"] = "管理员" + (("（" + "、".join(perms) + "）") if perms else "")
    elif st == "member":
        info["bot_role"] = "成员"
    elif st == "restricted":
        info["bot_role"] = "受限成员"
    elif st in ("left", "kicked"):
        info["bot_status"] = "left"
        info["bot_role"] = "已不在该群 / 频道"
    else:
        info["bot_role"] = st or "未知"
    return info


def group_chats(bot_id: str, refresh: bool = False) -> Dict[str, Any]:
    """读取机器人所在群组 / 频道信息（标题、类型、机器人身份与权限）。

    优先读取 Bot 独立库的缓存表 tgbot_bot_chat_cache，不再每次进入页面都请求
    Telegram；仅 refresh=True（手动刷新群列表）或首次发现尚无缓存的新群时才实时
    调用 getChat / getChatMember 并写回缓存。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    items = _discover_chats(bot_id, bot)
    cache = _chat_cache_all(bot_id)
    seen = {it["chat_id"] for it in items}
    for cid in cache:
        if re.match(r"^-\d{5,}$", cid) and cid not in seen:
            items.append({"chat_id": cid, "sources": ["本地缓存"]})
            seen.add(cid)
    token = str(bot.get("token") or "")
    api_base = str(bot.get("api_base") or "https://api.telegram.org")
    proxy = str(bot.get("proxy") or "")
    synced = max([ent.get("synced_at", 0) for ent in cache.values()] or [0])

    if not token:
        for it in items:
            info = _chat_info_base()
            cid = it["chat_id"]
            if cid in cache:
                info.update(cache[cid].get("info") or {})
            info["error"] = "未配置 Bot Token，无法查询群 / 频道信息"
            it.update(info)
        return {"ok": True, "chats": items, "has_token": False, "total": len(items),
                "cached": bool(cache), "synced_at": synced}

    if refresh:
        need = [it["chat_id"] for it in items]
    else:
        need = [it["chat_id"] for it in items if it["chat_id"] not in cache]
    if need:
        me_id = 0
        try:
            me = tb.call_api(token, "getMe", {}, api_base, proxy, timeout=8)
            if me.get("ok"):
                me_id = _int((me.get("result") or {}).get("id"), 0)
        except Exception:
            me_id = 0
        now = time.time()
        for cid in need:
            info = _fetch_chat_live(token, api_base, proxy, me_id, cid)
            _chat_cache_write(bot_id, cid, info, now)
            cache[cid] = {"info": info, "synced_at": now}
        synced = max([ent.get("synced_at", 0) for ent in cache.values()] or [now])
    for it in items:
        info = _chat_info_base()
        cid = it["chat_id"]
        if cid in cache:
            info.update(cache[cid].get("info") or {})
        it.update(info)
    return {"ok": True, "chats": items, "has_token": True, "total": len(items),
            "cached": (not refresh) and (not need), "synced_at": synced}

def group_messages(bot_id: str, args: Any) -> Dict[str, Any]:
    """后台群管理「批量删除消息」页：分页读取机器人加入群后记录的用户消息。"""
    chat_id = str((args or {}).get("chat_id") or "").strip()
    if not chat_id:
        return {"ok": False, "error": "缺少群组 / 频道 Chat ID"}
    limit = (args or {}).get("limit") or 10
    offset = (args or {}).get("offset") or 0
    res = tb.list_group_messages(bot_id, chat_id, limit=limit, offset=offset)
    items = res.get("items") or []
    uids: List[str] = []
    for it in items:
        uid = str(it.get("user_id") or "")
        if uid and uid not in uids:
            uids.append(uid)
    roles = tb.resolve_group_roles(bot_id, chat_id, uids) if uids else {}
    for it in items:
        uid = str(it.get("user_id") or "")
        role = roles.get(uid) or ("bot" if it.get("is_bot") else "member")
        it["role"] = role
        if isinstance(it.get("items"), list):
            for sub in it["items"]:
                if isinstance(sub, dict):
                    sub["role"] = role
    return {"ok": True, "chat_id": chat_id, **res}


def manage_group(bot_id: str, data: Any) -> Dict[str, Any]:
    """后台网页执行 Telegram 群管理操作。"""
    data = data if isinstance(data, dict) else {}
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {"ok": False, "error": "Bot 不存在"}
    chat_ref = _tg_chat_ref(data.get("chat_id"))
    if chat_ref is None:
        return {"ok": False, "error": "请选择或填写有效的群 / 频道 Chat ID（数字 ID 或 @频道用户名）"}
    token = str(bot.get("token") or "")
    if not token:
        return {"ok": False, "error": "该 Bot 未配置 Token，无法执行群管理操作"}
    api_base = str(bot.get("api_base") or "https://api.telegram.org")
    proxy = str(bot.get("proxy") or "")
    act = str(data.get("action") or "").strip()
    chat_disp = str(data.get("chat_id") or chat_ref).strip()

    def _cache_patch(updates: Dict[str, Any]) -> None:
        try:
            ck = _chat_cache_resolve(bot_id, chat_disp)
            if ck:
                _chat_cache_patch(bot_id, ck, updates)
        except Exception:
            pass

    def _run(method: str, payload: Dict[str, Any], timeout: int = 15) -> Dict[str, Any]:
        try:
            return tb.call_api(token, method, payload, api_base, proxy, timeout)
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def _fail(prefix: str, r: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": False, "error": prefix + "：" + str(r.get("error") or "Telegram 接口返回异常")}

    def _done(msg: str, **extra: Any) -> Dict[str, Any]:
        try:
            tb.add_log(bot_id, "log", "后台网页群管理：%s（群 %s）" % (msg, chat_disp),
                       chat_disp, "群管理")
        except Exception:
            pass
        out: Dict[str, Any] = {"ok": True, "message": msg}
        out.update(extra)
        return out

    if act == "rename":
        title = str(data.get("title") or "").strip()[:128]
        if not title:
            return {"ok": False, "error": "请填写新的群名称"}
        r = _run("setChatTitle", {"chat_id": chat_ref, "title": title})
        if not r.get("ok"):
            return _fail("修改群名称失败", r)
        _cache_patch({"title": title})
        return _done("群名称已修改为：" + title, title=title)

    if act == "desc":
        desc = str(data.get("description") or "").strip()[:255]
        r = _run("setChatDescription", {"chat_id": chat_ref, "description": desc})
        if not r.get("ok"):
            return _fail("修改群简介失败", r)
        _cache_patch({"description": desc})
        return _done("群简介已修改为：" + (desc or "（已清空）"), description=desc)

    if act == "invite":
        r = _run("exportChatInviteLink", {"chat_id": chat_ref})
        if not r.get("ok"):
            return _fail("生成邀请链接失败", r)
        link = str(r.get("result") or "")
        _cache_patch({"invite_link": link})
        return _done("邀请链接已生成", link=link)

    if act == "mute_all":
        r = _run("setChatPermissions",
                 {"chat_id": chat_ref, "permissions": {"can_send_messages": False}})
        if not r.get("ok"):
            return _fail("全员禁言失败", r)
        _cache_patch({"muted_all": True})
        return _done("已开启全员禁言")

    if act == "unmute_all":
        r = _run("setChatPermissions",
                 {"chat_id": chat_ref, "permissions": dict(_TG_FULL_SEND_PERMS)})
        if not r.get("ok"):
            return _fail("解除全员禁言失败", r)
        _cache_patch({"muted_all": False})
        return _done("已解除全员禁言")

    if act == "set_perms":
        preset = str(data.get("preset") or "").strip()
        if preset == "all":
            perms = dict(_TG_FULL_SEND_PERMS)
            label = "允许全体成员正常发言"
        elif preset == "text":
            perms = {k: (k == "can_send_messages") for k in _TG_FULL_SEND_PERMS}
            label = "仅允许文字消息（禁止媒体 / 链接 / 投票）"
        elif preset == "muted":
            perms = {"can_send_messages": False}
            label = "全员禁言"
        else:
            return {"ok": False, "error": "未知的默认权限预设：" + (preset or "（空）")}
        r = _run("setChatPermissions", {"chat_id": chat_ref, "permissions": perms})
        if not r.get("ok"):
            return _fail("设置默认权限失败", r)
        _cache_patch({"muted_all": preset == "muted"})
        return _done("已设置默认权限：" + label, preset=preset, muted_all=(preset == "muted"))

    if act == "sync":
        cid_sync = _chat_cache_resolve(bot_id, chat_disp) or str(data.get("chat_id") or chat_ref)
        me_id = 0
        me = _run("getMe", {})
        if me.get("ok"):
            me_id = _int((me.get("result") or {}).get("id"), 0)
        info = _fetch_chat_live(token, api_base, proxy, me_id, cid_sync)
        if info.get("bot_status") in ("error", "left") and info.get("error"):
            return {"ok": False, "error": "同步群设置失败：" + str(info.get("error") or "")}
        try:
            _chat_cache_write(bot_id, cid_sync, info, time.time())
        except Exception:
            pass
        return _done("已同步群设置", chat=info, chat_id=cid_sync)

    if act == "admins":
        r = _run("getChatAdministrators", {"chat_id": chat_ref})
        if not r.get("ok"):
            return _fail("读取管理员列表失败", r)
        arr = r.get("result") if isinstance(r.get("result"), list) else []
        admins: List[Dict[str, Any]] = []
        amap: Dict[str, Dict[str, Any]] = {}
        for ad in arr:
            if not isinstance(ad, dict):
                continue
            u = ad.get("user") or {}
            name = " ".join(x for x in (str(u.get("first_name") or ""), str(u.get("last_name") or "")) if x)
            st_code = str(ad.get("status") or "")
            uid = str(u.get("id") or "")
            admins.append({
                "user_id": uid,
                "name": name or str(u.get("username") or u.get("id") or "管理员"),
                "username": str(u.get("username") or ""),
                "is_bot": bool(u.get("is_bot")),
                "status": st_code,
                "status_label": _ADMIN_STATUS_LABELS.get(st_code, st_code),
                "custom_title": str(ad.get("custom_title") or ""),
            })
            if uid and st_code in ("creator", "administrator"):
                amap[uid] = {
                    "role": "owner" if st_code == "creator" else "admin",
                    "name": name or str(u.get("username") or uid),
                    "username": str(u.get("username") or ""),
                    "is_bot": bool(u.get("is_bot")),
                    "title": str(ad.get("custom_title") or ""),
                }
        if amap:
            try:
                tb.record_group_admins(
                    bot_id,
                    _chat_cache_resolve(bot_id, chat_disp) or str(data.get("chat_id") or chat_ref),
                    amap)
            except Exception:
                pass
        return _done("共读取到 %d 位管理员" % len(admins), admins=admins)

    if act == "members":
        cid_m = _chat_cache_resolve(bot_id, chat_disp) or str(data.get("chat_id") or chat_ref)
        res_m = tb.group_members_query(
            bot_id, cid_m, data.get("q") or "", data.get("role") or "",
            data.get("limit") or 50, data.get("offset") or 0)
        return {"ok": True, "message": "共 %d 位已知成员" % int(res_m.get("total") or 0),
                "items": res_m.get("items") or [], "total": int(res_m.get("total") or 0),
                "limit": int(res_m.get("limit") or 50),
                "offset": int(res_m.get("offset") or 0),
                "role_counts": res_m.get("role_counts") or {},
                "has_token": bool(token),
                "admins_known": bool(res_m.get("admins_known"))}

    if act in ("pin", "unpin"):
        mid_s = str(data.get("message_id") or "").strip()
        if not mid_s.isdigit():
            return {"ok": False, "error": "请填写数字消息 ID（可从消息记录中查看）"}
        mid = int(mid_s)
        if act == "pin":
            r = _run("pinChatMessage", {"chat_id": chat_ref, "message_id": mid,
                                        "disable_notification": bool(data.get("silent"))})
            if not r.get("ok"):
                return _fail("置顶消息失败", r)
            ck = _chat_cache_resolve(bot_id, chat_disp)
            old_c = _chat_cache_get(bot_id, ck) if ck else {}
            keep_txt = (str(old_c.get("pinned_text") or "")
                        if str(old_c.get("pinned_message_id") or "") == mid_s else "")
            _cache_patch({"pinned_message_id": mid_s, "pinned_text": keep_txt})
            return _done("已置顶消息 #" + mid_s)
        r = _run("unpinChatMessage", {"chat_id": chat_ref, "message_id": mid})
        if not r.get("ok"):
            return _fail("取消置顶失败", r)
        _cache_patch({"pinned_message_id": "", "pinned_text": ""})
        return _done("已取消置顶消息 #" + mid_s)

    if act == "send":
        text = str(data.get("text") or "").strip()[:3900]
        if not text:
            return {"ok": False, "error": "请填写要发送的消息内容"}
        pm = str(data.get("parse_mode") or "").strip()
        if pm not in ("", "HTML", "Markdown", "MarkdownV2"):
            pm = ""
        payload: Dict[str, Any] = {"chat_id": chat_ref, "text": text}
        if pm:
            payload["parse_mode"] = pm
        if _truthy(data.get("silent")):
            payload["disable_notification"] = True
        r = _run("sendMessage", payload)
        if not r.get("ok"):
            return _fail("发送消息失败", r)
        res = r.get("result") if isinstance(r.get("result"), dict) else {}
        mid = _int(res.get("message_id"), 0)
        pinned = False
        if _truthy(data.get("pin")) and mid:
            r2 = _run("pinChatMessage", {"chat_id": chat_ref, "message_id": mid,
                                         "disable_notification": _truthy(data.get("silent"))})
            if not r2.get("ok"):
                return _fail("消息已发送但置顶失败", r2)
            pinned = True
            _cache_patch({"pinned_message_id": str(mid), "pinned_text": text[:200]})
        return _done("消息已发送到群 / 频道" + ("并置顶" if pinned else ""),
                     message_id=mid, pinned=pinned)

    if act == "send_media":
        mt_raw = str(data.get("media_type") or "图片").strip()
        mt_key = {"图片": "photo", "photo": "photo", "照片": "photo",
                  "视频": "video", "video": "video",
                  "文件": "document", "document": "document"}.get(mt_raw, "")
        if not mt_key:
            return {"ok": False, "error": "请选择媒体类型：图片 / 视频 / 文件"}
        media = str(data.get("media") or "").strip()[:2000]
        if not media:
            return {"ok": False, "error": "请填写图片 / 视频 / 文件的地址或 file_id"}
        caption = str(data.get("caption") or "").strip()[:1020]
        if caption == "-":
            caption = ""
        pm = str(data.get("parse_mode") or "").strip()
        if pm not in ("", "HTML", "Markdown", "MarkdownV2"):
            pm = ""
        method = {"photo": "sendPhoto", "video": "sendVideo", "document": "sendDocument"}[mt_key]
        payload = {"chat_id": chat_ref, mt_key: media}
        if caption:
            payload["caption"] = caption
            if pm:
                payload["parse_mode"] = pm
        if _truthy(data.get("silent")):
            payload["disable_notification"] = True
        r = _run(method, payload)
        if not r.get("ok"):
            return _fail("发送图文公告失败", r)
        res = r.get("result") if isinstance(r.get("result"), dict) else {}
        mid = _int(res.get("message_id"), 0)
        pinned = False
        if _truthy(data.get("pin")) and mid:
            r2 = _run("pinChatMessage", {"chat_id": chat_ref, "message_id": mid,
                                         "disable_notification": _truthy(data.get("silent"))})
            if not r2.get("ok"):
                return _fail("图文已发送但置顶失败", r2)
            pinned = True
            _cache_patch({"pinned_message_id": str(mid),
                          "pinned_text": caption[:200] or ("[图片]" if mt_key == "photo" else
                                                           ("[视频]" if mt_key == "video" else "[文件]"))})
        return _done("图文公告已发送到群 / 频道" + ("并置顶" if pinned else ""),
                     message_id=mid, pinned=pinned)

    if act == "topic":
        op_raw = str(data.get("op") or data.get("topic_action") or "创建话题").strip()
        op_key = {"创建话题": "create", "创建": "create", "create": "create",
                  "编辑话题": "edit", "编辑": "edit", "edit": "edit",
                  "关闭话题": "close", "关闭": "close", "close": "close",
                  "重开话题": "reopen", "重开": "reopen", "reopen": "reopen",
                  "删除话题": "delete", "删除": "delete", "delete": "delete"}.get(op_raw, "")
        if not op_key:
            return {"ok": False, "error": "未知的话题操作：" + (op_raw or "（空）")}
        name = str(data.get("name") or "").strip()[:128]
        tid_s = str(data.get("topic_id") or "").strip()
        if op_key in ("create", "edit") and not name:
            return {"ok": False, "error": "请填写话题名称"}
        if op_key != "create" and not tid_s.isdigit():
            return {"ok": False, "error": "请填写数字话题 ID（message_thread_id）"}
        method = {"create": "createForumTopic", "edit": "editForumTopic",
                  "close": "closeForumTopic", "reopen": "reopenForumTopic",
                  "delete": "deleteForumTopic"}[op_key]
        # 论坛话题仅支持「开启话题（Topics）的超级群组」；频道 / 普通群组 / 未开启话题的群直接给出说明
        chat_meta = None
        try:
            gr = _run("getChat", {"chat_id": chat_ref}, timeout=8)
            if gr.get("ok") and isinstance(gr.get("result"), dict):
                chat_meta = gr["result"]
        except Exception:
            chat_meta = None
        if isinstance(chat_meta, dict):
            ctype = str(chat_meta.get("type") or "")
            is_forum = bool(chat_meta.get("is_forum"))
            if ctype or is_forum:
                try:
                    ck_meta = _chat_cache_resolve(bot_id, chat_disp)
                    if ck_meta and _chat_cache_get(bot_id, ck_meta):
                        _cache_patch({"type": ctype, "type_label": _GROUP_TYPE_LABELS.get(ctype, ctype),
                                      "is_forum": is_forum if ctype == "supergroup" else False})
                except Exception:
                    pass
            if ctype == "channel":
                return {"ok": False, "error": "频道不支持论坛话题：Telegram 仅支持在开启「话题（Topics）」功能的超级群组中创建 / 管理话题"}
            if ctype == "group":
                return {"ok": False, "error": "普通群组不支持论坛话题：需要先升级为超级群组并开启「话题（Topics）」功能"}
            if ctype == "supergroup" and not is_forum:
                return {"ok": False, "error": "该群未开启「话题（Topics）」功能：请先在 Telegram 群设置 → 编辑 → 话题（Topics）中开启；开启后请点「刷新群列表」再试"}
        payload = {"chat_id": chat_ref}
        if op_key == "create":
            payload["name"] = name
        else:
            payload["message_thread_id"] = int(tid_s)
            if op_key == "edit":
                payload["name"] = name
        r = _run(method, payload)
        if not r.get("ok"):
            err_raw = str(r.get("error") or "")
            low = err_raw.lower()
            if "not a forum" in low or "not_forum" in low or "chat_is_not_forum" in low:
                return {"ok": False, "error": "话题操作失败：该群未开启「话题（Topics）」功能，仅开启话题的超级群组支持论坛话题"}
            if "chat_admin_required" in low or "not enough rights" in low or "admin required" in low:
                return {"ok": False, "error": "话题操作失败：机器人需要是该群管理员，并拥有「管理话题（can_manage_topics）」权限"}
            if "topic_not_modified" in low or "topic not modified" in low:
                return {"ok": False, "error": "话题内容未发生变化"}
            if "topic_closed" in low:
                return {"ok": False, "error": "话题已关闭，请先「重开话题」后再操作"}
            if "topic_deleted" in low:
                return {"ok": False, "error": "话题已删除，无法继续操作"}
            if ("topic" in low and ("not found" in low or "invalid" in low)) or "thread not found" in low:
                return {"ok": False, "error": "话题 ID 不存在或无效：#" + (tid_s or "")}
            return _fail("话题操作失败", r)
        if op_key == "create":
            res = r.get("result") if isinstance(r.get("result"), dict) else {}
            tid_new = str(res.get("message_thread_id") or "")
            return _done("话题已创建：" + name + ("（ID %s）" % tid_new if tid_new else ""),
                         topic_id=tid_new, name=name)
        label = {"edit": "编辑", "close": "关闭", "reopen": "重开", "delete": "删除"}[op_key]
        return _done("话题已%s：#%s" % (label, tid_s), topic_id=tid_s)

    if act == "purge":
        raw = data.get("message_ids")
        if isinstance(raw, (list, tuple)):
            parts = [str(x) for x in raw]
        else:
            parts = re.split(r"[\s,，;；]+", str(raw or ""))
        ids: List[int] = []
        for seg in parts:
            seg = str(seg).strip()
            if not seg:
                continue
            if not seg.isdigit():
                return {"ok": False, "error": "消息 ID 必须是数字，多个用空格 / 逗号分隔"}
            v = int(seg)
            if v not in ids:
                ids.append(v)
        if not ids:
            return {"ok": False, "error": "请填写要删除的消息 ID（多个用空格 / 逗号分隔）"}
        if len(ids) > 100:
            return {"ok": False, "error": "一次最多删除 100 条消息"}
        r = _run("deleteMessages", {"chat_id": chat_ref, "message_ids": ids})
        if not r.get("ok"):
            return _fail("批量删除消息失败", r)
        # 本地群消息记录做软删除（deleted=1），列表中不再显示，但保留原始数据
        soft_cid = _chat_cache_resolve(bot_id, chat_disp) or str(chat_ref)
        soft_n = tb.mark_group_messages_deleted(bot_id, soft_cid, [str(x) for x in ids])
        return _done("已批量删除 %d 条消息" % len(ids), deleted=len(ids), message_ids=ids,
                     soft_deleted=soft_n)

    if act == "member":
        uid_s = str(data.get("user_id") or "").strip()
        if not uid_s.isdigit():
            return {"ok": False, "error": "请填写数字 Telegram 用户 ID"}
        uid = int(uid_s)
        op = str(data.get("op") or "").strip()
        try:
            minutes = max(0, int(float(data.get("minutes") or 10)))
        except (TypeError, ValueError):
            minutes = 10
        until = 0 if minutes <= 0 else int(time.time()) + minutes * 60
        if op == "移出群聊":
            r = _run("banChatMember", {"chat_id": chat_ref, "user_id": uid, "until_date": 0})
            if not r.get("ok"):
                return _fail("移出群聊失败", r)
            _run("unbanChatMember",
                 {"chat_id": chat_ref, "user_id": uid, "only_if_banned": True})
            return _done("已将用户 %s 移出群聊" % uid_s)
        if op == "禁言":
            r = _run("restrictChatMember",
                     {"chat_id": chat_ref, "user_id": uid,
                      "permissions": {"can_send_messages": False}, "until_date": until})
            if not r.get("ok"):
                return _fail("禁言失败", r)
            return _done("已禁言用户 %s" % uid_s +
                         ("（%s）" % _fmt_dur_minutes(minutes) if minutes > 0 else "（永久）"),
                         minutes=minutes, until_date=until)
        if op == "解除禁言":
            r = _run("restrictChatMember",
                     {"chat_id": chat_ref, "user_id": uid,
                      "permissions": dict(_TG_FULL_SEND_PERMS)})
            if not r.get("ok"):
                return _fail("解除禁言失败", r)
            return _done("已解除用户 %s 的禁言" % uid_s)
        if op == "封禁":
            r = _run("banChatMember", {"chat_id": chat_ref, "user_id": uid, "until_date": 0})
            if not r.get("ok"):
                return _fail("封禁失败", r)
            return _done("已封禁用户 %s" % uid_s)
        if op == "解除封禁":
            r = _run("unbanChatMember",
                     {"chat_id": chat_ref, "user_id": uid, "only_if_banned": True})
            if not r.get("ok"):
                return _fail("解除封禁失败", r)
            return _done("已解除用户 %s 的封禁" % uid_s)
        if op in ("设为管理员", "取消管理员"):
            on = (op == "设为管理员")
            r = _run("promoteChatMember", {
                "chat_id": chat_ref, "user_id": uid,
                "can_manage_chat": on, "can_delete_messages": on,
                "can_manage_video_chats": on, "can_restrict_members": on,
                "can_promote_members": False, "can_change_info": on,
                "can_invite_users": on, "can_pin_messages": on, "can_manage_topics": on,
            })
            if not r.get("ok"):
                return _fail(op + "失败", r)
            return _done("已将用户 %s %s" % (uid_s, "设为管理员" if on else "取消管理员身份"))
        return {"ok": False, "error": "未知的成员操作：" + (op or "（空）")}

    return {"ok": False, "error": "未知的群管理操作：" + (act or "（空）")}


def db_payload(bot: Dict[str, Any], args: Any) -> Dict[str, Any]:
    bid = str(bot.get("id") or "")
    tb._ensure_bot_data(bid)
    conn = tb._bot_conn(bid)
    try:
        names = [str(r[0]) for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name").fetchall()]
        tables: List[Dict[str, Any]] = []
        for nm in names:
            try:
                cnt = int(conn.execute('SELECT COUNT(*) FROM "%s"' % nm.replace('"', '""')).fetchone()[0])
            except Exception:
                cnt = None
            tables.append({"name": nm, "rows": cnt})
    finally:
        conn.close()
    return {"ok": True, "conn": "__tgbot__" + bid, "tables": tables}


# ---------------------------------------------------------------------------
# 统一入口
# ---------------------------------------------------------------------------
_MODULE_HANDLERS = {
    "records": lambda bot, args: records_payload(str(bot.get("id") or ""), args),
    "messages": lambda bot, args: messages_payload(str(bot.get("id") or ""), args),
    "logs": lambda bot, args: logs_payload(str(bot.get("id") or ""), args),
    "users": lambda bot, args: users_payload(str(bot.get("id") or ""), args),
    "settings": lambda bot, args: settings_payload(bot),
    "lotteries": lambda bot, args: lotteries_payload(str(bot.get("id") or ""), args),
    "menu": menu_payload,
    "media": media_payload,
    "group": group_payload,
    "db": db_payload,
}


def module_payload(bot: Dict[str, Any], key: str, args: Any) -> Optional[Dict[str, Any]]:
    """返回指定模块的数据；该 Bot 未生成此模块时返回 None。"""
    key = str(key or "").strip()
    schema = build_schema(bot)
    keys = {m["key"] for m in schema["modules"]}
    if key not in keys:
        return None
    if key == "overview":
        return {"ok": True, "stats": schema["stats"], "cards": schema["cards"],
                "modules": schema["modules"], "bot": schema["bot"],
                "generated_at": schema["generated_at"]}
    fn = _MODULE_HANDLERS.get(key)
    return fn(bot, args) if fn else None
