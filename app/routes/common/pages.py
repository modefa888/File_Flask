"""页面路由（HTML 页面入口，非 API）。

端点一览
--------
GET /             文件管理器首页（手机 UA 自动跳移动版，?view=desktop|mobile 强制）
GET /desktop      强制桌面版首页
GET /mobile       移动版首页
GET /m            移动版首页（短路径）
GET /mtools       移动版工具台（仅管理员显示入口）
GET /m/tools      移动版工具台（短路径别名）
GET /ide          IDE 代码编辑器页面
GET /collab       协作编辑邀请链接落地页（携 token 加入）"""
import re
import time

from flask import Blueprint, jsonify, make_response, redirect, render_template, request

from ... import config
from ...log import get_logger
from ...services.common import transport


_log = get_logger()
bp = Blueprint("pages", __name__)


# 移动端 User-Agent 识别（不含平板以下的小众设备，避免误判桌面）
_MOBILE_UA_RE = re.compile(
    r"(android|iphone|ipod|ipad|mobile|blackberry|windows phone|webos|"
    r"opera mini|harmonyos|huawei|micromessenger|qqbrowser|ucbrowser)",
    re.IGNORECASE,
)


@bp.route("/")
def index():
    _log.info("GET /")
    # 携带协作令牌的链接（邀请协作编辑）不属于文件管理器首页：
    # 自动重定向到 IDE 页，由 IDE 内的协作模块接管加入流程（旧链接兜底）
    collab_token = (request.args.get("collab") or "").strip()
    if collab_token:
        return redirect(f"/ide?collab={collab_token}")
    # 手机访问自动使用移动版；可通过 ?view=desktop / ?view=mobile 强制覆盖
    ua = request.headers.get("User-Agent", "")
    force = request.args.get("view")
    is_mobile = bool(_MOBILE_UA_RE.search(ua))
    if force == "desktop":
        is_mobile = False
    elif force == "mobile":
        is_mobile = True
    template = "mobile/mobile.html" if is_mobile else "index/index.html"
    return _render_page(template, **_mobile_ctx())


def _mobile_ctx():
    """移动版模板额外需要的上下文：is_admin 用于只给管理员显示「工具台」入口。"""
    from .auth import is_admin
    return {"is_admin": is_admin()}


def _render_page(template, **ctx):
    resp = make_response(render_template(template, **ctx))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    resp.headers['Pragma'] = 'no-cache'
    resp.headers['Expires'] = '0'
    return resp


# 移动版独立入口：无论什么设备，访问 /m 或 /mobile 都直接打开移动版
@bp.route("/m")
@bp.route("/mobile")
def mobile_entry():
    _log.info("GET /m (mobile entry)")
    return _render_page("mobile/mobile.html", **_mobile_ctx())


# 电脑版独立入口：访问 /desktop 强制打开桌面版
@bp.route("/desktop")
def desktop_entry():
    _log.info("GET /desktop (desktop entry)")
    return _render_page("index/index.html")


# 移动版「代理 + 下载」工具台：独立页面，只包含 V2Ray 代理与下载中心两个模块
@bp.route("/mtools")
@bp.route("/m/tools")
def mobile_tools_entry():
    _log.info("GET /m/tools (mobile tools entry)")
    return _render_page("mtools/mtools.html")


# 受限协作编辑页：受邀协作者（member）的专属页面 —— 只有文件树 + 协作编辑，
# 没有终端 / Git / AI / 运行 / 设置等任何其他功能（接口层也已封禁）
@bp.route("/collab")
def collab_entry():
    from .auth import is_admin, current_username
    _log.info("GET /collab token=%s", request.args.get("collab", ""))
    # collab_user：登录用户名（数据库 users 表）——协作编辑用它做固定昵称
    return _render_page("collab.html", is_admin=is_admin(),
                        collab_user=current_username())


