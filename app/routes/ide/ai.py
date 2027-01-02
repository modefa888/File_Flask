"""AI 助手后端：多接口（OpenAI 兼容）配置管理与流式对话代理（支持图片输入）。

GET  /api/ai/config            读取配置（key 脱敏返回）
POST /api/ai/config            保存配置：{providers:[...]} 整体替换 / {active:{provider,model}} 切换
POST /api/ai/chat              流式对话（SSE）：{messages:[{role, content}], provider_id?, model?}
                               传 bg=1（面板对话）时改为后台运行：立即返回 {run_id}，
                               由 /api/ai/agent/stream 接收进度（刷新后可重连回放）。
POST /api/ai/plugin            流式对话（SSE）：插件宿主专用入口，模块记为 plugin（始终直连流式）

配置保存在 data/storage/.file_manager_ai.json：
    {
      "providers": [ {"id","name","base_url","api_key","models":[...]} , ... ],
      "active":    {"provider": "<id>", "model": "<name>"}
    }
API Key 只存服务端、不下发给前端（GET 只回脱敏形式）；POST 中 api_key 留空表示沿用旧值。
对话走服务端代理；content 支持字符串或 OpenAI 图片数组（[{type:text},{type:image_url}]）。
兼容所有 OpenAI 格式的服务（OpenAI / DeepSeek / Kimi / Qwen / SenseNova / Ollama / vLLM 等）。
"""
import functools
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from flask import Blueprint, request, jsonify, Response, make_response, send_file

from ... import config
from ...services.common import secret, transport
from ...services.common.store_db import (
    store_conn, store_tx, flatten_cfg, read_json, get_meta, set_meta,
    kv_get, kv_delete, finalize_kv_migration,
)
from ...log import get_logger
from ...services.ide import ailive
from ...services.ide.web_search import search_web, format_results
from ...services.common import undo
from ...services.common import notifications as notify_svc
from ...services.common import notify_channels

_log = get_logger()
bp = Blueprint("ai", __name__)

# AI 使用实时进度（内存活跃调用登记，供 /api/ai/usage/live 展示）
_live_begin = ailive.begin
_live_feed = ailive.feed
_live_update = ailive.update
_live_end = ailive.end

_LOCK = threading.Lock()
_CONNECT_TIMEOUT = 15                 # 建立连接的超时（快速报错）
_READ_TIMEOUT = 300                   # 连上之后等模型吐字的超时（慢模型首字可能要几十秒）
_CHAT_MAX_ROUNDS = 6                  # 普通对话里工具调用的最大轮数（防止死循环）
_CHAT_TOOL_CHARS = 20000              # 单个工具结果回填给模型的字符上限

# 限流 / 临时故障自动重试
_RETRY_MAX = 5                        # 最多重试次数
_RETRY_BASE = 3.0                     # 首次等待秒数，之后指数退避
_RETRY_CAP = 60.0                     # 单次等待上限（秒）
_RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524}
_RETRY_HINTS = ("429", "rate limit", "rate_limit", "too many requests", "requests per",
                "tpm", "rpm", "quota", "overload", "overloaded", "busy", "temporarily")


def _is_retryable_status(code):
    try:
        return int(code) in _RETRY_STATUS
    except (TypeError, ValueError):
        return False


def _is_retryable_text(s):
    t = str(s or "").lower()
    return any(h in t for h in _RETRY_HINTS)


def _retry_wait(attempt, err=None):
    """按指数退避计算等待秒数；若响应带 Retry-After 优先使用。"""
    if isinstance(err, urllib.error.HTTPError):
        try:
            ra = err.headers.get("Retry-After") if err.headers else None
            if ra:
                v = float(ra)
                if v > 0:
                    return min(v, _RETRY_CAP)
        except (TypeError, ValueError, AttributeError):
            pass
    return min(_RETRY_BASE * (2 ** max(0, attempt)), _RETRY_CAP)


def _preflight(url, timeout=_CONNECT_TIMEOUT):
    """先快速探一次端口：连不上立刻报错，避免把长读超时耗在不可达的地址上。

    走代理时跳过（预检直连会绕过代理，反而误判）。"""
    if os.environ.get("http_proxy") or os.environ.get("https_proxy") or os.environ.get("all_proxy"):
        return
    u = urllib.parse.urlsplit(url)
    host = u.hostname
    if not host:
        return
    port = u.port or (443 if u.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            pass
    except OSError as e:
        raise OSError("连接 %s:%s 失败：%s" % (host, port, e))


# 系统环境里的 http_proxy 可能指向本机代理端口，而代理没启动时 urllib 会走它并
# 直接 Connection refused（AI 接口看起来全线不可用）。AI 接口多为国内服务或本机
# 服务，直连最可靠：先显式关闭环境代理直连，直连不通再退回系统代理。
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ai_urlopen(req, timeout):
    """AI 接口请求：直连优先，失败后再尝试系统代理。"""
    try:
        return _DIRECT_OPENER.open(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise                                     # 4xx/5xx 是接口返回，不要重试
    except (urllib.error.URLError, OSError):
        proxies = urllib.request.getproxies()
        if not (proxies.get("https") or proxies.get("http") or proxies.get("all")):
            raise
        return urllib.request.urlopen(req, timeout=timeout)


def _open_stream(req, url, connect_timeout=_CONNECT_TIMEOUT, read_timeout=_READ_TIMEOUT):
    """打开模型接口请求：连接阶段短超时，连上后读超时放宽。

    注意 urlopen 的 timeout 对连接和读取都生效：只给 15 秒会把「首字慢」的
    模型判成「无法连接 AI 接口：The read operation timed out」。"""
    _preflight(url, connect_timeout)
    return _ai_urlopen(req, timeout=read_timeout)
_MAX_IMAGE_DATAURL = 9_000_000        # 单张图片 data URL 上限（约 6.7MB 原图）
_MAX_IMAGE_PARTS = 8                  # 单次请求最多图片部件数


# ---- 「系统 AI」（设置 → 系统 AI）：单独指定接口/模型 + 按模块启停 ----
# 存 store_meta 表（键 ai_sys），值为 JSON：
#   {"provider": "p1", "model": "xxx", "off": ["summary", "models"]}
# provider/model 为空表示「跟随 AI 助手」（用 cfg["active"]）；off 里列出的模块禁止调用。
_SYS_META_KEY = "ai_sys"
_SYS_MODULES = ("chat", "plugin", "agent", "commit", "nl2sql", "tabledesign", "summary", "models",
                "scaffold", "proc", "term", "cron", "crontask", "crongen", "icon", "envinstall",
                "tgbotgen")
_AI_CALLS_KEEP = 2000            # 调用明细最多保留多少条（超出从最旧的开始删）
_AI_DETAIL_CHARS = 1500          # 明细里保存的请求 / 响应摘要上限（点开能看清这次做了什么）


def _clean_per_module(raw) -> dict:
    """规范化 per_module：{模块: {provider, model}}，只保留已知模块与有值的项。"""
    out = {}
    if isinstance(raw, dict):
        for m in _SYS_MODULES:
            v = raw.get(m)
            if not isinstance(v, dict):
                continue
            pid = str(v.get("provider") or "")
            model = str(v.get("model") or "")
            if pid or model:
                out[m] = {"provider": pid, "model": model}
    return out


def _load_sys() -> dict:
    """读取系统 AI 配置（缺失或损坏时返回空配置）"""
    raw = get_meta(_SYS_META_KEY, "")
    data = {}
    if raw:
        try:
            data = json.loads(raw) if isinstance(raw, str) else dict(raw)
        except (TypeError, ValueError):
            data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "provider": str(data.get("provider") or ""),
        "model": str(data.get("model") or ""),
        "off": [m for m in (data.get("off") or []) if m in _SYS_MODULES],
        # 每个模块可以单独指定接口 / 模型；留空则用上面的全局默认（再没有就跟随 AI 助手）
        "per_module": _clean_per_module(data.get("per_module")),
    }


def _save_sys(sys) -> None:
    """写回系统 AI 配置（off / per_module 只保留已知模块，避免脏数据堆积）"""
    s = sys if isinstance(sys, dict) else {}
    set_meta(_SYS_META_KEY, json.dumps({
        "provider": str(s.get("provider") or ""),
        "model": str(s.get("model") or ""),
        "off": [m for m in (s.get("off") or []) if m in _SYS_MODULES],
        "per_module": _clean_per_module(s.get("per_module")),
    }, ensure_ascii=False))


def _sys_pick(cfg: dict, module: str = ""):
    """按「系统 AI」设置解析某个模块实际要用的接口与模型。

    返回 (provider, model, error)：error 非空时调用方应直接返回错误。
    接口/模型未单独指定时跟随 AI 助手当前选择；模块被停用时直接拒绝。
    """
    sys = cfg.get("sys") or {}
    if module and module in (sys.get("off") or []):
        return None, "", "该功能已在「设置 → 系统 AI」中关闭，如需使用请在那里重新开启"
    providers = cfg.get("providers") or []
    if not providers:
        return None, "", "尚未配置 AI 接口：请到「设置 → AI 助手」添加接口"
    active = cfg.get("active") or {}
    # 优先级：本模块单独指定 > 「系统 AI」全局默认 > 跟随 AI 助手当前选择
    per = (sys.get("per_module") or {}).get(module) if module else None
    if isinstance(per, dict) and (per.get("provider") or per.get("model")):
        want_pid = str(per.get("provider") or "")
        want_model = str(per.get("model") or "")
    else:
        want_pid = str(sys.get("provider") or "")
        want_model = str(sys.get("model") or "")
    provider = next((p for p in providers if p["id"] == want_pid), None)
    if provider is not None:
        # 单独指定了接口：模型也从该接口取，否则会拿到 active 里属于别的接口的模型名
        model = want_model or (provider["models"][0] if provider["models"] else "")
    else:
        provider = next((p for p in providers if p["id"] == active.get("provider")), providers[0])
        model = want_model or active.get("model") or (provider["models"][0] if provider["models"] else "")
    if not model:
        return None, "", "尚未选择模型，请到「设置 → AI 助手」配置模型列表"
    return provider, model, ""


def _override_pick(cfg: dict, provider, model, data):
    """请求里显式带 provider_id / model 时临时切换（AI 面板顶部的模型下拉走这条）"""
    d = data or {}
    want_pid = str(d.get("provider_id") or "")
    want_model = str(d.get("model") or "")
    if want_pid:
        p2 = next((p for p in (cfg.get("providers") or []) if p["id"] == want_pid), None)
        if p2:
            provider = p2
            model = want_model or (p2["models"][0] if p2["models"] else model)
    elif want_model:
        model = want_model
    return provider, model


def _sys_disabled(cfg: dict, module: str) -> bool:
    """该模块是否已在「设置 → 系统 AI」中被关闭"""
    return bool(module) and module in ((cfg.get("sys") or {}).get("off") or [])


def _sys_err_response(err: str, **extra):
    """把 _sys_pick 的错误转成响应：模块被停用 → 403（前端据此隐藏入口），其余 400。

    extra 会并入响应体（如 need_config），便于前端区分「没配置」和「被停用」。
    """
    disabled = "已在「设置 → 系统 AI」中关闭" in str(err or "")
    body = {"error": err, "disabled": disabled}
    body.update(extra)
    return jsonify(body), (403 if disabled else 400)


def _estimate_tokens(text) -> int:
    """上游没返回 usage 时粗略估算 token 数（界面标 ≈，不是精确计费值）。

    中文按 1 字 ≈ 1 token、其余按 4 字符 ≈ 1 token，只求数量级正确。
    多数 OpenAI 兼容端点在流式下不给 usage（也不认 stream_options），
    没有用量就没有参考意义，所以这里兜底估算，并明确标成估算值。
    """
    s = str(text or "")
    if not s:
        return 0
    cn = sum(1 for ch in s if "\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f")
    return int(cn + (len(s) - cn) / 4 + 0.5)


def _estimate_msgs(messages) -> int:
    """估算一组消息（含角色与多段文本）的输入 token 数"""
    total = 0
    for m in (messages or []):
        c = m.get("content") if isinstance(m, dict) else m
        if isinstance(c, list):                     # 多模态：content 是分段数组
            for part in c:
                if isinstance(part, dict):
                    total += _estimate_tokens(part.get("text") or "")
                    if part.get("type") == "image_url":
                        total += 1000               # 一张图按千级粗估，避免严重偏低
        else:
            total += _estimate_tokens(c)
        total += 4                                  # 角色等结构开销
    return total


def _brief(text) -> str:
    """把请求 / 响应整理成可读摘要：保留段落但折叠多余空行，并截断。

    明细里存的是「这次调用了什么、回了什么」，用于点开查看，不追求全文；
    截断是为了不让长对话把明细表撑大（每条最多 _AI_DETAIL_CHARS 字符）。
    """
    s = str(text or "").replace("\r\n", "\n").strip()
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s[:_AI_DETAIL_CHARS] + ("…（已截断）" if len(s) > _AI_DETAIL_CHARS else "")


def _log_ai_call(module: str, ok: bool, ms: int = 0, error: str = "",
                 model: str = "", tokens_in: int = 0, tokens_out: int = 0,
                 est: bool = False, req: str = "", resp: str = "") -> None:
    """记录一次系统 AI 调用：累计表（次数 + token 用量）+ 明细表（每次一行）

    model / tokens 取上游返回的用量：流式在最后一个 chunk 的 usage 里，
    非流式在响应体的 usage 里。上游不给（流式很常见）时由调用方按字数估算并
    设 est=True，界面显示为「≈」，与实际计费存在偏差。

    req / resp 是本次的请求与响应摘要（已由调用方 _brief 处理），
    用于在明细里点开查看「这一次到底做了什么」。
    """
    if not module:
        return
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    err = "" if ok else str(error or "")[:300]
    mdl = str(model or "")[:64]
    try:
        tin, tout = max(int(tokens_in or 0), 0), max(int(tokens_out or 0), 0)
    except (TypeError, ValueError):
        tin = tout = 0
    try:
        with store_tx() as conn:
            conn.execute(
                "INSERT INTO ai_usage (module, ok, fail, last_at, last_ms, last_error, tokens_in, tokens_out) "
                "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(module) DO UPDATE SET "
                "ok = ok + excluded.ok, fail = fail + excluded.fail, "
                "last_at = excluded.last_at, last_ms = excluded.last_ms, "
                "last_error = excluded.last_error, "
                "tokens_in = tokens_in + excluded.tokens_in, "
                "tokens_out = tokens_out + excluded.tokens_out",
                (module, 1 if ok else 0, 0 if ok else 1, ts, int(ms or 0), err, tin, tout))
            conn.execute(
                "INSERT INTO ai_calls (module, ok, ms, ts, day, error, model, "
                "tokens_in, tokens_out, est, req, resp) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (module, 1 if ok else 0, int(ms or 0), ts, ts[:10], err, mdl, tin, tout,
                 1 if est else 0, _brief(req), _brief(resp)))
            # 明细只留最近若干条：超量就按时间从旧到新裁掉，避免表无限增长
            n = conn.execute("SELECT COUNT(*) AS n FROM ai_calls").fetchone()["n"]
            if n > _AI_CALLS_KEEP:
                conn.execute("DELETE FROM ai_calls WHERE id IN "
                             "(SELECT id FROM (SELECT id FROM ai_calls ORDER BY id ASC LIMIT ?) AS _old)",
                             (n - _AI_CALLS_KEEP,))
    except Exception as e:
        _log.warning("记录 AI 调用次数失败：%s", e)      # 统计出问题不能影响主流程


