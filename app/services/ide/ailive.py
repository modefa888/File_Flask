# -*- coding: utf-8 -*-
"""AI 调用「实时进度」内存注册表。

记录当前正在进行的 AI 调用（模块、模型、所处阶段、已输出字数、工具调用次数），
供「设置 → 系统 AI → AI 使用实时进度」轮询展示。调用结束即移除，
最终结果 / token 用量的持久化仍由 ai.py 的 _log_ai_call 写库。

纯内存、线程安全：begin 返回调用 id，update/feed 更新阶段，end 移除。
"""
import threading
import time

_LOCK = threading.Lock()
_ACTIVE = {}
_SEQ = [0]
_MAX_ACTIVE = 200          # 防御：异常情况下不会无限累积


def begin(module, model="", phase="准备请求", detail=""):
    """登记一次正在进行的 AI 调用，返回调用 id（字符串）。"""
    if not module:
        return ""
    with _LOCK:
        if len(_ACTIVE) >= _MAX_ACTIVE:
            # 超过上限：丢掉最早登记的（正常不会发生，防止泄漏）
            oldest = min(_ACTIVE, key=lambda k: _ACTIVE[k].get("started", 0))
            _ACTIVE.pop(oldest, None)
        _SEQ[0] += 1
        cid = "live%d" % _SEQ[0]
        now = time.time()
        _ACTIVE[cid] = {
            "id": cid, "module": str(module), "model": str(model or ""),
            "phase": str(phase or ""), "detail": str(detail or "")[:200],
            "started": now, "updated": now,
            "chars": 0, "tools": 0, "chunks": 0,
        }
        return cid


def update(cid, **kw):
    """更新活跃调用的字段（phase / detail / model / chars / tools 等）。"""
    if not cid:
        return
    with _LOCK:
        st = _ACTIVE.get(cid)
        if not st:
            return
        for k in ("phase", "detail", "model"):
            if k in kw and kw[k] is not None:
                st[k] = str(kw[k])[:200]
        for k in ("chars", "tools", "chunks"):
            if k in kw:
                try:
                    st[k] = int(kw[k] or 0)
                except (TypeError, ValueError):
                    pass
        st["updated"] = time.time()


def end(cid, error=""):
    """调用结束：从活跃列表移除。"""
    if not cid:
        return
    with _LOCK:
        _ACTIVE.pop(cid, None)


def feed(cid, ev):
    """吃一条 SSE 事件对象，自动推进阶段 / 输出字数 / 工具次数。

    同时兼容两种对话事件：Agent 的 {"type":"delta","text":...} 与普通对话的
    {"delta":..., "reasoning":...}；step / result / retry / ask / error 用于阶段提示。
    """
    if not cid or not isinstance(ev, dict):
        return
    t = str(ev.get("type") or "")
    now = time.time()
    with _LOCK:
        st = _ACTIVE.get(cid)
        if not st:
            return
        if t == "delta":
            piece = str(ev.get("text") or "")
            st["chars"] += len(piece)
            st["phase"] = "生成回复"
        elif "delta" in ev or "reasoning" in ev:
            piece = str(ev.get("delta") or "")
            think = str(ev.get("reasoning") or "")
            st["chars"] += len(piece)
            st["phase"] = "生成回复" if (piece or st["chars"]) else ("深度思考中" if think else "等待模型输出")
            if think and not piece:
                st["phase"] = "深度思考中"
        elif t == "step":
            st["tools"] += 1
            name = str(ev.get("tool") or "工具")
            st["phase"] = "调用工具：" + name
        elif t == "result":
            st["phase"] = "处理工具结果"
            if ev.get("summary"):
                st["detail"] = str(ev.get("summary"))[:200]
        elif t == "retry":
            st["phase"] = "接口重试中（第 %s 次）" % (ev.get("attempt") or 1)
            if ev.get("reason"):
                st["detail"] = str(ev.get("reason"))[:200]
        elif t == "ask":
            st["phase"] = "等待确认：" + str(ev.get("tool") or "工具")
        elif t == "todos":
            st["phase"] = "更新任务清单"
        elif t == "subagent":
            st["phase"] = "子任务执行中"
        elif ev.get("error") or t == "error":
            st["phase"] = "出错"
            st["detail"] = str(ev.get("error") or "AI 调用失败")[:200]
        else:
            return
        st["updated"] = now


def snapshot():
    """当前所有活跃调用（按开始时间升序），附带已运行毫秒数。"""
    now = time.time()
    out = []
    with _LOCK:
        items = list(_ACTIVE.values())
    for st in items:
        out.append({
            "id": st["id"], "module": st["module"], "model": st["model"],
            "phase": st["phase"], "detail": st["detail"],
            "chars": st["chars"], "tools": st["tools"], "chunks": st["chunks"],
            "started_ms": int(st["started"] * 1000),
            "elapsed_ms": int(max(0.0, now - st["started"]) * 1000),
        })
    out.sort(key=lambda x: x["started_ms"])
    return out


def tracked(module):
    """端点装饰器：同步的非流式 AI 接口在执行期间登记为「运行中」。

    只记录运行中状态（开始时间 / 模块 / 模型）；成功失败与 token 由各接口
    原有的 _log_ai_call 落库，这里只负责让实时进度面板能看到它正在跑。
    """
    def deco(fn):
        import functools

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            model = ""
            try:
                from ...routes.ide.ai import _load_cfg, _sys_pick      # 延迟导入，避免循环依赖
                model = _sys_pick(_load_cfg(), module)[1] or ""
            except Exception:                                          # noqa: BLE001
                model = ""
            cid = begin(module, model, phase="请求模型")
            try:
                return fn(*args, **kwargs)
            finally:
                end(cid)
        return wrapper
    return deco
