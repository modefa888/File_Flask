"""TG Bot 导出服务：可视化选择性导出 JSON 配置 / 生成可独立运行的 Python 项目包。

导出 JSON（build_export_payload）
    按用户勾选的 parts 组装 {"base":..., "token":..., "graph":..., "data":...}，
    用于备份与跨机导入；运行数据来自该 Bot 的独立 sqlite 数据文件。

导出 Python 独立运行包（build_python_package）
    生成一个 zip：bot.py（仅标准库的通用节点流引擎 + getUpdates 轮询）、
    bot_config.json（名称 / Token / 代理 / 节点图）、README.md、requirements.txt。
    解压后 `python bot.py` 即可在任何装有 Python 3.8+ 的机器上独立运行同一画布逻辑。
"""
import datetime
import io
import json
import os
import re
import zipfile

from ...log import get_logger
from ..common import bot_db, secret
from . import tgbot as tb

_log = get_logger()

EXPORT_FORMAT = "fileflask-tgbot-export"
EXPORT_VERSION = 1


def safe_name(name: str, fallback: str = "bot") -> str:
    """取文件名安全片段（ASCII 字母数字与 - _）。"""
    s = re.sub(r"[^A-Za-z0-9\-_]+", "-", str(name or "")).strip("-")
    return (s or fallback)[:40]


def build_export_payload(bot_id: str, parts=None) -> dict:
    """按勾选的 parts 组装导出 JSON。parts: base / token / graph / data 的任意子集。"""
    parts = set(parts or ["base", "graph"])
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return {}
    out = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if "base" in parts:
        out["base"] = {
            "name": bot.get("name", ""),
            "bot_type": bot.get("bot_type", ""),
            "description": bot.get("description", ""),
            "api_base": bot.get("api_base", ""),
            "proxy": bot.get("proxy", ""),
            "avatar": bot.get("avatar", ""),
        }
    if "token" in parts:
        out["token"] = secret.decrypt(bot.get("token", ""))
    if "graph" in parts:
        out["graph"] = bot.get("graph") or {"nodes": [], "edges": []}
        out["canvases"] = bot.get("canvases") or [
            {"id": "main", "name": "主画布", "graph": out["graph"]}]
    if "data" in parts:
        out["data"] = _export_bot_data(bot_id)
    return out


def _export_bot_data(bot_id: str) -> dict:
    """导出该 Bot 独立数据文件中的运行数据（消息 / 日志 / 保存记录 / 用户列表）。"""
    tb._ensure_bot_data(bot_id)
    d = {"logs": [], "messages": [], "saved": [], "users": []}
    try:
        conn = bot_db.bot_conn(bot_id)
        try:
            d["logs"] = [dict(r) for r in conn.execute(
                "SELECT * FROM tgbot_logs ORDER BY created_at DESC LIMIT 1000").fetchall()]
            d["messages"] = [dict(r) for r in conn.execute(
                "SELECT * FROM tgbot_logs WHERE direction IN ('in','out') "
                "ORDER BY created_at DESC LIMIT 1000").fetchall()]
            d["saved"] = [dict(r) for r in conn.execute(
                "SELECT * FROM tgbot_saved ORDER BY created_at DESC LIMIT 1000").fetchall()]
            d["users"] = [dict(r) for r in conn.execute(
                "SELECT * FROM tgbot_users ORDER BY last_seen DESC LIMIT 500").fetchall()]
        finally:
            conn.close()
    except Exception as e:
        _log.warning("导出 TG Bot 运行数据失败（bot=%s）：%s", bot_id, e)
    return d


# ---------------------------------------------------------------------------
# 独立 Python 运行包
# ---------------------------------------------------------------------------

