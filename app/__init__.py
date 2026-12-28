"""应用工厂：create_app() —— Flask 应用入口。

负责装配配置、注册蓝图、安装请求日志中间件，并初始化持久化索引。
"""
import os
import socket
import threading
import time as _time
import urllib.parse

from flask import Flask, g

from . import config
from .log import get_logger


_log = get_logger()


def _sanitize_dead_proxy_env() -> None:
    """清掉「指向本机、但端口没在监听」的代理环境变量。

    开发机 / IDE 终端常预设 http_proxy=http://127.0.0.1:10809 留给代理内核；
    代理没启动时 urllib 会走它并直接 Connection refused，表现为
    「AI 接口连不上 / 网络请求全失败」，但直连其实是通的。这里启动时自检一次，
    失效就清掉（只影响本进程，no_proxy 保留）。
    """
    keys = ("http_proxy", "https_proxy", "all_proxy", "ftp_proxy",
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY")
    for k in keys:
        raw = str(os.environ.get(k) or "").strip()
        if not raw:
            continue
        try:
            u = urllib.parse.urlsplit(raw if "://" in raw else "http://" + raw)
            host = (u.hostname or "").lower()
            port = int(u.port or (443 if u.scheme == "https" else 80))
        except (TypeError, ValueError):
            continue
        if host not in ("127.0.0.1", "localhost", "::1"):
            continue
        try:
            with socket.create_connection((host, port), timeout=0.25):
                pass
        except OSError:
            os.environ.pop(k, None)
            _log.info("已清理失效的代理环境变量 %s=%s（本机端口未监听）", k, raw)


def create_app(test_config=None) -> Flask:
    _sanitize_dead_proxy_env()
    app = Flask(
        __name__,
        template_folder=config.TEMPLATE_FOLDER,
        static_folder=config.STATIC_FOLDER,
    )
    app.config.update(
        SECRET_KEY=config.SECRET_KEY,
        DEBUG=config.DEBUG,
        JSON_AS_ASCII=False,
        MAX_CONTENT_LENGTH=32 * 1024 * 1024,   # 32MB 请求体上限
        # 静态资源（vendor / 字体 / 自定义脚本）交给浏览器缓存，页面 HTML 仍 no-store
        SEND_FILE_MAX_AGE_DEFAULT=config.STATIC_CACHE_SECONDS,
        # 模板热重载（默认开启，可用 .env 的 TEMPLATES_AUTO_RELOAD 关闭）
        TEMPLATES_AUTO_RELOAD=config.TEMPLATES_AUTO_RELOAD,
    )
    # 用打包加载器把模板内联的 include 合并成带版本号的静态 bundle
    from .assets import BundledFileSystemLoader, vendor_bundle_url, warmup_templates
    app.jinja_loader = BundledFileSystemLoader(config.TEMPLATE_FOLDER)
    app.jinja_env.globals["vendor_bundle_url"] = vendor_bundle_url
    if test_config:
        app.config.update(test_config)
    app.jinja_env.auto_reload = app.config["TEMPLATES_AUTO_RELOAD"]

    _register_blueprints(app)
    _init_collab_ws(app)
    _install_compression(app)
    _install_request_logging(app)
    _install_error_handlers(app)
    _init_chat_engine()
    _init_index_engine()
    _init_cron_engine(app)
    _init_v2ray_traffic(app)
    _init_tgbot_engine(app)
    _sync_api_registry(app)
    warmup_templates(app)

    return app


def _register_blueprints(app: Flask) -> None:
    from .routes.common.auth import bp as auth_bp
    from .routes.common.pages import bp as pages_bp
    from .routes.common.browser import bp as browser_bp
    from .routes.common.zip import bp as zip_bp
    from .routes.common.delete import bp as delete_bp
    from .routes.common.vault import bp as vault_bp
    from .routes.common.archive_history import bp as archive_history_bp
    from .routes.common.fileops import bp as fileops_bp
    from .routes.common.index import bp as index_bp
    from .routes.common.dup import bp as dup_bp
    from .routes.common.dircompare import bp as dircompare_bp
    from .routes.common.versions import bp as versions_bp
    from .routes.common.webhooks import bp as webhooks_bp
    from .routes.common.webdav import bp as webdav_bp
    from .routes.common.progress_stream import bp as progress_stream_bp
    from .routes.common.play_stats import bp as play_stats_bp
    from .routes.ide.grep import bp as grep_bp
    from .routes.ide.git import bp as git_bp
    from .routes.ide.run import bp as run_bp
    from .routes.ide.port import bp as port_bp
    from .routes.ide.term import bp as term_bp
    from .routes.ide.termai import bp as termai_bp
    from .routes.ide.debug import bp as debug_bp
    from .routes.ide.env import bp as env_bp
    from .routes.ide.proc import bp as proc_bp
    from .routes.common.shares import bp as shares_bp
    from .routes.ide.ai import bp as ai_bp
    from .routes.ide.web_search import bp as web_search_bp
    from .routes.ide.agent import bp as agent_bp
    from .routes.ide.chat_history import bp as chat_history_bp
    from .routes.ide.pip import bp as pip_bp
    from .routes.ide.npm import bp as npm_bp
    from .routes.ide.plugins import bp as plugins_bp
    from .routes.common.dbconn import bp as dbconn_bp
    from .routes.ide.httpreq import bp as httpreq_bp
    from .routes.ide.cron import bp as cron_bp
    from .routes.ide.sshconn import bp as sshconn_bp
    from .routes.ide.sshfile import bp as sshfile_bp
    from .routes.ide.hints import bp as hints_bp
    from .routes.ide.collab import bp as collab_bp
    from .routes.ide.v2ray import bp as v2ray_bp
    from .routes.ide.iptv import bp as iptv_bp
    from .routes.ide.downloads import bp as downloads_bp
    from .routes.ide.scraper import bp as scraper_bp
    from .routes.ide.wallpaper import bp as wallpaper_bp
    from .routes.ide.workbuddy import bp as workbuddy_bp
    from .routes.ide.traecn import bp as traecn_bp
    from .routes.ide.codearts import bp as codearts_bp
    from .routes.ide.tunnel import bp as tunnel_bp
    from .routes.ide.tgbot import bp as tgbot_bp
    from .routes.adm.admin import bp as adm_bp
    from .routes.adm.update import bp as update_bp
    from .routes.adm.datasource import bp as datasource_bp
    for bp in (auth_bp, pages_bp, browser_bp, zip_bp, delete_bp, vault_bp, archive_history_bp,
               fileops_bp, index_bp, dup_bp, dircompare_bp, versions_bp,                webhooks_bp, webdav_bp,
               progress_stream_bp, play_stats_bp,
               grep_bp, git_bp, run_bp, port_bp,
               term_bp, termai_bp, debug_bp, env_bp, proc_bp, shares_bp, ai_bp, web_search_bp,
               agent_bp, chat_history_bp, pip_bp, npm_bp,
               plugins_bp, dbconn_bp, httpreq_bp, cron_bp, sshconn_bp, sshfile_bp, hints_bp, collab_bp,
               v2ray_bp, iptv_bp, downloads_bp, scraper_bp, wallpaper_bp, workbuddy_bp, traecn_bp,
               codearts_bp, tunnel_bp, tgbot_bp,
               adm_bp, update_bp, datasource_bp):
        app.register_blueprint(bp)


def _sync_api_registry(app: Flask) -> None:
    """把当前路由同步进接口登记表（store.db），供后台「接口模块 / 权限模块」与鉴权使用。"""
    try:
        from .services.adm import api_registry
        with app.app_context():
            api_registry.ensure_synced(force=True)
    except Exception as e:                      # 同步失败不应阻断服务启动
        _log.warning("接口登记表同步失败，继续启动: %s", e)


def _install_compression(app: Flask) -> None:
    """对文本类响应启用 Brotli / gzip 压缩。

    静态 bundle 在生成时已预压缩为 .br / .gz，请求时直接读取，免去实时压缩 CPU；
    其余文本响应（HTML/JSON/CSS/JS）按客户端 Accept-Encoding 实时压缩。
    只压缩文本类、非流式、非 Range 的响应，避免影响视频流 / SSE / 图片字体与文件下载。
    """
    import gzip
    from flask import request

    try:
        import brotli as _brotli
    except ImportError:
        _brotli = None

    _MIN_SIZE = 1024
    _MAX_SIZE = 8 * 1024 * 1024
    _GZIP_LEVEL = 6
    _BR_QUALITY = 4
    _MIMETYPES = frozenset({
        "text/html", "text/css", "text/plain", "text/javascript",
        "application/javascript", "application/json", "application/xml",
        "text/xml", "image/svg+xml", "application/manifest+json",
    })

    def _set_encoded(response, data, encoding):
        response.set_data(data)
        response.headers["Content-Encoding"] = encoding
        response.headers.pop("ETag", None)        # 压缩后的实体与未压缩版本 ETag 不同
        vary = response.headers.get("Vary", "")
        if "accept-encoding" not in vary.lower():
            response.headers["Vary"] = (vary + ", Accept-Encoding").lstrip(", ") if vary else "Accept-Encoding"

    def _close_wrapper(wrapper):
        """替换响应后关闭原 FileWrapper，避免文件句柄泄漏。"""
        if wrapper is not None:
            try:
                wrapper.close()
            except Exception:
                pass

    def _read_body(response):
        """取响应完整字节，返回 (data, wrapper)。

        send_file / send_static_file 用 FileWrapper + direct_passthrough；
        这里读完底层文件后先不关闭，只有响应确实被压缩替换时才关闭包装器，
        否则 WSGI 仍需迭代原 FileWrapper（提前关闭会导致 read of closed file）。
        """
        if response.content_length is not None and response.content_length > _MAX_SIZE:
            return None, None
        if response.is_streamed or response.direct_passthrough:
            wrapper = getattr(response, "response", None)
            fileobj = getattr(wrapper, "file", None)
            if fileobj is None or not hasattr(fileobj, "seek"):
                return None, None
            pos = fileobj.tell()
            fileobj.seek(0)
            data = fileobj.read()
            fileobj.seek(pos)
            return data, wrapper
        return response.get_data(), None

    @app.after_request
    def _compress_response(response):
        try:
            if request.method == "HEAD" or response.status_code == 204:
                return response
            if response.headers.get("Content-Encoding"):
                return response
            if response.status_code == 206 or "Range" in request.headers:
                return response
            disposition = response.headers.get("Content-Disposition", "").lower()
            if disposition.startswith("attachment"):
                return response
            mimetype = (response.mimetype or "").lower()
            if mimetype not in _MIMETYPES and not mimetype.startswith("text/"):
                return response
            accept = request.headers.get("Accept-Encoding", "").lower()
            use_br = _brotli is not None and "br" in accept
            use_gzip = "gzip" in accept
            if not (use_br or use_gzip):
                return response

            # 静态 bundle 直接发送预压缩文件（.br / .gz），零实时压缩开销
            if request.path.startswith("/static/dist/"):
                from .assets import DIST_DIR
                rel = request.path[len("/static/dist/"):]
                if rel and "/" not in rel and "\\" not in rel:
                    raw_path = os.path.join(DIST_DIR, rel)
                    suffix = ".br" if use_br else ".gz"
                    pre_path = raw_path + suffix
                    if os.path.isfile(pre_path):
                        wrapper = getattr(response, "response", None)
                        with open(pre_path, "rb") as f:
                            _set_encoded(response, f.read(), "br" if use_br else "gzip")
                        _close_wrapper(wrapper)
                        return response

            data, wrapper = _read_body(response)
            if data is None or len(data) < _MIN_SIZE:
                return response
            if use_br:
                compressed = _brotli.compress(data, quality=_BR_QUALITY)
                if len(compressed) < len(data):
                    _set_encoded(response, compressed, "br")
                    _close_wrapper(wrapper)
                    return response
            if use_gzip:
                compressed = gzip.compress(data, compresslevel=_GZIP_LEVEL)
                if len(compressed) < len(data):
                    _set_encoded(response, compressed, "gzip")
                    _close_wrapper(wrapper)
        except Exception:
            pass                                  # 压缩失败时返回原始响应，不影响功能
        return response


def _install_request_logging(app: Flask) -> None:
    """为每个 HTTP 请求/响应记录 JSON 结构化日志。"""
    from flask import request

    @app.before_request
    def _before_request():
        g._start = _time.monotonic()
        g.request_method = request.method
        g.request_path = request.path

    @app.after_request
    def _after_request(response):
        latency = None
        start = getattr(g, "_start", None)
        if start is not None:
            latency = round((_time.monotonic() - start) * 1000, 2)
        # 某些 before_request（如登录重定向）可能未设置 g 属性，回退到 request 取值
        method = getattr(g, "request_method", None) or request.method
        path = getattr(g, "request_path", None) or request.path
        _log.info(
            "HTTP %s %s %s",
            response.status_code, method, path,
            extra={
                "method": method, "path": path,
                "status": response.status_code, "latency_ms": latency,
            },
        )
        # 接口请求统计（累计次数，含成功 / 失败）：只累加内存，后台线程批量落库
        try:
            rule = getattr(request, "url_rule", None)
            from .services.adm import api_registry
            api_registry.record_request(rule.rule if rule is not None else path, method,
                                        response.status_code)
        except Exception:
            pass
        # 操作审计日志：所有写操作（POST/PUT/PATCH/DELETE）落 op_log，后台「操作历史」可查
        try:
            from .services.common import oplog
            oplog.record_from_request(request, response.status_code, method, path,
                                      response=response)
        except Exception:
            pass
        # 用户活跃度：记录「最后使用接口 / 最后使用时间」（后台用户列表展示）。
        # 只记成功的 API 请求；users.touch_api 内部有节流，不会每个请求都写库。
        try:
            if path.startswith("/api/") and response.status_code < 400:
                from .routes.common.auth import current_username
                from .services.common import users as users_svc
                uname = current_username()
                if uname:
                    users_svc.touch_api(uname, "%s %s" % (method, path))
        except Exception:
            pass
        # 页面（HTML）禁止缓存：模板 / 内联脚本改动后普通刷新即可生效，
        # 否则浏览器可能一直用旧页面，表现为「新功能没出现 / 图标不对」
        try:
            if response.mimetype == "text/html" and response.status_code < 400:
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                response.headers["Pragma"] = "no-cache"
                response.headers["Expires"] = "0"
        except Exception:
            pass
        return response


def _install_error_handlers(app: Flask) -> None:
    """统一错误页：/api 请求仍返回 JSON，页面请求渲染科技感错误页。"""
    from flask import request, render_template, jsonify

    _META = {
        400: ("请求有误", "服务器无法理解这次请求，请检查参数后重试。"),
        403: ("禁止访问", "你没有权限访问该资源。"),
        404: ("页面走丢了", "你访问的地址不存在，或者链接已经失效。"),
        405: ("方法不被允许", "该地址不支持这种请求方式。"),
        429: ("请求过于频繁", "访问太频繁了，请稍后再试。"),
        500: ("服务器开小差了", "服务内部出现异常，请稍后重试。"),
    }

    def _handle_error(e):
        code = getattr(e, "code", 500) or 500
        if code >= 500:
            _log.error("请求异常 %s %s: %s", code, request.path,
                       getattr(e, "original_exception", None) or e)
        # 接口请求保持 JSON，避免前端的 res.json() 解析失败
        if request.path.startswith("/api/"):
            title = _META.get(code, ("出错了", ""))[0]
            return jsonify({"error": title, "code": code}), code
        title, message = _META.get(code, ("出错了", "请求未能完成。"))
        path = request.path
        if request.query_string:
            path += "?" + request.query_string.decode("utf-8", "ignore")
        return render_template("error.html", code=code, title=title,
                               message=message, path=path), code

    for _code in (400, 403, 404, 405, 429, 500):
        app.register_error_handler(_code, _handle_error)


def _init_collab_ws(app: Flask) -> None:
    """初始化协作编辑的 WebSocket 通道（flask-sock，兼容 Werkzeug 开发服务器）。

    缺少依赖或初始化失败时仅告警，不阻断主服务启动。
    """
    try:
        from flask_sock import Sock
        from .routes.ide.collab import register_collab_ws
        sock = Sock()
        sock.init_app(app)
        register_collab_ws(sock)
        _log.info("协作编辑 WebSocket 已就绪 (/ws/collab)")
    except Exception as e:                      # 失败不应阻断服务启动
        _log.warning("协作编辑 WebSocket 初始化失败，继续启动: %s", e)


def _init_chat_engine() -> None:
    """初始化 AI 对话历史持久化库。"""
    from .services.ide.chatdb import init_chat_db
    try:
        init_chat_db()
    except Exception as e:                      # 初始化失败不应阻断服务启动
        _log.warning("对话历史库初始化失败，继续启动: %s", e)


def _init_cron_engine(app=None) -> None:
    """启动定时任务调度器（幂等）。

    debug + reloader 模式下父进程也会 create_app，父进程不启动，避免同一任务被触发两次。
    """
    import os as _os
    if app is not None and getattr(app, "debug", False) and _os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        _log.info("调试重载父进程：跳过定时任务调度器")
        return
    try:
        from .services.ide import cronsvc
        cronsvc.ensure_scheduler()
    except Exception as e:                      # 调度器失败不应阻断服务启动
        _log.warning("定时任务调度器启动失败，继续启动: %s", e)


def _init_v2ray_traffic(app=None) -> None:
    """启动流量统计采样线程（幂等）。

    V2Ray 的流量是「本次内核计数 - 上次内核计数」累加到库的，采样线程必须常驻：
    以前只在打开「概览 / 本地节点」页时才按需启动，关掉页面后这段时间的流量
    直接永久丢失（表现为「刷了半小时视频，累计流量一点没涨」）。
    """
    import os as _os
    if app is not None and getattr(app, "debug", False) and _os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    try:
        from .services.ide import v2raymgr, v2ray_server
        v2raymgr.ensure_stats_thread()
        v2ray_server.ensure_stat_thread()
        v2raymgr.ensure_speedtest_thread()      # 定时测速线程（关闭状态时空转等待）
    except Exception as e:                      # noqa: BLE001
        _log.warning("流量统计采样线程启动失败，继续启动: %s", e)


def _init_tgbot_engine(app=None) -> None:
    """唤醒所有已启用 TG Bot 的 getUpdates 轮询线程（幂等；debug reloader 父进程跳过）。"""
    import os as _os
    if app is not None and getattr(app, "debug", False) and _os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        return
    try:
        from .services.ide import tgbot
        tgbot.start_all()
    except Exception as e:                      # noqa: BLE001
        _log.warning("TG Bot 轮询启动失败，继续启动: %s", e)


def _init_index_engine() -> None:
    """初始化持久化索引：加载元信息、启动后台扫描调度器。

    索引库已被清空 / 尚未创建时，建表与查表都只会作用于内存空库，
    不会在磁盘生成 .db；只有用户手动重建索引完成才会重新落盘。
    """
    from .services.common.db import _init_index_db
    from .services.common.indexer import (
        _load_index_meta, _schedule_index_scan, _build_index, _INDEX_META,
    )

    try:
        _init_index_db()
        index_loaded = _load_index_meta()
        # 后台调度器只响应手动 / API 触发的信号，不自动定时扫描；
        # 首次启动也不再自动全盘索引，完全交由用户在界面手动「重建索引」。
        _schedule_index_scan()
        if not index_loaded:
            _log.info("未找到已有索引，等待用户在界面手动启动索引（不自动扫描）")
    except Exception as e:                      # 索引初始化失败不应阻断服务启动
        _log.warning("索引初始化失败，继续启动: %s", e)