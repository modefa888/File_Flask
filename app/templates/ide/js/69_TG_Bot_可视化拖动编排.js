/* ==================================================================
   TG Bot 机器人：多 Bot 管理 + 可视化拖动式节点流编排工作台
   · 侧栏：多 Bot 列表（类型 / 状态 / 搜索 / 启停 / 复制 / 删除）
   · 工作台：节点库拖拽 → 无限画布拖动连线 → 右侧属性配置 → 保存 / 推演 / 日志
   · 支持 6 种类型模板（命令 / 菜单键盘 / 关键词回复 / AI 对话 / 推送广播 / 空白流程）
   须放在 16_（关闭大 IIFE）之前，复用闭包内的 $ / esc / toast / panels / titles /
   tabs / findTab / activate / renderTabsAll / curGroup / currentWrap / edGroups / uiModal。
   ================================================================== */

if (typeof panels !== "undefined") panels.tgbot = "tgbotPanel";
if (typeof titles !== "undefined") titles.tgbot = "TG Bot 机器人";

const TGB_VIEW_PATH = "\u0000tgbot";
const TGB = {
  meta: { bot_types: [], nodes: [], variables: [] },
  bots: [],
  filter: "all",
  keyword: "",
  palKeyword: "",       // 节点库卡片搜索词
  currentId: "",
  draft: null,             // { id, name, bot_type, token, api_base, proxy, graph, enabled }
  selectedId: "",
  selectedEdge: "",
  scale: 1, panX: 0, panY: 0,
  bottomTab: "test",
  testMode: "message",     // message / callback / webhook（由测试区下拉框切换）
  testExtra: {},           // 触发入口附加字段：media_type / member_names / type 等
  logs: [],
  dirty: false,
  linkFrom: null,          // { id, branch } 正在拉线
  tmpWire: null,
  dragNode: null,
  panStart: null,
  pointerDown: false,        // 鼠标是否正按下（避免在拖拽过程中重建 DOM 造成浏览器原生拖放锁死）
  pendingSideRefresh: false,
};