# bot.py 模板：运行期从 bot_config.json 读取 Token / 代理 / 节点图，模板本身完全静态。
# 仅依赖 Python 标准库；与在线引擎同一套「触发器 → 逻辑 → 动作」节点流语义。
_STANDALONE_BOT_PY = r'''#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TG Bot 独立运行引擎（由 File_Flask 可视化编排导出）。

用法
    python bot.py            # 启动 getUpdates 长轮询，运行 bot_config.json 里的节点图
    python bot.py --check    # 不连接 Telegram，仅校验配置与节点图并打印触发器清单

说明
    * 仅使用 Python 标准库，无需 pip 安装任何第三方包。
    * 运行数据（日志 / 保存记录 / 用户列表）写入 data/botdata.db（sqlite）。
    * 「HTTP 入口」触发器在独立运行模式下不可用（没有 Web 服务器），
      其余触发器与动作节点均与在线编排一致。
    * 「数据库保存信息」节点若选择了外部数据库连接，独立运行时跳过并提示。
"""
import ast
import datetime
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "bot_config.json")
DATA_DIR = os.path.join(BASE_DIR, "data")
DB_PATH = os.path.join(DATA_DIR, "botdata.db")
OFFSET_PATH = os.path.join(DATA_DIR, "offset.txt")

MAX_STEPS = 120
MAX_TEXT = 3900
TG_TIMEOUT = 15

VIDEO_EXTS = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".flv", ".wmv",
              ".m4v", ".mpg", ".mpeg", ".3gp"}
UPLOAD_CAP = 50 * 1024 * 1024

CONFIG = {}
JOIN_PENDING = {}
_LOCK = threading.RLock()
_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


# ---------------------------------------------------------------------------
# 配置与本地数据
# ---------------------------------------------------------------------------

def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg.get("graph"), dict):
        cfg["graph"] = {"nodes": [], "edges": []}
    if not isinstance(cfg.get("graph").get("nodes"), list):
        cfg["graph"]["nodes"] = []
    if not isinstance(cfg.get("graph").get("edges"), list):
        cfg["graph"]["edges"] = []
    return cfg


def token_of(cfg):
    tok = str(cfg.get("token") or "").strip()
    if not tok:
        tok = os.environ.get("TG_BOT_TOKEN", "").strip()
    if not tok:
        try:
            tok = input("请输入 Bot Token（从 @BotFather 获取）: ").strip()
        except (EOFError, KeyboardInterrupt):
            tok = ""
    return tok


def local_db():
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_logs (
        id TEXT PRIMARY KEY, direction TEXT, chat_id TEXT, text TEXT,
        detail TEXT, created_at REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_saved (
        id TEXT PRIMARY KEY, kind TEXT, tag TEXT, chat_id TEXT, first_name TEXT,
        username TEXT, content TEXT, extra TEXT, target TEXT, created_at REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_users (
        user_id TEXT PRIMARY KEY, first_name TEXT, username TEXT, chat_id TEXT,
        chat_type TEXT, msg_count INTEGER, last_action TEXT, last_text TEXT,
        first_seen REAL, last_seen REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_admins (
        user_id TEXT PRIMARY KEY, first_name TEXT, username TEXT, added_at REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_blocks (
        user_id TEXT PRIMARY KEY, first_name TEXT, username TEXT, reason TEXT, added_at REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_bot_chats (
        chat_id TEXT PRIMARY KEY, title TEXT, username TEXT, chat_type TEXT,
        status TEXT, is_member INTEGER, added_by TEXT, added_by_name TEXT,
        added_at REAL, updated_at REAL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS tgbot_input_pending (
        chat_key TEXT PRIMARY KEY, chat_id TEXT, user_id TEXT, node_id TEXT,
        next_node TEXT, var_name TEXT, ctx_json TEXT, vars_json TEXT, created_at REAL)""")
    return conn


_DB_CONN = None
def db():
    global _DB_CONN
    if _DB_CONN is None:
        _DB_CONN = local_db()
    return _DB_CONN


def say(direction, text="", chat_id="", detail=""):
    """写一条运行记录到本地 sqlite，并同步打印到控制台。"""
    row = ("".join("%02x" % random.randint(0, 255) for _ in range(6)),
           str(direction)[:20], str(chat_id)[:80], str(text)[:MAX_TEXT],
           str(detail)[:2000], time.time())
    try:
        with db() as c:
            c.execute("INSERT INTO tgbot_logs VALUES (?,?,?,?,?,?)", row)
    except Exception:
        pass
    mark = {"in": "<-", "out": "->", "err": "!!", "ok": "**", "log": "--", "test": "~~"}.get(
        row[1], "  ")
    line = "[%s] %s %s" % (time.strftime("%m-%d %H:%M:%S"), mark, str(text)[:200])
    if row[4]:
        line += "  (%s)" % str(row[4])[:120]
    try:
        print(line, flush=True)
    except Exception:
        pass


def remember_user(ev, action=""):
    uid = str(ev.get("user_id") or "").strip()
    if not uid:
        return
    now = time.time()
    try:
        with db() as c:
            old = c.execute("SELECT msg_count FROM tgbot_users WHERE user_id=?", (uid,)).fetchone()
            if old:
                c.execute("""UPDATE tgbot_users SET first_name=?, username=?, chat_id=?,
                    chat_type=?, msg_count=msg_count+1, last_action=?, last_text=?,
                    last_seen=? WHERE user_id=?""",
                    (str(ev.get("first_name") or "")[:80], str(ev.get("username") or "")[:80],
                     str(ev.get("chat_id") or "")[:80], str(ev.get("chat_type") or "")[:20],
                     str(action)[:60], (ev.get("text") or ev.get("callback") or "")[:200],
                     now, uid))
            else:
                c.execute("""INSERT INTO tgbot_users VALUES (?,?,?,?,?,1,?,?,?,?)""",
                    (uid, str(ev.get("first_name") or "")[:80], str(ev.get("username") or "")[:80],
                     str(ev.get("chat_id") or "")[:80], str(ev.get("chat_type") or "")[:20],
                     str(action)[:60], (ev.get("text") or ev.get("callback") or "")[:200], now, now))
    except Exception:
        pass


def list_admins():
    try:
        with db() as c:
            return [{"user_id": r[0], "first_name": r[1], "username": r[2], "added_at": r[3]}
                    for r in c.execute(
                        "SELECT user_id, first_name, username, added_at FROM tgbot_admins ORDER BY added_at DESC")]
    except Exception:
        return []


def set_admin(uid, first_name="", username=""):
    if not uid:
        return
    try:
        with db() as c:
            c.execute("INSERT OR REPLACE INTO tgbot_admins VALUES (?,?,?,?)",
                      (str(uid)[:80], str(first_name or "")[:80], str(username or "")[:80], time.time()))
    except Exception:
        pass


def remove_admin(uid):
    try:
        with db() as c:
            c.execute("DELETE FROM tgbot_admins WHERE user_id=?", (str(uid),))
    except Exception:
        pass


def list_blocks():
    try:
        with db() as c:
            return [{"user_id": r[0], "first_name": r[1], "username": r[2],
                     "reason": r[3], "added_at": r[4]}
                    for r in c.execute(
                        "SELECT user_id, first_name, username, reason, added_at FROM tgbot_blocks ORDER BY added_at DESC")]
    except Exception:
        return []


def set_block(uid, first_name="", username=""):
    if not uid:
        return
    try:
        with db() as c:
            c.execute("INSERT OR REPLACE INTO tgbot_blocks VALUES (?,?,?,?,?)",
                      (str(uid)[:80], str(first_name or "")[:80], str(username or "")[:80],
                       "", time.time()))
    except Exception:
        pass


def remove_block(uid):
    try:
        with db() as c:
            c.execute("DELETE FROM tgbot_blocks WHERE user_id=?", (str(uid),))
    except Exception:
        pass


def is_blocked(uid):
    if not uid:
        return False
    try:
        with db() as c:
            return c.execute("SELECT 1 FROM tgbot_blocks WHERE user_id=? LIMIT 1", (str(uid),)).fetchone() is not None
    except Exception:
        return False


def list_users():
    try:
        with db() as c:
            return [{"user_id": r[0], "first_name": r[1], "username": r[2], "chat_id": r[3],
                     "chat_type": r[4], "msg_count": r[5], "last_action": r[6], "last_text": r[7],
                     "first_seen": r[8], "last_seen": r[9]}
                    for r in c.execute(
                        "SELECT user_id, first_name, username, chat_id, chat_type, msg_count, "
                        "last_action, last_text, first_seen, last_seen FROM tgbot_users ORDER BY last_seen DESC")]
    except Exception:
        return []


def load_offset():
    try:
        with open(OFFSET_PATH) as f:
            return int(f.read().strip() or 0)
    except (OSError, ValueError):
        return 0


def save_offset(v):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(OFFSET_PATH, "w") as f:
            f.write(str(int(v)))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Telegram API
# ---------------------------------------------------------------------------

def build_opener(proxy):
    proxy = (proxy or "").strip()
    if not proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    low = proxy.lower()
    if low.startswith("socks"):
        print("[警告] 独立运行包暂不支持 socks5 代理，请改用 http:// 代理或清空代理", flush=True)
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if "://" not in proxy:
        proxy = "http://" + proxy
    return urllib.request.build_opener(urllib.request.ProxyHandler(
        {"http": proxy, "https": proxy}))


_OPENER = None
def opener():
    global _OPENER
    if _OPENER is None:
        _OPENER = build_opener(CONFIG.get("proxy") or "")
    return _OPENER


def call_api(token, method, payload=None, timeout=TG_TIMEOUT):
    token = (token or "").strip()
    if not token:
        return {"ok": False, "error": "未配置 Bot Token"}
    base = (CONFIG.get("api_base") or "https://api.telegram.org").strip().rstrip("/")
    url = "%s/bot%s/%s" % (base, token, method)
    data = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    last = None
    for attempt in range(3):
        req = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8"})
        try:
            with opener().open(req, timeout=timeout if attempt == 0 else min(timeout, 7)) as resp:
                raw = resp.read().decode("utf-8", "replace")
            obj = json.loads(raw) if raw else {}
            if isinstance(obj, dict) and "ok" in obj:
                if obj.get("ok"):
                    return {"ok": True, "result": obj.get("result")}
                return {"ok": False, "error": str(obj.get("description") or "Telegram 接口返回失败")}
            return {"ok": False, "error": "API 地址不是有效的 Telegram Bot API 接口"}
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                obj = json.loads(e.read().decode("utf-8", "replace"))
                if isinstance(obj, dict):
                    detail = obj.get("description") or ""
            except Exception:
                pass
            if detail:
                return {"ok": False, "error": detail}
            return {"ok": False, "error": "连接接口失败（HTTP %s）" % e.code}
        except Exception as e:
            last = e
            if attempt < 2 and _transient(e):
                time.sleep(0.35 * (attempt + 1))
                continue
            return {"ok": False, "error": "连接 Telegram 失败：%s" % str(e)[:200]}
    return {"ok": False, "error": "连接 Telegram 失败：%s" % str(last or "")[:200]}


def _transient(e):
    text = ((str(e) or "") + " " + str(getattr(e, "reason", "") or "")).lower()
    return any(k in text for k in ("timed out", "timeout", "connection reset",
                                   "broken pipe", "ssl", "eof", "incomplete read"))


def call_upload(token, method, payload, field, path, timeout=TG_TIMEOUT):
    token = (token or "").strip()
    if not token:
        return {"ok": False, "error": "未配置 Bot Token"}
    import uuid as _uuid
    base = (CONFIG.get("api_base") or "https://api.telegram.org").strip().rstrip("/")
    url = "%s/bot%s/%s" % (base, token, method)
    boundary = _uuid.uuid4().hex
    parts = []
    for k, v in (payload or {}).items():
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s"
                      % (boundary, k, v)).encode("utf-8"))
    try:
        with open(path, "rb") as f:
            fdata = f.read()
    except OSError as e:
        return {"ok": False, "error": "读取本地文件失败：%s" % e}
    parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                  "Content-Type: application/octet-stream\r\n\r\n"
                  % (boundary, field, os.path.basename(path))).encode("utf-8"))
    parts.append(fdata)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    req = urllib.request.Request(url, data=b"".join(parts), method="POST",
                                 headers={"Content-Type": "multipart/form-data; boundary=" + boundary})
    try:
        with opener().open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        obj = json.loads(raw) if raw else {}
        if isinstance(obj, dict) and obj.get("ok"):
            return {"ok": True, "result": obj.get("result")}
        return {"ok": False, "error": str((obj or {}).get("description") or "上传失败")}
    except Exception as e:
        return {"ok": False, "error": "上传文件失败：%s" % str(e)[:200]}


def send_local_file(token, field, method, path, chat_id, caption):
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    if size > UPLOAD_CAP:
        return "文件 %s 超过 Telegram 机器人 50MB 上传限制，无法发送" % os.path.basename(path)
    payload = {"chat_id": chat_id or ""}
    if caption:
        payload["caption"] = caption[:1000]
    res = call_upload(token, method, payload, field, path)
    if not res.get("ok"):
        return res.get("error", "文件发送失败")
    return ""


# ---------------------------------------------------------------------------
# 模板变量 / 键盘 / 解析
# ---------------------------------------------------------------------------

def render_vars(text, ctx):
    if text is None:
        return ""

    def rep(m):
        key = m.group(1)
        if key.startswith("vars."):
            v = (ctx.get("vars") or {}).get(key[5:], "")
        else:
            v = ctx.get(key, "")
        if v is None:
            v = ""
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)

    return _VAR_RE.sub(rep, str(text))[:MAX_TEXT]


def tpl_by_mode(p, base):
    """按 parse_mode 读取模板内容（优先 <base>_html 等后缀键，回退基础键）。"""
    pm = str(p.get("parse_mode") or "").strip()
    if pm not in ("HTML", "Markdown", "MarkdownV2"):
        pm = ""
    suf = {"HTML": "_html", "Markdown": "_md", "MarkdownV2": "_md2"}.get(pm, "")
    return str(p.get(base + suf) or p.get(base) or ""), pm


def apply_tpl(tpl, vals):
    """按占位符字典渲染模板，未识别占位符原样保留（后续 render_vars 再解析）。"""
    out = str(tpl or "")
    for k, v in (vals or {}).items():
        out = out.replace("{{" + k + "}}", str(v if v is not None else ""))
    return out[:MAX_TEXT]


_LOTTERY_TPL_KEYS = (
    "title", "desc", "mode", "total", "count", "winners", "list", "range",
    "error", "join", "draw", "prizes", "reason", "status",
)


def lottery_tpl_resolve(tpl, ctx):
    """渲染抽奖模板里的上下文变量，但保留 {{title}} 等抽奖占位符。"""
    def _rep(m):
        key = m.group(1).strip()
        if key in _LOTTERY_TPL_KEYS:
            return m.group(0)
        if key.startswith("vars."):
            v = (ctx.get("vars") or {}).get(key[5:], "")
        else:
            v = ctx.get(key, "")
        if v is None:
            v = ""
        return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
    return _VAR_RE.sub(_rep, str(tpl or ""))[:MAX_TEXT]


def edge_data(raw, ctx):
    """解析连线上的自定义数据：每行「键=值」（兼容 JSON 对象），值内支持 {{变量}}。"""
    if not raw:
        return {}
    out = {}
    s = str(raw)
    t = s.strip()
    if t.startswith("{"):
        try:
            obj = json.loads(t)
            if isinstance(obj, dict):
                for k, v in obj.items():
                    kk = str(k or "").strip()[:60]
                    if kk:
                        out[kk] = render_vars(v, ctx)
                return out
        except (ValueError, TypeError):
            pass
    for line in s.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        sep = "=" if "=" in line else (":" if ":" in line else "")
        if not sep:
            continue
        k, v = line.split(sep, 1)
        kk = k.strip()[:60]
        if kk:
            out[kk] = render_vars(v.strip(), ctx)
    return out


LOTTERY_MODES = ("随机抽取", "可重复抽取", "权重抽取", "顺序轮流", "全员中奖", "随机数字")


def lottery_entries(raw, weighted=False):
    items = []
    for seg in re.split(r"[\r\n,，、;；|]+", str(raw or "")):
        s = seg.strip()
        if not s:
            continue
        w = 1.0
        if weighted:
            m = re.match(r"^(.+?)\s*[:：=]\s*([0-9]+(?:\.[0-9]+)?)\s*$", s)
            if m:
                s = m.group(1).strip()
                w = max(0.0, float(m.group(2)))
        if s:
            items.append((s[:120], w))
    return items


def lottery_draw(mode, entries, count, lo, hi, shuffle, cursor=0):
    names = [x[0] for x in entries]
    if mode == "随机数字":
        span = max(0, hi - lo + 1)
        n = min(count, span)
        nums = random.sample(range(lo, hi + 1), n) if n else []
        return [str(x) for x in nums], span, cursor
    if not names:
        return [], 0, cursor
    total = len(names)
    next_cursor = cursor
    if mode == "可重复抽取":
        winners = [random.choice(names) for _ in range(count)]
    elif mode == "权重抽取":
        pool = [(n, w) for n, w in entries if w > 0]
        winners = []
        while pool and len(winners) < count:
            tw = sum(w for _, w in pool)
            if tw <= 0:
                break
            r = random.random() * tw
            acc = 0.0
            pick = len(pool) - 1
            for i, (_, w) in enumerate(pool):
                acc += w
                if r < acc:
                    pick = i
                    break
            winners.append(pool[pick][0])
            pool.pop(pick)
    elif mode == "顺序轮流":
        start = (int(cursor) % total + total) % total
        n = min(count, total)
        winners = [names[(start + i) % total] for i in range(n)]
        next_cursor = (start + n) % total
        if shuffle:
            random.shuffle(winners)
        return winners, total, next_cursor
    elif mode == "全员中奖":
        winners = list(names)
    else:
        winners = random.sample(names, min(count, total))
    if shuffle:
        random.shuffle(winners)
    return winners, total, next_cursor


def lottery_run(p, ctx, cursor=0):
    mode = str(p.get("mode") or "随机抽取").strip()
    if mode not in LOTTERY_MODES:
        mode = "随机抽取"
    title = render_vars(p.get("title") or "🎉 抽奖结果", ctx).strip()[:120] or "🎉 抽奖结果"
    try:
        count = max(1, min(int(float(p.get("count") or 1)), 100))
    except (ValueError, TypeError):
        count = 1
    shuffle = str(p.get("shuffle") or "否") == "是"
    save_as = re.sub(r"[^A-Za-z0-9_.\u4e00-\u9fff]", "",
                     str(p.get("save_as") or "lottery").strip())[:60] or "lottery"
    rng = re.match(r"^\s*(-?\d+)\s*[-~—至]\s*(-?\d+)\s*$",
                   str(p.get("range") or "1-100").strip())
    lo, hi = (int(rng.group(1)), int(rng.group(2))) if rng else (1, 100)
    if lo > hi:
        lo, hi = hi, lo
    if hi - lo > 100000:
        hi = lo + 100000
    weighted = mode == "权重抽取"
    entries = lottery_entries(render_vars(p.get("participants", ""), ctx), weighted)
    winners, total, next_cursor = lottery_draw(mode, entries, count, lo, hi, shuffle, cursor)
    if mode == "随机数字":
        ok = bool(winners)
        err = "" if ok else "数字范围无效，请检查「数字范围」格式（如 1-100）"
    else:
        ok = total > 0 and bool(winners)
        err = "" if ok else "参与者名单为空，请填写参与者名单（支持 {{vars.member_names}}）"
    return {"ok": ok, "error": err, "mode": mode, "title": title, "winners": winners,
            "entries": [x[0] for x in entries],
            "weights": [x[1] for x in entries] if weighted else None,
            "total": total, "count": count, "lo": lo, "hi": hi,
            "shuffle": shuffle, "save_as": save_as, "next_cursor": next_cursor}


def lottery_text(res):
    mode, winners = res["mode"], res["winners"]
    if mode == "随机数字":
        head = res["title"] + " · " + mode + "\n范围 " + str(res["lo"]) + "-" + \
               str(res["hi"]) + " · 抽取 " + str(len(winners)) + " 个"
        return head + "\n" + ("🔢 中奖号码：" + "、".join(winners) if winners
                              else "⚠️ " + res["error"])
    head = res["title"] + " · " + mode + "\n参与 " + str(res["total"]) + \
           " 人 · 抽取 " + str(len(winners)) + " 位"
    if mode == "权重抽取":
        head += "（按权重）"
    return head + "\n" + ("🏆 中奖名单：" + "、".join(winners) if winners
                          else "⚠️ " + res["error"])


# ---------------------------------------------------------------------------
# 发起抽奖：报名会话（按钮 / 关键词 / 群消息计数）+ 定时 / 满人数 / 手动开奖
# ---------------------------------------------------------------------------

LOTTERY_FLOWS = ("即时开奖", "发起抽奖")
LOTTERY_JOIN_MODES = ("点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与")
LOTTERY_DRAW_TRIGGERS = ("满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖")
_LOT_UNITS = {"分钟": 60, "分": 60, "m": 60, "min": 60, "小时": 3600, "时": 3600,
              "h": 3600, "天": 86400, "日": 86400, "d": 86400, "秒": 1, "s": 1}


def lottery_parse_time(raw, now=None):
    s = str(raw or "").strip()
    if not s:
        return 0.0
    now = now if now is not None else time.time()
    m = re.match(r"^\+?\s*(\d+(?:\.\d+)?)\s*(分钟|分|m|min|小时|时|h|天|日|d|秒|s)\s*后?$", s, re.I)
    if not m:
        m = re.match(r"^(\d+(?:\.\d+)?)\s*(分钟|分|m|min|小时|时|h|天|日|d|秒|s)\s*后$", s, re.I)
    if m:
        sec = _LOT_UNITS.get(m.group(2).lower(), 60)
        return now + max(1.0, min(float(m.group(1)) * sec, 365 * 86400))
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M", "%Y-%m-%d"):
        try:
            return float(time.mktime(time.strptime(s, fmt)))
        except ValueError:
            pass
    m = re.match(r"^(\d{1,2}):(\d{2})$", s)
    if m:
        lt = time.localtime(now)
        try:
            ts = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                              int(m.group(1)), int(m.group(2)), 0, 0, 0, -1))
            return ts if ts > now else ts + 86400
        except (ValueError, OverflowError):
            pass
    return 0.0


def lottery_fmt_time(ts):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (ValueError, TypeError, OverflowError):
        return ""


def lottery_tag_key(raw):
    return re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff]", "", str(raw or "").strip())[:10] or "0"


def lottery_session_key(nid, chat_id, tag_key):
    return "lot|%s|%s|%s" % (nid, chat_id or "", tag_key or "0")


def lottery_cb(nid, tag_key, act):
    return "lot:%s:%s:%s" % (nid, tag_key or "0", act)


def lottery_ensure_table(c):
    c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_sessions "
              "(k TEXT PRIMARY KEY, chat_id TEXT, node_id TEXT, tag TEXT, title TEXT, "
              "status TEXT, draw_at REAL DEFAULT 0, target_count INTEGER DEFAULT 0, "
              "params TEXT DEFAULT '{}', state TEXT DEFAULT '{}', "
              "created_at REAL, drawn_at REAL)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_lot_sess_open "
              "ON tgbot_lottery_sessions(status, chat_id, draw_at)")


def lot_session_get(k):
    try:
        c = local_db()
        c.row_factory = sqlite3.Row
        lottery_ensure_table(c)
        r = c.execute("SELECT * FROM tgbot_lottery_sessions WHERE k=?", (k,)).fetchone()
        c.close()
        return dict(zip(r.keys(), r)) if r else None
    except Exception:
        return None


def lot_session_save(k, **kw):
    try:
        c = local_db()
        c.row_factory = sqlite3.Row
        lottery_ensure_table(c)
        old = c.execute("SELECT created_at FROM tgbot_lottery_sessions WHERE k=?", (k,)).fetchone()
        created = kw.get("created_at") or (old[0] if old else time.time())
        c.execute("INSERT OR REPLACE INTO tgbot_lottery_sessions "
                  "(k, chat_id, node_id, tag, title, status, draw_at, target_count, "
                  "params, state, created_at, drawn_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                  (k, str(kw.get("chat_id") or ""), str(kw.get("node_id") or ""),
                   str(kw.get("tag") or "0"), str(kw.get("title") or ""),
                   str(kw.get("status") or "open"), float(kw.get("draw_at") or 0),
                   int(kw.get("target_count") or 0), json.dumps(kw.get("params") or {}, ensure_ascii=False),
                   json.dumps(kw.get("state") or {}, ensure_ascii=False),
                   float(created), float(kw.get("drawn_at") or 0)))
        c.commit(); c.close()
    except Exception as e:
        print("[抽奖会话保存失败] %s" % e, flush=True)


def lot_sessions(chat_id="", open_only=True, due=False):
    try:
        c = local_db()
        c.row_factory = sqlite3.Row
        lottery_ensure_table(c)
        sql = "SELECT * FROM tgbot_lottery_sessions WHERE 1=1"
        args = []
        if chat_id:
            sql += " AND chat_id=?"
            args.append(str(chat_id))
        if open_only:
            sql += " AND status='open'"
        if due:
            sql += " AND draw_at>0 AND draw_at<=?"
            args.append(time.time())
        sql += " ORDER BY created_at DESC"
        rows = [dict(zip(r.keys(), r)) for r in c.execute(sql, args).fetchall()]
        c.close()
        return rows
    except Exception:
        return []


def lottery_campaign_params(p, ctx):
    rv = lambda k, d="": render_vars(p.get(k) or d, ctx).strip()
    mode = rv("mode", "随机抽取")
    # 发起抽奖从报名者名单中抽奖，「随机数字」为无名单摇号，强制回退
    if mode not in LOTTERY_MODES or mode == "随机数字":
        mode = "随机抽取"
    join_mode = rv("join_mode", "点击按钮参与")
    if join_mode not in LOTTERY_JOIN_MODES:
        join_mode = "点击按钮参与"
    draw_trigger = rv("draw_trigger", "满足人数开奖")
    if draw_trigger not in LOTTERY_DRAW_TRIGGERS:
        draw_trigger = "满足人数开奖"
    def _num(k, d, lo, hi):
        try:
            return max(lo, min(int(float(rv(k, d))), hi))
        except (ValueError, TypeError):
            return d
    def _yes(k, d):
        v = rv(k, d)
        return v == "是" if v in ("是", "否") else (d == "是")
    return {
        "flow": "发起抽奖",
        "title": rv("title", "🎉 抽奖活动")[:120] or "🎉 抽奖活动",
        "desc": rv("desc", "")[:600],
        "join_mode": join_mode,
        "keyword": rv("keyword", "我要抽奖")[:200],
        "keyword_match": rv("keyword_match", "包含"),
        "min_messages": _num("min_messages", 10, 1, 100000),
        "draw_trigger": draw_trigger,
        "target_count": _num("target_count", 10, 1, 100000),
        "draw_time": rv("draw_time", "+30分钟")[:80],
        "draw_at": lottery_parse_time(rv("draw_time", "+30分钟")),
        "join_btn": rv("join_btn", "🎉 我要参与")[:60] or "🎉 我要参与",
        "draw_btn": rv("draw_btn", "🏁 立即开奖")[:60] or "🏁 立即开奖",
        "admin_only_draw": _yes("admin_only_draw", "是"),
        "allow_rejoin": _yes("allow_rejoin", "否"),
        "tag": lottery_tag_key(rv("session_tag", "")),
        "mode": mode,
        "count": _num("count", 1, 1, 100),
        "range": rv("range", "1-100")[:40],
        "shuffle": _yes("shuffle", "否"),
        "save_as": re.sub(r"[^A-Za-z0-9_.\u4e00-\u9fff]", "", rv("save_as", "lottery"))[:60] or "lottery",
        "participants": render_vars(p.get("participants") or "", ctx) if join_mode == "按名单参与" else "",
        "template": lottery_tpl_resolve(tpl_by_mode(p, "template")[0], ctx),
        "parse_mode": tpl_by_mode(p, "template")[1],
    }


def lottery_keyword_hit(text, keyword, match_mode):
    raw = str(text or "").strip()
    if not raw:
        return False
    keys = [x.strip() for x in re.split(r"[\r\n,，、;；|]+", str(keyword or "")) if x.strip()]
    mm = str(match_mode or "包含")
    for k in keys:
        try:
            if mm == "精确" and raw == k:
                return True
            if mm == "开头" and raw.startswith(k):
                return True
            if mm == "正则" and re.search(k, raw, re.I):
                return True
            if mm == "包含" and k in raw:
                return True
        except re.error:
            continue
    return False


def lottery_desc_text(cfg, state, status="open", reason=""):
    parts = [cfg.get("title") or "🎉 抽奖活动"]
    if cfg.get("desc"):
        parts.append(cfg["desc"])
    jm = cfg.get("join_mode") or "点击按钮参与"
    if jm == "点击按钮参与":
        join_txt = "点击下方「" + cfg.get("join_btn", "🎉 我要参与") + "」报名"
    elif jm == "发送关键词参与":
        join_txt = "发送「" + cfg.get("keyword", "我要抽奖") + "」报名"
    elif jm == "按钮+关键词":
        join_txt = "点「" + cfg.get("join_btn", "🎉 我要参与") + "」或发送「" + \
                   cfg.get("keyword", "我要抽奖") + "」报名"
    elif jm == "群消息计数参与":
        join_txt = "在本群发言满 " + str(cfg.get("min_messages", 10)) + " 条自动获得参与资格"
    else:
        join_txt = "按预设名单参与"
    dt = cfg.get("draw_trigger") or "满足人数开奖"
    if dt == "指定时间开奖":
        draw_txt = (lottery_fmt_time(cfg.get("draw_at")) or cfg.get("draw_time") or "指定时间") + " 自动开奖"
    elif dt == "满足人数开奖":
        draw_txt = "满 " + str(cfg.get("target_count", 10)) + " 人自动开奖"
    elif dt == "时间或人数先到":
        draw_txt = "满 " + str(cfg.get("target_count", 10)) + " 人或 " + \
                   (lottery_fmt_time(cfg.get("draw_at")) or cfg.get("draw_time") or "指定时间") + " 先到即开奖"
    else:
        draw_txt = "由管理员手动开奖（「" + cfg.get("draw_btn", "🏁 立即开奖") + "」）"
    parts.append("────────────")
    parts.append("📌 参与：" + join_txt)
    parts.append("⏰ 开奖：" + draw_txt)
    parts.append("🎁 名额：抽取 " + str(cfg.get("count", 1)) + " 位中奖者")
    prize_lines = []
    for pz in (cfg.get("prizes") or []):
        if not isinstance(pz, dict):
            continue
        try:
            pq = max(1, int(pz.get("qty") or 1))
        except (TypeError, ValueError):
            pq = 1
        pval = str(pz.get("value") or "").strip()
        pz_line = "🏅 " + str(pz.get("name") or "奖品") + " ×" + str(pq) + \
                  (("（价值 " + pval + "）") if pval else "")
        prize_lines.append(pz_line)
        parts.append(pz_line)
    entries = state.get("participants") or []
    parts.append("👥 当前报名：" + str(len(entries)) + " 人")
    winners = []
    if status == "drawn":
        winners = state.get("winners") or []
        parts.append("🏆 开奖结果：" + ("、".join(winners) if winners else "无人参与，本次抽奖已结束"))
        if reason:
            parts.append("（" + reason + "）")
    tpl_lt = str(cfg.get("template") or "")
    if tpl_lt.strip():
        return apply_tpl(tpl_lt, {
            "title": str(cfg.get("title") or "🎉 抽奖活动"),
            "desc": str(cfg.get("desc") or ""),
            "mode": str(cfg.get("mode") or "随机抽取"),
            "total": str(len(entries)),
            "count": str(cfg.get("count", 1)),
            "winners": "、".join(winners),
            "list": "\n".join("• " + str(w) for w in winners),
            "prizes": "\n".join(prize_lines),
            "join": join_txt,
            "draw": draw_txt,
            "reason": str(reason or ""),
            "status": str(status or "open"),
            "range": str(cfg.get("range") or "1-100"),
            "error": "",
        })
    return "\n".join(parts)


def lottery_markup(cfg, nid, admin=False, origin_chat=""):
    """群公告（admin=False）在「仅管理员可点开奖」时不显示开奖/进度按钮；
    管理员私聊管理卡（admin=True）含这两个按钮并附带原群 chat_id。"""
    tag = cfg.get("tag", "0")
    suffix = (":" + str(origin_chat)) if (admin and origin_chat) else ""
    rows = []
    if not admin and cfg.get("join_mode") in ("点击按钮参与", "按钮+关键词"):
        rows.append([btn(cfg.get("join_btn", "🎉 我要参与"), lottery_cb(nid, tag, "join"))])
    if admin or not cfg.get("admin_only_draw"):
        rows.append([btn(cfg.get("draw_btn", "🏁 立即开奖"), lottery_cb(nid, tag, "draw") + suffix),
                     btn("📋 查看进度", lottery_cb(nid, tag, "info") + suffix)])
    return {"inline_keyboard": rows}


def lottery_join_state(row, user_id, name, weight=1.0, msg_count=None):
    cfg = json_loads(row.get("params"), {}) or {}
    state = json_loads(row.get("state"), {}) or {}
    entries = list(state.get("participants") or [])
    uid = str(user_id or "")
    disp = str(name or "").strip()[:120] or ("用户" + uid[-6:] if uid else "匿名")
    allow = bool(cfg.get("allow_rejoin"))
    if msg_count is not None:
        counts = dict(state.get("msg_counts") or {})
        counts[uid] = int(msg_count)
        state["msg_counts"] = counts
    found = next((x for x in entries if uid and str(x.get("id") or "") == uid
                  and str(x.get("id") or "") != ""), None)
    if found is not None and not allow:
        return state, False, "您已经报名过本轮抽奖啦，请等待开奖～"
    if found is not None:
        found["name"] = disp
        found["n"] = int(found.get("n") or 1) + 1
        return state, True, "再次报名成功！当前共 %d 人参与" % len(entries)
    entries.append({"id": uid, "name": disp, "w": float(weight), "n": 1})
    state["participants"] = entries
    return state, True, "✅ 报名成功！当前共 %d 人参与" % len(entries)


def lottery_finish(row, reason, state_override=None, send_msg=True):
    cfg = json_loads(row.get("params"), {}) or {}
    state = state_override if state_override is not None else (json_loads(row.get("state"), {}) or {})
    entries = [(str(x.get("name") or ""), float(x.get("w") or 1))
               for x in (state.get("participants") or [])]
    k = row.get("k", "")
    # 无人报名时禁止凭空开奖：手动开奖保持 open；到时间自动开奖则结束活动
    if not entries:
        is_manual = "手动" in str(reason or "")
        tip = ("⚠️ 当前 0 人报名，暂不能开奖，请等待用户参与后再试～" if is_manual
               else "⏰ 已到开奖时间，但无人参与，本次抽奖已结束")
        res = {"ok": False, "empty": True, "error": tip, "kind": "result",
               "mode": cfg.get("mode", "随机抽取"), "title": cfg.get("title", "🎉 抽奖结果"),
               "winners": [], "total": 0, "count": cfg.get("count", 1),
               "save_as": cfg.get("save_as", "lottery"), "reason": reason,
               "tag": cfg.get("tag", "0")}
        state["winners"] = []
        state["result"] = res
        lot_session_save(k, chat_id=row.get("chat_id", ""), node_id=row.get("node_id", ""),
                         tag=row.get("tag", "0"), title=row.get("title", ""),
                         status="open" if is_manual else "drawn",
                         draw_at=row.get("draw_at", 0), target_count=row.get("target_count", 0),
                         params=cfg, state=state, created_at=row.get("created_at"),
                         drawn_at=0 if is_manual else time.time())
        if send_msg:
            resp = call_api(CONFIG.get("token", ""), "sendMessage",
                            {"chat_id": row.get("chat_id") or "", "text": tip})
            if not resp.get("ok"):
                print("[抽奖无人报名提示发送失败] %s" % resp.get("error", ""), flush=True)
        return res
    cur = 0
    if cfg.get("mode") == "顺序轮流":
        try:
            c = local_db()
            lottery_ensure_table(c)
            rr = c.execute("SELECT v FROM tgbot_lottery_cursor WHERE k=?", (k + "|cursor",)).fetchone()
            cur = int(rr[0]) if rr else 0
            c.close()
        except Exception:
            cur = 0
    rng = str(cfg.get("range") or "1-100")
    m1 = re.match(r"^\s*(-?\d+)", rng)
    m2 = re.search(r"[-~—至]\s*(-?\d+)", rng)
    lo, hi = int(m1.group(1)) if m1 else 1, int(m2.group(1)) if m2 else 100
    winners, total, next_cursor = lottery_draw(
        cfg.get("mode", "随机抽取"), entries, int(cfg.get("count") or 1),
        lo, hi, bool(cfg.get("shuffle")), cur)
    state["winners"] = winners
    res = {"ok": bool(winners), "error": "" if winners else "无人参与，本次抽奖已结束",
           "kind": "result", "mode": cfg.get("mode", "随机抽取"),
           "title": cfg.get("title", "🎉 抽奖结果"), "winners": winners,
           "total": total, "count": cfg.get("count", 1), "save_as": cfg.get("save_as", "lottery"),
           "reason": reason, "tag": cfg.get("tag", "0")}
    state["result"] = res
    lot_session_save(k, chat_id=row.get("chat_id", ""), node_id=row.get("node_id", ""),
                     tag=row.get("tag", "0"), title=row.get("title", ""), status="drawn",
                     draw_at=row.get("draw_at", 0), target_count=row.get("target_count", 0),
                     params=cfg, state=state, created_at=row.get("created_at"), drawn_at=time.time())
    if cfg.get("mode") == "顺序轮流":
        try:
            c = local_db()
            lottery_ensure_table(c)
            c.execute("INSERT INTO tgbot_lottery_cursor(k,v,updated_at) VALUES(?,?,?) "
                      "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                      (k + "|cursor", int(next_cursor), time.time()))
            c.commit(); c.close()
        except Exception:
            pass
    text = lottery_desc_text(cfg, state, "drawn", reason)
    if send_msg:
        _fin_payload = {"chat_id": row.get("chat_id") or "", "text": text}
        if str(cfg.get("template") or "").strip() and cfg.get("parse_mode"):
            _fin_payload["parse_mode"] = cfg.get("parse_mode")
        resp = call_api(CONFIG.get("token", ""), "sendMessage", _fin_payload)
        if not resp.get("ok"):
            print("[开奖消息发送失败] %s" % resp.get("error", ""), flush=True)
    return res


def lottery_handle_event(event):
    """返回 (steps, notices, consumed_result)；按钮回调直接消费，关键词/消息计数追加通知。"""
    chat_id = str(event.get("chat_id") or "")
    uid = str(event.get("user_id") or "")
    name = str(event.get("first_name") or event.get("username") or "")
    ev_type = str(event.get("type") or "")
    text = str(event.get("text") or "")
    cb = str(event.get("callback") or "")
    token = CONFIG.get("token", "")
    api_base = CONFIG.get("api_base") or "https://api.telegram.org"
    steps, notices = [], []
    toast, toast_alert = "", False

    def _notice(txt, status="open", reason="", cfg=None):
        pm = ((cfg or {}).get("parse_mode") or "") if str((cfg or {}).get("template") or "").strip() else ""
        return {"text": txt, "send": bool(token), "parse_mode": pm}

    def _done(alert=False):
        return {"ok": True, "matched": True, "steps": steps, "error": "",
                "toast": toast[:190], "toast_alert": bool(alert or toast_alert)}

    def _target_hit(sess, cfg, state, reason):
        tc = int(cfg.get("target_count") or 0)
        if tc > 0 and len(state.get("participants") or []) >= tc and \
                cfg.get("draw_trigger") in ("满足人数开奖", "时间或人数先到"):
            return lottery_finish(sess, reason, state_override=state, send_msg=False)
        return None

    if ev_type == "callback" and cb.startswith("lot:"):
        parts = cb.split(":")
        if len(parts) >= 4:
            nid, tag, act = parts[1], parts[2], parts[3]
            origin = parts[4] if len(parts) >= 5 else ""
            lookup_chat = origin or chat_id
            rows = [r for r in lot_sessions(lookup_chat) if str(r.get("node_id")) == nid
                    and str(r.get("tag") or "0") == tag]
            if not rows:
                rows = lot_sessions(lookup_chat)
            if not rows and origin:
                rows = [r for r in lot_sessions() if str(r.get("node_id")) == nid
                        and str(r.get("tag") or "0") == tag]
            row = rows[0] if rows else None
            if not row:
                steps.append({"node": "抽奖", "type": "action.lottery", "status": "err",
                              "detail": "活动不存在"})
                return (steps, [_notice("⚠️ 该抽奖活动不存在或已结束，请重新发起。")],
                        {"ok": True, "matched": True, "steps": steps, "error": "",
                         "toast": "⚠️ 抽奖活动不存在或已结束", "toast_alert": True})
            cfg = json_loads(row.get("params"), {}) or {}
            state = json_loads(row.get("state"), {}) or {}
            if act == "join":
                state, joined, msg = lottery_join_state(row, uid, name)
                if joined:
                    lot_session_save(row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                     tag=row.get("tag"), title=row.get("title"), status="open",
                                     draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                     params=cfg, state=state, created_at=row.get("created_at"))
                steps.append({"node": "抽奖报名", "type": "action.lottery", "id": row.get("node_id"),
                              "status": "ok" if joined else "blocked", "detail": msg})
                res = _target_hit(row, cfg, state, "人数达标自动开奖") if joined else None
                toast, toast_alert = msg, not joined
                notices.append(_notice(lottery_desc_text(cfg, state, "drawn", "人数达标自动开奖")
                                       if res else msg, "drawn" if res else "open",
                                       "人数达标自动开奖" if res else "", cfg=cfg))
                if res:
                    toast = "🎉 报名成功，人数达标已自动开奖！"
                    steps.append({"node": "抽奖开奖", "type": "action.lottery",
                                  "id": row.get("node_id"), "status": "ok",
                                  "detail": "开奖：" + "、".join(res["winners"])[:120]})
            elif act == "draw":
                if cfg.get("admin_only_draw") and uid not in set(
                        str(a.get("user_id")) for a in list_admins()):
                    msg = "⛔ 仅管理员可以开奖（当前用户：" + (name or (uid or "未知")) + "）"
                    steps.append({"node": "抽奖开奖", "type": "action.lottery",
                                  "status": "blocked", "detail": msg})
                    notices.append(_notice(msg))
                    return steps, notices, {"ok": True, "matched": True, "steps": steps, "error": "",
                                            "toast": "⛔ 仅管理员可以开奖", "toast_alert": True}
                res = lottery_finish(row, "管理员手动开奖", state_override=state, send_msg=False)
                if res.get("empty"):
                    notices.append(_notice(res["error"]))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery", "id": row.get("node_id"),
                                  "status": "blocked", "detail": res["error"]})
                    toast, toast_alert = res["error"], True
                else:
                    _result_txt = lottery_desc_text(cfg, state, "drawn", "管理员手动开奖")
                    notices.append(_notice(_result_txt, "drawn", "管理员手动开奖", cfg=cfg))
                    steps.append({"node": "抽奖开奖", "type": "action.lottery", "id": row.get("node_id"),
                                  "status": "ok", "detail": "开奖：" + "、".join(res["winners"])[:120]})
                    toast = "🏁 开奖成功：" + ("、".join(res["winners"])[:120] or "已完成")
                    if origin and origin != chat_id and token:
                        try:
                            _org_payload = {"chat_id": origin, "text": _result_txt}
                            if str(cfg.get("template") or "").strip() and cfg.get("parse_mode"):
                                _org_payload["parse_mode"] = cfg.get("parse_mode")
                            call_api(token, "sendMessage", _org_payload, api_base)
                        except Exception as _e:
                            print("[抽奖群开奖公告发送失败] %s" % _e, flush=True)
            elif act == "info":
                notices.append(_notice(lottery_desc_text(cfg, state, "open"), cfg=cfg))
                steps.append({"node": "抽奖进度", "type": "action.lottery", "id": row.get("node_id"),
                              "status": "ok", "detail": "查看进度"})
                toast = "📋 当前报名 %d 人（名额 %d 位）" % (
                    len(state.get("participants") or []), int(cfg.get("count") or 1))
            else:
                notices.append(_notice("⚠️ 未知活动操作"))
                toast, toast_alert = "⚠️ 未知活动操作", True
            return steps, notices, _done()

    if ev_type in ("message", "edited_message", "channel_post") and chat_id and uid:
        for row in lot_sessions(chat_id):
            cfg = json_loads(row.get("params"), {}) or {}
            state = json_loads(row.get("state"), {}) or {}
            jm = cfg.get("join_mode") or ""
            joined, hit, msg, reason = False, False, "", ""
            if jm in ("发送关键词参与", "按钮+关键词") and lottery_keyword_hit(
                    text, cfg.get("keyword", ""), cfg.get("keyword_match", "包含")):
                state, joined, msg = lottery_join_state(row, uid, name)
                hit = True
                reason = "关键词报名达标开奖"
            elif jm == "群消息计数参与":
                counts = dict(state.get("msg_counts") or {})
                prev = int(counts.get(uid) or 0)
                counts[uid] = prev + 1
                need = int(cfg.get("min_messages") or 10)
                state["msg_counts"] = counts
                if counts[uid] >= need:
                    state, joined, msg = lottery_join_state(row, uid, name, msg_count=counts[uid])
                    if prev < need:
                        msg = "🎉 发言满 " + str(need) + " 条，已自动获得抽奖资格！当前共 " + \
                              str(len(state.get("participants") or [])) + " 人参与"
                        hit = True
                    reason = "消息数达标开奖"
                else:
                    lot_session_save(row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                     tag=row.get("tag"), title=row.get("title"), status="open",
                                     draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                     params=cfg, state=state, created_at=row.get("created_at"))
            if hit or joined:
                lot_session_save(row["k"], chat_id=chat_id, node_id=row.get("node_id"),
                                 tag=row.get("tag"), title=row.get("title"), status="open",
                                 draw_at=row.get("draw_at"), target_count=row.get("target_count"),
                                 params=cfg, state=state, created_at=row.get("created_at"))
                steps.append({"node": "抽奖报名", "type": "action.lottery", "id": row.get("node_id"),
                              "status": "ok" if joined else "blocked", "detail": msg})
                res = _target_hit(row, cfg, state, reason) if joined else None
                notices.append(_notice(lottery_desc_text(cfg, state, "drawn", reason)
                                       if res else msg, "drawn" if res else "open",
                                       reason if res else "", cfg=cfg))
                if res:
                    steps.append({"node": "抽奖开奖", "type": "action.lottery",
                                  "id": row.get("node_id"), "status": "ok",
                                  "detail": "开奖：" + "、".join(res["winners"])[:120]})
    return steps, notices, None


def check_lottery_timers():
    for row in lot_sessions(due=True):
        try:
            lottery_finish(row, "到时间自动开奖")
        except Exception as e:
            print("[定时开奖异常] %s" % e, flush=True)


# ---------------------------------------------------------------------------
# 「抽奖设置」交互向导（独立导出包同步实现）
# ---------------------------------------------------------------------------

LSET_FIELDS = (
    "title", "desc", "join_mode", "keyword", "keyword_match", "min_messages",
    "join_btn", "draw_trigger", "target_count", "draw_time", "draw_btn",
    "admin_only_draw", "allow_rejoin", "count", "mode", "tag", "save_as",
)
LSET_ASK_FIELDS = {
    "title": ("设置活动标题", "请直接发送新的活动标题（最多 120 字）", 120, "text"),
    "desc": ("设置活动说明 / 奖品", "请发送活动说明或奖品描述，发送「清空」可清除", 600, "text"),
    "keyword": ("设置参与关键词", "请发送参与关键词，多个用逗号/换行分隔（最多 200 字）", 200, "text"),
    "target_count": ("设置开奖人数", "请发送报名达到多少人自动开奖（1-100000 的整数）", 10, "int"),
    "draw_time": ("设置开奖时间", "请发送开奖时间，如 +30分钟 / 2小时 / 2026-12-31 20:00 / 20:00", 80, "text"),
    "min_messages": ("设置发言门槛", "请发送需要在本群发满多少条消息才获得参与资格（1-100000）", 10, "int"),
    "count": ("设置中奖名额", "请发送抽取几位中奖者（1-100 的整数）", 10, "int"),
    "join_btn": ("设置参与按钮文字", "请发送参与按钮文字（最多 60 字）", 60, "text"),
    "tag": ("设置活动标识", "请发送活动标识（同群并行多个抽奖时使用，留空为默认）", 10, "tag"),
}
LSET_FIELD_LABELS = {
    "title": "活动标题", "desc": "活动说明", "join_mode": "参与方式", "keyword": "参与关键词",
    "keyword_match": "关键词匹配", "min_messages": "发言门槛", "draw_trigger": "开奖条件",
    "target_count": "开奖人数", "draw_time": "开奖时间", "count": "中奖名额",
    "admin_only_draw": "仅管理员开奖", "allow_rejoin": "允许重复报名", "tag": "活动标识",
    "mode": "抽奖算法", "save_as": "结果变量",
}
LSET_JM_OPTS = ("点击按钮参与", "发送关键词参与", "按钮+关键词", "群消息计数参与", "按名单参与")
LSET_DT_OPTS = ("满足人数开奖", "指定时间开奖", "时间或人数先到", "手动开奖")


def lset_ensure_table(c):
    c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_setup "
              "(k TEXT PRIMARY KEY, chat_id TEXT, user_id TEXT, node_id TEXT, "
              "cfg TEXT DEFAULT '{}', step TEXT DEFAULT 'menu', await_field TEXT DEFAULT '', "
              "updated_at REAL)")


def lset_key(nid, chat_id, uid):
    return "lset|%s|%s|%s" % (nid, chat_id or "", uid or "")


def lset_get(k):
    try:
        c = local_db()
        c.row_factory = sqlite3.Row
        lset_ensure_table(c)
        r = c.execute("SELECT * FROM tgbot_lottery_setup WHERE k=?", (k,)).fetchone()
        d = dict(zip(r.keys(), r)) if r else None
        c.close()
        return d
    except Exception:
        return None


def lset_save(k, **kw):
    try:
        c = local_db()
        lset_ensure_table(c)
        old = lset_get(k) or {}
        raw_cfg = kw.get("cfg")
        if raw_cfg is None:
            raw_cfg = json_loads(old.get("cfg"), {}) or {}
        c.execute("INSERT OR REPLACE INTO tgbot_lottery_setup "
                  "(k, chat_id, user_id, node_id, cfg, step, await_field, updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?)",
                  (k, str(kw.get("chat_id", old.get("chat_id") or "")),
                   str(kw.get("user_id", old.get("user_id") or "")),
                   str(kw.get("node_id", old.get("node_id") or "")),
                   json.dumps(raw_cfg, ensure_ascii=False),
                   str(kw.get("step", old.get("step") or "menu")),
                   str(kw.get("await_field", old.get("await_field") or "")),
                   time.time()))
        c.commit()
        c.close()
    except Exception as e:
        print("[抽奖设置草稿保存失败] %s" % e, flush=True)


def lset_del(k):
    try:
        c = local_db()
        lset_ensure_table(c)
        c.execute("DELETE FROM tgbot_lottery_setup WHERE k=?", (k,))
        c.commit()
        c.close()
    except Exception:
        pass


def lset_find_await(chat_id, uid):
    try:
        c = local_db()
        c.row_factory = sqlite3.Row
        lset_ensure_table(c)
        r = c.execute("SELECT * FROM tgbot_lottery_setup "
                      "WHERE chat_id=? AND user_id=? AND await_field!='' "
                      "ORDER BY updated_at DESC LIMIT 1", (str(chat_id), str(uid))).fetchone()
        d = dict(zip(r.keys(), r)) if r else None
        c.close()
        return d
    except Exception:
        return None


def lset_cb(nid, act, val=""):
    s = "lset:%s:%s" % (nid, act)
    if val:
        s += ":" + str(val)
    return s[:64]


def lset_summary(cfg):
    jm = cfg.get("join_mode") or "点击按钮参与"
    join_txt = {
        "点击按钮参与": "点「" + str(cfg.get("join_btn") or "🎉 我要参与") + "」报名",
        "发送关键词参与": "发送「" + str(cfg.get("keyword") or "我要抽奖") + "」报名",
        "按钮+关键词": "点按钮或发送「" + str(cfg.get("keyword") or "我要抽奖") + "」报名",
        "群消息计数参与": "本群发言满 " + str(cfg.get("min_messages") or 10) + " 条",
        "按名单参与": "按预设名单参与",
    }.get(jm, jm)
    dt = cfg.get("draw_trigger") or "满足人数开奖"
    draw_txt = {
        "满足人数开奖": "满 " + str(cfg.get("target_count") or 10) + " 人自动开奖",
        "指定时间开奖": (lottery_fmt_time(cfg.get("draw_at")) or str(cfg.get("draw_time") or "指定时间")) + " 自动开奖",
        "时间或人数先到": "满 " + str(cfg.get("target_count") or 10) + " 人或到点先到即开奖",
        "手动开奖": "管理员手动开奖",
    }.get(dt, dt)
    return ("📌 参与：" + join_txt + "\n" +
            "⏰ 开奖：" + draw_txt + "\n" +
            "🎁 名额：抽取 " + str(cfg.get("count") or 1) + " 位中奖者\n" +
            "🔐 仅管理员开奖：" + ("是" if cfg.get("admin_only_draw") else "否"))


def lset_panel(row, prompt=""):
    cfg = json_loads(row.get("cfg"), {}) or {}
    step = str(row.get("step") or "menu")
    nid = str(row.get("node_id") or "")
    title = "⚙️ 抽奖设置"
    rows = []
    body = lset_summary(cfg)
    if step == "jm":
        title = "⚙️ 抽奖设置 · 选择参与方式"
        rows = [[btn(x, lset_cb(nid, "set", "join_mode|" + x))] for x in LSET_JM_OPTS]
        rows.append([btn("🔙 返回", lset_cb(nid, "menu"))])
    elif step == "dt":
        title = "⚙️ 抽奖设置 · 选择开奖条件"
        rows = [[btn(x, lset_cb(nid, "set", "draw_trigger|" + x))] for x in LSET_DT_OPTS]
        rows.append([btn("🔙 返回", lset_cb(nid, "menu"))])
    elif step == "more":
        title = "⚙️ 抽奖设置 · 更多选项"
        rows = [
            [btn("🔑 关键词：" + str(cfg.get("keyword") or "我要抽奖"), lset_cb(nid, "ask", "keyword")),
             btn("✍️ 活动标题", lset_cb(nid, "ask", "title"))],
            [btn("📝 活动说明", lset_cb(nid, "ask", "desc")),
             btn("👥 开奖人数：" + str(cfg.get("target_count") or 10), lset_cb(nid, "ask", "target_count"))],
            [btn("⏱ 开奖时间：" + str(cfg.get("draw_time") or "+30分钟"), lset_cb(nid, "ask", "draw_time")),
             btn("🏆 中奖名额：" + str(cfg.get("count") or 1), lset_cb(nid, "ask", "count"))],
            [btn("💬 发言门槛：" + str(cfg.get("min_messages") or 10), lset_cb(nid, "ask", "min_messages")),
             btn("🔁 重复报名：" + ("允许" if cfg.get("allow_rejoin") else "禁止"),
                 lset_cb(nid, "set", "allow_rejoin|" + ("是" if not cfg.get("allow_rejoin") else "否")))],
            [btn("🛡 仅管理员开奖：" + ("是" if cfg.get("admin_only_draw") else "否"),
                 lset_cb(nid, "set", "admin_only_draw|" + ("否" if cfg.get("admin_only_draw") else "是"))),
             btn("🏷 活动标识", lset_cb(nid, "ask", "tag"))],
            [btn("🔙 返回", lset_cb(nid, "menu"))],
        ]
    else:
        jm = cfg.get("join_mode") or "点击按钮参与"
        dt = cfg.get("draw_trigger") or "满足人数开奖"
        rows = [
            [btn("👥 参与方式：" + jm, lset_cb(nid, "jm")),
             btn("⏰ 开奖条件：" + dt, lset_cb(nid, "dt"))],
            [btn("🎁 中奖名额：" + str(cfg.get("count") or 1), lset_cb(nid, "ask", "count")),
             btn("⚙️ 更多设置", lset_cb(nid, "more"))],
            [btn("✅ 立即发起抽奖", lset_cb(nid, "go")),
             btn("❌ 取消", lset_cb(nid, "cancel"))],
        ]
    return {"text": title + "\n" + body + ("\n\n" + prompt if prompt else ""),
            "markup": {"inline_keyboard": rows},
            "step": step, "cfg": cfg, "nid": nid}


def lset_launch(nid, cfg_raw, ctx, token):
    steps = []
    cfg = lottery_campaign_params(cfg_raw, ctx)
    chat_id = str(ctx.get("chat_id") or "")
    k = lottery_session_key(nid, chat_id, cfg["tag"])
    state = {"participants": [], "msg_counts": {}}
    if cfg["join_mode"] == "按名单参与":
        for nm, wt in lottery_entries(cfg["participants"], cfg["mode"] == "权重抽取"):
            state["participants"].append({"id": "", "name": nm, "w": wt, "n": 1})
    lset_del(lset_key(nid, chat_id, str(ctx.get("user_id") or "")))
    lot_session_save(k, chat_id=chat_id, node_id=nid, tag=cfg["tag"],
                     title=cfg["title"], status="open", draw_at=cfg["draw_at"],
                     target_count=cfg["target_count"], params=cfg, state=state)
    txt = lottery_desc_text(cfg, state, "open")
    kb = lottery_markup(cfg, nid)
    _lp_pm = cfg.get("parse_mode") if str(cfg.get("template") or "").strip() else ""
    notices = [{"text": txt, "kind": "lottery", "send": True, "markup": kb,
                "parse_mode": _lp_pm}]
    _admin_note = ""
    if cfg.get("admin_only_draw") and token:
        _admin_kb = lottery_markup(cfg, nid, admin=True, origin_chat=chat_id)
        _admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
        _admin_ids = [str(a.get("user_id")) for a in list_admins() if a.get("user_id")]
        for _aid in _admin_ids:
            try:
                _adm_payload = {"chat_id": _aid, "text": _admin_txt,
                                "reply_markup": _admin_kb}
                if _lp_pm:
                    _adm_payload["parse_mode"] = _lp_pm
                _adm_res = call_api(token, "sendMessage", _adm_payload)
                if not _adm_res.get("ok"):
                    print("[管理卡发送失败] %s %s" %
                          (_aid, _adm_res.get("error", "")), flush=True)
            except Exception as _ae:
                print("[管理卡发送异常] %s %s" % (_aid, _ae), flush=True)
        _admin_note = " · 管理卡已私发 %d 位管理员" % len(_admin_ids)
    sv = cfg["save_as"]
    ctx.setdefault("vars", {})[sv] = k
    ctx["vars"][sv + ".id"] = k
    ctx["vars"][sv + ".title"] = cfg["title"]
    ctx["vars"][sv + ".status"] = "open"
    ctx["vars"][sv + ".key"] = cfg["tag"]
    ctx[sv] = k
    steps.append({"node": "抽奖设置 · 发起", "type": "action.lottery_setup", "id": nid,
                  "status": "ok", "detail": "发起抽奖：" + cfg["title"] + " · " +
                  cfg["join_mode"] + " · " + cfg["draw_trigger"] + _admin_note})
    return steps, notices


def lottery_setup_handle_event(event, ctx=None):
    """抽奖设置向导事件拦截；返回 consumed_result，非向导事件返回 None。"""
    chat_id = str(event.get("chat_id") or "")
    uid = str(event.get("user_id") or "")
    name = str(event.get("first_name") or event.get("username") or "")
    if str(event.get("source") or "") in ("test", "sim") and not uid:
        uid = "sim:" + (name or "user")
    ev_type = str(event.get("type") or "")
    text = str(event.get("text") or "")
    cb = str(event.get("callback") or "")
    is_test = str(event.get("source") or "") in ("test", "sim")
    admins = set(str(a.get("user_id")) for a in list_admins() if a.get("user_id"))
    token = CONFIG.get("_token") or ""

    def _res(steps, notices, message="", tip="", alert=False):
        cards = [{"text": n["text"], "kind": n.get("kind", "text"),
                  "markup": n.get("markup", {}), "lottery": None}
                 for n in notices]
        if not tip:
            bad = any(s.get("status") in ("err", "blocked") for s in steps)
            tip = "⚠️ 操作失败，请重试" if bad else ("✅ 已处理" if ev_type == "callback" else "")
            alert = bad
        return {"ok": True, "matched": True, "steps": steps,
                "replies": [n["text"] for n in notices], "cards": cards,
                "menus": [], "message": message,
                "toast": tip[:190], "toast_alert": bool(alert)}

    def _panel_notice(panel):
        return {"text": panel["text"], "kind": "lottery", "send": True,
                "markup": panel["markup"]}

    if ev_type == "callback" and cb.startswith("lset:"):
        parts = cb.split(":", 3)
        if len(parts) < 3:
            return None
        nid, act = parts[1], parts[2]
        val = parts[3] if len(parts) >= 4 else ""
        k = lset_key(nid, chat_id, uid)
        row = lset_get(k)
        pnode_cfg = json_loads(row.get("cfg"), None) if row else None
        if not isinstance(pnode_cfg, dict):
            pnode_cfg = {}
            try:
                for _n in (CONFIG.get("graph") or {}).get("nodes", []):
                    if _n.get("id") == nid:
                        pnode_cfg = _n.get("params") or {}
                        break
            except Exception:
                pass
        admin_only = str(pnode_cfg.get("_admin_only_setup") or pnode_cfg.get("admin_only_setup") or "否") == "是"
        if admin_only and not is_test and uid not in admins:
            return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                          "status": "blocked", "detail": "非管理员设置被拦截"}],
                        [{"text": "⛔ 仅管理员可以设置抽奖活动。", "kind": "text", "send": True}],
                        tip="⛔ 仅管理员可以设置抽奖活动", alert=True)
        if not row:
            return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                          "status": "err", "detail": "设置会话已过期"}],
                        [{"text": "⚠️ 设置会话已过期，请重新发送 /抽奖 开始设置。",
                          "kind": "text", "send": True}],
                        tip="⚠️ 设置会话已过期，请重新发起", alert=True)
        if act == "cancel":
            lset_del(k)
            return _res([{"node": "抽奖设置 · 取消", "type": "action.lottery_setup", "id": nid,
                          "status": "ok", "detail": "已取消设置"}],
                        [{"text": "✅ 已取消本次抽奖设置。", "kind": "text", "send": True}],
                        tip="✅ 已取消本次抽奖设置")
        if act == "go":
            launch_ctx = dict(ctx or {})
            launch_ctx.update({"chat_id": chat_id, "user_id": uid, "first_name": name})
            launch_ctx.setdefault("vars", {})
            steps, notices = lset_launch(nid, pnode_cfg, launch_ctx, token)
            return _res(steps, notices, tip="🚀 抽奖活动已发起")
        if act == "menu":
            lset_save(k, step="menu", await_field="")
            return _res([], [_panel_notice(lset_panel(lset_get(k) or row))],
                        tip="✅ 已返回抽奖设置")
        if act in ("jm", "dt", "more"):
            lset_save(k, step=act, await_field="")
            return _res([], [_panel_notice(lset_panel(lset_get(k) or row))],
                        tip="✅ 已切换设置项")
        if act == "set" and "|" in val:
            field, _, newv = val.partition("|")
            if field in LSET_FIELDS:
                if field in ("admin_only_draw", "allow_rejoin"):
                    pnode_cfg[field] = newv == "是"
                else:
                    pnode_cfg[field] = newv[:600]
                if field == "draw_time":
                    pnode_cfg["draw_at"] = lottery_parse_time(newv)
                if field == "draw_trigger" and newv == "指定时间开奖" and not pnode_cfg.get("draw_at"):
                    pnode_cfg["draw_at"] = lottery_parse_time(pnode_cfg.get("draw_time") or "+30分钟")
                lset_save(k, cfg=pnode_cfg, step="menu", await_field="")
                tip = "✅ 已设置「" + LSET_FIELD_LABELS.get(field, field) + "」：" + newv[:60]
                return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                              "status": "ok", "detail": tip}],
                            [_panel_notice(lset_panel(lset_get(k) or row, tip))], tip=tip)
        if act == "ask" and val in LSET_ASK_FIELDS:
            hd, prompt, _, _ = LSET_ASK_FIELDS[val]
            lset_save(k, step="menu", await_field=val)
            return _res([], [{"text": "✍️ " + hd + "\n" + prompt + "\n（发送「取消」退出本次输入）",
                              "kind": "text", "send": True}], tip="✍️ 请发送新的" + hd)
        return _res([], [_panel_notice(lset_panel(row, "⚠️ 未识别的操作，请重新选择。"))],
                    tip="⚠️ 未识别的操作，请重新选择", alert=True)

    if ev_type in ("message", "edited_message") and chat_id and uid and text:
        row = lset_find_await(chat_id, uid)
        if not row:
            return None
        field = str(row.get("await_field") or "")
        if field not in LSET_ASK_FIELDS:
            return None
        nid = str(row.get("node_id") or "")
        k = row["k"]
        cfg = json_loads(row.get("cfg"), {}) or {}
        admin_only = str(cfg.get("_admin_only_setup") or "否") == "是"
        if admin_only and not is_test and uid not in admins:
            return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                          "status": "blocked", "detail": "非管理员输入被拦截"}],
                        [{"text": "⛔ 仅管理员可以设置抽奖活动。", "kind": "text", "send": True}])
        val = text.strip()
        if val in ("取消", "/cancel", "❌ 取消"):
            lset_save(k, await_field="", step="menu")
            return _res([], [_panel_notice(lset_panel(lset_get(k) or row, "已取消本次输入。"))])
        _, _, limit, kind = LSET_ASK_FIELDS[field]
        err = ""
        if kind == "int":
            try:
                n = int(float(val))
                if n < 1:
                    raise ValueError()
                val = str(min(n, 100000 if field != "count" else 100))
            except (ValueError, TypeError):
                err = "⚠️ 请输入 1 以上的整数，请重新发送："
        elif kind == "tag":
            val = lottery_tag_key(val)
        else:
            val = val[:limit]
        if err:
            return _res([], [{"text": err, "kind": "text", "send": True}])
        if field == "desc" and val in ("清空", "无", "none"):
            val = ""
        cfg[field] = val
        if field == "draw_time":
            cfg["draw_at"] = lottery_parse_time(val)
        if field == "title" and not val:
            cfg["title"] = "🎉 群抽奖活动"
        lset_save(k, cfg=cfg, await_field="", step="menu")
        tip = "✅ 已设置「" + LSET_FIELD_LABELS.get(field, field) + "」：" + (val[:60] or "（空）")
        return _res([{"node": "抽奖设置", "type": "action.lottery_setup", "id": nid,
                      "status": "ok", "detail": tip}],
                    [_panel_notice(lset_panel(lset_get(k) or row, tip))])
    return None


def json_loads(raw, default):
    if raw in (None, ""):
        return default
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return default


def split_media(raw, ctx, limit=30):
    parts, seen = [], set()
    for seg in re.split(r"[\r\n,，;；]+", render_vars(raw, ctx)):
        s = seg.strip()
        if s and s not in seen:
            seen.add(s)
            parts.append(s)
    return parts[:limit]


def button_url(val):
    """把按钮的值识别为跳转链接：网址 / t.me 群频道 / @用户名 / tg:// / mailto:。"""
    s = str(val or "").strip()
    if not s:
        return ""
    low = s.lower()
    for pre in ("url:", "url=", "link:", "link=", "链接:", "链接=", "网址:", "网址="):
        if low.startswith(pre):
            s = s[len(pre):].strip()
            low = s.lower()
            break
    if not s:
        return ""
    if low.startswith("@"):
        name = s[1:].strip()
        return ("https://t.me/" + name) if re.fullmatch(r"[A-Za-z0-9_]{3,64}", name) else ""
    if low.startswith(("http://", "https://", "tg://", "mailto:")):
        return s[:256]
    if low.startswith(("t.me/", "telegram.me/", "telegram.dog/")):
        return ("https://" + s)[:256]
    return ""


def parse_keyboard(raw, inline=True, layout="auto"):
    """多按钮 + 多种排列布局：每行一组（同组用逗号分隔）、| 或 ; 分行；
    layout 支持 auto / 每行 N 个 / 全部一行；值写成链接（https://、t.me/xx、@频道）时生成跳转按钮。"""
    rows = []
    for line in str(raw or "").replace("|", "\n").replace(";", "\n").replace("；", "\n").splitlines():
        line = line.strip()
        if not line:
            continue
        row = []
        for item in re.split(r"[,，]", line):
            item = item.strip()
            if not item:
                continue
            if ":" in item:
                label, cb = item.split(":", 1)
            elif "：" in item:
                label, cb = item.split("：", 1)
            else:
                label, cb = item, item
            label = label.strip()[:60]
            if not label:
                continue
            url = button_url(cb) if inline else ""
            cell = {"text": label}
            if url:
                cell["url"] = url
            elif inline:
                cell["callback_data"] = (cb.strip() or label)[:60]
            row.append(cell)
        if row:
            rows.append(row)
    if not rows:
        return {}
    lay = str(layout or "").strip()
    cells = [c for r in rows for c in r]
    if lay.startswith("全部") or lay.lower() in ("row", "single"):
        rows = [cells]
    else:
        m = re.search(r"(\d+)", lay)
        if m and int(m.group(1)) > 0 and lay.lower() not in ("auto", "自动"):
            n = int(m.group(1))
            rows = [cells[i:i + n] for i in range(0, len(cells), n)]
    return {"inline_keyboard": rows} if inline else {"keyboard": rows, "resize_keyboard": True}


MENU_SCOPE_MAP = {"": "", "所有聊天": "", "默认": "", "default": "",
                  "仅私聊": "all_private_chats", "all_private_chats": "all_private_chats",
                  "仅群聊": "all_group_chats", "all_group_chats": "all_group_chats",
                  "仅群管理员": "all_chat_administrators",
                  "all_chat_administrators": "all_chat_administrators"}
_MENU_ADMIN_TRUE = {"是", "管理员", "仅管理员", "管理员可用", "仅管理员使用", "管理员专用",
                    "admin", "admin_only", "true", "yes", "1", "y"}
_MENU_ADMIN_FALSE = {"否", "普通", "普通用户", "普通人", "所有人", "非管理员", "所有人可用",
                     "no", "false", "0", "n"}


def menu_admin_flag(v):
    s = str(v or "").strip().lower()
    if s in _MENU_ADMIN_TRUE:
        return True
    if s in _MENU_ADMIN_FALSE:
        return False
    return None


def parse_bot_commands(raw):
    """解析命令列表：推荐一行一条 /命令,说明,作用范围,是否管理员（兼容旧写法 /命令 说明）。"""
    out, seen = [], set()
    for line in str(raw or "").replace("\r", "").split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        cmd, desc, scope, admin_only = "", "", "", False
        if "," in line or "，" in line:
            parts = [x.strip() for x in re.split(r"[,，]", line)]
            m0 = re.fullmatch(r"/?([A-Za-z0-9_\-]+)", parts[0] or "")
            if not m0:
                continue
            cmd = m0.group(1)
            rest = parts[1:]
            if len(rest) >= 2 and rest[-1] and menu_admin_flag(rest[-1]) is not None:
                admin_only = bool(menu_admin_flag(rest[-1]))
                rest = rest[:-1]
            if len(rest) >= 2 and rest[-1] and rest[-1] in MENU_SCOPE_MAP:
                scope = rest[-1]
                rest = rest[:-1]
            if len(rest) >= 1:
                desc = "、".join([x for x in rest if x != ""])
        else:
            m = re.match(r"^\s*/?([A-Za-z0-9_\-]+)(?:\s*[:：|]\s*|\s+)(.*)$", line)
            if m:
                cmd, desc = m.group(1), (m.group(2) or "").strip().strip(":：| ")
            else:
                m2 = re.fullmatch(r"\s*/?([A-Za-z0-9_\-]+)\s*", line)
                if not m2:
                    continue
                cmd, desc = m2.group(1), ""
        cmd = cmd.lower()[:32]
        if not cmd or cmd in seen:
            continue
        seen.add(cmd)
        out.append({"command": cmd, "description": desc[:256],
                    "scope": scope, "scope_key": MENU_SCOPE_MAP.get(scope, "") if scope else "",
                    "admin_only": bool(admin_only)})
        if len(out) >= 100:
            break
    return out


def tg_bot_commands(cmds):
    """只保留 Telegram setMyCommands 接受的 command / description 字段。"""
    out = []
    for c in (cmds or []):
        if not isinstance(c, dict):
            continue
        name = str(c.get("command") or "").strip().lower()[:32]
        if not name:
            continue
        out.append({"command": name, "description": str(c.get("description") or "")[:256]})
    return out


def menu_command_rules(canvases):
    """汇总全部画布「菜单设置」卡片的命令权限规则与作用范围 / 是否管理员。"""
    rules = {}
    if isinstance(canvases, dict):
        canvases = [{"graph": canvases}]
    if not isinstance(canvases, list):
        return rules
    scope_labels = {"": "所有聊天", "all_private_chats": "仅私聊",
                    "all_group_chats": "仅群聊", "all_chat_administrators": "仅群管理员"}
    for c in canvases:
        g = c.get("graph") if isinstance(c, dict) else None
        nodes = g.get("nodes") if isinstance(g, dict) else None
        for n in (nodes or []):
            if not isinstance(n, dict) or n.get("type") != "action.setmenu":
                continue
            p = n.get("params") or {}
            card_scope = str(p.get("scope") or "").strip()
            for cmd in parse_bot_commands(p.get("commands")):
                eff = str(cmd.get("scope") or "").strip() or card_scope
                sk = MENU_SCOPE_MAP.get(eff, "") if eff else ""
                rules.setdefault("/" + cmd["command"], []).append({
                    "scope": scope_labels.get(sk, "所有聊天"), "scope_key": sk,
                    "admin_only": bool(cmd.get("admin_only"))})
    return rules


def menu_event_admin(event, ctx):
    admins = effective_admins({}, ctx)
    admins |= set(str(a.get("user_id")) for a in list_admins())
    uid = str(event.get("user_id") or "")
    return bool(admins) and uid in admins


def menu_rule_denied(rules, event, ctx, command):
    cmd = str(command or "").strip().lower()
    if cmd and not cmd.startswith("/"):
        cmd = "/" + cmd
    entries = rules.get(cmd) or []
    if not entries:
        return ""
    ct = str(event.get("chat_type") or "").strip().lower()
    reasons = []
    for r in entries:
        why = ""
        sc = str(r.get("scope_key") or "")
        if sc == "all_private_chats" and ct != "private":
            why = "该命令仅限私聊使用（当前为群聊）"
        elif sc == "all_group_chats" and ct in ("", "private"):
            why = "该命令仅在群聊 / 频道中可用（当前为私聊）"
        elif sc == "all_chat_administrators":
            if ct in ("", "private"):
                why = "该命令仅在群聊管理员中可用（当前为私聊）"
            elif not menu_event_admin(event, ctx):
                why = "该命令仅群管理员可用"
        if not why and r.get("admin_only") and not menu_event_admin(event, ctx):
            why = "该命令仅管理员可用"
        if not why:
            return ""
        reasons.append(why)
    return reasons[0] if reasons else ""


def parse_kv(raw):
    s = str(raw or "").strip()
    if not s:
        return {}
    if s.startswith("{"):
        obj = json_loads(s, None)
        if isinstance(obj, dict):
            return {str(k).strip(): "" if v is None else str(v)
                    for k, v in obj.items() if str(k).strip()}
        return {}
    out = {}
    for line in s.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            if k.strip():
                out[k.strip()] = v.strip()
    return out


def admin_ids(raw):
    out = set()
    for x in str(raw or "").replace("，", ",").split(","):
        x = x.strip()
        if x:
            out.add(x)
    return out


def effective_admins(params, ctx):
    """节点管理员 ID ∪ 当前机器人全局管理员账号（tgbot_admins 表）。"""
    admins = admin_ids(render_vars(str((params or {}).get("admin_ids") or ""), ctx))
    admins |= set(str(a.get("user_id")) for a in list_admins())
    return admins


def record_bot_chat(chat_id, title="", username="", chat_type="", status="",
                    is_member=True, added_by="", added_by_name=""):
    cid = str(chat_id or "").strip()[:80]
    if not cid:
        return
    now = time.time()
    try:
        with db() as c:
            old = c.execute("SELECT title, username, chat_type, status, added_by, added_by_name, added_at "
                            "FROM tgbot_bot_chats WHERE chat_id=?", (cid,)).fetchone()
            t = str(title or "").strip()[:160] or (str(old[0] or "") if old else "")
            un = str(username or "").strip()[:80] or (str(old[1] or "") if old else "")
            ct = str(chat_type or "").strip()[:30] or (str(old[2] or "") if old else "")
            st = str(status or "").strip()[:30] or (str(old[3] or "") if old else "member") or "member"
            ab = str(added_by or "").strip()[:80] or (str(old[4] or "") if old else "")
            abn = str(added_by_name or "").strip()[:80] or (str(old[5] or "") if old else "")
            at = float(old[6] or 0) if old else (now if is_member else 0)
            c.execute("INSERT OR REPLACE INTO tgbot_bot_chats VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (cid, t, un, ct, st, 1 if is_member else 0, ab, abn, at, now))
    except Exception:
        pass


def mark_bot_chat_left(chat_id, status="left"):
    try:
        with db() as c:
            c.execute("UPDATE tgbot_bot_chats SET is_member=0, status=?, updated_at=? WHERE chat_id=?",
                      (str(status or "left")[:30], time.time(), str(chat_id or "").strip()[:80]))
    except Exception:
        pass


def list_bot_chats(only_member=True, limit=50):
    out = []
    try:
        with db() as c:
            sql = "SELECT chat_id, title, username, chat_type, status, is_member, added_by, added_by_name, added_at, updated_at FROM tgbot_bot_chats"
            if only_member:
                sql += " WHERE is_member=1"
            sql += " ORDER BY added_at DESC, updated_at DESC LIMIT ?"
            for r in c.execute(sql, (int(limit),)).fetchall():
                out.append({"chat_id": r[0], "title": r[1], "username": r[2], "chat_type": r[3],
                            "status": r[4], "is_member": bool(r[5]), "added_by": r[6],
                            "added_by_name": r[7], "added_at": r[8], "updated_at": r[9]})
    except Exception:
        return []
    return out


def bot_chat_allowed(target):
    t = str(target or "").strip()
    if not t:
        return None
    try:
        with db() as c:
            if t.startswith("@") and not t.lstrip("-").isdigit():
                r = c.execute("SELECT chat_id, title, username, chat_type, status, is_member, added_by, "
                              "added_by_name, added_at, updated_at FROM tgbot_bot_chats "
                              "WHERE is_member=1 AND lower(username)=lower(?) LIMIT 1", (t[1:],)).fetchone()
            else:
                r = c.execute("SELECT chat_id, title, username, chat_type, status, is_member, added_by, "
                              "added_by_name, added_at, updated_at FROM tgbot_bot_chats "
                              "WHERE is_member=1 AND chat_id=? LIMIT 1", (t,)).fetchone()
        if not r:
            return None
        return {"chat_id": r[0], "title": r[1], "username": r[2], "chat_type": r[3],
                "status": r[4], "is_member": bool(r[5]), "added_by": r[6],
                "added_by_name": r[7], "added_at": r[8], "updated_at": r[9]}
    except Exception:
        return None


def sync_bot_chat(ev):
    if not isinstance(ev, dict):
        return
    upd = ev.get("update") if isinstance(ev.get("update"), dict) else {}
    et = str(ev.get("type") or "")
    if et == "my_chat_member":
        cm = upd.get("my_chat_member") or {}
        chat = cm.get("chat") if isinstance(cm.get("chat"), dict) else {}
        cid = str(chat.get("id") or ev.get("chat_id") or "")
        if not cid:
            return
        new_st = str(ev.get("new_status") or
                     ((cm.get("new_chat_member") or {}).get("status") if isinstance(cm, dict) else "") or "")
        change = str(ev.get("change") or "")
        if change in ("leave", "kicked") or new_st in ("left", "kicked"):
            mark_bot_chat_left(cid, "kicked" if change == "kicked" or new_st == "kicked" else "left")
            return
        record_bot_chat(cid, str(chat.get("title") or ""), str(chat.get("username") or ""),
                        str(chat.get("type") or ev.get("chat_type") or ""), new_st or "member", True,
                        str(ev.get("operator_id") or ""), str(ev.get("operator_name") or ""))
        return
    if et == "group_migrate":
        if ev.get("old_chat_id"):
            mark_bot_chat_left(ev.get("old_chat_id"), "migrated")
        if ev.get("new_chat_id"):
            record_bot_chat(ev.get("new_chat_id"), str(ev.get("new_title") or ""),
                            "", "supergroup", "member", True)
        return
    cid = str(ev.get("chat_id") or "")
    ct = str(ev.get("chat_type") or "")
    chat = {}
    for key in ("message", "edited_message", "channel_post", "edited_channel_post",
                "callback_query", "chat_join_request", "chat_member", "chat_change", "forum_topic"):
        obj = upd.get(key)
        if isinstance(obj, dict):
            c = obj.get("chat")
            if not isinstance(c, dict) and key == "callback_query":
                m = obj.get("message") or {}
                c = m.get("chat") if isinstance(m, dict) else None
            if isinstance(c, dict):
                chat = c
                break
    if chat:
        cid = cid or str(chat.get("id") or "")
        ct = ct or str(chat.get("type") or "")
    if cid and ct in ("group", "supergroup", "channel"):
        record_bot_chat(cid, str(chat.get("title") or ""), str(chat.get("username") or ""),
                        ct, "", True)


def group_target_ok(chat):
    if bot_chat_allowed(chat):
        return True, ""
    target = str(chat or "").strip() or "（空）"
    return False, "仅可操作已将机器人拉入的群组 / 频道（%s 不在机器人所在的群组 / 频道列表中）" % target


def group_admins(chat, params, ctx):
    admins = effective_admins(params, ctx)
    rec = bot_chat_allowed(chat)
    if rec and str(rec.get("added_by") or "").strip():
        admins.add(str(rec["added_by"]).strip())
    return admins


def _sa_chat_perm_state(perm):
    if not isinstance(perm, dict) or "can_send_messages" not in perm:
        return "未知"
    if perm.get("can_send_messages") is False:
        return "已开启全员禁言（普通成员不可发言）"
    blocked = [k for k in ("can_send_photos", "can_send_videos", "can_send_documents",
                           "can_send_polls", "can_send_other_messages")
               if perm.get(k) is False]
    if perm.get("can_add_web_page_previews") is False:
        blocked.append("can_add_web_page_previews")
    if blocked:
        if len(blocked) >= 5:
            return "仅允许文字消息（媒体 / 链接 / 投票等已关闭）"
        return "未开启全员禁言（部分媒体 / 链接 / 投票受限）"
    return "未开启全员禁言（允许正常发言）"


def _sa_chat_info_text(chat, info, cnt=None):
    c = info if isinstance(info, dict) else {}
    type_lbl = {"group": "群组", "supergroup": "超级群", "channel": "频道",
                "private": "私聊"}.get(str(c.get("type") or ""), str(c.get("type") or "会话"))
    title = str(c.get("title") or c.get("first_name") or c.get("username") or chat)
    pm = c.get("pinned_message") if isinstance(c.get("pinned_message"), dict) else None
    pinned = "（无）"
    if pm:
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
        pinned = "#%s%s" % (str(pm.get("message_id") or ""),
                            (" " + ptext[:120]) if ptext else "")
    lines = [
        "群 / 频道 %s：%s（%s）" % (chat, title, type_lbl),
        "成员数：%s" % (cnt if cnt is not None and cnt != "" else "未知"),
        "简介：" + (str(c.get("description") or "") or "（无）"),
        "邀请链接：" + (str(c.get("invite_link") or "") or "（无）"),
        "置顶消息：" + pinned,
        "默认发言权限：" + _sa_chat_perm_state(c.get("permissions")),
    ]
    return "\n".join(lines)[:MAX_TEXT]


def _sa_chat_sync_text(chat, info, bot_role=""):
    info = info if isinstance(info, dict) else {}
    muted_txt = _sa_chat_perm_state(info.get("permissions"))
    lines = [
        "🔄 群设置已同步（群 %s）" % chat,
        "名称：" + str(info.get("title") or info.get("username") or chat),
        "简介：" + (str(info.get("description") or "") or "（无）"),
        "邀请链接：" + (str(info.get("invite_link") or "") or "（无）"),
        "默认发言权限：" + muted_txt,
        "机器人身份：" + (bot_role or "未知"),
    ]
    return "\n".join(lines)[:MAX_TEXT]


INPUT_TTL = 600


def input_key(chat_id, user_id):
    return "%s|%s" % (str(chat_id or "").strip()[:80], str(user_id or "").strip()[:80])


def input_save(chat_id, user_id, node_id, next_node, var_name, snapshot, vars_map):
    try:
        with db() as c:
            c.execute("INSERT OR REPLACE INTO tgbot_input_pending VALUES (?,?,?,?,?,?,?,?,?)",
                      (input_key(chat_id, user_id), str(chat_id or "")[:80], str(user_id or "")[:80],
                       str(node_id or "")[:80], str(next_node or "")[:80], str(var_name or "input")[:60],
                       json.dumps(snapshot or {}, ensure_ascii=False)[:20000],
                       json.dumps(vars_map or {}, ensure_ascii=False)[:20000], time.time()))
        return True
    except Exception:
        return False


def input_get(chat_id, user_id):
    try:
        with db() as c:
            row = c.execute("SELECT node_id, next_node, var_name, ctx_json, vars_json, created_at "
                            "FROM tgbot_input_pending WHERE chat_key=?",
                            (input_key(chat_id, user_id),)).fetchone()
        if not row:
            return None
        if time.time() - float(row[5] or 0) > INPUT_TTL:
            input_del(chat_id, user_id)
            return None
        try:
            snap = json.loads(row[3] or "{}")
        except (ValueError, TypeError):
            snap = {}
        try:
            vmap = json.loads(row[4] or "{}")
        except (ValueError, TypeError):
            vmap = {}
        return {"node_id": row[0], "next_node": row[1], "var_name": row[2] or "input",
                "ctx": snap if isinstance(snap, dict) else {},
                "vars": vmap if isinstance(vmap, dict) else {}, "created_at": row[5]}
    except Exception:
        return None


def input_del(chat_id, user_id):
    try:
        with db() as c:
            c.execute("DELETE FROM tgbot_input_pending WHERE chat_key=?", (input_key(chat_id, user_id),))
    except Exception:
        pass


def fhash(s):
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:8]


def fmt_size(n):
    f = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return ("%d" % f if unit == "B" else "%.1f" % f) + unit
        f /= 1024.0
    return "?"


def scan_dir(dp, exts=None):
    if not dp:
        return [], "未填写媒体目录"
    if not os.path.isdir(dp):
        return [], "目录不存在或不可读：" + dp
    out = []
    try:
        for name in sorted(os.listdir(dp)):
            fp = os.path.join(dp, name)
            if not os.path.isfile(fp):
                continue
            if exts is not None and os.path.splitext(name)[1].lower() not in exts:
                continue
            try:
                size = os.path.getsize(fp)
            except OSError:
                size = 0
            out.append((name, fp, size))
    except OSError as e:
        return [], "读取目录失败：" + str(e)
    return out, ""


def http_json(url, method, headers, body):
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return ""
    hdrs = dict(headers or {})
    data = body.encode("utf-8") if body and method != "GET" else None
    if data and not any(k.lower() == "content-type" for k in hdrs):
        hdrs["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, method=method or "GET", headers=hdrs)
    with opener().open(req, timeout=12) as resp:
        return resp.read().decode("utf-8", "replace")[:4000]


def ai_reply(p, ctx):
    prompt = render_vars(p.get("prompt", ""), ctx)
    api_key = str(p.get("api_key") or "").strip()
    api_base = (p.get("api_base") or "https://api.openai.com/v1").strip().rstrip("/")
    model = (p.get("model") or "gpt-4o-mini").strip()
    if not api_key or not api_base:
        return prompt or "AI 节点尚未配置 API Key / 模型。"
    payload = {"model": model, "messages": [
        {"role": "system", "content": prompt or "你是一个简洁友好的助手。"},
        {"role": "user", "content": str(ctx.get("text") or "")}]}
    raw = http_json(api_base + "/chat/completions", "POST",
                    {"Authorization": "Bearer " + api_key},
                    json.dumps(payload, ensure_ascii=False))
    try:
        return str(json.loads(raw)["choices"][0]["message"]["content"])[:MAX_TEXT]
    except (ValueError, KeyError, IndexError, TypeError):
        return "AI 接口返回异常，请检查接口地址与密钥配置"


# ---------------------------------------------------------------------------
# 触发器匹配 / 权限 / 条件
# ---------------------------------------------------------------------------

def cb_values(raw):
    """按钮回调触发器支持多个回调值：换行 / 逗号 / 竖线 / 分号分隔。"""
    return [s.strip() for s in re.split(r"[\r\n,，;；|]+", str(raw or "")) if s.strip()]

def cb_dynamic_vars(cb):
    """从 callback_data 提取动态参数：如 del:123 -> cb_key=del, cb_arg=123, cb_p1=123。"""
    out = {"cb_key": "", "cb_arg": "", "cb_p1": "", "cb_p2": "", "cb_p3": ""}
    s = str(cb or "").strip()
    if not s:
        return out
    parts = [x.strip() for x in re.split(r"[:|#\s]+", s) if x.strip()]
    if parts:
        out["cb_key"] = parts[0]
        out["cb_arg"] = s[len(parts[0]):].lstrip(":|# \t")
        for i in range(1, 4):
            out["cb_p%d" % i] = parts[i] if len(parts) > i else ""
    return out

def match_callback(node, event):
    """按钮回调匹配：多值任一命中即可；返回 (是否命中, 正则捕获变量)。"""
    if event.get("type") != "callback":
        return False, {}
    p = node.get("params") or {}
    pats = cb_values(p.get("callback"))
    if not pats:
        return True, {}
    got = str(event.get("callback") or "")
    mode = str(p.get("mode") or "exact").strip().lower()
    for pat in pats:
        if mode == "starts":
            if got.startswith(pat):
                return True, {}
        elif mode == "contains":
            if pat.lower() in got.lower():
                return True, {}
        elif mode == "regex":
            try:
                m = re.search(pat, got)
            except re.error:
                continue
            if m:
                g = m.groups()
                return True, {"cb_m1": str(g[0] or "") if len(g) > 0 else "",
                              "cb_m2": str(g[1] or "") if len(g) > 1 else "",
                              "cb_m3": str(g[2] or "") if len(g) > 2 else ""}
        else:
            if got == pat:
                return True, {}
    return False, {}

MEMBER_CHANGE_LABELS = {
    "join": "加入群组", "leave": "退出群组", "kicked": "被移出群组",
    "promote": "设为管理员", "demote": "取消管理员",
    "restrict": "被禁言", "unrestrict": "解除禁言", "other": "状态变更",
}
CHANGE_ALIASES = {
    "trigger.chat_member": {
        "join": "join", "加入群组": "join", "入群": "join",
        "leave": "leave", "退出群组": "leave", "退群": "leave",
        "kicked": "kicked", "被移出群组": "kicked", "被移出群聊": "kicked", "被踢": "kicked",
        "promote": "promote", "设为管理员": "promote",
        "demote": "demote", "取消管理员": "demote",
        "restrict": "restrict", "被禁言": "restrict", "禁言": "restrict",
        "unrestrict": "unrestrict", "解除禁言": "unrestrict",
        "other": "other", "其他变动": "other",
    },
    "trigger.my_chat_member": {
        "join": "join", "机器人被加入": "join", "被加入": "join",
        "leave": "leave", "机器人退出群组": "leave",
        "kicked": "kicked", "机器人被移出": "kicked",
        "promote": "promote", "机器人被设为管理员": "promote",
        "demote": "demote", "机器人被取消管理员": "demote",
        "restrict": "restrict", "机器人被禁言": "restrict",
        "unrestrict": "unrestrict", "机器人被解除禁言": "unrestrict",
        "other": "other", "其他变动": "other",
    },
    "trigger.chat_change": {
        "title": "title", "群名称变更": "title",
        "photo": "photo", "群头像变更": "photo",
        "photo_delete": "photo_delete", "群头像删除": "photo_delete",
    },
    "trigger.video_chat": {
        "started": "started", "聊天开始": "started",
        "ended": "ended", "聊天结束": "ended",
        "scheduled": "scheduled", "聊天预约": "scheduled",
        "invited": "invited", "邀请成员": "invited",
    },
    "trigger.forum_topic": {
        "created": "created", "话题创建": "created",
        "edited": "edited", "话题编辑": "edited",
        "closed": "closed", "话题关闭": "closed",
        "reopened": "reopened", "话题重开": "reopened",
        "hidden": "hidden", "话题隐藏": "hidden",
        "unhidden": "unhidden", "话题显示": "unhidden",
    },
    "trigger.message_reaction": {
        "added": "added", "添加表情": "added",
        "removed": "removed", "移除表情": "removed",
        "changed": "changed", "表情变更": "changed",
        "other": "other", "其他变动": "other",
    },
    "trigger.business_connection": {
        "enabled": "enabled", "已连接": "enabled",
        "disabled": "disabled", "已断开": "disabled",
        "other": "other", "其他变动": "other",
    },
}
ANY_CHANGE_VALUES = ("", "any", "all", "任意变动", "任意变更", "任意事件", "全部", "不限")


def chat_filter_match(raw, event):
    s = str(raw or "").strip()
    if not s:
        return True
    cid = str(event.get("chat_id") or "").strip()
    if not cid:
        return False
    for part in re.split(r"[\s,，;；]+", s):
        if part and part == cid:
            return True
    return False


def change_filter_match(node_type, raw, event):
    want = str(raw or "").strip()
    if want in ANY_CHANGE_VALUES or not want:
        return True
    aliases = CHANGE_ALIASES.get(node_type) or {}
    w = aliases.get(want, want.lower())
    got = str(event.get("change") or "").strip()
    g = aliases.get(got, got.lower())
    return bool(g) and w == g


def member_change_code(old, new):
    old = old if isinstance(old, dict) else {}
    new = new if isinstance(new, dict) else {}
    ost = str(old.get("status") or "left")
    nst = str(new.get("status") or "left")
    if ost in ("left", "kicked") and nst in ("member", "restricted", "administrator", "creator"):
        return "join"
    if nst == "kicked":
        return "kicked"
    if nst == "left":
        return "leave"
    if nst in ("administrator", "creator") and ost not in ("administrator", "creator"):
        return "promote"
    if nst == "restricted":
        if ost == "restricted":
            old_ok = bool(old.get("can_send_messages", True))
            new_ok = bool(new.get("can_send_messages", False))
            if new_ok and not old_ok:
                return "unrestrict"
        return "restrict"
    if ost == "restricted":
        return "unrestrict"
    if ost in ("administrator", "creator") and nst not in ("administrator", "creator"):
        return "demote"
    return "other"


def member_change_event(upd, key, ev_type):
    cm = upd.get(key) or {}
    old = cm.get("old_chat_member") or {}
    new = cm.get("new_chat_member") or {}
    chat = cm.get("chat") or {}
    member = new.get("user") or old.get("user") or (upd.get("from") or {})
    actor = cm.get("from") or upd.get("from") or {}
    change = member_change_code(old, new)
    label = MEMBER_CHANGE_LABELS.get(change, "状态变更")
    nm = str(member.get("first_name") or member.get("last_name") or member.get("username") or "").strip()
    if ev_type == "my_chat_member":
        text = "机器人状态：" + label
        nm = nm or str(chat.get("title") or "机器人")
    else:
        text = "成员变动：" + (nm + " " if nm else "") + label
    return {
        "type": ev_type, "source": "telegram",
        "chat_id": str(chat.get("id") or ""), "chat_type": str(chat.get("type") or ""),
        "message_id": "", "user_id": str(member.get("id") or ""),
        "first_name": nm, "username": str(member.get("username") or ""),
        "command": "", "args": "", "text": text,
        "media_type": "", "file_id": "", "file_name": "", "caption": "",
        "member_names": nm, "change": change, "change_label": label,
        "old_status": str(old.get("status") or ""), "new_status": str(new.get("status") or ""),
        "operator_id": str(actor.get("id") or ""),
        "operator_name": str(actor.get("first_name") or actor.get("username") or ""),
        "old_chat_id": "", "new_chat_id": "", "new_title": "",
        "pinned_text": "", "pinned_message_id": "", "topic_name": "",
        "update": upd,
    }


def keyword_filter_match(p, text):
    mode = str(p.get("mode") or "all")
    kw = str(p.get("keyword") or "").strip()
    if mode == "all" or not kw:
        return mode == "all"
    if mode == "contains":
        return kw.lower() in text.lower()
    if mode == "starts":
        return text.lower().startswith(kw.lower())
    if mode == "regex":
        try:
            return bool(re.search(kw, text, re.I))
        except re.error:
            return False
    return False


def match_trigger(node, event):
    t = node["type"]
    p = node.get("params") or {}
    if t == "trigger.command":
        cmd = str(p.get("command") or "").strip().lower()
        if not cmd:
            return True
        got = str(event.get("command") or "").strip().lower()
        return got == cmd if p.get("match", "exact") == "exact" else got.startswith(cmd)
    if t == "trigger.message":
        if event.get("source") == "webhook":
            return False
        mode = p.get("mode") or "all"
        kw = str(p.get("keyword") or "").strip()
        text = str(event.get("text") or "")
        if mode == "all" or not kw:
            return mode == "all"
        if mode == "contains":
            return kw.lower() in text.lower()
        if mode == "starts":
            return text.lower().startswith(kw.lower())
        if mode == "regex":
            try:
                return bool(re.search(kw, text, re.I))
            except re.error:
                return False
        return False
    if t == "trigger.callback":
        return match_callback(node, event)[0]
    if t == "trigger.webhook":
        return event.get("source") == "webhook"
    if t == "trigger.media":
        want = str(p.get("media_type") or "any").strip().lower()
        got = str(event.get("media_type") or "").strip().lower()
        if not got or (want != "any" and want != got):
            return False
        kw = str(p.get("keyword") or "").strip().lower()
        if not kw:
            return True
        hay = " ".join([str(event.get("file_name") or ""), str(event.get("caption") or ""),
                        str(event.get("text") or "")]).lower()
        return kw in hay
    if t == "trigger.newmember":
        return event.get("type") == "newmember" and chat_filter_match(p.get("chat_filter"), event)
    if t == "trigger.join_request":
        if event.get("type") != "join_request":
            return False
        return chat_filter_match(p.get("chat_filter"), event)
    if t == "trigger.left_member":
        return event.get("type") == "left_member" and chat_filter_match(p.get("chat_filter"), event)
    if t in ("trigger.chat_member", "trigger.my_chat_member", "trigger.chat_change",
             "trigger.video_chat", "trigger.forum_topic"):
        if event.get("type") != t[len("trigger."):]:
            return False
        if not chat_filter_match(p.get("chat_filter"), event):
            return False
        return change_filter_match(t, p.get("change"), event)
    if t == "trigger.pinned_message":
        return event.get("type") == "pinned_message" and chat_filter_match(p.get("chat_filter"), event)
    if t == "trigger.group_migrate":
        return event.get("type") == "group_migrate"
    if t == "trigger.inline_query":
        if event.get("type") != "inline_query":
            return False
        mode = str(p.get("mode") or "all")
        kw = str(p.get("keyword") or "").strip()
        text = str(event.get("query") or event.get("text") or "")
        if mode == "all" or not kw:
            return mode == "all"
        if mode == "contains":
            return kw.lower() in text.lower()
        if mode == "starts":
            return text.lower().startswith(kw.lower())
        if mode == "regex":
            try:
                return bool(re.search(kw, text, re.I))
            except re.error:
                return False
        return False
    if t == "trigger.chosen_inline_result":
        if event.get("type") != "chosen_inline_result":
            return False
        rid = str(p.get("result_id") or "").strip()
        return (not rid) or rid == str(event.get("result_id") or "")
    if t == "trigger.poll_answer":
        if event.get("type") != "poll_answer":
            return False
        raw = str(p.get("poll_id") or "").strip()
        if not raw:
            return True
        pid = str(event.get("poll_id") or "")
        for part in re.split(r"[\s,，;；]+", raw):
            if part and part == pid:
                return True
        return False
    if t == "trigger.message_reaction":
        if event.get("type") != "message_reaction":
            return False
        if not chat_filter_match(p.get("chat_filter"), event):
            return False
        if not change_filter_match(t, p.get("change"), event):
            return False
        emoji = str(p.get("emoji") or "").strip()
        return (not emoji) or emoji in str(event.get("emojis") or "")
    if t == "trigger.web_app_data":
        if event.get("type") != "web_app_data":
            return False
        kw = str(p.get("keyword") or "").strip().lower()
        return (not kw) or kw in str(event.get("web_app_data") or "").lower()
    if t in ("trigger.users_shared", "trigger.chat_shared",
             "trigger.pre_checkout_query", "trigger.shipping_query",
             "trigger.purchased_paid_media", "trigger.chat_boost",
             "trigger.removed_chat_boost", "trigger.deleted_business_messages"):
        return event.get("type") == t[len("trigger."):]
    if t in ("trigger.business_message", "trigger.edited_business_message"):
        if event.get("type") != t[len("trigger."):]:
            return False
        return keyword_filter_match(p, str(event.get("text") or ""))
    if t == "trigger.business_connection":
        if event.get("type") != "business_connection":
            return False
        return change_filter_match(t, p.get("change"), event)
    if t == "trigger.message_reaction_count":
        if event.get("type") != "message_reaction_count":
            return False
        if not chat_filter_match(p.get("chat_filter"), event):
            return False
        emoji = str(p.get("emoji") or "").strip()
        return (not emoji) or emoji in str(event.get("emojis") or "")
    if t == "trigger.poll":
        if event.get("type") != "poll":
            return False
        raw = str(p.get("poll_id") or "").strip()
        if not raw:
            return True
        pid = str(event.get("poll_id") or "")
        return any(part and part == pid for part in re.split(r"[\s,，;；]+", raw))
    if t in ("trigger.channel_post", "trigger.edited_message", "trigger.edited_channel_post"):
        want_type = {"trigger.channel_post": "channel_post",
                     "trigger.edited_message": "edited_message",
                     "trigger.edited_channel_post": "edited_channel_post"}[t]
        if event.get("type") != want_type:
            return False
        return keyword_filter_match(p, str(event.get("text") or ""))
    return False


def trigger_denied(node, event, ctx):
    p = node.get("params") or {}
    roles = str(p.get("allowed_roles") or "所有人").strip()
    chats = str(p.get("allowed_chats") or "全部").strip()
    if roles == "所有人" and chats == "全部":
        return ""
    ct = str(event.get("chat_type") or "").strip().lower()
    if chats == "仅私聊" and ct != "private":
        return "该命令仅限私聊使用（当前为群聊）"
    if chats == "仅群聊" and ct in ("", "private"):
        return "该命令仅在群聊 / 频道中可用（当前为私聊）"
    if roles in ("仅管理员", "仅普通用户"):
        admins = effective_admins(p, ctx)
        uid = str(event.get("user_id") or "")
        is_admin = bool(admins) and uid in admins
        if roles == "仅管理员" and not is_admin:
            return "该命令仅管理员可用"
        if roles == "仅普通用户" and is_admin:
            return "该命令仅普通用户可用（当前用户是管理员）"
    return ""


def to_float(v):
    try:
        s = str(v).strip()
        if not s:
            return None
        return float(s)
    except (ValueError, TypeError):
        return None


COND_OP_ALIASES = {
    "包含": "contains", "不包含": "not_contains",
    "等于": "equals", "不等于": "not_equals",
    "开头": "starts", "结尾": "ends", "正则": "regex",
    "非空": "nonempty", "为空": "empty",
    "大于": "gt", "大于等于": "gte", ">=": "gte",
    "小于": "lt", "小于等于": "lte", "<=": "lte",
}


def cond_eval(val, op, target):
    v = str(val if val is not None else "")
    t = str(target if target is not None else "")
    op = COND_OP_ALIASES.get(str(op or "").strip(), str(op or "").strip() or "contains")
    if op == "nonempty":
        return bool(v.strip())
    if op == "empty":
        return not v.strip()
    if op == "equals":
        return v.strip().lower() == t.strip().lower()
    if op == "not_equals":
        return v.strip().lower() != t.strip().lower()
    if op == "starts":
        return v.lower().startswith(t.lower())
    if op == "ends":
        return v.lower().endswith(t.lower())
    if op == "regex":
        try:
            return bool(re.search(t, v, re.I))
        except re.error:
            return False
    if op in ("gt", "gte", "lt", "lte"):
        a, b = to_float(v), to_float(t)
        if a is None or b is None:
            return False
        if op == "gt":
            return a > b
        if op == "gte":
            return a >= b
        if op == "lt":
            return a < b
        return a <= b
    if op == "not_contains":
        return t.lower() not in v.lower()
    return t.lower() in v.lower()


def field_value(field, ctx):
    f = str(field or "").strip()
    if f.startswith("vars.") or f.startswith("vars:"):
        v = (ctx.get("vars") or {}).get(f[5:], "")
    elif f == "vars":
        v = ""
    else:
        v = ctx.get(f, "")
    if v is None:
        return ""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def cond_true(node, ctx):
    p = node.get("params") or {}
    field = p.get("field") or "text"
    if field == "vars":
        val = str((ctx.get("vars") or {}).get(p.get("var_name") or "", ""))
    else:
        val = field_value(field, ctx)
    op = p.get("op") or "contains"
    target = render_vars(p.get("value", ""), ctx)
    return cond_eval(val, op, target)


def combo_true(node, ctx):
    p = node.get("params") or {}
    mode = str(p.get("logic") or "全部满足（且）")
    results = []
    for raw in str(p.get("conditions") or "").replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
        parts = [x.strip() for x in re.split(r"[|｜]", line)]
        fld = parts[0] if parts else ""
        if not fld:
            continue
        op = parts[1] if len(parts) > 1 and parts[1] else "nonempty"
        target = render_vars(parts[2] if len(parts) > 2 else "", ctx)
        results.append(cond_eval(field_value(fld, ctx), op, target))
    if not results:
        return False
    if mode.startswith("任一") or mode in ("or", "any"):
        return any(results)
    if mode.startswith("全部不") or mode in ("not", "none"):
        return not any(results)
    return all(results)


# ---------------------------------------------------------------------------
# 自接管节点（媒体导航 / 视频管理 / 频道管理）
# ---------------------------------------------------------------------------

def media_nav_run(node, event, ctx, token, add_reply, step):
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "mnav:" + nid + ":"
    dp = render_vars(p.get("dir_path", ""), ctx).strip()
    mode = p.get("mode") or "按子目录分类"
    try:
        per_page = max(1, min(int(float(p.get("per_page") or 8) or 8), 30))
    except (ValueError, TypeError):
        per_page = 8
    title = render_vars(p.get("title", ""), ctx) or "🎬 媒体导航"
    kind = p.get("send_kind") or "发送视频"
    caption_tpl = str(p.get("caption") or "")
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""

    if not dp:
        step["status"] = "err"; step["detail"] = "未填写媒体根目录"; return
    if not os.path.isdir(dp):
        step["status"] = "err"; step["detail"] = "目录不存在：" + dp; return

    cats = []
    if mode == "按子目录分类":
        try:
            subs = sorted(d for d in os.listdir(dp)
                          if os.path.isdir(os.path.join(dp, d)) and not d.startswith("."))
        except OSError as e:
            step["status"] = "err"; step["detail"] = "读取目录失败：" + str(e); return
        for d in subs:
            items, _e = scan_dir(os.path.join(dp, d))
            if items:
                cats.append((d, items))
        root_items, _e = scan_dir(dp)
        if root_items:
            cats.append(("（根目录）", root_items))
    elif mode == "按扩展名分类":
        items, err = scan_dir(dp)
        if err:
            step["status"] = "err"; step["detail"] = err; return
        groups = {}
        for name, fp, size in items:
            groups.setdefault(os.path.splitext(name)[1].lower().lstrip(".") or "无扩展名",
                              []).append((name, fp, size))
        cats = [(k, groups[k]) for k in sorted(groups)]
    else:
        items, err = scan_dir(dp)
        if err:
            step["status"] = "err"; step["detail"] = err; return
        cats = [("", items)]

    def cat_by_hash(h):
        for cname, items in cats:
            if fhash(cname) == h:
                return (cname, items)
        return None

    def items_kb(cat_name, items, page):
        rows = []
        gseg = ("g:" + fhash(cat_name) + ":") if cat_name else "g::"
        for name, fp, size in items[page * per_page:(page + 1) * per_page]:
            rows.append([btn(name[:40], prefix + "s:" + fhash(fp))])
        total_pages = tg_pages(len(items), per_page)
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(btn("◀ 上一页", prefix + gseg + str(page - 1)))
            nav.append(btn("%d / %d 页" % (page + 1, total_pages), prefix + "noop"))
            if page < total_pages - 1:
                nav.append(btn("下一页 ▶", prefix + gseg + str(page + 1)))
        if cat_name:
            nav.append(btn("⬅ 分类", prefix + "root"))
        if nav:
            rows.append(nav)
        return {"inline_keyboard": rows}

    def cats_kb():
        rows, row = [], []
        for cname, items in cats:
            row.append(btn("%s（%d）" % (cname[:24], len(items)), prefix + "g:" + fhash(cname) + ":0"))
            if len(row) == 2:
                rows.append(row); row = []
        if row:
            rows.append(row)
        return {"inline_keyboard": rows}

    tpl_nv, pm_nv = tpl_by_mode(p, "template")
    use_tpl_nv = bool(tpl_nv.strip())

    def nav_vals(items, page, cname, view):
        total_pages = tg_pages(len(items), per_page)
        chunk = items[page * per_page:(page + 1) * per_page]
        item_lines = ["• %s（%s）" % (nm2, fmt_size(sz2)) for nm2, _fp2, sz2 in chunk]
        return {"title": title, "mode": mode, "view": view, "category": cname or "",
                "total": str(len(items)), "count": str(len(chunk)),
                "page": str(page + 1), "pages": str(total_pages),
                "list": "\n".join(item_lines),
                "names": "、".join(nm2 for nm2, _fp2, _sz2 in chunk)}

    def send_file(name, fp, size):
        field, method = {"发送视频": ("video", "sendVideo"),
                         "发送图片": ("photo", "sendPhoto"),
                         "发送文件": ("document", "sendDocument")}.get(kind, ("video", "sendVideo"))
        wctx = dict(ctx); wctx["file_name"] = name; wctx["file_size"] = fmt_size(size)
        caption = render_vars(caption_tpl, wctx) if caption_tpl else ""
        step["detail"] = "%s：%s（%s）" % (kind, name, fmt_size(size))
        add_reply(caption or ("%s %s（%s）" % ({"video": "📹", "photo": "🖼",
                 "document": "📎"}.get(field, "📎"), name, fmt_size(size))),
                 {"video": "video", "photo": "photo", "document": "document"}.get(field, "document"), fp)
        err = send_local_file(token, field, method, fp, ctx.get("chat_id", ""), caption)
        if err:
            step["status"] = "err"; step["detail"] = err

    if rest == "" or rest == "root":
        if len(cats) <= 1:
            cname, items = cats[0] if cats else ("", [])
            txt_nv = title + "\n共 %d 个文件" % len(items)
            if use_tpl_nv:
                txt_nv = render_vars(apply_tpl(tpl_nv, nav_vals(items, 0, cname, "文件列表")), ctx)
            add_reply(txt_nv, markup=items_kb(cname, items, 0), send=True,
                      parse_mode=pm_nv if use_tpl_nv else "")
            step["detail"] = "媒体导航（%s）：%d 个文件" % (mode, len(items))
            return
        txt_nv = title + "\n选择分类浏览（共 %d 个分类）" % len(cats)
        if use_tpl_nv:
            txt_nv = render_vars(apply_tpl(tpl_nv, {
                "title": title, "mode": mode, "view": "分类总览", "category": "",
                "total": str(len(cats)), "count": str(len(cats)), "page": "1", "pages": "1",
                "list": "\n".join("• %s（%d）" % (c2, len(it2)) for c2, it2 in cats),
                "names": "、".join(c2 for c2, _it2 in cats),
            }), ctx)
        add_reply(txt_nv, markup=cats_kb(), send=True,
                  parse_mode=pm_nv if use_tpl_nv else "")
        step["detail"] = "媒体导航：%d 个分类" % len(cats)
        return
    if rest == "noop":
        step["detail"] = "页码提示（无操作）"; return
    if rest.startswith("g:"):
        seg = rest[2:].split(":")
        try:
            page = max(0, int(seg[1] if len(seg) > 1 else "0" or 0))
        except ValueError:
            page = 0
        hit = cat_by_hash(seg[0])
        if not hit:
            step["status"] = "err"; step["detail"] = "分类不存在（目录可能已变化）"
            add_reply("⚠️ 分类已失效，请重新发送导航命令查看", send=True)
            return
        cname, items = hit
        total_pages = tg_pages(len(items), per_page)
        page = min(page, total_pages - 1)
        txt_nv = "%s · %s\n共 %d 个文件 · 第 %d/%d 页" % (
            title, cname or "全部", len(items), page + 1, total_pages)
        if use_tpl_nv:
            txt_nv = render_vars(apply_tpl(tpl_nv, nav_vals(items, page, cname or "全部", "文件列表")), ctx)
        add_reply(txt_nv, markup=items_kb(cname, items, page), send=True,
                  parse_mode=pm_nv if use_tpl_nv else "")
        step["detail"] = "媒体导航「%s」第 %d/%d 页" % (cname or "全部", page + 1, total_pages)
        return
    if rest.startswith("s:"):
        fh = rest[2:]
        target = None
        for cname, items in cats:
            for name, fp, size in items:
                if fhash(fp) == fh:
                    target = (name, fp, size); break
            if target:
                break
        if not target:
            step["status"] = "err"; step["detail"] = "文件不存在或已被移动"
            add_reply("⚠️ 文件不存在或已被移动，请重新发送导航命令", send=True)
            return
        send_file(*target)
        return
    step["status"] = "err"; step["detail"] = "无效的导航回调数据"


def video_manage_run(node, event, ctx, token, add_reply, step):
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "vman:" + nid + ":"
    dp = render_vars(p.get("dir_path", ""), ctx).strip()
    title = render_vars(p.get("title", ""), ctx) or "📹 视频管理"
    try:
        per_page = max(1, min(int(float(p.get("per_page") or 6) or 6), 30))
    except (ValueError, TypeError):
        per_page = 6
    admins = effective_admins(p, ctx)
    user_id = str(ctx.get("user_id") or "")
    is_admin = (not admins) or (user_id in admins)
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""

    files, err = scan_dir(dp, VIDEO_EXTS)
    if err:
        step["status"] = "err"; step["detail"] = err; return
    if not files:
        step["detail"] = "目录中没有视频文件：" + dp
        add_reply(title + "\n目录中没有视频文件：" + dp, send=True)
        return

    def find(h):
        for name, fp, size in files:
            if fhash(fp) == h:
                return (name, fp, size)
        return None

    def list_page(page):
        total_pages = tg_pages(len(files), per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = files[page * per_page:(page + 1) * per_page]
        rows = []
        for name, fp, size in chunk:
            row = [btn("▶ " + name[:36], prefix + "s:" + fhash(fp))]
            if admins:
                row.append(btn("🗑", prefix + "d:" + fhash(fp)))
            rows.append(row)
        nav = []
        if total_pages > 1:
            if page > 0:
                nav.append(btn("◀ 上一页", prefix + "p:%d" % (page - 1)))
            nav.append(btn("%d / %d 页" % (page + 1, total_pages), prefix + "noop"))
            if page < total_pages - 1:
                nav.append(btn("下一页 ▶", prefix + "p:%d" % (page + 1)))
        if nav:
            rows.append(nav)
        admin_note = ("管理员：" + user_id) if admins and is_admin else ""
        txt_vm = "%s\n共 %d 个视频 · 第 %d/%d 页%s" % (
            title, len(files), page + 1, total_pages,
            ("\n" + admin_note) if admin_note else "")
        tpl_vm, pm_vm = tpl_by_mode(p, "template")
        if tpl_vm.strip():
            txt_vm = render_vars(apply_tpl(tpl_vm, {
                "title": title, "total": str(len(files)), "count": str(len(chunk)),
                "page": str(page + 1), "pages": str(total_pages), "admin": admin_note,
                "list": "\n".join("• %s（%s）" % (nm2, fmt_size(sz2)) for nm2, _f2, sz2 in chunk),
                "names": "、".join(nm2 for nm2, _f2, _s2 in chunk),
            }), ctx)
        step["detail"] = "视频列表第 %d/%d 页（共 %d 个）" % (page + 1, total_pages, len(files))
        add_reply(txt_vm, markup={"inline_keyboard": rows}, send=True,
                  parse_mode=pm_vm if tpl_vm.strip() else "")

    if rest == "" or rest.startswith("p:"):
        try:
            page = int(rest[2:].split(":")[0] or 0) if rest.startswith("p:") else 0
        except ValueError:
            page = 0
        list_page(page)
        return
    if rest == "noop":
        step["detail"] = "页码提示（无操作）"; return
    if rest.startswith("s:"):
        hit = find(rest[2:])
        if not hit:
            step["status"] = "err"; step["detail"] = "视频不存在或已被删除"
            add_reply("⚠️ 视频不存在或已被删除，请重新打开列表", send=True)
            return
        name, fp, size = hit
        step["detail"] = "发送视频：%s（%s）" % (name, fmt_size(size))
        add_reply("📹 " + name + "（" + fmt_size(size) + "）", "video", fp)
        err2 = send_local_file(token, "video", "sendVideo", fp, ctx.get("chat_id", ""), name[:200])
        if err2:
            step["status"] = "err"; step["detail"] = err2
        return
    if rest.startswith("d:"):
        if not admins:
            step["detail"] = "未配置管理员 ID，删除功能已禁用"
            add_reply("⛔ 未配置管理员 ID，删除功能已禁用", send=True)
            return
        if not is_admin:
            step["detail"] = "非管理员尝试删除文件，已拒绝"
            add_reply("⛔ 仅管理员可以删除文件", send=True)
            return
        hit = find(rest[2:])
        if not hit:
            step["status"] = "err"; step["detail"] = "视频不存在或已被删除"
            return
        name, fp, size = hit
        try:
            os.remove(fp)
            step["detail"] = "已删除文件：" + name
            add_reply("🗑 已删除：" + name, send=True)
        except OSError as e:
            step["status"] = "err"; step["detail"] = "删除失败：" + str(e)
        return
    step["status"] = "err"; step["detail"] = "无效的管理回调数据"


def channel_manage_run(node, event, ctx, token, add_reply, step):
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "chan:" + nid + ":"
    mode = p.get("mode") or "自动批准"
    admins = effective_admins(p, ctx)
    welcome_tpl = str(p.get("welcome") or "")
    chat_filter = [x.strip() for x in str(p.get("chat_ids") or "").replace("，", ",").split(",") if x.strip()]
    ev_type = str(event.get("type") or "")
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""

    def uid_int(u):
        return int(u) if str(u).lstrip("-").isdigit() else u

    if ev_type == "join_request":
        chat_id, user_id = ctx.get("chat_id", ""), str(ctx.get("user_id") or "")
        if chat_filter and chat_id not in chat_filter:
            step["detail"] = "频道 " + chat_id + " 不在适用范围，跳过"
            return
        key = chat_id + ":" + user_id
        info = {"chat_id": chat_id, "user_id": user_id,
                "first_name": str(ctx.get("first_name") or ""),
                "username": str(ctx.get("username") or ""),
                "ts": str(int(time.time()))}
        if mode == "自动批准":
            res = call_api(token, "approveChatJoinRequest",
                           {"chat_id": chat_id, "user_id": uid_int(user_id)})
            if not res.get("ok"):
                step["status"] = "err"; step["detail"] = "批准失败：" + res.get("error", "")
                return
            JOIN_PENDING.pop(key, None)
            step["detail"] = "已自动批准 " + (info["first_name"] or user_id) + " 加入 " + chat_id
            say("log", step["detail"], chat_id)
            if welcome_tpl:
                w = render_vars(welcome_tpl, ctx)
                add_reply(w)
                call_api(token, "sendMessage", {"chat_id": user_id, "text": w or " "})
            return
        JOIN_PENDING[key] = info
        step["detail"] = "已登记待审批：" + (info["first_name"] or user_id) + "（频道 " + chat_id + "）"
        return

    if rest.startswith(("ok:", "no:")):
        act, _, req_rest = rest.partition(":")
        req_chat, _, req_uid = req_rest.partition(":")
        user_id = str(ctx.get("user_id") or "")
        if admins and user_id not in admins:
            step["detail"] = "非管理员尝试审批，已拒绝"
            add_reply("⛔ 仅管理员可以审批", send=True)
            return
        key = req_chat + ":" + req_uid
        info = JOIN_PENDING.pop(key, None)
        verb = "批准" if act == "ok" else "拒绝"
        method = "approveChatJoinRequest" if act == "ok" else "rejectChatJoinRequest"
        res = call_api(token, method, {"chat_id": req_chat, "user_id": uid_int(req_uid)})
        if not res.get("ok"):
            step["status"] = "err"; step["detail"] = verb + "失败：" + res.get("error", "")
            return
        step["detail"] = "已" + verb + "用户 " + ((info or {}).get("first_name") or req_uid)
        if act == "ok" and welcome_tpl:
            wctx = dict(ctx)
            wctx["first_name"] = (info or {}).get("first_name") or ""
            wctx["username"] = (info or {}).get("username") or ""
            w = render_vars(welcome_tpl, wctx)
            add_reply(w)
            call_api(token, "sendMessage", {"chat_id": req_uid, "text": w or " "})
        return

    pend = {k: v for k, v in JOIN_PENDING.items()
            if (not chat_filter) or v.get("chat_id") in chat_filter}
    text = "📢 频道与加群管理\n审批模式：" + mode + "\n待审批申请：" + str(len(pend)) + " 条"
    ch_lines = []
    for c in chat_filter[:5]:
        r = call_api(token, "getChatMemberCount", {"chat_id": c})
        if r.get("ok"):
            ch_lines.append("频道 " + c + " 成员数：" + str(r.get("result")))
    channels_txt = "\n".join(ch_lines)
    if channels_txt:
        text += "\n" + channels_txt
    pend_names, pend_lines = [], []
    for key, info in pend.items():
        nm = info.get("first_name") or info.get("username") or info.get("user_id") or "?"
        pend_names.append(str(nm))
        pend_lines.append("• %s（%s · %s）" % (nm, info.get("user_id") or "-", info.get("chat_id") or "-"))
    tpl_ch, pm_ch = tpl_by_mode(p, "template")
    if tpl_ch.strip():
        text = render_vars(apply_tpl(tpl_ch, {
            "mode": mode, "total": str(len(pend)), "count": str(len(pend)),
            "list": "\n".join(pend_lines) if pend_lines else "（暂无待审批申请）",
            "names": "、".join(pend_names), "channels": channels_txt,
        }), ctx)
    rows = []
    for key, info in list(pend.items())[:20]:
        nm = info.get("first_name") or info.get("username") or info.get("user_id") or "?"
        if mode == "手动审批":
            rows.append([btn("✅ 批准 " + str(nm)[:20], prefix + "ok:" + key),
                         btn("❌ 拒绝", prefix + "no:" + key)])
        else:
            rows.append([btn("✅ " + str(nm)[:20] + "（已自动批准）", prefix + "noop")])
    rows.append([btn("🔄 刷新", prefix + "list")])
    step["detail"] = "频道管理：%s · 待审批 %d 条" % (mode, len(pend))
    add_reply(text, markup={"inline_keyboard": rows}, send=True,
              parse_mode=pm_ch if tpl_ch.strip() else "")


def user_manage_run(node, event, ctx, token, add_reply, step):
    """用户管理卡片：统计/列表分页、自定义管理员、拉黑/解封、群发通知（回调自动接管）。"""
    p = node.get("params") or {}
    nid = node["id"]
    prefix = "uman:" + nid + ":"
    title = render_vars(str(p.get("title") or "👥 用户管理"), ctx)
    try:
        per_page = max(1, min(int(p.get("per_page") or 8), 20))
    except (ValueError, TypeError):
        per_page = 8
    allow_broadcast = str(p.get("allow_broadcast") or "允许") != "禁止"
    super_admins = effective_admins(p, ctx)
    cb = str(event.get("callback") or "")
    rest = cb[len(prefix):] if cb.startswith(prefix) else ""
    uid = str(ctx.get("user_id") or "")

    def _is_admin(u):
        return bool(u) and (u in super_admins or any(str(a.get("user_id")) == u for a in list_admins()))

    def _uname(u, fn="", un=""):
        return (fn or un or u or "?")[:20]

    def _counts():
        users = list_users()
        return len(users), len(list_admins()), len(list_blocks())

    def _tabs(active, total, n_admins, n_blocks):
        def _b(key, label, act):
            return btn(("● " if active == key else "") + label, prefix + act)
        return [_b("users", "👤 用户 (%d)" % total, "list:0"),
                _b("admins", "🛡 管理员 (%d)" % n_admins, "admins"),
                _b("blocks", "⛔ 黑名单 (%d)" % n_blocks, "blocks")]

    def _home():
        users = list_users()
        admins = list_admins()
        blocks = list_blocks()
        msgs = sum(int(u.get("msg_count") or 0) for u in users)
        txt = ("📊 " + title + " · 统计\n用户总数：%d　累计消息：%d\n管理员：%d　黑名单：%d" %
               (len(users), msgs, len(admins), len(blocks)))
        rows = [_tabs("stats", len(users), len(admins), len(blocks))]
        foot = [btn("🔄 刷新", prefix + "home")]
        if allow_broadcast:
            foot.append(btn("📢 群发通知", prefix + "bcast"))
        rows.append(foot)
        step["detail"] = "用户管理首页：%d 用户 / %d 管理员 / %d 黑名单" % (len(users), len(admins), len(blocks))
        add_reply(txt, markup={"inline_keyboard": rows}, send=True)

    def _list(page):
        users = list_users()
        total = len(users)
        pages = tg_pages(total, per_page)
        page = max(0, min(page, pages - 1))
        chunk = users[page * per_page:(page + 1) * per_page]
        admins = set(str(a.get("user_id")) for a in list_admins())
        blocks = set(str(b.get("user_id")) for b in list_blocks())
        txt = title + " · 用户列表\n共 %d 人 · 第 %d/%d 页" % (total, page + 1, pages)
        rows = [_tabs("users", total, len(admins), len(blocks))]
        for u in chunk:
            uu = str(u.get("user_id") or "")
            flag = ("🛡" if uu in admins else "") + ("⛔" if uu in blocks else "")
            rows.append([btn("👤 %s %s" % (_uname(uu, u.get("first_name"), u.get("username")), flag),
                             prefix + "info:" + uu)])
            rows.append([btn("🛡 取消管理员" if uu in admins else "⭐ 设为管理员",
                             prefix + ("demote:" if uu in admins else "promo:") + uu),
                         btn("✅ 解封" if uu in blocks else "⛔ 拉黑",
                             prefix + ("unban:" if uu in blocks else "ban:") + uu)])
        nav = []
        if page > 0:
            nav.append(btn("◀ 上一页", prefix + "list:%d" % (page - 1)))
        if page + 1 < pages:
            nav.append(btn("下一页 ▶", prefix + "list:%d" % (page + 1)))
        nav.append(btn("🏠 统计", prefix + "home"))
        rows.append(nav)
        step["detail"] = "用户列表第 %d/%d 页（共 %d 人）" % (page + 1, pages, total)
        add_reply(txt, markup={"inline_keyboard": rows}, send=True)

    def _admins():
        admins = list_admins()
        _nt, _na, _nb = _counts()
        rows = [_tabs("admins", _nt, _na, _nb)]
        for a in admins[:20]:
            uu = str(a.get("user_id"))
            rows.append([btn("🛡 %s (%s)" % (_uname(uu, a.get("first_name"), a.get("username")), uu),
                             prefix + "info:" + uu),
                         btn("➖ 移除", prefix + "demote:" + uu)])
        if super_admins:
            rows.append([btn("👑 超级管理员：" + ", ".join(sorted(super_admins))[:40], prefix + "noop")])
        rows.append([btn("🏠 统计", prefix + "home")])
        step["detail"] = "管理员列表：%d 人" % len(admins)
        add_reply(title + " · 管理员（%d 人）" % len(admins), markup={"inline_keyboard": rows}, send=True)

    def _blocks():
        blocks = list_blocks()
        _nt, _na, _nb = _counts()
        rows = [_tabs("blocks", _nt, _na, _nb)]
        for b in blocks[:20]:
            uu = str(b.get("user_id"))
            rows.append([btn("⛔ %s (%s)" % (_uname(uu, b.get("first_name"), b.get("username")), uu),
                             prefix + "info:" + uu),
                         btn("✅ 解封", prefix + "unban:" + uu)])
        rows.append([btn("🏠 统计", prefix + "home")])
        step["detail"] = "黑名单：%d 人" % len(blocks)
        add_reply(title + " · 黑名单（%d 人）" % len(blocks), markup={"inline_keyboard": rows}, send=True)

    def _info(target):
        hit = next((u for u in list_users() if str(u.get("user_id")) == target), None)
        admins = set(str(a.get("user_id")) for a in list_admins())
        blocks = set(str(b.get("user_id")) for b in list_blocks())
        _nt, _na, _nb = _counts()
        txt = (title + " · 用户详情\nID：" + target +
               "\n姓名：" + str((hit or {}).get("first_name") or "-") +
               "\n用户名：@" + str((hit or {}).get("username") or "-") +
               "\n聊天：" + str((hit or {}).get("chat_id") or "-") +
               "\n消息数：" + str((hit or {}).get("msg_count") or 0) +
               "\n最近操作：" + str((hit or {}).get("last_action") or "-") +
               "\n权限：" + ("🛡 管理员 " if target in admins else "普通用户 ") +
               ("⛔ 已拉黑" if target in blocks else "正常"))
        rows = [_tabs("", _nt, _na, _nb),
                [btn("🛡 取消管理员" if target in admins else "⭐ 设为管理员",
                     prefix + ("demote:" if target in admins else "promo:") + target),
                 btn("✅ 解封" if target in blocks else "⛔ 拉黑",
                     prefix + ("unban:" if target in blocks else "ban:") + target)],
                [btn("◀ 返回列表", prefix + "list:0"), btn("🏠 统计", prefix + "home")]]
        step["detail"] = "用户详情：" + target
        add_reply(txt, markup={"inline_keyboard": rows}, send=True)

    def _broadcast(text):
        if not allow_broadcast:
            step["detail"] = "群发通知已禁用"
            add_reply("⛔ 群发通知已被禁用", send=True)
            return
        blocked = set(str(b.get("user_id")) for b in list_blocks())
        targets = []
        seen = set()
        for u in list_users():
            c = str(u.get("chat_id") or "")
            if c and str(u.get("user_id")) not in blocked and c not in seen:
                seen.add(c)
                targets.append(c)
        if not text:
            step["detail"] = "群发提示：等待 /broadcast 内容"
            add_reply("📢 请发送命令 /broadcast 要群发的内容（仅管理员可用，将发送给全部 %d 位未拉黑用户）" %
                      len(targets), send=True)
            return
        ok = 0
        for c in targets:
            r = call_api(token, "sendMessage", {"chat_id": c, "text": text})
            if r.get("ok"):
                ok += 1
        say("log", "群发通知：成功 %d/%d 人" % (ok, len(targets)), "", "用户管理")
        step["detail"] = "群发通知：成功 %d/%d 人" % (ok, len(targets))
        add_reply("📢 群发完成：成功 %d/%d 人" % (ok, len(targets)), send=True)

    cmd = str(event.get("command") or "")
    if cmd.lower() == "/broadcast" and not cb:
        if not _is_admin(uid):
            step["detail"] = "非管理员尝试群发，已拒绝"
            add_reply("⛔ 仅管理员可以群发通知", send=True)
            return
        _broadcast(str(event.get("args") or "").strip())
        return

    if not rest or rest == "home":
        _home()
        return

    act, _, arg = rest.partition(":")
    if act in ("promo", "demote", "ban", "unban", "bcast"):
        if not _is_admin(uid):
            step["detail"] = "非管理员尝试管理操作：" + act
            add_reply("⛔ 仅管理员可以执行此操作", send=True)
            return
    if act == "list":
        try:
            _list(int(arg or 0))
        except (ValueError, TypeError):
            _list(0)
    elif act == "admins":
        _admins()
    elif act == "blocks":
        _blocks()
    elif act == "info" and arg:
        _info(arg)
    elif act == "promo" and arg:
        set_admin(arg, str(ctx.get("first_name") or ""), str(ctx.get("username") or ""))
        step["detail"] = "设为管理员：" + arg
        add_reply("⭐ 已将 " + arg + " 设为管理员", send=True)
    elif act == "demote" and arg:
        remove_admin(arg)
        step["detail"] = "取消管理员：" + arg
        add_reply("➖ 已取消 " + arg + " 的管理员权限", send=True)
    elif act == "ban" and arg:
        set_block(arg, str(ctx.get("first_name") or ""), str(ctx.get("username") or ""))
        step["detail"] = "拉黑用户：" + arg
        add_reply("⛔ 已拉黑 " + arg, send=True)
    elif act == "unban" and arg:
        remove_block(arg)
        step["detail"] = "解封用户：" + arg
        add_reply("✅ 已解封 " + arg, send=True)
    elif act == "bcast":
        _broadcast("")
    else:
        _home()


def btn(text, data):
    return {"text": str(text)[:60], "callback_data": str(data)[:64]}


def tg_pages(total, per_page):
    return max(1, (total + per_page - 1) // per_page)


def save_record(kind, tag, content, ctx, extra=None, target=""):
    rid = "".join("%02x" % random.randint(0, 255) for _ in range(6))
    try:
        with db() as c:
            c.execute("""INSERT INTO tgbot_saved VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (rid, str(kind)[:24], str(tag or "")[:120], str(ctx.get("chat_id") or "")[:80],
                 str(ctx.get("first_name") or "")[:120], str(ctx.get("username") or "")[:120],
                 str(content or "")[:MAX_TEXT],
                 extra if isinstance(extra, str) else json.dumps(extra or "", ensure_ascii=False),
                 str(target)[:200], time.time()))
        return rid
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 节点流执行引擎
# ---------------------------------------------------------------------------

_PURE_VAR_RE = re.compile(r"^\s*\{\{\s*([A-Za-z0-9_.]+)\s*\}\}\s*$")


def _src_items(raw, ctx, cap=100):
    """解析数组 / 循环数据源：支持变量数组（list 或 JSON 数组）、JSON 数组文本、每行一项文本。"""
    s = str(raw if raw is not None else "")
    m = _PURE_VAR_RE.match(s)
    if m:
        key = m.group(1)
        val = ((ctx.get("vars") or {}).get(key[5:]) if key.startswith("vars.") else ctx.get(key))
        if isinstance(val, (list, tuple)):
            return list(val)[:cap]
        if isinstance(val, str):
            s = val
        elif val is None:
            return []
        else:
            s = json.dumps(val, ensure_ascii=False)
    else:
        s = render_vars(s, ctx)
    t = s.strip()
    if t.startswith("[") and t.endswith("]"):
        parsed = None
        try:
            parsed = json.loads(t)
        except (ValueError, TypeError):
            pass
        if not isinstance(parsed, list):
            # 兼容 Python 字面量写法（单引号 / True / None），如 ['CC','MM']
            try:
                parsed = ast.literal_eval(t)
            except (ValueError, SyntaxError, TypeError, MemoryError):
                parsed = None
        if isinstance(parsed, list):
            return list(parsed)[:cap]
    return [x.strip() for x in s.replace("\r", "").split("\n") if x.strip() != ""][:cap]


def _loop_bind_item(vars_map, var_item, item):
    """把当前循环项写入变量；元素是对象 / 数组时同时展开 item.字段 / item.序号 供模板引用。"""
    vn = str(var_item or "item").strip() or "item"
    vars_map[vn] = item if isinstance(item, (dict, list)) else ("" if item is None else str(item))
    if isinstance(item, dict):
        for k, v in item.items():
            kk = re.sub(r"[^A-Za-z0-9_\u4e00-\u9fff.]", "_", str(k))[:40]
            if kk:
                vars_map[vn + "." + kk] = v if isinstance(v, (dict, list, int, float, bool)) else ("" if v is None else str(v))
    elif isinstance(item, list):
        for j, v in enumerate(item[:20]):
            vars_map[vn + "." + str(j)] = v if isinstance(v, (dict, list, int, float, bool)) else ("" if v is None else str(v))


def _array_field_val(item, field):
    """取数组元素字段值（支持点号路径）；field 为空时返回元素本身。"""
    f = str(field or "").strip()
    if not f:
        return item
    cur = item
    for seg in [x for x in f.split(".") if x != ""]:
        if isinstance(cur, dict) and seg in cur:
            cur = cur[seg]
        elif isinstance(cur, list):
            try:
                cur = cur[int(seg)]
            except (ValueError, IndexError):
                return ""
        else:
            return ""
    return cur


def _arr_num(v):
    """数组统计用数值解析（布尔值、空串视为非数字）。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return to_float(v)


def _fmt_num(n):
    """数字文本输出：整数不带 .0，小数最多 6 位并去尾零。"""
    if abs(n - round(n)) < 1e-9:
        return str(int(round(n)))
    return ("%.6f" % n).rstrip("0").rstrip(".")


def _loop_epoch(ctx):
    """循环上下文指纹：把各循环卡片当前迭代序号纳入已访问键，使循环体能按轮次重复执行。"""
    lp = ctx.get("_loops") if isinstance(ctx, dict) else None
    if not isinstance(lp, dict) or not lp:
        return ()
    out = []
    for k, v in lp.items():
        if isinstance(v, dict):
            try:
                out.append((str(k), int(v.get("i") or 0)))
            except (ValueError, TypeError):
                out.append((str(k), 0))
    return tuple(sorted(out))


def _run_single_graph(event, graph=None, canvases=None):
    if graph is None:
        graph = CONFIG.get("graph") or {"nodes": [], "edges": []}
    if canvases is None:
        canvases = _standalone_canvases()
    menu_rules = menu_command_rules(canvases)
    nodes = {n["id"]: n for n in graph["nodes"] if isinstance(n, dict) and n.get("id")}
    outgoing = {}
    for e in graph["edges"]:
        if isinstance(e, dict) and e.get("from") and e.get("to"):
            outgoing.setdefault(e["from"], []).append(e)

    ctx = {"bot_name": CONFIG.get("name", ""), "vars": {}, "http_response": ""}
    for k, v in event.items():
        if k not in ("vars", "update"):
            ctx[k] = v
    ctx["update"] = json.dumps(event.get("update") or {}, ensure_ascii=False)[:2000]
    for k in ("chat_id", "text", "first_name", "username", "command", "args", "callback",
              "user_id", "media_type", "file_id", "file_name", "caption",
              "member_names", "message_id", "chat_type", "source"):
        ctx[k] = str(event.get(k) or "")
    ctx.update(cb_dynamic_vars(ctx["callback"]))
    if isinstance(event.get("vars"), dict):
        ctx["vars"] = dict(event.get("vars") or {})
    if event.get("_input_var"):
        ctx.setdefault("vars", {})[str(event.get("_input_var"))] = str(event.get("text") or "")

    token = CONFIG.get("_token") or ""
    api_base = (CONFIG.get("api_base") or "https://api.telegram.org")

    def add_reply(text, kind="text", media=None, markup=None, send=False, parse_mode=""):
        """记录回复；send=True 时真实发送带可选键盘的消息（自接管节点菜单 / 提示）。"""
        say("out", text, ctx.get("chat_id", ""), kind)
        if send:
            payload = {"chat_id": ctx.get("chat_id") or "", "text": text or " "}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if markup:
                payload["reply_markup"] = markup
            res = call_api(token, "sendMessage", payload)
            if not res.get("ok"):
                print("[发送失败] %s" % res.get("error", ""), flush=True)

    # 「等待用户输入」续接
    _in_pend = input_get(ctx.get("chat_id") or "", ctx.get("user_id") or "")
    if _in_pend:
        _in_txt = str(ctx.get("text") or "").strip()
        _in_cb = str(ctx.get("callback") or "")
        _in_type = str(event.get("type") or "")
        _in_cancel = (_in_type == "callback" and _in_cb == "/cancel") or \
            (_in_type == "message" and _in_txt.lower() in ("/cancel", "取消"))
        if _in_cancel:
            input_del(ctx.get("chat_id") or "", ctx.get("user_id") or "")
            add_reply("✖ 已取消输入。", send=True)
            return {"ok": True, "matched": True, "error": "", "replies": [],
                    "steps": [{"node": "等待用户输入", "type": "action.input",
                               "id": _in_pend.get("node_id") or "", "status": "ok",
                               "detail": "用户取消输入"}]}
        if _in_type == "callback" or _in_txt.startswith("/"):
            input_del(ctx.get("chat_id") or "", ctx.get("user_id") or "")
        else:
            input_del(ctx.get("chat_id") or "", ctx.get("user_id") or "")
            _saved = _in_pend.get("ctx") or {}
            _synth = {}
            for _k, _v in _saved.items():
                if _k in ("vars", "update", "text", "_start", "_input_var", "_input_node", "type"):
                    continue
                if isinstance(_v, (str, int, float, bool)) or _v is None:
                    _synth[_k] = _v
            _synth["type"] = "message"
            _synth["text"] = _in_txt
            _synth["vars"] = dict(_in_pend.get("vars") or {})
            _synth["_start"] = str(_in_pend.get("next_node") or "")
            _synth["_input_var"] = str(_in_pend.get("var_name") or "input")
            for _k in ("chat_id", "user_id", "first_name", "username", "chat_type", "message_id"):
                if ctx.get(_k) not in (None, ""):
                    _synth[_k] = ctx.get(_k)
            _res_in = run_graph(_synth)
            _head = {"node": "用户输入", "type": "action.input",
                     "id": str(_in_pend.get("node_id") or ""), "status": "ok",
                     "detail": "获取输入并写入 vars.%s：%s" % (_synth["_input_var"], _in_txt[:80])}
            _res_in["steps"] = [_head] + list(_res_in.get("steps") or [])
            return _res_in

    # 抽奖会话拦截：活动按钮回调直接消费；群关键词 / 消息计数报名追加通知后继续走节点流
    try:
        _lot_steps, _lot_notices, _lot_res = lottery_handle_event(event)
    except Exception as _e:
        print("[抽奖拦截异常] %s" % _e, flush=True)
        _lot_steps, _lot_notices, _lot_res = [], [], None
    if _lot_res:
        _lot_res["replies"] = [n["text"] for n in _lot_notices]
        for _n in _lot_notices:
            add_reply(_n["text"], kind="lottery", send=_n.get("send"),
                      parse_mode=_n.get("parse_mode") or "")
        return _lot_res
    for _n in _lot_notices:
        add_reply(_n["text"], kind="lottery", send=_n.get("send"),
                  parse_mode=_n.get("parse_mode") or "")

    # 抽奖设置向导拦截
    try:
        _lset_res = lottery_setup_handle_event(event, ctx)
    except Exception as _e:
        print("[抽奖设置拦截异常] %s" % _e, flush=True)
        _lset_res = None
    if _lset_res:
        for _n in _lset_res.get("cards", []):
            add_reply(_n["text"], kind=_n.get("kind", "text"),
                      markup=_n.get("markup"), send=True,
                      parse_mode=_n.get("parse_mode") or "")
        return _lset_res

    _start_id = str(event.get("_start") or "").strip()
    if _start_id and _start_id in nodes:
        matched = [nodes[_start_id]]
        denied_steps = []
    else:
        triggers = [n for n in nodes.values() if str(n.get("type") or "").startswith("trigger.")]
        matched = [n for n in triggers if match_trigger(n, event)]
        denied_steps = []
        kept = []
        for n in matched:
            why = trigger_denied(n, event, ctx)
            if not why and str(n.get("type") or "") == "trigger.command":
                why = menu_rule_denied(menu_rules, event, ctx, event.get("command"))
            if why:
                denied_steps.append({"node": n.get("label") or n["type"], "type": n["type"],
                                     "id": n["id"], "status": "blocked", "detail": "权限拦截：" + why})
            else:
                kept.append(n)
        matched = kept
        for n in matched:
            if str(n.get("type") or "") == "trigger.callback":
                hit, cap = match_callback(n, event)
                if hit and cap:
                    ctx.update(cap)
                    break
        cb_evt = str(event.get("callback") or "")
        self_nodes = []
        for n in nodes.values():
            nt = str(n.get("type") or "")
            if nt == "action.media_nav" and cb_evt.startswith("mnav:" + n["id"] + ":"):
                self_nodes.append(n)
            elif nt == "action.video_manage" and cb_evt.startswith("vman:" + n["id"] + ":"):
                self_nodes.append(n)
            elif nt == "action.channel_manage" and (
                    cb_evt.startswith("chan:" + n["id"] + ":") or event.get("type") == "join_request"):
                self_nodes.append(n)
            elif nt == "action.user_manage" and cb_evt.startswith("uman:" + n["id"] + ":"):
                self_nodes.append(n)
        if self_nodes and not (event.get("type") == "join_request" and matched):
            matched = self_nodes
    if not matched:
        for s in denied_steps:
            say("log", "权限拦截：" + (s.get("detail") or ""), ctx.get("chat_id", ""), s.get("node", ""))
        return {"ok": True, "matched": bool(denied_steps), "steps": list(_lot_steps), "replies": [], "error": ""}

    base_ctx = dict(ctx)
    base_ctx["vars"] = dict(ctx.get("vars") or {})
    q = deque([(n["id"], "", base_ctx, {}) for n in matched])
    seen = set()
    steps = list(_lot_steps) + list(denied_steps)
    error = ""
    while q and len(steps) < MAX_STEPS:
        nid, via_branch, parent_ctx, edge_vars = q.popleft()
        node = nodes.get(nid)
        if not node:
            continue
        key = (nid, via_branch, _loop_epoch(parent_ctx))
        if key in seen:
            continue
        seen.add(key)
        ctx = dict(parent_ctx)
        ctx["vars"] = dict(parent_ctx.get("vars") or {})
        ctx["edge_data"] = dict(edge_vars)
        if edge_vars:
            ctx["vars"].update(edge_vars)
        ntype = node["type"]
        p = node.get("params") or {}
        step = {"node": node.get("label") or ntype, "type": ntype, "id": nid, "status": "ok"}
        branch = ""
        try:
            if ntype == "logic.loop":
                loops = ctx.get("_loops")
                if not isinstance(loops, dict):
                    loops = {}
                    ctx["_loops"] = loops
                st = loops.get(nid)
                if not isinstance(st, dict):
                    mode = str(p.get("mode") or "遍历列表").strip()
                    v_item = str(p.get("var_item") or "item").strip() or "item"
                    v_idx = str(p.get("var_index") or "index").strip() or "index"
                    try:
                        cap = int(float(render_vars(str(p.get("max_loop") or "20"), ctx) or 20))
                    except (ValueError, TypeError):
                        cap = 20
                    cap = max(1, min(cap, 100))
                    if mode == "按次数":
                        try:
                            total = int(float(render_vars(str(p.get("count") or "0"), ctx) or 0))
                        except (ValueError, TypeError):
                            total = 0
                        total = max(0, min(total, cap))
                        items = [str(i + 1) for i in range(total)]
                    else:
                        items = _src_items(p.get("items", ""), ctx, cap)
                    st = {"items": items, "i": 0, "ran": 0, "var_item": v_item,
                          "var_index": v_idx, "mode": mode}
                    loops[nid] = st
                items = st.get("items") if isinstance(st.get("items"), list) else []
                idx = int(st.get("i") or 0)
                _stk = list(ctx.get("_loop_stack") or [])
                if idx < len(items):
                    st["i"] = idx + 1
                    st["ran"] = int(st.get("ran") or 0) + 1
                    _cur = items[idx]
                    _loop_bind_item(ctx.setdefault("vars", {}), st.get("var_item") or "item", _cur)
                    ctx["vars"][st.get("var_index") or "index"] = str(idx + 1)
                    if nid not in _stk:
                        _stk.append(nid)
                    ctx["_loop_stack"] = _stk
                    branch = "yes"
                    _cur_txt = _cur if isinstance(_cur, str) else json.dumps(_cur, ensure_ascii=False)
                    step["detail"] = "循环 %d/%d：%s=%s" % (
                        idx + 1, len(items), st.get("var_item") or "item",
                        _cur_txt[:80] or "（空）")
                else:
                    branch = "no"
                    loops.pop(nid, None)
                    ctx["_loop_stack"] = [x for x in _stk if x != nid]
                    _ran = int(st.get("ran") or 0)
                    if _ran < len(items):
                        step["detail"] = "循环结束（共 %d 次，中途退出）" % _ran
                    else:
                        step["detail"] = "循环结束（共 %d 次）" % len(items)
            elif ntype == "logic.break":
                _stk = list(ctx.get("_loop_stack") or [])
                _loop_id = str(_stk[-1]) if _stk else ""
                _when = str(p.get("when") or "").strip()
                _hit = True
                if _when:
                    _parts = [x.strip() for x in re.split(r"[|｜]", _when)]
                    _fld = _parts[0] if _parts else ""
                    if _fld:
                        _op = _parts[1] if len(_parts) > 1 and _parts[1] else "nonempty"
                        _tgt = render_vars(_parts[2] if len(_parts) > 2 else "", ctx)
                        _hit = cond_eval(field_value(_fld, ctx), _op, _tgt)
                    else:
                        _hit = False
                if not _loop_id:
                    step["status"] = "err"
                    step["detail"] = "退出循环不在循环体内：请放到循环卡片「循环体」之后的流程里"
                    error = step["detail"]
                elif _hit:
                    _loops_b = ctx.get("_loops")
                    _st_b = _loops_b.get(_loop_id) if isinstance(_loops_b, dict) else None
                    if isinstance(_st_b, dict):
                        _items_b = _st_b.get("items") or []
                        _st_b["i"] = len(_items_b)
                        _st_b["broke"] = True
                    ctx["_break_loop"] = _loop_id
                    branch = "__break__"
                    step["detail"] = "中途退出循环" + (("（满足条件 " + _when[:60] + "）") if _when else "")
                else:
                    step["detail"] = "未满足退出条件，继续循环"
            elif ntype == "logic.array":
                _op = str(p.get("op") or "排序（升序）").strip()
                _name = str(p.get("name") or "result").strip() or "result"
                _field = str(p.get("field") or "").strip()
                _param = render_vars(str(p.get("param") or ""), ctx).strip()
                _vmap = ctx.setdefault("vars", {})
                _res_list = None
                _res_txt = None
                if _op == "追加元素":
                    _cur_arr = _vmap.get(_name)
                    if isinstance(_cur_arr, list):
                        _arr = list(_cur_arr)
                    elif _cur_arr is None or _cur_arr == "":
                        _arr = []
                    else:
                        _arr = _src_items("{{vars.%s}}" % _name, ctx, 500)
                    _arr.append(_param)
                    _res_list = _arr[:500]
                else:
                    _arr = _src_items(p.get("source", ""), ctx, 500)
                    if _op in ("排序（升序）", "排序（降序）"):
                        def _arr_skey(_it):
                            _v = _array_field_val(_it, _field)
                            _n = _arr_num(_v)
                            if _n is not None:
                                return (0, _n, "")
                            return (1, 0.0, str(_v))
                        _res_list = sorted(_arr, key=_arr_skey, reverse=("降序" in _op))
                    elif _op == "去重":
                        _seen_k = set()
                        _out_u = []
                        for _it in _arr:
                            _k = json.dumps(_it, ensure_ascii=False, sort_keys=True) if isinstance(_it, (dict, list)) else str(_it)
                            if _k not in _seen_k:
                                _seen_k.add(_k)
                                _out_u.append(_it)
                        _res_list = _out_u
                    elif _op == "反转":
                        _res_list = list(reversed(_arr))
                    elif _op == "随机打乱":
                        _res_list = list(_arr)
                        random.shuffle(_res_list)
                    elif _op in ("筛选包含", "筛选不包含"):
                        _kws = [x.strip() for x in re.split(r"[|｜,，]", _param) if x.strip()]
                        _out_f = []
                        for _it in _arr:
                            _v = _array_field_val(_it, _field) if _field else _it
                            _vs = _v if isinstance(_v, str) else json.dumps(_v, ensure_ascii=False)
                            _hit_f = any(_kw.lower() in _vs.lower() for _kw in _kws) if _kws else bool(_vs.strip())
                            if (_op == "筛选包含") == _hit_f:
                                _out_f.append(_it)
                        _res_list = _out_f
                    elif _op in ("取前 N 项", "取后 N 项"):
                        try:
                            _n = max(0, int(float(_param or "5")))
                        except (ValueError, TypeError):
                            _n = 5
                        _res_list = _arr[:_n] if _op == "取前 N 项" else (_arr[-_n:] if _n > 0 else [])
                    elif _op == "计数":
                        _res_txt = str(len(_arr))
                    elif _op in ("求和", "平均值", "最大值", "最小值"):
                        _nums = []
                        for _it in _arr:
                            _v = _array_field_val(_it, _field) if _field else _it
                            _nv = _arr_num(_v)
                            if _nv is not None:
                                _nums.append(_nv)
                        if not _nums:
                            _res_txt = "0"
                        elif _op == "求和":
                            _res_txt = _fmt_num(sum(_nums))
                        elif _op == "平均值":
                            _res_txt = _fmt_num(sum(_nums) / len(_nums))
                        elif _op == "最大值":
                            _res_txt = _fmt_num(max(_nums))
                        else:
                            _res_txt = _fmt_num(min(_nums))
                    elif _op == "拼接文本":
                        _sep = _param.replace("\\n", "\n") if _param != "" else ", "
                        _parts = []
                        for _it in _arr:
                            _v = _array_field_val(_it, _field) if _field else _it
                            _parts.append(_v if isinstance(_v, str) else json.dumps(_v, ensure_ascii=False))
                        _res_txt = _sep.join(_parts)
                    else:
                        _res_list = _arr
                if _res_list is not None:
                    _vmap[_name] = _res_list
                    _dump = json.dumps(_res_list, ensure_ascii=False)
                    step["detail"] = "vars.%s = %d 项：%s" % (_name, len(_res_list), _dump[:120])
                else:
                    _res_txt = "" if _res_txt is None else _res_txt
                    _vmap[_name] = _res_txt
                    step["detail"] = "vars.%s = %s" % (_name, _res_txt[:120] or "（空）")
            elif ntype == "logic.condition":
                branch = "yes" if cond_true(node, ctx) else "no"
                step["detail"] = "分支 → " + ("是" if branch == "yes" else "否")
            elif ntype == "logic.random":
                try:
                    percent = max(0.0, min(float(p.get("percent") or 0), 100.0))
                except (ValueError, TypeError):
                    percent = 0.0
                hit = random.random() * 100 < percent
                branch = "yes" if hit else "no"
                step["detail"] = "概率 %.0f%% → %s" % (percent, "是" if hit else "否")
            elif ntype == "logic.timewindow":
                try:
                    f = max(0, min(int(float(p.get("from_hour") or 0)), 23))
                    t = max(0, min(int(float(p.get("to_hour") or 0)), 24))
                except (ValueError, TypeError):
                    f, t = 0, 24
                hour = datetime.datetime.now().hour
                hit = (f <= hour < t) if f < t else (hour >= f or hour < t)
                branch = "yes" if hit else "no"
                step["detail"] = "当前 %d 点 → %s（%d-%d 点）" % (hour, "是" if hit else "否", f, t)
            elif ntype == "logic.combo":
                branch = "yes" if combo_true(node, ctx) else "no"
                step["detail"] = "组合条件 → " + ("是" if branch == "yes" else "否")
            elif ntype == "logic.math":
                a_raw = render_vars(p.get("a", ""), ctx).strip()
                b_raw = render_vars(p.get("b", ""), ctx).strip()
                a = to_float(a_raw)
                op = str(p.get("op") or "加").strip()
                name = str(p.get("name") or "result").strip() or "result"
                need_b = op in ("加", "减", "乘", "除", "取余", "+", "-", "*", "/", "%")
                b = to_float(b_raw) if b_raw else None
                res = None
                if a is None:
                    step["status"] = "err"
                    step["detail"] = "数值 A 不是有效数字：" + a_raw[:60]
                    error = step["detail"]
                elif need_b and b is None:
                    step["status"] = "err"
                    step["detail"] = "数值 B 不是有效数字：" + b_raw[:60]
                    error = step["detail"]
                elif op in ("除", "/") and b == 0:
                    step["status"] = "err"
                    step["detail"] = "除数不能为 0"
                    error = step["detail"]
                elif op in ("取余", "%") and b == 0:
                    step["status"] = "err"
                    step["detail"] = "取余的除数不能为 0"
                    error = step["detail"]
                else:
                    if op in ("加", "+"):
                        res = a + b
                    elif op in ("减", "-"):
                        res = a - b
                    elif op in ("乘", "*"):
                        res = a * b
                    elif op in ("除", "/"):
                        res = a / b
                    elif op in ("取余", "%"):
                        res = a % b
                    elif op == "取绝对值":
                        res = abs(a)
                    elif op == "四舍五入":
                        res = math.floor(a + 0.5) if a >= 0 else math.ceil(a - 0.5)
                    elif op == "向下取整":
                        res = math.floor(a)
                    elif op == "向上取整":
                        res = math.ceil(a)
                    else:
                        res = a
                    if isinstance(res, float):
                        if abs(res - round(res)) < 1e-9:
                            out = str(int(round(res)))
                        else:
                            out = ("%.10g" % res)
                    else:
                        out = str(res)
                    ctx.setdefault("vars", {})[name] = out
                    step["detail"] = "vars." + name + " = " + out[:120]
            elif ntype == "logic.randomin":
                kind = str(p.get("kind") or "随机整数").strip()
                name = str(p.get("name") or "random").strip() or "random"
                val = ""
                if kind == "随机小数":
                    try:
                        lo = float(render_vars(p.get("min", "0"), ctx) or 0)
                        hi = float(render_vars(p.get("max", "1"), ctx) or 1)
                        if hi < lo:
                            lo, hi = hi, lo
                        dec = max(0, min(int(float(p.get("decimals") or 2)), 10))
                        val = ("%." + str(dec) + "f") % random.uniform(lo, hi)
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "随机小数的最小值 / 最大值无效"
                        error = step["detail"]
                elif kind == "随机列表项":
                    raw = render_vars(str(p.get("items") or ""), ctx)
                    items = [x.strip() for x in re.split(r"[\r\n,，]+", raw) if x.strip()]
                    if items:
                        val = random.choice(items)
                    else:
                        step["status"] = "err"
                        step["detail"] = "候选列表为空，请填写可选项"
                        error = step["detail"]
                else:
                    try:
                        lo = int(float(render_vars(p.get("min", "0"), ctx) or 0))
                        hi = int(float(render_vars(p.get("max", "100"), ctx) or 0))
                        if hi < lo:
                            lo, hi = hi, lo
                        val = str(random.randint(lo, hi))
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "随机整数的最大值 / 最小值无效"
                        error = step["detail"]
                if step.get("status") != "err":
                    ctx.setdefault("vars", {})[name] = val
                    step["detail"] = "vars." + name + " = " + val[:120]
            elif ntype == "logic.textop":
                src = render_vars(p.get("source", ""), ctx)
                mode = str(p.get("mode") or "截取").strip()
                a1 = render_vars(p.get("param1", ""), ctx)
                a2 = render_vars(p.get("param2", ""), ctx)
                name = str(p.get("name") or "result").strip() or "result"
                out = ""
                if mode == "取第 N 段":
                    sep = a1 if a1 else ","
                    parts = src.split(sep)
                    try:
                        idx = int(float(a2 or "1"))
                    except (ValueError, TypeError):
                        idx = 1
                    if 1 <= idx <= len(parts):
                        out = parts[idx - 1]
                    elif -len(parts) <= idx < 0:
                        out = parts[idx]
                elif mode == "正则替换":
                    try:
                        out = re.sub(a1, a2, src)
                    except re.error:
                        step["status"] = "err"
                        step["detail"] = "正则表达式无效"
                        error = step["detail"]
                elif mode == "普通替换":
                    out = src.replace(a1, a2) if a1 else src
                elif mode == "转大写":
                    out = src.upper()
                elif mode == "转小写":
                    out = src.lower()
                elif mode == "去首尾空格":
                    out = src.strip()
                elif mode == "取长度":
                    out = str(len(src))
                elif mode == "URL 编码":
                    out = urllib.parse.quote(src, safe="")
                elif mode == "URL 解码":
                    out = urllib.parse.unquote(src)
                else:
                    try:
                        st = int(float(a1)) if a1.strip() else 0
                    except (ValueError, TypeError):
                        st = 0
                    try:
                        en = int(float(a2)) if a2.strip() else None
                    except (ValueError, TypeError):
                        en = None
                    out = src[st:en]
                if step.get("status") != "err":
                    ctx.setdefault("vars", {})[name] = out
                    step["detail"] = "vars." + name + " = " + (out[:120] or "（空）")
            elif ntype == "logic.timecalc":
                name = str(p.get("name") or "time").strip() or "time"
                fmt = render_vars(p.get("format", ""), ctx) or "%Y-%m-%d %H:%M:%S"
                src_raw = render_vars(p.get("source", ""), ctx).strip()
                base = None
                if not src_raw:
                    base = datetime.datetime.now()
                else:
                    num = to_float(src_raw)
                    if num is not None:
                        try:
                            base = datetime.datetime.fromtimestamp(num)
                        except (ValueError, OSError, OverflowError):
                            base = None
                    else:
                        for f in (fmt, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                            try:
                                base = datetime.datetime.strptime(src_raw, f)
                                break
                            except ValueError:
                                continue
                    if base is None:
                        step["status"] = "err"
                        step["detail"] = "无法解析基准时间：" + src_raw[:60]
                        error = step["detail"]
                if base is not None:
                    try:
                        off = float(render_vars(p.get("offset", "0"), ctx) or 0)
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "偏移量不是有效数字"
                        error = step["detail"]
                    else:
                        unit = str(p.get("unit") or "天")
                        secs = off * {"秒": 1, "分钟": 60, "小时": 3600, "天": 86400}.get(unit, 86400)
                        try:
                            base = base + datetime.timedelta(seconds=secs)
                        except (OverflowError, ValueError):
                            step["status"] = "err"
                            step["detail"] = "时间偏移超出范围"
                            error = step["detail"]
                        else:
                            if str(p.get("output") or "") == "Unix 时间戳":
                                out = str(int(base.timestamp()))
                            else:
                                try:
                                    out = base.strftime(fmt)
                                except ValueError:
                                    step["status"] = "err"
                                    step["detail"] = "时间格式无效：" + fmt[:60]
                                    error = step["detail"]
                                    out = ""
                            if step.get("status") != "err":
                                ctx.setdefault("vars", {})[name] = out
                                step["detail"] = "vars." + name + " = " + out[:120]
            elif ntype == "logic.jget":
                src = render_vars(p.get("source", ""), ctx).strip()
                path = render_vars(p.get("path", ""), ctx).strip()
                name = str(p.get("name") or "json_value").strip() or "json_value"
                if not src:
                    step["status"] = "err"
                    step["detail"] = "JSON 来源为空"
                    error = step["detail"]
                else:
                    try:
                        data = json.loads(src)
                    except (ValueError, TypeError):
                        step["status"] = "err"
                        step["detail"] = "JSON 解析失败，请检查来源内容"
                        error = step["detail"]
                    else:
                        cur = data
                        ok = True
                        if path:
                            for seg in [x for x in re.split(r"[.\[\]]+", path) if x != ""]:
                                if isinstance(cur, dict) and seg in cur:
                                    cur = cur[seg]
                                elif isinstance(cur, list):
                                    try:
                                        cur = cur[int(seg)]
                                    except (ValueError, IndexError):
                                        ok = False
                                        break
                                else:
                                    ok = False
                                    break
                        if not ok or cur is None:
                            out = render_vars(str(p.get("default") or ""), ctx)
                        elif isinstance(cur, (list, dict)):
                            out = cur
                        elif isinstance(cur, str):
                            out = cur
                        else:
                            out = json.dumps(cur, ensure_ascii=False)
                        ctx.setdefault("vars", {})[name] = out
                        _out_s = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)
                        step["detail"] = "vars." + name + " = " + (_out_s[:120] or "（空）")
            elif ntype == "logic.extract":
                var_name = str(p.get("var_name") or "match").strip() or "match"
                pattern = render_vars(str(p.get("pattern") or ""), ctx)
                found = ""
                if pattern:
                    try:
                        m = re.search(pattern, ctx["text"], re.I | re.S)
                        if m:
                            found = m.group(1) if m.lastindex else m.group(0)
                    except re.error:
                        step["status"] = "err"
                        step["detail"] = "提取规则不是有效的正则表达式"
                        error = step["detail"]
                found = found or render_vars(str(p.get("default") or ""), ctx)
                ctx.setdefault("vars", {})[var_name] = found
                step["detail"] = "提取 vars." + var_name + " = " + (found[:120] or "（空）")
            elif ntype == "logic.setvar":
                name = str(p.get("name") or "").strip()
                if name:
                    ctx.setdefault("vars", {})[name] = render_vars(p.get("value", ""), ctx)
                step["detail"] = "设置 vars." + name
            elif ntype == "logic.delay":
                sec = max(0.0, min(float(p.get("seconds") or 0), 10.0))
                time.sleep(sec)
                step["detail"] = "等待 %.1f 秒" % sec
            elif ntype == "action.input":
                prompt = render_vars(p.get("prompt", ""), ctx).strip() or "请输入内容："
                var_name = str(p.get("save_as") or "user_input").strip() or "user_input"
                cancel_tip = render_vars(p.get("cancel_text", ""), ctx).strip()
                if cancel_tip:
                    prompt = prompt + "\n\n" + cancel_tip
                cancel_kb = {"inline_keyboard": [[{"text": "✖ 取消输入", "callback_data": "/cancel"}]]}
                _outs = outgoing.get(nid) or []
                _next = str((_outs[0].get("to") if _outs else "") or "")
                _snap = {}
                for _k, _v in ctx.items():
                    if _k in ("vars", "update", "edge_data") or str(_k).startswith("_"):
                        continue
                    if isinstance(_v, (str, int, float, bool)) or _v is None:
                        _snap[str(_k)] = _v
                if input_save(ctx.get("chat_id") or "", ctx.get("user_id") or "", nid,
                              _next, var_name, _snap, dict(ctx.get("vars") or {})):
                    add_reply(prompt, markup=cancel_kb, send=True)
                    step["detail"] = "等待用户输入 → vars." + var_name
                    branch = "__stop__"
                else:
                    step["status"] = "err"; step["detail"] = "保存等待输入会话失败"
                    error = step["detail"]
                    branch = "__stop__"
            elif ntype in ("action.reply", "action.keyboard"):
                if ntype == "action.reply":
                    parse_mode = (p.get("parse_mode") or "").strip() or None
                    tkey = {"HTML": "text_html", "Markdown": "text_md", "MarkdownV2": "text_md2"}.get(parse_mode or "", "text")
                    text = render_vars(p.get(tkey, p.get("text", "")), ctx)
                    kb = parse_keyboard(render_vars(p.get("keyboard", ""), ctx),
                                        layout=p.get("layout", "auto"))
                else:
                    text = render_vars(p.get("text", ""), ctx)
                    kb = parse_keyboard(render_vars(p.get("buttons", ""), ctx),
                                        inline=(p.get("inline", "inline") != "reply"),
                                        layout=p.get("layout", "auto"))
                    parse_mode = None
                payload = {"chat_id": ctx.get("chat_id") or "", "text": text or " "}
                if parse_mode:
                    payload["parse_mode"] = parse_mode
                if kb:
                    payload["reply_markup"] = kb
                step["detail"] = "发送：" + text[:120]
                add_reply(text, markup=kb)
                res = call_api(token, "sendMessage", payload)
                if not res.get("ok"):
                    step["status"] = "err"; step["detail"] = res.get("error", "发送失败")
                    error = step["detail"]
            elif ntype == "action.setmenu":
                raw = render_vars(p.get("commands", ""), ctx)
                cmds = parse_bot_commands(raw)
                scope = str(p.get("scope") or "").strip()
                if not cmds:
                    step["status"] = "err"
                    step["detail"] = "菜单命令列表为空，请按「/命令 说明」格式填写"
                    error = step["detail"]
                else:
                    payload = {"commands": tg_bot_commands(cmds)}
                    scope_map = {"仅私聊": "all_private_chats", "仅群聊": "all_group_chats",
                                 "仅群管理员": "all_chat_administrators"}
                    if scope_map.get(scope):
                        payload["scope"] = {"type": scope_map[scope]}
                    res = call_api(token, "setMyCommands", payload)
                    if not res.get("ok"):
                        step["status"] = "err"
                        step["detail"] = "设置命令菜单失败：" + res.get("error", "")
                        error = step["detail"]
                    else:
                        step["detail"] = "设置底部菜单（%d 条）" % len(cmds)
            elif ntype == "action.ai":
                content = ai_reply(p, ctx)
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = content
                    step["detail"] = "写入 vars." + save_as + "：" + content[:100]
                else:
                    step["detail"] = "AI 回复：" + content[:120]
                    add_reply(content)
                    res = call_api(token, "sendMessage",
                                   {"chat_id": ctx.get("chat_id") or "", "text": content or " "})
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "发送失败")
                        error = step["detail"]
            elif ntype == "action.http":
                hdrs = json_loads(p.get("headers", ""), {}) or {}
                if not isinstance(hdrs, dict):
                    hdrs = {}
                hdrs = {str(k): render_vars(v, ctx) for k, v in hdrs.items()}
                raw = http_json(render_vars(p.get("url", ""), ctx), p.get("method") or "POST",
                                hdrs, render_vars(p.get("body", ""), ctx))
                key = str(p.get("save_as") or "").strip() or "http_response"
                ctx["http_response"] = raw
                ctx.setdefault("vars", {})[key] = raw
                step["detail"] = "HTTP 响应 " + raw[:100]
            elif ntype == "action.forward":
                targets = [x.strip() for x in str(p.get("chat_id") or "").replace("，", ",").split(",")
                           if x.strip()]
                if not targets:
                    targets = [ctx.get("chat_id") or ""]
                content = render_vars(p.get("text", ""), ctx) or ctx.get("text", "")
                for cid in targets:
                    add_reply(content)
                    step["detail"] = "转发到 " + cid + "：" + content[:80]
                    res = call_api(token, "sendMessage", {"chat_id": cid, "text": content or " "})
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "转发失败")
                        error = step["detail"]
            elif ntype == "action.log":
                msg = render_vars(p.get("text", ""), ctx)
                step["detail"] = "日志：" + msg[:150]
                say("log", msg, ctx.get("chat_id", ""))
            elif ntype == "action.photo":
                items = split_media(p.get("photo", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                if caption.strip() == "-":
                    caption = ""
                if not items:
                    step["detail"] = "发送图片：未填图片地址"
                elif len(items) == 1:
                    payload = {"chat_id": ctx.get("chat_id") or "", "photo": items[0]}
                    if caption:
                        payload["caption"] = caption
                    step["detail"] = "发送图片：" + items[0][:90]
                    add_reply(caption or "[图片] " + items[0][:80], "photo", items[0])
                    res = call_api(token, "sendPhoto", payload)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "图片发送失败")
                        error = step["detail"]
                else:
                    groups = [items[i:i + 10] for i in range(0, len(items), 10)]
                    step["detail"] = "发送相册 %d 组 / 共 %d 张" % (len(groups), len(items))
                    add_reply(caption or ("[图片×%d] " % len(items) + ", ".join(items[:3])[:80]),
                              "photo", items[:10])
                    for gi, chunk in enumerate(groups):
                        media = []
                        for idx, url in enumerate(chunk):
                            m = {"type": "photo", "media": url}
                            if gi == 0 and idx == 0 and caption:
                                m["caption"] = caption
                            media.append(m)
                        res = call_api(token, "sendMediaGroup",
                                       {"chat_id": ctx.get("chat_id") or "", "media": media})
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "相册发送失败")
                            error = step["detail"]
                            break
            elif ntype == "action.video":
                items = split_media(p.get("video", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                stream = str(p.get("supports_streaming") or "").strip()
                step["detail"] = "发送视频：" + (", ".join(items[:3])[:90] or "（未填视频地址）")
                for idx, url in enumerate(items):
                    payload = {"chat_id": ctx.get("chat_id") or "", "video": url}
                    if idx == 0 and caption:
                        payload["caption"] = caption
                    if stream in ("1", "0"):
                        payload["supports_streaming"] = (stream == "1")
                    add_reply(caption if idx == 0 and caption else "[视频] " + url[:80], "video", url)
                    res = call_api(token, "sendVideo", payload)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "视频发送失败")
                        error = step["detail"]
                        break
            elif ntype == "action.audio":
                items = split_media(p.get("audio", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                title = render_vars(p.get("title", ""), ctx)
                performer = render_vars(p.get("performer", ""), ctx)
                step["detail"] = "发送音频：" + (", ".join(items[:3])[:90] or "（未填音频地址）")
                for idx, url in enumerate(items):
                    payload = {"chat_id": ctx.get("chat_id") or "", "audio": url}
                    if idx == 0:
                        if caption:
                            payload["caption"] = caption
                        if title:
                            payload["title"] = title
                        if performer:
                            payload["performer"] = performer
                    add_reply(caption if idx == 0 and caption else "[音频] " + url[:80], "audio", url)
                    res = call_api(token, "sendAudio", payload)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "音频发送失败")
                        error = step["detail"]
                        break
            elif ntype == "action.document":
                doc = render_vars(str(p.get("document") or "").strip(), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                step["detail"] = "发送文件：" + (doc[:90] or "（未填文件地址）")
                if doc:
                    payload = {"chat_id": ctx.get("chat_id") or "", "document": doc}
                    if caption:
                        payload["caption"] = caption
                    add_reply(caption or "[文件] " + doc[:80], "document", doc)
                    res = call_api(token, "sendDocument", payload)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "文件发送失败")
                        error = step["detail"]
            elif ntype == "action.chataction":
                act = str(p.get("action") or "typing").strip() or "typing"
                step["detail"] = "状态提示：" + act
                res = call_api(token, "sendChatAction",
                               {"chat_id": ctx.get("chat_id") or "", "action": act})
                if not res.get("ok"):
                    step["status"] = "err"; step["detail"] = res.get("error", "状态发送失败")
                    error = step["detail"]
            elif ntype == "action.json":
                src = str(p.get("source") or "http_response")
                raw = ctx.get(src, "")
                obj = json_loads(raw, None) if isinstance(raw, str) else raw
                if obj is None:
                    obj = json_loads(ctx.get("http_response", ""), None)
                if obj is None:
                    step["status"] = "err"
                    step["detail"] = "来源内容不是有效 JSON，请先接入 HTTP 接口"
                    error = step["detail"]
                else:
                    path = str(p.get("path") or "").strip()
                    cur = obj
                    if path:
                        for seg in path.split("."):
                            seg = seg.strip()
                            if isinstance(cur, dict):
                                cur = cur.get(seg)
                            elif isinstance(cur, list):
                                try:
                                    cur = cur[int(seg)]
                                except (ValueError, IndexError):
                                    cur = None
                            else:
                                cur = None
                            if cur is None:
                                break
                    val = "" if cur is None else (json.dumps(cur, ensure_ascii=False)
                                                 if isinstance(cur, (dict, list)) else str(cur))
                    key = str(p.get("save_as") or "json_value").strip() or "json_value"
                    ctx.setdefault("vars", {})[key] = val
                    step["detail"] = "解析 vars." + key + " = " + (val[:120] or "（空）")
            elif ntype == "action.template":
                val = render_vars(p.get("text", ""), ctx)
                key = str(p.get("save_as") or "tpl").strip() or "tpl"
                ctx.setdefault("vars", {})[key] = val
                step["detail"] = "合成 vars." + key + " = " + (val[:120] or "（空）")
            elif ntype == "action.save_message":
                content = render_vars(p.get("content", ""), ctx) or ctx.get("text", "")
                tag = render_vars(p.get("tag", ""), ctx) or "用户消息"
                extra = {}
                if str(p.get("include_meta", "1")) != "0":
                    extra = {k: ctx.get(k, "") for k in
                             ("command", "args", "callback", "media_type", "file_id",
                              "file_name", "caption", "member_names") if ctx.get(k)}
                sid = save_record("user_message", tag, content, ctx, extra or None)
                step["detail"] = ("已保存用户消息 [" + tag + "]：" if sid else "保存失败：") + content[:120]
                if not sid:
                    step["status"] = "err"; error = step["detail"]
            elif ntype == "action.save_custom":
                content = render_vars(p.get("content", ""), ctx)
                tag = render_vars(p.get("tag", ""), ctx) or "自定义信息"
                extra = parse_kv(render_vars(p.get("extra", ""), ctx)) or None
                sid = save_record("custom", tag, content, ctx, extra)
                step["detail"] = ("已保存信息 [" + tag + "]：" if sid else "保存失败：") + content[:120]
                if not sid:
                    step["status"] = "err"; error = step["detail"]
            elif ntype == "action.save_db":
                conn_id = str(p.get("conn") or "").strip()
                tag = render_vars(p.get("tag", ""), ctx) or "数据库写入"
                pm_db = str(p.get("parse_mode") or "").strip()
                if pm_db not in ("HTML", "Markdown", "MarkdownV2"):
                    pm_db = ""
                tpl_db = str(p.get("template" + {"HTML": "_html", "Markdown": "_md",
                                                 "MarkdownV2": "_md2"}.get(pm_db, "")) or p.get("template") or "")
                tpl_db_text = render_vars(tpl_db, ctx) if tpl_db.strip() else ""
                if conn_id:
                    step["status"] = "err"
                    step["detail"] = ("独立运行包不支持导出配置的外部数据库连接（%s），"
                                      "请改用内置保存卡片或自行扩展" % conn_id)
                    error = step["detail"]
                else:
                    overrides = parse_kv(render_vars(p.get("override") or p.get("columns") or "", ctx))
                    columns = {"chat_id": ctx.get("chat_id", ""), "first_name": ctx.get("first_name", ""),
                               "username": ctx.get("username", ""),
                               "content": (tpl_db_text if tpl_db_text.strip()
                                           else (ctx.get("text") or ctx.get("caption", "")))[:MAX_TEXT],
                               "tag": tag, "created_at": str(int(time.time()))}
                    columns.update(overrides)
                    content = columns.get("content") or json.dumps(columns, ensure_ascii=False)[:MAX_TEXT]
                    sid = save_record("database", tag, content, ctx,
                                      {"table": "tgbot_saved", "fields": list(columns.keys())},
                                      "builtin/tgbot_saved")
                    if sid:
                        step["detail"] = ("已按字段名写入本地内置表 tgbot_saved（%d 个字段）"
                                          % len(columns))
                    else:
                        step["detail"] = "写入本地数据库失败"
                        step["status"] = "err"; error = step["detail"]
            elif ntype == "action.media_nav":
                media_nav_run(node, event, ctx, token, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.video_manage":
                video_manage_run(node, event, ctx, token, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.channel_manage":
                channel_manage_run(node, event, ctx, token, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.user_manage":
                user_manage_run(node, event, ctx, token, add_reply, step)
                if step.get("status") == "err":
                    error = step.get("detail", "")
            elif ntype == "action.edit_message":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                new_text = render_vars(p.get("text", ""), ctx)
                kb_raw = render_vars(p.get("keyboard", ""), ctx)
                markup = parse_keyboard(kb_raw, inline=True) if kb_raw.strip() else {}
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少消息 ID"
                    error = step["detail"]
                elif not new_text.strip() and not markup:
                    step["status"] = "err"; step["detail"] = "请填写新的消息内容或新内联按钮"
                    error = step["detail"]
                else:
                    method = "editMessageText" if new_text.strip() else "editMessageReplyMarkup"
                    payload = {"chat_id": ctx["chat_id"] or "",
                               "message_id": int(mid) if mid.isdigit() else mid}
                    if new_text.strip():
                        payload["text"] = new_text or " "
                        if markup:
                            payload["reply_markup"] = markup
                    else:
                        payload["reply_markup"] = markup
                    res = call_api(token, method, payload)
                    step["detail"] = "编辑消息 #" + mid + ("：" + new_text[:120] if new_text.strip() else "")
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "编辑消息失败")
                        error = step["detail"]
            elif ntype == "action.delete_message":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少消息 ID"
                    error = step["detail"]
                else:
                    res = call_api(token, "deleteMessage",
                                   {"chat_id": ctx["chat_id"] or "",
                                    "message_id": int(mid) if mid.isdigit() else mid})
                    step["detail"] = "删除消息 #" + mid
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "删除消息失败")
                        error = step["detail"]
            elif ntype == "action.answer_callback":
                alert = str(p.get("show_alert") or "否") == "是"
                tip = render_vars(p.get("text", ""), ctx) or "已处理"
                cb_id = ""
                try:
                    upd = event.get("update") if isinstance(event.get("update"), dict) else {}
                    cb_id = str((upd.get("callback_query") or {}).get("id") or "")
                except Exception:
                    cb_id = ""
                step["detail"] = "回调应答：" + tip[:120]
                if cb_id:
                    res = call_api(token, "answerCallbackQuery",
                                   {"callback_query_id": cb_id, "text": tip, "show_alert": alert})
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "回调应答失败")
                        error = step["detail"]
            elif ntype == "action.poll":
                question = render_vars(p.get("question", ""), ctx).strip()
                opts = [x.strip() for x in render_vars(p.get("options", ""), ctx).splitlines() if x.strip()]
                if not question or len(opts) < 2 or len(opts) > 10:
                    step["status"] = "err"; step["detail"] = "投票需要问题和 2-10 个选项"
                    error = step["detail"]
                else:
                    anon_pl = str(p.get("anonymous") or "匿名") != "实名"
                    multi_pl = str(p.get("multiple") or "单选") == "多选"
                    numbered_pl = "\n".join("%d. %s" % (i + 1, o) for i, o in enumerate(opts))
                    text = "📊 投票：" + question + "\n" + numbered_pl
                    tpl_pl, pm_pl = tpl_by_mode(p, "template")
                    if tpl_pl.strip():
                        text = render_vars(apply_tpl(tpl_pl, {
                            "question": question, "list": numbered_pl,
                            "options": "\n".join(opts), "count": str(len(opts)),
                            "anonymous": "匿名" if anon_pl else "实名",
                            "multiple": "多选" if multi_pl else "单选",
                        }), ctx)
                    add_reply(text, parse_mode=pm_pl if tpl_pl.strip() else "")
                    res = call_api(token, "sendPoll", {
                        "chat_id": ctx["chat_id"] or "", "question": question, "options": opts,
                        "is_anonymous": str(p.get("anonymous") or "匿名") != "实名",
                        "allows_multiple_answers": str(p.get("multiple") or "单选") == "多选"})
                    step["detail"] = "发送投票：" + question[:80]
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "投票发送失败")
                        error = step["detail"]
            elif ntype == "action.lottery_setup":
                is_test = str(event.get("source") or "") in ("test", "sim")
                admin_only_setup = str(p.get("admin_only_setup") or "是") == "是"
                if admin_only_setup and not is_test and \
                        str(ctx.get("user_id") or "") not in effective_admins({}, ctx):
                    step["status"] = "blocked"
                    step["detail"] = "非管理员设置被拦截"
                    add_reply("⛔ 仅管理员可以设置抽奖活动。", kind="text", send=True)
                else:
                    seed = lottery_campaign_params(dict(p, flow="发起抽奖"), ctx)
                    seed["_admin_only_setup"] = "是" if admin_only_setup else "否"
                    k = lset_key(nid, str(ctx.get("chat_id") or ""), str(ctx.get("user_id") or ""))
                    lset_del(k)
                    lset_save(k, chat_id=str(ctx.get("chat_id") or ""),
                              user_id=str(ctx.get("user_id") or ""), node_id=nid,
                              cfg=seed, step="menu", await_field="")
                    panel = lset_panel(lset_get(k) or {},
                                       "请点选下方按钮自定义抽奖条件，或点「✅ 立即发起抽奖」按当前设置开始。")
                    add_reply(panel["text"], kind="lottery", markup=panel["markup"], send=True)
                    step["detail"] = "打开抽奖设置向导：" + seed["title"]
            elif ntype == "action.lottery":
                if str(p.get("flow") or "即时开奖") == "发起抽奖":
                    cfg = lottery_campaign_params(p, ctx)
                    k = lottery_session_key(nid, ctx.get("chat_id", ""), cfg["tag"])
                    state = {"participants": [], "msg_counts": {}}
                    if cfg["join_mode"] == "按名单参与":
                        for nm, wt in lottery_entries(cfg["participants"], cfg["mode"] == "权重抽取"):
                            state["participants"].append({"id": "", "name": nm, "w": wt, "n": 1})
                    lot_session_save(k, chat_id=ctx.get("chat_id", ""), node_id=nid,
                                     tag=cfg["tag"], title=cfg["title"], status="open",
                                     draw_at=cfg["draw_at"], target_count=cfg["target_count"],
                                     params=cfg, state=state)
                    txt = lottery_desc_text(cfg, state, "open")
                    kb = lottery_markup(cfg, nid)
                    _camp_pm = cfg.get("parse_mode") if str(cfg.get("template") or "").strip() else ""
                    add_reply(txt, kind="lottery", markup=kb, send=True, parse_mode=_camp_pm)
                    # 仅管理员可点开奖时：群公告不显示开奖/进度按钮，另给管理员私聊发管理卡
                    _admin_note = ""
                    if cfg.get("admin_only_draw") and token:
                        _admin_kb = lottery_markup(cfg, nid, admin=True,
                                                   origin_chat=str(ctx.get("chat_id") or ""))
                        _admin_txt = "🔧 抽奖管理卡（仅管理员可见）\n" + txt
                        _admin_ids = [str(a.get("user_id")) for a in list_admins() if a.get("user_id")]
                        for _aid in _admin_ids:
                            try:
                                _adm_payload = {"chat_id": _aid, "text": _admin_txt,
                                                "reply_markup": _admin_kb}
                                if _camp_pm:
                                    _adm_payload["parse_mode"] = _camp_pm
                                _adm_res = call_api(token, "sendMessage", _adm_payload)
                                if not _adm_res.get("ok"):
                                    print("[管理卡发送失败] %s %s" %
                                          (_aid, _adm_res.get("error", "")), flush=True)
                            except Exception as _ae:
                                print("[管理卡发送异常] %s %s" % (_aid, _ae), flush=True)
                        _admin_note = " · 管理卡已私发 %d 位管理员" % len(_admin_ids)
                    sv = cfg["save_as"]
                    ctx["vars"][sv] = k
                    ctx["vars"][sv + ".id"] = k
                    ctx["vars"][sv + ".title"] = cfg["title"]
                    ctx["vars"][sv + ".status"] = "open"
                    ctx[sv] = k
                    step["detail"] = "发起抽奖：" + cfg["title"] + " · " + cfg["join_mode"] + \
                                     " · " + cfg["draw_trigger"] + _admin_note
                else:
                    ckey = str(nid) + "|" + str(ctx.get("chat_id") or "")
                    _cur_mode = str(p.get("mode") or "随机抽取") == "顺序轮流"
                    cur = 0
                    if _cur_mode:
                        try:
                            c = local_db()
                            c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_cursor "
                                      "(k TEXT PRIMARY KEY, v INTEGER, updated_at REAL)")
                            row = c.execute("SELECT v FROM tgbot_lottery_cursor WHERE k=?", (ckey,)).fetchone()
                            cur = int(row[0]) if row else 0
                            c.close()
                        except Exception:
                            cur = 0
                    lres = lottery_run(p, ctx, cur)
                    ltxt = lottery_text(lres)
                    tpl_lr, pm_lr = tpl_by_mode(p, "template")
                    if tpl_lr.strip():
                        _wins_lr = lres.get("winners") or []
                        ltxt = render_vars(apply_tpl(tpl_lr, {
                            "title": str(lres.get("title") or ""),
                            "mode": str(lres.get("mode") or ""),
                            "total": str(lres.get("total", 0)),
                            "count": str(len(_wins_lr)),
                            "winners": "、".join(_wins_lr),
                            "list": "\n".join("• " + str(w) for w in _wins_lr),
                            "range": "%s-%s" % (lres.get("lo", ""), lres.get("hi", "")),
                            "error": str(lres.get("error") or ""),
                            "desc": "", "join": "", "draw": "", "prizes": "",
                            "reason": str(lres.get("error") or ""),
                        }), ctx)
                    sv = lres["save_as"]
                    if lres["ok"]:
                        joined = "、".join(lres["winners"])
                        ctx["vars"][sv] = joined
                        ctx["vars"][sv + ".winners"] = joined
                        ctx["vars"][sv + ".winner"] = lres["winners"][0]
                        ctx["vars"][sv + ".count"] = str(len(lres["winners"]))
                        ctx["vars"][sv + ".total"] = str(lres["total"])
                        ctx["vars"][sv + ".mode"] = lres["mode"]
                        ctx[sv] = joined
                        if _cur_mode:
                            try:
                                c = local_db()
                                c.execute("CREATE TABLE IF NOT EXISTS tgbot_lottery_cursor "
                                          "(k TEXT PRIMARY KEY, v INTEGER, updated_at REAL)")
                                c.execute("INSERT INTO tgbot_lottery_cursor(k,v,updated_at) VALUES(?,?,?) "
                                          "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
                                          (ckey, int(lres["next_cursor"]), time.time()))
                                c.commit(); c.close()
                            except Exception:
                                pass
                        step["detail"] = "抽奖：" + lres["mode"] + " · " + joined[:120]
                    else:
                        step["status"] = "err"; step["detail"] = lres["error"]
                        error = step["detail"]
                    add_reply(ltxt, parse_mode=pm_lr if tpl_lr.strip() else "")
                    if token:
                        _lt_payload = {"chat_id": ctx["chat_id"] or "", "text": ltxt}
                        if tpl_lr.strip() and pm_lr:
                            _lt_payload["parse_mode"] = pm_lr
                        resp = call_api(token, "sendMessage", _lt_payload)
                        if not resp.get("ok"):
                            step["status"] = "err"; step["detail"] = resp.get("error", "抽奖结果发送失败")
                            error = step["detail"]
            elif ntype == "action.location":
                try:
                    lat = float(render_vars(p.get("latitude") or "0", ctx) or 0)
                    lng = float(render_vars(p.get("longitude") or "0", ctx) or 0)
                    bad = not (-90 <= lat <= 90 and -180 <= lng <= 180)
                except (ValueError, TypeError):
                    lat, lng, bad = 0.0, 0.0, True
                if bad:
                    step["status"] = "err"; step["detail"] = "经纬度格式不正确"
                    error = step["detail"]
                else:
                    title = render_vars(p.get("title", ""), ctx).strip()
                    add_reply("📍 位置" + ("：" + title if title else "") + "\n%.6f, %.6f" % (lat, lng))
                    res = call_api(token, "sendLocation",
                                   {"chat_id": ctx["chat_id"] or "", "latitude": lat, "longitude": lng})
                    step["detail"] = "发送位置：" + (title or "%.5f, %.5f" % (lat, lng))
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "位置发送失败")
                        error = step["detail"]
            elif ntype == "action.contact":
                phone = render_vars(p.get("phone_number", ""), ctx).strip()
                fn = render_vars(p.get("first_name", ""), ctx).strip() or "联系人"
                ln = render_vars(p.get("last_name", ""), ctx).strip()
                if not phone:
                    step["status"] = "err"; step["detail"] = "请填写联系人电话号码"
                    error = step["detail"]
                else:
                    add_reply("👤 联系人：" + (fn + " " + ln).strip() + "\n📞 " + phone)
                    res = call_api(token, "sendContact",
                                   {"chat_id": ctx["chat_id"] or "", "phone_number": phone,
                                    "first_name": fn, "last_name": ln})
                    step["detail"] = "发送联系人：" + phone
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "联系人发送失败")
                        error = step["detail"]
            elif ntype == "action.member_manage":
                act = str(p.get("action") or "禁言").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                uid_param = str(p.get("user_id") or "").strip()
                uid = render_vars(uid_param, ctx).strip()
                if not uid and not uid_param:
                    uid = str(ctx.get("user_id") or "")
                admins = group_admins(chat, p, ctx)
                ok_chat, why_chat = group_target_ok(chat)
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可操作群成员"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat or not uid:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID 或目标用户 ID"
                    error = step["detail"]
                else:
                    try:
                        minutes = max(0, int(float(p.get("minutes") or 10)))
                    except (ValueError, TypeError):
                        minutes = 10
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    uid_v = int(uid) if uid.lstrip("-").isdigit() else uid
                    until = 0 if minutes <= 0 else int(time.time()) + minutes * 60
                    if act == "禁言":
                        method = "restrictChatMember"
                        payload = {"chat_id": chat_v, "user_id": uid_v,
                                   "permissions": {"can_send_messages": False}, "until_date": until}
                    elif act == "解除禁言":
                        method = "restrictChatMember"
                        payload = {"chat_id": chat_v, "user_id": uid_v, "permissions": {
                            "can_send_messages": True, "can_send_audios": True,
                            "can_send_documents": True, "can_send_photos": True,
                            "can_send_videos": True, "can_send_video_notes": True,
                            "can_send_voice_notes": True, "can_send_polls": True,
                            "can_send_other_messages": True, "can_add_web_page_previews": True}}
                    elif act == "封禁":
                        method = "banChatMember"
                        payload = {"chat_id": chat_v, "user_id": uid_v, "until_date": 0}
                    elif act == "解除封禁":
                        method = "unbanChatMember"
                        payload = {"chat_id": chat_v, "user_id": uid_v, "only_if_banned": True}
                    elif act == "设为管理员":
                        method = "promoteChatMember"
                        payload = {"chat_id": chat_v, "user_id": uid_v,
                                   "can_manage_chat": True, "can_delete_messages": True,
                                   "can_manage_video_chats": True, "can_restrict_members": True,
                                   "can_promote_members": False, "can_change_info": True,
                                   "can_invite_users": True, "can_pin_messages": True,
                                   "can_manage_topics": True}
                    else:
                        method = "promoteChatMember"
                        payload = {"chat_id": chat_v, "user_id": uid_v,
                                   "can_manage_chat": False, "can_delete_messages": False,
                                   "can_manage_video_chats": False, "can_restrict_members": False,
                                   "can_promote_members": False, "can_change_info": False,
                                   "can_invite_users": False, "can_pin_messages": False,
                                   "can_manage_topics": False}
                    if act == "移出群聊":
                        res = call_api(token, "banChatMember",
                                       {"chat_id": chat_v, "user_id": uid_v, "until_date": 0})
                        if res.get("ok"):
                            call_api(token, "unbanChatMember",
                                     {"chat_id": chat_v, "user_id": uid_v, "only_if_banned": True})
                    else:
                        res = call_api(token, method, payload)
                    step["detail"] = "群成员管理：" + act + " · 用户 " + uid
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                        error = step["detail"]
                    else:
                        add_reply("🛡 " + step["detail"], send=True)
            elif ntype == "action.pin_message":
                act = str(p.get("action") or "置顶").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                ok_chat, why_chat = group_target_ok(chat)
                if not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat or not mid:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID 或消息 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    mid_v = int(mid) if mid.isdigit() else mid
                    if act == "置顶":
                        res = call_api(token, "pinChatMessage",
                                       {"chat_id": chat_v, "message_id": mid_v,
                                        "disable_notification": str(p.get("silent") or "否") == "是"})
                    else:
                        res = call_api(token, "unpinChatMessage",
                                       {"chat_id": chat_v, "message_id": mid_v})
                    step["detail"] = ("置顶消息 #" if act == "置顶" else "取消置顶消息 #") + mid
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                        error = step["detail"]
                    else:
                        add_reply("📌 " + step["detail"], send=True)
            elif ntype == "action.chat_info":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                uid = render_vars(p.get("user_id", ""), ctx).strip()
                save_as = str(p.get("save_as") or "chat_info").strip() or "chat_info"
                ok_chat, why_chat = group_target_ok(chat)
                if not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    if uid:
                        uid_v = int(uid) if uid.lstrip("-").isdigit() else uid
                        r = call_api(token, "getChatMember",
                                     {"chat_id": chat_v, "user_id": uid_v})
                        info = "" if not r.get("ok") else "群 %s 成员 %s 身份：%s" % (
                            chat, uid, (r.get("result") or {}).get("status") or "unknown")
                        if not r.get("ok"):
                            step["status"] = "err"; step["detail"] = r.get("error", "查询成员身份失败")
                            error = step["detail"]
                    else:
                        r = call_api(token, "getChat", {"chat_id": chat_v})
                        r2 = call_api(token, "getChatMemberCount", {"chat_id": chat_v})
                        c_sa = (r.get("result") or {}) if r.get("ok") else {}
                        cnt = r2.get("result") if r2.get("ok") else "未知"
                        info = _sa_chat_info_text(chat, c_sa, cnt)
                    if info:
                        ctx.setdefault("vars", {})[save_as] = info
                        add_reply("ℹ️ " + info, send=True)
                        step["detail"] = "信息写入 vars." + save_as + "：" + info[:120]
            elif ntype == "action.group_settings":
                act = str(p.get("action") or "修改群名称").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                admins = group_admins(chat, p, ctx)
                save_as = str(p.get("save_as") or "group_settings").strip() or "group_settings"
                ok_chat, why_chat = group_target_ok(chat)
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可修改群设置"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                else:
                    val = render_vars(p.get("value", ""), ctx).strip()
                    uid = render_vars(p.get("user_id", ""), ctx).strip()
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    result_txt = ""
                    method = ""
                    payload = {"chat_id": chat_v}
                    if act == "修改群名称":
                        if not val:
                            step["status"] = "err"; step["detail"] = "请填写新的群名称"
                            error = step["detail"]
                        else:
                            method, payload["title"] = "setChatTitle", val[:128]
                            result_txt = "✏️ 群名称已修改为：" + val[:128]
                    elif act == "修改群简介":
                        method, payload["description"] = "setChatDescription", val[:255]
                        result_txt = "✏️ 群简介已修改为：" + (val[:255] or "（清空）")
                    elif act == "生成邀请链接":
                        method = "exportChatInviteLink"
                    elif act == "全员禁言":
                        method = "setChatPermissions"
                        payload["permissions"] = {"can_send_messages": False}
                        result_txt = "🔇 已开启全员禁言"
                    elif act == "解除全员禁言":
                        method = "setChatPermissions"
                        payload["permissions"] = {
                            "can_send_messages": True, "can_send_audios": True,
                            "can_send_documents": True, "can_send_photos": True,
                            "can_send_videos": True, "can_send_video_notes": True,
                            "can_send_voice_notes": True, "can_send_polls": True,
                            "can_send_other_messages": True, "can_add_web_page_previews": True}
                        result_txt = "🔊 已解除全员禁言"
                    elif act == "允许正常发言":
                        method = "setChatPermissions"
                        payload["permissions"] = {
                            "can_send_messages": True, "can_send_audios": True,
                            "can_send_documents": True, "can_send_photos": True,
                            "can_send_videos": True, "can_send_video_notes": True,
                            "can_send_voice_notes": True, "can_send_polls": True,
                            "can_send_other_messages": True, "can_add_web_page_previews": True}
                        result_txt = "🔊 已允许全体成员正常发言"
                    elif act == "仅允许文字":
                        method = "setChatPermissions"
                        payload["permissions"] = {
                            "can_send_messages": True, "can_send_audios": False,
                            "can_send_documents": False, "can_send_photos": False,
                            "can_send_videos": False, "can_send_video_notes": False,
                            "can_send_voice_notes": False, "can_send_polls": False,
                            "can_send_other_messages": False, "can_add_web_page_previews": False}
                        result_txt = "✏️ 已设为仅允许文字消息（禁止媒体 / 链接 / 投票）"
                    elif act == "设置管理员头衔":
                        if not uid or not val:
                            step["status"] = "err"; step["detail"] = "请填写目标管理员 ID 与头衔"
                            error = step["detail"]
                        else:
                            method = "setChatAdministratorCustomTitle"
                            payload["user_id"] = int(uid) if uid.lstrip("-").isdigit() else uid
                            payload["custom_title"] = val[:16]
                            result_txt = "🏷 已设置管理员 %s 的头衔为：%s" % (uid, val[:16])
                    elif act == "管理员列表":
                        method = "getChatAdministrators"
                    elif act == "查看当前权限":
                        method = "getChat"
                    elif act == "同步群设置":
                        method = "sync"
                    else:
                        step["status"] = "err"; step["detail"] = "未知的群设置操作：" + act
                        error = step["detail"]
                    if not step.get("status") == "err":
                        if act == "同步群设置":
                            r_chat = call_api(token, "getChat", {"chat_id": chat_v})
                            if not r_chat.get("ok"):
                                step["status"] = "err"
                                step["detail"] = r_chat.get("error", "同步群设置失败")
                                error = step["detail"]
                            else:
                                c_sa = r_chat.get("result") if isinstance(r_chat.get("result"), dict) else {}
                                me_sa = call_api(token, "getMe", {})
                                me_id_sa = ((me_sa.get("result") or {}).get("id")) if me_sa.get("ok") else 0
                                bot_role_sa = ""
                                if me_id_sa:
                                    mb_sa = call_api(token, "getChatMember",
                                                     {"chat_id": chat_v, "user_id": me_id_sa})
                                    if mb_sa.get("ok"):
                                        st_sa = str((mb_sa.get("result") or {}).get("status") or "")
                                        bot_role_sa = {"creator": "群主", "administrator": "管理员",
                                                       "member": "成员", "restricted": "受限",
                                                       "left": "已离开", "kicked": "已移除"}.get(st_sa, st_sa or "未知")
                                result_txt = _sa_chat_sync_text(chat, c_sa, bot_role_sa)
                                add_reply(result_txt, send=True)
                                ctx.setdefault("vars", {})[save_as] = result_txt
                                step["detail"] = "群设置：同步群设置"
                        else:
                            res = call_api(token, method, payload)
                            if not res.get("ok"):
                                step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                                error = step["detail"]
                            else:
                                data = res.get("result")
                                if act == "生成邀请链接":
                                    result_txt = "🔗 群邀请链接：" + str(data or "")
                                elif act == "管理员列表":
                                    arr = data if isinstance(data, list) else []
                                    lines = []
                                    for ad in arr:
                                        au = ad.get("user") or {}
                                        anm = str(au.get("first_name") or au.get("username") or au.get("id") or "")
                                        role = "群主" if ad.get("status") == "creator" else \
                                            ("管理员" + (" · " + str(ad.get("custom_title")) if ad.get("custom_title") else ""))
                                        lines.append("• " + anm + "（" + role + "）")
                                    result_txt = "👑 管理员列表（%d 人）：\n" % len(arr) + ("\n".join(lines) if lines else "暂无")
                                elif act == "查看当前权限":
                                    cdata = data if isinstance(data, dict) else {}
                                    result_txt = "🔐 当前默认发言权限：" + _sa_chat_perm_state(cdata.get("permissions"))
                                if result_txt:
                                    add_reply(result_txt, send=True)
                                    ctx.setdefault("vars", {})[save_as] = result_txt
                                step["detail"] = "群设置：" + act
            elif ntype == "action.group_members":
                q_mem = render_vars(p.get("q", ""), ctx).strip().lower()
                role_lbl = str(p.get("role") or "全部").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                admins = group_admins(chat, p, ctx)
                save_as = str(p.get("save_as") or "group_members").strip() or "group_members"
                do_reply = str(p.get("reply") or "是").strip() != "否"
                ok_chat, why_chat = group_target_ok(chat)
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可查看群成员列表"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                else:
                    try:
                        lim_mem = max(1, min(int(float(p.get("limit") or 50)), 200))
                    except (TypeError, ValueError):
                        lim_mem = 50
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    r_adm = call_api(token, "getChatAdministrators", {"chat_id": chat_v})
                    arr = r_adm.get("result") if (r_adm.get("ok") and isinstance(r_adm.get("result"), list)) else []
                    members = []
                    for ad in arr:
                        au = (ad or {}).get("user") or {}
                        uid_m = str(au.get("id") or "")
                        if not uid_m:
                            continue
                        role_k = "owner" if ad.get("status") == "creator" else "admin"
                        nm = " ".join(x for x in (str(au.get("first_name") or ""),
                                                  str(au.get("last_name") or "")) if x).strip() \
                            or str(au.get("username") or uid_m)
                        members.append({"user_id": uid_m, "name": nm, "role": role_k,
                                        "username": str(au.get("username") or "")})
                    role_map = {"群主": "owner", "管理员": "admin", "机器人": "bot", "普通用户": "member"}
                    rk = role_map.get(role_lbl, "")
                    if rk in ("owner", "admin"):
                        members = [x for x in members if x["role"] == rk]
                    elif rk in ("bot", "member"):
                        members = []
                    if q_mem:
                        members = [x for x in members
                                   if q_mem in x["name"].lower() or q_mem in x["username"].lower()
                                   or q_mem in x["user_id"]]
                    members.sort(key=lambda x: (0 if x["role"] == "owner" else 1))
                    labels = {"owner": "群主", "admin": "管理员", "bot": "机器人", "member": "普通用户"}
                    lines = ["👥 群成员列表：共 %d 位（独立运行包仅根据群管理员表归纳）" % len(members)]
                    for x in members[:lim_mem]:
                        lines.append("• %s [%s]%s · ID %s" % (
                            x["name"], labels.get(x["role"], "管理员"),
                            ((" @" + x["username"]) if x["username"] else ""), x["user_id"]))
                    if not members:
                        lines.append("（没有符合条件的成员）")
                    if not r_adm.get("ok"):
                        lines.append("⚠ 读取群管理员表失败：" + str(r_adm.get("error") or ""))
                    summary = "\n".join(lines)[:3600]
                    if save_as:
                        ctx.setdefault("vars", {})[save_as] = summary
                        ctx["vars"][save_as + "_list"] = [dict(x) for x in members[:lim_mem]]
                    if do_reply:
                        add_reply(summary, send=True)
                    step["detail"] = "群成员列表：共 %d 位" % len(members)
            elif ntype == "action.query_messages":
                kw = render_vars(p.get("keyword", ""), ctx).strip()
                direction = {"收到": "in", "发出": "out"}.get(
                    str(p.get("direction") or "全部").strip(), "")
                try:
                    limit = max(1, min(int(float(p.get("limit") or 10)), 50))
                except (ValueError, TypeError):
                    limit = 10
                rows = []
                try:
                    with db() as c:
                        sql = ("SELECT direction, chat_id, text, created_at FROM tgbot_logs "
                               "WHERE direction IN ('in','out')")
                        args = []
                        if direction:
                            sql += " AND direction=?"
                            args.append(direction)
                        if kw:
                            sql += " AND (text LIKE ? OR chat_id LIKE ? OR detail LIKE ?)"
                            like = "%" + kw + "%"
                            args.extend([like, like, like])
                        sql += " ORDER BY created_at DESC LIMIT ?"
                        args.append(limit)
                        cols = [d[0] for d in c.execute(sql, args).description]
                        rows = [dict(zip(cols, r)) for r in c.execute(sql, args).fetchall()]
                except Exception:
                    rows = []
                lines = []
                for r in rows:
                    mark = "⇦" if r.get("direction") == "in" else "⇧"
                    try:
                        tm = time.strftime("%H:%M", time.localtime(float(r.get("created_at") or 0)))
                    except (ValueError, TypeError, OSError):
                        tm = "--:--"
                    lines.append("%s %s [%s] %s" % (
                        mark, tm, r.get("chat_id") or "-", (r.get("text") or "")[:120]))
                summary = ("共 %d 条匹配消息\n" % len(rows) + "\n".join(lines)) if rows else "没有匹配的消息记录"
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = summary
                    ctx["vars"][save_as + "_list"] = [dict(r) for r in rows]
                add_reply("🔎 " + summary[:3600])
                step["detail"] = "消息查询：命中 %d 条" % len(rows)
            elif ntype == "action.query_logs":
                kw = render_vars(p.get("keyword", ""), ctx).strip().lower()
                try:
                    limit = max(1, min(int(float(p.get("limit") or 10)), 50))
                except (ValueError, TypeError):
                    limit = 10
                logs = []
                try:
                    with db() as c:
                        cols = [d[0] for d in c.execute(
                            "SELECT * FROM tgbot_logs ORDER BY created_at DESC LIMIT 200").description]
                        logs = [dict(zip(cols, r)) for r in c.execute(
                            "SELECT * FROM tgbot_logs ORDER BY created_at DESC LIMIT 200").fetchall()]
                except Exception:
                    logs = []
                if kw:
                    logs = [l for l in logs if kw in (
                        str(l.get("text") or "") + " " + str(l.get("detail") or "") + " " +
                        str(l.get("direction") or "")).lower()]
                logs = logs[:limit]
                lines = []
                for l in logs:
                    try:
                        tm = time.strftime("%m-%d %H:%M", time.localtime(float(l.get("created_at") or 0)))
                    except (ValueError, TypeError, OSError):
                        tm = "--"
                    lines.append("%s [%s] %s" % (tm, l.get("direction") or "-",
                                                 (l.get("text") or l.get("detail") or "")[:120]))
                summary = ("共 %d 条匹配日志\n" % len(logs) + "\n".join(lines)) if logs else "没有匹配的运行日志"
                save_as = str(p.get("save_as") or "").strip()
                if save_as:
                    ctx.setdefault("vars", {})[save_as] = summary
                    ctx["vars"][save_as + "_list"] = [dict(l) for l in logs]
                add_reply("📋 " + summary[:3600])
                step["detail"] = "日志查询：命中 %d 条" % len(logs)
            elif ntype == "action.db_query":
                sql = render_vars(p.get("sql", ""), ctx).strip()
                try:
                    qlimit = max(1, min(int(float(p.get("limit") or 20)), 100))
                except (ValueError, TypeError):
                    qlimit = 20
                if not sql:
                    step["status"] = "err"; step["detail"] = "请填写只读 SQL 查询语句"
                    error = step["detail"]
                elif not re.match(r"^\s*(select|with|pragma)\b", sql, re.I):
                    step["status"] = "err"; step["detail"] = "只允许只读查询（SELECT / WITH / PRAGMA）"
                    error = step["detail"]
                else:
                    try:
                        with db() as c:
                            qs = sql[:2000]
                            if "limit" not in qs.lower():
                                qs += " LIMIT %d" % (qlimit + 1)
                            cur = c.execute(qs)
                            cols = [d[0] for d in (cur.description or [])]
                            rows = cur.fetchmany(qlimit)
                        header_line = " | ".join(str(x) for x in cols) if cols else ""
                        row_lines = [" | ".join(str(x) for x in tuple(r))[:300] for r in rows]
                        summary = ("查询返回 %d 行\n" % len(rows) + "\n".join(
                            ([header_line] if header_line else []) + row_lines)) if rows else "查询没有返回数据"
                        tpl_dq, pm_dq = tpl_by_mode(p, "template")
                        if tpl_dq.strip():
                            summary = render_vars(apply_tpl(tpl_dq, {
                                "count": str(len(rows)), "columns": header_line,
                                "header": header_line, "list": "\n".join(row_lines),
                            }), ctx)
                        save_as = str(p.get("save_as") or "").strip()
                        if save_as:
                            ctx.setdefault("vars", {})[save_as] = summary
                            _cols_dq = [str(c) for c in cols]
                            _rows_dict = []
                            for _r in rows:
                                _vals = [x for x in tuple(_r)]
                                _rows_dict.append({
                                    (_cols_dq[i] if i < len(_cols_dq) else str(i)): _vals[i]
                                    for i in range(min(len(_cols_dq), len(_vals)))
                                } if _cols_dq else list(_vals))
                            ctx["vars"][save_as + "_list"] = _rows_dict
                        add_reply((summary if tpl_dq.strip() else "🗄 " + summary)[:3600],
                                  parse_mode=pm_dq if tpl_dq.strip() else "")
                        step["detail"] = "数据库查询：返回 %d 行" % len(rows)
                    except Exception as ex:
                        step["status"] = "err"; step["detail"] = "SQL 执行失败：" + str(ex)[:120]
                        error = step["detail"]
            elif ntype == "action.copy_message":
                targets = [x.strip() for x in render_vars(p.get("chat_id", ""), ctx).replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [str(ctx.get("chat_id") or "")]
                frm = render_vars(p.get("from_chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not frm or not mid:
                    step["status"] = "err"; step["detail"] = "缺少来源聊天或消息 ID"
                    error = step["detail"]
                else:
                    ok_targets = []
                    for cid in targets:
                        res = call_api(token, "copyMessage", {
                            "chat_id": int(cid) if cid.lstrip("-").isdigit() else cid,
                            "from_chat_id": int(frm) if frm.lstrip("-").isdigit() else frm,
                            "message_id": int(mid) if mid.isdigit() else mid})
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "复制消息失败")
                            error = step["detail"]; break
                        ok_targets.append(cid)
                    if step.get("status") != "err":
                        step["detail"] = "复制消息 #%s → %s" % (mid, ", ".join(ok_targets)[:120])
            elif ntype == "action.edit_caption":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                cap = render_vars(p.get("caption", ""), ctx)
                kb_raw = render_vars(p.get("keyboard", ""), ctx)
                markup = parse_keyboard(kb_raw, inline=True) if kb_raw.strip() else {}
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少消息 ID"
                    error = step["detail"]
                elif not cap.strip() and not markup:
                    step["status"] = "err"; step["detail"] = "请填写新的说明文字或新内联按钮"
                    error = step["detail"]
                else:
                    payload = {"chat_id": ctx["chat_id"] or "", "message_id": int(mid) if mid.isdigit() else mid}
                    if cap.strip():
                        payload["caption"] = cap
                    if markup:
                        payload["reply_markup"] = markup
                    res = call_api(token, "editMessageCaption", payload)
                    step["detail"] = "编辑媒体说明 #" + mid
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "编辑媒体说明失败")
                        error = step["detail"]
            elif ntype == "action.voice":
                items = split_media(p.get("voice", ""), ctx)
                caption = render_vars(p.get("caption", ""), ctx)
                step["detail"] = "发送语音：" + (", ".join(items[:3])[:90] or "（未填语音地址）")
                for idx, url in enumerate(items):
                    payload = {"chat_id": ctx["chat_id"] or "", "voice": url}
                    if idx == 0 and caption:
                        payload["caption"] = caption
                    add_reply(caption if idx == 0 and caption else "[语音] " + url[:80], "audio", url)
                    res = call_api(token, "sendVoice", payload)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "语音发送失败")
                        error = step["detail"]; break
            elif ntype == "action.sticker":
                items = split_media(p.get("sticker", ""), ctx)
                step["detail"] = "发送贴纸：" + (", ".join(items[:3])[:90] or "（未填贴纸地址）")
                for url in items:
                    add_reply("[贴纸] " + url[:80], "photo", url)
                    res = call_api(token, "sendSticker",
                                   {"chat_id": ctx["chat_id"] or "", "sticker": url})
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "贴纸发送失败")
                        error = step["detail"]; break
            elif ntype == "action.venue":
                try:
                    lat = float(render_vars(p.get("latitude") or "0", ctx) or 0)
                    lng = float(render_vars(p.get("longitude") or "0", ctx) or 0)
                    bad_geo = not (-90 <= lat <= 90 and -180 <= lng <= 180)
                except (ValueError, TypeError):
                    lat, lng, bad_geo = 0.0, 0.0, True
                title = render_vars(p.get("title", ""), ctx).strip()
                address = render_vars(p.get("address", ""), ctx).strip()
                if bad_geo:
                    step["status"] = "err"; step["detail"] = "经纬度格式不正确（纬度 -90~90，经度 -180~180）"
                    error = step["detail"]
                elif not title or not address:
                    step["status"] = "err"; step["detail"] = "请填写地点名称与详细地址"
                    error = step["detail"]
                else:
                    add_reply("📍 地点：%s\n%s\n纬度 %.6f · 经度 %.6f" % (title, address, lat, lng))
                    res = call_api(token, "sendVenue",
                                   {"chat_id": ctx["chat_id"] or "", "latitude": lat, "longitude": lng,
                                    "title": title[:128], "address": address[:128]})
                    step["detail"] = "发送地点：" + title
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "地点发送失败")
                        error = step["detail"]
            elif ntype == "action.answer_inline":
                qid = str(ctx.get("inline_query_id") or "").strip()
                if not qid:
                    try:
                        upd = event.get("update") if isinstance(event.get("update"), dict) else {}
                        qid = str((upd.get("inline_query") or {}).get("id") or "")
                    except Exception:
                        qid = ""
                raw = render_vars(p.get("results", ""), ctx)
                results = []
                for i, line in enumerate([x.strip() for x in raw.replace("\r\n", "\n").split("\n") if x.strip()][:50]):
                    parts = [x.strip() for x in re.split(r"[|｜]", line)]
                    title = parts[0] if parts and parts[0] else ("结果 %d" % (i + 1))
                    content = parts[1] if len(parts) > 1 and parts[1] else title
                    desc = parts[2] if len(parts) > 2 else ""
                    item = {"type": "article", "id": str(i), "title": title[:64],
                            "input_message_content": {"message_content": {"type": "text", "text": content[:4000]}}}
                    if desc:
                        item["description"] = desc[:64]
                    results.append(item)
                if not qid:
                    step["status"] = "err"; step["detail"] = "缺少内联查询 ID"
                    error = step["detail"]
                elif not results:
                    step["status"] = "err"; step["detail"] = "请填写至少一条内联结果"
                    error = step["detail"]
                else:
                    try:
                        cache_time = max(0, min(int(float(p.get("cache_time") or 0)), 86400))
                    except (ValueError, TypeError):
                        cache_time = 300
                    res = call_api(token, "answerInlineQuery",
                                   {"inline_query_id": qid, "results": results, "cache_time": cache_time})
                    step["detail"] = "内联应答：返回 %d 条结果" % len(results)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "内联查询应答失败")
                        error = step["detail"]
            elif ntype == "action.react":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not chat or not mid:
                    step["status"] = "err"; step["detail"] = "缺少聊天 ID 或消息 ID"
                    error = step["detail"]
                else:
                    emoji = render_vars(p.get("emoji", ""), ctx).strip()
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    mid_v = int(mid) if mid.isdigit() else mid
                    reaction = [{"type": "emoji", "emoji": emoji}] if emoji else []
                    res = call_api(token, "setMessageReaction",
                                   {"chat_id": chat_v, "message_id": mid_v, "reaction": reaction})
                    step["detail"] = ("添加表情回应：" + emoji) if emoji else "清除消息回应"
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "消息回应失败")
                        error = step["detail"]
            elif ntype == "action.stop_poll":
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                name = str(p.get("save_as") or "poll_result").strip() or "poll_result"
                if not mid:
                    step["status"] = "err"; step["detail"] = "缺少投票消息 ID"
                    error = step["detail"]
                else:
                    mid_v = int(mid) if mid.isdigit() else mid
                    res = call_api(token, "stopPoll",
                                   {"chat_id": ctx["chat_id"] or "", "message_id": mid_v})
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "结束投票失败")
                        error = step["detail"]
                    else:
                        data = res.get("result") or {}
                        lines = []
                        for opt in (data.get("options") or []):
                            if isinstance(opt, dict):
                                lines.append("%s：%s 票" % (opt.get("text") or "", opt.get("voter_count") or 0))
                        summary = "投票已结束：" + str(data.get("question") or "") + \
                                  ("\n" + "\n".join(lines) if lines else "") + \
                                  "\n总投票人数：%s" % data.get("total_voter_count", 0)
                        tpl_sp, pm_sp = tpl_by_mode(p, "template")
                        if tpl_sp.strip():
                            summary = render_vars(apply_tpl(tpl_sp, {
                                "question": str(data.get("question") or ""),
                                "list": "\n".join(lines), "options": "\n".join(lines),
                                "count": str(len(lines)),
                                "total": str(data.get("total_voter_count", 0)),
                            }), ctx)
                        ctx.setdefault("vars", {})[name] = summary
                        add_reply(summary if tpl_sp.strip() else "📊 " + summary,
                                  parse_mode=pm_sp if tpl_sp.strip() else "")
                        step["detail"] = "结束投票 #" + mid + "，结果写入 vars." + name
            elif ntype == "action.quiz":
                question = render_vars(p.get("question", ""), ctx).strip()
                opts = [x.strip() for x in render_vars(p.get("options", ""), ctx).splitlines() if x.strip()]
                try:
                    correct = int(float(p.get("correct") or 1)) - 1
                except (ValueError, TypeError):
                    correct = -1
                if not question or len(opts) < 2 or len(opts) > 10:
                    step["status"] = "err"; step["detail"] = "测验需要填写题目和 2-10 个选项（每行一个）"
                    error = step["detail"]
                elif not (0 <= correct < len(opts)):
                    step["status"] = "err"; step["detail"] = "正确答案序号需在 1-%d 之间" % len(opts)
                    error = step["detail"]
                else:
                    expl = render_vars(p.get("explanation", ""), ctx).strip()
                    numbered_qz = "\n".join("%d. %s" % (i + 1, o) for i, o in enumerate(opts))
                    text = "❓ 测验：" + question + "\n" + numbered_qz
                    tpl_qz, pm_qz = tpl_by_mode(p, "template")
                    if tpl_qz.strip():
                        text = render_vars(apply_tpl(tpl_qz, {
                            "question": question, "list": numbered_qz,
                            "options": "\n".join(opts), "count": str(len(opts)),
                            "correct": str(correct + 1), "answer": opts[correct],
                            "explanation": expl,
                        }), ctx)
                    add_reply(text, parse_mode=pm_qz if tpl_qz.strip() else "")
                    payload = {"chat_id": ctx["chat_id"] or "", "question": question, "options": opts,
                               "type": "quiz", "correct_option_id": correct, "is_anonymous": True}
                    if expl:
                        payload["explanation"] = expl[:200]
                    res = call_api(token, "sendPoll", payload)
                    step["detail"] = "发送测验：" + question[:80]
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "测验发送失败")
                        error = step["detail"]
            elif ntype == "action.dice":
                emoji = render_vars(p.get("emoji", "🎲"), ctx).strip() or "🎲"
                name = str(p.get("save_as") or "dice").strip() or "dice"
                res = call_api(token, "sendDice", {"chat_id": ctx["chat_id"] or "", "emoji": emoji})
                if not res.get("ok"):
                    step["status"] = "err"; step["detail"] = res.get("error", "骰子发送失败")
                    error = step["detail"]
                else:
                    val = str((((res.get("result") or {}).get("dice") or {}).get("value")) or "")
                    ctx.setdefault("vars", {})[name] = val
                    step["detail"] = "发送骰子：%s → 点数 %s" % (emoji, val or "?")
            elif ntype == "action.pre_checkout":
                qid = str(ctx.get("pre_checkout_query_id") or "").strip()
                if not qid:
                    try:
                        upd = event.get("update") if isinstance(event.get("update"), dict) else {}
                        qid = str((upd.get("pre_checkout_query") or {}).get("id") or "")
                    except Exception:
                        qid = ""
                ok = str(p.get("ok") or "通过") != "拒绝"
                msg = render_vars(p.get("error_message", ""), ctx).strip()
                if not qid:
                    step["status"] = "err"; step["detail"] = "缺少预结算查询 ID"
                    error = step["detail"]
                else:
                    if not ok and not msg:
                        msg = "订单校验未通过，请稍后重试"
                    payload = {"pre_checkout_query_id": qid, "ok": ok}
                    if not ok:
                        payload["error_message"] = msg[:200]
                    res = call_api(token, "answerPreCheckoutQuery", payload)
                    step["detail"] = ("通过支付预结算" if ok else "拒绝支付预结算：" + msg[:80])
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "支付预结算应答失败")
                        error = step["detail"]
            elif ntype == "action.chat_picker":
                prefix = str(p.get("prefix") or "gm_sel").strip() or "gm_sel"
                title = render_vars(p.get("title", ""), ctx).strip() or "🤖 机器人已加入的群组 / 频道"
                mode = str(p.get("mode") or "我拉入的").strip()
                save_as = str(p.get("save_as") or "bot_chats").strip() or "bot_chats"
                pm_cp = str(p.get("parse_mode") or "").strip()
                if pm_cp not in ("HTML", "Markdown", "MarkdownV2"):
                    pm_cp = ""
                tpl_cp = str(p.get("template" + {"HTML": "_html", "Markdown": "_md",
                                                 "MarkdownV2": "_md2"}.get(pm_cp, "")) or p.get("template") or "")
                uid = str(ctx.get("user_id") or "")
                g_admins = set(str(a.get("user_id")) for a in list_admins())
                rows_all = list_bot_chats(True, 50)
                if mode != "全部已加入" and uid not in g_admins:
                    rows = [r for r in rows_all
                            if not str(r.get("added_by") or "").strip()
                            or str(r.get("added_by") or "") == uid]
                else:
                    rows = rows_all
                item_lines = []
                for r in rows:
                    nm = str(r.get("title") or r.get("username") or r.get("chat_id") or "")
                    kind = {"channel": "📢 频道", "supergroup": "👥 超级群",
                            "group": "👥 群组"}.get(str(r.get("chat_type") or ""), "👥 群组")
                    item_lines.append("• %s（%s · %s）" % (nm, kind, r.get("chat_id")))
                _tip_cp = ("请点击下方按钮选择要管理的群组 / 频道：" if rows
                           else "请先把机器人拉进群聊或频道（并设为管理员），再回来查看。")
                _list_cp = "\n".join(item_lines) if item_lines else "还没有可管理的群组 / 频道。"
                lines = [title, ""]
                if rows:
                    lines.extend(item_lines)
                    lines.append("")
                    lines.append(_tip_cp)
                else:
                    lines.append(_list_cp)
                    lines.append(_tip_cp)
                summary = "\n".join(lines)
                if tpl_cp.strip():
                    _tpl_cp = (tpl_cp.replace("{{title}}", title)
                               .replace("{{total}}", str(len(rows)))
                               .replace("{{list}}", _list_cp)
                               .replace("{{tip}}", _tip_cp))
                    summary = render_vars(_tpl_cp, ctx)
                ctx.setdefault("vars", {})[save_as] = summary
                ctx["vars"][save_as + "_list"] = [
                    {"chat_id": str(r.get("chat_id") or ""),
                     "title": str(r.get("title") or r.get("username") or r.get("chat_id") or ""),
                     "username": str(r.get("username") or ""),
                     "chat_type": str(r.get("chat_type") or "")}
                    for r in rows
                ]
                kb = None
                if rows:
                    btns = []
                    for r in rows:
                        nm = str(r.get("title") or r.get("username") or r.get("chat_id") or "")
                        data = (prefix + ":" + str(r.get("chat_id") or ""))[:64]
                        btns.append({"text": (nm[:28] or str(r.get("chat_id"))), "callback_data": data})
                    kb = {"inline_keyboard": [[b] for b in btns]}
                step["detail"] = "已加入群组列表：%d 个" % len(rows)
                add_reply(summary[:3600], markup=kb or {}, send=True,
                          parse_mode=pm_cp if tpl_cp.strip() else "")
            elif ntype == "action.forum_topic":
                act = str(p.get("action") or "创建话题").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                admins = group_admins(chat, p, ctx)
                ok_chat, why_chat = group_target_ok(chat)
                save_as = str(p.get("save_as") or "topic").strip() or "topic"
                name = render_vars(p.get("name", ""), ctx).strip()
                if name in ("-", "无", "不命名"):
                    name = ""
                tid_raw = render_vars(str(p.get("topic_id") or ""), ctx).strip()
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可管理话题"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 ID"
                    error = step["detail"]
                elif act in ("创建话题", "编辑话题") and not name:
                    step["status"] = "err"; step["detail"] = "请填写话题名称"
                    error = step["detail"]
                elif act != "创建话题" and not tid_raw:
                    step["status"] = "err"; step["detail"] = "请填写话题 ID（message_thread_id）"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    tid_v = int(tid_raw) if tid_raw.isdigit() else tid_raw
                    method = {"创建话题": "createForumTopic", "编辑话题": "editForumTopic",
                              "关闭话题": "closeForumTopic", "重开话题": "reopenForumTopic",
                              "删除话题": "deleteForumTopic"}.get(act, "")
                    payload = {"chat_id": chat_v}
                    if act == "创建话题":
                        payload["name"] = name[:128]
                    else:
                        payload["message_thread_id"] = tid_v
                        if act == "编辑话题":
                            payload["name"] = name[:128]
                    res = call_api(token, method, payload)
                    if not res.get("ok"):
                        _err = str(res.get("error") or (act + "失败"))
                        step["status"] = "err"; step["detail"] = _err
                        error = _err
                        if act == "创建话题":
                            add_reply("❌ 创建话题失败：" + _err +
                                      "\n提示：创建话题需要群已开启「话题」功能，并把机器人设为管理员且授予「管理话题」权限。",
                                      send=True)
                        else:
                            add_reply("❌ " + act + "失败：" + _err, send=True)
                    else:
                        data = res.get("result") or {}
                        if act == "创建话题":
                            tid_new = data.get("message_thread_id") if isinstance(data, dict) else ""
                            ctx.setdefault("vars", {})[save_as] = str(tid_new or "")
                            step["detail"] = "创建话题：%s（ID %s）" % (name[:60], tid_new)
                        else:
                            step["detail"] = act + " #" + str(tid_raw)
                        add_reply("💬 " + step["detail"], send=True)
            elif ntype == "action.purge_messages":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                admins = group_admins(chat, p, ctx)
                ok_chat, why_chat = group_target_ok(chat)
                raw = render_vars(p.get("message_ids", ""), ctx)
                ids = []
                for seg in re.split(r"[\s,，;；]+", raw):
                    s = seg.strip()
                    if s and s.lstrip("-").isdigit():
                        v = int(s)
                        if v not in ids:
                            ids.append(v)
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可批量删除消息"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                elif not ids:
                    step["status"] = "err"; step["detail"] = "请填写要删除的消息 ID"
                    error = step["detail"]
                else:
                    ids = ids[:100]
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    res = call_api(token, "deleteMessages",
                                   {"chat_id": chat_v, "message_ids": ids})
                    step["detail"] = "批量删除 %d 条消息" % len(ids)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "批量删除失败")
                        error = step["detail"]
                    else:
                        add_reply("🗑 " + step["detail"], send=True)
            elif ntype == "action.invite_link":
                act = str(p.get("action") or "创建邀请链接").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                admins = group_admins(chat, p, ctx)
                ok_chat, why_chat = group_target_ok(chat)
                save_as = str(p.get("save_as") or "invite_link").strip() or "invite_link"
                link = render_vars(p.get("link", ""), ctx).strip()
                name = render_vars(p.get("name", ""), ctx).strip()
                if name in ("-", "无", "不命名"):
                    name = ""
                try:
                    expire_secs = max(0, int(float(p.get("expire_seconds") or 0)))
                except (ValueError, TypeError):
                    expire_secs = 0
                try:
                    member_limit = max(0, int(float(p.get("member_limit") or 0)))
                except (ValueError, TypeError):
                    member_limit = 0
                need_approve = str(p.get("creates_join_request") or "否") == "是"
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可管理邀请链接"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                elif act != "创建邀请链接" and not link:
                    step["status"] = "err"; step["detail"] = "请填写要编辑 / 撤销的邀请链接"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    payload = {"chat_id": chat_v}
                    if act == "创建邀请链接":
                        method = "createChatInviteLink"
                        if name:
                            payload["name"] = name[:32]
                        if expire_secs > 0:
                            payload["expire_date"] = int(time.time()) + expire_secs
                        if member_limit > 0:
                            payload["member_limit"] = member_limit
                        if need_approve:
                            payload["creates_join_request"] = True
                    elif act == "编辑邀请链接":
                        method = "editChatInviteLink"
                        payload["invite_link"] = link
                        if name:
                            payload["name"] = name[:32]
                        if expire_secs > 0:
                            payload["expire_date"] = int(time.time()) + expire_secs
                        if member_limit > 0:
                            payload["member_limit"] = member_limit
                        payload["creates_join_request"] = need_approve
                    else:
                        method = "revokeChatInviteLink"
                        payload["invite_link"] = link
                    res = call_api(token, method, payload)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", act + "失败")
                        error = step["detail"]
                    else:
                        data = res.get("result") or {}
                        if act == "撤销邀请链接":
                            ctx.setdefault("vars", {})[save_as] = ""
                            step["detail"] = "撤销邀请链接：" + link[:80]
                        else:
                            out = str(data.get("invite_link") or "") if isinstance(data, dict) else str(data or "")
                            ctx.setdefault("vars", {})[save_as] = out
                            step["detail"] = act + "：" + out[:120]
                        add_reply("🔗 " + step["detail"], send=True)
            elif ntype == "action.leave_chat":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                admins = group_admins(chat, p, ctx)
                ok_chat, why_chat = group_target_ok(chat)
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可执行退出操作"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif not ok_chat:
                    step["status"] = "blocked"; step["detail"] = "目标群拦截：" + why_chat
                    add_reply("⛔ " + why_chat, send=True)
                elif not chat:
                    step["status"] = "err"; step["detail"] = "缺少群 / 频道 ID"
                    error = step["detail"]
                else:
                    chat_v = int(chat) if chat.lstrip("-").isdigit() else chat
                    res = call_api(token, "leaveChat", {"chat_id": chat_v})
                    step["detail"] = "退出群组 / 频道：" + str(chat)
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "退出失败")
                        error = step["detail"]
                    else:
                        mark_bot_chat_left(chat, "left")
            elif ntype == "action.announce":
                targets = [x.strip() for x in render_vars(p.get("chat_id", ""), ctx).replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [str(ctx.get("chat_id") or "")]
                text = render_vars(p.get("text", ""), ctx)
                pm = (p.get("parse_mode") or "").strip()
                kb = parse_keyboard(render_vars(p.get("keyboard", ""), ctx), layout=p.get("layout", "auto"))
                silent = str(p.get("silent") or "否") == "是"
                pin = str(p.get("pin") or "置顶") == "置顶"
                name = str(p.get("save_as") or "announce_msg_id").strip() or "announce_msg_id"
                admins_a = set(effective_admins(p, ctx))
                for cid in targets:
                    _rec_a = bot_chat_allowed(cid)
                    if _rec_a and _rec_a.get("added_by"):
                        admins_a.add(str(_rec_a["added_by"]))
                bad_tg = ""
                for cid in targets:
                    if cid and not bot_chat_allowed(cid):
                        bad_tg = cid
                        break
                if admins_a and str(ctx.get("user_id") or "") not in admins_a:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可发布公告"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif bad_tg:
                    step["status"] = "blocked"
                    step["detail"] = "目标群拦截：仅可向已将机器人拉入的群组 / 频道发布公告（%s 不在列表中）" % bad_tg
                    add_reply("⛔ " + step["detail"], send=True)
                elif not text.strip():
                    step["status"] = "err"; step["detail"] = "公告内容不能为空"
                    error = step["detail"]
                elif not any(x.strip() for x in targets):
                    step["status"] = "err"; step["detail"] = "缺少目标群 / 频道 ID"
                    error = step["detail"]
                else:
                    ids = []
                    for cid in targets:
                        cid = cid.strip()
                        if not cid:
                            continue
                        chat_v = int(cid) if cid.lstrip("-").isdigit() else cid
                        payload = {"chat_id": chat_v, "text": text or " "}
                        if pm:
                            payload["parse_mode"] = pm
                        if kb:
                            payload["reply_markup"] = kb
                        if silent:
                            payload["disable_notification"] = True
                        add_reply(text, markup=kb)
                        res = call_api(token, "sendMessage", payload)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "公告发送失败")
                            error = step["detail"]; break
                        mid = (res.get("result") or {}).get("message_id") if isinstance(res.get("result"), dict) else ""
                        if pin and mid:
                            r2 = call_api(token, "pinChatMessage",
                                          {"chat_id": chat_v, "message_id": mid,
                                           "disable_notification": silent})
                            if not r2.get("ok"):
                                step["status"] = "err"; step["detail"] = r2.get("error", "公告置顶失败")
                                error = step["detail"]; break
                        ids.append(str(mid or ""))
                    if step.get("status") != "err":
                        if ids:
                            ctx.setdefault("vars", {})[name] = ",".join(ids)
                        step["detail"] = "发布公告 → %s%s" % (
                            ", ".join(x for x in targets if x)[:80], "（已置顶）" if pin else "")
            elif ntype == "action.announce_media":
                targets = [x.strip() for x in render_vars(p.get("chat_id", ""), ctx).replace("，", ",").split(",") if x.strip()]
                if not targets:
                    targets = [str(ctx.get("chat_id") or "")]
                mt = str(p.get("media_type") or "图片").strip() or "图片"
                media = render_vars(p.get("media", ""), ctx).strip()
                caption = render_vars(p.get("caption", ""), ctx)
                if caption.strip() == "-":
                    caption = ""
                pm = (p.get("parse_mode") or "").strip()
                kb = parse_keyboard(render_vars(p.get("keyboard", ""), ctx), layout=p.get("layout", "auto"))
                silent = str(p.get("silent") or "否") == "是"
                pin = str(p.get("pin") or "置顶") == "置顶"
                name = str(p.get("save_as") or "announce_msg_id").strip() or "announce_msg_id"
                admins_m = set(effective_admins(p, ctx))
                for cid in targets:
                    _rec_m = bot_chat_allowed(cid)
                    if _rec_m and _rec_m.get("added_by"):
                        admins_m.add(str(_rec_m["added_by"]))
                bad_tgm = ""
                for cid in targets:
                    if cid and not bot_chat_allowed(cid):
                        bad_tgm = cid
                        break
                if admins_m and str(ctx.get("user_id") or "") not in admins_m:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可发布图文公告"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
                elif bad_tgm:
                    step["status"] = "blocked"
                    step["detail"] = "目标群拦截：仅可向已将机器人拉入的群组 / 频道发布公告（%s 不在列表中）" % bad_tgm
                    add_reply("⛔ " + step["detail"], send=True)
                elif not media:
                    step["status"] = "err"; step["detail"] = "请填写图片 / 视频 / 文件的地址或 file_id"
                    error = step["detail"]
                elif not any(x.strip() for x in targets):
                    step["status"] = "err"; step["detail"] = "缺少目标群 / 频道 ID"
                    error = step["detail"]
                else:
                    method, field, kind = {"图片": ("sendPhoto", "photo", "photo"),
                                           "视频": ("sendVideo", "video", "video"),
                                           "文件": ("sendDocument", "document", "document")}.get(
                        mt, ("sendPhoto", "photo", "photo"))
                    ids = []
                    for cid in targets:
                        cid = cid.strip()
                        if not cid:
                            continue
                        chat_v = int(cid) if cid.lstrip("-").isdigit() else cid
                        payload = {"chat_id": chat_v, field: media}
                        if caption:
                            payload["caption"] = caption
                        if pm:
                            payload["parse_mode"] = pm
                        if kb:
                            payload["reply_markup"] = kb
                        if silent:
                            payload["disable_notification"] = True
                        add_reply(caption or ("[公告%s] " % mt) + media[:80], kind, media)
                        res = call_api(token, method, payload)
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", mt + "公告发送失败")
                            error = step["detail"]; break
                        mid = (res.get("result") or {}).get("message_id") if isinstance(res.get("result"), dict) else ""
                        if pin and mid:
                            r2 = call_api(token, "pinChatMessage",
                                          {"chat_id": chat_v, "message_id": mid,
                                           "disable_notification": silent})
                            if not r2.get("ok"):
                                step["status"] = "err"; step["detail"] = r2.get("error", "公告置顶失败")
                                error = step["detail"]; break
                        ids.append(str(mid or ""))
                    if step.get("status") != "err":
                        if ids:
                            ctx.setdefault("vars", {})[name] = ",".join(ids)
                        step["detail"] = "发布图文公告（%s）→ %s%s" % (
                            mt, ", ".join(x for x in targets if x)[:80], "（已置顶）" if pin else "")
            elif ntype == "action.media_stats":
                dp = render_vars(p.get("dir_path", ""), ctx).strip()
                name = str(p.get("save_as") or "media_stats").strip() or "media_stats"
                recursive = str(p.get("recursive") or "是") != "否"
                if not dp:
                    step["status"] = "err"; step["detail"] = "未填写媒体目录"
                    error = step["detail"]
                elif not os.path.isdir(dp):
                    step["status"] = "err"; step["detail"] = "目录不存在或不可读：" + dp
                    error = step["detail"]
                else:
                    photo_ext = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
                    video_ext = {".mp4", ".mkv", ".avi", ".mov", ".webm", ".ts", ".flv",
                                 ".wmv", ".m4v", ".mpg", ".mpeg", ".3gp"}
                    audio_ext = {".mp3", ".wav", ".flac", ".aac", ".ogg", ".m4a", ".opus", ".wma"}
                    counts = {"photo": 0, "video": 0, "audio": 0, "other": 0}
                    total = 0
                    total_size = 0
                    try:
                        walker = os.walk(dp) if recursive else [(dp, [], os.listdir(dp))]
                        for root, _dirs, files in walker:
                            for fn in files:
                                fp = os.path.join(root, fn)
                                if not os.path.isfile(fp):
                                    continue
                                try:
                                    total_size += os.path.getsize(fp)
                                except OSError:
                                    pass
                                total += 1
                                ext = os.path.splitext(fn)[1].lower()
                                if ext in photo_ext:
                                    counts["photo"] += 1
                                elif ext in video_ext:
                                    counts["video"] += 1
                                elif ext in audio_ext:
                                    counts["audio"] += 1
                                else:
                                    counts["other"] += 1
                    except OSError as ex:
                        step["status"] = "err"; step["detail"] = "读取目录失败：" + str(ex)[:100]
                        error = step["detail"]
                    if step.get("status") != "err":
                        summary = ("📁 媒体目录统计：%s\n文件总数：%d · 总大小：%.1fMB\n"
                                   "图片 %d · 视频 %d · 音频 %d · 其他 %d" % (
                                       dp, total, total_size / 1048576.0, counts["photo"],
                                       counts["video"], counts["audio"], counts["other"]))
                        ctx.setdefault("vars", {})[name] = summary
                        add_reply(summary)
                        step["detail"] = "统计写入 vars.%s：%d 个文件" % (name, total)
            elif ntype == "action.data_stats":
                name = str(p.get("save_as") or "data_stats").strip() or "data_stats"
                counts = {"saved": 0, "users": 0, "messages": 0, "logs": 0}
                try:
                    with db() as c:
                        for key, sql in (
                                ("saved", "SELECT COUNT(*) FROM tgbot_saved"),
                                ("users", "SELECT COUNT(*) FROM tgbot_users"),
                                ("messages", "SELECT COUNT(*) FROM tgbot_logs WHERE direction IN ('in','out')"),
                                ("logs", "SELECT COUNT(*) FROM tgbot_logs")):
                            try:
                                row = c.execute(sql).fetchone()
                                counts[key] = int(row[0] if row else 0)
                            except Exception:
                                counts[key] = 0
                except Exception as ex:
                    step["status"] = "err"; step["detail"] = "统计失败：" + str(ex)[:100]
                    error = step["detail"]
                if step.get("status") != "err":
                    summary = "📊 数据统计\n用户：%d · 消息：%d · 保存记录：%d · 日志：%d" % (
                        counts["users"], counts["messages"], counts["saved"], counts["logs"])
                    ctx.setdefault("vars", {})[name] = summary
                    add_reply(summary)
                    step["detail"] = "统计写入 vars." + name
            elif ntype == "action.translate":
                src = render_vars(p.get("text", ""), ctx)
                lang = str(p.get("target_lang") or "英文").strip()
                name = str(p.get("save_as") or "translate").strip() or "translate"
                if not src.strip():
                    step["status"] = "err"; step["detail"] = "待翻译文本为空"
                    error = step["detail"]
                else:
                    result = ai_reply({
                        "prompt": "你是专业翻译，请把用户文本翻译成%s，只输出译文，不要解释。" % lang,
                        "api_base": p.get("api_base", ""), "api_key": p.get("api_key", ""),
                        "model": p.get("model", "")}, {"text": src})
                    ctx.setdefault("vars", {})[name] = result
                    step["detail"] = "翻译写入 vars." + name + "：" + result[:100]
                    if str(p.get("send") or "否") == "是":
                        add_reply(result)
                        res = call_api(token, "sendMessage",
                                       {"chat_id": ctx["chat_id"] or "", "text": result or " "})
                        if not res.get("ok"):
                            step["status"] = "err"; step["detail"] = res.get("error", "翻译结果发送失败")
                            error = step["detail"]
            elif ntype.startswith("trigger."):
                step["detail"] = "触发器命中，开始执行下游节点"
            else:
                step["detail"] = "未知节点类型：" + ntype
            if edge_vars:
                _ed = "，".join(str(k) + "=" + str(v)[:40] for k, v in edge_vars.items())
                step["detail"] = (str(step.get("detail") or "") + " · 连线数据 {" + _ed[:200] + "}").lstrip(" ·")
            steps.append(step)
            if branch == "__break__":
                _bl = str(ctx.get("_break_loop") or "")
                if _bl:
                    _snap_b = dict(ctx)
                    _snap_b["vars"] = dict(ctx.get("vars") or {})
                    q.append((_bl, "__break__", _snap_b, {}))
                continue
            snap = dict(ctx)
            snap["vars"] = dict(ctx.get("vars") or {})
            for e in outgoing.get(nid, []):
                child_vars = edge_data(e.get("data"), ctx)
                if branch:
                    b = e.get("branch") or "yes"
                    if b != branch:
                        continue
                    q.append((e["to"], b, snap, child_vars))
                else:
                    q.append((e["to"], "", snap, child_vars))
        except Exception as e:
            step["status"] = "err"
            step["detail"] = "节点执行出错：" + str(e)[:200]
            error = step["detail"]
            steps.append(step)
    if error:
        say("err", error, ctx.get("chat_id", ""))
    return {"ok": not error, "matched": True, "steps": steps, "replies": [], "error": error}


def _standalone_canvases():
    raw = CONFIG.get("canvases") if isinstance(CONFIG, dict) else None
    out = []
    if isinstance(raw, list):
        for i, c in enumerate(raw):
            if not isinstance(c, dict):
                continue
            g = c.get("graph")
            if isinstance(g, dict) and isinstance(g.get("nodes"), list) \
                    and isinstance(g.get("edges"), list):
                out.append({"id": str(c.get("id") or ("canvas%d" % (i + 1))),
                            "name": str(c.get("name") or ("画布 %d" % (i + 1))),
                            "graph": g})
    if not out:
        g = CONFIG.get("graph") or {"nodes": [], "edges": []}
        out.append({"id": "main", "name": "主画布", "graph": g})
    return out


def run_graph(event):
    canvases = _standalone_canvases()
    if len(canvases) <= 1:
        return _run_single_graph(event, canvases[0]["graph"], canvases)
    order = list(canvases)
    probe = []
    ev = event or {}
    _start = str(ev.get("_start") or "").strip()
    if _start:
        probe.append(_start)
    else:
        try:
            _p = input_get(str(ev.get("chat_id") or ""), str(ev.get("user_id") or ""))
        except Exception:
            _p = None
        if _p:
            probe.append(str(_p.get("next_node") or ""))
            probe.append(str(_p.get("node_id") or ""))
    probe = [x for x in probe if x]
    if probe:
        hit = None
        for c in canvases:
            nids = {str(n.get("id") or "") for n in (c["graph"].get("nodes") or [])
                    if isinstance(n, dict)}
            if any(x in nids for x in probe):
                hit = c
                break
        if hit is not None:
            order = [hit] + [c for c in canvases if c is not hit]
    first = None
    for c in order:
        res = _run_single_graph(event, c["graph"], canvases)
        if res.get("matched"):
            return res
        if first is None:
            first = res
    return first or {"ok": True, "matched": False, "steps": [], "replies": [], "error": ""}


# ---------------------------------------------------------------------------
# 入站解析
# ---------------------------------------------------------------------------

def base_event(ev_type, **extra):
    ev = {
        "type": ev_type, "source": "telegram",
        "chat_id": "", "chat_type": "", "message_id": "", "user_id": "",
        "first_name": "", "username": "", "command": "", "args": "",
        "text": "", "callback": "", "media_type": "", "file_id": "",
        "file_name": "", "caption": "", "member_names": "",
        "change": "", "change_label": "", "new_title": "",
        "old_chat_id": "", "new_chat_id": "",
        "pinned_text": "", "pinned_message_id": "", "topic_name": "",
        "old_status": "", "new_status": "",
        "operator_id": "", "operator_name": "",
        "query": "", "inline_query_id": "", "result_id": "",
        "poll_id": "", "option_ids": "", "emojis": "", "old_emojis": "",
        "web_app_data": "", "button_text": "",
        "request_id": "", "user_ids": "", "shared_chat_id": "",
        "invoice_payload": "", "currency": "", "total_amount": "",
        "pre_checkout_query_id": "", "shipping_query_id": "",
        "shipping_country": "", "update": {},
        "business_connection_id": "", "is_enabled": "", "can_reply": "",
        "message_ids": "", "poll_question": "", "paid_media_payload": "",
        "boost_id": "",
    }
    ev.update(extra)
    return ev


def event_from_update(upd):
    if not isinstance(upd, dict):
        return {}
    if "callback_query" in upd:
        cq = upd["callback_query"] or {}
        frm = cq.get("from") or {}
        msg = cq.get("message") or {}
        chat = msg.get("chat") or {}
        cb_data = str(cq.get("data") or "")
        # 内联按钮的 callback_data 写成 /命令 时视同发送该命令（与后台引擎一致）
        cmd, args = "", ""
        if cb_data.startswith("/"):
            parts = cb_data.split(None, 1)
            cmd = parts[0].split("@")[0].lower()
            args = parts[1] if len(parts) > 1 else ""
        return {"type": "callback", "source": "telegram",
                "callback": cb_data,
                "text": str(msg.get("text") or cb_data or ""),
                "message_id": str(msg.get("message_id") or ""),
                "chat_id": str(chat.get("id") or ""),
                "chat_type": str(chat.get("type") or ""),
                "user_id": str(frm.get("id") or ""),
                "first_name": str(frm.get("first_name") or ""),
                "username": str(frm.get("username") or ""),
                "command": cmd, "args": args, "update": upd}
    if "business_connection" in upd:
        bc = upd.get("business_connection") or {}
        user = bc.get("user") or {}
        is_en = bool(bc.get("is_enabled"))
        return base_event("business_connection",
                          business_connection_id=str(bc.get("id") or ""),
                          user_id=str(user.get("id") or ""),
                          first_name=str(user.get("first_name") or user.get("username") or ""),
                          username=str(user.get("username") or ""),
                          is_enabled="1" if is_en else "",
                          can_reply="1" if bc.get("can_reply") else "",
                          change="enabled" if is_en else "disabled",
                          change_label="已连接" if is_en else "已断开",
                          text="商业连接：" + ("已连接" if is_en else "已断开"), update=upd)
    if "deleted_business_messages" in upd:
        dbm = upd.get("deleted_business_messages") or {}
        chat = dbm.get("chat") or {}
        ids = [str(x) for x in (dbm.get("message_ids") or []) if x is not None]
        ids_s = ",".join(ids)
        return base_event("deleted_business_messages",
                          business_connection_id=str(dbm.get("business_connection_id") or ""),
                          chat_id=str(chat.get("id") or ""),
                          chat_type=str(chat.get("type") or ""),
                          message_ids=ids_s,
                          text="删除消息：" + (ids_s or "（无 ID）"), update=upd)
    if "message_reaction_count" in upd:
        mrc = upd.get("message_reaction_count") or {}
        chat = mrc.get("chat") or {}
        parts = []
        for r in (mrc.get("reactions") or []):
            if not isinstance(r, dict):
                continue
            e = str(r.get("emoji") or "").strip()
            if not e and r.get("custom_emoji_id"):
                e = "自定义表情"
            if not e:
                continue
            cnt = r.get("total_count")
            parts.append(e + ("×" + str(cnt) if cnt is not None else ""))
        emojis = ", ".join(parts)
        return base_event("message_reaction_count", chat_id=str(chat.get("id") or ""),
                          chat_type=str(chat.get("type") or ""),
                          message_id=str(mrc.get("message_id") or ""),
                          emojis=emojis, change="counted", change_label="计数变化",
                          text="表情计数：" + (emojis or "0"), update=upd)
    if "poll" in upd:
        pl = upd.get("poll") or {}
        q = str(pl.get("question") or "")
        closed = bool(pl.get("is_closed"))
        return base_event("poll", poll_id=str(pl.get("id") or ""), poll_question=q,
                          text="投票状态：" + q + ("（已结束）" if closed else ""), update=upd)
    if "purchased_paid_media" in upd:
        ppm = upd.get("purchased_paid_media") or {}
        frm = ppm.get("from") or {}
        payload = str(ppm.get("paid_media_payload") or "")
        return base_event("purchased_paid_media", user_id=str(frm.get("id") or ""),
                          first_name=str(frm.get("first_name") or frm.get("username") or ""),
                          username=str(frm.get("username") or ""),
                          paid_media_payload=payload,
                          text="购买付费媒体：" + (payload or "已完成"), update=upd)
    if "chat_boost" in upd:
        cb = upd.get("chat_boost") or {}
        chat = cb.get("chat") or {}
        boost = cb.get("boost") or {}
        return base_event("chat_boost", chat_id=str(chat.get("id") or ""),
                          chat_type=str(chat.get("type") or ""),
                          boost_id=str(boost.get("boost_id") or ""),
                          text="群组助力：收到新助力", update=upd)
    if "removed_chat_boost" in upd:
        rb = upd.get("removed_chat_boost") or {}
        chat = rb.get("chat") or {}
        return base_event("removed_chat_boost", chat_id=str(chat.get("id") or ""),
                          chat_type=str(chat.get("type") or ""),
                          boost_id=str(rb.get("boost_id") or ""),
                          text="群组助力：助力已移除", update=upd)
    if isinstance(upd.get("inline_query"), dict):
        iq = upd.get("inline_query") or {}
        frm = iq.get("from") or {}
        q = str(iq.get("query") or "")
        return base_event("inline_query", user_id=str(frm.get("id") or ""),
                          first_name=str(frm.get("first_name") or frm.get("username") or ""),
                          username=str(frm.get("username") or ""),
                          chat_type=str(iq.get("chat_type") or ""),
                          query=q, inline_query_id=str(iq.get("id") or ""),
                          text=q, update=upd)
    if isinstance(upd.get("chosen_inline_result"), dict):
        cr = upd.get("chosen_inline_result") or {}
        frm = cr.get("from") or {}
        q = str(cr.get("query") or "")
        rid = str(cr.get("result_id") or "")
        return base_event("chosen_inline_result", user_id=str(frm.get("id") or ""),
                          first_name=str(frm.get("first_name") or frm.get("username") or ""),
                          username=str(frm.get("username") or ""),
                          chat_type=str(cr.get("chat_type") or ""),
                          query=q, result_id=rid,
                          inline_query_id=str(cr.get("inline_message_id") or ""),
                          text="内联结果：" + (q or rid), update=upd)
    if isinstance(upd.get("poll_answer"), dict):
        pa = upd.get("poll_answer") or {}
        user = pa.get("user") or pa.get("voter_chat") or {}
        opts = pa.get("option_ids") or []
        opt_s = ",".join(str(x) for x in opts if x is not None)
        nm = str(user.get("first_name") or user.get("title") or user.get("username") or "")
        return base_event("poll_answer", user_id=str(user.get("id") or ""),
                          first_name=nm, username=str(user.get("username") or ""),
                          poll_id=str(pa.get("poll_id") or ""), option_ids=opt_s,
                          text="投票回答：" + (nm + " " if nm else "") +
                               ("选项 " + opt_s if opt_s else "取消投票"), update=upd)
    if isinstance(upd.get("message_reaction"), dict):
        mr = upd.get("message_reaction") or {}
        chat = mr.get("chat") or {}
        user = mr.get("user") or mr.get("actor_chat") or {}
        def rx_emojis(arr):
            out = []
            for r in (arr if isinstance(arr, list) else []):
                if not isinstance(r, dict):
                    continue
                e = str(r.get("emoji") or "").strip()
                if not e and r.get("custom_emoji_id"):
                    e = "自定义表情"
                if e and e not in out:
                    out.append(e)
            return out
        old_e = rx_emojis(mr.get("old_reaction"))
        new_e = rx_emojis(mr.get("new_reaction"))
        added = [x for x in new_e if x not in old_e]
        removed = [x for x in old_e if x not in new_e]
        if added and not removed:
            ch, label = "added", "添加表情"
        elif removed and not added:
            ch, label = "removed", "移除表情"
        else:
            ch, label = "changed", "表情变更"
        shown = new_e or removed
        nm = str(user.get("first_name") or user.get("title") or user.get("username") or "")
        text = "表情回应：" + (nm + " " if nm else "") + (" ".join(shown) or label)
        return base_event("message_reaction", chat_id=str(chat.get("id") or ""),
                          chat_type=str(chat.get("type") or ""),
                          message_id=str(mr.get("message_id") or ""),
                          user_id=str(user.get("id") or ""), first_name=nm,
                          username=str(user.get("username") or ""),
                          text=text, change=ch, change_label=label,
                          emojis=", ".join(shown), old_emojis=", ".join(old_e),
                          update=upd)
    if isinstance(upd.get("pre_checkout_query"), dict):
        pq = upd.get("pre_checkout_query") or {}
        frm = pq.get("from") or {}
        total = pq.get("total_amount")
        cur = str(pq.get("currency") or "")
        payload = str(pq.get("invoice_payload") or "")
        return base_event("pre_checkout_query", user_id=str(frm.get("id") or ""),
                          first_name=str(frm.get("first_name") or frm.get("username") or ""),
                          username=str(frm.get("username") or ""),
                          invoice_payload=payload, currency=cur,
                          total_amount=str(total if total is not None else ""),
                          pre_checkout_query_id=str(pq.get("id") or ""),
                          text="支付预结算：" + ((str(total) + " ") if total is not None else "") + cur,
                          update=upd)
    if isinstance(upd.get("shipping_query"), dict):
        sq = upd.get("shipping_query") or {}
        frm = sq.get("from") or {}
        addr = sq.get("shipping_address") or {}
        payload = str(sq.get("invoice_payload") or "")
        country = str(addr.get("country_code") or "")
        return base_event("shipping_query", user_id=str(frm.get("id") or ""),
                          first_name=str(frm.get("first_name") or frm.get("username") or ""),
                          username=str(frm.get("username") or ""),
                          invoice_payload=payload,
                          shipping_query_id=str(sq.get("id") or ""),
                          shipping_country=country,
                          text="配送查询：" + (payload or country), update=upd)
    if isinstance(upd.get("chat_member"), dict):
        return member_change_event(upd, "chat_member", "chat_member")
    if isinstance(upd.get("my_chat_member"), dict):
        return member_change_event(upd, "my_chat_member", "my_chat_member")
    if "chat_join_request" in upd:
        jr = upd.get("chat_join_request") or {}
        frm = jr.get("from") or {}
        chat = jr.get("chat") or {}
        nm = str(frm.get("first_name") or frm.get("username") or "")
        return {"type": "join_request", "source": "telegram",
                "chat_id": str(chat.get("id") or ""), "user_id": str(frm.get("id") or ""),
                "message_id": "", "first_name": str(frm.get("first_name") or ""),
                "username": str(frm.get("username") or ""), "command": "", "args": "",
                "text": "加群申请：" + nm, "media_type": "", "file_id": "", "file_name": "",
                "caption": "", "member_names": "", "update": upd}
    if isinstance(upd.get("message"), dict):
        msg, upd_type = upd["message"], "message"
    elif isinstance(upd.get("edited_message"), dict):
        msg, upd_type = upd["edited_message"], "edited_message"
    elif isinstance(upd.get("channel_post"), dict):
        msg, upd_type = upd["channel_post"], "channel_post"
    elif isinstance(upd.get("edited_channel_post"), dict):
        msg, upd_type = upd["edited_channel_post"], "edited_channel_post"
    elif isinstance(upd.get("business_message"), dict):
        msg, upd_type = upd["business_message"], "business_message"
    elif isinstance(upd.get("edited_business_message"), dict):
        msg, upd_type = upd["edited_business_message"], "edited_business_message"
    else:
        msg, upd_type = {}, "message"
    frm = msg.get("from") or msg.get("sender_chat") or {}
    chat = msg.get("chat") or {}
    base = {"source": "telegram", "chat_id": str(chat.get("id") or ""),
            "chat_type": str(chat.get("type") or ""),
            "business_connection_id": str(upd.get("business_connection_id")
                                          or msg.get("business_connection_id") or ""),
            "message_id": str(msg.get("message_id") or ""),
            "user_id": str(frm.get("id") or ""),
            "first_name": str(frm.get("first_name") or frm.get("title") or ""),
            "username": str(frm.get("username") or ""),
            "command": "", "args": "", "media_type": "", "file_id": "",
            "file_name": "", "caption": "", "member_names": "",
            "change": "", "change_label": "", "new_title": "",
            "old_chat_id": "", "new_chat_id": "",
            "pinned_text": "", "pinned_message_id": "", "topic_name": "",
            "old_status": "", "new_status": "",
            "operator_id": "", "operator_name": "", "update": upd}
    newcomers = msg.get("new_chat_members")
    if isinstance(newcomers, list) and newcomers:
        names = [str(u.get("first_name") or u.get("username") or "").strip()
                 for u in newcomers if isinstance(u, dict)]
        base.update({"type": "newmember", "member_names": ", ".join(x for x in names if x),
                     "text": "新成员：" + ", ".join(x for x in names if x)})
        return base
    left = msg.get("left_chat_member")
    if isinstance(left, dict):
        nm = str(left.get("first_name") or left.get("username") or "成员").strip()
        base.update({"type": "left_member",
                     "user_id": str(left.get("id") or base.get("user_id") or ""),
                     "first_name": str(left.get("first_name") or "").strip() or nm,
                     "username": str(left.get("username") or ""),
                     "text": "成员退群：" + nm})
        return base
    wad = msg.get("web_app_data")
    if isinstance(wad, dict):
        data = str(wad.get("data") or "")
        btn = str(wad.get("button_text") or "")
        base.update({"type": "web_app_data", "web_app_data": data, "button_text": btn,
                     "text": "WebApp 数据：" + data})
        return base
    us = msg.get("users_shared")
    if isinstance(us, dict):
        ids = []
        for u in (us.get("users") or []):
            if isinstance(u, dict) and u.get("user_id") is not None:
                ids.append(str(u.get("user_id")))
        if not ids and us.get("user_id") is not None:
            ids.append(str(us.get("user_id")))
        ids_s = ",".join(ids)
        base.update({"type": "users_shared", "request_id": str(us.get("request_id") or ""),
                     "user_ids": ids_s,
                     "text": "用户共享：" + (ids_s or str(us.get("request_id") or ""))})
        return base
    legacy_us = msg.get("user_shared")
    if isinstance(legacy_us, dict):
        uid_s = str(legacy_us.get("user_id") or "")
        base.update({"type": "users_shared", "request_id": str(legacy_us.get("request_id") or ""),
                     "user_ids": uid_s, "text": "用户共享：" + uid_s})
        return base
    cs = msg.get("chat_shared")
    if isinstance(cs, dict):
        sid = str(cs.get("chat_id") or "")
        title = str(cs.get("title") or cs.get("username") or "")
        base.update({"type": "chat_shared", "request_id": str(cs.get("request_id") or ""),
                     "shared_chat_id": sid, "text": "群组共享：" + (title or sid)})
        return base
    if msg.get("new_chat_title") or msg.get("new_chat_photo") or msg.get("delete_chat_photo"):
        if msg.get("new_chat_title"):
            nt = str(msg.get("new_chat_title") or "")
            base.update({"type": "chat_change", "change": "title",
                         "change_label": "群名称变更", "new_title": nt,
                         "text": "群名称变更为：" + nt})
        elif msg.get("new_chat_photo"):
            base.update({"type": "chat_change", "change": "photo",
                         "change_label": "群头像变更", "text": "群头像已更新"})
        else:
            base.update({"type": "chat_change", "change": "photo_delete",
                         "change_label": "群头像删除", "text": "群头像已删除"})
        return base
    pinned = msg.get("pinned_message")
    if isinstance(pinned, dict):
        ptext = str(pinned.get("text") or pinned.get("caption") or "").strip()
        if not ptext:
            for mk, mlbl in (("photo", "图片"), ("video", "视频"), ("document", "文件"),
                             ("audio", "音频"), ("voice", "语音"), ("sticker", "表情")):
                if pinned.get(mk):
                    ptext = "[" + mlbl + "]"
                    break
        ptext = (ptext or "[消息]")[:200]
        base.update({"type": "pinned_message", "pinned_text": ptext,
                     "pinned_message_id": str(pinned.get("message_id") or ""),
                     "text": "置顶消息：" + ptext})
        return base
    if msg.get("migrate_to_chat_id") or msg.get("migrate_from_chat_id"):
        if msg.get("migrate_to_chat_id"):
            old_id = str(chat.get("id") or "")
            new_id = str(msg.get("migrate_to_chat_id") or "")
        else:
            new_id = str(chat.get("id") or "")
            old_id = str(msg.get("migrate_from_chat_id") or "")
        base.update({"type": "group_migrate", "old_chat_id": old_id, "new_chat_id": new_id,
                     "chat_id": new_id or base.get("chat_id") or "",
                     "text": "群组已升级为超级群，新 Chat ID：" + (new_id or "")})
        return base
    for vk, vch, vlabel in (("video_chat_started", "started", "视频聊天已开始"),
                            ("video_chat_ended", "ended", "视频聊天已结束"),
                            ("video_chat_scheduled", "scheduled", "视频聊天已预约"),
                            ("video_chat_participants_invited", "invited", "成员被邀请加入视频聊天")):
        if msg.get(vk) is not None:
            base.update({"type": "video_chat", "change": vch, "change_label": vlabel,
                         "text": vlabel})
            return base
    for fk, fch, flabel in (("forum_topic_created", "created", "话题已创建"),
                            ("forum_topic_edited", "edited", "话题已编辑"),
                            ("forum_topic_closed", "closed", "话题已关闭"),
                            ("forum_topic_reopened", "reopened", "话题已重新打开"),
                            ("general_forum_topic_hidden", "hidden", "General 话题被隐藏"),
                            ("general_forum_topic_unhidden", "unhidden", "General 话题已显示")):
        if msg.get(fk) is not None:
            obj = msg.get(fk)
            tname = str(obj.get("name") or "").strip() if isinstance(obj, dict) else ""
            base.update({"type": "forum_topic", "change": fch, "change_label": flabel,
                         "topic_name": tname,
                         "text": flabel + (("：" + tname) if tname else "")})
            return base
    media_type, media_obj = "", None
    for key in ("photo", "document", "video", "audio", "voice", "sticker"):
        val = msg.get(key)
        if val:
            media_type = key
            media_obj = val[-1] if (key == "photo" and isinstance(val, list) and val) else val
            break
    caption = str(msg.get("caption") or "")
    text = str(msg.get("text") or caption or "")
    if text.startswith("/"):
        parts = text.split(None, 1)
        base["command"] = parts[0].split("@")[0].lower()
        base["args"] = parts[1] if len(parts) > 1 else ""
    if isinstance(media_obj, dict):
        base.update({"media_type": media_type,
                     "file_id": str(media_obj.get("file_id") or ""),
                     "file_name": str(media_obj.get("file_name") or media_obj.get("file_unique_id") or "")})
    base.update({"type": upd_type, "text": text, "caption": caption})
    return base


def handle_update(upd):
    ev = event_from_update(upd)
    if not ev:
        return {"ok": False, "error": "无效 Update"}
    try:
        sync_bot_chat(ev)
    except Exception:
        pass
    try:
        check_lottery_timers()
    except Exception:
        pass
    label = ev.get("text") or ("[按钮] " + ev.get("callback"))
    say("in", label, ev.get("chat_id", ""), "来自 Telegram")
    if is_blocked(ev.get("user_id") or ""):
        return {"ok": True, "matched": False, "blocked": True}
    act = "发送消息"
    if ev.get("type") == "callback":
        act = "点击按钮"
    elif ev.get("type") == "join_request":
        act = "申请加群"
    elif ev.get("type") == "newmember":
        act = "加入群聊"
    elif ev.get("type") == "left_member":
        act = "退出群聊"
    elif ev.get("type") == "chat_member":
        act = "成员变动"
    elif ev.get("type") == "my_chat_member":
        act = "机器人状态"
    elif ev.get("type") == "chat_change":
        act = "群资料变更"
    elif ev.get("type") == "pinned_message":
        act = "置顶消息"
    elif ev.get("type") == "group_migrate":
        act = "群组升级"
    elif ev.get("type") == "video_chat":
        act = "视频聊天"
    elif ev.get("type") == "forum_topic":
        act = "话题变动"
    elif ev.get("type") == "inline_query":
        act = "内联查询"
    elif ev.get("type") == "chosen_inline_result":
        act = "选择内联结果"
    elif ev.get("type") == "poll_answer":
        act = "投票回答"
    elif ev.get("type") == "message_reaction":
        act = "表情回应"
    elif ev.get("type") == "web_app_data":
        act = "WebApp 数据"
    elif ev.get("type") == "users_shared":
        act = "共享用户"
    elif ev.get("type") == "chat_shared":
        act = "共享群组"
    elif ev.get("type") == "pre_checkout_query":
        act = "支付预结算"
    elif ev.get("type") == "shipping_query":
        act = "配送查询"
    elif ev.get("type") == "edited_channel_post":
        act = "编辑频道帖子"
    elif ev.get("type") == "business_connection":
        act = "商业连接"
    elif ev.get("type") == "business_message":
        act = "商业消息"
    elif ev.get("type") == "edited_business_message":
        act = "编辑商业消息"
    elif ev.get("type") == "deleted_business_messages":
        act = "删除商业消息"
    elif ev.get("type") == "message_reaction_count":
        act = "表情计数"
    elif ev.get("type") == "poll":
        act = "投票状态"
    elif ev.get("type") == "purchased_paid_media":
        act = "购买付费媒体"
    elif ev.get("type") == "chat_boost":
        act = "群组助力"
    elif ev.get("type") == "removed_chat_boost":
        act = "助力移除"
    elif ev.get("command"):
        act = "命令 " + str(ev["command"])
    elif ev.get("media_type"):
        act = {"photo": "发送图片", "video": "发送视频", "document": "发送文件",
               "audio": "发送音频", "voice": "发送语音", "sticker": "发送表情"}.get(
            str(ev["media_type"]), "发送媒体")
    remember_user(ev, act)
    res = run_graph(ev)
    # 内联按钮自动应答，附带成功/失败提示；已有「回调应答」节点则不重复
    if ev.get("type") == "callback":
        cb_id = str(((upd.get("callback_query") or {}).get("id") or ""))
        if cb_id and not any(s.get("type") == "action.answer_callback"
                             for s in (res.get("steps") or [])):
            tip = str(res.get("toast") or "").strip()
            alert = bool(res.get("toast_alert"))
            if not tip:
                bad = [s for s in (res.get("steps") or [])
                       if s.get("status") in ("err", "blocked")]
                if res.get("error") or bad:
                    tip = "⚠️ " + str(res.get("error") or
                                     (bad[0].get("detail") if bad else "操作失败"))[:175]
                    alert = True
                else:
                    tip = "✅ 操作成功"
            payload = {"callback_query_id": cb_id, "text": tip[:190]}
            if alert:
                payload["show_alert"] = True
            try:
                call_api(CONFIG.get("token", ""), "answerCallbackQuery", payload)
            except Exception:
                pass
    return res


# ---------------------------------------------------------------------------
# 主循环
# ---------------------------------------------------------------------------

def check_config():
    graph = CONFIG.get("graph") or {}
    nodes = graph.get("nodes") or []
    edges = graph.get("edges") or []
    print("Bot 名称：%s" % CONFIG.get("name", ""), flush=True)
    print("节点 %d 个，连线 %d 条" % (len(nodes), len(edges)), flush=True)
    trig = [n for n in nodes if str(n.get("type") or "").startswith("trigger.")]
    for n in trig:
        p = n.get("params") or {}
        hint = p.get("command") or p.get("keyword") or p.get("callback") or p.get("note") or ""
        print("  触发器 [%s] %s %s" % (n.get("type"), n.get("label") or "", hint), flush=True)
    no_token = not str(CONFIG.get("token") or "").strip() and not os.environ.get("TG_BOT_TOKEN")
    if no_token:
        print("\n未配置 Token：启动时会提示输入，或在 bot_config.json 填写 token 字段，"
              "或设置环境变量 TG_BOT_TOKEN", flush=True)
    return True


def poll_loop():
    token = CONFIG.get("_token") or ""
    if not token:
        print("[错误] 未配置 Bot Token，无法启动轮询", flush=True)
        return
    me = call_api(token, "getMe", {}, timeout=8)
    if not me.get("ok"):
        print("[错误] Token 验证失败：%s" % me.get("error", ""), flush=True)
        return
    info = me.get("result") or {}
    print("已连接 @%s（%s），开始轮询…（Ctrl+C 退出）" % (
        info.get("username", ""), info.get("first_name", "")), flush=True)
    say("ok", "独立运行包启动成功：@" + str(info.get("username", "")))
    # 无需连线：启动时自动扫描节点图内所有「菜单设置」卡片创建底部菜单
    try:
        _sm = {"仅私聊": "all_private_chats", "仅群聊": "all_group_chats",
               "仅群管理员": "all_chat_administrators"}
        _menu_nodes = []
        _cans = CONFIG.get("canvases")
        if isinstance(_cans, list) and _cans:
            for _c in _cans:
                if isinstance(_c, dict) and isinstance(_c.get("graph"), dict):
                    _menu_nodes.extend(_c["graph"].get("nodes") or [])
        else:
            _menu_nodes = (CONFIG.get("graph") or {}).get("nodes") or []
        for _n in _menu_nodes:
            if not isinstance(_n, dict) or _n.get("type") != "action.setmenu":
                continue
            _p = _n.get("params") or {}
            _cmds = parse_bot_commands(_p.get("commands"))
            if not _cmds:
                continue
            _pl = {"commands": tg_bot_commands(_cmds)}
            _sc = _sm.get(str(_p.get("scope") or "").strip())
            if _sc:
                _pl["scope"] = {"type": _sc}
            _mr = call_api(token, "setMyCommands", _pl)
            if _mr.get("ok"):
                print("已自动创建底部菜单（无需连线）：%d 条命令" % len(_cmds), flush=True)
            else:
                print("[菜单警告] %s" % _mr.get("error", ""), flush=True)
    except Exception as _e:
        print("[菜单异常] %s" % _e, flush=True)
    try:
        check_lottery_timers()
    except Exception:
        pass
    offset = load_offset()
    while True:
        try:
            check_lottery_timers()
            res = call_api(token, "getUpdates",
                           {"offset": offset, "timeout": 10,
                            "allowed_updates": ["message", "edited_message", "channel_post",
                                                "edited_channel_post", "callback_query",
                                                "chat_join_request", "chat_member",
                                                "my_chat_member", "inline_query",
                                                "chosen_inline_result", "poll_answer", "poll",
                                                "message_reaction", "message_reaction_count",
                                                "pre_checkout_query", "shipping_query",
                                                "purchased_paid_media", "business_connection",
                                                "business_message", "edited_business_message",
                                                "deleted_business_messages", "chat_boost",
                                                "removed_chat_boost"]},
                           timeout=15)
            if not res.get("ok"):
                print("[轮询异常] %s" % res.get("error", ""), flush=True)
                time.sleep(5)
                continue
            for upd in res.get("result") or []:
                if not isinstance(upd, dict) or "update_id" not in upd:
                    continue
                offset = int(upd["update_id"]) + 1
                save_offset(offset)
                try:
                    handle_update(upd)
                except Exception as e:
                    say("err", "处理消息异常：%s" % e, "")
        except KeyboardInterrupt:
            print("\n已退出", flush=True)
            return
        except Exception as e:
            print("[轮询异常] %s" % e, flush=True)
            time.sleep(5)


def main():
    global CONFIG
    CONFIG = load_config()
    if "--check" in sys.argv:
        check_config()
        return
    CONFIG["_token"] = token_of(CONFIG)
    poll_loop()


if __name__ == "__main__":
    main()
'''


