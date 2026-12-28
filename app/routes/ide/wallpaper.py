"""IDE 界面背景：Bing 每日壁纸图库代理 + 本地上传 / 缓存。

GET    /api/ide/wallpaper/bing?n=8&mkt=zh-CN   获取最近 n 天 Bing 壁纸列表（只读、内存缓存）
GET    /api/ide/wallpaper/image?url=<bing_url> 白名单代理单张 Bing 图片并落盘缓存
GET    /api/ide/wallpaper/local                列出本地背景（用户上传 + 已缓存的 Bing 壁纸）
POST   /api/ide/wallpaper/upload               上传一张或多张本地背景图（JPG / PNG / WebP / GIF）
DELETE /api/ide/wallpaper/upload/<name>        删除已上传的本地背景图
GET    /api/ide/wallpaper/local/<name>         读取本地背景图片

说明：浏览器直接请求 bing.com 会受跨域 / 网络波动影响，这里由服务端代理并缓存，
断网时仍可从已缓存的本地壁纸中挑选。Bing 代理仅允许 bing.com 的 /th?id=OHR.* 图片，
避免被当成任意 URL 代理（SSRF）；上传仅接受经魔数校验的图片并只保存在专用目录。
"""
import hashlib
import json
import os
import re
import time
import urllib.parse

import requests
from flask import Blueprint, jsonify, request, send_file

from ... import config
from ...log import get_logger

_log = get_logger()
bp = Blueprint("ide_wallpaper", __name__)

_BING_API = "https://www.bing.com/HPImageArchive.aspx"
_BING_ORIGIN = "https://www.bing.com"
_CACHE_DIR = os.path.join(config.DATA_ROOT, ".bing_wallpaper")
_UPLOAD_DIR = os.path.join(config.DATA_ROOT, ".wallpaper_uploads")
_UPLOAD_META = os.path.join(_UPLOAD_DIR, "_meta.json")
os.makedirs(_CACHE_DIR, exist_ok=True)
os.makedirs(_UPLOAD_DIR, exist_ok=True)

_IMG_MIME = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_MAX_UPLOAD_SIZE = 12 * 1024 * 1024      # 单张图片上限 12MB（全局请求体上限 32MB）
_MAX_UPLOAD_FILES = 10                    # 单次请求最多文件数

_TTL = 3 * 3600                 # 列表内存缓存 3 小时（Bing 每日更新一次）
_img_cache = {"at": 0, "images": None}
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{4,120}$")
_BING_IMG_RE = re.compile(r"^https?://(?:www\.)?bing\.com/th\?id=(OHR\.[A-Za-z0-9_.-]+)(?:&.*)?$", re.I)


def _img_id(raw_url):
    """稳定的缓存文件名（用 URL 哈希，避免 id 中带点号等字符）。"""
    return "ohr_" + hashlib.sha1(raw_url.encode("utf-8")).hexdigest()[:16]


def _proxy_url(raw_url):
    """把 Bing 相对图片地址转成走本服务代理的 URL。"""
    return "/api/ide/wallpaper/image?url=" + urllib.parse.quote(raw_url, safe="")


def _cache_path(raw_url):
    return os.path.join(_CACHE_DIR, _img_id(raw_url) + ".jpg")


def _load_upload_meta():
    try:
        with open(_UPLOAD_META, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_upload_meta(meta):
    try:
        tmp = _UPLOAD_META + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _UPLOAD_META)
    except OSError as e:
        _log.warning("保存壁纸元数据失败: %s", e)


def _valid_local_name(name):
    ext = os.path.splitext(str(name or ""))[1].lower()
    if ext not in _IMG_MIME:
        return False
    return bool(_SAFE_NAME_RE.match(name[:-len(ext)]))


def _sniff_image_ext(data):
    """按文件头识别图片类型，避免仅凭扩展名 / Content-Type 信任上传内容。"""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


def _clean_title(raw_name, fallback="本地背景"):
    base = os.path.basename(str(raw_name or "").replace("\\", "/"))
    stem = os.path.splitext(base)[0].strip()
    stem = re.sub(r"[\x00-\x1f\x7f]+", "", stem)[:60]
    return stem or fallback


