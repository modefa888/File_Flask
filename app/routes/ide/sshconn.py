"""SSH 终端连接工具：管理与远程主机的连接，在编辑器区打开交互式终端。

GET/POST /api/ssh/list       列出已保存的连接（密码 / 私钥脱敏；POST 为兼容老前端）
POST /api/ssh/save           {id?, name, host, port, user, auth, password, key, keypass, remark}  新建 / 更新
POST /api/ssh/delete         {id}
POST /api/ssh/test           {id} 或连接字段 —— 仅测试连通性，不建 shell
POST /api/ssh/open           {id} 或连接字段 + {cols, rows} —— 建立 shell 会话，返回 session id
GET  /api/ssh/stream/<sid>   SSE：把远端 shell 输出推到前端
POST /api/ssh/input          {id, data}  发送按键 / 字符串
POST /api/ssh/resize         {id, cols, rows}
POST /api/ssh/close          {id}
GET  /api/ssh/history?conn_id=xxx     列出该连接的连接历史（每次起止时间与时长）
POST /api/ssh/history/start           {conn_id, sid, start?}  记录一次连接开始
POST /api/ssh/history/finish          {sid, status}           结算该次连接时长
POST /api/ssh/history/sync            {conn_id, items}        迁移本地历史入库（按 sid 去重）
POST /api/ssh/history/clear           {conn_id}               清空该连接历史
POST /api/ssh/translate              {text, from?, to?}       在线翻译（爬取公开翻译接口，按行分段）

存储：store.db 的 ssh_conns 表（密码 / 私钥用 secret.encrypt 加密后存 data 列）、
      ssh_history 表（连接历史与每次连接时长，持久化跨浏览器 / 清缓存不丢）；
前端提交时先经 transport.unwrap（RSA 传输层）再加密存储。旧版 .ssh_connections.json 已在启动时迁入并删除。
"""
import base64
import json
import os
import queue  # noqa: F401  （备用，当前用 deque 管理输出缓冲）
import re
import socket
import threading
import time
import uuid
from collections import deque
from io import StringIO

from flask import Blueprint, request, jsonify, Response

from ... import config
from ...log import get_logger
from ...services.common import secret, transport
from ...services.common.store_db import (
    store_conn, store_tx, migrate_json_once, get_meta, register_backend_switch_hook,
)


_log = get_logger()
bp = Blueprint("sshconn", __name__)

try:
    import paramiko
    _PARAMIKO_OK = True
except Exception:  # noqa: BLE001
    _PARAMIKO_OK = False

# 连接配置统一存 store.db 的 ssh_conns 表（密码 / 私钥经 secret.encrypt 加密后存 data 列）。
# 旧版 .ssh_connections.json 在启动时一次性迁入，迁移成功后删除，避免与数据库双份。
_CONN_FILE = os.path.join(config.DATA_ROOT, ".ssh_connections.json")
_LOCK = threading.Lock()