function tgbEsc(s) { return esc(s == null ? "" : s).replace(/"/g, "&quot;"); }
function tgbTypeInfo(id) {
  return (TGB.meta.bot_types || []).find(function (t) { return t.id === id; }) ||
    { id: id || "flow", name: "自定义流程", icon: "bi-diagram-3", color: "#94a3b8" };
}
function tgbNodeSpec(type) {
  return (TGB.meta.nodes || []).find(function (n) { return n.type === type; }) ||
    { name: type, group: "action", icon: "bi-circle", color: "#94a3b8", fields: [] };
}
function tgbErr(raw, fallback) {
  if (typeof window.ideErrText === "function") return window.ideErrText(raw, fallback);
  const s = String(raw == null ? "" : (raw.message || raw.error || raw)).trim();
  return (/[\u4e00-\u9fa5]/.test(s) && !/Failed to fetch|Connection refused|HTTP \d/i.test(s)) ? s : (fallback || "操作失败，请稍后重试");
}
function tgbHttpErr(status) {
  if (typeof window.ideHttpErr === "function") return window.ideHttpErr(status, "服务请求失败，请稍后重试");
  return "服务请求失败，请稍后重试";
}
function tgbApi(path, body, method) {
  const opt = { credentials: "same-origin", cache: "no-store",
    headers: { "Content-Type": "application/json" } };
  if (method) opt.method = method;
  if (body !== undefined) opt.body = JSON.stringify(body);
  return fetch(path, opt).then(function (r) {
    return r.json().then(function (d) {
      if (!r.ok || (d && d.ok === false)) {
        const msg = (d && d.error) ? tgbErr(d.error, tgbHttpErr(r.status))
                                  : tgbHttpErr(r.status);
        return { ok: false, error: msg };
      }
      return d;
    }).catch(function () { return { ok: false, error: tgbHttpErr(r.status) }; });
  }).catch(function (e) {
    return { ok: false, error: tgbErr(e, "无法连接到服务，请检查网络或确认服务已启动后重试") };
  });
}
function tgbTime(ts) {
  const d = new Date(Number(ts || 0) * 1000);
  if (isNaN(d.getTime())) return "--:--:--";
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

/* ---------------- 数据加载 ---------------- */
function tgbLoadMeta() {
  return tgbApi("/api/tgbot/meta").then(function (d) {
    if (d && d.ok) {
      TGB.meta = d;
      tgbBadge(d.workers);
      // 会话恢复可能抢在 meta 返回前就打开了工作台，这里补画节点库与类型下拉
      if ($("tgbPalette")) { tgbRenderPalette(); tgbRenderTypeOptions(); }
    }
    return d;
  });
}
function tgbLoadBots(silent) {
  return tgbApi("/api/tgbot/bots").then(function (d) {
    if (!d || !d.ok) { if (!silent) toast(tgbErr(d && d.error, "加载 Bot 列表失败"), "err"); return d; }
    TGB.bots = d.bots || [];
    tgbBadge(d.workers);
    tgbRenderSide();
    tgbSyncSelect();
    return d;
  });
}
function tgbBadge(workers) {
  const badge = $("actTgBotBadge");
  if (!badge) return;
  const n = TGB.bots.filter(function (b) { return b.enabled; }).length;
  badge.textContent = String(n);
  badge.style.display = n ? "" : "none";
  badge.title = n + " 个 Bot 正在后台轮询";
}
function tgbBotById(id) {
  return (TGB.bots || []).find(function (b) { return b.id === id; }) || null;
}

/* ---------------- 侧栏渲染 ---------------- */
function tgbRenderSide() {
  const box = $("tgbBotList");
  if (!box) return;
  // 复制/启停等异步返回后若用户正按住鼠标拖动，先不 innerHTML 重建侧栏，
  // 否则会销毁 mousedown 的目标节点，导致 mouseup 丢失、浏览器进入拖放锁定（页面“卡住”）。
  if (TGB.pointerDown) { TGB.pendingSideRefresh = true; return; }
  if (typeof window.hideIdeTip === "function") window.hideIdeTip();
  const kw = (TGB.keyword || "").toLowerCase();
  const list = TGB.bots.filter(function (b) {
    if (TGB.filter === "on" && !b.enabled) return false;
    if (TGB.filter === "off" && b.enabled) return false;
    if (kw && (String(b.name || "").toLowerCase().indexOf(kw) < 0 &&
        String(b.bot_type || "").toLowerCase().indexOf(kw) < 0)) return false;
    return true;
  });
  const cnt = $("tgbCount");
  if (cnt) cnt.textContent = list.length + " / " + TGB.bots.length;
  if (!list.length) {
    box.innerHTML = '<div class="tgb-empty"><i class="bi bi-telegram"></i>' +
      (TGB.bots.length ? "没有符合条件的 Bot" : "还没有 Bot<br>点击上方「新建 Bot」选择类型，即可拖动节点创建") +
      "</div>";
    return;
  }
  box.innerHTML = list.map(function (b) {
    const t = tgbTypeInfo(b.bot_type);
    const dot = b.enabled ? (b.last_error ? "err" : "on") : "";
    const state = b.enabled ? (b.last_error ? "连接异常" : "运行中") : "已停用";
    return '<div class="tgb-card' + (TGB.currentId === b.id ? " active" : "") +
      '" data-id="' + tgbEsc(b.id) + '" style="--tgb-color:' + tgbEsc(t.color) + '">' +
      '<div class="tgb-card-hd"><span class="tgb-card-ic"><i class="bi ' + tgbEsc(t.icon) + '"></i></span>' +
      '<span class="tgb-card-nm">' + tgbEsc(b.name) + "</span></div>" +
      '<div class="tgb-card-sub"><span class="tgb-dot ' + dot + '"></span>' +
      "<span>" + state + "</span><span>·</span><span>" + tgbEsc(t.name) + "</span>" +
      '<span style="margin-left:auto">' + (b.msg_count || 0) + ' 条消息</span></div>' +
      '<div class="tgb-card-ops">' +
      '<button data-op="open" title="在编排工作台打开">编排</button>' +
      '<button data-op="toggle" class="' + (b.enabled ? "on" : "") + '" title="' +
        (b.enabled ? "停用轮询" : "启用轮询") + '">' + (b.enabled ? "停用" : "启用") + "</button>" +
      '<button data-op="copy" title="复制 Bot">复制</button>' +
      '<button data-op="del" class="danger" title="删除 Bot">删除</button>' +
      "</div></div>";
  }).join("");
}

/* ---------------- 新建 Bot 类型选择向导 ---------------- */
function tgbWizard() {
  const ov = $("modalOverlay");
  if (!ov) return;
  const types = TGB.meta.bot_types || [];
  const baseTypes = types.filter(function (t) { return t.group !== "test"; });
  const testTypes = types.filter(function (t) { return t.group === "test"; });
  let sel = (baseTypes[0] || types[0] || {}).id || "flow";
  const cardsOf = function (arr) {
    return arr.map(function (t) {
      return '<div class="tgb-wiz-card' + (t.id === sel ? " sel" : "") + '" data-t="' + tgbEsc(t.id) +
        '" style="--tgb-color:' + tgbEsc(t.color) + '">' +
        '<div class="tgb-wiz-card-hd"><i class="bi ' + tgbEsc(t.icon) + '"></i><span>' + tgbEsc(t.name) + "</span></div>" +
        "<p>" + tgbEsc(t.desc) + "</p></div>";
    }).join("");
  };
  const sectionOf = function (title, note, arr) {
    return arr.length ? '<div class="tgb-wiz-sec"><div class="tgb-wiz-sec-t">' + title +
      "<small>" + note + "</small></div>" +
      '<div class="tgb-wiz-grid">' + cardsOf(arr) + "</div></div>" : "";
  };
  ov.innerHTML = '<div class="ide-modal wide tgb-wizard">' +
    '<div class="m-title"><i class="bi bi-telegram"></i><span>新建 TG Bot · 选择类型</span></div>' +
    '<div class="m-body"><div class="tgb-wiz-groups">' +
    sectionOf("基础机器人类型", "按用途预置的常用模板", baseTypes) +
    sectionOf("测试机器人", "按全部功能卡片编排，创建后即可推演各类节点", testTypes) +
    "</div>" +
    '<div class="tgb-wiz-fields">' +
    "<label>Bot 名称</label><input id=\"tgbWizName\" value=\"" +
      tgbEsc(((baseTypes[0] || types[0]) && (baseTypes[0] || types[0]).name) || "我的 Bot") + '" placeholder="例如：我的通知机器人">' +
    "<label>Bot Token（可留空，创建后在工作台填写）</label>" +
    '<input id="tgbWizToken" placeholder="123456:AABBcc... 从 @BotFather 获取">' +
    "</div></div>" +
    '<div class="m-foot"><button class="m-cancel" id="tgbWizCancel">取消</button>' +
    '<button class="m-ok" id="tgbWizOk">创建并进入编排</button></div></div>';
  ov.classList.add("show");
  const openedAt = Date.now();
  const close = function () { ov.classList.remove("show"); ov.innerHTML = ""; };
  ov.querySelectorAll(".tgb-wiz-card").forEach(function (c) {
    c.onclick = function () {
      ov.querySelectorAll(".tgb-wiz-card").forEach(function (x) { x.classList.remove("sel"); });
      c.classList.add("sel");
      sel = c.dataset.t;
      const info = tgbTypeInfo(sel);
      const nm = $("tgbWizName");
      if (nm) nm.value = sel.indexOf("test_") === 0 ? info.name : ("我的" + info.name);
    };
  });
  $("tgbWizCancel").onclick = close;
  $("tgbWizOk").onclick = function () {
    const name = ($("tgbWizName").value || "").trim();
    if (!name) { toast("请填写 Bot 名称", "err"); return; }
    const token = ($("tgbWizToken").value || "").trim();
    close();
    tgbApi("/api/tgbot/bots", { name: name, bot_type: sel, token: token }).then(function (d) {
      if (!d || !d.ok) { toast(tgbErr(d && d.error, "创建失败，请稍后重试"), "err"); return; }
      toast("已创建「" + name + "」并生成类型模板", "ok");
      tgbLoadBots(true).then(function () { tgbOpenWorkbench(d.bot.id); });
    });
  };
  ov.onmousedown = function (e) { if (Date.now() - openedAt > 320 && e.target === ov) close(); };
  ov.onkeydown = function (e) { if (Date.now() - openedAt > 320 && e.key === "Escape") close(); };
  setTimeout(function () { const i = $("tgbWizName"); if (i) i.focus(); }, 0);
}

/* ---------------- 工作台标签页 ---------------- */
function tgbBuildApp() {
  const host = document.createElement("div");
  host.className = "cm-host tgb-host";
  host.innerHTML = '<div class="tgb-app" id="tgbRoot">' +
    '<div class="tgb-bar"><div class="tgb-bar-left">' +
    '<span class="tgb-logo"><i class="bi bi-telegram"></i></span>' +
    '<select id="tgbBotSelect" title="切换当前编辑的 Bot"></select>' +
    '<input id="tgbName" type="text" placeholder="Bot 名称" title="Bot 名称">' +
    '<select id="tgbType" title="Bot 类型（决定默认模板）"></select>' +
    '<button class="tgb-btn tgb-icon-btn" id="tgbSettings" title="Bot 设置（Token / API 地址 / 代理）"><i class="bi bi-gear"></i></button>' +
    "</div><div class=\"tgb-bar-right\">" +
    '<span class="tgb-status" id="tgbStatus"></span>' +
    '<button class="tgb-btn primary" id="tgbSave" title="保存配置与节点图"><i class="bi bi-save"></i> 保存</button>' +
    '<button class="tgb-btn" id="tgbToggle" title="启用 / 停用后台轮询"><i class="bi bi-power"></i> 启用</button>' +
    '<button class="tgb-btn" id="tgbNewInline" title="新建一个 Bot"><i class="bi bi-plus-lg"></i> 新建</button>' +
    "</div></div>" +
    '<div class="tgb-main">' +
    '<div class="tgb-palette" id="tgbPalette">' +
    '<input class="tgb-pal-search" id="tgbPalSearch" type="text" placeholder="搜索功能卡片…" autocomplete="off">' +
    '<div id="tgbPalList"></div></div>' +
    '<div class="tgb-stage" id="tgbStage">' +
    '<div class="tgb-canvas" id="tgbCanvas">' +
    '<svg class="tgb-wires" id="tgbWires" width="100%" height="100%"></svg>' +
    '<div class="tgb-nodes" id="tgbNodes"></div>' +
    "</div>" +
    '<div class="tgb-stage-tools">' +
    '<button id="tgbZoomIn" title="放大"><i class="bi bi-plus-lg"></i></button>' +
    '<button id="tgbZoomOut" title="缩小"><i class="bi bi-dash-lg"></i></button>' +
    '<button id="tgbZoomFit" title="复位视图"><i class="bi bi-arrows-fullscreen"></i></button>' +
    '<button id="tgbAutoLayout" title="按流程自动整理节点位置"><i class="bi bi-layout-three-columns"></i></button>' +
    '<button id="tgbClear" title="清空画布节点"><i class="bi bi-trash"></i></button>' +
    "</div>" +
    '<div class="tgb-zoom" id="tgbZoom">100%</div>' +
    "</div>" +
    '<div class="tgb-inspector" id="tgbInspector"></div>' +
    "</div>" +
    '<div class="tgb-resizer" id="tgbResizer" title="上下拖动调整测试面板高度（双击恢复默认）"></div>' +
    '<div class="tgb-bottom" id="tgbBottom">' +
    '<div class="tgb-bottom-hd">' +
    '<button class="tgb-hd-btn tab-active" data-b="test" id="tgbTabTest">流程测试</button>' +
    '<button class="tgb-hd-btn" data-b="logs" id="tgbTabLogs">运行日志</button>' +
    '<button class="tgb-hd-btn" data-b="saved" id="tgbTabSaved">保存记录</button>' +
    '<span class="sp"></span>' +
    '<button class="tgb-hd-btn" id="tgbBottomFold" title="折叠 / 展开"><i class="bi bi-chevron-down"></i></button>' +
    "</div>" +
    '<div id="tgbTestPane">' +
    '<div class="tgb-test-row">' +
    '<select id="tgbTestCmd" title="选择已配置的触发入口快速测试"><option value="">选择触发入口…</option></select>' +
    '<select id="tgbTestBtn" title="选择按钮功能快速测试"><option value="">按钮功能…</option></select>' +
    '<input id="tgbTestChat" type="text" placeholder="测试 Chat ID（可选）">' +
    '<input id="tgbTestText" type="text" placeholder="输入模拟消息，如 /start 或 你好，支持回调数据">' +
    '<button class="tgb-btn" id="tgbTestDry" title="只推演节点流，不真正发消息"><i class="bi bi-play"></i> 推演</button>' +
    '<button class="tgb-btn" id="tgbTestReal" title="真实调用 Telegram Bot API 发送消息"><i class="bi bi-send"></i> 真实发送</button>' +
    "</div>" +
    '<div class="tgb-out scroll-thin" id="tgbOut"><span style="color:#838e9c">点击「推演」查看节点流转，或点「真实发送」验证 Telegram 连通性。</span></div>' +
    "</div>" +
    '<div class="tgb-out scroll-thin" id="tgbLogsPane" style="display:none"></div>' +
    '<div class="tgb-out scroll-thin" id="tgbSavedPane" style="display:none"></div>' +
    "</div></div>";
  const dw = (typeof currentWrap === "function") ? currentWrap() : null;
  (dw || edGroups).appendChild(host);
  return host;
}

/* 顶部齿轮按钮：Token / API 地址 / 代理 全部收进悬浮框设置 */
function tgbTokenFieldHtml() {
  // 用 text + -webkit-text-security 做圆点遮盖，避免浏览器把 type=password 识别为
  // 登录密码而弹出「是否保存账号密码」；不支持该 CSS 的浏览器回退 password + new-password。
  const mask = (typeof CSS !== "undefined" && CSS.supports && CSS.supports("-webkit-text-security", "disc"));
  return '<div class="tgb-token-field">' +
    '<input id="tgbToken" type="' + (mask ? "text" : "password") + '"' +
    (mask ? ' class="tgb-token-mask"' : "") +
    ' autocomplete="' + (mask ? "off" : "new-password") + '"' +
    ' spellcheck="false" data-lpignore="true" data-1p-ignore="true" data-form-type="other"' +
    ' placeholder="123456:ABC…，留空或掩码表示不修改">' +
    (mask ? '<button type="button" class="tgb-token-eye" id="tgbTokenEye" title="显示 / 隐藏 Token"><i class="bi bi-eye"></i></button>' : "") +
    "</div>";
}

function tgbOpenSettings() {
  const d = TGB.draft;
  uiModal({
    title: "Bot 连接设置",
    icon: "bi-gear",
    hideCancel: true,
    okText: "完成",
    html: '<div class="tgb-cfg-form">' +
      '<div class="tgb-cfg-row"><label for="tgbToken">Bot Token</label>' +
      tgbTokenFieldHtml() + "</div>" +
      '<div class="tgb-cfg-row"><label for="tgbApiBase">API 地址</label>' +
      '<input id="tgbApiBase" type="text" placeholder="https://api.telegram.org"></div>' +
      '<div class="tgb-cfg-row"><label for="tgbProxy">代理（可选）</label>' +
      '<input id="tgbProxy" type="text" placeholder="http:// / socks5://"></div>' +
      '<div class="tgb-cfg-foot">' +
      '<button class="tgb-btn" id="tgbVerify" title="调用 getMe 验证 Token"><i class="bi bi-patch-check"></i> 验证 Token</button>' +
      '<span class="tgb-status" id="tgbCfgStatus"></span></div>' +
      '<div class="tgb-cfg-tip">Token 加密落库，留空或掩码表示不修改；API 地址与代理可按需自定义（如自建反代）。</div>' +
      "</div>",
  });
  const set = function (id, val) { const e = $(id); if (e) e.value = val || ""; };
  if (d) {
    set("tgbToken", d.token);
    set("tgbApiBase", d.api_base || "https://api.telegram.org");
    set("tgbProxy", d.proxy);
  }
  const topSt = $("tgbStatus"), cfgSt = $("tgbCfgStatus");
  if (topSt && cfgSt) {
    cfgSt.className = "tgb-status" + (topSt.classList.contains("ok") ? " ok" : topSt.classList.contains("err") ? " err" : "");
    cfgSt.textContent = topSt.textContent;
  }
  setTimeout(function () { const t = $("tgbToken"); if (t) t.focus(); }, 0);
}

/* ---------------- 底部面板上下拖动调整高度 ---------------- */
const TGB_BOTTOM_H_KEY = "ide.tgbot.bottomH";
function tgbApplyBottomHeight() {
  const bottom = $("tgbBottom"), rz = $("tgbResizer"), root = $("tgbRoot");
  if (!bottom || !rz || !root) return;
  if (root.getBoundingClientRect().height < 100) {
    requestAnimationFrame(tgbApplyBottomHeight);
    return;
  }
  let h = 176;
  try { h = Number(localStorage.getItem(TGB_BOTTOM_H_KEY)) || 176; } catch (_) {}
  const max = Math.max(64, root.getBoundingClientRect().height - 180);
  bottom.style.height = Math.min(max, Math.max(64, h)) + "px";
  rz.classList.toggle("hidden", bottom.classList.contains("collapsed"));
}
function tgbBindResizer() {
  if (window.__tgbResizerBound) return;
  window.__tgbResizerBound = true;
  document.addEventListener("mousedown", function (e) {
    if (e.button !== 0) return;
    if (!e.target || !e.target.closest || !e.target.closest("#tgbResizer")) return;
    const bottom = $("tgbBottom"), rz = $("tgbResizer"), root = $("tgbRoot");
    if (!bottom || !rz || !root || bottom.classList.contains("collapsed")) return;
    e.preventDefault(); e.stopPropagation();
    const startY = e.clientY, startH = bottom.getBoundingClientRect().height;
    const maxH = Math.max(64, root.getBoundingClientRect().height - 160);
    rz.classList.add("dragging");
    document.documentElement.style.cursor = "ns-resize";
    document.documentElement.style.userSelect = "none";
    function move(ev) {
      const h = Math.min(maxH, Math.max(64, startH + (startY - ev.clientY)));
      bottom.style.height = h + "px";
    }
    function up() {
      rz.classList.remove("dragging");
      document.documentElement.style.cursor = "";
      document.documentElement.style.userSelect = "";
      document.removeEventListener("mousemove", move);
      document.removeEventListener("mouseup", up);
      window.removeEventListener("blur", up);
      try { localStorage.setItem(TGB_BOTTOM_H_KEY, String(Math.round(bottom.getBoundingClientRect().height))); } catch (_) {}
    }
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
    window.addEventListener("blur", up);
  }, true);
  document.addEventListener("dblclick", function (e) {
    if (!e.target || !e.target.closest || !e.target.closest("#tgbResizer")) return;
    const bottom = $("tgbBottom");
    if (bottom) {
      bottom.style.height = "176px";
      try { localStorage.setItem(TGB_BOTTOM_H_KEY, "176"); } catch (_) {}
    }
  }, true);
}

function tgbOpenWorkbench(botId) {
  // 打开编排工作台时同步切到 TG Bot 侧栏（并展开被收起的侧栏），
  // 这样侧栏与工作台两个状态一起被 IDE 会话持久化，刷新后一并自动恢复
  if (typeof showPanel === "function" && panels && panels.tgbot) {
    const sb = $("sidebar");
    if (sb && sb.classList.contains("collapsed") && typeof toggleSidebar === "function") toggleSidebar();
    showPanel("tgbot");
  }
  let tab = findTab(TGB_VIEW_PATH);
  if (!tab) {
    const host = tgbBuildApp();
    tab = {
      path: TGB_VIEW_PATH, host: host, cm: null, original: "", dirty: false,
      group: curGroup, name: "TG Bot 编排", displayPath: "TG Bot 编排", relPath: "",
      iconHtml: '<i class="bi bi-telegram" style="color:var(--ide-c-tgbot)"></i>',
      isTgBot: true,
    };
    tabs.push(tab);
    renderTabsAll();
    tgbBindWorkbench();
    tgbRenderPalette();
    tgbRenderTypeOptions();
  }
  activate(tab);
  tgbApplyBottomHeight();
  tgbLoadMeta().then(function () {
    return tgbLoadBots(true);
  }).then(function () {
    let saved = "";
    if (!botId) { try { saved = localStorage.getItem("ide.tgbot.currentBot") || ""; } catch (_) {} }
    if (botId && tgbBotById(botId)) tgbSelectBot(botId);
    else if (saved && tgbBotById(saved)) tgbSelectBot(saved);
    else if (!tgbBotById(TGB.currentId)) tgbSelectBot(TGB.bots.length ? TGB.bots[0].id : "");
    else tgbRenderApp();
  });
  return tab;
}

function tgbSelectBot(id) {
  TGB.currentId = id || "";
  try { localStorage.setItem("ide.tgbot.currentBot", TGB.currentId); } catch (_) {}
  TGB.selectedId = "";
  TGB.selectedEdge = "";
  const bot = tgbBotById(id);
  if (bot) {
    TGB.draft = {
      id: bot.id, name: bot.name, bot_type: bot.bot_type, token: bot.token || "",
      api_base: bot.api_base || "https://api.telegram.org", proxy: bot.proxy || "",
      enabled: !!bot.enabled,
      graph: JSON.parse(JSON.stringify(bot.graph || { nodes: [], edges: [] })),
    };
  } else {
    TGB.draft = { id: "", name: "", bot_type: "flow", token: "",
      api_base: "https://api.telegram.org", proxy: "", enabled: false,
      graph: { nodes: [], edges: [] } };
  }
  TGB.dirty = false;
  tgbRenderSide();
  tgbSyncSelect();
  tgbRenderApp();
  if (id && $("tgbLogsPane")) tgbLoadLogs(id);
  if (id && TGB.bottomTab === "saved") tgbLoadSaved(id);
}

function tgbSyncSelect() {
  const sel = $("tgbBotSelect");
  if (!sel) return;
  if (!TGB.bots.length) {
    sel.innerHTML = '<option value="">（暂无 Bot，请先新建）</option>';
    return;
  }
  sel.innerHTML = TGB.bots.map(function (b) {
    const t = tgbTypeInfo(b.bot_type);
    return '<option value="' + tgbEsc(b.id) + '">' + tgbEsc(t.icon ? "" : "") +
      tgbEsc(b.name) + " · " + tgbEsc(t.name) + "</option>";
  }).join("");
  if (tgbBotById(TGB.currentId)) sel.value = TGB.currentId;
}
function tgbRenderTypeOptions() {
  const sel = $("tgbType");
  if (!sel) return;
  const keep = (TGB.draft && TGB.draft.bot_type) || sel.value;
  sel.innerHTML = (TGB.meta.bot_types || []).map(function (t) {
    return '<option value="' + tgbEsc(t.id) + '">' + tgbEsc(t.name) + "</option>";
  }).join("");
  if (keep) sel.value = keep;
}
function tgbRenderPalette() {
  const pal = $("tgbPalList");
  if (!pal) return;
  const kw = (TGB.palKeyword || "").trim().toLowerCase();
  const groups = [["trigger", "触发器"], ["logic", "逻辑控制"], ["action", "动作节点"]];
  pal.innerHTML = groups.map(function (g) {
    const items = (TGB.meta.nodes || []).filter(function (n) {
      return n.group === g[0] && (!kw ||
        (String(n.name || "") + " " + String(n.desc || "") + " " + String(n.type || "")).toLowerCase().indexOf(kw) >= 0);
    });
    if (!items.length) return "";
    return '<div class="tgb-pal-title">' + g[1] + "（" + items.length + "）</div>" + items.map(function (n) {
      return '<div class="tgb-pal-item" data-type="' + tgbEsc(n.type) +
        '" title="' + tgbEsc(n.desc) + '" style="--tgb-color:' + tgbEsc(n.color) + '">' +
        '<span class="tgb-pal-ic"><i class="bi ' + tgbEsc(n.icon) + '"></i></span>' +
        '<span class="tgb-pal-tx"><b>' + tgbEsc(n.name) + "</b><small>" +
        tgbEsc(n.desc.slice(0, 16)) + "</small></span></div>";
    }).join("");
  }).join("");
}
function tgbRenderApp() {
  const d = TGB.draft;
  if (!d) return;
  const set = function (id, val) { const e = $(id); if (e && e.value !== val) e.value = val || ""; };
  set("tgbName", d.name);
  set("tgbToken", d.token);
  set("tgbApiBase", d.api_base);
  set("tgbProxy", d.proxy);
  const sel = $("tgbType"); if (sel) sel.value = d.bot_type;
  const bs = $("tgbBotSelect"); if (bs && tgbBotById(d.id)) bs.value = d.id;
  const btn = $("tgbToggle");
  if (btn) {
    btn.classList.toggle("on", !!d.enabled);
    btn.innerHTML = '<i class="bi bi-power"></i> ' + (d.enabled ? "已启用" : "启用");
  }
  const st = $("tgbStatus");
  if (st) {
    st.className = "tgb-status" + (TGB.dirty ? " err" : "");
    st.textContent = TGB.dirty ? "有未保存更改" : (d.id ? "已保存" : "尚未创建");
  }
  tgbRenderCanvas();
  tgbRenderInspector();
}

/* ---------------- 画布：节点 / 连线渲染 ---------------- */
function tgbGraph() {
  if (!TGB.draft) return { nodes: [], edges: [] };
  if (!TGB.draft.graph) TGB.draft.graph = { nodes: [], edges: [] };
  if (!Array.isArray(TGB.draft.graph.nodes)) TGB.draft.graph.nodes = [];
  if (!Array.isArray(TGB.draft.graph.edges)) TGB.draft.graph.edges = [];
  return TGB.draft.graph;
}

/* 从当前节点图自动提取「命令」与「按钮功能」供测试区下拉框选择 */
function tgbTestOptions() {
  const nodes = tgbGraph().nodes || [];
  const cmds = [], btns = [], seenC = Object.create(null), seenB = Object.create(null);
  const addBtn = function (kind, cb, label) {
    const sig = kind + "|" + cb;   // 按回调数据去重，同一按钮功能只显示一次
    if (seenB[sig]) return;
    seenB[sig] = 1;
    btns.push({ label: (kind === "callback" ? "[回调] " : "[文本] ") + label + " · " + cb,
      value: cb, text: label, kind: kind });
  };
  // ① 命令触发节点
  nodes.forEach(function (n) {
    if (n.type !== "trigger.command") return;
    const c = String((n.params || {}).command || "").trim();
    if (c && !seenC[c]) { seenC[c] = 1; cmds.push({ label: (n.label || "命令") + " · " + c, value: c }); }
  });
  // ①-b HTTP 入口：模拟外部 POST /api/tgbot/hook/<id> 的入站事件
  nodes.some(function (n) {
    if (n.type !== "trigger.webhook") return false;
    cmds.push({ label: "HTTP 入口 · 模拟 Webhook", value: "__webhook__", isWebhook: true });
    return true;
  });
  // ①-c 媒体文件触发：按节点配置的媒体类型自动填入测试事件
  nodes.forEach(function (n) {
    if (n.type !== "trigger.media") return;
    const p = n.params || {};
    const mt = String(p.media_type || "any").trim() || "any";
    const kw = String(p.keyword || "").trim();
    const sig = "media|" + mt + "|" + kw;
    if (seenC[sig]) return;
    seenC[sig] = 1;
    const sampleName = mt === "photo" ? "示例图片.jpg" :
      (mt === "document" ? "示例文件.pdf" : (mt === "audio" ? "示例音频.mp3" :
        (mt === "video" ? "示例视频.mp4" : "示例媒体文件")));
    cmds.push({ label: "媒体文件 · " + (mt === "any" ? "任意类型" : mt) +
      (kw ? "（" + kw + "）" : ""), value: kw || sampleName,
      isMedia: true, mediaType: mt, fileId: "TEST_FILE_ID",
      fileName: kw || sampleName, text: kw || sampleName });
  });
  // ①-d 入群欢迎触发：模拟新成员加入事件
  if (nodes.some(function (n) { return n.type === "trigger.newmember"; })) {
    cmds.push({ label: "入群欢迎 · 模拟新成员", value: "新成员：测试用户",
      isNewMember: true, memberNames: "测试用户", text: "新成员：测试用户" });
  }
  // ①-e 消息触发（配置了关键字时提供快速填入）
  nodes.forEach(function (n) {
    if (n.type !== "trigger.message") return;
    const p = n.params || {};
    const kw = String(p.keyword || "").trim();
    if (!kw || seenC["msg|" + kw]) return;
    seenC["msg|" + kw] = 1;
    cmds.push({ label: "消息触发 · " + kw, value: kw });
  });
  // ② 按钮菜单 / 消息回复中定义的按钮（优先显示这里的标签，如「状态查询」）
  nodes.forEach(function (n) {
    const p = n.params || {};
    ["buttons", "keyboard"].forEach(function (k) {
      const raw = p[k];
      if (!raw) return;
      String(raw).split(/[\n|]/).forEach(function (line) {
        line.split(",").forEach(function (cell) {
          const t = cell.trim(), i = t.indexOf(":");
          if (i < 1) return;
          const label = t.slice(0, i).trim(), cb = t.slice(i + 1).trim();
          if (label && cb) addBtn(cb.charAt(0) === "/" ? "text" : "callback", cb, label);
        });
      });
    });
  });
  // ③ 按钮回调触发节点：仅补上前面未定义过的回调数据
  nodes.forEach(function (n) {
    if (n.type !== "trigger.callback") return;
    const cb = String((n.params || {}).callback || "").trim();
    if (cb) addBtn("callback", cb, n.label || "按钮回调");
  });
  return { cmds: cmds, btns: btns };
}
function tgbRefreshTestOptions() {
  const cmdSel = $("tgbTestCmd"), btnSel = $("tgbTestBtn");
  if (!cmdSel || !btnSel) return;
  const opts = tgbTestOptions();
  const keepCmd = cmdSel.value, keepBtn = btnSel.value;
  cmdSel.innerHTML = '<option value="">选择触发入口…</option>' + opts.cmds.map(function (c, i) {
    return '<option value="' + i + '">' + tgbEsc(c.label) + "</option>";
  }).join("");
  btnSel.innerHTML = '<option value="">按钮功能…</option>' + opts.btns.map(function (b, i) {
    return '<option value="' + i + '">' + tgbEsc(b.label) + "</option>";
  }).join("");
  if (keepCmd !== "" && Number(keepCmd) < opts.cmds.length) cmdSel.value = keepCmd;
  if (keepBtn !== "" && Number(keepBtn) < opts.btns.length) btnSel.value = keepBtn;
  cmdSel.title = opts.cmds.length ? ("已配置 " + opts.cmds.length + " 个触发入口") : "当前画布暂无触发节点";
  btnSel.title = opts.btns.length ? ("已配置 " + opts.btns.length + " 个按钮功能") : "当前画布暂无按钮定义";
}
function tgbAddNode(type, x, y) {
  const spec = tgbNodeSpec(type);
  const p = {};
  (spec.fields || []).forEach(function (f) { if (f.value !== undefined) p[f.key] = f.value; });
  const n = { id: "n" + Math.random().toString(36).slice(2, 9), type: type,
    x: Math.round(x), y: Math.round(y), label: spec.name, params: p };
  tgbGraph().nodes.push(n);
  TGB.selectedId = n.id; TGB.selectedEdge = "";
  TGB.dirty = true;
  tgbRenderCanvas(); tgbRenderInspector(); tgbMarkDirty();
  return n;
}
function tgbNodeSummary(n) {
  const spec = tgbNodeSpec(n.type);
  const f = (spec.fields || [])[0];
  const v = f ? (n.params || {})[f.key] : "";
  if (!v) return '<span style="opacity:.6">点击右侧配置参数</span>';
  return '<span class="tgb-k">' + tgbEsc(f.label) + "</span>" +
    '<span class="tgb-v">' + tgbEsc(String(v).slice(0, 90)) + "</span>";
}
function tgbNodeHtml(n) {
  const spec = tgbNodeSpec(n.type);
  const isCond = n.type === "logic.condition";
  return '<div class="tgb-node' + (TGB.selectedId === n.id ? " sel" : "") +
    '" data-id="' + tgbEsc(n.id) + '" style="left:' + n.x + "px;top:" + n.y +
    "px;--tgb-color:" + tgbEsc(spec.color) + '">' +
    '<span class="tgb-port in" data-port="in" title="输入：从输出圆点拖线到这里"></span>' +
    '<div class="tgb-n-head"><i class="bi ' + tgbEsc(spec.icon) + '"></i><b>' +
      tgbEsc(n.label || spec.name) + '</b><button class="tgb-n-x" data-del="' + tgbEsc(n.id) +
      '" title="删除节点">×</button></div>' +
    '<div class="tgb-n-body">' + tgbNodeSummary(n) + "</div>" +
    '<span class="tgb-port out" data-port="out" title="拖线连接到下一个节点"></span>' +
    (isCond ? '<span class="tgb-port-tag yes">是</span><span class="tgb-port yes" data-port="yes"></span>' +
      '<span class="tgb-port-tag no">否</span><span class="tgb-port no" data-port="no"></span>' : "") +
    "</div>";
}
function tgbPortPos(nodeEl, n, port) {
  const el = nodeEl.querySelector(".tgb-port." + port);
  if (!el) return null;
  return { x: Number(n.x || 0) + el.offsetLeft + el.offsetWidth / 2,
           y: Number(n.y || 0) + el.offsetTop + el.offsetHeight / 2 };
}
function tgbWireD(a, b) {
  const dx = Math.max(45, Math.abs(b.x - a.x) * 0.55);
  return "M " + a.x + " " + a.y + " C " + (a.x + dx) + " " + a.y + ", " +
    (b.x - dx) + " " + b.y + ", " + b.x + " " + b.y;
}
function tgbApplyTransform() {
  const c = $("tgbCanvas");
  if (c) c.style.transform = "translate(" + TGB.panX + "px," + TGB.panY +
    "px) scale(" + TGB.scale + ")";
  const z = $("tgbZoom");
  if (z) z.textContent = Math.round(TGB.scale * 100) + "%";
}
function tgbDrawWiresOnly() {
  const nbox = $("tgbNodes"), svg = $("tgbWires");
  if (!nbox || !svg) return;
  const g = tgbGraph();
  const posMap = {};
  g.nodes.forEach(function (n) {
    const el = nbox.querySelector('.tgb-node[data-id="' + n.id + '"]');
    if (!el) return;
    posMap[n.id] = { in: tgbPortPos(el, n, "in"), out: tgbPortPos(el, n, "out"),
      yes: tgbPortPos(el, n, "yes"), no: tgbPortPos(el, n, "no") };
  });
  svg.innerHTML = g.edges.map(function (e) {
    const from = posMap[e.from], to = posMap[e.to];
    if (!from || !to || !to.in) return "";
    const p = from[e.branch || "out"] || from.out;
    if (!p) return "";
    const cls = "tgb-wire" + (e.branch === "yes" ? " yes" : e.branch === "no" ? " no" : "") +
      (TGB.selectedEdge === e.id ? " sel" : "");
    const d = tgbWireD(p, to.in);
    return '<path class="' + cls + '" d="' + d + '"></path>' +
      '<path class="tgb-wire-hit" data-edge="' + tgbEsc(e.id) + '" d="' + d + '"></path>';
  }).join("") + (TGB.tmpWire ? '<path class="tgb-tmp-wire" d="' + TGB.tmpWire + '"></path>' : "");
}
function tgbRenderCanvas() {
  const nbox = $("tgbNodes");
  if (!nbox) return;
  nbox.innerHTML = tgbGraph().nodes.map(tgbNodeHtml).join("");
  tgbDrawWiresOnly();
  tgbApplyTransform();
  tgbRefreshTestOptions();
}
function tgbStagePoint(e) {
  const rect = $("tgbStage").getBoundingClientRect();
  return { x: (e.clientX - rect.left - TGB.panX) / TGB.scale,
           y: (e.clientY - rect.top - TGB.panY) / TGB.scale };
}
function tgbMarkDirty() {
  TGB.dirty = true;
  const st = $("tgbStatus");
  if (st) { st.className = "tgb-status err"; st.textContent = "有未保存更改"; }
}

/* ---------------- 属性面板 ---------------- */
function tgbRenderInspector() {
  const box = $("tgbInspector");
  if (!box) return;
  const d = TGB.draft || { graph: { nodes: [] } };
  const n = (tgbGraph().nodes || []).find(function (x) { return x.id === TGB.selectedId; });
  if (!n) {
    box.innerHTML = '<div class="tgb-ins-hd"><i class="bi bi-diagram-3"></i> 节点属性</div>' +
      '<div class="tgb-ins-desc">点击画布节点编辑参数；从左侧拖入节点、从右侧圆点拖到左侧圆点即可连线；选中后按 Delete 删除。</div>' +
      '<div class="tgb-help-card"><b>当前流程</b><br>' +
      tgbGraph().nodes.length + " 个节点 · " + tgbGraph().edges.length + " 条连线<br><br>" +
      "<b>可用模板变量</b><br>" + (TGB.meta.variables || []).map(function (v) {
        return '<span class="tgb-var">{{' + tgbEsc(v) + "}}</span>";
      }).join("") + "<br><br><b>小贴士</b><br>条件节点有「是 / 否」两个输出端口；" +
      "AI 节点未填 API Key 时会直接把提示词作为回复，方便先跑通流程。" +
      "<br><br>Webhook 端点：<code>/api/tgbot/hook/" + tgbEsc(d.id || "<bot_id>") + "</code>" +
      "</div>";
    return;
  }
  const spec = tgbNodeSpec(n.type);
  const p = n.params || {};
  const fields = (spec.fields || []).map(function (f) {
    const val = tgbEsc(p[f.key] == null ? (f.value || "") : p[f.key]);
    let ctl;
    if (f.type === "textarea") {
      ctl = '<textarea data-k="' + tgbEsc(f.key) + '" placeholder="' + tgbEsc(f.placeholder || "") +
        '" rows="' + (f.rows || 3) + '">' + val + "</textarea>";
    } else if (f.type === "select") {
      const isDb = f.options_key === "db_conns";
      const dbList = (TGB.meta && TGB.meta.db_conns) || [];
      const opts = isDb ? [""].concat(dbList.map(function (c) { return String(c.id); })) : (f.options || []);
      const optLabel = function (o) {
        if (isDb) {
          if (!o) return "内置保存表（tgbot_saved）";
          const c = dbList.find(function (x) { return String(x.id) === String(o); });
          return c ? (c.name + " · " + c.kind) : String(o);
        }
        return o || "（无）";
      };
      ctl = '<select data-k="' + tgbEsc(f.key) + '">' + opts.map(function (o) {
        return '<option value="' + tgbEsc(o) + '"' + (String(p[f.key] || f.value || "") === String(o) ? " selected" : "") +
          ">" + tgbEsc(optLabel(o)) + "</option>";
      }).join("") + "</select>";
    } else {
      ctl = '<input type="' + (f.type === "number" ? "number" : f.type === "password" ? "password" : "text") +
        '" data-k="' + tgbEsc(f.key) + '" value="' + val + '" placeholder="' + tgbEsc(f.placeholder || "") + '">';
    }
    return '<div class="tgb-field"><label>' + tgbEsc(f.label) + "</label>" + ctl + "</div>";
  }).join("");
  const hookTip = n.type === "trigger.webhook"
    ? '<div class="tgb-field"><label>Webhook 触发地址</label>' +
      '<div style="display:flex;gap:6px;align-items:center">' +
      '<code id="tgbHookUrl" style="flex:1;word-break:break-all;font-size:11px">' +
      tgbEsc((location.origin || "") + "/api/tgbot/hook/" + (d.id || "<bot_id>")) + "</code>" +
      '<button class="tgb-btn" id="tgbCopyHook" title="复制完整地址" style="flex:none">' +
      '<i class="bi bi-clipboard"></i></button></div>' +
      '<div class="tgb-ins-desc" style="margin-top:6px">外部系统 POST 发送 JSON（如 <code>{"text":"消息内容","chat_id":"目标会话"}</code>）即可触发本节点；默认需登录会话或 API Token（Bearer / X-API-Token），也可在后台接口模块将该接口设为公开。</div>' +
      '<button class="tgb-btn" id="tgbHookTry" style="margin-top:6px"><i class="bi bi-lightning-charge"></i> 模拟 Webhook 触发</button></div>'
    : "";
  const saveDbTip = n.type === "action.save_db"
    ? '<div class="tgb-field"><label>字段名自动匹配</label>' +
      '<div class="tgb-ins-desc" style="margin:0 0 6px">按目标表列名自动填值（支持 text / chat_id / first_name / username / message_id / 当前时间，以及「内容 / 聊天ID / 昵称 / 创建时间」等中文列名和 vars.名称），无需手填映射；「额外 / 覆盖字段」可补充或覆盖个别列。</div>' +
      '<button class="tgb-btn" id="tgbDbPreview"><i class="bi bi-table"></i> 查看自动匹配字段</button>' +
      '<div id="tgbDbPreviewOut" style="margin-top:6px"></div></div>'
    : "";
  box.innerHTML = '<div class="tgb-ins-hd" style="color:' + tgbEsc(spec.color) + '">' +
    '<i class="bi ' + tgbEsc(spec.icon) + '"></i>' + tgbEsc(spec.name) + "</div>" +
    '<div class="tgb-ins-desc">' + tgbEsc(spec.desc) + "</div>" +
    '<div class="tgb-field"><label>节点标题</label><input id="tgbNodeLabel" value="' +
      tgbEsc(n.label || spec.name) + '"></div>' + fields + hookTip + saveDbTip +
    '<button class="tgb-btn danger" id="tgbDelNode" style="margin-top:6px"><i class="bi bi-trash"></i> 删除该节点</button>';
  if (n.type === "trigger.webhook") {
    const copyBtn = $("tgbCopyHook");
    if (copyBtn) copyBtn.onclick = function () {
      const u = ($("tgbHookUrl") || {}).textContent || "";
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(u).then(function () { toast("已复制 Webhook 地址", "ok"); })
          .catch(function () { toast("复制失败，请手动选中地址复制", "err"); });
      } else { toast("请手动选中地址复制", "err"); }
    };
    const tryBtn = $("tgbHookTry");
    if (tryBtn) tryBtn.onclick = function () {
      const bottom = $("tgbBottom"); if (bottom) bottom.classList.remove("collapsed");
      TGB.bottomTab = "test";
      TGB.testMode = "webhook";
      TGB.testExtra = {};
      const textBox = $("tgbTestText");
      if (textBox && !(textBox.value || "").trim()) textBox.value = "Webhook 测试消息";
      if ($("tgbTestCmd")) $("tgbTestCmd").value = "";
      if ($("tgbTestBtn")) $("tgbTestBtn").value = "";
      tgbTest(true);
    };
  }
  if (n.type === "action.save_db") {
    const pv = $("tgbDbPreview");
    if (pv) pv.onclick = function () {
      const out = $("tgbDbPreviewOut");
      const ins = $("tgbInspector");
      const connEl = ins && ins.querySelector('select[data-k="conn"]');
      const tblEl = ins && ins.querySelector('input[data-k="table"]');
      const ovEl = ins && ins.querySelector('textarea[data-k="override"]');
      const conn = (connEl && connEl.value) || "";
      const table = (tblEl && tblEl.value) || "tgbot_saved";
      const override = (ovEl && ovEl.value) || "";
      if (out) out.innerHTML = '<span style="color:#838e9c">正在读取目标表字段…</span>';
      tgbApi("/api/tgbot/db_columns?conn=" + encodeURIComponent(conn) +
             "&table=" + encodeURIComponent(table)).then(function (r) {
        if (!out) return;
        if (!r || !r.ok) {
          out.innerHTML = '<span style="color:#fb7185">' +
            tgbEsc(tgbErr(r && r.error, "读取目标表字段失败")) + "</span>";
          return;
        }
        const cols = r.columns || [];
        let html = '<div style="font-size:11px;color:#8bc6f5;margin-bottom:4px">示例匹配（' +
          tgbEsc(r.table || table) + "，共 " + cols.length + " 列）</div>";
        html += cols.map(function (c) {
          return '<div style="font-size:11px;line-height:1.6;color:#c7d0da;word-break:break-all">' +
            "<b>" + tgbEsc(c.name) + '</b> <span style="color:#667180">← ' + tgbEsc(c.source) + "</span>" +
            '<div style="color:#838e9c;font-size:10px">示例：' + tgbEsc(String(c.value).slice(0, 60)) + "</div></div>";
        }).join("");
        if (r.skipped && r.skipped.length) {
          html += '<div style="font-size:10px;color:#667180;margin-top:4px">跳过（自增/默认值/未匹配）：' +
            tgbEsc(r.skipped.join(", ")) + "</div>";
        }
        if (override.trim()) {
          html += '<div style="font-size:10px;color:#fbbf24;margin-top:4px">预览未计入「额外 / 覆盖字段」，实际执行时以覆盖值为准。</div>';
        }
        out.innerHTML = html;
      }).catch(function (e) {
        if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(e, "读取失败")) + "</span>";
      });
    };
  }
}

/* ---------------- 画布交互绑定 ---------------- */
function tgbBindWorkbench() {
  if ($("tgbRoot") && $("tgbRoot").dataset.bound === "1") return;
  const root = $("tgbRoot");
  if (root) root.dataset.bound = "1";

  const on = function (id, ev, fn) { const el = $(id); if (el) el.addEventListener(ev, fn); };
  on("tgbBotSelect", "change", function (e) { tgbSelectBot(e.target.value); });
  on("tgbName", "input", function (e) { if (TGB.draft) { TGB.draft.name = e.target.value; tgbMarkDirty(); } });
  on("tgbType", "change", function (e) {
    if (!TGB.draft) return;
    const t = e.target.value;
    TGB.draft.bot_type = t;
    const tpl = (TGB.meta.templates || {})[t];
    if (tpl) {
      // 切换模板即时生成对应节点流，之后仍可在画布上自由拖动 / 改连线
      TGB.draft.graph = JSON.parse(JSON.stringify(tpl));
      TGB.selectedId = ""; TGB.selectedEdge = "";
      TGB.panX = 0; TGB.panY = 0; TGB.scale = 1;
      tgbRenderApp();
      tgbMarkDirty();
      toast("已生成「" + tgbTypeInfo(t).name + "」模板画布，可继续拖动编辑", "ok");
    } else {
      tgbMarkDirty();
      toast("类型已更改，保存后生效；节点图可继续自由拖动编辑", "ok");
    }
  });
  on("tgbSettings", "click", tgbOpenSettings);
  on("tgbNewInline", "click", tgbWizard);
  on("tgbSave", "click", tgbSave);
  on("tgbToggle", "click", tgbToggle);
  on("tgbZoomIn", "click", function () { TGB.scale = Math.min(1.8, TGB.scale * 1.15); tgbApplyTransform(); });
  on("tgbZoomOut", "click", function () { TGB.scale = Math.max(.35, TGB.scale / 1.15); tgbApplyTransform(); });
  on("tgbZoomFit", "click", function () { TGB.scale = 1; TGB.panX = 0; TGB.panY = 0; tgbApplyTransform(); });
  on("tgbAutoLayout", "click", tgbAutoLayout);
  on("tgbClear", "click", function () {
    tgbGraph().nodes = []; tgbGraph().edges = [];
    TGB.selectedId = ""; TGB.selectedEdge = ""; tgbMarkDirty();
    tgbRenderCanvas(); tgbRenderInspector();
  });
  on("tgbTestCmd", "change", function (e) {
    TGB.testExtra = {};
    if (e.target.value === "") { TGB.testMode = "message"; return; }
    const it = tgbTestOptions().cmds[Number(e.target.value)];
    if (!it) return;
    const box = $("tgbTestText");
    if (it.isWebhook) {
      if (box && !(box.value || "").trim()) box.value = "Webhook 测试消息";
      TGB.testMode = "webhook";
    } else {
      if (box) box.value = it.value;
      TGB.testMode = "message";
      if (it.isMedia) {
        const mt = it.mediaType && it.mediaType !== "any" ? it.mediaType : "photo";
        TGB.testExtra = { media_type: mt, file_id: it.fileId || "TEST_FILE_ID",
          file_name: it.fileName || it.value || "", caption: it.value || "" };
      } else if (it.isNewMember) {
        TGB.testExtra = { type: "newmember", member_names: it.memberNames || it.value || "" };
      }
    }
    if ($("tgbTestBtn")) $("tgbTestBtn").value = "";
  });
  on("tgbTestBtn", "change", function (e) {
    TGB.testExtra = {};
    if (e.target.value === "") { TGB.testMode = "message"; return; }
    const it = tgbTestOptions().btns[Number(e.target.value)];
    if (!it) return;
    const box = $("tgbTestText"); if (box) box.value = it.kind === "callback" ? it.value : it.text;
    TGB.testMode = it.kind;
    if ($("tgbTestCmd")) $("tgbTestCmd").value = "";
  });
  on("tgbTestText", "input", function () {
    TGB.testMode = "message";
    TGB.testExtra = {};
    if ($("tgbTestCmd")) $("tgbTestCmd").value = "";
    if ($("tgbTestBtn")) $("tgbTestBtn").value = "";
  });
  on("tgbPalSearch", "input", function (e) {
    TGB.palKeyword = e.target.value || "";
    tgbRenderPalette();
  });
  on("tgbTestDry", "click", function () { tgbTest(true); });
  on("tgbTestReal", "click", function () { tgbTest(false); });
  on("tgbBottomFold", "click", function () {
    const collapsed = $("tgbBottom").classList.toggle("collapsed");
    const rz = $("tgbResizer");
    if (rz) rz.classList.toggle("hidden", collapsed);
  });
  [["tgbTabTest", "test"], ["tgbTabLogs", "logs"], ["tgbTabSaved", "saved"]].forEach(function (x) {
    on(x[0], "click", function () {
      TGB.bottomTab = x[1];
      $("tgbBottom").classList.remove("collapsed");
      const rz = $("tgbResizer");
      if (rz) rz.classList.remove("hidden");
      $("tgbTestPane").style.display = x[1] === "test" ? "" : "none";
      $("tgbLogsPane").style.display = x[1] === "logs" ? "" : "none";
      $("tgbSavedPane").style.display = x[1] === "saved" ? "" : "none";
      $("tgbTabTest").classList.toggle("tab-active", x[1] === "test");
      $("tgbTabLogs").classList.toggle("tab-active", x[1] === "logs");
      $("tgbTabSaved").classList.toggle("tab-active", x[1] === "saved");
      if (x[1] === "logs" && TGB.currentId) tgbLoadLogs(TGB.currentId);
      if (x[1] === "saved" && TGB.currentId) tgbLoadSaved(TGB.currentId);
    });
  });

  const pal = $("tgbPalette");
  if (pal && pal.dataset.bound !== "1") {
    pal.dataset.bound = "1";
    // 使用鼠标事件自实现拖入（不依赖 HTML5 dataTransfer）：
    // 原生拖放在部分浏览器/主题下会出现 drop 丢失、拖拽态卡住等问题。
    pal.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      const it = e.target.closest(".tgb-pal-item");
      if (!it) return;
      e.preventDefault();
      TGB.palDrag = { type: it.dataset.type, sx: e.clientX, sy: e.clientY, started: false };
    });
  }

  const stage = $("tgbStage");
  if (stage && stage.dataset.bound !== "1") {
    stage.dataset.bound = "1";
    stage.addEventListener("wheel", function (e) {
      e.preventDefault();
      const before = tgbStagePoint(e);
      const rect = stage.getBoundingClientRect();
      TGB.scale = Math.max(.35, Math.min(1.8, TGB.scale * (e.deltaY < 0 ? 1.1 : .9)));
      TGB.panX = (e.clientX - rect.left) - before.x * TGB.scale;
      TGB.panY = (e.clientY - rect.top) - before.y * TGB.scale;
      tgbApplyTransform();
    }, { passive: false });
    // 空白处按下：平移画布 / 取消选中
    stage.addEventListener("mousedown", function (e) {
      if (e.target.closest(".tgb-node") || e.target.closest(".tgb-stage-tools")) return;
      if (e.button !== 0 && e.button !== 1) return;
      TGB.panStart = { x: e.clientX, y: e.clientY, px: TGB.panX, py: TGB.panY, moved: false };
      TGB.selectedId = ""; TGB.selectedEdge = "";
      tgbRenderCanvas(); tgbRenderInspector();
    });
  }

  const nbox = $("tgbNodes");
  if (nbox && nbox.dataset.bound !== "1") {
    nbox.dataset.bound = "1";
    nbox.addEventListener("mousedown", function (e) {
      const del = e.target.closest("[data-del]");
      if (del) {
        e.stopPropagation();
        tgbDeleteNode(del.dataset.del);
        return;
      }
      const port = e.target.closest(".tgb-port");
      if (port) {
        e.stopPropagation(); e.preventDefault();
        const nodeEl = port.closest(".tgb-node");
        TGB.linkFrom = { id: nodeEl.dataset.id, branch: port.dataset.port === "out" ? "" : port.dataset.port };
        const p = tgbPortPos(nodeEl, tgbGraph().nodes.find(function (x) { return x.id === nodeEl.dataset.id; }),
          port.dataset.port);
        TGB.tmpWire = p ? tgbWireD(p, tgbStagePoint(e)) : null;
        tgbRenderCanvas();
        return;
      }
      const nodeEl = e.target.closest(".tgb-node");
      if (!nodeEl || !e.target.closest(".tgb-n-head")) return;
      const n = tgbGraph().nodes.find(function (x) { return x.id === nodeEl.dataset.id; });
      if (!n) return;
      e.preventDefault();
      TGB.selectedId = n.id; TGB.selectedEdge = "";
      TGB.dragNode = { id: n.id, sx: e.clientX, sy: e.clientY, x: Number(n.x || 0), y: Number(n.y || 0), moved: false };
      tgbRenderCanvas(); tgbRenderInspector();
    });
  }

  const svg = $("tgbWires");
  if (svg && svg.dataset.bound !== "1") {
    svg.dataset.bound = "1";
    svg.addEventListener("click", function (e) {
      const hit = e.target.closest(".tgb-wire-hit");
      TGB.selectedEdge = hit ? hit.dataset.edge : "";
      TGB.selectedId = "";
      tgbRenderCanvas(); tgbRenderInspector();
    });
  }

  const ins = $("tgbInspector");
  if (ins && ins.dataset.bound !== "1") {
    ins.dataset.bound = "1";
    ins.addEventListener("input", function (e) {
      const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
      if (!n) return;
      if (e.target.id === "tgbNodeLabel") {
        n.label = e.target.value;
        tgbRenderCanvas(); tgbMarkDirty();
        return;
      }
      const k = e.target.dataset.k;
      if (!k) return;
      n.params = n.params || {};
      n.params[k] = e.target.value;
      tgbMarkDirty();
      if (k === (tgbNodeSpec(n.type).fields[0] || {}).key) tgbRenderCanvas();
    });
    ins.addEventListener("change", function (e) {
      const n = tgbGraph().nodes.find(function (x) { return x.id === TGB.selectedId; });
      if (n && e.target.dataset.k) {
        n.params = n.params || {};
        n.params[e.target.dataset.k] = e.target.value;
        tgbRenderCanvas(); tgbMarkDirty();
      }
    });
    ins.addEventListener("click", function (e) {
      if (e.target.closest("#tgbDelNode")) tgbDeleteNode(TGB.selectedId);
    });
  }
}