def _upload_item(name, info=None):
    info = info if isinstance(info, dict) else {}
    stem = name.rsplit(".", 1)[0]
    return {
        "id": stem,
        "name": name,
        "url": "/api/ide/wallpaper/local/" + name,
        "title": info.get("title") or stem,
        "copyright": "本地上传",
        "startdate": "",
        "local": True,
        "kind": "upload",
        "at": info.get("at") or 0,
    }


def _local_images(include_uploads=True):
    """列出本地背景：用户上传的背景图（按上传时间倒序）+ 已落盘缓存的 Bing 壁纸。"""
    out = []
    if include_uploads:
        meta = _load_upload_meta()
        ups = []
        try:
            for name in os.listdir(_UPLOAD_DIR):
                if not _valid_local_name(name):
                    continue
                if not os.path.isfile(os.path.join(_UPLOAD_DIR, name)):
                    continue
                ups.append(_upload_item(name, meta.get(name)))
        except OSError:
            pass
        ups.sort(key=lambda x: (-(x.get("at") or 0), x["title"]))
        out.extend(ups)
    try:
        for name in sorted(os.listdir(_CACHE_DIR), reverse=True):
            if not name.endswith(".jpg") or not _SAFE_NAME_RE.match(name[:-4]):
                continue
            p = os.path.join(_CACHE_DIR, name)
            if not os.path.isfile(p):
                continue
            out.append({
                "id": name[:-4],
                "name": name,
                "url": "/api/ide/wallpaper/local/" + name,
                "title": name[:-4],
                "copyright": "本地缓存壁纸",
                "startdate": "",
                "local": True,
                "kind": "bing",
            })
    except OSError:
        pass
    return out


