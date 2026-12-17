"""接口请求字段静态分析（供「接口调试器」自动列出需要的参数）。

从路由函数的源码里提取 request.get_json()/request.args/request.form 读取的字段名，
按来源分类（json / query / form / path），随接口目录返回给前端生成输入控件。

纯静态、只读、带缓存：按 endpoint 缓存，源文件 mtime 变化时失效。分析失败不影响接口目录本身。
"""
import inspect
import os
import re
import time
from flask import current_app

from ...log import get_logger

_log = get_logger()

# request.<source>.get("field") / <var>.get("field")
_RE_QF = re.compile(r'\bdata\.get\(\s*["\']([^"\']+)["\']')
_RE_QUERY = re.compile(r'request\.args\.get\(\s*["\']([^"\']+)["\']')
_RE_FORM = re.compile(r'request\.form\.get\(\s*["\']([^"\']+)["\']')
_RE_VALUES = re.compile(r'request\.values\.get\(\s*["\']([^"\']+)["\']')
_RE_JSON = re.compile(r'request\.get_json\([^)]*\)\s*(?:\.\s*get\(\s*["\']([^"\']+)["\']|\[\s*["\']([^"\']+)["\'])')
# 常见写法：payload = request.get_json(); payload.get("x")  → 收集 payload 这类变量名
_RE_JSON_ASSIGN = re.compile(r'(\w+)\s*=\s*request\.get_json\s*\(')
_RE_VAR_GET = re.compile(r'\b(\w+)\.get\(\s*["\']([^"\']+)["\']')

# 明显不是业务字段的方法名（避免把 data.get("xxx") 里的工具调用算进去）
_SKIP = {"get", "setdefault", "pop", "copy", "items", "keys", "values", "update"}

# 缓存: endpoint -> (mtime, fields, ts)
_CACHE = {}
_TTL = 300          # 5 分钟兜底刷新
_MAX_FILES = 400    # 单次分析文件数上限，避免异常时扫太多


def _fields_from_source(src: str) -> dict:
    """从单个函数源码提取字段，返回 {'json': [...], 'query': [...], 'form': [...]}。"""
    query, form, json_fields = [], [], []

    def add(lst, name):
        if name and name not in _SKIP and name not in lst:
            lst.append(name)

    for m in _RE_QUERY.finditer(src):
        add(query, m.group(1))
    for m in _RE_FORM.finditer(src):
        add(form, m.group(1))
    for m in _RE_VALUES.finditer(src):
        add(query, m.group(1))
    for m in _RE_JSON.finditer(src):
        add(json_fields, m.group(1) or m.group(2))
    for m in _RE_QF.finditer(src):
        add(json_fields, m.group(1))

    # data = request.get_json() 之后 data.get("xxx")
    json_vars = set(_RE_JSON_ASSIGN.findall(src))
    json_vars.add("data")  # 常见约定
    for m in _RE_VAR_GET.finditer(src):
        var, name = m.group(1), m.group(2)
        if var in json_vars:
            add(json_fields, name)

    return {"json": json_fields, "query": query, "form": form}


def fields_for(endpoint: str) -> dict:
    """按 endpoint 返回字段信息，带缓存。任何异常返回空结构。"""
    if not endpoint:
        return {"json": [], "query": [], "form": []}
    try:
        func = current_app.view_functions.get(endpoint)
        if func is None:
            return {"json": [], "query": [], "form": []}
        target = inspect.unwrap(func)
        try:
            src = inspect.getsource(target)
            path = inspect.getsourcefile(target) or ""
        except (OSError, TypeError):
            return {"json": [], "query": [], "form": []}
        mtime = os.path.getmtime(path) if path and os.path.exists(path) else 0
        now = time.time()
        cached = _CACHE.get(endpoint)
        if cached and cached[0] == mtime and now - cached[2] < _TTL:
            return cached[1]
        fields = _fields_from_source(src)
        if len(_CACHE) > _MAX_FILES:
            _CACHE.clear()
        _CACHE[endpoint] = (mtime, fields, now)
        return fields
    except Exception as e:
        _log.debug("分析接口字段失败 endpoint=%s: %s", endpoint, e)
        return {"json": [], "query": [], "form": []}


def clear_cache():
    _CACHE.clear()


