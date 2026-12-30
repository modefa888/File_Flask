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
import datetime
import hashlib
import json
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

MAX_STEPS = 60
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


def parse_bot_commands(raw):
    out, seen = [], set()
    for line in str(raw or "").replace("\r", "").split("\n"):
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("//"):
            continue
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
        out.append({"command": cmd, "description": desc[:256]})
        if len(out) >= 100:
            break
    return out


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
        return event.get("type") == "newmember"
    if t == "trigger.join_request":
        return event.get("type") == "join_request"
    if t == "trigger.left_member":
        return event.get("type") == "left_member"
    if t in ("trigger.channel_post", "trigger.edited_message"):
        want_type = "channel_post" if t == "trigger.channel_post" else "edited_message"
        if event.get("type") != want_type:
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
        admins = admin_ids(render_vars(str(p.get("admin_ids") or ""), ctx))
        admins |= set(str(a.get("user_id")) for a in list_admins())
        uid = str(event.get("user_id") or "")
        is_admin = bool(admins) and uid in admins
        if roles == "仅管理员" and not is_admin:
            return "该命令仅管理员可用"
        if roles == "仅普通用户" and is_admin:
            return "该命令仅普通用户可用（当前用户是管理员）"
    return ""


def cond_true(node, ctx):
    p = node.get("params") or {}
    field = p.get("field") or "text"
    if field == "vars":
        val = str((ctx.get("vars") or {}).get(p.get("var_name") or "", ""))
    else:
        val = str(ctx.get(field, ""))
    op = p.get("op") or "contains"
    target = render_vars(p.get("value", ""), ctx)
    if op == "nonempty":
        return bool(val.strip())
    if op == "equals":
        return val.strip().lower() == target.strip().lower()
    if op == "starts":
        return val.lower().startswith(target.lower())
    if op == "regex":
        try:
            return bool(re.search(target, val, re.I))
        except re.error:
            return False
    return target.lower() in val.lower()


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
            add_reply(title + "\n共 %d 个文件" % len(items),
                      markup=items_kb(cname, items, 0), send=True)
            step["detail"] = "媒体导航（%s）：%d 个文件" % (mode, len(items))
            return
        add_reply(title + "\n选择分类浏览（共 %d 个分类）" % len(cats),
                  markup=cats_kb(), send=True)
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
        add_reply("%s · %s\n共 %d 个文件 · 第 %d/%d 页" % (
            title, cname or "全部", len(items), page + 1, total_pages),
            markup=items_kb(cname, items, page), send=True)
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
    admins = admin_ids(render_vars(p.get("admin_ids", ""), ctx))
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
        rows = []
        for name, fp, size in files[page * per_page:(page + 1) * per_page]:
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
        step["detail"] = "视频列表第 %d/%d 页（共 %d 个）" % (page + 1, total_pages, len(files))
        add_reply("%s\n共 %d 个视频 · 第 %d/%d 页%s" % (
            title, len(files), page + 1, total_pages,
            ("\n管理员：" + user_id) if admins and is_admin else ""),
            markup={"inline_keyboard": rows}, send=True)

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
    admins = admin_ids(render_vars(p.get("admin_ids", ""), ctx))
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
    for c in chat_filter[:5]:
        r = call_api(token, "getChatMemberCount", {"chat_id": c})
        if r.get("ok"):
            text += "\n频道 " + c + " 成员数：" + str(r.get("result"))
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
    add_reply(text, markup={"inline_keyboard": rows}, send=True)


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
    super_admins = admin_ids(render_vars(str(p.get("admin_ids") or ""), ctx))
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