def _resp_error(resp, code: int) -> str:
    """从响应体里取错误文案（取不到就用状态码）"""
    try:
        body = resp.get_json(silent=True) or {}
    except Exception:
        body = {}
    return str(body.get("error") or f"HTTP {code}")[:300]


def _usage_from_body(resp):
    """从非流式响应体里取 (model, prompt_tokens, completion_tokens)，取不到就给空值。"""
    try:
        body = resp.get_json(silent=True) or {}
    except Exception:
        return "", 0, 0
    if not isinstance(body, dict):
        return "", 0, 0
    u = body.get("usage")
    u = u if isinstance(u, dict) else {}
    try:
        tin = int(u.get("prompt_tokens") or 0)
        tout = int(u.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        tin = tout = 0
    return str(body.get("model") or ""), tin, tout


def _brief_request(body) -> str:
    """请求摘要：优先取最后一条用户消息，否则给去掉 messages 的 JSON（参数类接口）"""
    if not isinstance(body, dict):
        return ""
    msgs = body.get("messages")
    if isinstance(msgs, list) and msgs and isinstance(msgs[-1], dict):
        c = msgs[-1].get("content")
        if isinstance(c, list):                      # 多模态：content 是分段数组
            c = " ".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
        if c:
            return str(c)
    try:
        return json.dumps({k: v for k, v in body.items() if k != "messages"}, ensure_ascii=False)
    except Exception:
        return ""


def _brief_response(resp) -> str:
    """响应摘要：优先取常见正文键，否则给整个 JSON"""
    try:
        b = resp.get_json(silent=True)
    except Exception:
        return ""
    if not isinstance(b, dict):
        return ""
    for k in ("text", "summary", "message", "content", "sql", "name", "model"):
        if b.get(k):
            return str(b[k])
    try:
        return json.dumps(b, ensure_ascii=False)
    except Exception:
        return ""


def _count_calls(module: str):
    """端点装饰器：按模块累计调用次数（用于非流式接口）。

    2xx 记成功、其它非 400 记失败；400 多是参数/配置问题，
    其实并没有发起 AI 调用，所以不计入。
    """
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            t0 = time.time()
            live_id = _live_begin(module, phase="请求模型")
            try:
                resp = fn(*args, **kwargs)
            except Exception:
                _live_end(live_id)
                _log_ai_call(module, False, int((time.time() - t0) * 1000), "服务内部异常")
                raise
            # 端点可能返回 (jsonify, status) 元组，用 make_response 归一化后才能拿到真正的状态码
            try:
                r = make_response(resp)
                code = r.status_code
                err = _resp_error(r, code) if code >= 400 else ""
                model, tin, tout = _usage_from_body(r) if code < 400 else ("", 0, 0)
            except Exception:
                code, err, model, tin, tout = 200, "", "", 0, 0
            try:
                req_body = request.get_json(silent=True)
            except Exception:
                req_body = None
            est = False
            if not (tin or tout) and code < 400:
                # 响应体没给 usage：按请求体里的 messages 粗估输入（输出拿不到，记 0）
                try:
                    tin = _estimate_msgs((req_body or {}).get("messages"))
                    est = True
                except Exception:
                    est = False
            if not model:                # 响应体没带模型名时，用该模块配置里的模型
                try:
                    model = _sys_pick(_load_cfg(), module)[1] or ""
                except Exception:
                    model = ""
            if code != 400:              # 400 多为参数/配置问题，没真正发起调用，不计入
                _log_ai_call(module, code < 400, int((time.time() - t0) * 1000), err,
                             model, tin, tout, est,
                             req=_brief_request(req_body), resp=_brief_response(r))
            _live_end(live_id)
            return resp
        return wrapper
    return deco


def _usage_all() -> dict:
    """各模块的累计调用统计（没出现过的模块也补 0，便于前端直接渲染）"""
    out = {m: {"ok": 0, "fail": 0, "last_at": "", "last_ms": 0, "last_error": "",
               "tokens_in": 0, "tokens_out": 0} for m in _SYS_MODULES}
    try:
        conn = store_conn()
        try:
            for r in conn.execute(
                    "SELECT module, ok, fail, last_at, last_ms, last_error, "
                    "tokens_in, tokens_out FROM ai_usage"):
                if r["module"] in out:
                    out[r["module"]] = {
                        "ok": r["ok"] or 0, "fail": r["fail"] or 0,
                        "last_at": r["last_at"] or "", "last_ms": r["last_ms"] or 0,
                        "last_error": r["last_error"] or "",
                        "tokens_in": r["tokens_in"] or 0, "tokens_out": r["tokens_out"] or 0,
                    }
        finally:
            conn.close()
    except Exception as e:
        _log.warning("读取 AI 调用统计失败：%s", e)
    return out


def _load_cfg() -> dict:
    """读取 AI 接口配置（接口一行一个、模型一行一个、激活项一行）并做规范化。

    api_key 以密文落库，这里解密后使用；历史明文 key 读完顺手加密落库。
    """
    providers, active = [], {}
    need_rewrite_key = False
    try:
        conn = store_conn()
        try:
            models_by_pid = {}
            for r in conn.execute("SELECT provider_id, name FROM ai_models ORDER BY seq ASC"):
                models_by_pid.setdefault(r["provider_id"], []).append(r["name"])
            for r in conn.execute(
                    "SELECT id, name, base_url, api_key FROM ai_providers ORDER BY seq ASC"):
                plain_key, need_rewrite = secret.decrypt_ex(r["api_key"] or "")
                if need_rewrite:
                    need_rewrite_key = True
                providers.append({
                    "id": r["id"], "name": r["name"], "base_url": r["base_url"],
                    "api_key": plain_key, "models": models_by_pid.get(r["id"], []),
                })
            row = conn.execute("SELECT provider, model FROM ai_active WHERE id=1").fetchone()
            if row:
                active = {"provider": row["provider"], "model": row["model"]}
        finally:
            conn.close()
    except Exception:
        providers, active = [], {}

    clean, seen = [], set()
    for p in providers:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip() or ("p" + str(len(clean) + 1))
        if pid in seen:
            continue
        seen.add(pid)
        models = p.get("models") or []
        if isinstance(models, str):
            models = [m.strip() for m in models.replace("，", ",").split(",") if m.strip()]
        models = [str(m).strip() for m in models if str(m).strip()]
        clean.append({
            "id": pid,
            "name": str(p.get("name") or "").strip() or "接口 " + str(len(clean) + 1),
            "base_url": str(p.get("base_url") or "").strip(),
            "api_key": str(p.get("api_key") or "").strip(),
            "models": models,
        })
    active = _resolve_active(clean, active)
    cfg = {"providers": clean, "active": active, "sys": _load_sys()}
    if need_rewrite_key:
        try:
            _save_cfg(cfg)      # 历史明文 / 旧密钥：用当前密钥重写
        except Exception:
            pass
    return cfg


def _resolve_active(providers, active):
    """校验 active 指向的接口/模型仍然存在，失效则回退。"""
    pid = str(active.get("provider") or "")
    model = str(active.get("model") or "")
    by_id = {p["id"]: p for p in providers}
    if pid in by_id and model and (not by_id[pid]["models"] or model in by_id[pid]["models"]):
        return {"provider": pid, "model": model}
    for p in providers:
        for m in p["models"]:
            if model and m == model:
                return {"provider": p["id"], "model": m}
    if providers and providers[0]["models"]:
        return {"provider": providers[0]["id"], "model": providers[0]["models"][0]}
    return {"provider": providers[0]["id"] if providers else "", "model": ""}


def _save_cfg(cfg: dict) -> None:
    """整表覆盖写入 providers / active（接口一行一个、模型一行一个）。"""
    providers = cfg.get("providers") or []
    active = cfg.get("active") or {}
    with store_tx() as conn:
        conn.execute("DELETE FROM ai_providers")
        conn.execute("DELETE FROM ai_models")
        mseq = 0        # ai_models.seq 全局唯一（读取时按 provider_id 分组，组内顺序仍正确）
        for i, p in enumerate(providers):
            if not isinstance(p, dict):
                continue
            pid = str(p.get("id") or "")
            conn.execute(
                "INSERT INTO ai_providers (seq, id, name, base_url, api_key) VALUES (?,?,?,?,?)",
                (i, pid, str(p.get("name") or ""), str(p.get("base_url") or ""),
                 secret.encrypt(str(p.get("api_key") or ""))))
            for m in (p.get("models") or []):
                m = str(m).strip()
                if m:
                    conn.execute(
                        "INSERT INTO ai_models (seq, provider_id, name) VALUES (?,?,?)",
                        (mseq, pid, m))
                    mseq += 1
        conn.execute("DELETE FROM ai_active")
        conn.execute("INSERT INTO ai_active (id, provider, model) VALUES (1, ?, ?)",
                     (str(active.get("provider") or ""), str(active.get("model") or "")))


def _write_notify_rows(cfg) -> None:
    """通知配置一行一个配置项（key 为点号路径）。"""
    rows = flatten_cfg(cfg or {})
    with store_tx() as conn:
        conn.execute("DELETE FROM notify_cfg")
        for k, v in rows.items():
            conn.execute("INSERT INTO notify_cfg (key, value) VALUES (?,?)", (k, v))


def _import_ai_cfg(data) -> None:
    """把旧配置对象拆进各表；兼容更早的「单接口」格式。"""
    providers = data.get("providers")
    if not isinstance(providers, list) or not providers:
        providers = []
        if data.get("base_url") and data.get("model"):
            providers = [{
                "id": "p1", "name": "默认接口",
                "base_url": str(data.get("base_url") or "").strip(),
                "api_key": str(data.get("api_key") or "").strip(),
                "models": [str(data.get("model") or "").strip()],
            }]
    active = data.get("active") if isinstance(data.get("active"), dict) else {}
    _save_cfg({"providers": providers, "active": active})
    notify = data.get("notify")
    if isinstance(notify, dict) and notify:
        _write_notify_rows(notify)


def _migrate_ai_cfg() -> None:
    """旧 AI 配置（JSON 文件或上一版 kv 键）一次性拆进
    ai_providers / ai_models / ai_active / notify_cfg。"""
    marker = "table_migrated:ai_cfg"
    if get_meta(marker):
        return
    data = read_json(config.AI_CONFIG_FILE)
    if not isinstance(data, dict):
        data = kv_get("ai_cfg", None)
    if isinstance(data, dict) and data:
        try:
            _import_ai_cfg(data)
        except Exception as e:
            _log.warning("迁移 AI 配置失败：%s", e)
            return
    kv_delete("ai_cfg")
    set_meta(marker, "1")
    finalize_kv_migration()


_migrate_ai_cfg()


def _mask_key(key: str) -> str:
    """脱敏返回前端：只保留前 4 位，其余用 ****** 覆盖。"""
    return secret.mask(key)


@bp.route("/api/ai/image/<name>", methods=["GET"])
def api_ai_image(name):
    """查看 Agent 生成的图片（落盘在 data/storage/ai_images/）。name 仅取文件名，防目录穿越。"""
    import mimetypes
    name = os.path.basename(str(name))
    base = os.path.join(config.STORAGE_DIR, "ai_images")
    full = os.path.join(base, name)
    if not os.path.isfile(full) or os.path.dirname(os.path.abspath(full)) != os.path.abspath(base):
        return make_response("not found", 404)
    return send_file(full, mimetype=mimetypes.guess_type(full)[0] or "image/png")


@bp.route("/api/ai/config", methods=["GET"])
def api_ai_config_get():
    cfg = _load_cfg()
    return jsonify({
        "providers": [{k: (v if k != "api_key" else _mask_key(v)) for k, v in p.items()}
                      for p in cfg["providers"]],
        "active": cfg["active"],
        "sys": cfg.get("sys") or {"provider": "", "model": "", "off": [], "per_module": {}},
        "configured": all([cfg["providers"], cfg["active"].get("model")]),
    })


@bp.route("/api/ai/usage", methods=["GET"])
def api_ai_usage():
    """系统 AI 各模块的调用次数统计（返回 {usage: {模块: 统计}}，IDE 设置页依赖此结构）。"""
    return jsonify({"usage": _usage_all()})


@bp.route("/api/ai/usage/live", methods=["GET"])
def api_ai_usage_live():
    """AI 使用实时进度：当前运行中的调用 + 今日统计 + 最近调用记录。

    运行中的调用来自内存注册表（ailive），结束即消失；今日统计 / 最近调用
    读 ai_calls 明细表（由 _log_ai_call 落库）。前端每 2 秒轮询一次。
    """
    active = ailive.snapshot()
    day = time.strftime("%Y-%m-%d")
    today = {"date": day, "total": 0, "ok": 0, "fail": 0, "avg_ms": 0,
             "tokens_in": 0, "tokens_out": 0, "est": 0}
    recent = []
    err = ""
    try:
        conn = store_conn()
        try:
            r = conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(ok),0) AS ok, "
                "COALESCE(SUM(CASE WHEN ok=0 THEN 1 ELSE 0 END),0) AS fail, "
                "COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout, "
                "COALESCE(AVG(ms),0) AS avg_ms, COALESCE(SUM(est),0) AS est "
                "FROM ai_calls WHERE day=?", (day,)).fetchone()
            today.update({"total": r["n"] or 0, "ok": r["ok"] or 0, "fail": r["fail"] or 0,
                          "tokens_in": r["tin"] or 0, "tokens_out": r["tout"] or 0,
                          "avg_ms": int(r["avg_ms"] or 0), "est": r["est"] or 0})
            rows = conn.execute(
                "SELECT id, module, ok, ms, ts, error, model, tokens_in, tokens_out, est, req "
                "FROM ai_calls ORDER BY id DESC LIMIT 12").fetchall()
            recent = [{"id": r["id"], "module": r["module"], "ok": bool(r["ok"]),
                       "ms": r["ms"] or 0, "ts": r["ts"], "error": r["error"] or "",
                       "model": r["model"] or "", "tokens_in": r["tokens_in"] or 0,
                       "tokens_out": r["tokens_out"] or 0, "est": bool(r["est"]),
                       "req": (r["req"] or "")[:120]} for r in rows]
        finally:
            conn.close()
    except Exception as e:                                   # noqa: BLE001
        err = "读取统计失败：%s" % e
    return jsonify({"active": active, "today": today, "recent": recent,
                    "error": err, "server_time": int(time.time() * 1000)})


