"""文件去重：后台扫描 + 重复分组 + 缓存管理。

页面：文件管理首页顶栏「文件去重」右侧抽屉（无独立页面）
接口：
  POST /api/dup/scan          启动扫描 {root, min_size}
  GET  /api/dup/progress      扫描进度 ?token=
  GET  /api/dup/groups        重复分组 ?token=
  POST /api/dup/cancel        取消扫描 {token?}
  GET  /api/dup/cache/stats   hash 缓存统计
  POST /api/dup/cache/clear   清空缓存 {older_than_days?}
  POST /api/dup/cache/remove  删除指定路径的缓存 {paths:[]}

删除重复文件本身复用 /api/delete（进回收站，可恢复），本蓝图不重复实现。
"""
import os
import time

from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.common import dedup

_log = get_logger()
bp = Blueprint("dup", __name__)


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


@bp.route("/api/dup/scan", methods=["POST"])
def api_dup_scan():
    data = request.get_json(silent=True) or {}
    root = (data.get("root") or "").strip()
    if not root:
        return _fail("请选择扫描目录")
    if not os.path.isdir(root):
        return _fail("扫描目录不存在：%s" % root)
    try:
        min_size = int(data.get("min_size", 1))
    except (TypeError, ValueError):
        min_size = 1
    try:
        token = dedup.start_scan(root, min_size)
    except Exception as e:
        return _fail(str(e) or "启动扫描失败")
    _log.info("POST /api/dup/scan root=%s min_size=%s token=%s", root, min_size, token)
    return jsonify({"ok": True, "token": token})


@bp.route("/api/dup/progress")
def api_dup_progress():
    token = request.args.get("token", "")
    t = dedup.get_task(token)
    if t is None:
        return _fail("扫描任务不存在或已过期")
    # 只回传进度字段，不把 groups 带进去（分组单独取，避免进度响应过大）
    elapsed = t["elapsed"]
    if t["status"] == "running":
        elapsed = max(elapsed, time.time() - t.get("created", time.time()))
    return jsonify({
        "token": t["token"], "status": t["status"], "phase": t["phase"],
        "files_found": t["files_found"], "files_hashed": t["files_hashed"],
        "files_total": t.get("files_total", 0),
        "cache_hits": t["cache_hits"], "elapsed": elapsed, "error": t["error"],
    })


@bp.route("/api/dup/groups")
def api_dup_groups():
    token = request.args.get("token", "")
    t = dedup.get_task(token)
    if t is None:
        return _fail("扫描任务不存在或已过期")
    if t["status"] != "done":
        return jsonify({"ok": True, "status": t["status"], "groups": []})
    return jsonify({"ok": True, "status": "done", "groups": t.get("groups", [])})


@bp.route("/api/dup/cancel", methods=["POST"])
def api_dup_cancel():
    data = request.get_json(silent=True) or {}
    ok = dedup.cancel_scan((data.get("token") or "").strip() or None)
    return jsonify({"ok": ok})


@bp.route("/api/dup/cache/stats")
def api_dup_cache_stats():
    return jsonify({"stats": dedup.cache_stats()})


@bp.route("/api/dup/cache/clear", methods=["POST"])
def api_dup_cache_clear():
    data = request.get_json(silent=True) or {}
    try:
        days = int(data.get("older_than_days", 0))
    except (TypeError, ValueError):
        days = 0
    n = dedup.clear_cache(days)
    _log.info("POST /api/dup/cache/clear days=%s removed=%s", days, n)
    return jsonify({"ok": True, "removed": n})


@bp.route("/api/dup/cache/remove", methods=["POST"])
def api_dup_cache_remove():
    """删除文件后同步移除其 hash 缓存（避免陈旧缓存占用）。"""
    data = request.get_json(silent=True) or {}
    paths = data.get("paths", []) or []
    from ...services.common.store_db import store_tx
    removed = 0
    if paths:
        with store_tx() as conn:
            cur = conn.executemany(
                "DELETE FROM file_hash WHERE abs_path=?", [(p,) for p in paths]
            )
            removed = cur.rowcount
    return jsonify({"ok": True, "removed": removed})
