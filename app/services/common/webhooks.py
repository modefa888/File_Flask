"""入站 WebHook：外部系统 POST /hook/<token> 触发本系统的预设动作。

安全设计（公开端点，必须收紧）：
  - token 随机 32 字节，库里只存 sha256 摘要；明文只在创建时返回一次；
  - 可选 HMAC-SHA256 签名（X-WebHook-Signature: sha256=<hex>），常量时间比较；
  - 可选来源 IP / CIDR 白名单（支持 X-Forwarded-For 最左一跳，仅受信代理场景）；
  - 动作是白名单枚举，不接受任意命令：cron（触发已存在的定时任务）/ notify / reindex；
  - 每次调用写日志（body 截断 2000 字符），拒绝也写，便于排查；日志上限 500 条。
"""
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
import uuid

from ...log import get_logger
from . import secret
from .store_db import store_conn, store_tx

_log = get_logger()

_ACTIONS = {
    "cron": "触发定时任务",
    "notify": "发一条通知",
    "reindex": "刷新文件索引",
}
_LOG_MAX = 500
_BODY_MAX = 2000


def _now():
    return time.time()


def actions() -> list:
    return [{"id": k, "label": v} for k, v in _ACTIONS.items()]


def _new_token() -> str:
    return "wh_" + secrets.token_urlsafe(32)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _row_public(r: dict) -> dict:
    d = dict(r)
    d.pop("token_hash", None)
    raw = d.pop("secret", "") or ""
    d["secret_set"] = bool(raw)
    # secret 是 enc: 密文，展示层只需知道是否已设置；避免任何回显
    d["enabled"] = bool(d.get("enabled"))
    d["hits"] = d.get("hits") or 0
    return d


def create_hook(name: str, action: str, secret_plain: str = "", task_id: str = "",
                notify_cfg: dict = None, allow_ips: str = "", remark: str = "") -> tuple[dict, str]:
    """返回 (公开信息, 明文 token)。明文只此一次。"""
    action = str(action or "cron").strip()
    if action not in _ACTIONS:
        raise ValueError("不支持的动作：%s" % action)
    token = _new_token()
    hid = uuid.uuid4().hex[:16]
    enc = secret.encrypt(secret_plain) if secret_plain else ""
    now = _now()
    with store_tx() as conn:
        conn.execute(
            "INSERT INTO webhooks (id, name, token_hash, token_prefix, action, enabled, secret, "
            "task_id, notify_cfg, allow_ips, remark, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (hid, (name or "").strip()[:80], _digest(token), token[:12], action, 1, enc,
             (task_id or "").strip(), json.dumps(notify_cfg or {}, ensure_ascii=False),
             (allow_ips or "").strip(), (remark or "").strip()[:200], now, now),
        )
        r = conn.execute("SELECT * FROM webhooks WHERE id=?", (hid,)).fetchone()
    return _row_public(dict(r)), token


def list_hooks() -> list:
    conn = store_conn()
    try:
        rows = conn.execute("SELECT * FROM webhooks ORDER BY created_at DESC").fetchall()
    finally:
        conn.close()
    return [_row_public(dict(r)) for r in rows]


def get_hook(hid: str) -> dict | None:
    conn = store_conn()
    try:
        r = conn.execute("SELECT * FROM webhooks WHERE id=?", (hid,)).fetchone()
    finally:
        conn.close()
    return dict(r) if r else None


def update_hook(hid: str, **kw) -> bool:
    allowed = {"name", "action", "enabled", "task_id", "notify_cfg", "allow_ips", "remark"}
    sets, args = [], []
    for k, v in kw.items():
        if k not in allowed:
            continue
        if k == "enabled":
            v = 1 if v else 0
        if k == "notify_cfg":
            v = json.dumps(v or {}, ensure_ascii=False)
        sets.append("%s=?" % k)
        args.append(v)
    if "secret" in kw:                       # 空字符串 = 不修改（脱敏回传的占位）
        if kw["secret"]:
            sets.append("secret=?")
            args.append(secret.encrypt(kw["secret"]))
    if not sets:
        return False
    sets.append("updated_at=?")
    args.append(_now())
    args.append(hid)
    with store_tx() as conn:
        cur = conn.execute("UPDATE webhooks SET %s WHERE id=?" % ",".join(sets), args)
        return cur.rowcount > 0


