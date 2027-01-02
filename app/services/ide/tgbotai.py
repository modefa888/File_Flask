"""TG Bot「AI 一句话生成机器人」：把自然语言需求翻译成可视化节点图。

流程与「定时任务一键生成」一致：
1. 用系统 AI（模块 tgbotgen，可在 设置 → 系统 AI 中单独指定接口 / 模型或停用）；
2. 把 NODE_CATALOG 节点目录压缩成提示词，要求模型只返回 JSON；
3. 服务端严格清洗：丢弃未知节点 / 非法连线、补齐默认参数、过滤未知字段、
   自动分层排版（忽略循环回边），再交给 tb._clean_graph 二次规范化。

模型只负责「设计画布」，所有节点类型 / 参数键都必须落在卡片目录里，避免生成
引擎不认识的内容；失败时抛 AiError，由路由转成 JSON 错误响应。
"""
import json
import re
import time
import urllib.error
import urllib.request

from ...log import get_logger
from . import tgbot as tb

_log = get_logger()

_MODULE = "tgbotgen"
_MAX_NODES = 40
_COL_W = 310
_ROW_GAP = 42
_BI_BASE = 148.0
_MAX_IMAGES = 6
_MAX_IMAGE_DATAURL = 9_000_000
_IMAGE_MIME_RE = re.compile(r"^data:image/(?:png|jpe?g|gif|webp);base64,", re.I)
_IMAGE_B64_RE = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")


class AiError(RuntimeError):
    """AI 生成失败（消息可直接展示给用户）。"""

    def __init__(self, message, disabled=False, need_config=False):
        super().__init__(str(message))
        self.disabled = bool(disabled)
        self.need_config = bool(need_config)


_GEN_SYSTEM_BASE = """你是「Telegram Bot 可视化流程编排专家」。用户用自然语言描述想要的机器人功能，
你要把它设计成 node graph（节点 + 连线），由本系统的引擎直接执行。

只输出一个 JSON 对象，不要 markdown 代码块、不要任何解释文字。格式：
{
  "name": "机器人名称（不超过 16 字）",
  "bot_type": "command | keyboard | echo | ai | notify | group | flow",
  "description": "一句话说明这个机器人做什么",
  "summary": "中文设计说明（2-3 句，讲清入口命令 / 按钮 / 主要分支）",
  "nodes": [
    {"id": "n1", "type": "trigger.command", "label": "命令 · /start", "params": {"command": "/start"}}
  ],
  "edges": [
    {"from": "n1", "to": "n2", "branch": ""}
  ]
}

硬性规则：
1. 节点 type 必须严格来自下面的「卡片目录」，禁止发明新类型；params 只能用该卡片列出的字段键。
2. id 用英文字母 / 数字 / 下划线（如 n1、cmd_start），全图唯一；edges 的 from/to 必须存在。
3. branch 规则：普通连线填空字符串 ""；logic.condition 与 logic.loop 用 "yes" / "no"：
   - logic.condition：yes=条件成立分支，no=条件不成立分支；
   - logic.loop：yes=循环体（循环体链路最后必须连回该循环节点输入端口），no=循环结束后的后续流程。
   无分支的卡片不需要写 branch。
4. 至少有一个触发器节点（trigger.*）；每条链路都要从触发器出发、最终走到动作节点；
   循环体、按钮回调要有闭环（按钮菜单的每个按钮都要有对应的 trigger.callback 接住）。
5. 按钮格式：keyboard / buttons 每行一个按钮，写作「显示文字:回调数据」，同一行多个按钮用逗号分隔；
   回调数据建议用前缀形式（如 help:xx），配套 trigger.callback 的 callback 写 "help:" 且 mode 写 "starts"，
   动作里可用 {{cb_p1}} 取冒号后的参数。
6. 模板变量：收到消息用 {{text}} / {{first_name}} / {{username}} / {{chat_id}} / {{user_id}}；
   命令参数用 {{args}}；按钮回调原始数据用 {{callback}}，前缀后的参数用 {{cb_p1}}；自定义变量用 {{vars.名称}}（配合 logic.setvar）。
7. 设计要实用、克制：通常 4~15 个节点；label 用简短中文（不超过 16 字），不要把所有卡片都堆上。
8. 坐标 x / y 可省略，服务端会自动按流程从左到右分层排版。

"""

_GROUP_TITLE = {"trigger": "触发器", "logic": "逻辑控制", "action": "动作与消息"}


