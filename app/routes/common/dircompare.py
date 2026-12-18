"""目录对比：后台对比 + 进度轮询 + 差异结果。

接口：
  POST /api/dircompare/scan     启动对比 {left, right, min_size}
  GET  /api/dircompare/progress 对比进度 ?token=
  GET  /api/dircompare/result   差异结果 ?token=
  POST /api/dircompare/cancel   取消对比 {token?}

指纹缓存与去重共用（dedup.file_hash），本蓝图不再重复实现缓存管理。
"""
import os
import time

from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.common import dircompare

_log = get_logger()
bp = Blueprint("dircompare", __name__)


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


@bp.route("/api/dircompare/scan", methods=["POST"])
def api_dircompare_scan():
    data = request.get_json(silent=True) or {}
    left = (data.get("left") or "").strip()
    right = (data.get("right") or "").strip()
    if not left or not right:
        return _fail("请选择左右两个目录")
    if not os.path.isdir(left):
        return _fail("左侧目录不存在：%s" % left)
    if not os.path.isdir(right):
        return _fail("右侧目录不存在：%s" % right)
    try:
        min_size = int(data.get("min_size", 0))
    except (TypeError, ValueError):
        min_size = 0
    try:
        token = dircompare.start_scan(left, right, min_size)
    except Exception as e:
        return _fail(str(e) or "启动对比失败")
    _log.info("POST /api/dircompare/scan left=%s right=%s min_size=%s token=%s",
              left, right, min_size, token)
    return jsonify({"ok": True, "token": token})


@bp.route("/api/dircompare/progress")
def api_dircompare_progress():
    t = dircompare.get_task(request.args.get("token", ""))
    if t is None:
        return _fail("对比任务不存在或已过期")
    elapsed = t["elapsed"]
    if t["status"] == "running":
        elapsed = max(elapsed, time.time() - t.get("created", time.time()))
    return jsonify({
        "token": t["token"], "status": t["status"], "phase": t["phase"],
        "left": t["left"], "right": t["right"],
        "scan_left": t["scan_left"], "scan_right": t["scan_right"],
        "files_total": t["files_total"], "files_compared": t["files_compared"],
        "same_count": t["same_count"], "cache_hits": t["cache_hits"],
        "elapsed": elapsed, "error": t["error"],
    })


@bp.route("/api/dircompare/result")
def api_dircompare_result():
    t = dircompare.get_task(request.args.get("token", ""))
    if t is None:
        return _fail("对比任务不存在或已过期")
    if t["status"] != "done":
        return jsonify({"ok": True, "status": t["status"], "result": None})
    return jsonify({"ok": True, "status": "done", "result": t.get("result")})


@bp.route("/api/dircompare/cancel", methods=["POST"])
def api_dircompare_cancel():
    data = request.get_json(silent=True) or {}
    ok = dircompare.cancel_scan((data.get("token") or "").strip() or None)
    return jsonify({"ok": ok})