def rotate_token(hid: str) -> str:
    token = _new_token()
    with store_tx() as conn:
        conn.execute("UPDATE webhooks SET token_hash=?, token_prefix=?, updated_at=? WHERE id=?",
                     (_digest(token), token[:12], _now(), hid))
    return token


def delete_hook(hid: str) -> bool:
    with store_tx() as conn:
        cur = conn.execute("DELETE FROM webhooks WHERE id=?", (hid,))
        conn.execute("DELETE FROM webhook_logs WHERE hook_id=?", (hid,))
        return cur.rowcount > 0


def _ip_allowed(allow_ips: str, ip: str) -> bool:
    allow_ips = (allow_ips or "").strip()
    if not allow_ips:
        return True
    try:
        addr = ipaddress.ip_address(ip)
        for part in re.split(r"[,\s]+", allow_ips):
            if not part:
                continue
            if "/" in part:
                if addr in ipaddress.ip_network(part, strict=False):
                    return True
            elif addr == ipaddress.ip_address(part):
                return True
    except ValueError:
        return False
    return False


def _signature_ok(hook: dict, body: bytes, signature: str) -> bool:
    enc = hook.get("secret") or ""
    if not enc:
        return True
    try:
        key = secret.decrypt(enc)
    except Exception:
        return False
    if not key:
        return False
    sig = (signature or "").strip()
    if sig.startswith("sha256="):
        sig = sig[7:].strip()
    expect = hmac.new(key.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig.lower(), expect)


def _log_call(hid: str, status: str, reason: str, ip: str, payload: bytes, action: str, result: str):
    body = payload[:_BODY_MAX]
    try:
        text = body.decode("utf-8", "replace")
    except Exception:
        text = ""
    with store_tx() as conn:
        conn.execute(
            "INSERT INTO webhook_logs (id, hook_id, status, reason, ip, payload, action, result, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex[:16], hid, status, (reason or "")[:300], (ip or "")[:80],
             text, action, (result or "")[:600], _now()),
        )
        conn.execute(
            "DELETE FROM webhook_logs WHERE hook_id=? AND id NOT IN "
            "(SELECT id FROM (SELECT id FROM webhook_logs WHERE hook_id=? "
            "ORDER BY created_at DESC LIMIT ?) AS _keep)",
            (hid, hid, _LOG_MAX),
        )


def _bump(hid: str, status: str):
    with store_tx() as conn:
        conn.execute("UPDATE webhooks SET hits=hits+1, last_at=?, last_status=? WHERE id=?",
                     (_now(), status, hid))


def _execute_action(h: dict, body: bytes) -> tuple[str, int, str]:
    """执行 hook 配置的动作，返回 (status, http_code, result)。

    status 为 ok / fail；不写日志、不更新统计，由调用方决定如何记录。
    公开触发与后台「测试调用」共用这段逻辑，保证测试的就是真实执行链路。
    """
    action = h["action"]
    status, code, result = "ok", 200, ""
    try:
        payload = None
        try:
            payload = json.loads(body.decode("utf-8", "replace")) if body else None
        except (ValueError, UnicodeDecodeError):
            pass
        if action == "cron":
            from ...services.ide import cronsvc
            res = cronsvc.start_run(h.get("task_id") or "", "webhook")
            if res.get("error"):
                status, code, result = "fail", 400, str(res["error"])
            else:
                result = "run_id=" + str(res.get("run_id") or "")
        elif action == "notify":
            from ...services.ide import cronnotify
            from ...services.common import notify_channels
            cfg = json.loads(h.get("notify_cfg") or "{}")
            channel = cfg.get("channel") or "desktop"
            title = str((payload or {}).get("title") or cfg.get("title") or "WebHook 通知")[:200]
            text = str((payload or {}).get("body") or cfg.get("body") or "")[:4000]
            acc_id = cfg.get("account_id") or ""
            acc = notify_channels.get_account(channel, acc_id) if acc_id else None
            ok, detail = cronnotify.send_with_account(channel, acc, title, text, meta={})
            result = detail
            if not ok:
                status, code = "fail", 502
        elif action == "reindex":
            from ...services.common import indexer
            indexer._schedule_index_scan()
            result = "已触发索引刷新"
        else:
            status, code, result = "fail", 400, "未知动作"
    except Exception as e:
        _log.warning("WebHook 执行失败: %s", e)
        status, code, result = "fail", 500, str(e)[:300]
    return status, code, result