@bp.route("/api/ai/usage/list", methods=["GET"])
def api_ai_usage_list():
    """AI 调用统计（后台管理用）：支持关键字搜索与分页，返回 {items, total}。"""
    from ..common.paginate import paginate
    usage = _usage_all()
    rows = [{"module": m, "ok": u.get("ok", 0), "fail": u.get("fail", 0),
             "last_at": u.get("last_at", ""), "last_ms": u.get("last_ms", 0),
             "last_error": u.get("last_error", ""),
             "tokens_in": u.get("tokens_in", 0), "tokens_out": u.get("tokens_out", 0)}
            for m, u in usage.items()]
    page_items, total = paginate(rows, request)
    total_ok = sum(r["ok"] for r in rows)
    total_fail = sum(r["fail"] for r in rows)
    return jsonify({"items": page_items, "total": total,
                    "total_ok": total_ok, "total_fail": total_fail,
                    "tokens_in": sum(r["tokens_in"] for r in rows),
                    "tokens_out": sum(r["tokens_out"] for r in rows)})


@bp.route("/api/ai/usage/detail", methods=["GET"])
def api_ai_usage_detail():
    """某模块的调用明细：最近 7 天按天汇总 + 最近若干次调用记录"""
    module = str(request.args.get("module") or "")
    if module not in _SYS_MODULES:
        return jsonify({"error": "模块不存在"}), 400
    try:
        limit = min(max(int(request.args.get("limit", 50)), 1), 200)
    except (TypeError, ValueError):
        limit = 50
    days, calls, tok_in, tok_out = [], [], 0, 0
    try:
        conn = store_conn()
        try:
            rows = conn.execute(
                "SELECT day, SUM(ok) AS ok, COUNT(*) - SUM(ok) AS fail, "
                "SUM(tokens_in) AS tin, SUM(tokens_out) AS tout FROM ai_calls "
                "WHERE module=? GROUP BY day ORDER BY day DESC LIMIT 7", (module,)).fetchall()
            days = [{"day": r["day"], "ok": r["ok"] or 0, "fail": r["fail"] or 0,
                     "tokens_in": r["tin"] or 0, "tokens_out": r["tout"] or 0}
                    for r in rows][::-1]
            rows = conn.execute(
                "SELECT id, ts, ok, ms, error, model, tokens_in, tokens_out, est, req "
                "FROM ai_calls WHERE module=? ORDER BY id DESC LIMIT ?", (module, limit)).fetchall()
            # 列表里只带请求的短摘要（够一眼看出这次做了什么），完整正文点开时再取
            calls = [{"id": r["id"], "ts": r["ts"], "ok": bool(r["ok"]), "ms": r["ms"] or 0,
                      "error": r["error"] or "", "model": r["model"] or "",
                      "tokens_in": r["tokens_in"] or 0, "tokens_out": r["tokens_out"] or 0,
                      "est": bool(r["est"]), "req": (r["req"] or "")[:120]} for r in rows]
            tot = conn.execute(
                "SELECT COALESCE(SUM(tokens_in),0) AS tin, COALESCE(SUM(tokens_out),0) AS tout "
                "FROM ai_calls WHERE module=?", (module,)).fetchone()
            tok_in, tok_out = tot["tin"] or 0, tot["tout"] or 0
        finally:
            conn.close()
    except Exception as e:
        return jsonify({"error": f"读取明细失败：{e}"}), 500
    return jsonify({"module": module, "days": days, "calls": calls,
                    "tokens_in": tok_in, "tokens_out": tok_out})


@bp.route("/api/ai/usage/call", methods=["GET"])
def api_ai_usage_call():
    """单条调用详情（含请求 / 响应摘要）：明细里点某一行时按需拉取

    列表接口不返回正文，避免几十条记录一次把长文本都传下去。
    """
    try:
        cid = int(request.args.get("id", 0))
    except (TypeError, ValueError):
        cid = 0
    if not cid:
        return jsonify({"error": "缺少 id"}), 400
    try:
        conn = store_conn()
        try:
            r = conn.execute(
                "SELECT id, module, ok, ms, ts, error, model, tokens_in, tokens_out, est, "
                "req, resp FROM ai_calls WHERE id=?", (cid,)).fetchone()
        finally:
            conn.close()
    except Exception as e:
        return jsonify({"error": f"读取详情失败：{e}"}), 500
    if not r:
        return jsonify({"error": "记录不存在（可能已被清理）"}), 404
    return jsonify({"call": {
        "id": r["id"], "module": r["module"], "ok": bool(r["ok"]), "ms": r["ms"] or 0,
        "ts": r["ts"], "error": r["error"] or "", "model": r["model"] or "",
        "tokens_in": r["tokens_in"] or 0, "tokens_out": r["tokens_out"] or 0,
        "est": bool(r["est"]), "req": r["req"] or "", "resp": r["resp"] or "",
    }})


@bp.route("/api/ai/usage", methods=["DELETE"])
def api_ai_usage_clear():
    """清空调用次数统计与明细"""
    try:
        with store_tx() as conn:
            conn.execute("DELETE FROM ai_usage")
            conn.execute("DELETE FROM ai_calls")
    except Exception as e:
        return jsonify({"error": f"清空失败：{e}"}), 500
    return jsonify({"ok": True, "usage": _usage_all()})