/* ---------------- 节点库 → 画布：鼠标自定义拖放 ---------------- */
function tgbPalDragClean() {
  TGB.palDrag = null;
  document.body.classList.remove("tgb-dragging");
  const g = $("tgbPalGhost"); if (g) g.remove();
  const st = $("tgbStage"); if (st) st.classList.remove("drop-active");
}
function tgbPalGhostShow(d, e) {
  let g = $("tgbPalGhost");
  if (!g) {
    g = document.createElement("div");
    g.id = "tgbPalGhost";
    g.className = "tgb-pal-ghost";
    document.body.appendChild(g);
  }
  const spec = tgbNodeSpec(d.type);
  if (g.dataset.type !== d.type) {
    g.dataset.type = d.type;
    g.style.setProperty("--tgb-color", spec.color || "#52b6ff");
    g.innerHTML = '<i class="bi ' + tgbEsc(spec.icon) + '"></i><span>' + tgbEsc(spec.name) + "</span>";
  }
  g.style.left = (e.clientX + 14) + "px";
  g.style.top = (e.clientY + 12) + "px";
  const st = $("tgbStage");
  if (st) {
    const hit = document.elementFromPoint(e.clientX, e.clientY);
    st.classList.toggle("drop-active", !!(hit && hit.closest && hit.closest("#tgbStage")));
  }
}

