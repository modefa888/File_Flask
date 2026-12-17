"""插件管理蓝图：列举 / 安装 / 启用禁用 / 卸载 / 提供入口；以及受限文件读写代理。

路由（无统一前缀，每个写全路径，与项目其它蓝图一致）：
    GET  /api/plugins                      列出所有已安装插件（读 data/plugins/<id>/plugin.json）
    POST /api/plugins/install              multipart 上传 zip，解压到 data/plugins/<id>（id 取自 plugin.json）
    POST /api/plugins/<pid>/toggle         body {enabled:bool} 切换启用/禁用（写回 plugin.json）
    POST /api/plugins/<pid>/uninstall      删除 data/plugins/<pid>
    GET  /api/plugins/<pid>/main.js        仅当 enabled 时返回插件入口文件（按 plugin.json 的 main 字段）
    POST /api/plugins/fs/read              body {path} 读取文本文件内容（供插件使用）
    POST /api/plugins/fs/write             body {path,content} 写文本文件（供插件使用）

安全说明：
    - 插件 id 仅允许 [A-Za-z0-9_-]{1,64}；zip 解压前校验无绝对/穿越路径。
    - main.js 入口限制在插件目录内，禁止跳出。
    - 文件读写接口不限制路径根（IDE 本身即可访问任意文件），只做归一化与存在性检查。
    当前为「可信插件」模型：插件由用户自行安装，与 VS Code 默认信任用户安装的扩展一致。
"""
import ipaddress
import json
import os
import re
import shutil
import socket
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import datetime, timezone

from flask import Blueprint, request, jsonify, send_file, send_from_directory

from ... import config
from ...log import get_logger
from ...services.common import proxyutil
from ...services.common.store_db import store_conn, store_tx, migrate_json_once

_log = get_logger()

bp = Blueprint("plugins", __name__)

PLUGINS_DIR = os.path.join(config.DATA_ROOT, "plugins")
os.makedirs(PLUGINS_DIR, exist_ok=True)
REGISTRY_FILE = os.path.join(PLUGINS_DIR, "registry.json")

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _plugin_dir(pid):
    return os.path.join(PLUGINS_DIR, pid)


def _remove_path(path):
    """删除插件路径：兼容符号链接 / 普通文件 / 目录（shutil.rmtree 不能处理符号链接）。"""
    if os.path.islink(path) or os.path.isfile(path):
        os.remove(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def _load_registry():
    """读取插件登记簿（store.db 的 plugin_registry / plugin_history 表）。"""
    plugins = {}
    history = []
    try:
        conn = store_conn()
        try:
            for r in conn.execute(
                    "SELECT id, name, version, status, installed_at, uninstalled_at, updated_at "
                    "FROM plugin_registry"):
                plugins[r["id"]] = {
                    "id": r["id"], "name": r["name"], "version": r["version"],
                    "status": r["status"], "installed_at": r["installed_at"],
                    "uninstalled_at": r["uninstalled_at"], "updated_at": r["updated_at"],
                }
            for r in conn.execute(
                    "SELECT action, id, name, version, at FROM plugin_history ORDER BY seq ASC"):
                history.append({"action": r["action"], "id": r["id"], "name": r["name"],
                                "version": r["version"], "at": r["at"]})
        finally:
            conn.close()
    except Exception:
        pass
    return {"plugins": plugins, "history": history}


def _save_registry(data):
    """整表覆盖写入插件登记簿（保持调用方原有的「读-改-写」语义）。"""
    data = data if isinstance(data, dict) else {}
    plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
    history = data.get("history") if isinstance(data.get("history"), list) else []
    try:
        with store_tx() as conn:
            conn.execute("DELETE FROM plugin_registry")
            for pid, e in plugins.items():
                e = e if isinstance(e, dict) else {}
                conn.execute(
                    "INSERT OR REPLACE INTO plugin_registry "
                    "(id, name, version, status, installed_at, uninstalled_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (str(pid), e.get("name") or str(pid), e.get("version") or "0.0.0",
                     e.get("status") or "", e.get("installed_at"), e.get("uninstalled_at"),
                     e.get("updated_at")))
            conn.execute("DELETE FROM plugin_history")
            for it in history[-500:]:
                if not isinstance(it, dict):
                    continue
                conn.execute(
                    "INSERT INTO plugin_history (action, id, name, version, at) "
                    "VALUES (?,?,?,?,?)",
                    (it.get("action") or "", it.get("id") or "", it.get("name") or "",
                     it.get("version") or "0.0.0", it.get("at") or ""))
    except Exception as e:
        _log.warning("写入插件登记簿失败: %s", e)


