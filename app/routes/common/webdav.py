"""WebDAV：把文件管理器暴露成最小可用的 WebDAV 服务。

挂载点：/dav/<path>    （根 /dav/ 映射到 DEFAULT_START_PATH）
鉴权：HTTP Basic，用户名密码 = 系统账号（users.verify_user）；每次请求校验，无会话。
支持方法：
  OPTIONS  能力声明
  PROPFIND 列目录 / 取文件属性（Depth: 0/1；无限深度按 1 处理，避免大目录拖垮慢盘）
  GET/HEAD 下载（支持 Range 断点续传）
  PUT      上传 / 覆盖（自动建父目录）
  MKCOL    建目录
  DELETE   删除（文件直接删，目录仅允许空目录）
  MOVE/COPY 移动 / 复制（Overwrite: T/F）
不支持 LOCK/UNLOCK（返回 405），因为本系统没有租约概念；大多数挂载客户端可不依赖锁。

安全：所有路径 realpath 后必须落在 DAV 根目录内；拒绝伪文件系统路径；
      密码校验失败 / 账号被封禁都返回 401 + WWW-Authenticate。
"""
import base64
import binascii
import datetime
import email.utils
import mimetypes
import os
import shutil
import urllib.parse
import xml.sax.saxutils as saxutils

from flask import Blueprint, Response, request

from ...config import DEFAULT_START_PATH
from ...log import get_logger
from ...services.common import users
from ...services.common.filecore import _in_pseudo_fs, _invalidate_dir_size, _invalidate_list_cache

_log = get_logger()
bp = Blueprint("webdav", __name__)

DAV_ROOT = os.path.realpath(DEFAULT_START_PATH)

_DAV_NS = "DAV:"
_PROPFIND_BODY = """<?xml version="1.0" encoding="utf-8"?>
<d:propfind xmlns:d="DAV:"><d:allprop/></d:propfind>"""


def _fail(code, msg=""):
    resp = Response(msg or "", status=code, mimetype="text/plain")
    if code == 401:
        resp.headers["WWW-Authenticate"] = 'Basic realm="File_Flask WebDAV", charset="UTF-8"'
    return resp


def _auth():
    header = request.headers.get("Authorization", "")
    if not header.startswith("Basic "):
        return None
    try:
        raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
        username, password = raw.split(":", 1)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    return users.verify_user(username, password)


def _decoded_path() -> str:
    """从 PATH_INFO 取 WebDAV 相对路径（Flask 已解码 %20 等）。"""
    p = request.path or ""
    prefix = "/dav"
    if p.startswith(prefix):
        p = p[len(prefix):]
    p = urllib.parse.unquote(p).lstrip("/")
    # 逐段清洗：拒绝 .. 与空字节，防止绕过 realpath 检查
    parts = [seg for seg in p.replace("\\", "/").split("/") if seg not in ("", ".")]
    if any(seg == ".." for seg in parts):
        return ""
    return "/".join(parts)


def _resolve(rel: str):
    """返回 (abs_path, ok)；必须落在 DAV_ROOT 内且不是伪文件系统。"""
    if not DAV_ROOT or not rel and request.path.rstrip("/") == "/dav":
        target = DAV_ROOT
    else:
        target = os.path.realpath(os.path.join(DAV_ROOT, rel.replace("/", os.sep)))
    try:
        if os.path.commonpath([DAV_ROOT, target]) != DAV_ROOT:
            return target, False
    except ValueError:
        return target, False
    if _in_pseudo_fs(target):
        return target, False
    return target, True


def _href(path: str) -> str:
    rel = os.path.relpath(path, DAV_ROOT).replace(os.sep, "/")
    if rel == ".":
        rel = ""
    quoted = urllib.parse.quote(rel, safe="/")
    return "/dav/" + quoted


def _http_date(ts: float) -> str:
    return email.utils.formatdate(ts, usegmt=True)