function tgbDragStateClean() {
  tgbPalDragClean();
  TGB.dragNode = null; TGB.linkFrom = null; TGB.tmpWire = null; TGB.panStart = null;
}

/* 全局拖动 / 拉线 / 键盘删除（只绑定一次） */
if (!window.__tgbGlobalBound) {
  window.__tgbGlobalBound = true;
  // 记录鼠标按下状态：异步刷新侧栏时避让，防止在拖动中途销毁 DOM 造成拖放锁定
  document.addEventListener("mousedown", function () { TGB.pointerDown = true; }, true);
  window.addEventListener("mouseup", function () {
    TGB.pointerDown = false;
    if (TGB.pendingSideRefresh) { TGB.pendingSideRefresh = false; tgbRenderSide(); }
  }, true);
  // 禁止 TG Bot 区域内触发浏览器原生 HTML5 拖放 / 文本拖拽（会导致松手后页面卡死）
  document.addEventListener("dragstart", function (e) {
    const t = e.target;
    if (t && t.closest && t.closest(".tgb-app, #tgbBotList, .tgb-wizard")) e.preventDefault();
  }, true);
  document.addEventListener("dragend", tgbDragStateClean, true);
  // 悬浮设置框内字段用事件委托同步（弹窗每次打开会重建 DOM）
  document.addEventListener("input", function (e) {
    if (!TGB.draft) return;
    if (e.target.id === "tgbToken") { TGB.draft.token = e.target.value; tgbMarkDirty(); }
    else if (e.target.id === "tgbApiBase") { TGB.draft.api_base = e.target.value; tgbMarkDirty(); }
    else if (e.target.id === "tgbProxy") { TGB.draft.proxy = e.target.value; tgbMarkDirty(); }
  });
  document.addEventListener("click", function (e) {
    if (e.target.closest && e.target.closest("#tgbVerify")) tgbVerify();
    const eye = e.target.closest && e.target.closest("#tgbTokenEye");
    if (eye) {
      const t = $("tgbToken");
      if (t) {
        const show = t.classList.toggle("tgb-token-show");
        eye.innerHTML = '<i class="bi bi-' + (show ? "eye-slash" : "eye") + '"></i>';
      }
    }
  });
  document.addEventListener("mousemove", function (e) {
    // 工作台已切走但拖拽态残留时立即清理，避免影响其它区域鼠标操作
    if ((TGB.palDrag || TGB.dragNode || TGB.linkFrom || TGB.panStart) && !$("tgbRoot")) {
      tgbDragStateClean();
      return;
    }
    if (TGB.palDrag) {
      const d = TGB.palDrag;
      if (!d.started && Math.hypot(e.clientX - d.sx, e.clientY - d.sy) > 5) {
        d.started = true;
        document.body.classList.add("tgb-dragging");
      }
      if (d.started) tgbPalGhostShow(d, e);
      return;
    }
    if (TGB.dragNode) {
      const d = TGB.dragNode;
      const n = tgbGraph().nodes.find(function (x) { return x.id === d.id; });
      if (n) {
        const dx = (e.clientX - d.sx) / TGB.scale, dy = (e.clientY - d.sy) / TGB.scale;
        if (Math.abs(dx) > 2 || Math.abs(dy) > 2) d.moved = true;
        n.x = Math.round(d.x + dx); n.y = Math.round(d.y + dy);
        const el = $("tgbNodes").querySelector('.tgb-node[data-id="' + n.id + '"]');
        if (el) { el.style.left = n.x + "px"; el.style.top = n.y + "px"; }
        tgbDrawWiresOnly();
      }
      return;
    }
    if (TGB.linkFrom) {
      const g = tgbGraph();
      const n = g.nodes.find(function (x) { return x.id === TGB.linkFrom.id; });
      const nodeEl = $("tgbNodes").querySelector('.tgb-node[data-id="' + TGB.linkFrom.id + '"]');
      const p = n && nodeEl ? tgbPortPos(nodeEl, n, TGB.linkFrom.branch || "out") : null;
      TGB.tmpWire = p ? tgbWireD(p, tgbStagePoint(e)) : null;
      tgbDrawWiresOnly();
      return;
    }
    if (TGB.panStart) {
      TGB.panX = TGB.panStart.px + (e.clientX - TGB.panStart.x);
      TGB.panY = TGB.panStart.py + (e.clientY - TGB.panStart.y);
      if (Math.abs(e.clientX - TGB.panStart.x) > 2) TGB.panStart.moved = true;
      tgbApplyTransform();
    }
  });
  document.addEventListener("mouseup", function (e) {
    if (TGB.palDrag) {
      const d = TGB.palDrag;
      const st = $("tgbStage");
      if (d.started) {
        const hit = document.elementFromPoint(e.clientX, e.clientY);
        if (st && hit && hit.closest && hit.closest("#tgbStage")) {
          const p = tgbStagePoint(e);
          tgbAddNode(d.type, p.x - 100, p.y - 20);
        }
      } else if (st) {
        // 单击节点库：在画布可见区域中偏左上的位置快速添加
        const r = st.getBoundingClientRect();
        const p = tgbStagePoint({ clientX: r.left + 180 + Math.random() * 120,
                                  clientY: r.top + 120 + Math.random() * 140 });
        tgbAddNode(d.type, p.x, p.y);
      }
      tgbPalDragClean();
      return;
    }
    if (TGB.dragNode) {
      if (TGB.dragNode.moved) tgbMarkDirty();
      TGB.dragNode = null;
    }
    if (TGB.linkFrom) {
      const from = TGB.linkFrom;
      const el = document.elementFromPoint(e.clientX, e.clientY);
      const port = el && el.closest ? el.closest(".tgb-port.in") : null;
      if (port) {
        const to = port.closest(".tgb-node").dataset.id;
        const g = tgbGraph();
        const exists = g.edges.some(function (x) {
          return x.from === from.id && x.to === to && (x.branch || "") === (from.branch || "");
        });
        if (!exists && to !== from.id) {
          g.edges.push({ id: "e" + Math.random().toString(36).slice(2, 9),
            from: from.id, to: to, branch: from.branch || "" });
          tgbMarkDirty();
        }
      }
      TGB.linkFrom = null; TGB.tmpWire = null;
      tgbRenderCanvas(); tgbRenderInspector();
    }
    if (TGB.panStart) TGB.panStart = null;
  });
  document.addEventListener("keydown", function (e) {
    if (!findTab(TGB_VIEW_PATH) || !active || active.path !== TGB_VIEW_PATH) return;
    if (e.key !== "Delete" && e.key !== "Backspace") return;
    const tag = (e.target && e.target.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    if (TGB.selectedId) { e.preventDefault(); tgbDeleteNode(TGB.selectedId); }
    else if (TGB.selectedEdge) {
      e.preventDefault();
      const g = tgbGraph();
      g.edges = g.edges.filter(function (x) { return x.id !== TGB.selectedEdge; });
      TGB.selectedEdge = ""; tgbMarkDirty(); tgbRenderCanvas(); tgbRenderInspector();
    }
  });
  window.addEventListener("blur", function () {
    TGB.pointerDown = false;
    if (TGB.pendingSideRefresh) { TGB.pendingSideRefresh = false; tgbRenderSide(); }
    tgbDragStateClean();
  });
}

function tgbDeleteNode(id) {
  const g = tgbGraph();
  g.nodes = g.nodes.filter(function (x) { return x.id !== id; });
  g.edges = g.edges.filter(function (x) { return x.from !== id && x.to !== id; });
  if (TGB.selectedId === id) TGB.selectedId = "";
  tgbMarkDirty(); tgbRenderCanvas(); tgbRenderInspector();
}
function tgbAutoLayout() {
  const g = tgbGraph(), nodes = g.nodes || [], edges = g.edges || [];
  if (!nodes.length) return;
  const out = {}, indeg = {};
  nodes.forEach(function (n) { out[n.id] = []; indeg[n.id] = 0; });
  edges.forEach(function (e) {
    if (out[e.from] && indeg[e.to] !== undefined) { out[e.from].push(e.to); indeg[e.to]++; }
  });
  const layer = {}, q = [];
  nodes.forEach(function (n) { if (!indeg[n.id]) { layer[n.id] = 0; q.push(n.id); } });
  let guard = 0;
  while (q.length && guard++ < 500) {
    const id = q.shift();
    (out[id] || []).forEach(function (to) {
      layer[to] = Math.max(layer[to] || 0, (layer[id] || 0) + 1);
      indeg[to]--;
      if (!indeg[to]) q.push(to);
    });
  }
  nodes.forEach(function (n) { if (layer[n.id] === undefined) layer[n.id] = 0; });
  const buckets = {};
  nodes.forEach(function (n) {
    const l = layer[n.id]; (buckets[l] = buckets[l] || []).push(n);
  });
  Object.keys(buckets).forEach(function (k) {
    buckets[k].forEach(function (n, i) { n.x = 60 + Number(k) * 290; n.y = 70 + i * 160; });
  });
  TGB.scale = Math.min(TGB.scale, .9); TGB.panX = 0; TGB.panY = 0;
  tgbMarkDirty(); tgbRenderCanvas();
  toast("已按流程层次自动整理节点", "ok");
}

/* ---------------- 保存 / 启停 / 验证 / 测试 / 日志 ---------------- */
function tgbSave() {
  const d = TGB.draft;
  if (!d) return Promise.resolve(null);
  const name = (d.name || "").trim();
  if (!name) { toast("请填写 Bot 名称", "err"); return Promise.resolve(null); }
  const body = { name: name, bot_type: d.bot_type, token: d.token,
    api_base: d.api_base, proxy: d.proxy, graph: tgbGraph() };
  const p = d.id ? tgbApi("/api/tgbot/bots/" + encodeURIComponent(d.id), body, "PUT")
                 : tgbApi("/api/tgbot/bots", body, "POST");
  return p.then(function (res) {
    if (!res || !res.ok) { toast(tgbErr(res && res.error, "保存失败，请稍后重试"), "err"); return null; }
    TGB.currentId = res.bot.id;
    TGB.dirty = false;
    toast("已保存「" + name + "」", "ok");
    return tgbLoadBots(true).then(function () { tgbSelectBot(TGB.currentId); return res.bot; });
  });
}
function tgbToggle() {
  const d = TGB.draft;
  if (!d || !d.id) { toast("请先保存 Bot 再启用", "err"); return; }
  tgbApi("/api/tgbot/bots/" + encodeURIComponent(d.id) + "/toggle",
    { enabled: !d.enabled }, "POST").then(function (res) {
    if (!res || !res.ok) { toast(tgbErr(res && res.error, "操作失败，请稍后重试"), "err"); return; }
    toast(d.enabled ? "已停用轮询" : "已启用轮询（后台自动 getUpdates）", "ok");
    tgbLoadBots(true);
  });
}
function tgbCfgStatusSet(cls, text) {
  [$("tgbStatus"), $("tgbCfgStatus")].forEach(function (st) {
    if (st) { st.className = "tgb-status" + (cls ? " " + cls : ""); st.textContent = text; }
  });
}
function tgbVerify() {
  const d = TGB.draft;
  if (!d || !d.id) { toast("请先保存 Bot 再验证 Token", "err"); return; }
  tgbCfgStatusSet("", "验证中…");
  tgbApi("/api/tgbot/bots/" + encodeURIComponent(d.id) + "/verify", {}, "POST").then(function (res) {
    if (!res || !res.ok) {
      const msg = tgbErr(res && res.error, "请检查 Token、代理与网络设置");
      tgbCfgStatusSet("err", "验证失败：" + msg.slice(0, 24));
      toast(msg, "err");
      return;
    }
    tgbCfgStatusSet("ok", "@" + (res.username || res.first_name || "ok"));
    toast("Token 有效：" + (res.username ? "@" + res.username : res.first_name || "OK"), "ok");
  });
}
function tgbTest(dry) {
  const d = TGB.draft;
  if (!d) return;
  const text = ($("tgbTestText").value || "").trim() || "/start";
  const chat = ($("tgbTestChat").value || "").trim();
  const out = $("tgbOut");
  if (out) out.innerHTML = '<span style="color:#838e9c">正在' + (dry ? "推演" : "发送") + "…</span>";
  // 有未保存改动时先落库，保证推演/触发跑的是当前画布，而不是上次保存的旧图
  const saveP = (!d.id || TGB.dirty) ? tgbSave() : Promise.resolve(d);
  saveP.then(function (saved) {
    if (!saved || !saved.id) { if (out) out.innerHTML = "请先保存 Bot"; return; }
    const isCb = TGB.testMode === "callback";
    const isHook = TGB.testMode === "webhook";
    const body = { text: text, chat_id: chat, dry_run: !!dry,
      source: isHook ? "webhook" : "",
      type: isCb ? "callback" : "message", callback: isCb ? text : "" };
    Object.assign(body, TGB.testExtra || {});
    return tgbApi("/api/tgbot/bots/" + encodeURIComponent(saved.id) + "/test", body, "POST");
  }).then(function (res) {
    if (!res || !res.ok) {
      if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(res && res.error, "测试失败，请稍后重试")) + "</span>";
      return;
    }
    const steps = res.steps || [];
    let html = '<div style="color:#8bc6f5;margin-bottom:6px">' +
      (dry ? "推演" : "真实发送") + (res.matched ? " · 匹配到触发节点" : " · 无匹配触发节点") +
      (res.error ? ' · <span style="color:#fb7185">' + tgbEsc(tgbErr(res.error, "执行出错，请检查节点配置")) + "</span>" : "") + "</div>";
    if (!steps.length) html += '<div style="color:#838e9c">没有节点被执行，请检查触发器配置。</div>';
    steps.forEach(function (s) {
      const isErr = s.status === "err";
      html += '<div class="tgb-step' + (isErr ? " err" : "") + '">' +
        '<span class="badge">' + tgbEsc(s.node || s.type) + "</span>" +
        '<span class="detail">' + tgbEsc(isErr ? tgbErr(s.detail, "节点执行出错，请检查参数配置") : (s.detail || s.status)) + "</span></div>";
    });
    if (out) out.innerHTML = html;
    if (TGB.currentId) tgbLoadLogs(TGB.currentId);
    if (TGB.currentId && !dry && TGB.bottomTab === "saved") tgbLoadSaved(TGB.currentId);
  }).catch(function (e) {
    if (out) out.innerHTML = '<span style="color:#fb7185">' + tgbEsc(tgbErr(e, "测试失败，请检查网络或服务状态后重试")) + "</span>";
  });
}
function tgbLoadLogs(id) {
  const box = $("tgbLogsPane");
  if (!box || !id) return;
  tgbApi("/api/tgbot/logs?bot_id=" + encodeURIComponent(id) + "&limit=100").then(function (d) {
    if (!d || !d.ok) return;
    TGB.logs = d.logs || [];
    box.innerHTML = TGB.logs.length ? TGB.logs.map(function (l) {
      return '<div class="tgb-log-line"><span class="tm">' + tgbTime(l.created_at) + "</span>" +
        '<span class="dir ' + tgbEsc(l.direction) + '">' + tgbEsc(l.direction) + "</span>" +
        '<span class="msg">' + tgbEsc(l.text || l.detail || "") +
        (l.chat_id ? ' <span style="color:#667180">[' + tgbEsc(l.chat_id) + "]</span>" : "") +
        "</span></div>";
    }).join("") : '<span style="color:#838e9c">暂无运行日志</span>';
  });
}
function tgbLoadSaved(id) {
  const box = $("tgbSavedPane");
  if (!box || !id) return;
  tgbApi("/api/tgbot/saved?bot_id=" + encodeURIComponent(id) + "&limit=100").then(function (d) {
    if (!d || !d.ok) {
      box.innerHTML = '<div style="color:#fb7185">' + tgbEsc(tgbErr(d && d.error, "加载保存记录失败")) + "</div>";
      return;
    }
    const rows = d.saved || [];
    const kinds = {
      user_message: { name: "用户消息", color: "#38bdf8" },
      custom: { name: "自定义", color: "#a78bfa" },
      database: { name: "数据库", color: "#22d3ee" },
    };
    box.innerHTML = '<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px">' +
      '<span style="color:#8bc6f5">共 ' + rows.length + " 条保存记录</span>" +
      '<button class="tgb-btn" id="tgbSavedRefresh" style="padding:1px 8px;font-size:11px"><i class="bi bi-arrow-clockwise"></i> 刷新</button></div>' +
      (rows.length ? rows.map(function (r) {
        const k = kinds[r.kind] || { name: r.kind || "记录", color: "#94a3b8" };
        return '<div class="tgb-log-line"><span class="tm">' + tgbTime(r.created_at) + "</span>" +
          '<span style="color:' + k.color + ';font-weight:600;min-width:56px">' + tgbEsc(k.name) + "</span>" +
          '<span class="msg">' + (r.tag ? '<b style="color:#a5b4fc">[' + tgbEsc(r.tag) + "]</b> " : "") +
          tgbEsc(r.content || "") + (r.target ? ' <span style="color:#667180">→ ' + tgbEsc(r.target) + "</span>" : "") +
          (r.chat_id ? ' <span style="color:#667180">[' + tgbEsc(r.chat_id) + "]</span>" : "") +
          "</span></div>";
      }).join("") : '<span style="color:#838e9c">暂无保存记录：把「保存用户消息 / 自定义保存信息 / 数据库保存信息」卡片拖入画布并点「真实发送」即可落库。</span>');
    const rf = $("tgbSavedRefresh");
    if (rf) rf.addEventListener("click", function () { tgbLoadSaved(id); });
  });
}