def run_graph(event):
    graph = CONFIG.get("graph") or {"nodes": [], "edges": []}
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

    token = CONFIG.get("_token") or ""
    api_base = (CONFIG.get("api_base") or "https://api.telegram.org")

    triggers = [n for n in nodes.values() if str(n.get("type") or "").startswith("trigger.")]
    matched = [n for n in triggers if match_trigger(n, event)]
    denied_steps = []
    kept = []
    for n in matched:
        why = trigger_denied(n, event, ctx)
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
        return {"ok": True, "matched": bool(denied_steps), "replies": [], "error": ""}

    def add_reply(text, kind="text", media=None, markup=None, send=False):
        """记录回复；send=True 时真实发送带可选键盘的消息（自接管节点菜单 / 提示）。"""
        say("out", text, ctx.get("chat_id", ""), kind)
        if send:
            payload = {"chat_id": ctx.get("chat_id") or "", "text": text or " "}
            if markup:
                payload["reply_markup"] = markup
            res = call_api(token, "sendMessage", payload)
            if not res.get("ok"):
                print("[发送失败] %s" % res.get("error", ""), flush=True)

    q = deque([(n["id"], "") for n in matched])
    seen = set()
    steps = list(denied_steps)
    error = ""
    while q and len(steps) < MAX_STEPS:
        nid, via_branch = q.popleft()
        node = nodes.get(nid)
        if not node:
            continue
        key = (nid, via_branch)
        if key in seen:
            continue
        seen.add(key)
        ntype = node["type"]
        p = node.get("params") or {}
        step = {"node": node.get("label") or ntype, "type": ntype, "id": nid, "status": "ok"}
        branch = ""
        try:
            if ntype == "logic.condition":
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
                    payload = {"commands": cmds}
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
                if conn_id:
                    step["status"] = "err"
                    step["detail"] = ("独立运行包不支持导出配置的外部数据库连接（%s），"
                                      "请改用内置保存卡片或自行扩展" % conn_id)
                    error = step["detail"]
                else:
                    overrides = parse_kv(render_vars(p.get("override") or p.get("columns") or "", ctx))
                    columns = {"chat_id": ctx.get("chat_id", ""), "first_name": ctx.get("first_name", ""),
                               "username": ctx.get("username", ""),
                               "content": ctx.get("text") or ctx.get("caption", ""),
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
                    text = "📊 投票：" + question + "\n" + "\n".join(
                        "%d. %s" % (i + 1, o) for i, o in enumerate(opts))
                    add_reply(text)
                    res = call_api(token, "sendPoll", {
                        "chat_id": ctx["chat_id"] or "", "question": question, "options": opts,
                        "is_anonymous": str(p.get("anonymous") or "匿名") != "实名",
                        "allows_multiple_answers": str(p.get("multiple") or "单选") == "多选"})
                    step["detail"] = "发送投票：" + question[:80]
                    if not res.get("ok"):
                        step["status"] = "err"; step["detail"] = res.get("error", "投票发送失败")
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
                uid = render_vars(p.get("user_id", ""), ctx).strip() or str(ctx.get("user_id") or "")
                admins = admin_ids(render_vars(str(p.get("admin_ids") or ""), ctx))
                if admins and str(ctx.get("user_id") or "") not in admins:
                    step["status"] = "blocked"; step["detail"] = "权限拦截：仅管理员可操作群成员"
                    add_reply("⛔ 仅管理员可执行该操作", send=True)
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
            elif ntype == "action.pin_message":
                act = str(p.get("action") or "置顶").strip()
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                mid = render_vars(str(p.get("message_id") or ""), ctx).strip() or str(ctx.get("message_id") or "")
                if not chat or not mid:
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
            elif ntype == "action.chat_info":
                chat = render_vars(p.get("chat_id", ""), ctx).strip() or str(ctx.get("chat_id") or "")
                uid = render_vars(p.get("user_id", ""), ctx).strip()
                save_as = str(p.get("save_as") or "chat_info").strip() or "chat_info"
                if not chat:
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
                        title = ((r.get("result") or {}).get("title") or
                                 (r.get("result") or {}).get("username") or chat) if r.get("ok") else chat
                        cnt = r2.get("result") if r2.get("ok") else "未知"
                        info = "群 / 频道 %s：%s · 成员数 %s" % (chat, title, cnt)
                    if info:
                        ctx.setdefault("vars", {})[save_as] = info
                        add_reply("ℹ️ " + info)
                        step["detail"] = "信息写入 vars." + save_as + "：" + info[:120]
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
                        lines = [" | ".join(str(x) for x in cols)] if cols else []
                        for r in rows:
                            lines.append(" | ".join(str(x) for x in tuple(r))[:300])
                        summary = ("查询返回 %d 行\n" % len(rows) + "\n".join(lines)) if rows else "查询没有返回数据"
                        save_as = str(p.get("save_as") or "").strip()
                        if save_as:
                            ctx.setdefault("vars", {})[save_as] = summary
                        add_reply("🗄 " + summary[:3600])
                        step["detail"] = "数据库查询：返回 %d 行" % len(rows)
                    except Exception as ex:
                        step["status"] = "err"; step["detail"] = "SQL 执行失败：" + str(ex)[:120]
                        error = step["detail"]
            elif ntype.startswith("trigger."):
                step["detail"] = "触发器命中，开始执行下游节点"
            else:
                step["detail"] = "未知节点类型：" + ntype
            steps.append(step)
            for e in outgoing.get(nid, []):
                if branch:
                    b = e.get("branch") or "yes"
                    if b != branch:
                        continue
                    q.append((e["to"], b))
                else:
                    q.append((e["to"], ""))
        except Exception as e:
            step["status"] = "err"
            step["detail"] = "节点执行出错：" + str(e)[:200]
            error = step["detail"]
            steps.append(step)
    if error:
        say("err", error, ctx.get("chat_id", ""))
    return {"ok": not error, "matched": True, "steps": steps, "replies": [], "error": error}


# ---------------------------------------------------------------------------
# 入站解析
# ---------------------------------------------------------------------------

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
    else:
        msg, upd_type = {}, "message"
    frm = msg.get("from") or msg.get("sender_chat") or {}
    chat = msg.get("chat") or {}
    base = {"source": "telegram", "chat_id": str(chat.get("id") or ""),
            "chat_type": str(chat.get("type") or ""),
            "message_id": str(msg.get("message_id") or ""),
            "user_id": str(frm.get("id") or ""),
            "first_name": str(frm.get("first_name") or frm.get("title") or ""),
            "username": str(frm.get("username") or ""),
            "command": "", "args": "", "media_type": "", "file_id": "",
            "file_name": "", "caption": "", "member_names": "", "update": upd}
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
    elif ev.get("command"):
        act = "命令 " + str(ev["command"])
    elif ev.get("media_type"):
        act = {"photo": "发送图片", "video": "发送视频", "document": "发送文件",
               "audio": "发送音频", "voice": "发送语音", "sticker": "发送表情"}.get(
            str(ev["media_type"]), "发送媒体")
    remember_user(ev, act)
    res = run_graph(ev)
    # 内联按钮自动应答，避免真实 Telegram 客户端一直转圈；已有「回调应答」节点则不重复
    if ev.get("type") == "callback":
        cb_id = str(((upd.get("callback_query") or {}).get("id") or ""))
        if cb_id and not any(s.get("type") == "action.answer_callback"
                             for s in (res.get("steps") or [])):
            try:
                call_api(CONFIG.get("token", ""), "answerCallbackQuery",
                         {"callback_query_id": cb_id})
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
    offset = load_offset()
    while True:
        try:
            res = call_api(token, "getUpdates",
                           {"offset": offset, "timeout": 10,
                            "allowed_updates": ["message", "edited_message", "channel_post",
                                                "callback_query", "chat_join_request"]},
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