def _prop_response(items: list, status: int = 200) -> Response:
    """items: [(path, is_dir)] → 207 Multi-Status XML。"""
    parts = ['<?xml version="1.0" encoding="utf-8"?>',
             '<d:multistatus xmlns:d="DAV:">']
    for path, is_dir in items:
        try:
            st = os.stat(path)
        except OSError:
            continue
        size = 0 if is_dir else st.st_size
        mime = "httpd/unix-directory" if is_dir else (mimetypes.guess_type(path)[0] or "application/octet-stream")
        parts.append(
            '<d:response><d:href>%s</d:href><d:propstat><d:prop>' % saxutils.escape(_href(path)) +
            '<d:displayname>%s</d:displayname>' % saxutils.escape(os.path.basename(path) or "/") +
            '<d:resourcetype>%s</d:resourcetype>' % ('<d:collection/>' if is_dir else '') +
            '<d:getcontentlength>%d</d:getcontentlength>' % size +
            '<d:getcontenttype>%s</d:getcontenttype>' % saxutils.escape(mime) +
            '<d:getlastmodified>%s</d:getlastmodified>' % _http_date(st.st_mtime) +
            '<d:creationdate>%s</d:creationdate>' % _http_date(st.st_ctime) +
            '</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>'
        )
    parts.append('</d:multistatus>')
    return Response("".join(parts), status=207, mimetype="application/xml; charset=utf-8")


@bp.route("/dav", defaults={"_rest": ""}, methods=["OPTIONS", "PROPFIND", "GET", "HEAD",
                                                   "PUT", "MKCOL", "DELETE", "MOVE", "COPY"])
@bp.route("/dav/", defaults={"_rest": ""}, methods=["OPTIONS", "PROPFIND", "GET", "HEAD",
                                                    "PUT", "MKCOL", "DELETE", "MOVE", "COPY"])
@bp.route("/dav/<path:_rest>", methods=["OPTIONS", "PROPFIND", "GET", "HEAD",
                                        "PUT", "MKCOL", "DELETE", "MOVE", "COPY"])
