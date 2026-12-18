"""联网搜索服务：Bing 网页搜索（HTML 解析，无需 API Key），360 搜索作为兜底。

之所以自己解析 Bing：
    第三方搜索库底层 primp（Rust）客户端在该环境里会因 TLS 曲线协商失败报
    `peer misbehaved: SelectedUnofferedKxGroup`，导致一直返回 None。
    标准库 urllib 的 TLS 栈可以正常访问 Bing，因此这里直接抓取 Bing 结果页。

返回标准格式：
    [{"title": "...", "href": "https://...", "body": "..."}, ...]

若全部搜索源都失败，返回带 error 的单项列表，调用方应优雅降级。
"""
import base64
import html as _html
import json as _json
import os
import re
import textwrap
import time
import urllib.error
import urllib.parse
import urllib.request

from ...log import get_logger

_log = get_logger()

# 联网搜索的后台配置（存 store_meta，管理端「联网搜索」模块读写）
_WEB_SEARCH_CFG_KEY = "websearch.config"
_WEB_SEARCH_DEFAULT = {
    "enabled": True,       # 是否允许联网搜索（关闭后接口直接拒绝）
    "engine": "auto",      # 默认引擎：auto / bing / 360 / searxng / google
    "max_results": 10,     # 每次搜索返回条数（1~10）
    "deadline": 12.0,      # 单次搜索总时间预算（秒，5~30）
    # 代理：system=跟随系统环境变量 / none=直连（忽略系统代理）/ custom=用 proxy_url
    "proxy_mode": "system",
    "proxy_url": "",
    # 各搜索引擎独立设置（后台「各引擎独立设置」模块读写）
    "engine_settings": {},
}
_VALID_ENGINES = ("auto", "bing", "360", "searxng", "google")
_VALID_PROXY_MODES = ("system", "none", "custom")
_ENGINE_IDS = ("bing", "360", "searxng", "google")
_ENGINE_PROXY_MODES = ("global", "system", "none", "custom")
_ENGINE_DEFAULT = {
    "enabled": True,       # 是否参与搜索（包括 auto 回退）
    "priority": 1,         # 数字越小越优先；相同优先级保留默认分页顺序
    "timeout": 0.0,        # 0=用全局预算推导；否则单次超时上限（秒）
    "proxy_mode": "global",  # global=跟随全局代理设置
    "proxy_url": "",
}


def _normalize_engine_settings(raw):
    """规整单引擎设置：只保留合法字段与合法值，缺项用默认值补齐。"""
    out = {}
    raw = raw if isinstance(raw, dict) else {}
    for eid in _ENGINE_IDS:
        item = raw.get(eid) if isinstance(raw.get(eid), dict) else {}
        one = dict(_ENGINE_DEFAULT)
        if "enabled" in item:
            one["enabled"] = bool(item["enabled"])
        elif eid == "google":
            one["enabled"] = False      # 未填 API Key / CX 前默认不启用
        try:
            one["priority"] = max(0, min(int(item["priority"]), 9))
        except (KeyError, TypeError, ValueError):
            pass
        try:
            one["timeout"] = max(0.0, min(float(item["timeout"]), 15.0))
        except (KeyError, TypeError, ValueError):
            pass
        pm = str(item.get("proxy_mode") or "").strip().lower()
        if pm in _ENGINE_PROXY_MODES:
            one["proxy_mode"] = pm
        one["proxy_url"] = str(item.get("proxy_url") or "").strip()[:300]
        if eid == "searxng":
            one["base_url"] = str(item.get("base_url") or "").strip()[:300]
        if eid == "google":
            gm = str(item.get("mode") or "").strip().lower()
            one["mode"] = "crawler" if gm == "crawler" else "api"
            one["api_key"] = str(item.get("api_key") or "").strip()[:300]
            one["cx"] = str(item.get("cx") or "").strip()[:200]
        out[eid] = one
    return out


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
            pm = str(data.get("proxy_mode") or "").strip().lower()
            if pm in _VALID_PROXY_MODES:
                cfg["proxy_mode"] = pm
            cfg["proxy_url"] = str(data.get("proxy_url") or "").strip()[:300]
            cfg["engine_settings"] = _normalize_engine_settings(data.get("engine_settings"))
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
    pm = str(data.get("proxy_mode") or "").strip().lower()
    if pm in _VALID_PROXY_MODES:
        cfg["proxy_mode"] = pm
    if "proxy_url" in data:
        cfg["proxy_url"] = str(data.get("proxy_url") or "").strip()[:300]
    if "engine_settings" in data:
        raw_in = data.get("engine_settings")
        if isinstance(raw_in, dict) and raw_in:
            # 部分更新：只覆盖传入的引擎，未传入的引擎保留原有设置
            existing = cfg.get("engine_settings") or {}
            merged = {}
            for eid in _ENGINE_IDS:
                base = dict(existing.get(eid) or {})
                inc = raw_in.get(eid)
                if isinstance(inc, dict):
                    base.update(inc)
                merged[eid] = base
            cfg["engine_settings"] = _normalize_engine_settings(merged)
        else:
            cfg["engine_settings"] = _normalize_engine_settings(raw_in)
    from ...services.common.store_db import set_meta
    import json as _json
    set_meta(_WEB_SEARCH_CFG_KEY, _json.dumps(cfg, ensure_ascii=False))
    return cfg


