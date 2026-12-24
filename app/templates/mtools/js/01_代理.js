/* ============================================================================
 * 代理页：V2Ray / Xray 状态、连接 / 断开、节点快选、测速、代理地址复制、设置
 * 后端接口：app/routes/ide/v2ray.py（/api/v2ray/*）
 * ========================================================================== */

const P = {
  st: null,          // /api/v2ray/status
  traffic: null,     // /api/v2ray/traffic
  nodes: [],         // /api/v2ray/nodes
  metrics: {},       // 节点测速台账 {id: {ping, dl}}
  busy: "",          // "" / "start" / "stop"
  loading: false,
  shareOpen: false,
  pingBusy: false,
  lastAt: 0,
  nodesAt: 0,        // 节点列表上次拉取时间（轮询时不必每次都查库）
  subs: [],          // 订阅列表 /api/v2ray/subs
  subBusy: {},       // 单条订阅更新态 {id: true}
  subAllBusy: false, // 全部订阅更新中
  panel: "nodes",    // 当前显示的模块 tab：share / subs / nodes
  nodeView: { sort: "ping", hideTimeout: true },  // 节点列表显示设置
};

/* 节点列表显示设置：持久化到 localStorage（排序方式 / 是否隐藏超时节点） */
const NODE_SORTS = ["ping", "ping_desc", "name", "default"];
function proxyLoadNodeView() {
  let v = {};
  try { v = JSON.parse(localStorage.getItem("mtools.nodeView") || "{}") || {}; } catch (_) { v = {}; }
  return {
    sort: NODE_SORTS.indexOf(v.sort) >= 0 ? v.sort : "ping",
    hideTimeout: v.hideTimeout !== false,
  };
}
function proxySaveNodeView() {
  try { localStorage.setItem("mtools.nodeView", JSON.stringify(P.nodeView)); } catch (_) { /* 忽略 */ }
}
P.nodeView = proxyLoadNodeView();