def _field_brief(f):
    k = str(f.get("key") or "")
    label = str(f.get("label") or k)
    typ = str(f.get("type") or "text")
    opts = f.get("options")
    if typ == "select" and isinstance(opts, list) and opts:
        shown = "|".join(str(o)[:14] for o in opts[:14])
        return "%s(%s)=[%s]" % (k, label, shown)
    s = "%s(%s)" % (k, label)
    ph = str(f.get("placeholder") or "").strip()
    if ph:
        s += " 例:" + ph[:28]
    return s


def _catalog_text():
    """把 NODE_CATALOG 压缩成提示词里的卡片目录（按分组列出）。"""
    lines = []
    for grp in ("trigger", "logic", "action"):
        items = [n for n in tb.NODE_CATALOG if (n.get("group") or "") == grp]
        if not items:
            continue
        lines.append("### %s" % _GROUP_TITLE.get(grp, grp))
        for n in items:
            desc = str(n.get("desc") or "").replace("\n", " ").strip()[:70]
            line = "- %s %s：%s" % (n.get("type"), n.get("name"), desc)
            fields = n.get("fields") or []
            if fields:
                line += "\n    字段: " + "; ".join(_field_brief(f) for f in fields)
            lines.append(line)
    return "\n".join(lines)


_CATALOG_CACHE = None


def _system_prompt():
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None:
        _CATALOG_CACHE = _GEN_SYSTEM_BASE + "卡片目录：\n" + _catalog_text()
    return _CATALOG_CACHE


def _user_prompt(desc, bot_name=""):
    return "需求：%s\n机器人名称（可选，留空由你起名）：%s\n现在时间：%s" % (
        desc, bot_name or "（未指定）", time.strftime("%Y-%m-%d %H:%M"))


def _parse_json_obj(text):
    """从模型回复里取出第一个可用 JSON 对象；容忍 ```json 包裹与前后说明文字。"""
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"^```[A-Za-z]*\s*", "", s)
    s = re.sub(r"\s*```$", "", s).strip()
    cands = [s]
    i, j = s.find("{"), s.rfind("}")
    if 0 <= i < j:
        cands.append(s[i:j + 1])
    for c in cands:
        try:
            d = json.loads(c)
        except Exception:                           # noqa: BLE001
            continue
        if isinstance(d, dict):
            return d
    return None


def _clean_images(images):
    """清洗图片 dataURL 列表：只保留合法 PNG/JPEG/GIF/WEBP，限数量与大小。"""
    if not isinstance(images, (list, tuple)):
        return []
    out = []
    for u in images:
        if len(out) >= _MAX_IMAGES:
            break
        if not isinstance(u, str):
            continue
        s = u.strip()
        if len(s) > _MAX_IMAGE_DATAURL or not _IMAGE_MIME_RE.match(s):
            continue
        b64 = s.split(",", 1)[1]
        if len(b64) < 32 or not _IMAGE_B64_RE.match(b64):
            continue
        out.append(s)
    return out


def _multimodal_content(user_text, images):
    """无图片时保持纯字符串；有图片时按 OpenAI 多模态格式组装 content 数组。"""
    if not images:
        return user_text
    parts = [{"type": "text", "text": user_text}]
    for u in images:
        parts.append({"type": "image_url", "image_url": {"url": u}})
    return parts