def _migrate_legacy_registry():
    """旧版 data/plugins/registry.json 一次性导入。"""
    def _import(conn, data):
        if not isinstance(data, dict):
            return
        plugins = data.get("plugins") if isinstance(data.get("plugins"), dict) else {}
        for pid, e in plugins.items():
            e = e if isinstance(e, dict) else {}
            conn.execute(
                "INSERT OR REPLACE INTO plugin_registry "
                "(id, name, version, status, installed_at, uninstalled_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (str(pid), e.get("name") or str(pid), e.get("version") or "0.0.0",
                 e.get("status") or "", e.get("installed_at"), e.get("uninstalled_at"),
                 e.get("updated_at")))
        for it in (data.get("history") if isinstance(data.get("history"), list) else []):
            if not isinstance(it, dict):
                continue
            conn.execute(
                "INSERT INTO plugin_history (action, id, name, version, at) VALUES (?,?,?,?,?)",
                (it.get("action") or "", it.get("id") or "", it.get("name") or "",
                 it.get("version") or "0.0.0", it.get("at") or ""))

    migrate_json_once("json_migrated:plugin_registry", REGISTRY_FILE, _import)


_migrate_legacy_registry()


def _registry_record(action, meta):
    """写入一条安装 / 卸载记录，并维护插件状态与历史。

    action: "install" | "uninstall"
    meta:   插件元数据 dict（至少含 id；name/version 可选）
    """
    try:
        pid = str(meta.get("id", "")).strip()
        if not pid:
            return
        data = _load_registry()
        now = datetime.now(timezone.utc).isoformat()
        entry = data["plugins"].get(pid) or {}
        entry["id"] = pid
        entry["name"] = meta.get("name", pid)
        entry["version"] = meta.get("version", "0.0.0")
        if action == "install":
            entry["status"] = "installed"
            entry["installed_at"] = entry.get("installed_at") or now
            entry["uninstalled_at"] = None
        else:
            entry["status"] = "uninstalled"
            entry["uninstalled_at"] = now
        entry["updated_at"] = now
        data["plugins"][pid] = entry
        data["history"].append({
            "action": action, "id": pid,
            "name": meta.get("name", pid), "version": meta.get("version", "0.0.0"),
            "at": now,
        })
        if len(data["history"]) > 500:
            data["history"] = data["history"][-500:]
        _save_registry(data)
    except Exception as e:
        _log.warning("更新插件登记簿失败: %s", e)