def test_hook(hid: str, body: bytes = b"") -> tuple[dict, int]:
    """后台测试调用：按 id 直接执行动作（跳过 token/签名/IP 校验，因为管理员在站内发起）。

    与真实触发共用 _execute_action；日志标记 test_ok/test_fail 且不累加 hits，
    便于区分真实调用、不污染统计。
    """
    h = get_hook(hid)
    if not h:
        return {"error": "WebHook 不存在"}, 404
    if not h["enabled"]:
        return {"error": "WebHook 已停用，请先启用再测试"}, 400
    status, code, result = _execute_action(h, body)
    _log_call(h["id"], "test_" + status, "后台测试调用", "local", body,
              h["action"], result)
    if code != 200:
        return {"ok": False, "action": h["action"], "error": "动作执行失败", "detail": result}, code
    return {"ok": True, "action": h["action"], "result": result, "test": True}, 200


def dispatch(token: str, body: bytes, signature: str = "", ip: str = "") -> tuple[dict, int]:
    """校验并执行一次调用，返回 (响应体, HTTP 状态码)。"""
    if not token:
        return {"error": "缺少 token"}, 401
    conn = store_conn()
    try:
        r = conn.execute("SELECT * FROM webhooks WHERE token_hash=?", (_digest(token),)).fetchone()
    finally:
        conn.close()
    if not r:
        return {"error": "无效的 WebHook token"}, 401
    h = dict(r)
    if not h["enabled"]:
        _log_call(h["id"], "denied", "已停用", ip, body, h["action"], "")
        return {"error": "WebHook 已停用"}, 403
    if not _ip_allowed(h.get("allow_ips"), ip):
        _log_call(h["id"], "denied", "来源 IP 不在白名单", ip, body, h["action"], "")
        _bump(h["id"], "denied")
        return {"error": "来源 IP 不被允许"}, 403
    if not _signature_ok(h, body, signature):
        _log_call(h["id"], "denied", "签名校验失败", ip, body, h["action"], "")
        _bump(h["id"], "denied")
        return {"error": "签名校验失败"}, 403

    action = h["action"]
    status, code, result = _execute_action(h, body)

    _log_call(h["id"], status, "", ip, body, action, result)
    _bump(h["id"], status)
    if code != 200:
        return {"error": "动作执行失败", "detail": result}, code
    return {"ok": True, "action": action, "result": result}, 200


def list_logs(hid: str = "", limit: int = 100) -> list:
    conn = store_conn()
    try:
        if hid:
            rows = conn.execute(
                "SELECT * FROM webhook_logs WHERE hook_id=? ORDER BY created_at DESC LIMIT ?",
                (hid, max(1, min(int(limit), 500))),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM webhook_logs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(int(limit), 500)),),
            ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def clear_logs(hid: str = "") -> int:
    with store_tx() as conn:
        cur = conn.execute("DELETE FROM webhook_logs WHERE hook_id=?" if hid else "DELETE FROM webhook_logs",
                           (hid,) if hid else ())
        return cur.rowcount