# IDE 前端资源指纹（ide.html / partials / js / css 的 mtime+size 哈希，5 秒缓存）：
# 注入到页面 window.__ideRev，供看门狗判断「这个标签页跑的是不是最新脚本」——
# 用户常把旧标签页一直开着，修复后的脚本只有刷新才会生效；发现不一致时右下角提示刷新。
_IDE_REV_CACHE = {"at": 0.0, "rev": ""}


def _ide_asset_rev():
    import hashlib
    import os
    now = time.time()
    if _IDE_REV_CACHE["rev"] and now - _IDE_REV_CACHE["at"] < 5:
        return _IDE_REV_CACHE["rev"]
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                        "templates", "ide")
    h = hashlib.md5()
    try:
        for sub in ("", "partials", "js", "css"):
            d = os.path.join(root, sub) if sub else root
            if not os.path.isdir(d):
                continue
            for name in sorted(os.listdir(d)):
                if sub == "" and not name.endswith(".html"):
                    continue
                if sub and not name.endswith((".js", ".css", ".html")):
                    continue
                try:
                    st = os.stat(os.path.join(d, name))
                    h.update(("%s/%s:%d:%d;" % (sub, name, int(st.st_mtime), st.st_size)).encode("utf-8"))
                except OSError:
                    pass
    except Exception:
        pass
    rev = h.hexdigest()[:10]
    _IDE_REV_CACHE.update(at=now, rev=rev)
    return rev


@bp.route("/api/ide/rev")
def ide_rev():
    """当前 IDE 前端资源指纹（看门狗每 30 秒比对一次，发现新版本提示刷新）。"""
    resp = jsonify({"rev": _ide_asset_rev()})
    resp.headers["Cache-Control"] = "no-store"
    return resp


# 在线项目开发（类 VSCode）页面：访问 /ide?path=<文件夹绝对路径> —— 仅管理员
@bp.route("/ide")
def ide_entry():
    from .auth import is_admin, current_username
    if not is_admin():
        # 协作者误入 IDE 页：带协作令牌时转到受限协作页继续加入，否则也回协作页
        token = (request.args.get("collab") or "").strip()
        _log.info("GET /ide 被拒绝（非管理员），跳转 /collab token=%s", token)
        return redirect(f"/collab?collab={token}" if token else "/collab")
    _log.info("GET /ide path=%s", request.args.get("path", ""))
    # 注入传输加密公钥：前端提交 Token / API Key 前用它加密（见 services/common/transport.py）；
    # 同时注入登录用户名，协作编辑用做固定昵称（不能再随机生成）；
    # app_version 供「帮助 → 关于」显示版本号（app/config.py 的 APP_VERSION）；
    # ide_rev 是前端资源指纹，看门狗据此判断脚本是否过期
    return _render_page("ide/ide.html", tp_pub=transport.public_key_payload(),
                        collab_user=current_username(),
                        app_version=config.APP_VERSION,
                        ide_rev=_ide_asset_rev())


# 前端诊断上报（见 ide/js/00_preamble.js 的 initDiagReporter）：
# kind = stall（主线程长任务）/ jserror（JS 异常）/ deadclick（点击无响应，可能被遮罩挡住）
# 只把现场记进日志，便于定位偶发卡死，不落库、不回显
@bp.route("/api/ide/diag", methods=["POST"])
def ide_diag():
    try:
        d = request.get_json(silent=True) or {}
        raw = d.get("data") or ""
        kind = str(d.get("kind") or "stall")[:24]
        if isinstance(raw, str) and len(raw) <= 2000:
            _log.info("IDE_DIAG %s=%s", kind, raw)
            # 另存一份到 logs/ide_diag.log，排查时不用在 app.log 里大海捞针
            try:
                import os
                from ...log import _LOG_DIR
                if _LOG_DIR:
                    p = os.path.join(_LOG_DIR, "ide_diag.log")
                    with open(p, "a", encoding="utf-8") as f:
                        f.write("%s [%s] %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), kind, raw))
            except Exception:
                pass
    except Exception:
        pass
    return jsonify({"ok": True})