# --------------------------------------------------------------------------- 接口说明
# 缓存: endpoint -> (mtime, desc, ts)
_DESC_CACHE = {}
_METHOD_CN = {"GET": "获取", "POST": "提交", "PUT": "更新", "PATCH": "修改",
              "DELETE": "删除", "HEAD": "探测", "OPTIONS": "预检"}

# 路径段 → 中文资源名（用于无 docstring 时生成可读说明）
_SEG_CN = {
    "progress": "进度", "settings": "设置", "config": "配置", "tasks": "任务列表",
    "task": "任务", "status": "状态", "start": "启动", "stop": "停止", "restart": "重启",
    "pause": "暂停", "resume": "恢复", "cancel": "取消", "clean": "清理", "clear": "清空",
    "delete": "删除", "remove": "移除", "restore": "恢复", "undo": "撤销", "reset": "重置",
    "list": "列表", "detail": "详情", "history": "历史记录", "log": "日志", "logs": "日志",
    "stream": "实时流", "download": "下载", "upload": "上传", "export": "导出", "import": "导入",
    "test": "测试连接", "install": "安装", "uninstall": "卸载", "save": "保存", "create": "新建",
    "update": "更新", "rename": "重命名", "preview": "预览", "run": "执行", "open": "打开",
    "close": "关闭", "raw": "原始内容", "file": "文件", "files": "文件列表", "path": "路径",
    "models": "模型列表", "usage": "用量", "notify": "通知", "check": "检查", "checkin": "签到",
    "sessions": "会话列表", "session": "会话", "favorites": "收藏", "collection": "合集",
    "playlist": "播放列表", "channels": "频道", "proxy": "代理", "extract": "提取",
    "read": "读取", "write": "写入", "cred": "凭据", "credentials": "凭据", "qr": "二维码",
    "share": "分享", "group": "分组", "action": "操作", "segs": "分片列表", "seg": "分片",
    "kill": "终止", "init": "初始化", "fetch": "抓取", "search": "搜索", "web_search": "联网搜索",
    "remote": "远程", "file_hints": "文件说明", "credits": "积分", "accounts": "账号列表",
    "overview": "概览", "summary": "汇总", "info": "信息", "events": "事件", "health": "健康检查",
    "login": "登录", "logout": "登出", "refresh": "刷新", "poll": "轮询", "approve": "审批",
    "stop": "停止", "chat": "对话", "commit-message": "提交信息", "images": "图片", "videos": "视频",
}
# URL 路径参数占位符：显示成「（按 XX）」而非原样 <tid>
_PLACEHOLDER_CN = {
    "tid": "任务", "id": "ID", "pid": "插件", "sid": "会话", "cid": "会话",
    "conv_id": "会话", "run_id": "运行", "jid": "任务", "token": "令牌",
    "name": "名称", "uid": "用户", "path": "路径", "filename": "文件名", "fspath": "路径",
}


def _clean_doc(doc: str) -> str:
    """取 docstring 首个有意义的行，去掉 Swagger 风格参数块。"""
    if not doc:
        return ""
    for line in doc.splitlines():
        s = line.strip()
        if not s:
            continue
        # 跳过 :param/:return/--- 之类的说明块起始
        if s.startswith(":") or s.startswith("-") or s.lower().startswith("args"):
            continue
        return s[:120]
    return ""


def desc_for(endpoint: str, path: str = "", method: str = "") -> str:
    """返回接口说明：优先函数 docstring 首行，失败则返回基于路径的兜底描述。"""
    doc = ""
    try:
        func = current_app.view_functions.get(endpoint) if endpoint else None
        if func is not None:
            target = inspect.unwrap(func)
            try:
                d = inspect.getdoc(target) or ""
                p = inspect.getsourcefile(target) or ""
            except (OSError, TypeError):
                d, p = "", ""
            mtime = os.path.getmtime(p) if p and os.path.exists(p) else 0
            now = time.time()
            cached = _DESC_CACHE.get(endpoint)
            if cached and cached[0] == mtime and now - cached[2] < _TTL:
                doc = cached[1]
            else:
                doc = _clean_doc(d)
                if len(_DESC_CACHE) > _MAX_FILES:
                    _DESC_CACHE.clear()
                _DESC_CACHE[endpoint] = (mtime, doc, now)
    except Exception as e:
        _log.debug("提取接口说明失败 endpoint=%s: %s", endpoint, e)
    if doc:
        return doc

    # 再试：函数所属模块顶部「端点一览」清单（如 downloads.py 的完整接口表）
    try:
        func0 = current_app.view_functions.get(endpoint) if endpoint else None
        if func0 is not None:
            target0 = inspect.unwrap(func0)
            mmap = _MODULE_DESC_CACHE.get(endpoint)
            if mmap is None:
                mmap = _module_desc_map(target0)
                if len(_MODULE_DESC_CACHE) > _MAX_FILES:
                    _MODULE_DESC_CACHE.clear()
                _MODULE_DESC_CACHE[endpoint] = mmap
            hit = mmap.get((_normalize_path(path), (method or "").upper()))
            if hit:
                return hit
    except Exception as e:
        _log.debug("模块说明解析失败 endpoint=%s: %s", endpoint, e)

    return _fallback_desc(path, method)