def dav_dispatch(_rest):
    user = _auth()
    if not user:
        return _fail(401, "需要 HTTP Basic 认证")
    if user.get("role") not in ("admin", "member"):
        return _fail(403, "该账号无权访问 WebDAV")

    rel = _decoded_path()
    target, ok = _resolve(rel)
    if not ok:
        return _fail(403, "路径被拒绝")
    method = request.method

    if method == "OPTIONS":
        resp = Response("", status=200)
        resp.headers["DAV"] = "1,2"
        resp.headers["Allow"] = "OPTIONS, PROPFIND, GET, HEAD, PUT, MKCOL, DELETE, MOVE, COPY"
        resp.headers["MS-Author-Via"] = "DAV"
        return resp

    if method == "PROPFIND":
        if not os.path.exists(target):
            return _fail(404, "路径不存在")
        depth = request.headers.get("Depth", "1").strip()
        items = [(target, os.path.isdir(target))]
        if depth != "0" and os.path.isdir(target):
            try:
                for name in sorted(os.listdir(target)):
                    p = os.path.join(target, name)
                    items.append((p, os.path.isdir(p)))
                    if len(items) >= 1000:
                        break
            except OSError:
                pass
        return _prop_response(items)

    if method in ("GET", "HEAD"):
        if not os.path.isfile(target):
            return _fail(404 if not os.path.exists(target) else 405, "文件不存在或是目录")
        try:
            size = os.path.getsize(target)
            range_header = request.headers.get("Range", "")
            start, end = 0, size - 1
            status = 200
            if range_header.startswith("bytes=") and "-" in range_header:
                a, _, b = range_header[6:].partition("-")
                try:
                    if a.strip():
                        start = int(a)
                        end = int(b) if b.strip() else size - 1
                    else:
                        start = max(0, size - int(b or 0))
                    if 0 <= start <= end < size:
                        status = 206
                    else:
                        start, end = 0, size - 1
                except ValueError:
                    start, end = 0, size - 1
            length = end - start + 1
            mime = mimetypes.guess_type(target)[0] or "application/octet-stream"

            def generate():
                with open(target, "rb") as f:
                    f.seek(start)
                    left = length
                    while left > 0:
                        chunk = f.read(min(64 * 1024, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                        yield chunk

            resp = Response(generate() if method == "GET" else b"", status=status, mimetype=mime)
            resp.headers["Content-Length"] = str(length)
            resp.headers["Accept-Ranges"] = "bytes"
            if status == 206:
                resp.headers["Content-Range"] = "bytes %d-%d/%d" % (start, end, size)
            resp.headers["Last-Modified"] = _http_date(os.path.getmtime(target))
            resp.headers["ETag"] = '"%x-%x"' % (int(os.path.getmtime(target)), size)
            return resp
        except OSError as e:
            return _fail(500, str(e))

    if method == "PUT":
        if os.path.isdir(target):
            return _fail(405, "不能写入目录")
        try:
            parent = os.path.dirname(target)
            if parent and not os.path.isdir(parent):
                os.makedirs(parent, exist_ok=True)
            tmp = target + ".%s.davtmp" % os.getpid()
            with open(tmp, "wb") as f:
                while True:
                    chunk = request.stream.read(64 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
            existed = os.path.exists(target)
            os.replace(tmp, target)
            _invalidate_list_cache(parent)
            _invalidate_dir_size(parent)
            return Response("", status=204 if existed else 201)
        except OSError as e:
            return _fail(500, str(e))

    if method == "MKCOL":
        if os.path.exists(target):
            return _fail(405, "目标已存在")
        try:
            os.makedirs(target, exist_ok=False)
            _invalidate_list_cache(os.path.dirname(target))
            return Response("", status=201)
        except OSError as e:
            return _fail(405, str(e))

    if method == "DELETE":
        if not os.path.exists(target):
            return _fail(404, "路径不存在")
        try:
            if os.path.isdir(target):
                if os.listdir(target):
                    return _fail(409, "目录非空，不能删除")
                os.rmdir(target)
            else:
                os.unlink(target)
            _invalidate_list_cache(os.path.dirname(target))
            _invalidate_dir_size(os.path.dirname(target))
            return Response("", status=204)
        except OSError as e:
            return _fail(500, str(e))

    if method in ("MOVE", "COPY"):
        dest_header = request.headers.get("Destination", "")
        if not dest_header:
            return _fail(400, "缺少 Destination 头")
        dest_url = urllib.parse.urlparse(dest_header)
        dest_rel = urllib.parse.unquote(dest_url.path).lstrip("/")
        if dest_rel.startswith("dav/"):
            dest_rel = dest_rel[4:].lstrip("/")
        dest, dest_ok = _resolve(dest_rel)
        if not dest_ok:
            return _fail(403, "目标路径被拒绝")
        if os.path.commonpath([target, dest]) == target and target != dest:
            return _fail(403, "不能把目录移动到它自己的子目录")
        overwrite = request.headers.get("Overwrite", "T").strip().upper() != "F"
        if os.path.exists(dest):
            if not overwrite:
                return _fail(412, "目标已存在")
            try:
                if os.path.isdir(dest):
                    shutil.rmtree(dest)
                else:
                    os.unlink(dest)
            except OSError as e:
                return _fail(500, str(e))
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if method == "MOVE":
                shutil.move(target, dest)
            elif os.path.isdir(target):
                shutil.copytree(target, dest)
            else:
                shutil.copy2(target, dest)
            for p in (os.path.dirname(target), os.path.dirname(dest)):
                _invalidate_list_cache(p)
                _invalidate_dir_size(p)
            return Response("", status=201 if overwrite else 204)
        except OSError as e:
            return _fail(500, str(e))

    return _fail(405, "不支持的方法")