def _call_ai(sys_prompt, user_text, timeout=150, images=None):
    """调用系统 AI（模块 tgbotgen），返回 (text, model, elapsed_ms)。测试可 monkeypatch。"""
    from ...routes.ide.ai import (_brief, _estimate_msgs, _estimate_tokens, _load_cfg,
                                  _log_ai_call, _preflight, _sys_pick)
    cfg = _load_cfg()
    provider, model, err = _sys_pick(cfg, _MODULE)
    if err:
        raise AiError(err,
                      disabled="已在「设置 → 系统 AI」中关闭" in str(err),
                      need_config=not cfg.get("providers"))
    base = str(provider.get("base_url") or "").rstrip("/")
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    imgs = _clean_images(images)
    msgs = [{"role": "system", "content": sys_prompt},
            {"role": "user", "content": _multimodal_content(user_text, imgs)}]
    payload = json.dumps({"model": model, "stream": False, "temperature": 0.3,
                          "messages": msgs}).encode("utf-8")
    t0 = time.time()
    tin = tout = 0
    est = False
    text = ""

    def _fail(msg, raw=""):
        if imgs and re.search(r"不支持|not\s+support|vision|multimodal|image.*(?:unsupported|disabled)", str(msg), re.I):
            msg = str(msg) + "（当前模型可能不支持图片输入，可在「设置 → 系统 AI」换用视觉模型）"
        _log_ai_call(_MODULE, False, int((time.time() - t0) * 1000), msg, model, tin, tout,
                     est, req=_brief(user_text), resp=_brief(raw))
        return AiError(msg)

    try:
        req = urllib.request.Request(url, data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + str(provider.get("api_key") or "")})
        _preflight(url, 8)
        resp = urllib.request.urlopen(req, timeout=timeout)
        obj = json.loads(resp.read().decode("utf-8", "ignore"))
        text = ((((obj.get("choices") or [{}])[0] or {}).get("message") or {}).get("content") or "")
        usage = obj.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        if not (tin or tout):
            tin = _estimate_msgs(msgs)
            tout, est = _estimate_tokens(text), True
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "ignore")[:200]
        raise _fail("AI 接口返回 %s：%s" % (e.code, detail))
    except Exception as e:                          # noqa: BLE001
        raise _fail("调用 AI 接口失败：%s" % e)

    if not str(text).strip():
        raise _fail("AI 返回了空内容，请重试或换个模型", raw=text)
    elapsed = int((time.time() - t0) * 1000)
    _log_ai_call(_MODULE, True, elapsed, "", model, tin, tout, est,
                 req=_brief(user_text), resp=_brief(text))
    return text, model, elapsed


def _as_str(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (list, dict)):
        try:
            return json.dumps(v, ensure_ascii=False)
        except Exception:                           # noqa: BLE001
            return str(v)
    return str(v)


def _normalize_nodes(raw_nodes, warnings):
    """清洗 AI 返回的节点：类型 / id / 参数白名单 + 补默认值。返回 (nodes, id_map, dropped)。"""
    out = []
    id_map = {}
    dropped = 0
    used = set()
    if not isinstance(raw_nodes, list):
        return out, id_map, dropped
    for raw in raw_nodes:
        if len(out) >= _MAX_NODES:
            dropped += 1
            continue
        if not isinstance(raw, dict):
            dropped += 1
            continue
        ntype = str(raw.get("type") or "").strip()
        spec = tb.NODE_MAP.get(ntype)
        if not spec:
            dropped += 1
            continue
        orig = str(raw.get("id") or "").strip()
        nid = orig if re.match(r"^[A-Za-z_][A-Za-z0-9_]{0,23}$", orig or "") else ""
        if not nid or nid in used:
            k = len(out) + 1
            while ("n%d" % k) in used:
                k += 1
            nid = "n%d" % k
        used.add(nid)
        if orig and orig not in id_map:
            id_map[orig] = nid
        # 默认值 + 白名单字段
        spec_fields = spec.get("fields") or []
        params = {}
        for f in spec_fields:
            if f.get("value") is not None:
                params[str(f.get("key"))] = _as_str(f.get("value"))
        raw_p = raw.get("params") if isinstance(raw.get("params"), dict) else {}
        allowed = {str(f.get("key")) for f in spec_fields}
        for k, v in raw_p.items():
            k = str(k or "")
            if k in allowed:
                params[k] = _as_str(v)[:4000]
        label = str(raw.get("label") or "").replace("\n", " ").strip()[:60] or str(spec.get("name") or ntype)
        out.append({"id": nid, "type": ntype, "x": 0.0, "y": 0.0,
                    "label": label, "params": params})
        # 原始 id 也映射一次（orig 可能被改写）
        if orig:
            id_map[orig] = nid
    return out, id_map, dropped


def _normalize_edges(raw_edges, id_map, valid_ids, warnings):
    out = []
    seen = set()
    dropped = 0
    if not isinstance(raw_edges, list):
        return out, dropped
    for raw in raw_edges:
        if len(out) >= 200:
            dropped += 1
            continue
        if not isinstance(raw, dict):
            dropped += 1
            continue
        frm = id_map.get(str(raw.get("from") or "").strip())
        to = id_map.get(str(raw.get("to") or "").strip())
        if not frm or not to or frm == to or frm not in valid_ids or to not in valid_ids:
            dropped += 1
            continue
        br = raw.get("branch")
        br = "yes" if br == "yes" else ("no" if br == "no" else "")
        key = (frm, to, br)
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        out.append({"from": frm, "to": to, "branch": br})
    return out, dropped


