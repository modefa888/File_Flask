"""视频播放时长统计接口（服务端落库）。

GET  /api/video_play_stats          读取全部视频的累计播放时长
POST /api/video_play_stats/report   批量上报播放增量（带 id 幂等去重）
POST /api/video_play_stats/reset    清零单个视频 / 全部统计
GET  /api/video_play_stats/traffic  读取播放器流量统计（按文件累计 + 今日）
POST /api/video_play_stats/traffic/reset 清零流量统计
GET  /api/video_play_stats/traffic/settings   读取流量上限配置与当前用量
POST /api/video_play_stats/traffic/settings   设置流量上限（超限后无法播放视频）

接口沿用项目约定：成功返回 ok=true，失败返回 error；所有接口默认走登录鉴权。
"""
import math

from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.common import play_stats

bp = Blueprint("play_stats", __name__)
_log = get_logger()

_MAX_PATH = 4096
_MAX_SECONDS = 1_000_000_000       # 单次上报上限（秒），足够覆盖历史数据迁移
_MAX_PLAYS = 100_000


def _sanitize(item):
    """把一条上报整理成服务层可安全入账的结构；不合法返回 None。"""
    if not isinstance(item, dict):
        return None
    rid = str(item.get("id") or "").strip()[:128]
    path = str(item.get("path") or "").strip()
    if not rid or not path or len(path) > _MAX_PATH:
        return None
    try:
        seconds = float(item.get("seconds") or 0)
        plays = int(item.get("plays") or 0)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(seconds) or not (0 <= seconds <= _MAX_SECONDS):
        return None
    if plays < 0 or plays > _MAX_PLAYS:
        return None
    if seconds <= 0 and plays <= 0:
        return None
    return {"id": rid, "path": path, "seconds": seconds, "plays": plays}


@bp.route("/api/video_play_stats", methods=["GET"])
def api_video_play_stats_get():
    """读取服务端累计播放时长：{ files: {path: {seconds, plays, lastAt}}, total }。"""
    try:
        files, total = play_stats.load_all()
    except Exception as e:  # noqa: BLE001
        _log.warning("读取视频播放统计失败：%s", e)
        return jsonify({"error": "读取播放统计失败：%s" % e}), 500
    return jsonify({"ok": True, "files": files, "total": total})


@bp.route("/api/video_play_stats/report", methods=["POST"])
def api_video_play_stats_report():
    """批量上报播放增量。每条带唯一 id，重复上报只入账一次。"""
    body = request.get_json(silent=True) or {}
    raw_items = body.get("items")
    if not isinstance(raw_items, list):
        return jsonify({"error": "items 必须是数组"}), 400
    if len(raw_items) > play_stats.MAX_BATCH:
        return jsonify({"error": "单次最多上报 %d 条" % play_stats.MAX_BATCH}), 400

    items = [x for x in (_sanitize(i) for i in raw_items) if x is not None]
    skipped_bad = len(raw_items) - len(items)
    try:
        accepted, skipped_dup, files, total = play_stats.report(items)
    except Exception as e:  # noqa: BLE001
        _log.warning("上报视频播放统计失败：%s", e)
        return jsonify({"error": "上报播放统计失败：%s" % e}), 500
    return jsonify({
        "ok": True,
        "accepted": accepted,
        "skipped": skipped_dup + skipped_bad,
        "files": files,
        "total": total,
    })


@bp.route("/api/video_play_stats/reset", methods=["POST"])
def api_video_play_stats_reset():
    """清零统计：传 path 只清这一个视频，path 留空清全部。"""
    body = request.get_json(silent=True) or {}
    path = str(body.get("path") or "").strip()
    if len(path) > _MAX_PATH:
        return jsonify({"error": "路径过长"}), 400
    try:
        removed = play_stats.reset(path or None)
    except Exception as e:  # noqa: BLE001
        _log.warning("清零视频播放统计失败：%s", e)
        return jsonify({"error": "清零播放统计失败：%s" % e}), 500
    return jsonify({"ok": True, "removed": removed})


@bp.route("/api/video_play_stats/traffic", methods=["GET"])
def api_video_play_stats_traffic():
    """读取播放器流量统计：{ files: {path: {bytes, todayBytes, lastAt}}, total, today }。"""
    try:
        files, total, today = play_stats.traffic()
    except Exception as e:  # noqa: BLE001
        _log.warning("读取播放器流量统计失败：%s", e)
        return jsonify({"error": "读取流量统计失败：%s" % e}), 500
    return jsonify({"ok": True, "files": files, "total": total, "today": today})


@bp.route("/api/video_play_stats/traffic/reset", methods=["POST"])
def api_video_play_stats_traffic_reset():
    """清零流量统计：传 path 只清这一个视频，path 留空清全部。"""
    body = request.get_json(silent=True) or {}
    path = str(body.get("path") or "").strip()
    if len(path) > _MAX_PATH:
        return jsonify({"error": "路径过长"}), 400
    try:
        removed = play_stats.reset_traffic(path or None)
    except Exception as e:  # noqa: BLE001
        _log.warning("清零播放器流量统计失败：%s", e)
        return jsonify({"error": "清零流量统计失败：%s" % e}), 500
    return jsonify({"ok": True, "removed": removed})


@bp.route("/api/video_play_stats/traffic/settings", methods=["GET", "POST"])
def api_video_play_stats_traffic_settings():
    """读取 / 更新播放流量上限配置，返回当前用量与是否已超限。"""
    if request.method == "POST":
        body = request.get_json(silent=True) or {}
        try:
            play_stats.save_traffic_limit(body)
        except Exception as e:  # noqa: BLE001
            _log.warning("设置播放流量上限失败：%s", e)
            return jsonify({"error": "保存设置失败：%s" % e}), 500
    try:
        status = play_stats.traffic_limit_status()
    except Exception as e:  # noqa: BLE001
        _log.warning("读取播放流量上限状态失败：%s", e)
        return jsonify({"error": "读取设置失败：%s" % e}), 500
    return jsonify({"ok": True, **status})