# 本模块专属表：SSH 连接（建表 DDL 放本模块，而非 store_db 的 _SCHEMA，跟随模块演进）
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ssh_conns (
    id   TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ssh_history (
    sid     TEXT PRIMARY KEY,
    conn_id TEXT NOT NULL,
    started REAL NOT NULL,
    ended   REAL,
    dur_ms  INTEGER,
    status  TEXT NOT NULL DEFAULT 'online'
);
CREATE INDEX IF NOT EXISTS idx_ssh_history_conn ON ssh_history(conn_id, started DESC);
"""
_HIST_MAX = 100                                  # 单个连接最多保留 100 条历史

def init_db():
    """幂等建表；服务重启时把残留的在线记录结算为「页面关闭 / 服务重启」，避免僵尸在线。"""
    try:
        with store_tx() as conn:
            conn.executescript(_SCHEMA)
            now = time.time() * 1000
            rows = conn.execute(
                "SELECT sid, started FROM ssh_history WHERE status='online' AND ended IS NULL").fetchall()
            for r in rows:                              # 逐条算时长，兼容 MySQL / SQLite
                dur = max(0, int(round(now - float(r["started"]))))
                conn.execute("UPDATE ssh_history SET ended=?, dur_ms=?, status='unload' WHERE sid=?",
                             (now, dur, r["sid"]))
    except Exception as e:                      # noqa: BLE001
        _log.warning("SSH 表初始化失败: %s", e)

# 会话输出缓冲上限（块数），超出丢弃最旧，防止慢消费撑爆内存
_OUT_MAX = 2000
_SESSION_TTL = 2 * 3600
_READ_TIMEOUT = 0.2
_HEARTBEAT = 15.0

_SESSIONS = {}


class _Sess:
    __slots__ = ("sid", "client", "chan", "out", "cond", "alive", "cols", "rows", "created", "host", "user")

    def __init__(self, sid, client, chan, cols, rows, host, user):
        self.sid = sid
        self.client = client
        self.chan = chan
        self.out = deque()
        self.cond = threading.Condition()
        self.alive = True
        self.cols = cols
        self.rows = rows
        self.created = time.time()
        self.host = host
        self.user = user


# --------------------------------------------------------------------------
# 连接存储（store.db · ssh_conns 表；data 列存整条连接 JSON，敏感字段已加密）
# --------------------------------------------------------------------------
def _import_ssh_conns(conn, data):
    if not isinstance(data, list):
        return
    for c in data:
        if isinstance(c, dict):
            cid = c.get("id") or uuid.uuid4().hex[:12]
            conn.execute("INSERT OR REPLACE INTO ssh_conns (id, data) VALUES (?, ?)",
                         (cid, json.dumps(c, ensure_ascii=False)))


def _load_conns():
    try:
        conn = store_conn()
        try:
            rows = conn.execute("SELECT data FROM ssh_conns").fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    out = []
    for r in rows:
        try:
            d = json.loads(r["data"])
            if isinstance(d, dict):
                out.append(d)
        except Exception:
            pass
    return out


def _save_conns(conns):
    """整表重写（连接数很少，且 _save_conn 内部用「读-改-写」语义调用）。"""
    with store_tx() as conn:
        conn.execute("DELETE FROM ssh_conns")
        for c in conns:
            if not isinstance(c, dict):
                continue
            cid = c.get("id") or uuid.uuid4().hex[:12]
            conn.execute("INSERT OR REPLACE INTO ssh_conns (id, data) VALUES (?, ?)",
                         (cid, json.dumps(c, ensure_ascii=False)))


def _get_conn(cid):
    if not cid:
        return None
    try:
        conn = store_conn()
        try:
            r = conn.execute("SELECT data FROM ssh_conns WHERE id=?", (cid,)).fetchone()
        finally:
            conn.close()
    except Exception:
        return None
    return json.loads(r["data"]) if r else None


# --------------------------------------------------------------------------
# 连接历史（store.db · ssh_history 表；started / ended 为毫秒时间戳）
# --------------------------------------------------------------------------
def _hist_row(r):
    return {
        "id": r["sid"],
        "start": int(r["started"]),
        "end": int(r["ended"]) if r["ended"] is not None else 0,
        "dur": int(r["dur_ms"] or 0),
        "status": r["status"] or "closed",
    }


def _hist_list(conn_id):
    try:
        conn = store_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM ssh_history WHERE conn_id=? ORDER BY started DESC LIMIT ?",
                (conn_id, _HIST_MAX)).fetchall()
        finally:
            conn.close()
        return [_hist_row(r) for r in rows]
    except Exception as e:                      # noqa: BLE001
        _log.warning("读取 SSH 连接历史失败: %s", e)
        return []


def _hist_trim(conn, conn_id):
    rows = conn.execute(
        "SELECT sid FROM ssh_history WHERE conn_id=? ORDER BY started DESC", (conn_id,)).fetchall()
    for r in rows[_HIST_MAX:]:                          # Python 侧裁剪，兼容 MySQL / SQLite
        conn.execute("DELETE FROM ssh_history WHERE sid=?", (r["sid"],))


def _hist_start(conn_id, sid, started_ms=None):
    if not conn_id or not sid:
        return
    try:
        now = time.time() * 1000
        st = float(started_ms) if started_ms else now
        with store_tx() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO ssh_history (sid, conn_id, started, ended, dur_ms, status) "
                "VALUES (?, ?, ?, NULL, NULL, 'online')", (sid, conn_id, st))
            _hist_trim(conn, conn_id)
    except Exception as e:                      # noqa: BLE001
        _log.warning("记录 SSH 连接开始失败: %s", e)


def _hist_finish(sid, status="closed"):
    """幂等结算：已有 end 的记录不会被覆盖（前端 / 后端 / SSE 多处调用安全）。"""
    if not sid:
        return
    try:
        with store_tx() as conn:
            r = conn.execute("SELECT started, ended FROM ssh_history WHERE sid=?", (sid,)).fetchone()
            if not r or r["ended"] is not None:
                return
            end = time.time() * 1000
            dur = max(0, int(round(end - float(r["started"]))))
            conn.execute("UPDATE ssh_history SET ended=?, dur_ms=?, status=? WHERE sid=?",
                         (end, dur, status or "closed", sid))
    except Exception as e:                      # noqa: BLE001
        _log.warning("结算 SSH 连接时长失败: %s", e)


def _hist_sync(conn_id, items):
    """把浏览器本地历史迁入数据库（按 sid 去重，已存在的结算状态不回退）。"""
    if not conn_id or not isinstance(items, list):
        return
    allowed = {"closed", "eof", "error", "reconnect", "unload"}
    try:
        with store_tx() as conn:
            for it in items[:_HIST_MAX]:
                if not isinstance(it, dict) or not it.get("id"):
                    continue
                try:
                    st = float(it.get("start") or 0)
                    if st <= 0:
                        continue
                    end = float(it.get("end") or 0)
                    dur = int(it.get("dur") or 0)
                    status = it.get("status") or "closed"
                    if status == "online" or end <= 0:
                        continue                       # 进行中的旧本地记录不迁，避免假在线
                    if status not in allowed:
                        status = "closed"
                    if dur <= 0:
                        dur = max(0, int(round(end - st)))
                    conn.execute(
                        "INSERT OR IGNORE INTO ssh_history (sid, conn_id, started, ended, dur_ms, status) "
                        "VALUES (?, ?, ?, ?, ?, ?)", (str(it["id"]), conn_id, st, end, dur, status))
                except (TypeError, ValueError):
                    continue
            _hist_trim(conn, conn_id)
    except Exception as e:                      # noqa: BLE001
        _log.warning("迁移 SSH 连接历史失败: %s", e)


def _hist_clear(conn_id):
    try:
        with store_tx() as conn:
            conn.execute("DELETE FROM ssh_history WHERE conn_id=?", (conn_id,))
    except Exception as e:                      # noqa: BLE001
        _log.warning("清空 SSH 连接历史失败: %s", e)


def _public(c):
    return {
        "id": c.get("id"),
        "name": c.get("name") or c.get("host") or "(未命名)",
        "host": c.get("host", ""),
        "port": c.get("port", 22),
        "user": c.get("user", ""),
        "auth": c.get("auth", "password"),
        "remark": c.get("remark", ""),
        "created": c.get("created"),
        "hasPassword": bool(c.get("password")),
        "hasKey": bool(c.get("key")),
    }


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


def _save_conn(data):
    """落库一条连接，返回 (记录明文 dict 或 None, 错误信息)。"""
    conns = _load_conns()
    cid = data.get("id")
    existing = next((c for c in conns if c.get("id") == cid), None) if cid else None
    rec = dict(existing) if existing else {"id": uuid.uuid4().hex[:12], "created": time.time()}

    for f in ("name", "host", "port", "user", "auth", "remark"):
        if f in data:
            rec[f] = data[f]

    # 敏感字段：传输层先 unwrap，再加密落库；显式传空 = 清空；不传 = 保留原值
    pw = transport.unwrap(data.get("password"))
    key = transport.unwrap(data.get("key"))
    kp = transport.unwrap(data.get("keypass"))
    if pw:
        rec["password"] = secret.encrypt(pw)
    elif "password" in data and not data["password"] and "password" in rec:
        rec.pop("password", None)
    if key:
        rec["key"] = secret.encrypt(key)
    elif "key" in data and not data["key"] and "key" in rec:
        rec.pop("key", None)
    if kp:
        rec["keypass"] = secret.encrypt(kp)
    elif "keypass" in data and not data["keypass"] and "keypass" in rec:
        rec.pop("keypass", None)

    if not rec.get("host"):
        return None, "缺少主机地址"
    auth = rec.get("auth", "password")
    if auth == "key":
        if not rec.get("key"):
            return None, "缺少私钥"
    elif not rec.get("password"):
        return None, "缺少登录密码"

    if existing:
        conns = [rec if c.get("id") == cid else c for c in conns]
    else:
        conns.append(rec)
    _save_conns(conns)
    return rec, None


def _resolve_conn(data):
    """把请求参数解析成「明文」连接 dict（密码 / 私钥已解密）。"""
    cid = data.get("id")
    if cid:
        c = _get_conn(cid)
        if not c:
            return None, "连接不存在"
        plain = dict(c)
        plain["password"] = secret.decrypt(c.get("password"))
        plain["key"] = secret.decrypt(c.get("key"))
        plain["keypass"] = secret.decrypt(c.get("keypass"))
        return plain, None
    raw = dict(data)
    raw["password"] = transport.unwrap(raw.get("password"))
    raw["key"] = transport.unwrap(raw.get("key"))
    raw["keypass"] = transport.unwrap(raw.get("keypass"))
    return raw, None


def _load_pkey(text, passphrase):
    if not text:
        raise ValueError("缺少私钥内容")
    classes = [paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.DSSKey]
    last = None
    for kc in classes:
        try:
            return kc.from_private_key(StringIO(text), password=passphrase)
        except paramiko.SSHException as e:
            last = e
        except Exception:  # noqa: BLE001
            continue
    raise ValueError("无法解析私钥（格式不支持或口令错误）：%s" % (last or "未知"))


def _ssh_err(e):
    msg = str(e)
    low = msg.lower()
    if "authentication" in low or "auth" in low:
        return "认证失败（用户名 / 密码或密钥不正确）"
    if "timed out" in low or "timeout" in low:
        return "连接超时（主机不可达或端口未开放）"
    if "refused" in low:
        return "连接被拒绝（目标端口未监听 SSH 服务）"
    if "not found" in low or "getaddrinfo" in low or "name or service" in low:
        return "无法解析主机地址"
    return msg or "未知错误"


_PROBE_CMD = (
    'echo "@@SYS@@"; if [ -r /etc/os-release ]; then . /etc/os-release; printf "%s\\n" "$PRETTY_NAME"; '
    'else uname -sr; fi; '
    'echo "@@LOAD@@"; cut -d" " -f1-3 /proc/loadavg 2>/dev/null; '
    'echo "@@MEM@@"; free -m 2>/dev/null | awk \'NR==2{print $2, $3, $7}\'; '
    'echo "@@DISK@@"; df -h / 2>/dev/null | awk \'NR==2{print $2, $3, $5}\'; '
    'echo "@@UP@@"; cut -d" " -f1 /proc/uptime 2>/dev/null; '
    'echo "@@USERS@@"; who 2>/dev/null | wc -l; '
    'echo "@@HOME@@"; printf "%s\\n" "$HOME"; '
    'echo "@@PWD@@"; pwd'
)


def _remote_probe(client):
    """用独立 exec 通道采集远端目录与系统信息（失败返回空 dict，不影响终端连接）。

    返回值键：sys（内核/发行版）、load、mem（MB：总量 已用 可用）、disk（总量 已用 使用率）、
    up（开机秒数）、users（登录用户数）、home、pwd。
    """
    try:
        _in, out, _err = client.exec_command(_PROBE_CMD, timeout=6)
        text = (out.read(8192) or b"").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return {}
    info, cur = {}, None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^@@([A-Z]+)@@$", s)
        if m:
            cur = m.group(1).lower()
            info.setdefault(cur, "")
            continue
        if cur and s:
            info[cur] = (info[cur] + " " + s).strip() if info[cur] else s
    return info


def _connect(conn):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    user = conn.get("user") or "root"
    port = int(conn.get("port") or 22)
    kwargs = dict(
        hostname=conn["host"], port=port, username=user, timeout=20,
        allow_agent=False, look_for_keys=False, compress=True,
    )
    if conn.get("auth") == "key":
        pkey = _load_pkey(secret.decrypt(conn.get("key") or ""), secret.decrypt(conn.get("keypass") or "") or None)
        kwargs["pkey"] = pkey
    else:
        pw = secret.decrypt(conn.get("password") or "")
        if not pw:
            raise ValueError("缺少登录密码")
        kwargs["password"] = pw
    client.connect(**kwargs)
    return client


def _pump(sess):
    chan = sess.chan
    try:
        while True:
            try:
                data = chan.recv(4096)
            except socket.timeout:
                continue
            except Exception:  # noqa: BLE001
                break
            if not data:
                break
            with sess.cond:
                sess.out.append(data)
                if len(sess.out) > _OUT_MAX:
                    sess.out.popleft()
                sess.cond.notify()
    finally:
        with sess.cond:
            sess.alive = False
            sess.cond.notify()
        try:
            chan.close()
        except Exception:  # noqa: BLE001
            pass


def _cleanup():
    now = time.time()
    with _LOCK:
        dead = [sid for sid, s in _SESSIONS.items()
                if (not s.alive and not s.out) or now - s.created > _SESSION_TTL]
        for sid in dead:
            s = _SESSIONS.pop(sid, None)
            if s:
                try:
                    s.client.close()
                except Exception:  # noqa: BLE001
                    pass


# --------------------------------------------------------------------------
# 接口
# --------------------------------------------------------------------------
@bp.route("/api/ssh/list", methods=["GET", "POST"])
def api_ssh_list():
    conns = [_public(c) for c in _load_conns()]
    conns.sort(key=lambda c: (c.get("name") or "").lower())
    from ..common.paginate import paginate_opt
    page_items, total = paginate_opt(conns, request)
    if total is None:
        return jsonify({"ok": True, "paramiko": _PARAMIKO_OK, "connections": conns})
    return jsonify({"ok": True, "paramiko": _PARAMIKO_OK, "connections": page_items, "total": total})


@bp.route("/api/ssh/save", methods=["POST"])
def api_ssh_save():
    data = request.get_json(silent=True) or {}
    rec, err = _save_conn(data)
    if err:
        return _fail(err)
    _log.info("保存 SSH 连接：%s (%s@%s)", rec.get("name"), rec.get("user"), rec.get("host"))
    return jsonify({"ok": True, "conn": _public(rec)})


@bp.route("/api/ssh/delete", methods=["POST"])
def api_ssh_delete():
    data = request.get_json(silent=True) or {}
    cid = data.get("id") or ""
    conns = _load_conns()
    new = [c for c in conns if c.get("id") != cid]
    if len(new) == len(conns):
        return _fail("连接不存在", 404)
    _save_conns(new)
    _hist_clear(cid)
    return jsonify({"ok": True})


@bp.route("/api/ssh/test", methods=["POST"])
def api_ssh_test():
    if not _PARAMIKO_OK:
        return _fail("未安装 paramiko，无法建立 SSH 连接（pip install paramiko 后重启）", 400)
    data = request.get_json(silent=True) or {}
    conn, err = _resolve_conn(data)
    if err:
        return _fail(err)
    if not conn.get("host"):
        return _fail("缺少主机地址")
    try:
        client = _connect(conn)
    except Exception as e:  # noqa: BLE001
        return jsonify({"ok": False, "error": _ssh_err(e)})
    try:
        client.close()
    except Exception:  # noqa: BLE001
        pass
    return jsonify({"ok": True})


@bp.route("/api/ssh/open", methods=["POST"])
def api_ssh_open():
    if not _PARAMIKO_OK:
        return _fail("未安装 paramiko，无法建立 SSH 连接（pip install paramiko 后重启）", 400)
    data = request.get_json(silent=True) or {}
    conn, err = _resolve_conn(data)
    if err:
        return _fail(err)
    if not conn.get("host"):
        return _fail("缺少主机地址")
    try:
        client = _connect(conn)
    except Exception as e:  # noqa: BLE001
        return _fail("连接失败：" + _ssh_err(e))
    cols = max(1, int(data.get("cols") or 80))
    rows = max(1, int(data.get("rows") or 24))
    try:
        chan = client.invoke_shell(term="xterm-256color", width=cols, height=rows)
    except Exception as e:  # noqa: BLE001
        client.close()
        return _fail("开启 shell 失败：" + str(e))
    chan.settimeout(_READ_TIMEOUT)
    # 远端环境探测放在交互 shell 建立之后：exec 不会抢在 shell 前面建立会话，
    # 避免某些服务器的 PAM/MOTD 只对第一个会话输出而导致欢迎信息消失。
    probe = _remote_probe(client)
    home = probe.get("home", "")
    remote_cwd = probe.get("pwd", "")
    sysinfo = {
        "kernel": probe.get("sys", ""),
        "load": probe.get("load", ""),
        "mem": probe.get("mem", ""),
        "disk": probe.get("disk", ""),
        "uptime": probe.get("up", ""),
        "users": probe.get("users", ""),
    }
    _cleanup()
    sid = uuid.uuid4().hex[:16]
    sess = _Sess(sid, client, chan, cols, rows, conn.get("host"), conn.get("user"))
    with _LOCK:
        _SESSIONS[sid] = sess
    threading.Thread(target=_pump, args=(sess,), daemon=True).start()
    _log.info("SSH 会话已建立：%s@%s id=%s", conn.get("user"), conn.get("host"), sid)
    return jsonify({"ok": True, "id": sid, "host": conn.get("host"), "user": conn.get("user"),
                    "home": home, "cwd": remote_cwd or home, "sysinfo": sysinfo})


@bp.route("/api/ssh/stream/<sid>")
def api_ssh_stream(sid):
    with _LOCK:
        sess = _SESSIONS.get(sid)
    if sess is None:
        return _fail("会话不存在或已关闭", 404)

    def gen():
        try:
            while True:
                with sess.cond:
                    if sess.out:
                        chunks = list(sess.out)
                        sess.out.clear()
                    elif not sess.alive:
                        break
                    else:
                        got = sess.cond.wait(timeout=_HEARTBEAT)
                        if not got:
                            yield ": ping\n\n"
                        continue
                for ch in chunks:
                    payload = base64.b64encode(ch).decode("ascii")
                    yield "data: " + json.dumps({"data": payload}, ensure_ascii=False) + "\n\n"
            yield "data: " + json.dumps({"eof": True}, ensure_ascii=False) + "\n\n"
        except GeneratorExit:
            pass
        finally:
            with _LOCK:
                _SESSIONS.pop(sid, None)
            _hist_finish(sid, "eof")              # 兜底结算：前端没发 finish 也能记录时长
            try:
                sess.client.close()
            except Exception:  # noqa: BLE001
                pass

    return Response(gen(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
        "Connection": "keep-alive",
    })


@bp.route("/api/ssh/input", methods=["POST"])
def api_ssh_input():
    data = request.get_json(silent=True) or {}
    sess = _SESSIONS.get(data.get("id") or "")
    if sess is None or not sess.alive:
        return _fail("会话不存在或已关闭", 404)
    raw = data.get("data")
    if raw is None:
        return _fail("缺少数据")
    try:
        sess.chan.send(raw.encode("utf-8", "replace"))
    except Exception as e:  # noqa: BLE001
        return _fail("发送失败：" + str(e))
    return jsonify({"ok": True})


@bp.route("/api/ssh/resize", methods=["POST"])
def api_ssh_resize():
    data = request.get_json(silent=True) or {}
    sess = _SESSIONS.get(data.get("id") or "")
    if sess is None or not sess.alive:
        return _fail("会话不存在或已关闭", 404)
    cols = max(1, int(data.get("cols") or sess.cols))
    rows = max(1, int(data.get("rows") or sess.rows))
    sess.cols, sess.rows = cols, rows
    try:
        sess.chan.resize_pty(width=cols, height=rows)
    except Exception:  # noqa: BLE001
        pass
    return jsonify({"ok": True})


@bp.route("/api/ssh/ping", methods=["POST"])
def api_ssh_ping():
    """测量 SSH 会话到远端的实时往返延迟（独立 exec 通道执行一次空命令，返回毫秒）。"""
    data = request.get_json(silent=True) or {}
    sid = data.get("id") or ""
    with _LOCK:
        sess = _SESSIONS.get(sid)
    if sess is None or not sess.alive:
        return jsonify({"error": "会话已断开"})
    t0 = time.monotonic()
    try:
        _in, out, _err = sess.client.exec_command(":", timeout=5)
        out.channel.recv_exit_status()
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": _ssh_err(e)})
    ms = max(0, int(round((time.monotonic() - t0) * 1000)))
    return jsonify({"ok": True, "ms": ms})


@bp.route("/api/ssh/close", methods=["POST"])
def api_ssh_close():
    data = request.get_json(silent=True) or {}
    sid = data.get("id") or ""
    _hist_finish(sid, "closed")                   # 无论会话是否还在，都结算这条历史
    with _LOCK:
        sess = _SESSIONS.pop(sid, None)
    if sess is None:
        return jsonify({"ok": True})
    try:
        sess.alive = False
        sess.chan.close()
        sess.client.close()
    except Exception:  # noqa: BLE001
        pass
    return jsonify({"ok": True})


@bp.route("/api/ssh/history", methods=["GET"])
def api_ssh_history():
    conn_id = (request.args.get("conn_id") or "").strip()
    if not conn_id:
        return _fail("缺少连接 id")
    return jsonify({"ok": True, "history": _hist_list(conn_id)})


@bp.route("/api/ssh/history/start", methods=["POST"])
def api_ssh_history_start():
    data = request.get_json(silent=True) or {}
    _hist_start(data.get("conn_id") or "", data.get("sid") or "", data.get("start"))
    return jsonify({"ok": True})


@bp.route("/api/ssh/history/finish", methods=["POST"])
def api_ssh_history_finish():
    data = request.get_json(silent=True) or {}
    _hist_finish(data.get("sid") or "", data.get("status") or "closed")
    return jsonify({"ok": True})


@bp.route("/api/ssh/history/sync", methods=["POST"])
def api_ssh_history_sync():
    data = request.get_json(silent=True) or {}
    _hist_sync(data.get("conn_id") or "", data.get("items"))
    return jsonify({"ok": True, "history": _hist_list(data.get("conn_id") or "")})


@bp.route("/api/ssh/history/clear", methods=["POST"])
def api_ssh_history_clear():
    data = request.get_json(silent=True) or {}
    _hist_clear(data.get("conn_id") or "")
    return jsonify({"ok": True})


# ---------------------------------------------------------------------------
# 在线翻译：服务端请求公开翻译接口（MyMemory），规避浏览器跨域限制
#   · 单次请求上限 500 字符，按行打包分段，逐段翻译后拼回，尽量保留原文行结构
#   · 含英文字母的行才送翻译；空行 / 纯符号 / 纯数字行原样保留
#   · 多引擎降级：MyMemory 不可用时可加别的公开源
# ---------------------------------------------------------------------------
_MYMEMORY_URL = "https://api.mymemory.translated.net/get"
_TRANSLATE_MAX_CHARS = 20000                 # 单次接口最多处理的文本长度
_TRANSLATE_CHUNK = 420                       # MyMemory 硬上限 500，留余量给 URL 编码


def _tr_langpair(src, dst):
    def norm(x):
        x = (x or "").strip().lower().replace("_", "-")
        if x in ("auto", ""):
            return "en"
        if x.startswith("zh"):
            return "zh-CN"
        if x.startswith("en"):
            return "en"
        return x
    return norm(src) + "|" + norm(dst)


def _tr_mymemory_one(text, langpair):
    import urllib.parse
    import urllib.request
    body = urllib.parse.urlencode({"q": text, "langpair": langpair}).encode("utf-8")
    req = urllib.request.Request(
        _MYMEMORY_URL, data=body,
        headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"},
        method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        obj = json.loads(resp.read().decode("utf-8", "replace"))
    rd = obj.get("responseData") or {}
    out = rd.get("translatedText") or ""
    status = obj.get("responseStatus")
    if status and int(status) >= 400 or not out or "QUERY LENGTH LIMIT" in out.upper():
        raise RuntimeError(obj.get("responseDetails") or "翻译接口返回异常")
    # MyMemory 偶尔把 HTML 实体原样返回
    import html as _html
    return _html.unescape(out)


def _tr_split_chunks(text, limit=_TRANSLATE_CHUNK):
    """按行打包成 <=limit 字符的段，保留换行；超长单行按空白切分。"""
    chunks, buf = [], ""
    for line in text.split("\n"):
        if len(line) > limit:  # 极长单行：按空白硬切
            words, cur = line.split(" "), ""
            for w in words:
                if cur and len(cur) + 1 + len(w) > limit:
                    chunks.append(cur); cur = w
                else:
                    cur = (cur + " " + w).strip()
            if cur:
                chunks.append(cur)
            continue
        if buf and len(buf) + 1 + len(line) > limit:
            chunks.append(buf); buf = line
        else:
            buf = (buf + "\n" + line) if buf else line
    if buf:
        chunks.append(buf)
    return chunks


def _online_translate(text, src="auto", dst="zh-CN"):
    text = (text or "").replace("\r\n", "\n").strip()
    if not text:
        return {"ok": True, "translated": "", "engine": "mymemory"}
    if len(text) > _TRANSLATE_MAX_CHARS:
        text = text[:_TRANSLATE_MAX_CHARS]
    langpair = _tr_langpair(src, dst)
    out_lines = []
    for chunk in _tr_split_chunks(text):
        # 全无英文字母（纯中文 / 符号 / 数字）的行不送翻译，原样保留
        if src in ("auto", "", None) and not re.search(r"[A-Za-z]{2}", chunk):
            out_lines.append(chunk)
            continue
        try:
            out_lines.append(_tr_mymemory_one(chunk, langpair))
        except Exception as e:  # noqa: BLE001
            _log.warning("在线翻译分段失败: %s", e)
            out_lines.append(chunk)              # 该段降级保留原文，不整篇失败
    return {"ok": True, "translated": "\n".join(out_lines), "engine": "mymemory"}


@bp.route("/api/ssh/translate", methods=["POST"])
def api_ssh_translate():
    data = request.get_json(silent=True) or {}
    text = data.get("text") or ""
    if not isinstance(text, str):
        return _fail("text 必须是字符串")
    try:
        return jsonify(_online_translate(text, data.get("from") or "auto", data.get("to") or "zh-CN"))
    except Exception as e:  # noqa: BLE001
        _log.warning("在线翻译失败: %s", e)
        return _fail("在线翻译失败：" + str(e)[:120])


# 旧版 .ssh_connections.json 一次性迁入 store.db（仅首次执行；成功后删除旧文件，避免与库双份）
init_db()
migrate_json_once("json_migrated:ssh_conns", _CONN_FILE, _import_ssh_conns)
if get_meta("json_migrated:ssh_conns") and os.path.isfile(_CONN_FILE):
    try:
        os.remove(_CONN_FILE)
    except OSError:
        pass
register_backend_switch_hook(init_db)