@bp.route("/api/ai/config", methods=["POST"])
def api_ai_config_set():
    data = request.get_json(silent=True) or {}
    with _LOCK:
        cfg = _load_cfg()
        if "providers" in data:
            old_keys = {p["id"]: p["api_key"] for p in cfg["providers"]}
            incoming = data.get("providers")
            if not isinstance(incoming, list) or not incoming:
                return jsonify({"error": "providers 不能为空"}), 400
            clean, seen, incomplete = [], set(), []
            for p in incoming:
                if not isinstance(p, dict):
                    continue
                pid = str(p.get("id") or "").strip() or ("p" + str(len(clean) + 1))
                if pid in seen:
                    continue
                seen.add(pid)
                models = p.get("models") or []
                if isinstance(models, str):
                    models = [m.strip() for m in models.replace("，", ",").split(",") if m.strip()]
                models = [str(m).strip() for m in models if str(m).strip()]
                name = str(p.get("name") or "").strip() or "接口 " + str(len(clean) + 1)
                base_url = str(p.get("base_url") or "").strip()
                # 前端以 RSA 密文提交（tp1: 前缀），这里先解出明文
                key = transport.unwrap(str(p.get("api_key") or "")).strip()
                if not key:                                   # 留空 → 沿用该 id 旧 key
                    key = old_keys.get(pid, "")
                # 完全空白的卡片（刚点添加还没填）直接跳过；填了一半的才报错
                if not (name.startswith("接口 ") or name) and not (base_url or key or models):
                    continue
                if not base_url and not key and not models:
                    continue
                if not (base_url and key and models):
                    incomplete.append(name)
                    continue
                clean.append({"id": pid, "name": name, "base_url": base_url,
                              "api_key": key, "models": models})
            if incomplete:
                return jsonify({"error": "以下接口信息不完整（地址 / Key / 模型列表都必填）："
                                         + "、".join(incomplete)}), 400
            if not clean:
                return jsonify({"error": "至少需要一个完整可用的接口"}), 400
            cfg["providers"] = clean
        if "active" in data:
            a = data.get("active") or {}
            cfg["active"] = _resolve_active(cfg["providers"],
                                            {"provider": a.get("provider"), "model": a.get("model")})
        if "sys" in data:
            s = data.get("sys")
            if not isinstance(s, dict):
                return jsonify({"error": "sys 格式不正确"}), 400
            pid = str(s.get("provider") or "")
            mdl = str(s.get("model") or "")
            if pid and not any(p["id"] == pid for p in cfg["providers"]):
                return jsonify({"error": "所选的接口已不存在，请重新选择"}), 400
            if pid and mdl and not any(p["id"] == pid and mdl in p["models"] for p in cfg["providers"]):
                return jsonify({"error": "所选的模型不属于该接口，请重新选择"}), 400
            off = s.get("off")
            if not isinstance(off, list):
                off = _load_sys()["off"]        # 只改接口/模型时保留原有启停状态
            # 每个模块可单独指定接口 / 模型；没传就保留原值，传了则逐项校验后落库
            per = s.get("per_module")
            if not isinstance(per, dict):
                per = _load_sys()["per_module"]
            else:
                valid = {}
                for m, v in per.items():
                    if m not in _SYS_MODULES or not isinstance(v, dict):
                        continue
                    p2 = str(v.get("provider") or "")
                    m2 = str(v.get("model") or "")
                    if p2 and not any(p["id"] == p2 for p in cfg["providers"]):
                        continue                # 接口不存在，丢弃该项（不影响其它）
                    if p2 and m2 and not any(p["id"] == p2 and m2 in p["models"] for p in cfg["providers"]):
                        continue                # 模型不属于该接口
                    if p2 or m2:
                        valid[m] = {"provider": p2, "model": m2}
                per = valid
            _save_sys({"provider": pid, "model": mdl, "off": off, "per_module": per})
        _save_cfg(cfg)
    masked = {p["id"]: _mask_key(p["api_key"]) for p in cfg["providers"]}
    return jsonify({"ok": True, "sys": _load_sys(),          # 回传落库结果，前端据此刷新（不再“假成功”）
                    "providers": [{**p, "api_key": masked[p["id"]]} for p in cfg["providers"]],
                    "active": cfg["active"]})


def _now_zh():
    """返回中文格式的当前系统时间，注入系统提示让模型知道实时时间。"""
    try:
        wday = {"Monday": "周一", "Tuesday": "周二", "Wednesday": "周三",
                "Thursday": "周四", "Friday": "周五", "Saturday": "周六", "Sunday": "周日"}.get(
            time.strftime("%A"), "")
        return time.strftime("当前系统时间：%%Y-%%m-%%d %%H:%%M:%%S（%s）" % wday, time.localtime())
    except Exception:  # noqa: BLE001
        return ""


def _extract_text(content):
    """从消息 content（字符串或多模态数组）中提取纯文本提问。"""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "")
                        for p in content if isinstance(p, dict) and p.get("type") == "text").strip()
    return ""


def _inject_system_time(clean):
    """在消息列表开头注入当前系统时间。"""
    now = _now_zh()
    if not now:
        return
    if clean and clean[0].get("role") == "system":
        clean[0]["content"] = str(clean[0].get("content") or "") + "\n\n" + now
    else:
        clean.insert(0, {"role": "system", "content": now})


def _inject_web_search(clean):
    """针对最后一条用户消息做联网搜索，并把结果注入为 system 消息。

    返回 {"ok", "count", "error"}，供上层把「联网成功 / 失败」的实况推给前端
    （否则模型说一句“我没法联网”，用户根本分不清是没搜到还是开关没生效）。"""
    if not clean:
        return None
    last = clean[-1]
    if last.get("role") != "user":
        return None
    query = _extract_text(last.get("content"))
    if not query:
        return None
    _log.info("AI 联网搜索：query=%s", query[:120])
    ok, count, err = False, 0, ""
    try:
        results = search_web(query, max_results=5)
        good = [r for r in (results or []) if isinstance(r, dict) and not r.get("error")]
        errs = [str(r.get("error")) for r in (results or []) if isinstance(r, dict) and r.get("error")]
        ok, count = bool(good), len(good)
        if errs:
            err = "；".join(errs[:2])
        text = format_results(results, max_chars=2500)
    except Exception as e:  # noqa: BLE001
        err = str(e)
        text = "（联网搜索异常：%s）" % e
    if ok:
        head = ("[联网搜索结果]（这是刚刚实时检索到的网页摘要：涉及实时 / 事实性信息时请优先据此回答，"
                "并注明「据网络检索」；不要回答自己无法联网。）\n")
    else:
        # 没搜到就别让模型硬答，明确要求如实转述失败原因，避免编造“实时信息”
        head = ("[联网搜索结果]（本次联网检索失败：%s。请如实告诉用户「联网检索失败」并转述这个原因，"
                "不要编造结果，也不要假装查到了。）\n" % (err or "未知原因"))
    clean.insert(len(clean) - 1, {"role": "system", "content": head + text})
    return {"ok": ok, "count": count, "error": err}


# 内置 Skill 提示词：前端选择对应 id 后，会在 system 消息里追加这段说明。
_SKILL_PROMPTS = {
    "lsp-code-analysis": (
        "[当前激活技能：代码语义分析]\n"
        "当用户询问代码结构、符号定义、调用关系、类型信息时，优先引导使用 LSP/IDE 的「转到定义」「查找引用」「实现」等功能定位，"
        "避免凭空猜测文件内容。需要时建议具体的文件路径和行号范围。"
    ),
    "multi-modal": (
        "[当前激活技能：多模态内容生成]\n"
        "当用户请求生成/创建/处理图片、视频、3D 模型，或给图片/视频加特效时，给出可调用多模态生成接口（如 image_gen）的实施方案，"
        "包括 prompt 写法、尺寸/风格/数量参数与保存路径。"
    ),
    "skill-creator": (
        "[当前激活技能：Skill 创建]\n"
        "当用户想扩展助手能力、创建新 Skill 时，引导其明确触发条件、能力描述、所需工具/脚本与输入输出格式，"
        "并生成对应的 skill 定义文件（如 TOML/JSON）与示例实现。"
    ),
    "pptx": (
        "[当前激活技能：PPT 处理]\n"
        "当用户需要创建、编辑、合并、拆分、提取 PowerPoint 时，优先使用 python-pptx 库，给出完整可运行代码，并说明每页版式与占位符。"
    ),
    "pdf": (
        "[当前激活技能：PDF 处理]\n"
        "当用户需要读取、合并、拆分、旋转、加水印、OCR、填表 PDF 时，优先使用 PyPDF2/pikepdf/pdfplumber 等库，给出完整可运行代码。"
    ),
    "docx": (
        "[当前激活技能：Word 处理]\n"
        "当用户需要创建、编辑、提取 Word 文档时，优先使用 python-docx 库，给出完整可运行代码，包括段落、表格、样式与页眉页脚。"
    ),
    "xlsx": (
        "[当前激活技能：表格处理]\n"
        "当用户需要创建、编辑、公式、图表、清洗 Excel/CSV 数据时，优先使用 openpyxl/pandas 库，给出完整可运行代码与数据示例。"
    ),
}


def _inject_skill(clean, skill):
    """如果请求中指定了 skill（字符串或列表），在第一条 system 消息里追加对应提示词。"""
    if not skill:
        return
    sids = skill if isinstance(skill, list) else [skill]
    prompts = []
    for sid in sids:
        if not sid:
            continue
        prompt = _SKILL_PROMPTS.get(str(sid))
        if prompt:
            prompts.append(prompt)
    if not prompts:
        return
    if clean and clean[0].get("role") == "system":
        clean[0]["content"] = str(clean[0].get("content") or "") + "\n\n" + "\n\n".join(prompts)
    else:
        clean.insert(0, {"role": "system", "content": "\n\n".join(prompts)})


def _clean_content(c):
    """清洗消息 content：字符串直接透传；数组只保留 text / data-URL 图片部件。"""
    if isinstance(c, str):
        return c[:60000]
    if isinstance(c, list):
        parts = []
        for p in c[:12]:
            if not isinstance(p, dict):
                continue
            t = p.get("type")
            if t == "text":
                parts.append({"type": "text", "text": str(p.get("text") or "")[:60000]})
            elif t == "image_url":
                url = ""
                iu = p.get("image_url")
                if isinstance(iu, dict):
                    url = str(iu.get("url") or "")
                if url.startswith("data:image/") and len(url) <= _MAX_IMAGE_DATAURL:
                    parts.append({"type": "image_url", "image_url": {"url": url}})
            if sum(1 for x in parts if x.get("type") == "image_url") >= _MAX_IMAGE_PARTS:
                break
        return parts
    return ""