@bp.route("/api/ide/wallpaper/bing", methods=["GET"])
def api_bing_wallpaper():
    """返回 Bing 最近 n 天壁纸；外网不可用时回退本地缓存。"""
    try:
        n = max(1, min(8, int(request.args.get("n", 8))))
    except (TypeError, ValueError):
        n = 8
    mkt = str(request.args.get("mkt", "zh-CN") or "zh-CN")[:20]
    now = time.time()
    if _img_cache["images"] is not None and now - _img_cache["at"] < _TTL:
        return jsonify({"ok": True, "images": _img_cache["images"][:n], "cached": True})

    try:
        r = requests.get(_BING_API, params={"format": "js", "idx": 0, "n": n, "mkt": mkt},
                         timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        items = (r.json() or {}).get("images") or []
        images = []
        for it in items:
            rel = str(it.get("url") or "")
            if not rel.startswith("/th?"):
                continue
            raw = _BING_ORIGIN + rel
            m = _BING_IMG_RE.match(raw)
            if not m:
                continue
            images.append({
                "id": _img_id(raw),
                "url": _proxy_url(raw),
                "origin": raw,
                "title": it.get("title") or "",
                "copyright": it.get("copyright") or "",
                "startdate": it.get("startdate") or "",
                "local": False,
            })
        if images:
            _img_cache.update({"at": now, "images": images})
            return jsonify({"ok": True, "images": images, "cached": False})
    except Exception as e:
        _log.warning("获取 Bing 壁纸失败，回退本地缓存: %s", e)

    local = _local_images(include_uploads=False)
    return jsonify({"ok": bool(local), "images": local[:n],
                    "offline": True, "error": "" if local else "暂时无法连接 Bing 壁纸图库"})


@bp.route("/api/ide/wallpaper/image", methods=["GET"])
def api_bing_image():
    """白名单代理 Bing 壁纸图片，命中本地缓存直接返回。"""
    raw = str(request.args.get("url") or "")
    m = _BING_IMG_RE.match(raw)
    if not m:
        return jsonify({"error": "只允许代理 Bing 壁纸图片"}), 400
    path = _cache_path(raw)
    if os.path.isfile(path):
        return send_file(path, mimetype="image/jpeg", max_age=86400)
    try:
        r = requests.get(raw, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        data = r.content
        if not data.startswith(b"\xff\xd8") or len(data) > 8 * 1024 * 1024:
            return jsonify({"error": "图片内容无效"}), 502
        tmp = path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        return send_file(path, mimetype="image/jpeg", max_age=86400)
    except Exception as e:
        _log.warning("代理 Bing 图片失败: %s", e)
        return jsonify({"error": "图片加载失败"}), 502


@bp.route("/api/ide/wallpaper/local", methods=["GET"])
def api_local_wallpaper():
    return jsonify({"ok": True, "images": _local_images()})


@bp.route("/api/ide/wallpaper/upload", methods=["POST"])
def api_upload_wallpaper():
    """上传本地背景图（支持单次多文件，字段名 files 或 file）。"""
    files = request.files.getlist("files")
    if not files:
        single = request.files.get("file")
        files = [single] if single else []
    files = [f for f in files if f and f.filename]
    if not files:
        return jsonify({"ok": False, "error": "没有收到图片文件"}), 400
    if len(files) > _MAX_UPLOAD_FILES:
        return jsonify({"ok": False, "error": "一次最多上传 %d 张图片" % _MAX_UPLOAD_FILES}), 400

    meta = _load_upload_meta()
    images, errors = [], []
    for f in files:
        label = _clean_title(f.filename, "图片")
        try:
            data = f.read(_MAX_UPLOAD_SIZE + 1)
        except Exception:
            errors.append(label + "：读取文件失败")
            continue
        if not data:
            errors.append(label + "：文件内容为空")
            continue
        if len(data) > _MAX_UPLOAD_SIZE:
            errors.append(label + "：超过 %dMB 上限" % (_MAX_UPLOAD_SIZE // (1024 * 1024)))
            continue
        ext = _sniff_image_ext(data)
        if not ext:
            errors.append(label + "：仅支持 JPG / PNG / WebP / GIF 图片")
            continue
        name = "up_" + hashlib.sha1(data).hexdigest()[:16] + ext
        path = os.path.join(_UPLOAD_DIR, name)
        try:
            if not os.path.isfile(path):
                tmp = path + ".tmp"
                with open(tmp, "wb") as out:
                    out.write(data)
                os.replace(tmp, path)
        except OSError as e:
            _log.warning("保存上传背景图失败: %s", e)
            errors.append(label + "：保存失败")
            continue
        info = {"title": label, "at": time.time()}
        meta[name] = info
        images.append(_upload_item(name, info))

    if meta:
        _save_upload_meta(meta)
    if images:
        return jsonify({"ok": True, "images": images, "errors": errors})
    return jsonify({"ok": False, "error": errors[0] if errors else "上传失败", "errors": errors}), 400


@bp.route("/api/ide/wallpaper/upload/<name>", methods=["DELETE"])
def api_delete_upload_wallpaper(name):
    """删除已上传的本地背景图（仅限上传目录，不影响 Bing 缓存）。"""
    if not _valid_local_name(name):
        return jsonify({"error": "无效的文件名"}), 400
    path = os.path.join(_UPLOAD_DIR, name)
    if not os.path.isfile(path):
        return jsonify({"error": "图片不存在"}), 404
    try:
        os.remove(path)
    except OSError as e:
        _log.warning("删除上传背景图失败: %s", e)
        return jsonify({"error": "删除失败"}), 500
    meta = _load_upload_meta()
    if name in meta:
        meta.pop(name, None)
        _save_upload_meta(meta)
    return jsonify({"ok": True})


@bp.route("/api/ide/wallpaper/local/<name>", methods=["GET"])
def api_local_wallpaper_image(name):
    if not _valid_local_name(name):
        return jsonify({"error": "无效的文件名"}), 400
    path = ""
    for base in (_UPLOAD_DIR, _CACHE_DIR):
        cand = os.path.join(base, name)
        if os.path.isfile(cand):
            path = cand
            break
    if not path:
        return jsonify({"error": "图片不存在"}), 404
    mime = _IMG_MIME[os.path.splitext(name)[1].lower()]
    return send_file(path, mimetype=mime, max_age=86400)