def _load_meta(pid):
    mp = os.path.join(_plugin_dir(pid), "plugin.json")
    if not os.path.isfile(mp):
        return None
    try:
        with open(mp, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _list_plugins():
    out = []
    if not os.path.isdir(PLUGINS_DIR):
        return out
    # 登记簿里的安装/更新时间并入列表（扩展详情弹窗展示用），读取失败不影响插件列举
    reg = {}
    try:
        reg = _load_registry().get("plugins", {}) or {}
    except Exception:
        reg = {}
    for name in sorted(os.listdir(PLUGINS_DIR)):
        meta = _load_meta(name)
        if meta is None:
            continue
        # 目录名是插件唯一真实 id（toggle/uninstall/main.js 等路由都以目录名为键）。
        # 强制覆盖 manifest 里的 id，避免手工拷贝的目录与已装插件 manifest 同 id 时，
        # 列表出现两张相同卡片、启用状态互相干扰的问题。
        meta["id"] = name
        meta.setdefault("name", name)
        meta.setdefault("version", "0.0.0")
        meta.setdefault("enabled", True)
        e = reg.get(name) or {}
        if e.get("installed_at"):
            meta["installed_at"] = e["installed_at"]
        if e.get("updated_at"):
            meta["updated_at"] = e["updated_at"]
        out.append(meta)
    return out


def _save_meta(pid, meta):
    with open(os.path.join(_plugin_dir(pid), "plugin.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


@bp.route("/api/plugins", methods=["GET"])
def list_plugins():
    """插件列表（返回数组，IDE 插件系统依赖此结构，勿改动返回形态）。"""
    return jsonify(_list_plugins())


@bp.route("/api/plugins/list", methods=["GET"])
def list_plugins_paged():
    """插件列表（后台管理用）：支持关键字搜索与分页，返回 {items, total}。"""
    from ..common.paginate import paginate
    page_items, total = paginate(_list_plugins(), request)
    return jsonify({"items": page_items, "total": total})


@bp.route("/api/plugins/registry", methods=["GET"])
def plugin_registry():
    """查看插件登记簿：已安装 / 已卸载历史（store.db 的 plugin_registry / plugin_history 表）。

    每条历史记录附加：
        exists  data/plugins/<id> 代码目录是否仍然存在（卸载只停用；代码可能保留）
        meta    代码仍存在时的 plugin.json（供前端「重新安装热部署」直接激活）
    """
    data = _load_registry()
    for it in data.get("history", []):
        pid = str(it.get("id", "")).strip()
        d = _plugin_dir(pid) if _ID_RE.match(pid) else ""
        it["exists"] = bool(d) and os.path.isdir(d)
        it["meta"] = _load_meta(pid) if it["exists"] else None
    return jsonify(data)


@bp.route("/api/plugins/install", methods=["POST"])
def install_plugin():
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "缺少插件包（zip）"}), 400
    tmp = tempfile.mkdtemp(prefix="plg_")
    try:
        zpath = os.path.join(tmp, "plugin.zip")
        f.save(zpath)
        try:
            zf = zipfile.ZipFile(zpath)
        except zipfile.BadZipFile:
            return jsonify({"error": "不是有效的 zip 包"}), 400
        # 校验无绝对路径 / 目录穿越；用 with 保证异常路径也关闭句柄
        with zf:
            names = zf.namelist()
            for n in names:
                norm = n.replace("\\", "/")
                if norm.startswith("/") or ".." in norm.split("/"):
                    return jsonify({"error": "插件包包含非法路径"}), 400
            zf.extractall(tmp)
        # 定位 plugin.json（允许根目录直接是插件文件，或嵌套一层目录）
        top = ""
        for n in sorted(os.listdir(tmp)):
            if os.path.isfile(os.path.join(tmp, n, "plugin.json")):
                top = n
                break
        mpath = os.path.join(tmp, top, "plugin.json")
        if not os.path.isfile(mpath):
            return jsonify({"error": "插件包缺少 plugin.json"}), 400
        try:
            with open(mpath, encoding="utf-8") as mf:
                meta = json.load(mf)
        except Exception as e:
            return jsonify({"error": "plugin.json 解析失败：" + str(e)}), 400
        pid = str(meta.get("id", "")).strip()
        if not _ID_RE.match(pid):
            return jsonify({"error": "plugin.json 的 id 非法（仅限字母数字 _ -，1-64 位）"}), 400
        src = os.path.join(tmp, top) if top else tmp
        dest = _plugin_dir(pid)
        if os.path.islink(dest) or os.path.exists(dest):
            _remove_path(dest)
        shutil.copytree(src, dest)
        # 规范化 manifest
        meta.setdefault("name", pid)
        meta.setdefault("enabled", True)
        meta["installed"] = True
        _save_meta(pid, meta)
        _registry_record("install", meta)
        return jsonify({"success": True, "plugin": meta})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@bp.route("/api/plugins/install-files", methods=["POST"])
def install_plugin_files():
    """以 JSON 文件字典直接安装插件（AI 生成插件一键安装 / 热部署用，免去打包 zip）。

    body: {files: {"plugin.json": "<json 文本>", "main.js": "<源码>", ...}}
    校验与 /install 一致：必须有 plugin.json、id 合法、文件名无穿越、入口文件存在。
    返回 {success, plugin}，前端随后自行停用旧实例并激活新代码（热部署）。
    """
    data = request.get_json(silent=True) or {}
    files = data.get("files")
    if not isinstance(files, dict) or not files:
        return jsonify({"error": "缺少 files 文件字典"}), 400
    meta_raw = files.get("plugin.json")
    if meta_raw is None:
        return jsonify({"error": "缺少 plugin.json"}), 400
    try:
        meta = json.loads(meta_raw) if isinstance(meta_raw, str) else meta_raw
        if not isinstance(meta, dict):
            raise ValueError("plugin.json 顶层必须是对象")
    except Exception as e:
        return jsonify({"error": "plugin.json 解析失败：" + str(e)}), 400
    pid = str(meta.get("id", "")).strip()
    if not _ID_RE.match(pid):
        return jsonify({"error": "plugin.json 的 id 非法（仅限字母数字 _ -，1-64 位）"}), 400
    tmp = tempfile.mkdtemp(prefix="plgf_")
    try:
        for name, content in files.items():
            rel = str(name).replace("\\", "/").strip("/")
            if (not rel or rel.startswith(".") or ".." in rel.split("/")
                    or rel.lower().endswith((".py", ".sh", ".exe", ".bat"))):
                return jsonify({"error": "非法文件名：" + str(name)[:64]}), 400
            fp = os.path.join(tmp, rel)
            parent = os.path.dirname(fp)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            with open(fp, "w", encoding="utf-8") as fh:
                fh.write(content if isinstance(content, str) else str(content))
        main = str(meta.get("main", "main.js")).strip()
        if not main or "/" in main or "\\" in main or main.startswith("."):
            return jsonify({"error": "main 字段非法"}), 400
        if not os.path.isfile(os.path.join(tmp, main)):
            return jsonify({"error": "入口文件缺失：" + main}), 400
        dest = _plugin_dir(pid)
        if os.path.islink(dest) or os.path.exists(dest):
            _remove_path(dest)
        shutil.copytree(tmp, dest)
        meta.setdefault("name", pid)
        meta.setdefault("enabled", True)
        meta["installed"] = True
        _save_meta(pid, meta)
        _registry_record("install", meta)
        return jsonify({"success": True, "plugin": meta})
    except Exception as e:
        return jsonify({"error": str(e)}), 500
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@bp.route("/api/plugins/<pid>/toggle", methods=["POST"])
def toggle_plugin(pid):
    if not _ID_RE.match(pid):
        return jsonify({"error": "非法插件 id"}), 400
    meta = _load_meta(pid)
    if meta is None:
        return jsonify({"error": "插件不存在"}), 404
    body = request.get_json(silent=True) or {}
    meta["enabled"] = bool(body.get("enabled", not meta.get("enabled", True)))
    _save_meta(pid, meta)
    return jsonify({"success": True, "enabled": meta["enabled"]})


@bp.route("/api/plugins/<pid>/uninstall", methods=["POST"])
def uninstall_plugin(pid):
    if not _ID_RE.match(pid):
        return jsonify({"error": "非法插件 id"}), 400
    dest = _plugin_dir(pid)
    if not os.path.islink(dest) and not os.path.exists(dest):
        return jsonify({"error": "插件不存在"}), 404
    # 卸载前先取元数据（删除后无法再读），用于登记簿记录
    meta = _load_meta(pid) or {}
    try:
        _remove_path(dest)          # 一并删除插件目录（兼容软链接 / 普通目录）
    except Exception as e:
        return jsonify({"error": "卸载失败：" + str(e)}), 500
    _registry_record("uninstall", {"id": pid, "name": meta.get("name", pid), "version": meta.get("version", "0.0.0")})
    return jsonify({"success": True})


@bp.route("/api/plugins/<pid>/main.js")
def serve_main(pid):
    if not _ID_RE.match(pid):
        return jsonify({"error": "非法插件 id"}), 400
    meta = _load_meta(pid)
    if meta is None:
        return jsonify({"error": "插件不存在"}), 404
    if not meta.get("enabled", True):
        return jsonify({"error": "插件已禁用"}), 403
    main = str(meta.get("main", "main.js")).strip()
    if not main or "/" in main or "\\" in main or main.startswith("."):
        return jsonify({"error": "main 字段非法"}), 400
    base = os.path.normpath(_plugin_dir(pid))
    mpath = os.path.normpath(os.path.join(base, main))
    if not (mpath == base or mpath.startswith(base + os.sep)):
        return jsonify({"error": "入口路径非法"}), 400
    if not os.path.isfile(mpath):
        return jsonify({"error": "入口文件缺失：" + main}), 404
    return send_file(mpath, mimetype="application/javascript", conditional=True)


@bp.route("/api/plugins/<pid>/asset/<path:filename>", methods=["GET"])
def serve_asset(pid, filename):
    """提供插件内的静态资源（index.html / style.css / 图片等）。

    用于插件以 index.html + css 渲染富页面（宿主以 iframe 加载）。
    路径受 send_from_directory 的穿越防护约束，只能取插件目录内的文件。
    """
    if not _ID_RE.match(pid):
        return jsonify({"error": "非法插件 id"}), 400
    meta = _load_meta(pid)
    if meta is None:
        return jsonify({"error": "插件不存在"}), 404
    base = os.path.normpath(_plugin_dir(pid))
    try:
        return send_from_directory(base, filename)
    except Exception:
        return jsonify({"error": "资源不存在"}), 404


@bp.route("/api/plugins/fs/read", methods=["POST"])
def fs_read():
    data = request.get_json(silent=True) or {}
    path = str(data.get("path", "")).strip()
    if not path:
        return jsonify({"error": "未指定路径"}), 400
    fp = os.path.abspath(os.path.normpath(path))
    if not os.path.isfile(fp):
        return jsonify({"error": "文件不存在"}), 404
    try:
        with open(fp, encoding="utf-8", errors="replace") as fh:
            content = fh.read()
    except Exception as e:
        return jsonify({"error": "读取失败：" + str(e)}), 400
    return jsonify({"success": True, "path": fp, "content": content})


@bp.route("/api/plugins/fs/write", methods=["POST"])
def fs_write():
    data = request.get_json(silent=True) or {}
    path = str(data.get("path", "")).strip()
    content = data.get("content", "")
    if not path:
        return jsonify({"error": "未指定路径"}), 400
    fp = os.path.abspath(os.path.normpath(path))
    try:
        parent = os.path.dirname(fp)
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        if os.path.isdir(fp):
            return jsonify({"error": "目标已是目录"}), 400
        with open(fp, "w", encoding="utf-8") as fh:
            fh.write(content)
    except Exception as e:
        return jsonify({"error": "写入失败：" + str(e)}), 500
    return jsonify({"success": True, "path": fp})


@bp.route("/api/plugins/http", methods=["POST"])
def http_proxy():
    """供插件请求「其他网站 / 第三方接口」的服务端转发（也可用于设置页的代理连通性测试）。

    两种用法（对应前端 IDE.api.direct / IDE.api.proxy）：
      - 不代理：proxy 留空 / mode=none → 由本服务直接发起请求（绕开浏览器 CORS）。
      - 走代理：proxy 传地址（如 http://127.0.0.1:7890）或 mode=system → 经由代理访问目标。

    body: { url, method?, headers?, body?, proxy?, mode?, noProxy?, timeout?, insecure?,
            filterMode?, filterList? }
        mode       none / manual / system（缺省按 manual 处理，兼容旧调用）
        noProxy    逗号分隔的「不走代理」例外（域名后缀 / 通配 / IP）
        timeout    秒，夹到 1 ~ 120，默认 20
        insecure   为 true 时跳过 SSL 证书校验
        filterMode 网站过滤 off / block（黑名单）/ allow（白名单）
        filterList 过滤名单，逗号分隔，支持域名后缀与通配
    返回: { success, status, headers, text, elapsed, proxy, mode } 或 { error }（带状态码）
    """
    data = request.get_json(silent=True) or {}
    url = str(data.get("url", "")).strip()
    if not url:
        return jsonify({"error": "未指定 url"}), 400
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return jsonify({"error": "仅支持 http/https"}), 400

    # 网站过滤：命中直接拒绝，不发任何网络请求（黑名单 / 白名单见「设置 → 网络/代理」）
    f_mode = data.get("filterMode", data.get("filter_mode", ""))
    f_list = data.get("filterList", data.get("filter_list", ""))
    if proxyutil.normalize_filter_mode(f_mode) != "off":
        blocked, why = proxyutil.site_filtered(parsed.hostname or "", f_mode, f_list)
        if blocked:
            host = parsed.hostname or url
            return jsonify({"success": False, "blocked": True, "host": host,
                            "error": "已阻止访问 %s：%s" % (host, why)}), 403

    method = str(data.get("method", "GET")).upper()
    headers = data.get("headers") or {}
    if not isinstance(headers, dict):
        headers = {}
    raw_body = data.get("body")
    body_bytes = None
    if raw_body is not None:
        body_bytes = raw_body.encode("utf-8") if isinstance(raw_body, str) else raw_body

    # 代理模式：none 直连 / manual 用 proxy / system 读环境变量；缺省视为 manual（兼容旧调用）
    mode = str(data.get("mode", "") or "").strip().lower()
    if mode not in ("none", "manual", "system"):
        mode = "manual"
    try:
        proxy = proxyutil.resolve_proxy(mode, data.get("proxy", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    no_proxy = str(data.get("noProxy", data.get("no_proxy", "")) or "").strip()
    try:
        timeout = float(data.get("timeout") or 20)
    except (TypeError, ValueError):
        timeout = 20
    timeout = max(1, min(120, timeout))
    insecure = bool(data.get("insecure"))

    opener = proxyutil.build_opener(proxy=proxy, no_proxy=no_proxy, insecure=insecure)
    req = urllib.request.Request(url, data=body_bytes, method=method, headers=dict(headers))

    t0 = time.time()
    meta = {"elapsed": 0, "proxy": proxy, "mode": mode}
    try:
        resp = opener.open(req, timeout=timeout)
        charset = resp.headers.get_content_charset() or "utf-8"
        text = resp.read().decode(charset, errors="replace")
        meta["elapsed"] = int((time.time() - t0) * 1000)
        return jsonify({"success": True, "status": resp.status,
                        "headers": dict(resp.headers), "text": text, **meta})
    except urllib.error.HTTPError as e:
        charset = (e.headers.get_content_charset() or "utf-8") if e.headers else "utf-8"
        text = e.read().decode(charset, errors="replace") if e.headers else ""
        meta["elapsed"] = int((time.time() - t0) * 1000)
        return jsonify({"success": False, "status": e.code,
                        "error": proxyutil.http_status_text(e.code), "text": text, **meta}), e.code
    except Exception as e:
        # 网络层异常统一翻成中文，前端直接把 error 展示给用户，不暴露 urlopen 英文报错
        meta["elapsed"] = int((time.time() - t0) * 1000)
        return jsonify({"success": False, "error": proxyutil.friendly_error(e, url), **meta}), 502



