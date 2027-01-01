"""前端静态资源打包（把模板内联的 JS / CSS include 合并成可缓存的静态 bundle）。

背景
----
页面模板原本用 `{% include %}` 把几十个业务 JS / CSS 片段内联进 HTML：
一次打开 IDE 页要下载约 4.9MB HTML，且 HTML 为 no-store，每次刷新都要重下。
本模块把这些 include 按原有顺序合并成 /static/dist/*.js、*.css，URL 带内容 hash，
浏览器可长缓存；二次访问只需下载几十 KB 的 HTML。

设计
----
* 仍以模板中的 `{% include %}` 为唯一真源：改了任何 templates/*/js|css 下的文件，
  Jinja 的 uptodate 回调会检测到并返回新源码（新 ?v=），刷新即可生效，
  保留项目原有的「改前端无需构建、刷新即生效」体验。
* 只合并「整块只有 include」的 <style>/<script> 及连续的同类型块，
  以及混合块中连续的 include 段；包含动态 Jinja 变量的代码块原样保留，
  避免改变 CSS 级联顺序与 JS 执行顺序。
* 产物写入 STATIC_FOLDER/dist/，并生成 .gz / .br 预压缩文件供响应直接使用。
"""
import gzip
import hashlib
import os
import re

from jinja2 import FileSystemLoader

from . import config

DIST_DIR = os.path.join(config.STATIC_FOLDER, "dist")
URL_PREFIX = "/static/dist/"

_INCLUDE_RE = re.compile(r'\{%\s*include\s+["\']([^"\']+)["\']\s*%\}')
_BLOCK_RE = re.compile(r'<(style|script)\b([^>]*)>(.*?)</\1\s*>', re.S | re.I)
_JINJA_COMMENT_RE = re.compile(r'\{#.*?#\}', re.S)
_HTML_COMMENT_RE = re.compile(r'<!--.*?-->', re.S)

# 已生成的 bundle 路径 -> (内容 hash, 源文件列表)
_BUILT = {}
_MANIFEST_FILE = os.path.join(DIST_DIR, ".manifest.json")


def _load_manifest():
    try:
        import json
        with open(_MANIFEST_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_manifest(data):
    try:
        import json
        os.makedirs(DIST_DIR, exist_ok=True)
        tmp = _MANIFEST_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, _MANIFEST_FILE)
    except Exception:
        pass


def _strip_comments(text):
    return _HTML_COMMENT_RE.sub("", _JINJA_COMMENT_RE.sub("", text))