def _strip_fence(s):
    """去掉模型偶尔包裹的 ```lang ... ``` 代码围栏，便于直接落盘/替换。"""
    s = (s or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[^\n]*\n?", "", s, count=1)
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    return s


def _sse(payload: dict) -> bytes:
    return ("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8")


def _last_user_text(msgs) -> str:
    """从 messages 里反向找最后一条 user 消息的文本，用于通知模板 {query}。"""
    for m in reversed(msgs or []):
        if isinstance(m, dict) and m.get("role") == "user":
            c = m.get("content")
            if isinstance(c, str):
                return c
            if isinstance(c, list):
                parts = []
                for p in c:
                    if isinstance(p, dict) and p.get("type") == "text":
                        parts.append(str(p.get("text") or ""))
                return " ".join(parts)
    return ""


def _fire_notify_async(task: str, user_query: str, answer_text: str) -> None:
    """在独立线程里调用通知服务，避免任何异常/耗时影响 SSE 流。
    task: "chat" / "agent" 决定通知场景；服务内部会按渠道配置分发。
    """
    def _job():
        try:
            # 使用场景化默认标题；实际标题/正文会以配置文件中的模板渲染
            title = "AI 助手 · 回复完成" if task == "chat" else "AI 智能体 · 任务完成"
            # query 放在 body 前部（截断时优先保留用户任务，模型回复在后）
            q = (user_query or "").strip()
            a = (answer_text or "").strip()
            body = ("%s\n\n%s" % (q, a)).strip()
            notify_svc.notify(title=title, body=body, channel=task or "chat")
        except Exception:
            _log.exception("[notify] %s 触发通知失败", task)

    threading.Thread(target=_job, daemon=True, name="ai-notify").start()


@bp.route("/api/ai/notify", methods=["GET"])
def api_ai_notify_get():
    """读取通知配置；返回 cfg + recent(最近30条) + latest。

    支持 ?cursor=N 增量轮询（浏览器通知轮询用）：cursor 大于 0 时返回 has_new
    标记是否有更新的通知，latest 为最新一条。
    """
    after = request.args.get("cursor", 0, type=int)
    cfg = notify_svc.sanitize_notify_cfg()
    d = notify_svc.read_latest(after_cursor=after)
    # 定时任务的通知记录（source="cron"）在「定时任务通知」页签展示，这里只返回 AI 自己的
    hist = [r for r in (d.get("history") or []) if str(r.get("source") or "") != "cron"]
    return jsonify({
        "cfg": cfg,
        # 界面只展示最近 30 条，recent_total 为存储里的实际条数（供页签角标显示）
        "recent": hist[:30],
        "recent_total": len(hist),
        "latest": d.get("latest"),
        "cursor": int(d.get("cursor") or 0),
        "has_new": bool(d.get("has_new")),
    })


@bp.route("/api/ai/notify", methods=["POST"])
def api_ai_notify_set():
    """保存通知配置（部分字段可缺，其余保留）。"""
    try:
        data = (request.get_json(silent=True) or {})
        cfg = notify_svc.save_notify_cfg(data)
        return jsonify({"ok": True, "cfg": cfg})
    except Exception as e:
        _log.exception("保存通知配置失败")
        return jsonify({"error": str(e)}), 400


@bp.route("/api/ai/notify/test", methods=["POST"])
def api_ai_notify_test():
    """按通道发一条测试通知。channel: desktop / email / all"""
    body = request.get_json(silent=True) or {}
    channel = str(body.get("channel") or "all").strip().lower()
    try:
        res = notify_svc.send_test(channel)
        return jsonify(res)
    except Exception as e:
        _log.exception("发送测试通知失败")
        return jsonify({"ok": False, "error": str(e)}), 400


# ---------------------------------------------------------------- 通知渠道账号
@bp.route("/api/notify/channels", methods=["GET"])
def api_notify_channels_get():
    """全部渠道账号（一个渠道可多个账号；密钥字段脱敏）。"""
    return jsonify({
        "ok": True,
        "channels": notify_channels.sanitize_accounts(),
        "meta": {
            "names": notify_channels.CHANNEL_NAMES,
            "order": list(notify_channels.CHANNELS),
        },
    })


@bp.route("/api/notify/channels", methods=["POST"])
def api_notify_channels_save():
    """整份保存渠道账号：{channels: {email: [{id,name,cfg}...], ...}}。"""
    try:
        data = request.get_json(silent=True) or {}
        res = notify_channels.save_accounts(data)
        return jsonify({"ok": True, "channels": res})
    except Exception as e:
        _log.exception("保存通知渠道账号失败")
        return jsonify({"error": str(e)}), 400


@bp.route("/api/notify/channels/test", methods=["POST"])
def api_notify_channels_test():
    """给单个渠道账号发一条测试通知：{channel, id}。"""
    data = request.get_json(silent=True) or {}
    channel = str(data.get("channel") or "").strip().lower()
    account_id = str(data.get("id") or "").strip()
    if not channel or not account_id:
        return jsonify({"ok": False, "error": "缺少 channel / id"}), 400
    try:
        return jsonify(notify_channels.test_account(channel, account_id))
    except Exception as e:
        _log.exception("测试通知渠道账号失败")
        return jsonify({"ok": False, "error": str(e)}), 400


@bp.route("/api/ai/notify/history", methods=["GET"])
def api_ai_notify_history():
    """通知历史（AI 助手 / 智能体触发，不含定时任务 / 下载通知）：支持关键字搜索与分页。"""
    from ..common.paginate import paginate
    d = notify_svc.read_latest()
    # 排除定时任务与下载通知，各自有独立的历史 Tab
    excl = {"cron", "download"}
    hist = [r for r in (d.get("history") or []) if str(r.get("source") or "") not in excl]
    page_items, total = paginate(hist, request)
    return jsonify({"items": page_items, "total": total})


@bp.route("/api/ai/notify/history", methods=["DELETE"])
def api_ai_notify_history_clear():
    """清空通知历史。"""
    try:
        # 只清 AI 自己的记录，保留定时任务与下载通知（各自有独立历史 Tab）
        n = notify_svc.clear_recent(keep_sources=["cron", "download"])
        return jsonify({"ok": True, "cleared": n})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400


@bp.route("/api/ai/chat", methods=["POST"])
@bp.route("/api/ai/plugin", methods=["POST"])
def api_ai_chat():
    """流式对话（SSE）：{messages:[{role, content}], provider_id?, model?}

    插件宿主用独立入口 /api/ai/plugin —— 实现相同、模块不同，这样它在「设置 → 系统 AI」
    里是独立一行：单独计调用次数、单独启停、单独选模型，而不是和 AI 助手挤在一起。
    两个路径共用这个 view；顺带保留 source=plugin 的旧写法，兼容已发布的插件。
    """
    cfg = _load_cfg()
    data = request.get_json(silent=True) or {}
    msgs = data.get("messages") or []
    if not isinstance(msgs, list) or not msgs:
        return jsonify({"error": "messages 不能为空"}), 400

    is_plugin = (str(data.get("source") or "") == "plugin"
                 or request.path.endswith("/ai/plugin"))
    module = "plugin" if is_plugin else "chat"
    provider, model, err = _sys_pick(cfg, module)
    if err:
        return _sys_err_response(err, need_config=not cfg.get("providers"))
    # 请求里显式指定的接口/模型优先（AI 面板顶部的模型下拉）
    provider, model = _override_pick(cfg, provider, model, data)

    clean = [{"role": str(m.get("role") or "user")[:16], "content": _clean_content(m.get("content"))}
             for m in msgs[:40]]
    _inject_system_time(clean)                       # 自动注入当前系统时间
    web_meta = None
    if data.get("web_search"):
        web_meta = _inject_web_search(clean)         # 联网搜索并注入结果（同时拿到检索实况）
    skills = data.get("skills") or data.get("skill")            # 支持多个 skill
    _inject_skill(clean, skills)                                # 注入技能提示词
    # 「文件权限」在普通对话里同样生效：只读→读取类工具；工作区/完全→额外开放写入工具
    perm = str(data.get("perm") or "readonly")
    if perm not in ("readonly", "workspace", "full"):
        perm = "readonly"
    repo = str(data.get("repo") or "")
    root = os.path.abspath(repo) if repo and os.path.isdir(repo) else ""
    want_tools = data.get("use_tools", True) is not False
    use_file_tools = bool(root) and want_tools           # 文件类工具需要有项目根目录
    # 按需联网：只把 web_search 工具交给模型，由它自己判断要不要查（不做回复前预搜索）
    web_tool = bool(data.get("web_tool")) and want_tools
    use_tools = use_file_tools or web_tool
    image_tool = data.get("image_tool", True) is not False
    lsp_tool = data.get("lsp_tool", True) is not False
    image_model = str(data.get("image_model") or "").strip()
    n_imgs = sum(1 for m in clean for part in (m["content"] if isinstance(m["content"], list) else [])
                 if isinstance(part, dict) and part.get("type") == "image_url")
    _log.info("AI 对话：provider=%s model=%s msgs=%d images=%d web_search=%s web_tool=%s skills=%s perm=%s tools=%s",
              provider["name"], model, len(clean), n_imgs, bool(data.get("web_search")), web_tool,
              ",".join(skills) if isinstance(skills, list) else (skills or "-"), perm, use_tools)

    base = provider["base_url"].rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"

    def _chat_headers():
        return {
            "Content-Type": "application/json",
            "Authorization": "Bearer " + provider["api_key"],
            "Accept": "text/event-stream",
        }

    def _text_tool_note(perm_now, web=False, image_tool=False, lsp_tool=False, files=True):
        """接口不支持原生 tools 时，用系统提示告诉模型可用工具与文本调用格式。"""
        names = ['todo_write(todos=[{"content":"…","status":"pending|in_progress|completed"}])']
        if files:
            names = ["list_dir(path)", "read_file(path, start, end)", "search_files(pattern, path, max)"] + names
        if web:
            names.append("web_search(query, max_results)")
        if image_tool:
            names.append("generate_image(prompt, size, n)")
        if lsp_tool and files:
            names.append("code_intel(action, query, path)")
        if files and perm_now in ("workspace", "full"):
            names += ["write_file(path, content)", "edit_file(path, old_text, new_text)"]
        head = ("你可以按需读取项目文件来回答问题，不要凭空猜测，也不要让用户手动粘贴代码。"
                if files else "你可以在需要实时 / 事实性信息时调用 web_search 查询，不要编造数据。")
        return ("\n\n[可用工具] " + head + "当前项目根目录：%s\n可用工具：%s\n"
                "调用格式（严格使用工具名与参数名）：<tool_use>{\"name\":\"read_file\",\"input\":{\"path\":\"app/xxx.py\"}}</tool_use>"
                % (root or "/", "；".join(names)))
    user_query = _last_user_text(msgs)   # 通知用的用户提问
    text_parts: List[str] = []           # 闭包共享：gen() 内的 append 会实时反映到这里
    # 闭包共享：本次实际用到的模型与 token 用量（流式在末尾的 usage chunk 里返回；
    # 带工具调用时会有多轮请求，按轮累加才是这次对话的总消耗）
    usage_meta = {"model": model, "in": 0, "out": 0}

    def gen():
        from .agent import tools_for_perm, _run_tool_job, _parse_text_calls, _gate
        convo = list(clean)
        # 只有明确要（web_event=1，如桌宠对话框）才推这个事件，避免影响面板 / 插件的既有流程
        if web_meta is not None and data.get("web_event"):
            yield _sse({"type": "web", "ok": bool(web_meta.get("ok")),
                        "count": int(web_meta.get("count") or 0),
                        "error": web_meta.get("error") or ""})
        all_tools = tools_for_perm(perm, image_tool=image_tool, lsp_tool=lsp_tool) if use_tools else []
        if use_tools and not use_file_tools:                 # 只按需联网：不暴露文件类工具
            all_tools = [t for t in all_tools if t["function"]["name"] == "web_search"]
        if not data.get("web_search") and not web_tool:      # 既不开预搜索也不开按需联网 → 不给 web_search
            all_tools = [t for t in all_tools if t["function"]["name"] != "web_search"]
        tools = list(all_tools)
        offered_names = {t["function"]["name"] for t in all_tools}
        rounds = 0
        while rounds < _CHAT_MAX_ROUNDS:
            rounds += 1
            text, calls = "", {}
            attempt = 0
            while True:                                     # 限流 / 临时错误自动等待重试
                body = {"model": model, "messages": convo, "stream": True}
                if tools:
                    body["tools"] = tools
                    body["tool_choice"] = "auto"
                req = urllib.request.Request(
                    url, data=json.dumps(body).encode("utf-8"), method="POST", headers=_chat_headers())
                # ① 建立连接
                try:
                    resp = _open_stream(req, url)
                except urllib.error.HTTPError as e:
                    try:
                        detail = e.read().decode("utf-8", "replace")[:500]
                    except OSError:
                        detail = ""
                    if _is_retryable_status(e.code) and attempt < _RETRY_MAX:
                        wait = _retry_wait(attempt, e)
                        attempt += 1
                        text, calls = "", {}
                        yield _sse({"type": "retry", "attempt": attempt, "wait": round(wait, 1),
                                    "reason": "接口限流/暂不可用（HTTP %d）" % e.code})
                        time.sleep(wait)
                        continue
                    if tools:                               # 接口不认 tools：降级为纯文本 + 提示词方式
                        _log.info("AI 对话：接口不支持 tools，改用提示词模式（%s）", detail[:200])
                        tools = []
                        rounds -= 1
                        if not any("可用工具" in str(m.get("content") or "") for m in convo):
                            note = _text_tool_note(perm, bool(data.get("web_search")) or web_tool,
                                                   image_tool, lsp_tool, use_file_tools)
                            if convo and convo[0].get("role") == "system":
                                convo[0]["content"] = str(convo[0].get("content") or "") + note
                            else:
                                convo.insert(0, {"role": "system", "content": note.strip()})
                        continue
                    if _is_retryable_status(e.code):
                        yield _sse({"error": "接口返回 %s：已自动重试 %d 次仍未成功，可稍后重试；"
                                            "若为 tpm/rpm 限流，请减少附带文件/图片或缩短上下文。详情：%s"
                                            % (e.code, _RETRY_MAX, detail or e.reason)})
                    else:
                        yield _sse({"error": f"接口返回 {e.code}：{detail or e.reason}"})
                    yield b"data: [DONE]\n\n"
                    return
                except (socket.timeout, TimeoutError):
                    if attempt < _RETRY_MAX:
                        wait = _retry_wait(attempt)
                        attempt += 1
                        text, calls = "", {}
                        yield _sse({"type": "retry", "attempt": attempt, "wait": round(wait, 1),
                                    "reason": "连接接口超时"})
                        time.sleep(wait)
                        continue
                    yield _sse({"error": "连接 AI 接口超时（%d 秒）：请检查接口地址与网络" % _CONNECT_TIMEOUT})
                    yield b"data: [DONE]\n\n"
                    return
                except (urllib.error.URLError, OSError) as e:
                    if attempt < _RETRY_MAX:
                        wait = _retry_wait(attempt)
                        attempt += 1
                        text, calls = "", {}
                        yield _sse({"type": "retry", "attempt": attempt, "wait": round(wait, 1),
                                    "reason": "网络异常，重试中"})
                        time.sleep(wait)
                        continue
                    yield _sse({"error": f"无法连接 AI 接口：{e}"})
                    yield b"data: [DONE]\n\n"
                    return
                # ② 读取流
                broken = None
                try:
                    # SSE 按行迭代：上游每 flush 一行就能立刻转发，保证打字机效果
                    for raw in resp:
                        line = raw.strip()
                        if not line.startswith(b"data:"):
                            continue
                        chunk = line[5:].strip()
                        if chunk == b"[DONE]":
                            break
                        try:
                            obj = json.loads(chunk.decode("utf-8"))
                        except ValueError:
                            continue
                        if obj.get("error"):
                            emsg = str(obj["error"])
                            if _is_retryable_text(emsg):
                                broken = RuntimeError(emsg)
                                break
                            yield _sse({"error": emsg})
                            continue
                        u = obj.get("usage")
                        if isinstance(u, dict):          # 末尾的 usage chunk（此时 choices 通常为空）
                            try:
                                usage_meta["in"] += int(u.get("prompt_tokens") or 0)
                                usage_meta["out"] += int(u.get("completion_tokens") or 0)
                            except (TypeError, ValueError):
                                pass
                            # 把真实用量透传给前端（累计值）：前端据此显示精确 token，而不是按字数估算
                            # context_tokens＝本轮输入规模（即当前上下文占用），prompt_tokens 是整轮累计
                            yield _sse({"type": "usage",
                                        "usage": {"prompt_tokens": usage_meta["in"],
                                                  "completion_tokens": usage_meta["out"],
                                                  "context_tokens": int(u.get("prompt_tokens") or 0)}})
                        if obj.get("model"):
                            usage_meta["model"] = str(obj["model"])
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        delta = (choices[0] or {}).get("delta") or {}
                        piece = delta.get("content")
                        # 思考内容：DeepSeek/Qwen/GLM 用 reasoning_content，
                        # OpenAI o 系列 / 部分网关用 reasoning —— 都透传给前端实时展示
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                        if piece or reasoning:
                            yield _sse({"delta": piece or "", "reasoning": reasoning or ""})
                        if piece:
                            text += piece
                            text_parts.append(piece)   # 同步到外层，供通知使用
                        for tc in (delta.get("tool_calls") or []):
                            slot = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "args_raw": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["args_raw"] += fn["arguments"]
                except (socket.timeout, TimeoutError) as e:
                    broken = e or RuntimeError("读取超时")
                except (OSError, urllib.error.URLError) as e:
                    broken = e
                finally:
                    try:
                        resp.close()
                    except OSError:
                        pass
                if broken is not None:
                    if attempt < _RETRY_MAX:
                        wait = _retry_wait(attempt)
                        attempt += 1
                        text, calls = "", {}
                        yield _sse({"type": "retry", "attempt": attempt, "wait": round(wait, 1),
                                    "reason": "接口限流/连接中断，自动重试"})
                        time.sleep(wait)
                        continue
                    yield _sse({"error": "接口限流或连接中断，已自动重试 %d 次仍未成功：%s"
                                        % (_RETRY_MAX, broken)})
                    yield b"data: [DONE]\n\n"
                    return
                break
            # 收集本轮工具调用（原生 tool_calls 优先，其次正文里的文本格式）
            call_list = []
            for idx in sorted(calls):
                c = calls[idx]
                if not c["name"]:
                    continue
                try:
                    a = json.loads(c["args_raw"] or "{}")
                except ValueError:
                    a = {}
                if not isinstance(a, dict):
                    a = {}
                call_list.append({"id": c["id"] or ("call_%s" % idx), "name": c["name"], "args": a,
                                  "args_raw": c["args_raw"] or "{}"})
            if not call_list:
                call_list = _parse_text_calls(text)
            if not call_list:
                break                                        # 没有工具调用 → 回答结束
            convo.append({"role": "assistant", "content": text or None,
                          "tool_calls": [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": c["args_raw"]}}
                                         for c in call_list]})
            for c in call_list:
                yield _sse({"type": "step", "call_id": c["id"], "tool": c["name"], "args": c["args"]})
                tool_changes = None
                if c["name"] not in offered_names:            # 模型可能伪造了未开放的工具（如 run_command）
                    ok, summary, detail = False, "该工具在普通对话中不可用：%s" % c["name"], ""
                    model_text = "调用被拒绝：普通对话不允许使用 %s（可在智能体模式下执行命令）" % c["name"]
                else:
                    allowed, refuse, need_ask, ask_reason = _gate(perm, c["name"], c["args"], root)
                    if not allowed:
                        ok, summary, detail = False, refuse, ""
                        model_text = "调用被拒绝：%s" % refuse
                    elif need_ask:
                        ok, summary, detail = False, "该操作需要确认，普通对话不支持", ""
                        model_text = "该操作需要用户确认，请提示用户切换到智能体模式执行"
                    else:
                        undo.begin()
                        ok, summary, detail, model_text = _run_tool_job(c["name"], c["args"], root, perm,
                                                                         {"image_model": image_model})
                        tool_changes = undo.finish(root)   # 推断动作 + 生成差异，供「文件变更」模块
                yield _sse({"type": "result", "call_id": c["id"], "tool": c["name"], "ok": bool(ok),
                            "summary": summary, "detail": detail, "ms": 0,
                            "changes": (tool_changes or None)})
                if c["name"] == "todo_write" and ok:          # 任务清单：实时推给前端渲染进度
                    from .agent import _norm_todos
                    yield _sse({"type": "todos", "todos": _norm_todos(c["args"].get("todos"))})
                convo.append({"role": "tool", "tool_call_id": c["id"],
                              "content": (model_text or summary or detail or "")[:_CHAT_TOOL_CHARS]})
        yield b"data: [DONE]\n\n"

    def _gen_with_notify():
        t0 = time.time()
        stream_err = ""
        live_id = _live_begin(module, model, phase="连接模型")
        try:
            for chunk in gen():
                # 流里出现过 error 事件，即认为这次调用失败（真正成功与否只有这里看得到）
                if not stream_err and b'"error"' in (chunk or b""):
                    stream_err = "接口返回错误"
                # 实时进度：解析本段 SSE 事件，推进「生成回复 / 调用工具 / 重试」等阶段
                try:
                    txt_out = chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
                    for line in txt_out.splitlines():
                        if not line.startswith("data: "):
                            continue
                        try:
                            _live_feed(live_id, json.loads(line[6:]))
                        except (TypeError, ValueError):
                            pass
                except Exception:                          # noqa: BLE001
                    pass
                yield chunk
        except Exception as e:
            stream_err = str(e)
            raise
        finally:
            _live_end(live_id)
            if usage_meta["in"] or usage_meta["out"]:
                tin, tout, est = usage_meta["in"], usage_meta["out"], False
            else:                                    # 上游没给 usage：按字数兜底估算
                tin, tout, est = _estimate_msgs(clean), _estimate_tokens("".join(text_parts)), True
            _log_ai_call(module, not stream_err, int((time.time() - t0) * 1000), stream_err,
                         usage_meta["model"], tin, tout, est,
                         req=user_query, resp="".join(text_parts))
            reply = "".join(text_parts)
            _fire_notify_async("chat", user_query, reply)

    # 后台模式（面板对话传 bg=1）：请求立即返回 run_id，执行放后台线程，前端再连
    # /api/ai/agent/stream 接收进度 —— 刷新页面不中断，刷新后可重连回放 + 续传。
    # 插件入口与「增强提示词」等仍走原来的直连流式，行为不变。
    if data.get("bg") and not is_plugin:
        from ...services.ide import agentrun
        run_id = uuid.uuid4().hex[:12]
        _log.info("AI 对话（后台）：run=%s provider=%s model=%s", run_id, provider["name"], model)
        session_id = str(data.get("session_id") or "").strip()[:64]
        agentrun.create(run_id, {"session_id": session_id, "root": root,
                                 "user_id": getattr(config, "AUTH_USERNAME", "") or ""})

        def _bg():
            agentrun.worker(run_id, _gen_with_notify(), "对话执行失败")
            try:                               # 兜底：把最终回复写进会话历史
                agentrun.save_reply(run_id)
            except Exception as e:             # noqa: BLE001
                _log.warning("对话回复落库失败：%s", e)

        threading.Thread(target=_bg, daemon=True, name="ai-chat-" + run_id).start()
        return jsonify({"ok": True, "run_id": run_id})

    return Response(_gen_with_notify(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.route("/api/ai/changes", methods=["POST"])
def api_ai_changes():
    """查看某批改动 id 的文件变更详情（路径 / 动作 / unified 差异）。"""
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "ids 不能为空"}), 400
    repo = str(data.get("repo") or "")
    root = os.path.abspath(repo) if repo and os.path.isdir(repo) else ""
    changes = undo.describe([str(i) for i in ids][:500], root, with_diff=True)
    return jsonify({"ok": True, "changes": changes})


@bp.route("/api/ai/undo", methods=["POST"])
def api_ai_undo():
    """回撤 AI 某条回复造成的文件改动（写入 / 修改 / 新建）。"""
    data = request.get_json(silent=True) or {}
    ids = data.get("ids") or []
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "ids 不能为空"}), 400
    results = undo.restore([str(i) for i in ids][:500])
    ok = sum(1 for r in results if r.get("ok"))
    _log.info("AI 回撤：请求 %d 项，成功 %d 项", len(results), ok)
    return jsonify({"ok": True, "restored": ok, "total": len(results), "results": results})


