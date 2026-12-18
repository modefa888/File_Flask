"""通用版本历史：自动 / 手动快照、列表、预览对比、恢复、删除、清理。

接口：
  GET    /api/versions/list       文件版本列表 ?path=
  GET    /api/versions/content     版本正文（仅文本）?id=
  GET    /api/versions/compare     版本与当前内容逐行对比 ?id=
  POST   /api/versions/snapshot    手动留一份版本 {path, note?}
  POST   /api/versions/restore     恢复某版本 {id}
  POST   /api/versions/delete      删除某版本 {id}
  POST   /api/versions/prune       清理旧版本 {path?, keep?, days?}
  GET    /api/versions/stats       版本历史统计
"""
import os
import difflib

from flask import Blueprint, jsonify, request, session

from ...log import get_logger
from ...services.common import file_versions

_log = get_logger()
bp = Blueprint("versions", __name__)


def _fail(msg, code=400):
    return jsonify({"error": msg}), code


@bp.route("/api/versions/list")
def api_versions_list():
    path = (request.args.get("path") or "").strip()
    if not path:
        return _fail("未指定文件路径")
    return jsonify({"ok": True, "versions": file_versions.list_versions(os.path.abspath(path))})


@bp.route("/api/versions/content")
def api_versions_content():
    ok, text = file_versions.version_text(request.args.get("id", ""))
    if not ok:
        return _fail(text, 404)
    return jsonify({"ok": True, "content": text})


@bp.route("/api/versions/compare")
def api_versions_compare():
    """返回 unified diff 行数组（版本 → 当前文件），供前端逐行高亮。"""
    vid = request.args.get("id", "")
    v = file_versions.get_version(vid)
    if not v:
        return _fail("版本不存在", 404)
    ok, old = file_versions.version_text(vid)
    if not ok:
        return _fail(old, 400)
    path = v["abs_path"]
    try:
        if not os.path.isfile(path) or os.path.getsize(path) > file_versions._MAX_TEXT:
            cur = ""
            cur_err = "当前文件不是文本或过大"
        else:
            with open(path, "rb") as f:
                cur = f.read().decode("utf-8")
            cur_err = ""
    except (OSError, UnicodeDecodeError):
        cur, cur_err = "", "当前文件无法解码为文本"
    diff = list(difflib.unified_diff(
        old.splitlines(keepends=True), cur.splitlines(keepends=True),
        fromfile="v%d" % v["ver"], tofile="当前文件", lineterm="",
    ))
    return jsonify({"ok": True, "diff": diff[:4000], "truncated": len(diff) > 4000,
                    "current_error": cur_err})


@bp.route("/api/versions/snapshot", methods=["POST"])
def api_versions_snapshot():
    data = request.get_json(silent=True) or {}
    path = (data.get("path") or "").strip()
    if not path:
        return _fail("未指定文件路径")
    v = file_versions.create_version(
        os.path.abspath(path), note=(data.get("note") or "").strip(),
        user=(session.get("username") or ""),
    )
    if not v:
        return _fail("文件不存在、过大或无法读取")
    return jsonify({"ok": True, "version": v})


@bp.route("/api/versions/restore", methods=["POST"])
def api_versions_restore():
    data = request.get_json(silent=True) or {}
    ok, msg = file_versions.restore_version(
        (data.get("id") or "").strip(), user=(session.get("username") or "")
    )
    if not ok:
        return _fail(msg, 404)
    _log.info("POST /api/versions/restore id=%s -> %s", data.get("id"), msg)
    return jsonify({"ok": True, "path": msg})


@bp.route("/api/versions/delete", methods=["POST"])
def api_versions_delete():
    data = request.get_json(silent=True) or {}
    ok = file_versions.delete_version((data.get("id") or "").strip())
    return jsonify({"ok": ok})


@bp.route("/api/versions/prune", methods=["POST"])
def api_versions_prune():
    data = request.get_json(silent=True) or {}
    path = data.get("path") or ""
    try:
        keep = int(data.get("keep", 30))
        days = int(data.get("days", 0))
    except (TypeError, ValueError):
        keep, days = 30, 0
    n = file_versions.prune(os.path.abspath(path) if path else "", keep, days)
    return jsonify({"ok": True, "removed": n})


@bp.route("/api/versions/stats")
def api_versions_stats():
    return jsonify({"stats": file_versions.stats()})
