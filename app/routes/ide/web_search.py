"""联网搜索板块：独立 API，不再挂在 AI 对话模块下。

GET  /api/web_search/config                     读取联网搜索设置
POST /api/web_search/config                     保存联网搜索设置
GET|POST /api/web_search                        执行搜索（前端测试 / IDE 面板共用）
GET  /api/web_search/searxng/status             SearXNG 环境检测 + 运行状态
POST /api/web_search/searxng/install            一键安装 / 修复环境（返回 job id）
GET  /api/web_search/searxng/job/<jid>          轮询安装任务进度
POST /api/web_search/searxng/start              启动本地 SearXNG
POST /api/web_search/searxng/stop               停止本地 SearXNG
POST /api/web_search/searxng/restart            重启本地 SearXNG

配置存 store_meta（websearch.config），与 IDE「联网搜索」面板、后台设置页共用。
"""
from flask import Blueprint, jsonify, request

from ...log import get_logger
from ...services.ide import searxng_mgr
from ...services.ide.web_search import (
    get_web_search_config, save_web_search_config, search_web,
)

_log = get_logger()
bp = Blueprint("web_search", __name__)

_API_KEY_MASK = "********"


def _masked_config(cfg):
    """下发前端时脱敏 Google API Key，其余字段原样返回。"""
    c = dict(cfg)
    es = {k: dict(v) for k, v in (cfg.get("engine_settings") or {}).items()}
    g = es.get("google")
    if g and g.get("api_key"):
        g["api_key"] = _API_KEY_MASK
    c["engine_settings"] = es
    return c


@bp.route("/api/web_search/config", methods=["GET", "POST"])
def api_web_search_config():
    """联网搜索设置（后台「联网搜索」模块读写）。Google API Key 脱敏下发。"""
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        existing = get_web_search_config()
        es_in = data.get("engine_settings")
        if isinstance(es_in, dict):
            g = es_in.get("google")
            if isinstance(g, dict):
                key = str(g.get("api_key") or "").strip()
                old = ((existing.get("engine_settings") or {}).get("google") or {}).get("api_key", "")
                if not key or key == _API_KEY_MASK:
                    g["api_key"] = old          # 留空/掩码 = 不修改
            data = dict(data)
            data["engine_settings"] = es_in
        cfg = save_web_search_config(data)
        _log.info("POST /api/web_search/config -> engine=%s", cfg.get("engine"))
        return jsonify({"ok": True, "config": _masked_config(cfg)})
    return jsonify({"ok": True, "config": _masked_config(get_web_search_config())})


@bp.route("/api/web_search", methods=["GET", "POST"])
def api_web_search():
    """执行联网搜索；未显式传参时采用后台默认设置。"""
    cfg = get_web_search_config()
    if not cfg.get("enabled", True):
        return jsonify({"error": "联网搜索已在后台设置中关闭"}), 403

    if request.method == "POST":
        data = request.get_json(silent=True) or {}
    else:
        data = request.args.to_dict()
    query = str(data.get("query") or "").strip()
    if not query:
        return jsonify({"error": "缺少 query"}), 400
    try:
        max_results = max(1, min(int(data.get("max_results") or cfg["max_results"]), 10))
    except (TypeError, ValueError):
        max_results = cfg["max_results"]
    try:
        offset = max(0, int(data.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    engine = str(data.get("engine") or cfg["engine"]).strip().lower()
    if engine not in ("auto", "bing", "360", "searxng", "google"):
        engine = cfg["engine"]
    try:
        # with_engine=True：auto 返回实际命中引擎；指定引擎始终返回用户所选引擎，
        # 前端据此标注来源或提示当前引擎不可用（不会自动回退到其它引擎）
        engine_used, results = search_web(query, max_results=max_results, offset=offset,
                                          engine=engine, deadline=cfg["deadline"],
                                          with_engine=True)
    except Exception as e:  # noqa: BLE001
        return jsonify({"error": "搜索失败：%s" % e}), 500
    return jsonify({"query": query, "offset": offset, "engine": engine,
                    "engine_used": engine_used, "results": results})


# ---------------------------------------------------------------------------
# 本地 SearXNG 环境管理
# ---------------------------------------------------------------------------

@bp.get("/api/web_search/searxng/status")
def api_web_search_searxng_status():
    """环境检测 + 运行状态（Python / venv / 源码 / 配置 / 端口 / PID）。"""
    return jsonify({"ok": True, "status": searxng_mgr.status()})


@bp.post("/api/web_search/searxng/install")
def api_web_search_searxng_install():
    """一键安装 / 修复环境：启动后台任务并返回 job id（前端轮询进度）。"""
    return jsonify({"ok": True, "job": searxng_mgr.install_job()})


@bp.get("/api/web_search/searxng/job/<jid>")
def api_web_search_searxng_job(jid):
    j = searxng_mgr.job_get(jid)
    if j is None:
        return jsonify({"error": "任务不存在或已过期"}), 404
    return jsonify({"ok": True, "job": j})


def _searxng_action(name):
    r = getattr(searxng_mgr, name)()
    if r.get("error"):
        return jsonify(r), 400
    return jsonify({"ok": True, **r})


@bp.post("/api/web_search/searxng/start")
def api_web_search_searxng_start():
    return _searxng_action("start")


@bp.post("/api/web_search/searxng/stop")
def api_web_search_searxng_stop():
    return _searxng_action("stop")


@bp.post("/api/web_search/searxng/restart")
def api_web_search_searxng_restart():
    return _searxng_action("restart")
