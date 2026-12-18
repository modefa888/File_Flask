"""联网搜索服务：默认走 Bing 网页搜索（HTML 解析，无需 API Key），
DuckDuckGo（duckduckgo_search 库）作为兜底。

之所以自己解析 Bing：
    duckduckgo_search 8.x 在该环境里只用 bing 后端，且其底层 primp（Rust）客户端
    会因 TLS 曲线协商失败报 `peer misbehaved: SelectedUnofferedKxGroup`，导致一直返回 None。
    标准库 urllib 的 TLS 栈可以正常访问 Bing，因此这里直接抓取 Bing 结果页。

返回标准格式：
    [{"title": "...", "href": "https://...", "body": "..."}, ...]

若全部搜索源都失败，返回带 error 的单项列表，调用方应优雅降级。
"""
import base64
import html as _html
import re
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request
import warnings

from ...log import get_logger

_log = get_logger()

try:                                   # 新包名优先，旧包名兼容
    from ddgs import DDGS
    _HAS_DDG = True
except Exception:  # noqa: BLE001
    try:
        from duckduckgo_search import DDGS
        _HAS_DDG = True
    except Exception as e:  # noqa: BLE001
        _HAS_DDG = False
        _log.warning("未安装 duckduckgo-search/ddgs，DuckDuckGo 兜底不可用：%s", e)

# 联网搜索的后台配置（存 store_meta，管理端「联网搜索」模块读写）
_WEB_SEARCH_CFG_KEY = "websearch.config"
_WEB_SEARCH_DEFAULT = {
    "enabled": True,       # 是否允许联网搜索（关闭后接口直接拒绝）
    "engine": "auto",      # 默认引擎：auto / bing / 360 / ddg
    "max_results": 10,     # 每次搜索返回条数（1~10）
    "deadline": 12.0,      # 单次搜索总时间预算（秒，5~30）
}
_VALID_ENGINES = ("auto", "bing", "360", "ddg")


def get_web_search_config():
    """读取联网搜索配置（带默认值与容错），供后台设置页与搜索接口共用。"""
    cfg = dict(_WEB_SEARCH_DEFAULT)
    try:
        from ...services.common.store_db import get_meta
        raw = get_meta(_WEB_SEARCH_CFG_KEY, "") or ""
        import json as _json
        data = _json.loads(raw) if raw else {}
        if isinstance(data, dict):
            if "enabled" in data:
                cfg["enabled"] = bool(data["enabled"])
            if str(data.get("engine") or "").strip().lower() in _VALID_ENGINES:
                cfg["engine"] = str(data["engine"]).strip().lower()
            try:
                cfg["max_results"] = max(1, min(int(data["max_results"]), 10))
            except (KeyError, TypeError, ValueError):
                pass
            try:
                cfg["deadline"] = max(5.0, min(float(data["deadline"]), 30.0))
            except (KeyError, TypeError, ValueError):
                pass
    except Exception as e:  # noqa: BLE001
        _log.debug("读取联网搜索配置失败，使用默认值：%s", e)
    return cfg


def save_web_search_config(data):
    """校验并保存联网搜索配置。返回规整后的配置 dict。"""
    cfg = get_web_search_config()
    if not isinstance(data, dict):
        return cfg
    if "enabled" in data:
        cfg["enabled"] = bool(data["enabled"])
    if str(data.get("engine") or "").strip().lower() in _VALID_ENGINES:
        cfg["engine"] = str(data["engine"]).strip().lower()
    try:
        cfg["max_results"] = max(1, min(int(data["max_results"]), 10))
    except (KeyError, TypeError, ValueError):
        pass
    try:
        cfg["deadline"] = max(5.0, min(float(data["deadline"]), 30.0))
    except (KeyError, TypeError, ValueError):
        pass
    from ...services.common.store_db import set_meta
    import json as _json
    set_meta(_WEB_SEARCH_CFG_KEY, _json.dumps(cfg, ensure_ascii=False))
    return cfg


_BING_URL = "https://www.bing.com/search"
_SO360_URL = "https://www.so.com/s"
_BING_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Cache-Control": "no-cache",
}


def _decode_bing_href(href):
    """Bing 部分结果会包一层 https://www.bing.com/ck/a?...&u=a1<base64url>，这里还原真实地址。"""
    if not href:
        return ""
    if "bing.com/ck/a" in href or "bing.com/aclick" in href:
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            u = (qs.get("u") or [""])[0]
            if u.startswith("a1"):
                b = u[2:]
                b += "=" * (-len(b) % 4)
                return base64.urlsafe_b64decode(b).decode("utf-8", "replace") or href
        except Exception:  # noqa: BLE001
            pass
    return href


