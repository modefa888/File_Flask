/* ============================================================================
   全局看门狗：IDE 卡顿监测 + 自动恢复
   ----------------------------------------------------------------------------
   目标：不只是「事后记日志」，而是在页面出现卡住迹象时主动把界面拉回可用状态。
   监测三类问题：
     1) 主线程被同步任务阻塞（freeze）：每秒心跳，发现间隔 >3s 即判定卡顿，
        主线程恢复后立刻上报现场并自愈（清残留锁 / 拖拽态 / 遮挡层 / 重激活当前标签）。
     2) 点击标签或右上角 ← → 无响应（deadclick / blocked）：
        由 00_preamble.js 的诊断上报回调进来，短时间内连续失败即自动恢复。
     3) 不可见全屏 fixed 层挡住点击 / 鼠标松开后残留拖拽态：
        每 2 秒自检，持续命中则自动让出点击（pointer-events:none，不删 DOM）
        或清理残留的 resizing-x / resizing-y / .dragging 状态。
     4) 主线程活着但界面点不动（“页面卡住、请求还在继续”）：
        - 关键位置（标签 / 箭头 / 编辑区 / 标题栏 / 文件树）被非弹窗浮层盖住 → 2 个周期后
          自动让该层不再拦截点击，并上报挡住它的是什么（blocker）；
        - 主容器被设成 pointer-events:none → 立即改回 auto 并上报；
        - 总有用户点击但 requestAnimationFrame 停摆（渲染/合成卡住，定时器仍正常）→
          判定 jank，上报并尝试恢复；
        - 页面加载后上报一次 boot（脚本指纹 / 规模），每 30 秒比对 /api/ide/rev：
          发现标签页脚本落后于服务端 → 右下角提示「刷新页面」（旧标签页不刷新，修复不生效）。
   兜底入口：
     - 连续按两次 Esc：立即执行一次强制恢复（不打断正在编辑的内容）。
     - 右下角悬浮提示条「恢复响应 / 刷新页面」：自动恢复后仍无响应时出现。
     - 控制台可手动调用 window.__ideRecover("manual")；
       状态查看 window.__ideWatchdogStatus()。
   所有动作只做「解除阻塞 / 状态自愈」，不会修改用户的文件内容，也不 reload 页面。
   设置页「设置 → 界面稳定性」可开关监测、调整阈值 / 提示时长并查看卡顿与恢复历史；
   参数存 localStorage["ide.settings"] 的 wd* 键，历史存 localStorage["ide.watchdog.history"]。
   ============================================================================ */