_SUMMARY_TIMEOUT = 60
_SUMMARY_SYS = ("你是记忆压缩器。请把对话历史压缩成一份简洁的「记忆摘要」，保留：用户的目标与需求、已得出的结论、"
                "涉及的文件名与关键代码要点、尚未完成的事项。不要寒暄，直接输出摘要正文，不超过 300 字。")


@bp.route("/api/ai/summarize", methods=["POST"])
@_count_calls("summary")
def api_ai_summarize():
    """dsh 式记忆压缩：把旧对话历史（可带旧摘要增量合并）压缩成简短记忆（非流式）。"""
    cfg = _load_cfg()
    data = request.get_json(silent=True) or {}
    msgs = data.get("messages") or []
    prev = str(data.get("prev") or "")[:2000]
    if not isinstance(msgs, list) or not msgs:
        return jsonify({"error": "messages 不能为空"}), 400

    provider, model, err = _sys_pick(cfg, "summary")
    if err:
        return _sys_err_response(err, need_config=not cfg.get("providers"))
    provider, model = _override_pick(cfg, provider, model, data)

    convo = []
    for m in msgs[:80]:
        role = "用户" if str(m.get("role")) == "user" else "AI"
        convo.append(role + ": " + str(m.get("text") or m.get("content") or "")[:3000])
    content = ("[已有记忆摘要]\n" + prev + "\n\n[新增对话]\n" if prev else "") + "\n".join(convo)
    content = content[:24000]

    base = provider["base_url"].rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    payload = json.dumps({"model": model, "stream": False, "messages": [
        {"role": "system", "content": _SUMMARY_SYS}, {"role": "user", "content": content}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + provider["api_key"]})
    try:
        resp = _ai_urlopen(req, timeout=_SUMMARY_TIMEOUT)
        obj = json.loads(resp.read().decode("utf-8"))
        choices = obj.get("choices") or [{}]
        text = ((choices[0] or {}).get("message") or {}).get("content") or ""
        _log.info("AI 记忆压缩：model=%s msgs=%d 摘要=%d字", model, len(msgs), len(text))
        return jsonify({"summary": text.strip()[:2000]})
    except urllib.error.HTTPError as e:
        return jsonify({"error": f"接口返回 {e.code}"}), 502
    except (urllib.error.URLError, OSError, ValueError) as e:
        return jsonify({"error": f"压缩失败：{e}"}), 502


# ---------------------------------------------------------------- AI 自动标题
_TITLE_TIMEOUT = 30
_TITLE_SYS = ("你是对话标题生成器。根据用户的第一条问题，输出一个不超过 8 个汉字的简短标题，"
              "概括对话主题。只输出标题本身：不要引号、不要标点符号结尾、不要解释、不要换行、不要 Markdown。")

@bp.route("/api/ai/title", methods=["POST"])
@_count_calls("chat")
def api_ai_title():
    """由轻量模型根据首轮问答自动生成对话标题（非流式）。"""
    cfg = _load_cfg()
    data = request.get_json(silent=True) or {}
    msgs = data.get("messages") or []
    if not isinstance(msgs, list) or not msgs:
        return jsonify({"error": "messages 不能为空"}), 400
    provider, model, err = _sys_pick(cfg, "chat")
    if err:
        return _sys_err_response(err, need_config=not cfg.get("providers"))
    provider, model = _override_pick(cfg, provider, model, data)

    convo = []
    for m in msgs[:6]:
        role = "用户" if str(m.get("role")) == "user" else "AI"
        convo.append(role + "：" + str(m.get("text") or m.get("content") or "")[:1500])
    content = "\n".join(convo)[:6000]

    base = provider["base_url"].rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    payload = json.dumps({"model": model, "stream": False, "messages": [
        {"role": "system", "content": _TITLE_SYS},
        {"role": "user", "content": content}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + provider["api_key"]})
    try:
        resp = _ai_urlopen(req, timeout=_TITLE_TIMEOUT)
        obj = json.loads(resp.read().decode("utf-8"))
        choices = obj.get("choices") or [{}]
        text = ((choices[0] or {}).get("message") or {}).get("content") or ""
        title = re.sub(r"\s+", " ", text.strip().strip('"').strip()).strip()
        return jsonify({"title": title[:24]})
    except urllib.error.HTTPError as e:
        return jsonify({"error": f"接口返回 {e.code}"}), 502
    except (urllib.error.URLError, OSError, ValueError) as e:
        return jsonify({"error": f"生成标题失败：{e}"}), 502


# ---------------------------------------------------------------- 内联对话（编辑器 / 终端）
_INLINE_TIMEOUT = 60
_INLINE_SYS_EDIT = (
    "你是代码编辑助手。用户会给你一段选中代码（可能为空，表示在光标处生成）和一句自然语言指令。"
    "请直接输出「修改后的完整代码」，用于替换原选中内容；不要任何解释、不要 Markdown 代码围栏、"
    "不要重复指令。只输出替换后的代码本身。")
_INLINE_SYS_TERM = (
    "你是终端命令助手。用户用自然语言描述想在终端执行的操作。请只输出一条可执行的 Shell 命令"
    "（不要解释、不要 Markdown 围栏、不要分号串联多条命令）。如有歧义，选择最常见、最安全的实现。")

@bp.route("/api/ai/inline", methods=["POST"])
@_count_calls("chat")
def api_ai_inline():
    """内联对话：根据指令生成「代码（编辑模式）」或「一条 Shell 命令（终端模式）」（非流式）。"""
    cfg = _load_cfg()
    data = request.get_json(silent=True) or {}
    instruction = str(data.get("instruction") or "").strip()
    if not instruction:
        return jsonify({"error": "instruction 不能为空"}), 400
    mode = str(data.get("mode") or "edit")
    provider, model, err = _sys_pick(cfg, "chat")
    if err:
        return _sys_err_response(err, need_config=not cfg.get("providers"))
    provider, model = _override_pick(cfg, provider, model, data)

    if mode == "terminal":
        sys_prompt = _INLINE_SYS_TERM
        user_content = "操作目录：" + str(data.get("cwd") or "") + "\n需求：" + instruction
    else:
        sys_prompt = _INLINE_SYS_EDIT
        code = str(data.get("code") or "")
        lang = str(data.get("language") or "")
        user_content = (("语言：" + lang + "\n") if lang else "") + \
                       "指令：" + instruction + "\n\n" + \
                       ("原代码：\n" + code if code else "（无选中代码，请在合适位置生成）")
    user_content = user_content[:20000]

    base = provider["base_url"].rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    payload = json.dumps({"model": model, "stream": False, "messages": [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_content}]}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + provider["api_key"]})
    try:
        resp = _ai_urlopen(req, timeout=_INLINE_TIMEOUT)
        obj = json.loads(resp.read().decode("utf-8"))
        choices = obj.get("choices") or [{}]
        text = ((choices[0] or {}).get("message") or {}).get("content") or ""
        return jsonify({"mode": mode, "text": _strip_fence(text)})
    except urllib.error.HTTPError as e:
        return jsonify({"error": f"接口返回 {e.code}"}), 502
    except (urllib.error.URLError, OSError, ValueError) as e:
        return jsonify({"error": f"生成失败：{e}"}), 502


