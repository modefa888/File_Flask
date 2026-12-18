"""入站 WebHook：管理接口（需登录）+ 公开触发端点 /hook/<token>。

管理接口：
  GET    /api/hooks            列表
  GET    /api/hooks/actions    可用动作清单
  POST   /api/hooks            新建（返回一次性明文 token）
  POST   /api/hooks/update     修改配置 {id, name?, enabled?, action?, ...}
  POST   /api/hooks/rotate     重置 token（返回新明文）
  POST   /api/hooks/delete     删除
  GET    /api/hooks/logs       调用日志 ?id=&limit=
  POST   /api/hooks/logs/clear 清空日志
  POST   /api/hooks/test       后台测试调用 {id, payload?}，走真实动作链路但不计入统计

公开端点（不走会话，靠 token + 可选 HMAC 签名）：
  ANY    /hook/<token>         触发；body 原样参与签名；支持 ?token= 兜底
"""
import json
import time

from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.common import webhooks

_log = get_logger()
bp = Blueprint("webhooks", __name__)


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


@bp.route("/api/hooks")
def api_hooks_list():
    return jsonify({"hooks": webhooks.list_hooks()})


@bp.route("/api/hooks/actions")
def api_hooks_actions():
    return jsonify({"actions": webhooks.actions()})


@bp.route("/api/hooks", methods=["POST"])
def api_hooks_create():
    d = request.get_json(silent=True) or {}
    name = (d.get("name") or "").strip()
    if not name:
        return _fail("请填写名称")
    try:
        info, token = webhooks.create_hook(
            name, d.get("action") or "cron", d.get("secret") or "",
            d.get("task_id") or "", d.get("notify_cfg") or {},
            d.get("allow_ips") or "", d.get("remark") or "",
        )
    except ValueError as e:
        return _fail(str(e))
    return jsonify({"ok": True, "hook": info, "token": token,
                    "url": request.host_url.rstrip("/") + "/hook/" + token})


@bp.route("/api/hooks/update", methods=["POST"])
def api_hooks_update():
    d = request.get_json(silent=True) or {}
    hid = (d.get("id") or "").strip()
    kw = {k: d[k] for k in ("name", "action", "enabled", "task_id", "notify_cfg", "allow_ips", "remark", "secret")
          if k in d}
    if not webhooks.update_hook(hid, **kw):
        return _fail("WebHook 不存在或没有可更新字段", 404)
    return jsonify({"ok": True})


@bp.route("/api/hooks/rotate", methods=["POST"])
def api_hooks_rotate():
    hid = (request.get_json(silent=True) or {}).get("id", "")
    if not webhooks.get_hook(hid):
        return _fail("WebHook 不存在", 404)
    token = webhooks.rotate_token(hid)
    return jsonify({"ok": True, "token": token,
                    "url": request.host_url.rstrip("/") + "/hook/" + token})


@bp.route("/api/hooks/delete", methods=["POST"])
def api_hooks_delete():
    hid = (request.get_json(silent=True) or {}).get("id", "")
    return jsonify({"ok": webhooks.delete_hook(hid)})


@bp.route("/api/hooks/logs")
def api_hooks_logs():
    return jsonify({"logs": webhooks.list_logs(
        request.args.get("id", ""), int(request.args.get("limit", 100) or 100))})


@bp.route("/api/hooks/logs/clear", methods=["POST"])
def api_hooks_logs_clear():
    hid = (request.get_json(silent=True) or {}).get("id", "")
    return jsonify({"ok": True, "removed": webhooks.clear_logs(hid)})


@bp.route("/api/hooks/test", methods=["POST"])
def api_hooks_test():
    d = request.get_json(silent=True) or {}
    hid = (d.get("id") or "").strip()
    payload = d.get("payload")
    if isinstance(payload, (dict, list)):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    elif payload is None:
        body = json.dumps({"event": "test", "source": "admin"}, ensure_ascii=False).encode("utf-8")
    else:
        body = str(payload).encode("utf-8")
    result, code = webhooks.test_hook(hid, body)
    return jsonify(result), code


@bp.route("/hook/<token>", methods=["GET", "POST", "PUT"])
def hook_trigger(token):
    ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or ""
    body = request.get_data(cache=False)
    sig = request.headers.get("X-WebHook-Signature", "") or request.args.get("signature", "")
    t0 = time.time()
    result, code = webhooks.dispatch(token, body, sig, ip)
    _log.info("WEBHOOK %s /hook/%s -> %d (%.0fms)", request.method, token[:12],
              code, (time.time() - t0) * 1000)
    return jsonify(result), code