_README_TPL = """# {name} · TG Bot 独立运行包

由 File_Flask 可视化编排工作台导出（{exported_at}）。

## 使用方法

1. 安装 Python 3.8+（无需任何第三方依赖）。
2. 解压本目录，在目录里执行：

```bash
python bot.py          # 启动 getUpdates 长轮询
python bot.py --check  # 仅校验配置与节点图，不连接 Telegram
```

3. Token 来源（按优先级）：
   - bot_config.json 里的 `token` 字段{token_note}
   - 环境变量 `TG_BOT_TOKEN`
   - 启动时命令行输入（不落盘）

## 文件说明

| 文件 | 说明 |
| --- | --- |
| bot.py | 通用节点流引擎 + getUpdates 轮询（仅标准库） |
| bot_config.json | Bot 名称 / Token / API 地址 / 代理 / 节点图 |
| requirements.txt | 无第三方依赖说明 |
| data/ | 运行后自动生成：botdata.db（日志 / 保存记录 / 用户列表）与轮询位点 |

## 与在线编排的差异

- 「HTTP 入口」触发器在独立模式下不可用（没有 Web 服务器接收 Webhook）。
- 「数据库保存信息」节点若指向了导出时配置的外部数据库连接，将跳过并记录错误；
  内置保存（本地 tgbot_saved 表）正常可用。
- 代理仅支持 `http://` 形式；socks5 代理请改用 http 代理或清空代理。
- 保存类记录写在本地 `data/botdata.db`，可用任意 sqlite 工具查看。
"""