# ---------------------------------------------------------------- Git 提交信息生成
_COMMIT_TIMEOUT = 60                  # 生成提交信息的接口超时（秒）
_COMMIT_MAX_NOTES = 3000              # 发给模型的「改动摘要」字符上限（不含任何代码）
_COMMIT_MAX_LINE = 20                 # 生成的说明（不含图标）不超过 20 个中文字符
# 注意：这里刻意不传 max_tokens —— 思考型模型会把额度全花在推理上，
# 导致 content 为空（表现为「模型没有返回内容」）。正文长度靠提示词 + 下面硬截断保证。
_COMMIT_SYS = (
    "你是 Git 提交信息生成器。用户只给你「变更文件清单」和「改动处的中文注释」，"
    "不会给你代码，请据此概括这次改动：\n"
    "1. 只输出一行，格式为「图标 空格 说明」，说明部分不超过 20 个汉字；\n"
    "2. 图标只用一个，按改动性质选：新增功能 ✨、修复缺陷 🐛、性能/提速 ⚡、重构 ♻️、"
    "文档 📝、测试 🧪、配置或依赖 🔧、界面样式 💄\n"
    "3. 说明用「动词 + 对象」，例如「✨ 新增提交信息生成接口」「⚡ 智能体并行提速」；\n"
    "4. 不要标点结尾、不要引号、不要换行、不要代码块、不要额外解释；\n"
    "5. 信息不足时按文件名和注释合理推断，不要编造无关内容。")
_COMMIT_MAX_LINE_EN = 60              # 英文说明较长，放宽到 60 个字符
_COMMIT_SYS_EN = (
    "You are a Git commit message generator. The user only gives you the changed-file list and the "
    "Chinese comments near the changes (no code). Summarize the change as:\n"
    "1. Output exactly one line in the form \"<icon> <summary>\", where the summary is at most 60 characters;\n"
    "2. Use exactly one icon by nature: feature ✨, bugfix 🐛, performance ⚡, refactor ♻️, "
    "docs 📝, tests 🧪, config or dependencies 🔧, UI style 💄;\n"
    "3. Write the summary as \"verb + object\", e.g. \"✨ add commit-message endpoint\";\n"
    "4. No trailing punctuation, no quotes, no line breaks, no code fences, no extra explanation;\n"
    "5. If information is insufficient, infer reasonably from file names and comments; do not invent unrelated content.")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_COMMENT_PATTERNS = (
    re.compile(r"<!--(.*?)-->"),          # HTML / Vue
    re.compile(r"/\*(.*?)\*/"),           # C 风格块注释
    re.compile(r"//\s?(.*)$"),            # // 行注释
    re.compile(r"#\s?(.*)$"),             # Python / Shell / YAML / TOML
    re.compile(r"^\s*\*+\s?(.*)$"),       # 块注释续行
)
_TRIM_CHARS = "。.!！?？；;，,、\"'“”"
_MSG_TRIM = "。.!！?？；;，,、\"'“”「」『』"          # 最终提交说明额外去掉书名号/引号
_DECOR_RE = re.compile(r"^(?:[=\-*_#~+·•\s]+)|(?:[=\-*_#~+·•\s]+)$")


def _tidy_note(seg):
    """去掉分隔线装饰、首尾标点；剩余不足 2 字或没有中文则丢弃。"""
    seg = _DECOR_RE.sub("", re.sub(r"\s+", " ", seg or "").strip())
    seg = seg.strip(_TRIM_CHARS + " ")
    if len(seg) < 2 or not _CJK_RE.search(seg):
        return ""
    return seg[:60]


def _line_notes(text):
    """从一行源码里取出中文说明（注释优先，其次中文提示语）。取不到返回空串。"""
    t = (text or "").strip()
    if not t or not _CJK_RE.search(t):
        return ""
    for rx in _COMMENT_PATTERNS:
        m = rx.search(t)
        if m and _CJK_RE.search(m.group(1) or ""):
            seg = _tidy_note(m.group(1))
            if seg:
                return seg
    first = _CJK_RE.search(t).start()                    # 无注释：取这一行里的中文片段
    last = max(m.end() for m in _CJK_RE.finditer(t))
    return _tidy_note(t[first:last])