(function initIdeWatchdog() {
  "use strict";
  if (window.__ideWatchdogInstalled) return;
  window.__ideWatchdogInstalled = true;

  const W = {
    startedAt: Date.now(),
    lastTick: Date.now(),
    ticks: 0,
    maxGap: 0,
    freezeCount: 0,
    recoverCount: 0,
    lastRecoverAt: 0,
    lastReason: "",
    alertCount: 0,
    lastAlertAt: 0,
    lastAlertKind: "",
    pointerDown: false,
    blockedStreak: 0,
    blockedKey: "",
    lastRafAt: Date.now(),      // 最近一次 requestAnimationFrame 回调时间（判断“画面是否还在出帧”）
    jankStreak: 0,
    jankCount: 0,
    lastPointerAt: 0,           // 最近一次用户指针按下时间（避免窗口被遮挡时 rAF 停摆误报）
    spotKey: "",
    spotStreak: 0,
    revShown: false,
  };
  window.__ideWatchdog = W;

  /* ---------------- 可配置参数（设置 → 界面稳定性；实时读取，改完即生效） ---------------- */
  const WD_DEFAULTS = {
    enabled: true, freezeSec: 3, autoRecover: true, toast: true,
    toastSec: 8, autoHeal: true, versionCheck: true, history: true,
  };
  let _cfgRaw = null, _cfgCache = null;
  function wdCfg() {
    // 直接以 localStorage 原文作为缓存键：设置页改动后立即生效，无需等定时过期
    let text = "{}";
    try { text = localStorage.getItem("ide.settings") || "{}"; } catch (_) {}
    if (_cfgCache && text === _cfgRaw) return _cfgCache;
    let raw = {};
    try { raw = JSON.parse(text) || {}; } catch (_) {}
    const num = (v, lo, hi, def) => {
      const n = parseInt(v, 10);
      return isNaN(n) ? def : Math.max(lo, Math.min(hi, n));
    };
    const c = {
      enabled: raw.wdEnabled !== false,
      freezeSec: num(raw.wdFreezeSec, 1, 15, 3),
      autoRecover: raw.wdAutoRecover !== false,
      toast: raw.wdToast !== false,
      toastSec: num(raw.wdToastSec, 0, 60, 8),
      autoHeal: raw.wdAutoHeal !== false,
      versionCheck: raw.wdVersionCheck !== false,
      history: raw.wdHistory !== false,
    };
    _cfgRaw = text; _cfgCache = c;
    return c;
  }
  window.__ideWatchdogConfig = wdCfg;

  /* ---------------- 卡顿 / 恢复历史（保存在浏览器本地，设置页可查看与清空） ---------------- */
  const HIST_KEY = "ide.watchdog.history";
  const HIST_MAX = 100;
  function wdHistory() {
    try {
      const a = JSON.parse(localStorage.getItem(HIST_KEY) || "[]");
      return Array.isArray(a) ? a : [];
    } catch (_) { return []; }
  }
  function pushHistory(kind, title, detail, sec) {
    if (!wdCfg().history) return;
    try {
      const a = wdHistory();
      a.unshift({ ts: Date.now(), kind: String(kind || ""), title: String(title || ""),
                  detail: String(detail || "").slice(0, 300), sec: Number(sec) || 0 });
      if (a.length > HIST_MAX) a.length = HIST_MAX;
      localStorage.setItem(HIST_KEY, JSON.stringify(a));
    } catch (_) {}
  }
  window.__ideWatchdogHistory = wdHistory;
  window.__ideWatchdogClearHistory = function () {
    try { localStorage.removeItem(HIST_KEY); } catch (_) {}
    return [];
  };

  // 出帧探针：主线程被阻塞时 rAF 和 setInterval 都会停；但「主线程活着、渲染/合成卡住」
  // 时 setInterval 照常触发、rAF 却停摆 —— 这正是「页面卡住但请求继续」的特征
  (function rafProbe() {
    try {
      requestAnimationFrame(function () {
        W.lastRafAt = Date.now();
        rafProbe();
      });
    } catch (_) {}
  })();

  function report(kind, obj) {
    try { if (typeof window.__ideDiag === "function") window.__ideDiag(kind, obj); } catch (_) {}
  }
  function desc(el) {
    if (!el) return "null";
    if (el.nodeType !== 1) return String(el.nodeName || "text");
    let s = el.tagName.toLowerCase();
    if (el.id) s += "#" + el.id;
    const c = (typeof el.className === "string" ? el.className : "").trim();
    if (c) s += "." + c.split(/\s+/).slice(0, 4).join(".");
    return s.slice(0, 120);
  }

  /* ---------------- 右下角应急提示条（自包含，不依赖 IDE 其它模块） ---------------- */
  let pill = null, pillText = null, pillTimer = 0, pillHideAt = 0;

  function isLightTheme() {
    try {
      if (document.documentElement.classList.contains("theme-light")) return true;
      if (document.body && document.body.classList.contains("theme-light")) return true;
      const s = JSON.parse(localStorage.getItem("ide.settings") || "{}");
      if (s && s.theme === "light") return true;
    } catch (_) {}
    return false;
  }

  function ensurePill() {
    if (pill && pill.isConnected) return pill;
    const light = isLightTheme();
    pill = document.createElement("div");
    pill.id = "ideWdgPill";
    pill.setAttribute("role", "status");
    pill.style.cssText = [
      "position:fixed", "right:16px", "bottom:46px", "z-index:2147483647",
      "display:none", "align-items:center", "gap:8px", "max-width:min(520px,calc(100vw - 32px))",
      "padding:8px 10px", "border-radius:8px", "font:12px/1.5 'Segoe UI','PingFang SC','Microsoft YaHei',system-ui,sans-serif",
      "box-shadow:0 6px 24px rgba(0,0,0,.35)", "box-sizing:border-box", "pointer-events:auto",
      light ? "background:#ffffff;color:#333333;border:1px solid #d0d0d0"
            : "background:#252526;color:#e6e6e6;border:1px solid #4a4a4a",
    ].join(";");
    pillText = document.createElement("span");
    pillText.id = "ideWdgPillText";
    pillText.style.cssText = "flex:1 1 auto;word-break:break-word;";
    pill.appendChild(pillText);

    function mkBtn(label, title, onClick) {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      b.title = title || label;
      b.style.cssText = [
        "flex:none", "cursor:pointer", "padding:3px 10px", "border-radius:5px", "font-size:12px",
        light ? "background:#f2f2f2;color:#333;border:1px solid #c8c8c8"
              : "background:#37373d;color:#e6e6e6;border:1px solid #555555",
      ].join(";");
      b.addEventListener("click", function (e) {
        e.stopPropagation();
        try { onClick(); } catch (_) {}
      });
      return b;
    }
    pill.appendChild(mkBtn("恢复响应", "重置导航锁 / 解除遮挡 / 重激活当前标签（也可连按两次 Esc）", function () {
      recover("pill", { force: true, manual: true });
      showPill("已执行恢复；若仍无法操作，请点「刷新页面」", { autoHide: 6000, showReload: true });
    }));
    const reloadBtn = mkBtn("刷新页面", "重新加载当前页面", function () { location.reload(); });
    reloadBtn.id = "ideWdgPillReload";
    reloadBtn.style.display = "none";
    pill.appendChild(reloadBtn);
    const closeBtn = mkBtn("×", "关闭提示", function () { hidePill(); });
    closeBtn.style.padding = "2px 7px";
    closeBtn.style.border = "none";
    closeBtn.style.background = "transparent";
    closeBtn.style.color = light ? "#888" : "#aaa";
    closeBtn.style.fontSize = "14px";
    pill.appendChild(closeBtn);

    (document.body || document.documentElement).appendChild(pill);
    return pill;
  }

  function showPill(text, opts) {
    try {
      opts = opts || {};
      const cfg = wdCfg();
      if (!cfg.enabled || !cfg.toast) return;
      const el = ensurePill();
      pillText.textContent = String(text || "");
      const reloadBtn = el.querySelector("#ideWdgPillReload");
      if (reloadBtn) reloadBtn.style.display = opts.showReload ? "" : "none";
      // 跟随当前主题刷新配色
      const light = isLightTheme();
      el.style.background = light ? "#ffffff" : "#252526";
      el.style.color = light ? "#333333" : "#e6e6e6";
      el.style.borderColor = light ? "#d0d0d0" : "#4a4a4a";
      el.style.display = "flex";
      if (pillTimer) { clearTimeout(pillTimer); pillTimer = 0; }
      // 显式 autoHide 优先；否则取「提示时长」设置（0 = 不自动隐藏）
      const ms = opts.autoHide !== undefined ? Math.max(0, Number(opts.autoHide) || 0)
                                            : (cfg.toastSec > 0 ? cfg.toastSec * 1000 : 0);
      pillHideAt = ms > 0 ? Date.now() + ms : 0;
      if (ms > 0) pillTimer = setTimeout(hidePill, ms);
    } catch (_) {}
  }
  function hidePill() {
    try {
      if (pillTimer) { clearTimeout(pillTimer); pillTimer = 0; }
      pillHideAt = 0;
      if (pill) pill.style.display = "none";
    } catch (_) {}
  }

  /* ---------------- 遮挡层识别 ---------------- */
  /* 已知的「正常弹层 / 主动全屏」：命中这些（或其内部）的遮挡不算异常，不做自动处理。
     视频播放器的「充满页面（网页全屏）」与浏览器全屏 API 都是用户主动铺满视口，
     若当成卡死的遮罩把 pointer-events 置 none，鼠标动不了会导致控制条（进度条/按钮）
     因 idle 自动隐藏而再也唤不回来。 */
  const DIALOG_SEL = [
    ".modal-overlay.show", ".ide-modal", ".collab-overlay", ".collab-diff-overlay",
    ".preview-overlay.show", ".cron-modal-overlay", ".scr-viewer", ".pkgmgr-mask",
    ".dlc-mask.show", ".v2v-modal-ov", ".dbc-img-ov", ".ai-lb.open", ".shm-overlay",
    ".cmdk-mask", "#qopen-mask.open", "#qopen", "#kbPanelMask", "#deskie", "#deskie-chat",
    "#tbIpPop", ".ai-float", ".ck-panel", "#ctxMenu", ".ctx-menu", ".cselect-menu",
    "[class*='-sel-menu']", ".cron-spec-pop", ".git-hover-card",
    ".sysai-pop-layer", ".tgb-node-float", ".tgb-sim", ".tgb-kb-viz",
    ".vpv-wrap.vpv-fillpage", ":fullscreen"
  ].join(",");

  function isDialogLayer(el) {
    try { return !!(el && el.closest && el.closest(DIALOG_SEL)); } catch (_) { return false; }
  }

  /* 从某点向上找：覆盖视口 60% 以上、仍接收指针事件的 position:fixed 层 */
  function fullscreenLayerAt(x, y) {
    try {
      let el = document.elementFromPoint(x, y);
      if (isDialogLayer(el)) return null;
      const vw = innerWidth * innerHeight;
      if (!vw) return null;
      while (el && el !== document.body && el !== document.documentElement) {
        let cs;
        try { cs = getComputedStyle(el); } catch (_) { break; }
        if (cs.position === "fixed" && cs.pointerEvents !== "none" &&
            cs.display !== "none" && cs.visibility !== "hidden") {
          const r = el.getBoundingClientRect();
          if (r.width * r.height >= vw * 0.6) return el;
        }
        el = el.parentElement;
      }
    } catch (_) {}
    return null;
  }

  function colorAlpha(c) {
    if (!c) return 0;
    if (c === "transparent") return 0;
    const m = /rgba?\(([^)]+)\)/.exec(c);
    if (!m) return 1;
    const p = m[1].split(",").map(function (s) { return parseFloat(s); });
    return p.length >= 4 ? p[3] : 1;
  }

  /* 「不可见」遮挡层：透明、无文字、无子元素、无边框阴影 —— 明显是残留的失效遮罩 */
  function isInvisibleLayer(el) {
    try {
      if (!el || el === document.body || el === document.documentElement) return false;
      if ((el.textContent || "").trim()) return false;
      if (el.children && el.children.length > 0) return false;
      const cs = getComputedStyle(el);
      if (colorAlpha(cs.backgroundColor) > 0.03) return false;
      if (cs.backgroundImage && cs.backgroundImage !== "none") return false;
      if (cs.boxShadow && cs.boxShadow !== "none") return false;
      const bw = (parseFloat(cs.borderTopWidth) || 0) + (parseFloat(cs.borderLeftWidth) || 0);
      if (bw > 1) return false;
      if (parseFloat(cs.opacity || "1") < 0.02) return true;
      return true;
    } catch (_) { return false; }
  }

  /* 绝不能被当成「遮挡层」让出点击的主布局容器：误伤它们会让整个界面真的点不动。
     特别注意 .cm-host：它是标签页内容宿主（TG Bot 编排等工作台都在里面），
     曾被误判成遮挡层整个 pointer-events:none，导致整个工作台「全部无法操作」；
     工作台内的 .tgb-app / AI 面板 / 模拟窗口等也都是正常交互表面，一律保护。 */
  const PROTECTED_LAYOUT_SEL = [
    ".titlebar", ".tabbar", ".sidebar", ".editorarea", ".statusbar",
    "#activitybar", "#edGroups", "#explorerPanel", ".editor-host-wrap",
    ".cm-host", ".workbench", ".editor-group", ".side-panel",
    ".tgb-app", ".tgb-aichat", ".tgb-sim", ".tgb-node-float", ".tgb-bar"
  ].join(",");
  function isProtectedLayout(el) {
    try {
      return !!(el && el.matches && el.matches(PROTECTED_LAYOUT_SEL));
    } catch (_) { return false; }
  }

  function neutralize(el, why) {
    try {
      if (!el || !el.style) return false;
      if (isProtectedLayout(el)) return false;   // 正常布局容器不算遮挡层，禁止改它的 pointer-events
      if (isDialogLayer(el)) return false;       // 正常弹层 / 主动全屏（如视频充满页面）绝不解除指针事件
      if (el.dataset && el.dataset.ideWdgNeutralized === "1") return false;
      if (el.dataset) el.dataset.ideWdgNeutralized = "1";
      el.style.setProperty("pointer-events", "none", "important");
      report("autofix", {
        why: String(why || ""), layer: desc(el),
        z: (getComputedStyle(el).zIndex || ""),
        active: window.__ideLastActive || "",
      });
      pushHistory("autofix", "自动解除遮挡", String(why || "") + "：" + desc(el), 0);
      return true;
    } catch (_) { return false; }
  }

  /* 元素在视口内、且未被祖先滚动容器裁剪掉的可见区域；完全不可见（被滚出 / 折叠）返回 null。
     之前直接取 getBoundingClientRect() 的中心点：树节点滚出滚动区后其中心点会落到标题栏上，
     被误判成「titlebar 挡住了文件树」并反复触发自动恢复。 */
  function visibleRect(el) {
    if (!el || typeof el.getBoundingClientRect !== "function") return null;
    let r;
    try { r = el.getBoundingClientRect(); } catch (_) { return null; }
    let left = r.left, top = r.top, right = r.right, bottom = r.bottom;
    let n = el.parentElement;
    while (n && n !== document.body && n !== document.documentElement) {
      let cs;
      try { cs = getComputedStyle(n); } catch (_) { break; }
      const clipped = /(hidden|clip|auto|scroll)/.test(
        (cs.overflow || "") + " " + (cs.overflowX || "") + " " + (cs.overflowY || ""));
      if (clipped) {
        const nr = n.getBoundingClientRect();
        if (nr.left > left) left = nr.left;
        if (nr.top > top) top = nr.top;
        if (nr.right < right) right = nr.right;
        if (nr.bottom < bottom) bottom = nr.bottom;
      }
      n = n.parentElement;
    }
    if (left < 0) left = 0;
    if (top < 0) top = 0;
    if (right > innerWidth) right = innerWidth;
    if (bottom > innerHeight) bottom = innerHeight;
    if (right - left < 2 || bottom - top < 2) return null;
    return { left: left, top: top, right: right, bottom: bottom, width: right - left, height: bottom - top };
  }

  /* 采样几个关键位置：若顶上是个「盖住大半视口的浮层」且不是正常弹窗，说明页面被挡住了。
     覆盖整页的浮层不管透明还是有内容都会让整个界面点不动，而 JS 定时器/请求照常跑 ——
     正是「页面卡住但请求继续」的典型现场。 */
  function sampleSpots() {
    const out = [];
    if (!document.querySelector || !document.elementFromPoint) return out;
    const vw = innerWidth * innerHeight;
    if (!vw) return out;
    const defs = [
      { where: "tab", el: () => document.querySelector(".tab.active") || document.querySelector(".tab"),
        ok: t => !!(t.closest && t.closest(".tabbar")) },
      { where: "back", el: () => document.getElementById("tbNavBack"),
        ok: t => !!(t.closest && t.closest("#tbNavBack")) },
      { where: "fwd", el: () => document.getElementById("tbNavFwd"),
        ok: t => !!(t.closest && t.closest("#tbNavFwd")) },
      { where: "editor", el: () => document.querySelector("#edGroups .editor-host-wrap.active") || document.getElementById("edGroups"),
        ok: t => !!(t.closest && (t.closest(".editor-host-wrap") || t.closest("#welcome") || t.closest("#edGroups"))) },
      { where: "title", el: () => document.querySelector(".titlebar .menubar"),
        ok: t => !!(t.closest && t.closest(".titlebar")) },
      { where: "tree", el: () => {
          const p = document.getElementById("explorerPanel");
          if (!p || p.offsetParent === null) return null;
          const rows = p.querySelectorAll(".tree-row");
          for (let k = 0; k < rows.length; k++) {
            if (visibleRect(rows[k])) return rows[k];   // 取第一个真正可见的行（避免滚出容器的行）
          }
          return p;
        },
        ok: t => !!(t.closest && t.closest("#explorerPanel")) },
    ];
    for (let i = 0; i < defs.length && out.length < 4; i++) {
      try {
        const el = defs[i].el();
        if (!el) continue;
        const r = visibleRect(el);
        if (!r) continue;
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        const top = document.elementFromPoint(x, y);
        if (!top || top === el || defs[i].ok(top)) continue;
        if (isDialogLayer(top)) continue;
        // 顶上落点属于正常交互表面（标签内容宿主 / 侧栏面板 / 用户拖动的浮窗等）：
        // 这是用户自己摆放的可交互 UI，不是残留遮挡，既不能上报也不该动它的容器。
        // （曾因 AI 改画布面板盖住标签取样点，逐层找到 .cm-host 当遮挡层整个禁点，
        //   导致整个工作台「全部无法操作」。）
        if (top.closest && top.closest(".cm-host, .side-panel, .tgb-aichat, .tgb-sim, .tgb-node-float")) continue;
        // 自身或祖先里覆盖 ≥35% 视口的 fixed/absolute 浮层才算“挡住整页”
        let layer = null, n = top;
        while (n && n !== document.body && n !== document.documentElement) {
          let cs;
          try { cs = getComputedStyle(n); } catch (_) { break; }
          if ((cs.position === "fixed" || cs.position === "absolute") &&
              cs.display !== "none" && cs.visibility !== "hidden") {
            const lr = n.getBoundingClientRect();
            if (lr.width * lr.height >= vw * 0.35) { layer = n; break; }
          }
          n = n.parentElement;
        }
        // 没找到大块 fixed/absolute 浮层：只是取样点落到了别的正常布局元素上（滚动/布局变化所致），
        // 不是「页面被遮挡」，绝不能把正常容器当遮挡层处理
        if (!layer) continue;
        let lcs = null;
        try { lcs = getComputedStyle(layer); } catch (_) {}
        const lr = layer.getBoundingClientRect();
        out.push({
          where: defs[i].where,
          top: desc(top),
          layer: desc(layer),
          area: Math.round(lr.width * lr.height / vw * 100),
          pe: lcs ? lcs.pointerEvents : "",
          z: lcs ? lcs.zIndex : "",
          pos: lcs ? lcs.position : "",
          kids: layer.children ? layer.children.length : 0,
          text: String(layer.textContent || "").trim().slice(0, 40),
          el: layer,
        });
      } catch (_) {}
    }
    return out;
  }

  /* 在标签栏位置检查是否被全屏层挡住；返回不可见的遮挡层列表 */
  function findInvisibleBlockers() {
    const out = [];
    try {
      const tab = document.querySelector(".tab.active") || document.querySelector(".tab");
      const pts = [];
      if (tab) {
        const r = tab.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) pts.push([r.left + r.width / 2, r.top + r.height / 2]);
      }
      const btns = ["tbNavBack", "tbNavFwd"];
      for (let i = 0; i < btns.length; i++) {
        const b = document.getElementById(btns[i]);
        if (!b) continue;
        const r = b.getBoundingClientRect();
        if (r.width > 0 && r.height > 0) pts.push([r.left + r.width / 2, r.top + r.height / 2]);
      }
      for (let i = 0; i < pts.length && out.length < 3; i++) {
        const el = fullscreenLayerAt(pts[i][0], pts[i][1]);
        if (el && isInvisibleLayer(el) && out.indexOf(el) < 0) out.push(el);
      }
    } catch (_) {}
    return out;
  }

  /* 标签位置是否存在「有内容」的遮挡（例如卡住的弹窗遮罩/图片灯箱） */
  function visibleBlockerAtTab() {
    try {
      const tab = document.querySelector(".tab.active") || document.querySelector(".tab");
      if (!tab) return null;
      const r = tab.getBoundingClientRect();
      if (r.width <= 0 || r.height <= 0) return null;
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      const top = document.elementFromPoint(x, y);
      if (top && top.closest && top.closest(".tab")) return null;
      return fullscreenLayerAt(x, y);
    } catch (_) { return null; }
  }

  /* ---------------- 自愈：解除阻塞 + 恢复状态 ---------------- */
  function recover(reason, opts) {
    opts = opts || {};
    const cfg = wdCfg();
    // enabled 只管「自动监测 / 自动恢复」；手动恢复（连按两次 Esc、提示条按钮、设置页按钮）始终可用
    if (!cfg.autoRecover && !opts.manual) return false;
    const now = Date.now();
    if (!opts.force && now - W.lastRecoverAt < 2500) return false;
    W.lastRecoverAt = now;
    W.recoverCount++;
    W.lastReason = String(reason || "");
    const did = [];

    // 1) 清除导航历史残留锁 / 重新校准 ← → 按钮
    try {
      if (typeof window.__ideNavSync === "function") {
        window.__ideNavSync();
        did.push("navSync");
      }
    } catch (_) {}

    // 2) 清理拖拽 / 分隔条残留状态（鼠标已松开却还锁着布局）
    try {
      const b = document.body;
      if (b) {
        ["resizing-x", "resizing-y", "dragging"].forEach(function (c) {
          if (b.classList.contains(c)) { b.classList.remove(c); did.push("body:" + c); }
        });
        if (/resize|grabbing|col-resize|row-resize/.test(b.style.cursor || "")) {
          b.style.cursor = "";
          did.push("cursor");
        }
      }
      const stuck = document.querySelectorAll(".dragging, .drag-over");
      if (stuck.length) {
        stuck.forEach(function (el) { el.classList.remove("dragging", "drag-over"); });
        did.push("drag:" + stuck.length);
      }
    } catch (_) {}

    // 3) 让不可见的全屏遮挡层不再拦截点击（只改 pointer-events，不删节点）
    try {
      const bs = findInvisibleBlockers();
      bs.forEach(function (el) { if (neutralize(el, "recover:" + reason)) did.push("neutralize"); });
    } catch (_) {}

    // 4) 重激活当前标签：修正「激活标签与可见内容不一致 / 编辑器空白」等状态错位，
    //    走 __ideActivateTab（activate）而非点击事件，不会触发 onUserClick（不会重连 SSH）
    try {
      if (typeof window.__ideReactivateActive === "function") {
        if (window.__ideReactivateActive()) did.push("reactivate");
      }
    } catch (_) {}

    // 5) 仍有可见遮挡（弹窗/灯箱）→ 先交给各弹层自己的 Esc 关闭逻辑；若还在，给出应急提示条
    let blocker = "";
    try {
      const vis = visibleBlockerAtTab();
      if (vis) {
        try {
          document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
        } catch (_) {}
        const vis2 = visibleBlockerAtTab();
        if (vis2) {
          blocker = desc(vis2);
          showPill("页面被遮挡层挡住，可能无法操作", { autoHide: 0, showReload: true });
          did.push("esc");
        }
      }
    } catch (_) {}

    report("recover", {
      reason: String(reason || ""),
      actions: did.join(","),
      blocker: blocker,
      active: window.__ideLastActive || "",
    });
    const DID_LABEL = {
      navSync: "校准导航", cursor: "重置光标", neutralize: "解除遮挡",
      reactivate: "重激活标签", esc: "尝试关闭弹层"
    };
    const didText = did.map(function (d) {
      if (DID_LABEL[d]) return DID_LABEL[d];
      if (d.indexOf("body:") === 0) return "清理拖拽态";
      if (d.indexOf("drag:") === 0) return "清理拖拽元素";
      return d;
    }).join("、");
    pushHistory("recover", opts.manual ? "手动恢复" : "自动恢复",
                (didText || String(reason || "已执行")) + (blocker ? "；仍有遮挡 " + blocker : ""), 0);
    return did.length > 0;
  }
  window.__ideRecover = function (reason) { return recover(reason || "manual", { force: true, manual: true }); };

  /* ---------------- 点击失败回调（由 00_preamble.js 诊断上报调用） ---------------- */
  window.__ideWatchdogAlert = function (kind, obj) {
    if (kind !== "deadclick" && kind !== "blocked") return;
    try {
      if (!wdCfg().enabled) return;
      const now = Date.now();
      W.alertCount++;
      const close = now - W.lastAlertAt < 3500;
      W.lastAlertAt = now;
      W.lastAlertKind = kind;
      if (!close) return;
      // 短时间内连续两次点击失效：判定界面卡住，立即自动恢复
      W.lastAlertAt = 0;
      const did = recover("click:" + kind, { force: true });
      pushHistory(kind, kind === "deadclick" ? "点击无响应" : "点击被遮挡",
                  obj ? JSON.stringify(obj).slice(0, 180) : "", 0);
      if (did) {
        report("watchdog", {
          action: "auto-recover-click", kind: kind, active: window.__ideLastActive || "",
          detail: obj ? JSON.stringify(obj).slice(0, 500) : "",
        });
      }
      const still = visibleBlockerAtTab();
      showPill(
        still ? "检测到页面被弹层遮挡，已尝试恢复" : "检测到点击无响应，已自动恢复",
        { autoHide: still ? 0 : 8000, showReload: !!still }
      );
    } catch (_) {}
  };

  /* ---------------- 周期自检 ---------------- */
  function autoHeal() {
    // a) 不可见全屏层持续出现 2 个周期（约 4s）→ 自动让出点击
    try {
      const bs = findInvisibleBlockers();
      if (bs.length) {
        const key = bs.map(desc).join("|");
        if (key === W.blockedKey) W.blockedStreak++;
        else { W.blockedKey = key; W.blockedStreak = 1; }
        if (W.blockedStreak >= 2) {
          let n = 0;
          bs.forEach(function (el) { if (neutralize(el, "autoheal")) n++; });
          W.blockedStreak = 0;
          W.blockedKey = "";
          if (n > 0) {
            showPill("已自动解除遮挡，页面可继续操作", { autoHide: 5000 });
            report("watchdog", { action: "auto-neutralize", layer: key, active: window.__ideLastActive || "" });
            pushHistory("autofix", "自动解除遮挡", key, 0);
          }
        }
      } else {
        W.blockedKey = "";
        W.blockedStreak = 0;
      }
    } catch (_) {}

    // b) 鼠标已松开却残留拖拽/调整尺寸状态 → 自动清理
    try {
      if (!W.pointerDown) {
        const b = document.body;
        const hasState = b && (b.classList.contains("resizing-x") || b.classList.contains("resizing-y"));
        const dragEls = hasState ? null : document.querySelectorAll(".splitter.dragging, .tab.dragging");
        if (hasState || (dragEls && dragEls.length)) {
          if (hasState) { b.classList.remove("resizing-x", "resizing-y"); }
          if (dragEls && dragEls.length) {
            for (let i = 0; i < dragEls.length; i++) dragEls[i].classList.remove("dragging");
          }
          report("watchdog", { action: "auto-clear-drag", active: window.__ideLastActive || "" });
          pushHistory("autofix", "清理残留拖拽态", "鼠标已松开，已清除 resizing-x / resizing-y / dragging", 0);
          recover("stuck-drag", { force: true });
        }
      }
    } catch (_) {}

    // c) 关键位置（标签 / 箭头 / 编辑区 / 标题栏 / 文件树）被「非弹窗」的浮层盖住 →
    //    连续 2 个周期即判定页面被挡住：让该层不再拦截点击 + 重激活当前标签 + 上报现场
    try {
      const spots = sampleSpots();
      if (spots.length) {
        const key = spots.map(function (s) { return s.where + ":" + s.layer; }).join("|");
        if (key === W.spotKey) W.spotStreak++;
        else { W.spotKey = key; W.spotStreak = 1; }
        if (W.spotStreak >= 2) {
          W.spotStreak = 0;
          W.spotKey = "";
          let n = 0;
          spots.forEach(function (s) { if (neutralize(s.el, "blocker:" + s.where)) n++; });
          report("blocker", {
            spots: spots.map(function (s) {
              return { where: s.where, top: s.top, layer: s.layer, area: s.area,
                       pe: s.pe, z: s.z, pos: s.pos, kids: s.kids, text: s.text };
            }),
            active: window.__ideLastActive || "",
          });
          recover("blocker:" + spots[0].where, { force: true });
          pushHistory("blocker", "浮层遮挡页面",
            spots.map(function (s) { return s.where + " → " + s.layer; }).join("；"), 0);
          if (n > 0) showPill("检测到有浮层挡住页面，已自动恢复响应", { autoHide: 6000, showReload: true });
        }
      } else {
        W.spotKey = "";
        W.spotStreak = 0;
      }
    } catch (_) {}

    // d) 主容器被显式设成 pointer-events:none（某次拖拽/加载态没复原）→ 整页点不动：改回 auto
    try {
      // .cm-host 是标签页内容宿主：一旦被残留状态禁点，整个工作台（画布/悬浮框/面板）都会失灵
      const sels = ["#sidebar", "#edGroups", ".editorarea", ".titlebar", "#activitybar", ".tabbar", ".cm-host"];
      for (let i = 0; i < sels.length; i++) {
        const nodes = document.querySelectorAll(sels[i]);
        for (let j = 0; j < nodes.length; j++) {
          const el = nodes[j];
          let cs;
          try { cs = getComputedStyle(el); } catch (_) { continue; }
          if (cs.display === "none" || cs.visibility === "hidden") continue;
          if (cs.pointerEvents === "none") {
            el.style.setProperty("pointer-events", "auto", "important");
            if (el.dataset) el.dataset.ideWdgPeFix = "1";
            report("autofix", {
              why: "pointer-events:" + sels[i], layer: desc(el),
              active: window.__ideLastActive || "",
            });
            pushHistory("autofix", "恢复容器可点击", "pointer-events:none → auto：" + sels[i] + " " + desc(el), 0);
          }
        }
      }
    } catch (_) {}
  }

  function tick() {
    const now = Date.now();
    const gap = now - W.lastTick;
    W.lastTick = now;
    W.ticks++;
    const cfg = wdCfg();
    const freezeMs = cfg.freezeSec * 1000;
    // 启动前 8 秒是页面初始化阶段，忽略计时器间隔波动，避免误报
    if (cfg.enabled && now - W.startedAt > 8000 && gap > freezeMs && !document.hidden) {
      W.freezeCount++;
      W.maxGap = Math.max(W.maxGap, gap);
      const sec = (gap / 1000).toFixed(1);
      report("freeze", {
        gap: gap,
        active: window.__ideLastActive || "",
        tabs: document.querySelectorAll(".tab").length,
        nodes: document.querySelectorAll("*").length,
      });
      recover("freeze:" + gap, { force: true });
      pushHistory("freeze", "主线程卡顿", "心跳间隔 " + sec + " 秒（阈值 " + cfg.freezeSec + " 秒），已自动恢复", Number(sec));
      showPill("页面刚才卡顿了 " + sec + " 秒，已自动恢复", { autoHide: 8000, showReload: true });
    }
    if (cfg.enabled && cfg.autoHeal && W.ticks % 2 === 0) autoHeal();

    // 主线程活着（心跳 / 轮询请求照常）但画面不再出帧 → 渲染/合成卡住。
    // 只在「最近 4 秒内还有用户点击」时判定（窗口被遮挡 / 最小化时 rAF 本来就会停，避免误报）
    try {
      if (cfg.enabled && !document.hidden && W.lastPointerAt && now - W.lastPointerAt < 4000) {
        const sinceRaf = now - (W.lastRafAt || W.startedAt);
        if (sinceRaf > 1600) W.jankStreak++;
        else W.jankStreak = 0;
        if (W.jankStreak >= 2) {
          W.jankStreak = 0;
          W.jankCount++;
          report("jank", {
            sinceRaf: sinceRaf,
            active: window.__ideLastActive || "",
            nodes: document.querySelectorAll("*").length,
          });
          recover("jank:" + sinceRaf, { force: true });
          pushHistory("jank", "画面渲染卡住", "rAF 停摆 " + (sinceRaf / 1000).toFixed(1) + " 秒，已尝试恢复", Number((sinceRaf / 1000).toFixed(1)));
          showPill("界面渲染似乎卡住了，已尝试恢复；若仍不动请点「刷新页面」", { autoHide: 0, showReload: true });
        }
      } else W.jankStreak = 0;
    } catch (_) {}

    // 每 30 秒比对一次前端资源指纹：标签页开太久会一直跑旧脚本，修复不生效
    if (cfg.enabled && cfg.versionCheck && W.ticks % 30 === 5) checkRev();

    // 自动隐藏（由 tick 控制，避免后台标签页计时器被节流后不触发）
    if (pillHideAt && now >= pillHideAt) hidePill();
  }

  /* ---------------- 版本比对：页面脚本是否落后于服务端 ---------------- */
  let revChecking = false;
  function checkRev() {
    if (revChecking || W.revShown || !window.__ideRev) return;
    revChecking = true;
    try {
      fetch("/api/ide/rev", { cache: "no-store" })
        .then(function (r) { return r && r.ok ? r.json() : null; })
        .then(function (d) {
          revChecking = false;
          if (!d || !d.rev || d.rev === window.__ideRev || W.revShown) return;
          W.revShown = true;
          report("rev", { have: window.__ideRev, srv: d.rev, active: window.__ideLastActive || "" });
          pushHistory("rev", "检测到新版本", "本地 " + (window.__ideRev || "?") + " → 服务端 " + d.rev + "，请刷新页面", 0);
          showPill("检测到新版本：点「刷新页面」加载最新脚本", { autoHide: 0, showReload: true });
        })
        .catch(function () { revChecking = false; });
    } catch (_) { revChecking = false; }
  }

  /* ---------------- 全局事件：指针状态 / 双击 Esc 应急恢复 ---------------- */
  document.addEventListener("pointerdown", function () { W.pointerDown = true; W.lastPointerAt = Date.now(); }, true);
  document.addEventListener("pointerup", function () { W.pointerDown = false; }, true);
  document.addEventListener("pointercancel", function () { W.pointerDown = false; }, true);
  window.addEventListener("blur", function () { W.pointerDown = false; }, true);

  let lastEscAt = 0;
  document.addEventListener("keydown", function (e) {
    if (!e || e.key !== "Escape") return;
    const now = Date.now();
    if (now - lastEscAt < 600) {
      lastEscAt = 0;
      recover("double-esc", { force: true });
      showPill("已执行恢复；若仍无法操作，请点「刷新页面」", { autoHide: 6000, showReload: true });
    } else {
      lastEscAt = now;
    }
  }, true);

  /* ---------------- 状态查询（控制台 / 排查用） ---------------- */
  window.__ideWatchdogStatus = function () {
    return {
      uptimeSec: Math.round((Date.now() - W.startedAt) / 1000),
      rev: window.__ideRev || "",
      maxGapMs: W.maxGap,
      freezeCount: W.freezeCount,
      jankCount: W.jankCount,
      rafIdleMs: Date.now() - (W.lastRafAt || W.startedAt),
      recoverCount: W.recoverCount,
      lastReason: W.lastReason,
      alertCount: W.alertCount,
      lastAlertKind: W.lastAlertKind,
      pointerDown: W.pointerDown,
      blockedStreak: W.blockedStreak,
      spotStreak: W.spotStreak,
      active: window.__ideLastActive || "",
      config: wdCfg(),
      historyCount: wdHistory().length,
    };
  };

  setInterval(tick, 1000);

  /* 上线信标：页面加载后报一次版本号 / 规模，日志里能确认「用户这个标签页跑的是哪版脚本」 */
  setTimeout(function () {
    try {
      report("boot", {
        rev: window.__ideRev || "",
        url: location.pathname + location.search,
        active: window.__ideLastActive || "",
        tabs: document.querySelectorAll(".tab").length,
        nodes: document.querySelectorAll("*").length,
        vw: innerWidth, vh: innerHeight,
        hidden: !!document.hidden,
        dpr: window.devicePixelRatio || 1,
      });
    } catch (_) {}
  }, 2500);
})();