/* ---------------- 侧栏初始化 ---------------- */
function tgbBindSidebar() {
  const on = function (id, ev, fn) { const e = $(id); if (e) e.addEventListener(ev, fn); };
  on("tgbNewBtn", "click", function () {
    tgbLoadMeta().then(tgbWizard);
  });
  on("tgbWorkbenchBtn", "click", function () { tgbOpenWorkbench(); });
  on("tgbRefresh", "click", function () {
    tgbLoadMeta(); tgbLoadBots();
  });
  on("tgbSearch", "input", function (e) { TGB.keyword = e.target.value; tgbRenderSide(); });
  const tabs = $("tgbFilterTabs");
  if (tabs && tabs.dataset.bound !== "1") {
    tabs.dataset.bound = "1";
    tabs.addEventListener("click", function (e) {
      const b = e.target.closest("button[data-f]");
      if (!b) return;
      TGB.filter = b.dataset.f;
      tabs.querySelectorAll("button").forEach(function (x) { x.classList.toggle("active", x === b); });
      tgbRenderSide();
    });
  }
  const list = $("tgbBotList");
  if (list && list.dataset.bound !== "1") {
    list.dataset.bound = "1";
    // 侧栏按钮不参与文本选中 / 原生拖拽，避免按住拖动时锁死浏览器
    list.addEventListener("mousedown", function (e) {
      if (e.target.closest && e.target.closest("button")) { e.preventDefault(); tgbDragStateClean(); }
    });
    list.addEventListener("click", function (e) {
      const op = e.target.closest("button[data-op]");
      const card = e.target.closest(".tgb-card");
      if (!card) return;
      const id = card.dataset.id, bot = tgbBotById(id);
      if (op) {
        e.stopPropagation();
        const kind = op.dataset.op;
        if (kind === "open") { tgbOpenWorkbench(id); return; }
        if (kind === "toggle") {
          tgbApi("/api/tgbot/bots/" + encodeURIComponent(id) + "/toggle",
            { enabled: !bot.enabled }, "POST").then(function (res) {
            if (!res || !res.ok) { toast(tgbErr(res && res.error, "操作失败，请稍后重试"), "err"); return; }
            toast(bot.enabled ? "已停用" : "已启用", "ok");
            tgbLoadBots(true);
            if (TGB.currentId === id) tgbSelectBot(id);
          });
          return;
        }
        if (kind === "copy") {
          tgbApi("/api/tgbot/bots/" + encodeURIComponent(id) + "/duplicate", {}, "POST").then(function (res) {
            if (!res || !res.ok) { toast(tgbErr(res && res.error, "复制失败，请稍后重试"), "err"); return; }
            toast("已复制 Bot", "ok"); tgbLoadBots(true);
          });
          return;
        }
        if (kind === "del") {
          Promise.resolve(uiConfirm("删除 Bot", "确定删除「" + bot.name + "」及其全部运行日志吗？此操作不可恢复。",
            "删除", true)).then(function (ok) {
            if (!ok) return;
            return tgbApi("/api/tgbot/bots/" + encodeURIComponent(id), {}, "DELETE").then(function (res) {
              if (!res || !res.ok) { toast(tgbErr(res && res.error, "删除失败，请稍后重试"), "err"); return; }
              toast("已删除 Bot", "ok");
              if (TGB.currentId === id) TGB.currentId = "";
              tgbLoadBots(true);
            });
          });
          return;
        }
      }
      tgbOpenWorkbench(id);
    });
  }
  // 打开面板时静默刷新（确保后台状态与多端改动同步）
  const act = $("actTgBot");
  if (act && act.dataset.bound !== "1") {
    act.dataset.bound = "1";
    act.addEventListener("click", function () { tgbLoadMeta(); tgbLoadBots(true); });
  }
}

(function tgbInit() {
  tgbBindResizer();
  tgbBindSidebar();
  tgbLoadMeta();
  tgbLoadBots(true);
  window.openTgBotWorkbench = tgbOpenWorkbench;
  window.tgbOpenBotById = tgbOpenWorkbench;
  window.tgbSideRefresh = function () { tgbLoadMeta(); tgbLoadBots(true); };
})();