def _notes_from_diff(diff):
    """从 diff 里只提取「改动处的中文注释」，按文件分组（不保留任何代码）。"""
    added, removed = {}, {}
    cur = ""
    for raw in (diff or "").split("\n"):
        if raw.startswith("+++ "):
            p = raw[4:].strip()
            cur = p[2:] if p.startswith("b/") else p
            continue
        if raw[:1] not in ("+", "-") or raw.startswith(("+++", "---")):
            continue
        note = _line_notes(raw[1:])
        if not note or not cur:
            continue
        if raw[0] == "+":
            lst = added.setdefault(cur, [])
            if note not in lst and len(lst) < 8:
                lst.append(note)
        else:
            lst = removed.setdefault(cur, [])
            if note not in lst and len(lst) < 8:
                lst.append(note)
    out = {}
    for f in list(added) + [f for f in removed if f not in added]:
        out[f] = added.get(f) or removed.get(f) or []     # 优先新增行的注释
    return {f: v for f, v in out.items() if v}


def _git_run(cwd, args, timeout=20):
    """执行 git 命令，返回 (stdout, error)。"""
    exe = shutil.which("git")
    if not exe:
        return "", "未找到 git 命令，请先安装 Git"
    try:
        p = subprocess.run([exe, "-c", "safe.directory=*", "-c", "core.quotepath=false"] + args,
                           cwd=cwd, capture_output=True,
                           text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return "", "git 命令执行超时"
    except OSError as e:
        return "", "git 执行失败：%s" % e
    if p.returncode != 0:
        return "", (p.stderr or "").strip() or ("退出码 %d" % p.returncode)
    return p.stdout or "", ""


def _git_root(path):
    """返回仓库根目录（cwd 用），失败时返回错误文本。"""
    out, err = _git_run(path, ["rev-parse", "--show-toplevel"])
    if err:
        low = err.lower()
        if "not a git repository" in low or "不是 git 仓库" in err:
            return None, "该目录不是 Git 仓库（可先在「源代码管理」面板初始化仓库）"
        return None, err
    root = (out or "").strip()
    return (root, None) if root else (None, "该目录不是 Git 仓库")


def _collect_changes(root):
    """收集「改动摘要」：变更文件清单 + 改动处的中文注释。

    刻意**不上传代码/diff 全文**：请求体只有几百字，接口首字延迟和成本都低很多；
    注释里已经写清「改了什么」，足以生成一句 20 字以内的提交说明。"""
    staged_diff, err = _git_run(root, ["diff", "--cached", "--no-color", "-U0"])
    if err:
        return None, "读取暂存区差异失败：" + err
    work_diff, _ = _git_run(root, ["diff", "--no-color", "-U0"])
    status, _ = _git_run(root, ["status", "--porcelain=v1", "--untracked-files=all"])
    branch, _ = _git_run(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    untracked, _ = _git_run(root, ["ls-files", "--others", "--exclude-standard"])
    staged_diff, work_diff = staged_diff.strip(), work_diff.strip()
    lines = [ln for ln in (status or "").split("\n") if ln.strip()]
    new_files = [x.strip() for x in (untracked or "").split("\n") if x.strip()]
    notes = _notes_from_diff(staged_diff or work_diff)
    parts = ["【变更文件】"] + ["  " + ln[:160] for ln in lines[:60]]
    if new_files:
        parts += ["【新增未跟踪文件】"] + ["  " + x for x in new_files[:40]]
    if notes:
        parts += ["", "【改动处的中文注释（按文件）】"]
        for f, lst in list(notes.items())[:30]:
            parts.append(f + ":")
            parts += ["  - " + n for n in lst]
    else:
        parts += ["", "（改动处没有中文注释，请仅根据文件名与状态推断）"]
    body = "\n".join(parts).strip()
    if len(body) > _COMMIT_MAX_NOTES:
        body = body[:_COMMIT_MAX_NOTES] + "\n…（已截断）"
    return {"body": body, "branch": (branch or "").strip(), "staged": bool(staged_diff),
            "files": len(lines)}, None


_ICON_ONLY = "[\u2190-\u2BFF\u2600-\u27BF\uFE0F\u200D\U0001F000-\U0001FAFF]"


def _pick_content(choice):
    """兼容各家返回形态：content 字符串 / content 数组（[{type,text}]）/ completion 的 text。"""
    msg = (choice or {}).get("message") or {}
    c = msg.get("content")
    if isinstance(c, list):
        c = "".join(str(p.get("text") or "") for p in c if isinstance(p, dict))
    if not c:
        c = (choice or {}).get("text") or ""
    return c or ""


def _commit_call(url, api_key, model, messages, stream):
    """调用模型生成提交说明；返回 (文本, choice, 错误)。流式与非流式两种返回都能解析。"""
    payload = json.dumps({"model": model, "stream": bool(stream), "temperature": 0.2,
                          "messages": messages}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + api_key})
    try:
        resp = _ai_urlopen(req, timeout=_COMMIT_TIMEOUT)
    except urllib.error.HTTPError as e:
        try:
            detail = e.read().decode("utf-8", "replace")[:200]
        except OSError:
            detail = ""
        return "", None, "接口返回 %s：%s" % (e.code, detail or e.reason)
    except (urllib.error.URLError, OSError) as e:
        return "", None, "无法连接 AI 接口：%s" % e
    try:
        if not stream:
            obj = json.loads(resp.read().decode("utf-8"))
            choice = (obj.get("choices") or [{}])[0] or {}
            return _pick_content(choice), choice, ""
        text = ""
        for raw in resp:                                  # 流式：把增量拼起来
            line = raw.strip()
            if not line.startswith(b"data:"):
                continue
            body = line[5:].strip()
            if body == b"[DONE]":
                break
            try:
                obj = json.loads(body.decode("utf-8"))
            except ValueError:
                continue
            ch = (obj.get("choices") or [{}])[0] or {}
            piece = (ch.get("delta") or {}).get("content") or ""
            if piece:
                text += piece
        return text, None, ""
    except (OSError, urllib.error.URLError, ValueError) as e:
        return "", None, "读取返回失败：%s" % e
    finally:
        try:
            resp.close()
        except OSError:
            pass


def _clean_message(text, limit=_COMMIT_MAX_LINE):
    """取第一行、去掉围栏/引号/结尾标点；保留开头的图标，说明部分硬性限制在 20 个字以内。"""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", t)
    t = re.sub(r"\n?```\s*$", "", t).strip()
    t = re.split(r"[\r\n]+", t)[0].strip()               # 说明只保留一行
    if len(t) >= 2 and t[0] == t[-1] and t[0] in _MSG_TRIM:
        t = t[1:-1].strip()
    t = t.lstrip("#-*·• \t").strip()
    m = re.match("^(" + _ICON_ONLY + r"+[\s:：\-]*)(.*)$", t)     # 开头的图标单独取出
    icon, rest = (m.group(1).strip(), m.group(2).strip()) if m else ("", t)
    rest = rest.strip(_MSG_TRIM + " ")
    if len(rest) > limit:
        head = rest[:limit]
        cut = max(head.rfind(p) for p in "，,、；; ")
        if cut >= limit // 2:                            # 尽量不在词中间截断
            head = head[:cut]
        rest = head.strip(_MSG_TRIM + " ")
    if not rest:
        return ""
    return (icon + " " + rest).strip() if icon else rest


@bp.route("/api/ai/commit-message", methods=["POST"])
@_count_calls("commit")
def api_ai_commit_message():
    """根据当前改动生成 Git 提交信息（非流式）。{repo} → {message, model, files}"""
    cfg = _load_cfg()
    data = request.get_json(silent=True) or {}
    provider, model, err = _sys_pick(cfg, "commit")
    if err:
        return _sys_err_response(err, need_config=not cfg.get("providers"))
    repo = str(data.get("repo") or "").strip()
    if not repo or not os.path.isdir(repo):
        return jsonify({"error": "项目目录不存在，请先打开一个项目"}), 400
    root, err = _git_root(repo)
    if err:
        return jsonify({"error": err}), 400

    info, err = _collect_changes(root)
    if err:
        return jsonify({"error": err}), 500
    if not info["body"]:
        return jsonify({"error": "没有检测到任何改动（暂存区与工作区都是空的）"}), 400

    provider, model = _override_pick(cfg, provider, model, data)

    # 提交消息语言（来自「设置 → 对话 → 提交消息语言」）：en → 英文，其余按中文
    lang = str(data.get("lang") or "zh").strip().lower()
    en = lang.startswith("en")
    commit_sys = _COMMIT_SYS_EN if en else _COMMIT_SYS
    commit_limit = _COMMIT_MAX_LINE_EN if en else _COMMIT_MAX_LINE

    head = "[当前分支] " + (info["branch"] or "-") + "\n[变更文件数] %d\n\n" % info["files"]
    base = provider["base_url"].rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    messages = [{"role": "system", "content": commit_sys},
                {"role": "user", "content": (head + info["body"])[:_COMMIT_MAX_NOTES]}]
    text, choice, err = _commit_call(url, provider["api_key"], model, messages, False)
    if err:
        return jsonify({"error": err}), 502
    msg = _clean_message(text, commit_limit)
    if not msg:                                    # 部分接口/模型非流式下返回空：改用流式再试一次
        _log.info("AI 提交信息：非流式返回为空，改用流式重试")
        text, _choice2, err2 = _commit_call(url, provider["api_key"], model, messages, True)
        msg = _clean_message(text, commit_limit)
        if not msg and err2:
            return jsonify({"error": err2}), 502
    if not msg:
        reason = str((choice or {}).get("finish_reason") or "")
        thinking = bool(((choice or {}).get("message") or {}).get("reasoning_content"))
        hint = ("：模型只输出了思考过程，请换个模型（或关闭深度思考）后重试" if thinking else
                ("（finish_reason=%s）" % reason if reason else "，请重试或换个模型"))
        return jsonify({"error": "模型没有返回可用内容" + hint}), 502
    _log.info("AI 提交信息：model=%s files=%d 结果=%s", model, info["files"], msg)
    return jsonify({"message": msg, "model": model, "files": info["files"],
                    "staged": info["staged"], "branch": info["branch"]})


@bp.route("/api/ai/models", methods=["POST"])
@_count_calls("models")
def api_ai_models():
    """从 OpenAI 兼容接口拉取可用模型列表（GET /models），供设置页勾选。"""
    cfg = _load_cfg()
    if _sys_disabled(cfg, "models"):
        return jsonify({"error": "「拉取模型列表」已在「设置 → 系统 AI」中关闭"}), 400
    data = request.get_json(silent=True) or {}
    base = str(data.get("base_url") or "").strip().rstrip("/")
    key = str(data.get("api_key") or "")
    pid = str(data.get("provider_id") or "")
    if not base:
        return jsonify({"error": "请先填写接口地址"}), 400
    if not key:                                   # key 留空 → 沿用已保存的
        provider = next((p for p in cfg["providers"] if p["id"] == pid), None)
        key = (provider or {}).get("api_key", "")
    url = base + "/models"
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = _ai_urlopen(req, timeout=30)
        obj = json.loads(resp.read().decode("utf-8"))
        items = obj.get("data") if isinstance(obj, dict) else obj if isinstance(obj, list) else None
        ids = []
        for it in items or []:
            mid = (it.get("id") or it.get("name") or "") if isinstance(it, dict) else str(it)
            if mid and mid not in ids:
                ids.append(mid)
        _log.info("AI 模型列表：base=%s 获取到 %d 个模型", base, len(ids))
        return jsonify({"models": ids[:200]})
    except urllib.error.HTTPError as e:
        return jsonify({"error": f"接口返回 {e.code}（可能不支持 /models，请手动填写）"}), 502
    except (urllib.error.URLError, OSError, ValueError) as e:
        return jsonify({"error": f"获取失败：{e}"}), 502