# 缓存: endpoint -> module docstring 解析出的 {(path, method): desc}
_MODULE_DESC_CACHE = {}
_METHODS = r'GET|POST|PUT|DELETE|PATCH|HEAD|OPTIONS'
# 兼容多种清单写法：
#   - "GET  /path  说明"（多空格）      - "- POST  /path  说明"（列表前缀）
#   - "POST /path {a,b}"（单空格+参数）  - "GET/POST/DELETE /path 说明"（合并方法）
_RE_ENDPOINT_LINE = re.compile(
    r'^[ \t]*(?:[-*][ \t]+)?'
    r'((?:' + _METHODS + r')(?:[ \t]*[/,][ \t]*(?:' + _METHODS + r'))*)'
    r'[ \t]+(/\S*)'
    r'[ \t]+(\S[^\n]*)$', re.MULTILINE)


def _module_desc_map(target) -> dict:
    """从函数所属模块顶部 docstring 的「端点一览」里解析 路径→说明。"""
    try:
        mod = inspect.getmodule(target)
        doc = inspect.getdoc(mod) or ""
    except Exception:
        return {}
    out = {}
    for m in _RE_ENDPOINT_LINE.finditer(doc):
        # 合并方法 GET/POST/DELETE 展开成多个
        methods = [x for x in re.split(r'[/\s,]+', m.group(1).upper()) if x]
        path = m.group(2).strip()
        desc = m.group(3).strip()
        # 形如 "POST /api/pip/install {path, packages}"：本行只有参数表，说明在下一行缩进里
        if desc.startswith('{'):
            tail = doc[m.end():].lstrip('\r\n')
            nxt = tail.split('\n', 1)[0] if tail else ''
            if nxt[:1] in (' ', '\t') and nxt.strip():
                desc = nxt.strip()
        # 去掉查询串与占位符名差异：<id> 与 <tid> 用正则归一化
        path_norm = re.sub(r'<(?:(?:[^:<>]+):)?([^<>]+)>', '<*>', path.split('?')[0]).rstrip('/')
        for method in methods:
            out[(path_norm, method)] = desc
    return out


def _normalize_path(path: str) -> str:
    return re.sub(r'<(?:(?:[^:<>]+):)?([^<>]+)>', '<*>', (path or '').split('?')[0]).rstrip('/')


def _fallback_desc(path: str, method: str) -> str:
    """无 docstring 时，用路径生成可读的中文说明。"""
    segs = [s for s in (path or "").split("/") if s]
    if not segs:
        return "接口"

    # 解析路径参数：<tid> / <path:fspath> → 记录为「按 XX」
    qualifier = ""
    words = []
    for s in segs:
        m = re.match(r"<(?:(?:[^:<>]+):)?([^<>]+)>", s)
        if m:
            key = _PLACEHOLDER_CN.get(m.group(1), m.group(1))
            if not qualifier:
                qualifier = "（按" + key + "）"
            continue
        words.append(s)

    # 从后往前找第一个能翻译的段作为资源，其余作为上下文
    resource = ""
    ctx = ""
    for s in reversed(words):
        cn = _SEG_CN.get(s.lower())
        if cn and not resource:
            resource = cn
        elif not ctx:
            ctx = s.replace("_", " ").replace("-", " ")
            break

    verb = _METHOD_CN.get((method or "").upper(), "请求")
    if resource:
        desc = verb + resource
    elif words:
        desc = verb + (words[-1].replace("_", " ").replace("-", " "))
    else:
        desc = verb + "资源"
    if ctx:
        desc += " · " + ctx
    if qualifier:
        desc += qualifier
    return desc