def _opener(engine_cfg=None):
    """按代理设置构造 urllib opener；单引擎设置优先，global 时回落全局配置。

    · system：沿用 urllib 默认行为（读 http_proxy / https_proxy 环境变量）
    · none：ProxyHandler({}) 显式忽略系统代理，直连
    · custom：用 proxy_url（支持 http/https，Clash/V2Ray 混合端口的 http 代理）
    """
    cfg = get_web_search_config()
    ec = engine_cfg or {}
    mode = str(ec.get("proxy_mode") or "global").strip().lower()
    proxy_url = str(ec.get("proxy_url") or "").strip()
    if mode not in _ENGINE_PROXY_MODES:
        mode = "global"
    if mode == "global":
        mode = cfg.get("proxy_mode", "system")
        proxy_url = cfg.get("proxy_url", "")
    if mode == "none":
        return urllib.request.build_opener(urllib.request.ProxyHandler({}))
    if mode == "custom" and proxy_url:
        url = proxy_url.strip()
        # 缺省补 http:// scheme，方便只填 host:port
        if "://" not in url:
            url = "http://" + url
        handler = urllib.request.ProxyHandler({"http": url, "https": url})
        return urllib.request.build_opener(handler)
    return urllib.request.build_opener()   # system（urllib 会读环境变量）


_BING_URL = "https://www.bing.com/search"
_SO360_URL = "https://www.so.com/s"
# Google Programmable Search JSON API（个人使用：需自备 API Key + 搜索引擎 ID）
_GOOGLE_URL = "https://www.googleapis.com/customsearch/v1"
# 本地自建 SearXNG 的 JSON API；可用 SEARXNG_URL 环境变量覆盖
_SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://127.0.0.1:8081").rstrip("/")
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


def _bing_search(query, max_results, timeout=6, attempts=2, offset=0, engine_cfg=None):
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
            with _opener(engine_cfg).open(req, timeout=timeout) as resp:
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


def _so360_search(query, max_results, offset, timeout=8, attempts=2, engine_cfg=None):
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
            with _opener(engine_cfg).open(req, timeout=timeout) as resp:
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