def _read_utf8(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _resolve(template_name, include_name):
    """把 include 名解析成 templates 下的绝对路径。"""
    return os.path.normpath(os.path.join(config.TEMPLATE_FOLDER, include_name))


def _relative_bundle_name(template_name, kind, index):
    """由模板名生成稳定的 bundle 文件名，如 ide_ide_css_1、index_index_js_1。"""
    slug = re.sub(r"[^0-9A-Za-z_-]+", "_", template_name).strip("_").lower()
    return f"{slug}_{kind}_{index}"


# 源文件读缓存：path -> ((mtime_ns, size), bytes)。
# 慢挂载盘（FUSE / NTFS）上读文件很贵，模板重新编译时只重读真正改动过的文件。
_FILE_CACHE = {}


def _read_file_bytes(path):
    st = os.stat(path)
    key = (st.st_mtime_ns, st.st_size)
    hit = _FILE_CACHE.get(path)
    if hit and hit[0] == key:
        return hit[1]
    with open(path, "rb") as f:
        data = f.read()
    _FILE_CACHE[path] = (key, data)
    return data


def _deps_signature(paths):
    """依赖文件的 (path, mtime_ns, size) 签名；文件不存在抛 FileNotFoundError。"""
    sig = []
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            raise FileNotFoundError(p)
        sig.append((p, st.st_mtime_ns, st.st_size))
    return tuple(sig)


def _write_raw_bundle(name, ext, paths):
    """拼接指定磁盘文件写出 bundle + 预压缩文件，返回带内容 hash 的 URL。"""
    filename = f"{name}.{ext}"
    disk_path = os.path.join(DIST_DIR, filename)
    dep_sig = _deps_signature(paths)
    built = _BUILT.get(disk_path)
    if built and built[0] == dep_sig and os.path.isfile(disk_path):
        # 依赖文件都没变：直接复用上次结果，不再重读源文件 / 重算 hash / 重压缩
        return built[1]

    joined = b"\n".join(_read_file_bytes(p) for p in paths)
    digest = hashlib.sha1(joined).hexdigest()[:10]
    url = f"{URL_PREFIX}{filename}?v={digest}"
    signature = (dep_sig, url)
    if _BUILT.get(disk_path) == signature:
        return url

    manifest = _load_manifest()
    unchanged = (manifest.get(filename) == digest
                 and os.path.isfile(disk_path)
                 and os.path.isfile(disk_path + ".gz"))
    if unchanged:
        _BUILT[disk_path] = signature
        return url

    os.makedirs(DIST_DIR, exist_ok=True)
    # 先写临时文件再替换，避免请求读到半截文件
    tmp = disk_path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(joined)
    os.replace(tmp, disk_path)
    with open(disk_path + ".gz", "wb") as f:
        f.write(gzip.compress(joined, compresslevel=6))
    try:
        import brotli
        with open(disk_path + ".br", "wb") as f:
            f.write(brotli.compress(joined, quality=5))
    except ImportError:
        if os.path.exists(disk_path + ".br"):
            os.remove(disk_path + ".br")
    manifest[filename] = digest
    _save_manifest(manifest)
    _BUILT[disk_path] = signature
    return url


def _write_bundle(name, kind, includes, template_name):
    """拼接源文件写出 bundle + 预压缩文件，返回 (URL, 源文件绝对路径列表)。"""
    paths = [_resolve(template_name, inc) for inc in includes]
    url = _write_raw_bundle(name, "css" if kind == "style" else "js", paths)
    return url, paths


def vendor_bundle_url(name, *relative_paths):
    """把多个 /static/vendor/... 脚本合并成一个 bundle（Jinja 全局函数）。"""
    paths = [os.path.join(config.STATIC_FOLDER, p.lstrip("/").removeprefix("static/"))
             for p in relative_paths]
    return _write_raw_bundle(name, "js", paths)


def _pure_include_blocks(source):
    """找出内容仅为 include 的 <style>/<script> 块。"""
    out = []
    for m in _BLOCK_RE.finditer(source):
        tag, attrs, body = m.group(1).lower(), m.group(2), m.group(3)
        if "src=" in attrs.lower():
            continue
        rest = _strip_comments(_INCLUDE_RE.sub("", body))
        if rest.strip():
            continue
        includes = _INCLUDE_RE.findall(body)
        if includes:
            out.append((m.start(), m.end(), tag, includes))
    return out


def _segmentize(source, blocks):
    """把类型相同且中间只有空白/注释的相邻块合并为一段。"""
    segments = []
    for start, end, tag, includes in blocks:
        if (segments and segments[-1]["tag"] == tag
                and not _strip_comments(source[segments[-1]["end"]:start]).strip()):
            segments[-1]["end"] = end
            segments[-1]["includes"].extend(includes)
        else:
            segments.append({"start": start, "end": end, "tag": tag,
                             "includes": list(includes)})
    return segments


def _replace_mixed_script_runs(source, template_name, span_start=0, span_end=None):
    """处理含动态代码的 <script> 块：把其中连续的 include 段拆成独立外链脚本。

    例如后台页先设置 window.ADM_USER = {{ ... }}，随后是 35 个 include；
    动态部分保留在原 <script> 中，include 段改为 <script src="..."></script>。
    全局 var/let/const/function 在多个 <script> 标签间共享，拆分不改变作用域。
    """
    if span_end is None:
        span_end = len(source)
    replacements = []  # (start, end, replacement)
    idx = 0
    for m in _BLOCK_RE.finditer(source, span_start, span_end):
        tag, attrs, body = m.group(1).lower(), m.group(2), m.group(3)
        if tag != "script" or "src=" in attrs.lower():
            continue
        if not _INCLUDE_RE.search(body):
            continue
        # 在块内找连续 include 段（允许中间只有空白/注释）
        runs = []
        run = None
        for im in _INCLUDE_RE.finditer(body):
            gap = _strip_comments(body[run["end"]:im.start()]) if run else ""
            if run and not gap.strip():
                run["end"] = im.end()
                run["includes"].append(im.group(1))
            else:
                run = {"start": im.start(), "end": im.end(), "includes": [im.group(1)]}
                runs.append(run)
        for r in runs:
            if len(r["includes"]) < 2:
                continue  # 单个 include 留在原处，避免无谓拆分
            name = _relative_bundle_name(template_name, "script", idx)
            idx += 1
            url, _ = _write_bundle(name, "script", r["includes"], template_name)
            s = m.start(3) + r["start"]
            e = m.start(3) + r["end"]
            replacements.append((s, e, f'</script>\n<script src="{url}"></script>\n<script>'))
    for s, e, text in reversed(replacements):
        source = source[:s] + text + source[e:]
    return source


def transform_template(source, template_name):
    """把模板中的内联 include 段替换为 bundle 外链，返回 (新源码, 依赖文件列表)。

    无 include 或无法解析的模板原样返回，不产生任何副作用。
    """
    blocks = _pure_include_blocks(source)
    if not blocks:
        return _replace_mixed_script_runs(source, template_name), []

    segments = _segmentize(source, blocks)
    pieces = []
    cursor = 0
    deps = []
    idx = 0
    for seg in segments:
        name = _relative_bundle_name(template_name, seg["tag"], idx)
        idx += 1
        url, paths = _write_bundle(name, seg["tag"], seg["includes"], template_name)
        deps.extend(paths)
        pieces.append(source[cursor:seg["start"]])
        if seg["tag"] == "style":
            pieces.append(f'<link rel="stylesheet" href="{url}">')
        else:
            pieces.append(f'<script src="{url}"></script>')
        cursor = seg["end"]
    pieces.append(source[cursor:])
    result = "".join(pieces)
    return _replace_mixed_script_runs(result, template_name), deps


_SIG_CACHE = {}
_SIG_TTL = 1.0    # 秒；热更新最多延迟 1s，避免短时间重复 stat 上百个依赖文件


def _source_signature(paths):
    """依赖文件的 (path, mtime_ns, size) 签名，用于让 Jinja 在源码变化时重新编译。

    每个文件只 stat 一次（原来 mtime / size 各 stat 一次，在 FUSE 慢盘上翻倍开销），
    结果按 _SIG_TTL 缓存，避免页面刷新/并发请求反复 stat 上百个文件。
    """
    import time
    key = tuple(paths)
    now = time.monotonic()
    cached = _SIG_CACHE.get(key)
    if cached and now - cached[0] < _SIG_TTL:
        return cached[1]
    sig = []
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            return None
        sig.append((p, st.st_mtime_ns, st.st_size))
    sig = tuple(sig)
    _SIG_CACHE[key] = (now, sig)
    return sig


class BundledFileSystemLoader(FileSystemLoader):
    """在 get_source 阶段做 bundle 替换，并接管 uptodate 检查的 Jinja 加载器。"""

    def get_source(self, environment, template):
        source, filename, uptodate = super().get_source(environment, template)
        if not template.endswith(".html"):
            return source, filename, uptodate
        try:
            transformed, deps = transform_template(source, template)
        except Exception:
            return source, filename, uptodate
        if not deps:
            return transformed, filename, uptodate

        base_uptodate = uptodate
        initial = _source_signature(deps)

        def _uptodate():
            if base_uptodate is not None and not base_uptodate():
                return False
            return _source_signature(deps) == initial

        return transformed, filename, _uptodate


def warmup_templates(app):
    """启动时预编译主要页面模板，避免首次访问时 ~0.9s 的 Jinja 冷编译。"""
    pages = (
        "index/index.html", "mobile/mobile.html", "ide/ide.html",
        "adm/admin.html", "mtools/mtools.html", "share.html", "collab.html",
        "login.html", "register.html", "error.html",
    )
    for name in pages:
        try:
            app.jinja_env.get_template(name)
        except Exception as e:
            app.logger.debug("模板预热跳过 %s: %s", name, e)