def build_python_package(bot_id: str, include_token: bool = True) -> tuple:
    """生成独立 Python 运行包 zip。返回 (filename, bytes)。"""
    bot = tb.get_bot(bot_id, include_token=True)
    if not bot:
        return "", b""
    token = secret.decrypt(bot.get("token", "")) if include_token else ""
    cfg = {
        "name": bot.get("name", ""),
        "bot_type": bot.get("bot_type", ""),
        "description": bot.get("description", ""),
        "api_base": bot.get("api_base") or "https://api.telegram.org",
        "proxy": bot.get("proxy", ""),
        "token": token,
        "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "graph": bot.get("graph") or {"nodes": [], "edges": []},
        "canvases": bot.get("canvases") or [],
    }
    token_note = "（已内置，直接运行即可）" if include_token else "（未内置，首次运行会提示输入）"
    readme = _README_TPL.format(name=bot.get("name", "TG Bot"),
                                exported_at=cfg["exported_at"], token_note=token_note)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M")
    fname = "tgbot-%s-%s.zip" % (safe_name(bot.get("name"), "bot"), stamp)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("bot.py", _STANDALONE_BOT_PY)
        z.writestr("bot_config.json", json.dumps(cfg, ensure_ascii=False, indent=2))
        z.writestr("README.md", readme)
        z.writestr("requirements.txt",
                   "# 本项目仅使用 Python 标准库（3.8+），无需安装任何第三方依赖\n")
    return fname, buf.getvalue()