def _layout(nodes, edges):
    """分层排版：DFS 忽略循环回边 → 最长路径分层 → 层内重心排序 → 按估算高度堆叠。"""
    ids = [n["id"] for n in nodes]
    adj = {i: [] for i in ids}
    for ei, e in enumerate(edges):
        adj[e["from"]].append((e["to"], ei))
    # 找回边
    color = {i: 0 for i in ids}
    back = set()

    def dfs(u):
        color[u] = 1
        for v, ei in adj[u]:
            if color[v] == 1:
                back.add(ei)
            elif color[v] == 0:
                dfs(v)
        color[u] = 2

    for i in ids:
        if color[i] == 0:
            dfs(i)
    dag = [e for ei, e in enumerate(edges) if ei not in back]
    indeg = {i: 0 for i in ids}
    out = {i: [] for i in ids}
    for e in dag:
        out[e["from"]].append(e["to"])
        indeg[e["to"]] += 1
    layer = {i: 0 for i in ids}
    q = [i for i in ids if indeg[i] == 0]
    order = []
    head = 0
    while head < len(q):
        u = q[head]
        head += 1
        order.append(u)
        for v in out[u]:
            layer[v] = max(layer[v], layer[u] + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    # 理论上回边去掉后无环；兜底把未处理节点放到 0 层
    for i in ids:
        if i not in order:
            layer[i] = 0
    by_layer = {}
    orig_idx = {i: k for k, i in enumerate(ids)}
    for n in nodes:
        by_layer.setdefault(layer[n["id"]], []).append(n)
    pos = {}
    for L in sorted(by_layer):
        arr = by_layer[L]

        def bary(n):
            preds = [e["from"] for e in dag if e["to"] == n["id"] and e["from"] in pos]
            if preds:
                return sum(pos[p] for p in preds) / float(len(preds))
            return float(orig_idx[n["id"]])

        arr.sort(key=lambda n: (bary(n), orig_idx[n["id"]]))
        for k, n in enumerate(arr):
            pos[n["id"]] = k
    for L in sorted(by_layer):
        x = 60.0 + L * _COL_W
        y = 60.0
        for n in by_layer[L]:
            n["x"] = x
            n["y"] = y
            try:
                fcnt = min(len(n.get("params") or {}), 6)
            except Exception:                       # noqa: BLE001
                fcnt = 3
            y += _BI_BASE + fcnt * 26 + _ROW_GAP


def sanitize_draft(raw, desc="", bot_name=""):
    """把模型返回的原始 JSON 规范化成可保存的 Bot 草稿。非法 / 空画布抛 AiError。"""
    if not isinstance(raw, dict):
        raise AiError("AI 返回的内容不是预期的 JSON，请重试或换个模型")
    warnings = []
    nodes, id_map, dropped_n = _normalize_nodes(raw.get("nodes"), warnings)
    if not nodes:
        raise AiError("AI 没有生成有效的节点（可能需要更明确的功能描述，或换个模型重试）")
    if dropped_n:
        warnings.append("已忽略 %d 个无效或超出上限的节点" % dropped_n)
    valid_ids = {n["id"] for n in nodes}
    edges, dropped_e = _normalize_edges(raw.get("edges"), id_map, valid_ids, warnings)
    if dropped_e:
        warnings.append("已忽略 %d 条无效连线" % dropped_e)

    # 没有任何触发器：补一个默认消息触发器接到所有根节点，保证画布能跑起来
    if not any(str(n["type"]).startswith("trigger.") for n in nodes):
        has_in = {e["to"] for e in edges}
        roots = [n["id"] for n in nodes if n["id"] not in has_in] or [nodes[0]["id"]]
        tid = "auto_trigger"
        while tid in valid_ids:
            tid += "_1"
        tnode = {"id": tid, "type": "trigger.message", "x": 0.0, "y": 0.0,
                 "label": "消息触发", "params": {"mode": "all", "keyword": ""}}
        nodes.insert(0, tnode)
        valid_ids.add(tid)
        for r in roots:
            edges.append({"from": tid, "to": r, "branch": ""})
        warnings.append("AI 未给出触发器，已自动补充「消息触发」入口")

    _layout(nodes, edges)
    graph = tb._clean_graph({"nodes": nodes, "edges": edges})
    if not graph.get("nodes"):
        raise AiError("AI 生成的画布为空，请重试或换个模型")

    base_ids = {t["id"] for t in tb.BOT_TYPES if t.get("group") != "test"}
    btype = str(raw.get("bot_type") or "").strip()
    if btype not in base_ids:
        btype = "flow"
    name = str(raw.get("name") or bot_name or desc[:16] or "我的 Bot").strip()[:40]
    description = str(raw.get("description") or desc).strip()[:300]
    summary = str(raw.get("summary") or "").strip()[:400]
    return {
        "name": name,
        "bot_type": btype,
        "description": description,
        "summary": summary,
        "graph": graph,
        "warnings": warnings,
        "node_count": len(graph.get("nodes") or []),
        "edge_count": len(graph.get("edges") or []),
    }


def generate_bot(desc, bot_name=""):
    """按自然语言描述生成 Bot 草稿（含 graph）；失败抛 AiError。"""
    desc = str(desc or "").strip()
    if not desc:
        raise AiError("请先用一句话描述你想要的机器人功能")
    desc = desc[:2000]
    text, model, elapsed = _call_ai(_system_prompt(), _user_prompt(desc, bot_name))
    raw = _parse_json_obj(text)
    if not raw:
        raise AiError("AI 返回的内容不是预期的 JSON，请重试或换个模型")
    draft = sanitize_draft(raw, desc, bot_name)
    draft["model"] = model
    draft["elapsed_ms"] = elapsed
    _log.info("TG Bot AI 生成画布：%s（%d 节点 / %d 连线，%dms）",
              draft.get("name"), draft.get("node_count", 0), draft.get("edge_count", 0), elapsed)
    return draft


_EDIT_SYSTEM_EXTRA = """

本次任务不是从零设计，而是「修改一张现有画布」。在上述卡片目录与规则之外，追加：
1. 输入会给出当前画布 JSON（nodes + edges）。除非用户明确要求重做，否则尽量保留
   现有节点与连线，只做用户要求的增 / 删 / 改。
2. 用户没有提到的节点和连线保持原样：不改 id、不重命名、不动参数、不断开连线。
3. 新增节点的 id 用 new_ 前缀（如 new_menu、new_welcome），避免与现有 id 冲突。
4. 仍要输出完整画布 JSON（全部节点 + 全部连线，格式与之前一致）；
   name / bot_type / description / summary 按需填写：用户要求改名才改 name，
   summary 用 2~3 句中文说明本次修改后的画布逻辑。
"""


_IMAGE_SYSTEM_EXTRA = """

用户本次可能附带了图片（截图 / 界面草图 / 流程示意）：
1. 认真读取图片中的文字、按钮、菜单、流程和布局信息，把它作为本次需求的重要依据。
2. 图片只用于理解需求：不要把图片 URL / base64 写进任何节点参数，也不要编造图片相关节点。
3. 若图片与文字描述冲突，以文字描述为准；可在 summary 里简要说明参考了图片中的哪些要点。
"""


def _graph_for_prompt(graph):
    """把当前画布压缩成提示词用的 JSON（截断超长参数值，去掉坐标）。"""
    nodes = []
    for n in (graph.get("nodes") or [])[:_MAX_NODES]:
        if not isinstance(n, dict):
            continue
        params = {}
        for k, v in (n.get("params") or {}).items():
            if isinstance(v, (dict, list)):
                try:
                    v = json.dumps(v, ensure_ascii=False)
                except Exception:                   # noqa: BLE001
                    v = str(v)
            params[str(k)] = str(v)[:160]
        nodes.append({"id": str(n.get("id") or ""), "type": str(n.get("type") or ""),
                      "label": str(n.get("label") or ""), "params": params})
    edges = []
    for e in (graph.get("edges") or [])[:200]:
        if not isinstance(e, dict):
            continue
        edges.append({"from": str(e.get("from") or ""), "to": str(e.get("to") or ""),
                      "branch": str(e.get("branch") or "")})
    return json.dumps({"nodes": nodes, "edges": edges}, ensure_ascii=False)


def edit_bot(cur_graph, desc, history=None, bot_name="", bot_type="", images=None):
    """按用户要求修改现有画布：返回与 generate_bot 同结构的草稿；失败抛 AiError。"""
    desc = str(desc or "").strip()
    imgs = _clean_images(images)
    if not desc and not imgs:
        raise AiError("请先描述要新增或修改的功能，或附上一张图片")
    desc = desc[:1000]
    hist = []
    for m in (history or [])[-6:]:
        if not isinstance(m, dict):
            continue
        role = "用户" if str(m.get("role") or "") == "user" else "助手"
        txt = str(m.get("content") or "").strip()[:400]
        if txt:
            hist.append("%s：%s" % (role, txt))
    cur = cur_graph if isinstance(cur_graph, dict) else {}
    sys_prompt = _system_prompt() + _EDIT_SYSTEM_EXTRA + (_IMAGE_SYSTEM_EXTRA if imgs else "")
    parts = ["当前画布 JSON：", _graph_for_prompt(cur), ""]
    if hist:
        parts.append("最近对话（供参考）：")
        parts.extend(hist)
        parts.append("")
    parts.append("本次修改要求：%s" % (desc or "请参考所附图片完成画布修改"))
    parts.append("请输出修改后的完整画布 JSON。")
    text, model, elapsed = _call_ai(sys_prompt, "\n".join(parts), images=imgs)
    raw = _parse_json_obj(text)
    if not raw:
        raise AiError("AI 返回的内容不是预期的 JSON，请重试或换个模型")
    draft = sanitize_draft(raw, desc, str(bot_name or ""))
    # 修改场景：类型默认沿用现有 Bot（用户没要求换类型时）
    raw_type = str(raw.get("bot_type") or "").strip()
    base_ids = {t["id"] for t in tb.BOT_TYPES if t.get("group") != "test"}
    if not raw_type and bot_type in base_ids:
        draft["bot_type"] = bot_type
    draft["model"] = model
    draft["elapsed_ms"] = elapsed
    _log.info("TG Bot AI 修改画布：%d 节点 / %d 连线（%dms）",
              draft.get("node_count", 0), draft.get("edge_count", 0), elapsed)
    return draft


_READONLY_SYSTEM_EXTRA = """

本次任务为「只读咨询模式」：输入会给出当前画布 JSON（nodes + edges）以及用户的
问题或需求。你只能阅读和分析这张画布，绝对不要修改它。要求：
1. 用简洁清晰的中文直接回答用户的问题，例如：讲解当前画布的逻辑、列出已有节点和命令、
   检查潜在问题、或针对用户想加的功能给出具体的修改建议（建议新增哪些节点、怎么连线）。
2. 不要输出画布 JSON，不要编造已经完成的修改；若用户要求直接改动，请说明当前为只读模式，
   并给出切换到「全部权限」后可执行的方案。
3. 只输出一个 JSON 对象：{"answer": "你的中文回答"}，answer 里可用换行分点，不要输出其它字段。
"""


def consult_bot(cur_graph, desc, history=None, bot_name="", bot_type="", images=None):
    """只读咨询：阅读当前画布并回答/给建议，不修改画布；返回 {"answer": ...}；失败抛 AiError。"""
    desc = str(desc or "").strip()
    imgs = _clean_images(images)
    if not desc and not imgs:
        raise AiError("请输入要咨询的问题，或附上一张图片")
    desc = desc[:1000]
    hist = []
    for m in (history or [])[-6:]:
        if not isinstance(m, dict):
            continue
        role = "用户" if str(m.get("role") or "") == "user" else "助手"
        txt = str(m.get("content") or "").strip()[:400]
        if txt:
            hist.append("%s：%s" % (role, txt))
    cur = cur_graph if isinstance(cur_graph, dict) else {}
    sys_prompt = _system_prompt() + _READONLY_SYSTEM_EXTRA + (_IMAGE_SYSTEM_EXTRA if imgs else "")
    parts = ["当前画布 JSON：", _graph_for_prompt(cur), ""]
    if bot_name:
        parts.append("当前机器人名称：%s" % bot_name)
    if hist:
        parts.append("最近对话（供参考）：")
        parts.extend(hist)
        parts.append("")
    parts.append("用户问题 / 需求：%s" % (desc or "请参考所附图片回答"))
    parts.append("请只输出 {\"answer\": \"中文回答\"}。")
    text, model, elapsed = _call_ai(sys_prompt, "\n".join(parts), images=imgs)
    raw = _parse_json_obj(text)
    answer = ""
    if isinstance(raw, dict) and raw.get("answer"):
        answer = str(raw["answer"]).strip()
    if not answer:
        answer = str(text or "").strip()
    if not answer:
        raise AiError("AI 未返回有效回答，请重试或换个模型")
    _log.info("TG Bot AI 只读咨询：%d 字（%dms）", len(answer), elapsed)
    return {"answer": answer, "model": model, "elapsed_ms": elapsed}