/* 切换模块 tab：代理地址 / 订阅 / 节点快选（一次只显示一个，记住上次选择） */
function proxySetPanel(name, silent) {
  if (["share", "subs", "nodes"].indexOf(name) < 0) name = "nodes";
  P.panel = name;
  try { localStorage.setItem("mtools.proxyPanel", name); } catch (_) { /* 隐私模式忽略 */ }
  document.querySelectorAll("#p2Panels button[data-panel]").forEach(function (b) {
    const on = b.getAttribute("data-panel") === name;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  document.querySelectorAll("#pageProxy .panel[data-panel]").forEach(function (el) {
    el.hidden = el.getAttribute("data-panel") !== name;
  });
  if (!silent) {
    const c = $("content");
    if (c) c.scrollTop = 0;
  }
}

function proxyProtoIcon(p) {
  return ({
    vmess: "bi-shield-lock",
    vless: "bi-shield-check",
    trojan: "bi-fire",
    ss: "bi-record-circle",
    socks: "bi-diagram-3",
  })[String(p || "").toLowerCase()] || "bi-hdd-network";
}
function proxyProtoCls(p) { return "p-" + String(p || "x").toLowerCase(); }

function proxyPingOf(id) {
  const m = P.metrics[id];
  if (!m || typeof m.ping !== "number") return null;
  return m.ping;
}
/* 节点是否不可用：未测速（没有延迟记录）或测速超时 */
function proxyNodeUnavailable(id) {
  const ms = proxyPingOf(id);
  return ms === null || ms < 0;
}
function proxyPingCls(ms) {
  if (ms === null || ms === undefined) return "";
  if (ms < 0) return "bad";
  if (ms < 200) return "good";
  if (ms < 500) return "mid";
  if (ms < 1000) return "slow";
  return "bad";
}
function proxyRunning() { return !!(P.st && P.st.running); }
function proxyCurNodeId() {
  return (P.st && P.st.node && P.st.node.id) || "";
}
function proxyPickId() {
  if (proxyRunning()) return proxyCurNodeId();
  const s = (P.st && P.st.settings) || {};
  if (s.active_node && P.nodes.some(function (n) { return n.id === s.active_node; })) {
    return s.active_node;
  }
  return (P.nodes[0] || {}).id || "";
}
function proxyNodeById(id) {
  return P.nodes.filter(function (n) { return n.id === id; })[0] || null;
}

/* ==================================================================
   数据加载
   ================================================================== */
async function proxyLoad(silent) {
  if (P.loading) return;
  P.loading = true;
  // 节点 / 测速台账变化不频繁，轮询时 20 秒才拉一次；状态与实时网速每轮都拉
  const needNodes = !P.nodesAt || Date.now() - P.nodesAt > 20000;
  const res = await Promise.all([
    apiGet("/api/v2ray/status"),
    needNodes ? apiGet("/api/v2ray/nodes") : Promise.resolve(null),
    apiGet("/api/v2ray/traffic"),
    apiGet("/api/v2ray/subs"),
  ]);
  P.loading = false;
  P.lastAt = Date.now();
  const st = res[0], nd = res[1], tf = res[2], sb = res[3];
  if (st && !st.error) P.st = st;
  if (nd && !nd.error) {
    P.nodes = nd.nodes || [];
    P.metrics = nd.metrics || {};
    P.nodesAt = Date.now();
  }
  if (tf && !tf.error) P.traffic = tf;
  if (sb && !sb.error) P.subs = sb.subs || [];
  proxyPaint();
  if (!silent && st && st.error) toast("读取代理状态失败：" + st.error, "err");
}

/* ==================================================================
   绘制
   ================================================================== */
function proxyPaint() {
  proxyPaintHero();
  proxyPaintShare();
  proxyPaintSubs();
  proxyPaintNodes();
  proxyPaintTabDot();
}

function proxyPaintHero() {
  const st = P.st || {};
  const running = !!st.running;
  const busy = !!P.busy;
  const hero = $("proxyHero");
  hero.classList.toggle("on", running && !busy);

  const state = $("p2State");
  const nodeTx = $("p2Node");
  const btn = $("p2Toggle");

  if (busy) {
    state.textContent = P.busy === "start" ? "正在启动内核…" : "正在断开…";
    state.className = "hero-t busy";
    btn.className = "btn hero-btn busy";
    btn.disabled = true;
    btn.innerHTML = '<i class="bi bi-arrow-repeat"></i><span>' +
      (P.busy === "start" ? "启动中" : "停止中") + "</span>";
  } else {
    state.className = "hero-t";
    state.textContent = running ? "运行中" : "未运行";
    btn.disabled = false;
    btn.className = "btn hero-btn" + (running ? " danger" : "");
    btn.innerHTML = running
      ? '<i class="bi bi-stop-fill"></i><span>断开</span>'
      : '<i class="bi bi-play-fill"></i><span>连接</span>';
  }

  if (nodeTx) {
    if (running && st.node) {
      const inb = st.inbound || {};
      nodeTx.textContent = (st.node.name || "已连接") + " · " +
        (inb.listen || "0.0.0.0") + ":" + (inb.socks_port || 10808);
    } else if (P.nodes.length) {
      const pick = proxyNodeById(proxyPickId());
      nodeTx.textContent = pick
        ? "待连接：" + (pick.name || pick.server || "未命名节点")
        : "尚未选择节点";
    } else {
      nodeTx.textContent = "还没有节点，请先在桌面版添加订阅";
    }
  }

  const tf = P.traffic || {};
  const sp = tf.speed || {};
  $("p2Speed").innerHTML = '<span class="up">↑' + esc(fmtSpeedTight(sp.up)) +
    '</span><span class="down">↓' + esc(fmtSpeedTight(sp.down)) + "</span>";

  const today = st.today || {};
  $("p2Today").innerHTML = '<span class="up">↑' + esc(fmtBytesTight(today.up)) +
    '</span><span class="down">↓' + esc(fmtBytesTight(today.down)) + "</span>";

  const core = st.core || {};
  $("p2Core").textContent = core.ok ? (core.version || "已就绪") : "未找到内核";
  $("p2Core").title = core.path || "";
}

function proxyPaintShare() {
  const box = $("p2Share");
  const more = $("p2ShareMore");
  if (!box) return;
  const st = P.st || {};
  const list = (st.running && Array.isArray(st.share)) ? st.share : [];
  if (!list.length) {
    box.innerHTML = '<div class="share-empty">连接节点后显示可共享的 SOCKS5 / HTTP 地址</div>';
    if (more) more.hidden = true;
    return;
  }
  const shown = P.shareOpen ? list : list.slice(0, 1);
  box.innerHTML = shown.map(function (s) {
    return '<div class="share-row">' +
      '<span class="share-tag">' + esc(s.label || "代理") + "</span>" +
      '<span class="share-url" title="' + esc(s.url || "") + '">' + esc(s.url || "") + "</span>" +
      '<button class="share-cp" type="button" data-copy="' + esc(s.url || "") + '" title="复制">' +
      '<i class="bi bi-clipboard"></i></button>' +
      "</div>";
  }).join("");
  if (more) {
    more.hidden = list.length <= 1;
    more.textContent = P.shareOpen ? "收起地址" : "共 " + list.length + " 个地址";
  }
}

function proxyPaintSubs() {
  const box = $("p2Subs");
  if (!box) return;
  const subs = P.subs || [];
  const num = $("p2SubNum");
  if (num) num.textContent = String(subs.length);
  const tnum = $("p2SubTabNum");
  if (tnum) tnum.textContent = String(subs.length);
  const allBtn = $("p2SubRefreshAll");
  if (allBtn) {
    allBtn.disabled = !subs.length || P.subAllBusy;
    allBtn.innerHTML = P.subAllBusy
      ? '<i class="bi bi-arrow-repeat"></i>更新中'
      : '<i class="bi bi-arrow-repeat"></i>更新';
  }
  if (!subs.length) {
    box.innerHTML = '<div class="sub-empty"><i class="bi bi-rss"></i>' +
      '<span>还没有订阅，点右上角「添加」填入订阅链接</span></div>';
    return;
  }
  box.innerHTML = subs.map(function (s) {
    const busy = !!P.subBusy[s.id] || P.subAllBusy;
    const err = String(s.last_error || "").trim();
    const meta = "节点 " + (s.node_count || 0) + " · " +
      (s.updated_at ? "更新于 " + fmtTime(s.updated_at) : "尚未更新");
    return '<div class="sub-item' + (s.enabled === false ? " off" : "") +
      '" data-sub="' + esc(s.id) + '">' +
      '<div class="sub-ic"><i class="bi bi-rss"></i></div>' +
      '<div class="sub-tx">' +
        '<div class="sub-name"><span>' + esc(s.name || "订阅") + "</span>" +
          (s.enabled === false ? '<span class="tag sub-off">已停用</span>' : "") + "</div>" +
        '<div class="sub-meta' + (err ? " err" : "") + '" title="' + esc(err || meta) + '">' +
          esc(err || meta) + "</div>" +
      "</div>" +
      '<div class="sub-ops">' +
        '<button class="sub-op' + (busy ? " spin" : "") + '" type="button" data-sub-refresh="' +
          esc(s.id) + '"' + (busy ? " disabled" : "") + ' title="更新订阅">' +
          '<i class="bi bi-arrow-repeat"></i></button>' +
        '<button class="sub-op" type="button" data-sub-more="' + esc(s.id) +
          '" title="订阅详情 / 更多操作"><i class="bi bi-three-dots-vertical"></i></button>' +
      "</div></div>";
  }).join("");
}

/* 订阅数据变化后强制连带刷新节点列表（proxyLoad 里节点有 20 秒缓存） */
function proxyReloadAll() {
  P.nodesAt = 0;
  return proxyLoad(false);
}

async function proxySubRefresh(id) {
  if (!id || P.subBusy[id] || P.subAllBusy) return;
  P.subBusy[id] = true;
  proxyPaintSubs();
  toast("正在拉取订阅…", "info");
  try {
    const r = await apiPost("/api/v2ray/subs/refresh", { id: id });
    if (r.error) {
      toast("更新失败：" + r.error, "err");
    } else {
      const one = (r.results || [])[0] || {};
      toast(one.error ? ("更新失败：" + one.error) : ("已更新 " + (one.count || 0) + " 个节点"),
        one.error ? "err" : "ok");
    }
    await proxyReloadAll();
  } finally {
    delete P.subBusy[id];
    proxyPaintSubs();
  }
}

async function proxySubRefreshAll() {
  if (P.subAllBusy) return;
  if (!(P.subs || []).length) return toast("没有可更新的订阅", "warn");
  P.subAllBusy = true;
  proxyPaintSubs();
  toast("正在拉取全部订阅…", "info");
  try {
    const r = await apiPost("/api/v2ray/subs/refresh", {});
    if (r.error) {
      toast("更新失败：" + r.error, "err");
    } else {
      const bad = (r.results || []).filter(function (x) { return x.error; }).length;
      toast("已导入 " + (r.total || 0) + " 个节点" + (bad ? "，" + bad + " 个订阅失败" : ""),
        bad ? "warn" : "ok");
    }
    await proxyReloadAll();
  } finally {
    P.subAllBusy = false;
    proxyPaintSubs();
  }
}

function proxySubFormSheet(sub) {
  const isEdit = !!(sub && sub.id);
  const s = sub || {};
  const html =
    '<div class="fld"><label>订阅名称</label>' +
      '<input id="p2SubName" type="text" autocomplete="off" placeholder="例如：日常 / 流媒体" value="' +
        esc(s.name || "") + '"></div>' +
    '<div class="fld"><label>订阅地址</label>' +
      '<input id="p2SubUrl" type="text" autocomplete="off" spellcheck="false" ' +
        'placeholder="https://example.com/subscribe" value="' + esc(s.url || "") + '"></div>' +
    '<div class="fld"><label>拉取代理（可选）</label>' +
      '<input id="p2SubProxy" type="text" autocomplete="off" spellcheck="false" ' +
        'placeholder="留空直接拉取，如 http://127.0.0.1:7890" value="' + esc(s.proxy || "") + '"></div>' +
    '<div class="switch-row">' +
      '<div><b>启用该订阅</b><span class="hint">停用后更新全部订阅时会跳过它</span></div>' +
      '<label class="switch"><input type="checkbox" id="p2SubEnabled"' +
        (s.enabled === false ? "" : " checked") + "><i></i></label></div>" +
    '<button class="btn primary block" data-act="save" style="margin-top:16px">' +
      (isEdit ? "保存并更新节点" : "保存并拉取节点") + "</button>";

  openSheet(isEdit ? "编辑订阅" : "添加订阅", html, async function (act, el) {
    if (act !== "save") return;
    const name = (($("p2SubName") && $("p2SubName").value) || "").trim() || "订阅";
    const url = (($("p2SubUrl") && $("p2SubUrl").value) || "").trim();
    const proxy = (($("p2SubProxy") && $("p2SubProxy").value) || "").trim();
    const enabled = !$("p2SubEnabled") || $("p2SubEnabled").checked;
    if (!url) return toast("请填写订阅地址", "warn");
    if (!/^https?:\/\//i.test(url)) return toast("订阅地址需以 http:// 或 https:// 开头", "warn");
    const body = { name: name, url: url, proxy: proxy, enabled: enabled };
    if (isEdit) body.id = sub.id;
    el.disabled = true;
    el.innerHTML = '<i class="bi bi-arrow-repeat"></i>保存中…';
    const r = await apiPost("/api/v2ray/subs/save", body);
    if (r.error) {
      el.disabled = false;
      el.innerHTML = isEdit ? "保存并更新节点" : "保存并拉取节点";
      return toast("保存失败：" + r.error, "err");
    }
    closeSheet();
    toast("订阅已保存，正在拉取节点…", "info");
    const sid = (r.sub && r.sub.id) || (sub && sub.id) || "";
    if (sid) {
      P.subBusy[sid] = true;
      proxyPaintSubs();
      const rr = await apiPost("/api/v2ray/subs/refresh", { id: sid });
      delete P.subBusy[sid];
      if (rr.error) toast("拉取失败：" + rr.error, "err");
      else {
        const one = (rr.results || [])[0] || {};
        toast(one.error ? ("拉取失败：" + one.error) : ("已导入 " + (one.count || 0) + " 个节点"),
          one.error ? "err" : "ok");
      }
      await proxyReloadAll();
    } else {
      await proxyReloadAll();
    }
  });
}

function proxySubSheet(id) {
  const s = (P.subs || []).filter(function (x) { return x.id === id; })[0];
  if (!s) return toast("订阅不存在", "err");
  const err = String(s.last_error || "").trim();
  const html =
    '<div class="sub-detail">' +
      '<div class="sub-d-row"><span>名称</span><b>' + esc(s.name || "订阅") + "</b></div>" +
      '<div class="sub-d-row"><span>地址</span><b class="mono" title="' + esc(s.url || "") + '">' +
        esc(s.url || "-") + "</b></div>" +
      '<div class="sub-d-row"><span>节点数</span><b>' + (s.node_count || 0) + " 个</b></div>" +
      '<div class="sub-d-row"><span>最近更新</span><b>' + fmtTime(s.updated_at) + "</b></div>" +
      '<div class="sub-d-row"><span>状态</span><b>' +
        (s.enabled === false ? "已停用" : "已启用") + "</b></div>" +
      (err ? '<div class="sub-d-err"><i class="bi bi-exclamation-triangle"></i>' + esc(err) + "</div>" : "") +
    "</div>" +
    '<div class="sheet-acts">' +
      '<button class="btn primary block" data-act="refresh"><i class="bi bi-arrow-repeat"></i>更新订阅</button>' +
      '<button class="btn block" data-act="edit"><i class="bi bi-pencil"></i>编辑订阅</button>' +
      '<button class="btn danger block" data-act="del"><i class="bi bi-trash"></i>删除订阅</button>' +
    "</div>";
  openSheet("订阅详情", html, async function (act) {
    if (act === "refresh") {
      closeSheet();
      await proxySubRefresh(id);
    } else if (act === "edit") {
      closeSheet();
      proxySubFormSheet(s);
    } else if (act === "del") {
      const ok = await uiConfirm("确定删除订阅「" + (s.name || "订阅") + "」？其下所有节点也会一起删除。",
        { title: "删除订阅", okText: "删除", danger: true });
      if (!ok) return;
      const r = await apiPost("/api/v2ray/subs/delete", { id: id, confirm: 1 });
      if (r.error) return toast("删除失败：" + r.error, "err");
      closeSheet();
      toast("已删除订阅", "ok");
      await proxyReloadAll();
    }
  });
}

function proxyVisibleNodes(includeTimeout) {
  const input = $("p2Search");
  const q = (input && input.value || "").trim().toLowerCase();
  const cur = proxyCurNodeId();
  const view = P.nodeView || { sort: "ping", hideTimeout: true };
  let arr = P.nodes.filter(function (n) {
    // 默认隐藏未测速 / 测速超时的节点；当前已连接的节点始终显示
    if (!includeTimeout && view.hideTimeout && n.id !== cur && proxyNodeUnavailable(n.id)) return false;
    if (!q) return true;
    return String(n.name || "").toLowerCase().indexOf(q) >= 0 ||
      String(n.server || "").toLowerCase().indexOf(q) >= 0 ||
      String(n.proto || "").toLowerCase().indexOf(q) >= 0;
  });
  const sort = view.sort || "ping";
  arr = arr.slice().sort(function (a, b) {
    if (a.id === cur) return -1;
    if (b.id === cur) return 1;
    if (sort === "default") return 0;
    if (sort === "name") {
      return String(a.name || "").localeCompare(String(b.name || ""), "zh");
    }
    const pa = proxyPingOf(a.id), pb = proxyPingOf(b.id);
    const desc = sort === "ping_desc";
    // 降序时有效延迟从高到低，未测速 / 超时统一放最后
    const va = (pa === null || pa < 0) ? (desc ? -1e9 : 9e9) : pa;
    const vb = (pb === null || pb < 0) ? (desc ? -1e9 : 9e9) : pb;
    return desc ? (vb - va) : (va - vb);
  });
  return arr;
}

function proxyPaintNodes() {
  const list = $("p2Nodes");
  if (!list) return;
  $("p2NodeNum").textContent = String(P.nodes.length);
  const nTabNum = $("p2NodeTabNum");
  if (nTabNum) nTabNum.textContent = String(P.nodes.length);

  const searchRow = $("p2SearchRow");
  if (searchRow) searchRow.hidden = P.nodes.length <= 6;

  if (!P.nodes.length) {
    list.innerHTML = '<div class="empty-box"><i class="bi bi-inbox"></i>' +
      "<b>还没有可用节点</b>" +
      "<span>请在桌面版「V2Ray 代理 → 订阅 / 节点」里添加订阅链接或节点，<br>回到这里点右上角刷新即可看到。</span></div>";
    return;
  }

  const arr = proxyVisibleNodes();
  if (!arr.length) {
    const cur = proxyCurNodeId();
    const hidden = P.nodeView.hideTimeout
      ? P.nodes.filter(function (n) { return n.id !== cur && proxyNodeUnavailable(n.id); }).length
      : 0;
    list.innerHTML = hidden
      ? '<div class="empty-box"><i class="bi bi-eye-slash"></i>' +
        "<b>没有可用节点</b><span>已隐藏 " + hidden + " 个未测速 / 超时节点，可在「显示」里开启显示或点击「测速」重新检测。</span></div>"
      : '<div class="empty-box"><i class="bi bi-search"></i>' +
        "<b>没有匹配的节点</b><span>换个关键字试试</span></div>";
    return;
  }

  const cur = proxyCurNodeId();
  const pingBtn = $("p2PingAll");
  if (pingBtn) {
    pingBtn.disabled = P.pingBusy;
    const prog = P.pingProg;
    pingBtn.innerHTML = P.pingBusy
      ? '<i class="bi bi-arrow-repeat"></i>测速中' +
        (prog && prog.total ? " " + prog.done + "/" + prog.total : "")
      : '<i class="bi bi-speedometer2"></i>测速';
  }

  list.innerHTML = arr.map(function (n) {
    const ms = proxyPingOf(n.id);
    const live = n.id === cur;
    const pingHtml = ms === null ? "" :
      (ms < 0
        ? '<span class="tag ping bad">超时</span>'
        : '<span class="tag ping ' + proxyPingCls(ms) + '">' + ms + "ms</span>");
    return '<div class="node' + (live ? " on" : "") + '" data-node="' + esc(n.id) + '">' +
      '<div class="node-ic ' + proxyProtoCls(n.proto) + '"><i class="bi ' + proxyProtoIcon(n.proto) + '"></i></div>' +
      '<div class="node-tx">' +
      '<div class="node-name">' + esc(n.name || "(未命名节点)") + "</div>" +
      '<div class="node-sub">' + esc(n.proto || "node") + " · " +
      esc(n.server || "") + ":" + esc(n.port || "") + "</div></div>" +
      '<div class="node-right">' +
      (live ? '<span class="tag live">已连接</span>' : "") + pingHtml +
      '<i class="bi bi-chevron-right"></i></div></div>';
  }).join("");
}

function proxyPaintTabDot() {
  const dot = $("tabProxyDot");
  if (dot) dot.classList.toggle("on", proxyRunning() && !P.busy);
}

/* ==================================================================
   连接 / 断开
   ================================================================== */
async function proxyToggle() {
  if (P.busy) return toast("正在处理，请稍候", "warn");
  if (proxyRunning()) {
    const ok = await uiConfirm("断开当前代理连接？已连接的设备将无法继续通过本机代理上网。",
      { title: "断开代理", okText: "断开" });
    if (!ok) return;
    P.busy = "stop";
    proxyPaintHero();
    const r = await apiPost("/api/v2ray/disconnect", {});
    P.busy = "";
    if (r.error) toast("断开失败：" + r.error, "err");
    else toast("已断开代理", "ok");
    proxyPaintHero();
    proxyPaintTabDot();
    proxyLoad(true);
    return;
  }
  const id = proxyPickId();
  if (!id) return toast("还没有节点，请先在桌面版添加订阅或节点", "warn");
  await proxyConnect(id);
}

async function proxyConnect(id) {
  if (P.busy) return toast("正在处理，请稍候", "warn");
  const node = proxyNodeById(id);
  P.busy = "start";
  proxyPaintHero();
  const r = await apiPost("/api/v2ray/connect", { id: id });
  P.busy = "";
  if (r.error) {
    toast("连接失败：" + r.error, "err");
  } else {
    toast("已连接" + (node && node.name ? "：" + node.name : ""), "ok");
  }
  proxyPaintHero();
  proxyPaintTabDot();
  await proxyLoad(true);
}

/* ==================================================================
   节点操作弹层
   ================================================================== */
function proxyNodeSheet(id) {
  const n = proxyNodeById(id);
  if (!n) return toast("节点不存在", "err");
  const ms = proxyPingOf(id);
  const live = id === proxyCurNodeId();
  const rows = [
    ["协议", n.proto || "—"],
    ["地址", (n.server || "—") + ":" + (n.port || "")],
    ["延迟", ms === null ? "未测速" : (ms < 0 ? "超时 / 不可用" : ms + " ms")],
  ];
  if (n.remark) rows.push(["备注", n.remark]);
  if (n.grp) rows.push(["分组", n.grp]);
  const html =
    '<div class="info-list">' + rows.map(function (r) {
      return '<div class="info-row"><span class="ik">' + esc(r[0]) + '</span>' +
        '<span class="iv">' + esc(r[1]) + "</span></div>";
    }).join("") + "</div>" +
    '<div class="sheet-actions">' +
    '<button class="btn primary block" data-act="connect">' +
    '<i class="bi bi-lightning-charge-fill"></i>' + (live ? "重新连接" : "连接此节点") + "</button>" +
    '<div class="sheet-grid">' +
    '<button class="btn ghost" data-act="ping"><i class="bi bi-speedometer2"></i>测速</button>' +
    '<button class="btn ghost" data-act="copy"><i class="bi bi-clipboard"></i>复制链接</button>' +
    "</div></div>";

  openSheet(n.name || "节点详情", html, async function (act, el) {
    if (act === "connect") {
      closeSheet();
      await proxyConnect(id);
    } else if (act === "ping") {
      el.disabled = true;
      el.innerHTML = '<i class="bi bi-arrow-repeat"></i>测速中…';
      const r = await apiPost("/api/v2ray/ping", { id: id });
      if (r.error) toast("测速失败：" + r.error, "err");
      else if (r.ok) {
        P.metrics[id] = Object.assign({}, P.metrics[id] || {}, { ping: r.ms });
        toast("延迟 " + r.ms + " ms", "ok");
      } else {
        P.metrics[id] = Object.assign({}, P.metrics[id] || {}, { ping: -1 });
        toast(r.error || "节点不可用", "err");
      }
      proxyPaintNodes();
      if (sheetVisible()) proxyNodeSheet(id);
    } else if (act === "copy") {
      const r = await apiPost("/api/v2ray/share-link", { id: id });
      if (r.error) toast("获取链接失败：" + r.error, "err");
      else copyText(r.link);
    }
  });
}

/* ==================================================================
   批量测速
   ================================================================== */
/* 测速悬浮层：显示 / 隐藏与实时刷新 */
function proxyPingFxShow(on) {
  const el = $("pingFx");
  if (!el) return;
  el.hidden = !on;
  const cap = $("pingCap");
  if (cap) cap.hidden = true;
  const capStop = $("pingCapStop");
  if (capStop) capStop.disabled = false;
  const capTitle = $("pingCapTitle");
  if (capTitle) capTitle.textContent = "节点测速中";
  if (!on) return;
  $("pingFxDone").textContent = "0";
  $("pingFxOk").textContent = "0";
  $("pingFxBad").textContent = "0";
  $("pingFxBar").style.width = "0%";
  $("pingFxNode").textContent = "准备探测节点…";
  if ($("pingCapProg")) $("pingCapProg").textContent = "0/0";
  if ($("pingCapBar")) $("pingCapBar").style.width = "0%";
  if ($("pingCapOk")) $("pingCapOk").textContent = "0";
  const stop = $("pingFxStop");
  if (stop) { stop.disabled = false; stop.textContent = "停止测速"; }
}
/* 悬浮层缩小为胶囊 / 胶囊重新展开 */
function proxyPingFxMinimize() {
  const el = $("pingFx");
  const cap = $("pingCap");
  if (!el || !cap) return;
  el.hidden = true;
  cap.hidden = false;
  if (P.pingProg) proxyPingFxSet(P.pingProg, "");
}
function proxyPingFxExpand() {
  const cap = $("pingCap");
  const el = $("pingFx");
  if (cap) cap.hidden = true;
  if (el) el.hidden = false;
}
function proxyPingFxRequestStop() {
  if (!P.pingBusy) return;
  P.pingCancel = true;
  const stop = $("pingFxStop");
  if (stop) { stop.disabled = true; stop.textContent = "正在停止…"; }
  const capStop = $("pingCapStop");
  if (capStop) capStop.disabled = true;
  const capTitle = $("pingCapTitle");
  if (capTitle) capTitle.textContent = "正在停止…";
  const n = $("pingFxNode");
  if (n) n.textContent = "等待当前批次返回…";
}
function proxyPingFxSet(prog, nodeText) {
  const done = prog.done || 0, total = prog.total || 0;
  const pct = total ? Math.min(100, done * 100 / total) : 0;
  if ($("pingFxDone")) $("pingFxDone").textContent = String(done);
  if ($("pingFxOk")) $("pingFxOk").textContent = String(prog.ok || 0);
  if ($("pingFxBad")) $("pingFxBad").textContent = String(prog.bad || 0);
  if ($("pingFxBar")) $("pingFxBar").style.width = pct + "%";
  if (nodeText && $("pingFxNode")) $("pingFxNode").textContent = nodeText;
  if ($("pingCapProg")) $("pingCapProg").textContent = done + "/" + total;
  if ($("pingCapBar")) $("pingCapBar").style.width = pct + "%";
  if ($("pingCapOk")) $("pingCapOk").textContent = String(prog.ok || 0);
}

async function proxyPingAll() {
  if (P.pingBusy) return;
  const nodes = P.nodes;
  const ids = nodes.map(function (n) { return n.id; });
  if (!ids.length) return toast("没有可测速的节点", "warn");
  P.pingBusy = true;
  P.pingCancel = false;
  P.pingProg = { done: 0, total: ids.length, ok: 0, bad: 0 };
  proxyPingFxShow(true);
  proxyPaintNodes();

  const CHUNK = 50;          // 小批次更新进度更平滑（后端单次上限 500）
  let okN = 0, badN = 0, doneN = 0, failMsg = "";
  try {
    for (let i = 0; i < ids.length; i += CHUNK) {
      if (P.pingCancel) break;
      const part = ids.slice(i, i + CHUNK);
      const names = nodes.slice(i, i + CHUNK).map(function (n) {
        return n.name || n.server || n.id || "";
      });
      const cyc = setInterval(function () {
        const name = names[Math.floor(Math.random() * names.length)] || "";
        proxyPingFxSet(P.pingProg, "正在探测：" + name);
      }, 220);
      let r;
      try {
        r = await apiPost("/api/v2ray/ping-batch", { ids: part });
      } finally {
        clearInterval(cyc);
      }
      if (r.error) { failMsg = r.error; break; }
      const results = r.results || {};
      Object.keys(results).forEach(function (id) {
        const x = results[id] || {};
        const ok = !!x.ok;
        if (ok) okN++; else badN++;
        P.metrics[id] = Object.assign({}, P.metrics[id] || {},
          { ping: ok ? Number(x.ms) : -1 });
      });
      doneN = Math.min(ids.length, i + part.length);
      P.pingProg.done = doneN;
      P.pingProg.ok = okN;
      P.pingProg.bad = badN;
      proxyPingFxSet(P.pingProg, "已完成 " + doneN + " / " + ids.length + " 个节点");
      proxyPaintNodes();
      await new Promise(function (resolve) { setTimeout(resolve, 0); });
    }
  } finally {
    const cancelled = P.pingCancel && !failMsg && doneN < ids.length;
    P.pingBusy = false;
    P.pingCancel = false;
    P.pingProg = null;
    proxyPingFxShow(false);
    proxyPaintNodes();
    if (failMsg) toast("测速失败：" + failMsg, "err");
    else if (cancelled) toast("已停止测速（已检测 " + doneN + " / " + ids.length + "）", "warn");
    else toast("测速完成：" + okN + " / " + ids.length + " 个可用", "ok");
  }
}

/* ==================================================================
   代理设置（路由模式 / 自动切换）
   ================================================================== */
function proxySettingsSheet() {
  const s = (P.st && P.st.settings) || {};
  const mode = s.route_mode || "rule";
  const failover = String(s.auto_failover == null ? 1 : s.auto_failover) !== "0";
  const html =
    '<div class="fld"><label>路由模式</label>' +
    '<div class="seg small" id="p2Mode">' +
    '<button type="button" data-mode="rule" class="' + (mode === "rule" ? "on" : "") + '">智能分流</button>' +
    '<button type="button" data-mode="global" class="' + (mode === "global" ? "on" : "") + '">全局代理</button>' +
    '<button type="button" data-mode="direct" class="' + (mode === "direct" ? "on" : "") + '">全局直连</button>' +
    "</div>" +
    '<div class="hint" style="margin-top:7px">智能分流：国内地址直连，国外走代理；切换后内核会自动重启。</div></div>' +
    '<div class="switch-row">' +
    '<div><b>节点失效自动切换</b><span class="hint">当前节点不可用时自动换一个可用节点</span></div>' +
    '<label class="switch"><input type="checkbox" id="p2Failover"' + (failover ? " checked" : "") + "><i></i></label></div>" +
    '<button class="btn primary block" data-act="save" style="margin-top:16px">保存设置</button>';

  openSheet("代理设置", html, async function (act, el) {
    if (act !== "save") return;
    const picked = document.querySelector("#p2Mode button.on");
    const newMode = picked ? picked.getAttribute("data-mode") : mode;
    el.disabled = true;
    el.innerHTML = '<i class="bi bi-arrow-repeat"></i>保存中…';
    const r = await apiPost("/api/v2ray/settings", {
      route_mode: newMode,
      bypass_cn: newMode === "rule" ? 1 : 0,
    });
    if (r.error) {
      el.disabled = false;
      el.innerHTML = "保存设置";
      return toast("保存失败：" + r.error, "err");
    }
    await apiPost("/api/v2ray/auto-failover", { on: !!($("p2Failover") && $("p2Failover").checked) });
    if (proxyRunning() && newMode !== mode) {
      const rr = await apiPost("/api/v2ray/restart", {});
      if (rr.error) toast("已保存，但重启内核失败：" + rr.error, "err");
      else toast("设置已保存，内核已重启", "ok");
    } else {
      toast("设置已保存", "ok");
    }
    closeSheet();
    proxyLoad(true);
  });

  // 模式切换：单选高亮（保存时才提交）
  const modeBox = $("p2Mode");
  if (modeBox) {
    modeBox.addEventListener("click", function (e) {
      const b = e.target.closest("button[data-mode]");
      if (!b) return;
      modeBox.querySelectorAll("button").forEach(function (x) { x.classList.remove("on"); });
      b.classList.add("on");
    });
  }
}

/* ==================================================================
   节点显示设置（排序方式 / 隐藏超时节点）
   ================================================================== */
function proxyNodeViewSheet() {
  const view = P.nodeView || { sort: "ping", hideTimeout: true };
  const sort = view.sort;
  const html =
    '<div class="fld"><label>排序方式</label>' +
    '<div class="seg small" id="p2SortMode">' +
    '<button type="button" data-sort="ping" class="' + (sort === "ping" ? "on" : "") + '">延迟低→高</button>' +
    '<button type="button" data-sort="ping_desc" class="' + (sort === "ping_desc" ? "on" : "") + '">延迟高→低</button>' +
    '<button type="button" data-sort="name" class="' + (sort === "name" ? "on" : "") + '">名称</button>' +
    '<button type="button" data-sort="default" class="' + (sort === "default" ? "on" : "") + '">默认</button>' +
    "</div>" +
    '<div class="hint" style="margin-top:7px">当前已连接的节点始终排在最前面。</div></div>' +
    '<div class="switch-row">' +
    '<div><b>隐藏未测速 / 超时节点</b><span class="hint">未测速或测速结果为超时的节点不显示在列表中</span></div>' +
    '<label class="switch"><input type="checkbox" id="p2HideTimeout"' + (view.hideTimeout ? " checked" : "") + "><i></i></label></div>" +
    '<button class="btn primary block" data-act="save" style="margin-top:16px">保存设置</button>';

  openSheet("节点显示设置", html, function (act) {
    if (act !== "save") return;
    const box = $("p2SortMode");
    const picked = box ? box.querySelector("button.on") : null;
    const newSort = picked ? picked.getAttribute("data-sort") : sort;
    const hide = !!($("p2HideTimeout") && $("p2HideTimeout").checked);
    P.nodeView = {
      sort: NODE_SORTS.indexOf(newSort) >= 0 ? newSort : "ping",
      hideTimeout: hide,
    };
    proxySaveNodeView();
    closeSheet();
    proxyPaintNodes();
    toast("显示设置已保存", "ok");
  });

  const sortBox = $("p2SortMode");
  if (sortBox) {
    sortBox.addEventListener("click", function (e) {
      const b = e.target.closest("button[data-sort]");
      if (!b) return;
      sortBox.querySelectorAll("button").forEach(function (x) { x.classList.remove("on"); });
      b.classList.add("on");
    });
  }
}

/* ==================================================================
   事件绑定
   ================================================================== */
$("p2Toggle").addEventListener("click", proxyToggle);

$("p2Nodes").addEventListener("click", function (e) {
  const row = e.target.closest(".node[data-node]");
  if (row) proxyNodeSheet(row.getAttribute("data-node"));
});

$("p2Share").addEventListener("click", function (e) {
  const b = e.target.closest("[data-copy]");
  if (b) copyText(b.getAttribute("data-copy"));
});

$("p2ShareMore").addEventListener("click", function () {
  P.shareOpen = !P.shareOpen;
  proxyPaintShare();
});

$("p2Panels").addEventListener("click", function (e) {
  const b = e.target.closest("button[data-panel]");
  if (b) proxySetPanel(b.getAttribute("data-panel"));
});
(function initProxyPanel() {
  let saved = "nodes";
  try { saved = localStorage.getItem("mtools.proxyPanel") || "nodes"; } catch (_) { /* 忽略 */ }
  proxySetPanel(saved, true);
})();

$("p2Subs").addEventListener("click", function (e) {
  const rf = e.target.closest("[data-sub-refresh]");
  if (rf) {
    e.stopPropagation();
    proxySubRefresh(rf.getAttribute("data-sub-refresh"));
    return;
  }
  const more = e.target.closest("[data-sub-more]");
  if (more) {
    e.stopPropagation();
    proxySubSheet(more.getAttribute("data-sub-more"));
    return;
  }
  const row = e.target.closest(".sub-item[data-sub]");
  if (row) proxySubSheet(row.getAttribute("data-sub"));
});
$("p2SubRefreshAll").addEventListener("click", proxySubRefreshAll);
$("p2SubAdd").addEventListener("click", function () { proxySubFormSheet(null); });

$("p2ViewBtn").addEventListener("click", proxyNodeViewSheet);
$("p2PingAll").addEventListener("click", proxyPingAll);
$("p2SetBtn").addEventListener("click", proxySettingsSheet);
$("pingFxStop").addEventListener("click", proxyPingFxRequestStop);
$("pingFxMin").addEventListener("click", proxyPingFxMinimize);
$("pingCapExpand").addEventListener("click", proxyPingFxExpand);
$("pingCapStop").addEventListener("click", function (e) {
  e.stopPropagation();
  proxyPingFxRequestStop();
});

$("p2Search").addEventListener("input", function () {
  $("p2SearchClear").hidden = !$("p2Search").value;
  proxyPaintNodes();
});
$("p2SearchClear").addEventListener("click", function () {
  $("p2Search").value = "";
  $("p2SearchClear").hidden = true;
  proxyPaintNodes();
});