def _strip_tags(s):
    return _html.unescape(re.sub(r"<[^>]+>", "", s or "")).strip()


def _parse_bing(html_text, max_results):
    """从 Bing 结果页 HTML 里抽取 b_algo 结果块。"""
    out = []
    try:
        from lxml import html as LH
        doc = LH.fromstring(html_text)
        for li in doc.xpath('//li[contains(@class,"b_algo")]'):
            a = li.xpath('.//h2//a')
            if not a:
                continue
            title = a[0].text_content().strip()
            href = _decode_bing_href(a[0].get("href") or "")
            ps = li.xpath('.//div[contains(@class,"b_caption")]//p') or li.xpath('.//p')
            body = ps[0].text_content().strip() if ps else ""
            if title or body:
                out.append({"title": title, "href": href, "body": body})
            if len(out) >= max_results:
                break
        if out:
            return out
    except Exception as e:  # noqa: BLE001
        _log.debug("lxml 解析 Bing 失败，改用正则：%s", e)

    # 正则兜底（不依赖 lxml）
    for m in re.finditer(r'<li class="b_algo".*?(?=<li class="b_algo"|</ol>)', html_text, re.S):
        chunk = m.group(0)
        am = re.search(r'<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', chunk, re.S)
        if not am:
            continue
        href = _decode_bing_href(_html.unescape(am.group(1)))
        title = _strip_tags(am.group(2))
        bm = re.search(r'<p[^>]*>(.*?)</p>', chunk, re.S)
        body = _strip_tags(bm.group(1)) if bm else ""
        if title or body:
            out.append({"title": title, "href": href, "body": body})
        if len(out) >= max_results:
            break
    return out


def _bing_search(query, max_results, timeout=6, attempts=2, offset=0):
    """Bing 网页搜索（标准库实现，默认 2 次尝试、单次 6 秒超时）。

    offset：从第几条开始取（0-based），Bing 的 first 参数是 1-based 起始位置。
    """
    params = {
        "q": query,
        "first": str(max(0, int(offset or 0)) + 1),
        "count": str(max(10, min(max_results * 2, 30))),
        "setlang": "zh-CN",
        "FORM": "QBLH",
    }
    url = _BING_URL + "?" + urllib.parse.urlencode(params)
    last = "未知错误"
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=_BING_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            text = raw.decode("utf-8", "replace")
            out = _parse_bing(text, max_results)
            if out:
                return out
            last = "Bing 未返回可解析的结果"
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code not in (429, 503):        # 非限流一般重试也无效，但仍试一次
                last += "（%s）" % (e.reason or "")
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
        if i < attempts - 1:
            time.sleep(1)
    raise RuntimeError(last)


def _ddg_search(query, max_results, offset=0):
    """DuckDuckGo 兜底（部分环境可用）。offset 为 0-based 起始位置。"""
    offset = max(0, int(offset or 0))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")            # 旧包会提示已改名，这里静默
        with DDGS(timeout=8) as ddgs:
            # 多取 offset 条再切掉，模拟分页；上限给足避免单页过窄
            results = list(ddgs.text(query, max_results=min(max_results + offset, 50)))
    out = []
    for r in results:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()
        href = str(r.get("href") or "").strip()
        body = str(r.get("body") or "").strip()
        if not (title or body or href):
            continue
        out.append({"title": title, "href": href, "body": body})
    return out[offset:offset + max_results]


_DDG_HTML_URL = "https://html.duckduckgo.com/html/"


def _decode_ddg_href(href):
    """DDG 的链接是 /l/?uddg=<urlencoded 真实地址>，还原真实地址。"""
    if not href:
        return ""
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
        u = (qs.get("uddg") or [""])[0]
        if u:
            return u
    except Exception:  # noqa: BLE001
        pass
    return href


