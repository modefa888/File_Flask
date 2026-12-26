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
   兜底入口：
     - 连续按两次 Esc：立即执行一次强制恢复（不打断正在编辑的内容）。
     - 右下角悬浮提示条「恢复响应 / 刷新页面」：自动恢复后仍无响应时出现。
     - 控制台可手动调用 window.__ideRecover("manual")；
       状态查看 window.__ideWatchdogStatus()。
   所有动作只做「解除阻塞 / 状态自愈」，不会修改用户的文件内容，也不 reload 页面。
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
  };
  window.__ideWatchdog = W;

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
      recover("pill", { force: true });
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
      const secs = opts.autoHide !== undefined ? opts.autoHide : 0;
      pillHideAt = secs > 0 ? Date.now() + secs : 0;
      if (secs > 0) pillTimer = setTimeout(hidePill, secs);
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
  /* 从某点向上找：覆盖视口 60% 以上、仍接收指针事件的 position:fixed 层 */
  function fullscreenLayerAt(x, y) {
    try {
      let el = document.elementFromPoint(x, y);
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

  function neutralize(el, why) {
    try {
      if (!el || !el.style) return false;
      if (el.dataset && el.dataset.ideWdgNeutralized === "1") return false;
      if (el.dataset) el.dataset.ideWdgNeutralized = "1";
      el.style.setProperty("pointer-events", "none", "important");
      report("autofix", {
        why: String(why || ""), layer: desc(el),
        z: (getComputedStyle(el).zIndex || ""),
        active: window.__ideLastActive || "",
      });
      return true;
    } catch (_) { return false; }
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
    return did.length > 0;
  }
  window.__ideRecover = function (reason) { return recover(reason || "manual", { force: true }); };

  /* ---------------- 点击失败回调（由 00_preamble.js 诊断上报调用） ---------------- */
  window.__ideWatchdogAlert = function (kind, obj) {
    if (kind !== "deadclick" && kind !== "blocked") return;
    try {
      const now = Date.now();
      W.alertCount++;
      const close = now - W.lastAlertAt < 3500;
      W.lastAlertAt = now;
      W.lastAlertKind = kind;
      if (!close) return;
      // 短时间内连续两次点击失效：判定界面卡住，立即自动恢复
      W.lastAlertAt = 0;
      const did = recover("click:" + kind, { force: true });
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
          recover("stuck-drag", { force: true });
        }
      }
    } catch (_) {}
  }

  function tick() {
    const now = Date.now();
    const gap = now - W.lastTick;
    W.lastTick = now;
    W.ticks++;
    // 启动前 8 秒是页面初始化阶段，忽略计时器间隔波动，避免误报
    if (now - W.startedAt > 8000 && gap > 3000 && !document.hidden) {
      W.freezeCount++;
      W.maxGap = Math.max(W.maxGap, gap);
      report("freeze", {
        gap: gap,
        active: window.__ideLastActive || "",
        tabs: document.querySelectorAll(".tab").length,
        nodes: document.querySelectorAll("*").length,
      });
      recover("freeze:" + gap, { force: true });
      showPill("页面刚才卡顿了 " + (gap / 1000).toFixed(1) + " 秒，已自动恢复", { autoHide: 8000, showReload: true });
    }
    if (W.ticks % 2 === 0) autoHeal();
    // 自动隐藏（由 tick 控制，避免后台标签页计时器被节流后不触发）
    if (pillHideAt && now >= pillHideAt) hidePill();
  }

  /* ---------------- 全局事件：指针状态 / 双击 Esc 应急恢复 ---------------- */
  document.addEventListener("pointerdown", function () { W.pointerDown = true; }, true);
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
      maxGapMs: W.maxGap,
      freezeCount: W.freezeCount,
      recoverCount: W.recoverCount,
      lastReason: W.lastReason,
      alertCount: W.alertCount,
      lastAlertKind: W.lastAlertKind,
      pointerDown: W.pointerDown,
      blockedStreak: W.blockedStreak,
      active: window.__ideLastActive || "",
    };
  };

  setInterval(tick, 1000);
})();