def _searxng_search(query, max_results, offset, timeout=8, attempts=2, engine_cfg=None):
    """自建 SearXNG 的 JSON 搜索（聚合 Bing/360，免 API Key）。

    SearXNG 用 pageno 分页（1-based）；地址取单引擎设置，缺省用 SEARXNG_URL。
    本地地址固定直连；远程地址按单引擎代理设置走代理。
    """
    offset = max(0, int(offset or 0))
    size = max(1, int(max_results))
    ec = engine_cfg or {}
    base = str(ec.get("base_url") or "").strip().rstrip("/") or _SEARXNG_URL
    params = {
        "q": query,
        "format": "json",
        "categories": "general",
        "language": "zh-CN",
        "pageno": str(offset // size + 1),
    }
    url = base + "/search?" + urllib.parse.urlencode(params)
    last = "未知错误"
    # 本地地址不走系统/自定义代理，避免代理模式把本机请求也代理出去
    if base.startswith(("http://127.0.0.1", "https://127.0.0.1",
                        "http://localhost", "https://localhost")):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = _opener(engine_cfg)
    for i in range(attempts):
        try:
            # SearXNG 的 botdetection 要求本地调用显式带 X-Forwarded-For
            headers = dict(_BING_HEADERS)
            headers["X-Forwarded-For"] = "127.0.0.1"
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                data = _json.loads(resp.read().decode("utf-8", "replace"))
            out = []
            for r in (data.get("results") or []):
                if not isinstance(r, dict):
                    continue
                title = str(r.get("title") or "").strip()
                href = str(r.get("url") or r.get("pretty_url") or "").strip()
                body = str(r.get("content") or r.get("body") or "").strip()
                if not (title or body or href):
                    continue
                out.append({"title": title, "href": href, "body": body})
            if out:
                start = offset % size
                return out[start:start + size]
            last = "SearXNG 未返回结果"
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
        if i < attempts - 1:
            time.sleep(1)
    raise RuntimeError(last)


_GOOGLE_SEARCH_URL = "https://www.google.com/search"


def _unwrap_google_href(href):
    """Google 结果链接可能是 /url?q=... 中转地址，还原真实地址。"""
    if not href:
        return ""
    href = _html.unescape(str(href).strip())
    if href.startswith("/url?"):
        href = "https://www.google.com" + href
    if "/url?" in href and "google." in href:
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            u = (qs.get("q") or qs.get("url") or [""])[0]
            if u.startswith(("http://", "https://")):
                return u
        except Exception:  # noqa: BLE001
            pass
    return href


def _parse_google_html(html_text, max_results):
    """从 Google 搜索结果页 HTML 里抽取结果块（兼容经典版与现代版结构）。"""
    out = []
    seen = set()
    try:
        from lxml import html as LH
        doc = LH.fromstring(html_text)
        blocks = doc.xpath('//div[@id="rso"]//div[contains(@class,"g")]')
        if not blocks:
            blocks = doc.xpath('//div[contains(@class,"g")]')
        for blk in blocks:
            links = blk.xpath('.//a[h3]')
            if not links:
                continue
            a = links[0]
            h3s = a.xpath('./h3') or a.xpath('.//h3')
            if not h3s:
                continue
            title = h3s[0].text_content().strip()
            href = _unwrap_google_href(a.get("href") or "")
            if not href or href.startswith(("/search", "#")) or href in seen:
                continue
            seen.add(href)
            sn = blk.xpath(
                './/div[contains(@class,"VwiC3b") or contains(@class,"IsZvec")]'
                ' | .//span[contains(@class,"st")]'
                ' | .//div[contains(@class,"s")]//span')
            body = sn[0].text_content().strip() if sn else ""
            if title or body:
                out.append({"title": title, "href": href, "body": body})
            if len(out) >= max_results:
                break
        if out:
            return out
    except Exception as e:  # noqa: BLE001
        _log.debug("lxml 解析 Google 失败，改用正则：%s", e)

    # 正则兜底（不依赖 lxml）
    for m in re.finditer(r'<a href="([^"]+)"[^>]*>.*?<h3[^>]*>(.*?)</h3>', html_text, re.S):
        href = _unwrap_google_href(m.group(1))
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        seen.add(href)
        title = _strip_tags(m.group(2))
        tail = html_text[m.end():m.end() + 1200]
        bm = re.search(
            r'<(?:div|span)[^>]*class="[^"]*(?:VwiC3b|IsZvec|st)[^"]*"[^>]*>(.*?)</(?:div|span)>',
            tail, re.S)
        body = _strip_tags(bm.group(1)) if bm else ""
        if title or body:
            out.append({"title": title, "href": href, "body": body})
        if len(out) >= max_results:
            break
    return out


def _google_crawler_search(query, max_results, offset, timeout=8, attempts=2, engine_cfg=None):
    """网页搜索爬虫：直接抓取 Google 搜索结果页（免 API Key）。

    走与其它引擎一致的代理设置；遇到同意/验证页或风控时重试后报错。
    """
    offset = max(0, int(offset or 0))
    params = {
        "q": query,
        "num": str(max(1, min(int(max_results or 10), 10))),
        "start": str(offset),
        "hl": "zh-CN",
        "gbv": "1",
    }
    url = _GOOGLE_SEARCH_URL + "?" + urllib.parse.urlencode(params)
    last = "未知错误"
    opener = _opener(engine_cfg)
    try:
        import http.cookiejar
        opener.add_handler(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    except Exception:  # noqa: BLE001
        pass
    for i in range(attempts):
        try:
            headers = dict(_BING_HEADERS)
            headers["Accept-Encoding"] = "gzip, deflate"
            req = urllib.request.Request(url, headers=headers)
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                enc = (resp.headers.get("Content-Encoding") or "").lower()
                final_url = resp.geturl() or ""
            if "gzip" in enc:
                try:
                    import gzip
                    raw = gzip.decompress(raw)
                except Exception:  # noqa: BLE001
                    pass
            elif "deflate" in enc:
                try:
                    import zlib
                    try:
                        raw = zlib.decompress(raw)
                    except Exception:  # noqa: BLE001
                        raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                except Exception:  # noqa: BLE001
                    pass
            text = raw.decode("utf-8", "replace")
            if ("/sorry/" in final_url or "consent.google.com" in final_url
                    or "Before you continue" in text[:4000]
                    or "enablejs" in text[:4000]
                    or "/httpservice/retry/enablejs" in text[:4000]):
                last = ("Google 网页版返回验证/风控页（/sorry 或需启用 JS），网页爬虫不可用；"
                        "请改用 JSON API 或更换代理出口")
                break
            out = _parse_google_html(text, max_results)
            if out:
                return out
            last = "Google 未返回可解析的结果（可能被风控或页面结构变化）"
        except urllib.error.HTTPError as e:
            last = "HTTP %s" % e.code
            if e.code not in (429, 503):
                last += "（%s）" % (e.reason or "")
            if e.code in (403, 429):
                break
        except Exception as e:  # noqa: BLE001
            last = "%s: %s" % (type(e).__name__, e)
        if i < attempts - 1:
            time.sleep(1)
    raise RuntimeError(last)


def _google_search(query, max_results, offset, timeout=8, attempts=2, engine_cfg=None):
    """Google 搜索：支持 JSON API（官方，需 API Key + CX）与网页搜索爬虫两种方式。

    不抓网页结果页时走官方 JSON API：Google 网页版现在可能返回 JS 挑战页/同意页。
    单引擎设置 mode=api|crawler 选择方式；API 模式 offset 按 start（1-based）换算，
    单次最多 10 条。
    """
    ec = engine_cfg or {}
    mode = str(ec.get("mode") or "api").strip().lower()
    if mode == "crawler":
        return _google_crawler_search(query, max_results, offset, timeout=timeout,
                                      attempts=attempts, engine_cfg=ec)
    key = str(ec.get("api_key") or "").strip()
    cx = str(ec.get("cx") or "").strip()
    if not key or not cx:
        raise RuntimeError("Google 搜索未配置 API Key 或搜索引擎 ID（CX）")
    params = {
        "key": key,
        "cx": cx,
        "q": query,
        "num": str(max(1, min(int(max_results or 5), 10))),
        "start": str(max(0, int(offset or 0)) + 1),
    }
    url = _GOOGLE_URL + "?" + urllib.parse.urlencode(params)
    last = "未知错误"
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers=_BING_HEADERS)
            with _opener(engine_cfg).open(req, timeout=timeout) as resp:
                data = _json.loads(resp.read().decode("utf-8", "replace"))
            out = []
            for r in (data.get("items") or []):
                if not isinstance(r, dict):
                    continue
                title = str(r.get("title") or "").strip()
                href = str(r.get("link") or "").strip()
                body = str(r.get("snippet") or "").strip()
                if not (title or body or href):
                    continue
                out.append({"title": title, "href": href, "body": body})
            if out:
                return out[:max_results]
            last = "Google 未返回结果"
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                err = _json.loads(e.read().decode("utf-8", "replace"))
                detail = str((err.get("error") or {}).get("message") or "")
            except Exception:  # noqa: BLE001
                pass
            last = "HTTP %s%s" % (e.code, ("：" + detail[:160]) if detail else "")
            if e.code in (400, 403, 429):   # 密钥 / 配额问题，重试无意义
                break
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
    engine：搜索引擎。auto=自动（默认，按分页策略择优）；bing / 360 / searxng / google=指定引擎。
        指定引擎严格不回退：禁用、调用失败或无结果时直接返回“当前引擎不可用”错误。
    with_engine：为 True 时返回 (引擎名, 结果列表)。auto 返回实际命中的引擎；
        指定引擎无论成功失败都返回所选引擎名，便于前端标注来源。"""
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

    engine = str(engine or "auto").strip().lower()
    if engine not in _VALID_ENGINES:
        engine = "auto"
    engine_names = {"bing": "Bing", "360": "360", "searxng": "SearXNG", "google": "Google"}

    def _explicit_engine_error(selected, reason):
        reason = str(reason or "").strip()[:200] or "未知原因"
        return "当前引擎 %s 不可用（%s），未自动切换其他引擎。" % (
            engine_names.get(selected, selected), reason)

    cfg = get_web_search_config()
    eng_settings = cfg.get("engine_settings") or _normalize_engine_settings(None)
    t0 = time.monotonic()
    left = lambda: deadline - (time.monotonic() - t0)  # noqa: E731

    if left() < 2:
        reason = "联网搜索超时（预算 %.0f 秒已用完）" % deadline
        if engine != "auto":
            err = [{"error": _explicit_engine_error(engine, reason)}]
            return (engine_names[engine], err) if with_engine else err
        err = [{"error": reason}]
        return ("", err) if with_engine else err

    def _call(eid, t):
        ec = eng_settings.get(eid) or {}
        if eid == "bing":
            return _bing_search(q, max_results, timeout=t, offset=offset, engine_cfg=ec)
        if eid == "360":
            return _so360_search(q, max_results, offset=offset, timeout=t, engine_cfg=ec)
        if eid == "searxng":
            return _searxng_search(q, max_results, offset, timeout=t, engine_cfg=ec)
        return _google_search(q, max_results, offset, timeout=t, engine_cfg=ec)

    # 显式指定引擎：只调用它，不加入任何回退引擎
    if engine != "auto":
        name = engine_names[engine]
        ec = eng_settings.get(engine) or {}
        if not ec.get("enabled", True):
            err = [{"error": _explicit_engine_error(engine, "已在后台禁用")}]
            return (name, err) if with_engine else err
        budget = max(3, min(8, left()))
        try:
            configured_timeout = float(ec.get("timeout") or 0)
        except (TypeError, ValueError):
            configured_timeout = 0.0
        timeout = max(1, min(configured_timeout or budget, budget))
        try:
            out = _call(engine, timeout)
        except Exception as e:  # noqa: BLE001
            _log.warning("%s 搜索失败（指定引擎不回退）：%s", name, e)
            reason = e
        else:
            if out:
                return (name, out) if with_engine else out
            reason = "未返回结果"
        err = [{"error": _explicit_engine_error(engine, reason)}]
        return (name, err) if with_engine else err

    # auto 模式：默认分页顺序 Bing / 360 优先；优先级相同则沿用此顺序
    order = (["bing", "360", "searxng", "google"] if offset == 0
             else ["360", "bing", "searxng", "google"])
    order.sort(key=lambda e: eng_settings.get(e, {}).get("priority", 1))
    order = [e for e in order if eng_settings.get(e, {}).get("enabled", True)]
    if not order:
        err = [{"error": "所有搜索引擎均已在后台禁用"}]
        return ("", err) if with_engine else err

    errors = []
    for eid in order:
        name = engine_names.get(eid, eid)
        budget = max(3, min(8, left()))
        if left() < 2:
            break
        # 单引擎超时优先，但不能超过全局剩余预算
        try:
            configured_timeout = float(eng_settings[eid].get("timeout") or 0)
        except (TypeError, ValueError):
            configured_timeout = 0.0
        timeout = max(1, min(configured_timeout or budget, budget))
        try:
            out = _call(eid, timeout)
            if out:
                # with_engine：auto 模式下把真正命中结果的引擎名返回给前端标注来源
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