def _parse_ddg_html(html_text, max_results):
    """从 DuckDuckGo HTML 结果页抽取 result__a / result__snippet 结果块。"""
    out = []
    try:
        from lxml import html as LH
        doc = LH.fromstring(html_text)
        for node in doc.xpath('//a[contains(@class,"result__a")]'):
            title = node.text_content().strip()
            href = _decode_ddg_href(node.get("href") or "")
            # 摘要在同级 .result__snippet
            sn = node.xpath('ancestor::div[contains(@class,"result")][1]//a[contains(@class,"result__snippet")]')
            body = sn[0].text_content().strip() if sn else ""
            if title or body:
                out.append({"title": title, "href": href, "body": body})
            if len(out) >= max_results:
                break
        if out:
            return out
    except Exception as e:  # noqa: BLE001
        _log.debug("lxml 解析 DDG 失败，改用正则：%s", e)

    # 正则兜底
    for blk in re.findall(r'<div class="result results_links.*?(?=<div class="result results_links|</div>\s*</div>)', html_text, re.S):
        m = re.search(r'class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not m:
            continue
        href = _decode_ddg_href(_html.unescape(m.group(1)))
        title = _strip_tags(m.group(2))
        bm = re.search(r'class="result__snippet"[^>]*>(.*?)</a>', blk, re.S)
        body = _strip_tags(bm.group(1)) if bm else ""
        if title or body:
            out.append({"title": title, "href": href, "body": body})
        if len(out) >= max_results:
            break
    return out


def _ddg_html_search(query, max_results, offset, timeout=8, attempts=2):
    """DuckDuckGo HTML 端点（标准库实现，不依赖 ddgs 库）。

    DDG 用 s 参数做分页（0-based 起始位置）。部分网络会屏蔽 DDG 域名，
    此时抛异常由上层降级到其它引擎。"""
    last = "未知错误"
    for i in range(attempts):
        try:
            params = {"q": query, "s": str(max(0, int(offset or 0)))}
            data = urllib.parse.urlencode(params).encode("utf-8")
            req = urllib.request.Request(_DDG_HTML_URL, data=data, headers=_BING_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
            out = _parse_ddg_html(text, max_results)
            if out:
                return out
            last = "DDG 未返回可解析的结果"
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
        if i < attempts - 1:
            time.sleep(1)
    raise RuntimeError(last)


def _parse_so360(html_text, max_results):
    """从 360 搜索结果页抽取 li.res-list / h3.res-title 结果块。"""
    out = []
    try:
        from lxml import html as LH
        doc = LH.fromstring(html_text)
        for li in doc.xpath('//li[contains(@class,"res-list")]'):
            a = li.xpath('.//h3[contains(@class,"res-title")]//a')
            if not a:
                continue
            title = a[0].text_content().strip()
            href = a[0].get("data-mdurl") or a[0].get("href") or ""
            ps = li.xpath('.//p[contains(@class,"res-desc")]')
            body = ps[0].text_content().strip() if ps else ""
            if title or body:
                out.append({"title": title, "href": href, "body": body})
            if len(out) >= max_results:
                break
        if out:
            return out
    except Exception as e:  # noqa: BLE001
        _log.debug("lxml 解析 360 失败，改用正则：%s", e)

    # 正则兜底
    for blk in re.findall(r'<li class="res-list".*?(?=<li class="res-list"|</ul>)', html_text, re.S):
        m = re.search(r'<h3[^>]*>\s*<a\b([^>]*)>(.*?)</a>', blk, re.S)
        if not m:
            continue
        attrs, title = m.group(1), _strip_tags(m.group(2))
        hm = re.search(r'data-mdurl="([^"]+)"', attrs)
        href = _html.unescape(hm.group(1)) if hm else ''
        if not href:
            hm2 = re.search(r'href="([^"]+)"', attrs)
            href = _html.unescape(hm2.group(1)) if hm2 else ''
        dm = re.search(r'<p class="res-desc".*?>(.*?)</p>', blk, re.S)
        body = _strip_tags(dm.group(1)) if dm else ''
        if title or body:
            out.append({"title": title, "href": href, "body": body})
        if len(out) >= max_results:
            break
    return out


def _so360_search(query, max_results, offset, timeout=8, attempts=2):
    """360 搜索（支持真实分页，pn = offset + 1，1-based 起始位置）。"""
    params = {
        "q": query,
        "pn": str(max(0, int(offset or 0)) + 1),
    }
    url = _SO360_URL + "?" + urllib.parse.urlencode(params)
    last = "未知错误"
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=_BING_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", "replace")
            out = _parse_so360(text, max_results)
            if out:
                return out
            last = "360 未返回可解析的结果"
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
        if i < attempts - 1:
            time.sleep(1)
    raise RuntimeError(last)


def search_web(query: str, max_results: int = 5, deadline: float = 12.0, offset: int = 0,
               engine: str = "auto", with_engine: bool = False):
    """执行联网搜索，返回结果列表。

    deadline：总时间预算（秒）。搜索是同步调用，嵌入生成命令这类请求里时，
    必须给整个搜索阶段设上限，否则网络不通时会把上层请求拖到超时。
    offset：0-based 起始位置，供前端「下一页」分页使用。
    engine：搜索引擎。auto=自动（默认，按分页策略择优）；bing / 360 / ddg=指定引擎。
        指定引擎若失败（例如该网络屏蔽 DDG），会回退到其它可用引擎，保证有结果。
    with_engine：为 True 时返回 (实际命中的引擎名, 结果列表)，供前端标注结果来源；
        默认 False 保持旧调用方拿到的仍是纯结果列表。"""
    q = str(query or "").strip()
    if not q:
        return ("", []) if with_engine else []
    try:
        max_results = max(1, min(int(max_results or 5), 10))
    except (TypeError, ValueError):
        max_results = 5
    try:
        offset = max(0, int(offset or 0))
    except (TypeError, ValueError):
        offset = 0
    t0 = time.monotonic()
    left = lambda: deadline - (time.monotonic() - t0)  # noqa: E731

    errors = []
    if left() < 2:
        err = [{"error": "联网搜索超时（预算 %.0f 秒已用完）" % deadline}]
        return ("", err) if with_engine else err

    engine = str(engine or "auto").strip().lower()
    if engine not in ("auto", "bing", "360", "ddg"):
        engine = "auto"

    # 各引擎的调用器（带 offset 分页）
    def _bing(t): return _bing_search(q, max_results, timeout=t, offset=offset)
    def _so(t):   return _so360_search(q, max_results, offset=offset, timeout=t)
    # DDG 探测用短超时：该网络常整段屏蔽 DDG，若按 8s×2 尝试会耗尽总预算、来不及回退
    def _ddg(t):  return _ddg_html_search(q, max_results, offset, timeout=min(t, 3))

    if engine == "auto":
        # 自动策略：
        #   · 第一页 Bing 优先（质量好），翻页 360 优先（Bing 在部分网络忽略 first 只回首页）
        #   · 末尾统一兜底：360 / Bing / DDG（HTML）
        sources = [_bing, _so] if offset == 0 else [_so, _bing]
        sources.append(_ddg)
    elif engine == "bing":
        # Bing 在当前网络忽略 first 参数，翻页只会重复首页结果；
        # 因此第一页走 Bing（尊重用户选择），翻页改由能真实分页的 360 优先。
        # engine_used 会如实标注实际引擎，卡片来源标签随之显示 360。
        sources = [_bing, _so, _ddg] if offset == 0 else [_so, _bing, _ddg]
    elif engine == "360":
        sources = [_so, _bing, _ddg]
    else:  # ddg
        sources = [_ddg, _so, _bing]

    _fn_names = {_bing: "Bing", _so: "360", _ddg: "DuckDuckGo"}
    for fn in sources:
        name = _fn_names.get(fn, fn.__name__)
        budget = max(3, min(8, left()))
        if left() < 2:
            break
        try:
            out = fn(budget)
            if out:
                # with_engine：把真正命中结果的引擎名一并返回，供前端标注来源
                # （auto / 指定引擎失败回退时，前端只靠 state.engine 会显示错误）
                return (name, out) if with_engine else out
            errors.append("%s：未返回结果" % name)
        except Exception as e:  # noqa: BLE001
            _log.warning("%s 搜索失败：%s", name, e)
            errors.append("%s：%s" % (name, e))

    detail = "；".join(errors) if errors else "无可用搜索源"
    err = [{"error": "联网搜索失败（%s）" % detail}]
    return ("", err) if with_engine else err


def format_results(results: list, max_chars: int = 2000) -> str:
    """把搜索结果格式化成一段文本，供注入 LLM 上下文。"""
    if not results:
        return "（未找到相关网络结果）"
    lines = []
    for i, r in enumerate(results[:8], 1):
        if r.get("error"):
            lines.append("[搜索异常] %s" % r["error"])
            continue
        title = r.get("title") or ""
        href = r.get("href") or ""
        body = r.get("body") or ""
        snippet = textwrap.shorten(body, width=240, placeholder="…") if body else ""
        lines.append("[%d] %s\n    链接：%s\n    摘要：%s" % (i, title, href, snippet))
    text = "\n\n".join(lines)
    if max_chars and len(text) > max_chars:
        text = text[:max_chars] + "\n…（搜索结果已截断）"
    return text
