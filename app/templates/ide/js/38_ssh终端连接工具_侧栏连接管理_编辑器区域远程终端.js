/* ============================================================================
 * 38_ SSH 终端连接工具：侧栏连接管理 + 编辑器区远程终端（仿 Xshell / FinalShell）
 *
 *   · 侧栏列出已保存的远程主机，可新建 / 编辑 / 复制 / 删除、一键连接；
 *   · 点击「连接」在右侧编辑器区打开一个真正的 PTY 终端（xterm.js），
 *     通过 SSE 收远端输出、POST 转发本地按键，支持 resize；
 *   · 连接信息（密码 / 私钥）加密保存在本机，前端提交经 transport 层再落库。
 *  后端：app/routes/ide/sshconn.py（paramiko）。
 *  本文件 include 在 16_ 之前，可复用闭包内的 showPanel / panels / activate /
 *  findTab / renderTabsAll / tabs / toast / esc / escAttr / uiConfirm 等。
 * ========================================================================== */
(function () {
  "use strict";

  // 注册侧栏面板（与插件系统一致：panels[id] 指向对应 .side-panel 的 id）
  if (typeof panels !== "undefined") panels.sshconn = "sshconnPanel";
  if (typeof titles !== "undefined") titles.sshconn = "终端连接";

  const SSH_VIEW_PREFIX = "\u0000ssh:";        // 编辑器区终端 tab 的 path 前缀（不可见字符，避免与文件路径冲突）
  const SESS = {};                          // sid -> { term, fit, es, cols, rows, tab }
  const SSHC = { conns: [], editing: null, paramiko: true };
  /* HTTP/1.1 下浏览器对同一域名并发连接数有限（Chrome 通常 6 个），每个 SSH 会话
     要占 1 条永久 SSE 长连接 + 命令输入 / 延迟探测等短连接；不做上限的话连开多个
     会把连接池占满，导致整个页面（含所有终端）卡死。留足余量给短请求，最多同时
     活跃 4 个会话、同时建连 2 个。 */
  const SSH_MAX_SESSIONS = 4;
  const SSH_MAX_CONNECTING = 2;
  function sshAliveCount() {
    return Object.keys(SESS).filter(sid => SESS[sid] && SESS[sid].alive).length;
  }
  function sshConnectingCount() {
    return tabs.filter(t => t && t.isSshTerm && t.sshConnecting).length;
  }

  /* 同一连接可开多个独立会话：每个会话一个标签，用 slot 区分。
     slot=1 沿用旧 path（\u0000ssh:<id>）以兼容旧会话快照；slot>=2 用 \u0000ssh:<id>#<slot>。 */
  function sshSlotOf(tab) {
    const s = tab && Number(tab.sshSlot);
    return s >= 1 ? s : 1;
  }
  function sshTabPath(c, slot) {
    return SSH_VIEW_PREFIX + c.id + (slot > 1 ? "#" + slot : "");
  }
  function sshTabsOf(c) {
    if (!c || !c.id) return [];
    const p0 = SSH_VIEW_PREFIX + c.id;
    return tabs.filter(t => t && t.isSshTerm && t.connId === c.id &&
      (t.path === p0 || t.path.indexOf(p0 + "#") === 0));
  }
  function sshNextSlot(c) {
    const used = new Set(sshTabsOf(c).map(sshSlotOf));
    let s = 1;
    while (used.has(s)) s++;
    return s;
  }
  function sshTabName(c, slot) {
    let tn = String(c.name == null ? "" : c.name).replace(/[\u0000-\u001f\u007f]/g, "").trim();
    if (!tn || /^ssh:/.test(tn)) tn = (c.user || "root") + "@" + (c.host || "远程主机");
    return slot > 1 ? tn + " #" + slot : tn;
  }

  function api(path, opts) {
    return fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts))
      .then(r => r.json()).catch(() => ({ error: "请求失败" }));
  }

  /* ==================================================================
     连接历史 & 每次连接时长：持久化到后端 store.db 的 ssh_history 表
     （GET/POST /api/ssh/history*），localStorage 仅作秒开缓存与后端未重启时的降级。
     每条记录 {id(sid), start, end, dur, status}：
       status = online(进行中) / closed(主动断开) / eof(远端关闭) / error(掉线) /
                reconnect(重连切换) / unload(页面关闭 / 服务重启)
     ================================================================== */
  const SSH_HIST_KEY = "ide.ssh.connHistory";
  const SSH_HIST_MIGRATED_KEY = "ide.ssh.histMigrated";
  const SSH_HIST_MAX = 100;                           // 单个连接最多保留 100 条
  let sshHistDbReady = false;                         // 后端新接口是否可用
  function sshHistLoad() {
    try {
      const d = JSON.parse(localStorage.getItem(SSH_HIST_KEY) || "{}");
      return (d && typeof d === "object" && !Array.isArray(d)) ? d : {};
    } catch (_) { return {}; }
  }
  function sshHistSave(all) {
    try { localStorage.setItem(SSH_HIST_KEY, JSON.stringify(all)); } catch (_) { /* 忽略 */ }
  }
  function sshHistPost(path, body) {
    return api(path, { method: "POST", body: JSON.stringify(body || {}) }).then(d => {
      if (d && d.ok) sshHistDbReady = true;
      return d;
    }).catch(() => null);
  }
  function sshHistStart(connId, sid) {
    if (!connId || !sid) return;
    const all = sshHistLoad();
    const list = Array.isArray(all[connId]) ? all[connId] : [];
    const start = Date.now();
    list.unshift({ id: sid, start: start, end: 0, dur: 0, status: "online" });
    all[connId] = list.slice(0, SSH_HIST_MAX);
    sshHistSave(all);
    sshHistPost("/api/ssh/history/start", { conn_id: connId, sid: sid, start: start });
  }
  function sshHistFinish(sid, status) {
    if (!sid) return;
    const all = sshHistLoad();
    let changed = false;
    Object.keys(all).forEach(k => {
      const list = all[k];
      if (!Array.isArray(list)) return;
      list.forEach(r => {
        if (r && r.id === sid && !r.end) {
          r.end = Date.now();
          r.dur = Math.max(0, r.end - (r.start || r.end));
          r.status = status || "closed";
          changed = true;
        }
      });
    });
    if (changed) sshHistSave(all);
    sshHistPost("/api/ssh/history/finish", { sid: sid, status: status || "closed" });
  }
  function sshHistFinishAll(status) {
    const all = sshHistLoad();
    let changed = false;
    const finished = [];
    Object.keys(all).forEach(k => {
      const list = all[k];
      if (!Array.isArray(list)) return;
      list.forEach(r => {
        if (r && !r.end) {
          r.end = Date.now();
          r.dur = Math.max(0, r.end - (r.start || r.end));
          r.status = status || "unload";
          changed = true;
          finished.push({ sid: r.id, status: r.status });
        }
      });
    });
    if (changed) sshHistSave(all);
    return finished;
  }
  function sshHistDelete(connId) {
    const all = sshHistLoad();
    if (all[connId]) { delete all[connId]; sshHistSave(all); }
  }
  function sshHistDurFmt(ms) {
    const s = Math.max(0, Math.floor((ms || 0) / 1000));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), ss = s % 60;
    if (h) return h + "小时" + (m ? m + "分" : "") + (ss ? ss + "秒" : "");
    if (m) return m + "分" + ss + "秒";
    return ss + "秒";
  }
  function sshHistTimeFmt(ts) {
    if (!ts) return "--";
    const d = new Date(ts), p = n => String(n).padStart(2, "0");
    return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " +
      p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
  }
  function sshHistStatusText(r) {
    if (!r.end) return "连接中";
    return ({ closed: "已断开", eof: "远端关闭", error: "异常断开",
      reconnect: "已重连", unload: "页面关闭" })[r.status] || "已断开";
  }
  /* 首次打开悬浮框时，把之前仅存于 localStorage 的历史一次性迁入数据库；
     只有 sync 成功才打标，后端未重启时保留本地记录，待重启后自动补迁。 */
  function sshHistMigrateOnce() {
    try { if (localStorage.getItem(SSH_HIST_MIGRATED_KEY) === "1") return Promise.resolve(); }
    catch (_) { return Promise.resolve(); }
    const all = sshHistLoad();
    const keys = Object.keys(all).filter(k => Array.isArray(all[k]) && all[k].length);
    if (!keys.length) {
      try { localStorage.setItem(SSH_HIST_MIGRATED_KEY, "1"); } catch (_) {}
      return Promise.resolve();
    }
    return Promise.all(keys.map(k => sshHistPost("/api/ssh/history/sync", { conn_id: k, items: all[k] })))
      .then(res => {
        if (res.some(d => d && d.ok)) {
          try { localStorage.setItem(SSH_HIST_MIGRATED_KEY, "1"); } catch (_) {}
        }
      });
  }
  /* 从数据库拉取最新历史，成功后覆盖本地缓存 */
  function sshHistPull(c) {
    return api("/api/ssh/history?conn_id=" + encodeURIComponent(c.id), { method: "GET" })
      .then(d => {
        if (!d || !d.ok || !Array.isArray(d.history)) return null;
        sshHistDbReady = true;
        const all = sshHistLoad();
        all[c.id] = d.history;
        sshHistSave(all);
        return d.history;
      }).catch(() => null);
  }

  /* 悬浮框：挂在 body 上（侧栏 .side-panel 有 overflow:auto，放里面会被裁掉），
     定位到按钮右侧、超出视口时自动翻到下方/左侧。 */
  let sshHistPop = null, sshHistPopTimer = null;
  function sshHistPopClose() {
    if (sshHistPop) { sshHistPop.remove(); sshHistPop = null; }
    if (sshHistPopTimer) { clearInterval(sshHistPopTimer); sshHistPopTimer = null; }
  }
  function sshHistPopOpen(c, btn) {
    const wasSame = sshHistPop && sshHistPop.dataset.connId === c.id;
    sshHistPopClose();
    if (wasSame) return;
    const pop = document.createElement("div");
    pop.className = "ssh-hist-pop";
    pop.dataset.connId = c.id;
    pop.innerHTML =
      '<div class="ssh-hist-hd"><i class="bi bi-clock-history"></i>' +
        '<span class="ssh-hist-title">连接历史 · ' + esc(c.name || ((c.user || "root") + "@" + c.host)) + '</span>' +
        '<span class="ssh-hist-src" title="历史记录持久化保存在服务器数据库中">本地缓存</span>' +
        '<button class="ssh-hist-clr" title="清空该连接的全部历史"><i class="bi bi-trash"></i></button>' +
        '<button class="ssh-hist-x" title="关闭"><i class="bi bi-x-lg"></i></button>' +
      '</div>' +
      '<div class="ssh-hist-sum"></div>' +
      '<div class="ssh-hist-list"></div>';
    document.body.appendChild(pop);
    sshHistPop = pop;
    if (typeof window.wbPopDrag === "function") {
      window.wbPopDrag(pop, { allow: ".ssh-hist-hd", scrollArea: ".ssh-hist-list" });
    }

    function render() {
      const list = (sshHistLoad()[c.id] || []).filter(r => r && r.start);
      const sum = pop.querySelector(".ssh-hist-sum");
      const box = pop.querySelector(".ssh-hist-list");
      const live = list.filter(r => !r.end);
      const done = list.filter(r => r.end && r.dur > 0);
      const total = done.reduce((a, r) => a + r.dur, 0) +
        live.reduce((a, r) => a + Math.max(0, Date.now() - r.start), 0);
      const avg = done.length ? total / (done.length + live.length) : 0;
      const max = done.reduce((a, r) => Math.max(a, r.dur), 0);
      sum.innerHTML =
        '<div><span>连接次数</span><b>' + list.length + '</b></div>' +
        '<div><span>累计时长</span><b>' + sshHistDurFmt(total) + '</b></div>' +
        '<div><span>平均时长</span><b>' + (list.length ? sshHistDurFmt(avg) : "--") + '</b></div>' +
        '<div><span>最长一次</span><b>' + (done.length ? sshHistDurFmt(max) : "--") + '</b></div>';
      if (!list.length) {
        box.innerHTML = '<div class="ssh-hist-empty"><i class="bi bi-clock-history"></i><br>暂无连接历史<br><small>点击连接后会自动记录每次时长</small></div>';
        return;
      }
      box.innerHTML = list.map((r, i) => {
        const ms = r.end ? (r.dur || 0) : Math.max(0, Date.now() - r.start);
        const st = sshHistStatusText(r);
        const cls = !r.end ? "live" : (r.status === "error" ? "err" : "done");
        return '<div class="ssh-hist-row">' +
          '<span class="ssh-hist-dot ' + cls + '"></span>' +
          '<div class="ssh-hist-rb">' +
            '<div class="ssh-hist-r1"><b>第 ' + (list.length - i) + ' 次</b>' +
              '<span class="ssh-hist-dur"> ' + sshHistDurFmt(ms) + '</span>' +
              '<span class="ssh-hist-tag ' + cls + '">' + st + '</span></div>' +
            '<div class="ssh-hist-r2">' + sshHistTimeFmt(r.start) +
              (r.end ? ' → ' + sshHistTimeFmt(r.end) : ' → 进行中…') + '</div>' +
          '</div>' +
        '</div>';
      }).join("");
    }
    render();
    if (sshHistPopTimer) clearInterval(sshHistPopTimer);
    sshHistPopTimer = setInterval(() => {
      if (!document.body.contains(pop)) { sshHistPopClose(); return; }
      render();
    }, 1000);

    pop.querySelector(".ssh-hist-x").onclick = sshHistPopClose;
    pop.querySelector(".ssh-hist-clr").onclick = async () => {
      const ok = typeof uiConfirm === "function"
        ? await uiConfirm("清空连接历史", "确定清空「" + c.name + "」的全部连接历史吗？", "清空", true)
        : true;
      if (!ok) return;
      await sshHistPost("/api/ssh/history/clear", { conn_id: c.id });
      sshHistDelete(c.id);
      render();
    };

    // 定位：优先贴按钮右侧；右边放不下就放到按钮下方，再兜底左移 / 上移
    const rect = btn.getBoundingClientRect();
    const popRect = pop.getBoundingClientRect();
    const w = popRect.width || 320, h = popRect.height || 300, gap = 8;
    let left = rect.right + gap, top = rect.top - 6;
    if (left + w > window.innerWidth - 8) left = rect.left - w - gap;
    if (left < 8) left = Math.max(8, Math.min(window.innerWidth - w - 8, rect.left));
    if (top + h > window.innerHeight - 8) top = window.innerHeight - h - 8;
    if (top < 8) top = 8;
    pop.style.left = left + "px";
    pop.style.top = top + "px";

    // 数据库优先：先迁移旧本地记录，再拉取数据库最新覆盖缓存并刷新悬浮框
    sshHistMigrateOnce().then(() => sshHistPull(c)).then(dbList => {
      if (!dbList || sshHistPop !== pop || !document.body.contains(pop)) return;
      const src = pop.querySelector(".ssh-hist-src");
      if (src) { src.textContent = "已存数据库"; src.classList.add("db"); }
      render();
    });
  }
  // 页面刷新 / 关闭时结束进行中的会话，用 sendBeacon 尽力把结算写回数据库
  window.addEventListener("beforeunload", () => {
    const fin = sshHistFinishAll("unload");
    try {
      fin.forEach(x => navigator.sendBeacon("/api/ssh/history/finish",
        new Blob([JSON.stringify({ sid: x.sid, status: x.status })], { type: "application/json" })));
    } catch (_) {}
  });
  // 点击别处 / 按 Esc 关闭历史悬浮框（排除历史按钮本身，避免 point 时先关后开）
  document.addEventListener("mousedown", e => {
    if (!sshHistPop) return;
    if (e.target.closest && (e.target.closest(".ssh-hist-pop") || e.target.closest('[data-act="hist"]'))) return;
    sshHistPopClose();
  }, true);
  document.addEventListener("keydown", e => { if (e.key === "Escape") sshHistPopClose(); }, true);

  function base64ToBytes(b64) {
    const bin = atob(b64), len = bin.length;
    const out = new Uint8Array(len);
    for (let i = 0; i < len; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  /* ==================================================================
     自定义下拉框：原生 <select> 留作数据源（.value / change 照旧），
     收起态与菜单换成自绘样式；菜单宽度按最长选项自适应，长文案不会截断。
     ================================================================== */
  function sshSelSync(sel) {
    const wrap = sel && sel._sshWrap;
    if (!wrap) return;
    const opt = sel.options[sel.selectedIndex] || null;
    const tx = wrap.querySelector(".ssh-sel-tx");
    if (tx) tx.textContent = opt ? String(opt.textContent || "").trim() : "";
    const dis = !!sel.disabled;
    wrap.classList.toggle("disabled", dis);
    const btn = wrap.querySelector(".ssh-sel-btn");
    if (btn) { btn.disabled = dis; btn.setAttribute("aria-disabled", dis ? "true" : "false"); }
    wrap.querySelectorAll(".ssh-sel-opt").forEach(function (b) {
      const on = b.dataset.v === sel.value;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  }
  function sshSelUpgrade(root) {
    const scope = root || document.getElementById("modalOverlay");
    if (!scope || !scope.querySelectorAll) return;
    scope.querySelectorAll("select").forEach(function (sel) {
      if (sel._sshWrap) { sshSelSync(sel); return; }
      const wrap = document.createElement("div");
      wrap.className = "ssh-sel";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ssh-sel-btn";
      btn.setAttribute("aria-haspopup", "listbox");
      btn.setAttribute("aria-expanded", "false");
      btn.innerHTML = '<span class="ssh-sel-tx"></span><i class="bi bi-chevron-down"></i>';
      const menu = document.createElement("div");
      menu.className = "ssh-sel-menu";
      menu.setAttribute("role", "listbox");
      Array.from(sel.options).forEach(function (o) {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "ssh-sel-opt";
        b.dataset.v = o.value;
        b.setAttribute("role", "option");
        b.innerHTML = '<span>' + esc(String(o.textContent || "").trim()) + '</span>' +
          '<i class="bi bi-check2"></i>';
        if (o.disabled) b.disabled = true;
        menu.appendChild(b);
      });
      wrap.appendChild(btn);
      wrap.appendChild(menu);
      sel.parentNode.insertBefore(wrap, sel.nextSibling);
      sel.classList.add("ssh-sel-native");
      sel.tabIndex = -1;
      sel._sshWrap = wrap;
      sel._sshSync = function () { sshSelSync(sel); };
      wrap._sshSel = sel;
      sel.addEventListener("change", function () { sshSelSync(sel); });
      const field = sel.closest("label");
      if (field) {
        field.classList.add("ssh-sel-field");
        field.addEventListener("click", function (e) {
          if (e.target.closest(".ssh-sel") || sel.disabled) return;
          e.preventDefault();
          if (wrap.classList.contains("open")) sshSelCloseOne(wrap);
          else sshSelOpen(wrap);
        });
      }
      sshSelSync(sel);
    });
  }
  function sshSelCloseOne(wrap) {
    if (!wrap) return;
    wrap.classList.remove("open", "up");
    const btn = wrap.querySelector(".ssh-sel-btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
    wrap.querySelectorAll(".ssh-sel-opt.kb").forEach(function (b) { b.classList.remove("kb"); });
  }
  function sshSelCloseAll(except) {
    document.querySelectorAll(".ssh-sel.open").forEach(function (w) {
      if (w !== except) sshSelCloseOne(w);
    });
  }
  function sshSelMenuWidth(menu, btnWidth) {
    const opt = menu.querySelector(".ssh-sel-opt");
    const ctx = document.createElement("canvas").getContext("2d");
    if (ctx && opt) ctx.font = getComputedStyle(opt).font || "13px sans-serif";
    let w = 0;
    menu.querySelectorAll(".ssh-sel-opt > span").forEach(function (sp) {
      if (ctx) w = Math.max(w, ctx.measureText(sp.textContent || "").width);
    });
    const cap = Math.max(150, Math.min(360, window.innerWidth - 16));
    return Math.min(cap, Math.max(Math.round(btnWidth), Math.ceil(w) + 76, 150));
  }
  function sshSelOpen(wrap) {
    const sel = wrap._sshSel;
    if (!sel || sel.disabled) return;
    sshSelSync(sel);
    sshSelCloseAll(wrap);
    const btn = wrap.querySelector(".ssh-sel-btn");
    const menu = wrap.querySelector(".ssh-sel-menu");
    wrap.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    const r = btn.getBoundingClientRect();
    const width = sshSelMenuWidth(menu, r.width);
    menu.style.width = width + "px";
    menu.style.maxHeight = Math.min(248, window.innerHeight - 24) + "px";
    const h = menu.offsetHeight || 0;
    let top = r.bottom + 6, up = false;
    if (h && top + h > window.innerHeight - 8 && r.top - 6 - h > 8) {
      top = r.top - 6 - h;
      up = true;
    }
    menu.style.left = Math.round(Math.max(8, Math.min(r.left, window.innerWidth - width - 8))) + "px";
    menu.style.top = Math.round(top) + "px";
    wrap.classList.toggle("up", up);
    const cur = menu.querySelector(".ssh-sel-opt.on") || menu.querySelector(".ssh-sel-opt");
    if (cur) cur.classList.add("kb");
  }
  document.addEventListener("click", function (e) {
    const t = e.target;
    if (!t || !t.closest) { sshSelCloseAll(); return; }
    const opt = t.closest(".ssh-sel-opt");
    if (opt && !opt.disabled) {
      const wrap = opt.closest(".ssh-sel");
      const sel = wrap && wrap._sshSel;
      if (sel) {
        sel.value = opt.dataset.v;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        sshSelSync(sel);
      }
      sshSelCloseOne(wrap);
      return;
    }
    const btn = t.closest(".ssh-sel-btn");
    if (btn) {
      const wrap = btn.closest(".ssh-sel");
      if (!wrap) return;
      if (wrap.classList.contains("open")) sshSelCloseOne(wrap);
      else sshSelOpen(wrap);
      return;
    }
    if (t.closest(".ssh-sel-field")) return;
    if (!t.closest(".ssh-sel")) sshSelCloseAll();
  });
  document.addEventListener("keydown", function (e) {
    const open = document.querySelector(".ssh-sel.open");
    if (!open) return;
    const opts = Array.from(open.querySelectorAll(".ssh-sel-opt:not([disabled])"));
    const cur = open.querySelector(".ssh-sel-opt.kb");
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      sshSelCloseOne(open);
      const b = open.querySelector(".ssh-sel-btn");
      if (b) b.focus();
      return;
    }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      let i = opts.indexOf(cur);
      i = e.key === "ArrowDown" ? Math.min(opts.length - 1, i + 1) : Math.max(0, i - 1);
      opts.forEach(function (o) { o.classList.remove("kb"); });
      if (opts[i]) {
        opts[i].classList.add("kb");
        opts[i].scrollIntoView({ block: "nearest" });
      }
      return;
    }
    if ((e.key === "Enter" || e.key === " ") && cur) {
      e.preventDefault();
      cur.click();
    }
  }, true);
  document.addEventListener("scroll", function (e) {
    const t = e.target;
    if (t && t.nodeType === 1 && t.closest && t.closest(".ssh-sel-menu")) return;
    sshSelCloseAll();
  }, true);
  window.addEventListener("resize", function () { sshSelCloseAll(); });

  /* ---------- 远端当前目录：从 shell 提示符里解析 ----------
     远端 bash / zsh 的默认提示符形如 root@host:~#  或  user@host:/var/log$。
     每次收到输出就看末尾是不是新提示符，是则取路径更新状态栏；~ 用后端
     返回的 home 展开成绝对路径。识别不到（自定义 PS1 等）就保持上一次的值。 */
  function stripAnsiLite(s) {
    return String(s)
      .replace(/\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g, "")          // OSC（标题 / 超链接等）
      .replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "")                    // CSI（颜色 / 光标）
      .replace(/\x1b[()][A-Za-z0-9]/g, "")                          // 字符集切换
      .replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, "");    // 其余控制字符
  }
  /* 连接时后端探测到的系统信息 → 「中文说明」行（服务器没有 MOTD 输出时的兜底） */
  function sysInfoRows(s) {
    if (!s) return [];
    const rows = [];
    const g = k => String(s[k] == null ? "" : s[k]).trim();
    if (g("kernel")) rows.push("**系统版本**：" + g("kernel") + "。");
    const bits = [];
    if (g("load")) bits.push("负载 " + g("load"));
    const mem = g("mem").split(/\s+/);
    if (mem.length >= 3) bits.push("内存已用 " + mem[1] + "/" + mem[0] + " MB（可用 " + mem[2] + " MB）");
    const disk = g("disk").split(/\s+/);
    if (disk.length >= 3) bits.push("根分区已用 " + disk[2] + "（共 " + disk[0] + "）");
    const up = parseFloat(g("uptime"));
    if (up > 0) {
      const d = Math.floor(up / 86400), h = Math.floor((up % 86400) / 3600);
      bits.push("已运行 " + (d > 0 ? d + " 天 " : "") + h + " 小时");
    }
    const users = g("users");
    if (/^\d+$/.test(users) && users !== "0") bits.push("登录用户 " + users + " 个");
    if (bits.length) rows.push("**资源概览**：" + bits.join("，") + "。");
    return rows;
  }
  function expandRemoteTilde(p, home) {
    if (p === "~") return home || "~";
    if (p.indexOf("~/") === 0) return (home || "~") + p.slice(1);
    return p;
  }
  function sshTrackCwd(sess, text) {
    if (!sess || !text) return;
    const clean = stripAnsiLite(text);
    if (!clean) return;
    sess.cwdBuf = ((sess.cwdBuf || "") + clean).slice(-600);         // 只留尾巴，避免长输出攒内存
    if (sess.cwdBuf.indexOf("@") < 0) return;
    const m = sess.cwdBuf.match(/(?:^|[\r\n])[^\r\n@]{0,80}@[^\s:\r\n]{1,64}:([~/][^\s#$]{0,255})[#$]\s*$/);
    if (!m) return;                                                  // 末尾不是提示符（命令正在跑）
    const p = expandRemoteTilde(m[1].trim(), sess.home);
    if (!p || p.charAt(0) !== "/" || p === sess.cwd) return;
    sess.cwd = p;
    if (sess.tab) sess.tab.sshCwd = p;
    if (active === sess.tab) renderStatusRoot(sess.tab);             // 只有当前激活的终端才刷新状态栏
  }

  /* ---------------- 侧栏列表 ---------------- */
  async function loadSshConns() {
    const d = await api("/api/ssh/list", { method: "GET" });
    if (d.error) { toast(d.error, "err"); return; }
    SSHC.conns = d.connections || [];
    SSHC.paramiko = d.paramiko !== false;
    renderSshList();
    // 首次加载完成后，按上次记录恢复「未连接」的 SSH 占位标签（点击后才建连）
    if (!SSHC.restored) {
      SSHC.restored = true;
      whenSessionRestored(sshSessionRestore);       // 等通用会话恢复收尾，别抢焦点、别误建连
    }
  }
  /* ---------- 活动栏角标：当前「已连接」的 SSH 会话数 ----------
     与侧栏卡片上那个「停止 / 播放」按钮同源（SESS 里 alive 的会话），
     连接、断开、关闭标签都会重算，不会出现角标和侧栏状态对不上。 */
  function sshBadgeSync() {
    const el = $("actSshBadge");
    if (!el) return;
    const n = Object.keys(SESS).filter(sid => SESS[sid] && SESS[sid].alive).length;
    el.textContent = n > 99 ? "99+" : String(n);
    el.style.display = n > 0 ? "" : "none";          // 没有连接就不显示角标
    const act = el.closest ? el.closest(".act") : null;
    if (act) {                                       // 悬停提示补上数量，原始标题只记一次
      if (!act.dataset.baseTitle) act.dataset.baseTitle = act.title || "";
      act.title = n ? act.dataset.baseTitle + "（已连接 " + n + " 个）" : act.dataset.baseTitle;
    }
  }

  function renderSshList() {
    sshBadgeSync();
    const box = $("sshList");
    if (!box) return;
    if (!SSHC.paramiko) {
      box.innerHTML = '<div class="ph warn">后端未安装 paramiko，无法连接远程主机。\n请执行 <code>pip install paramiko</code> 后重启服务。</div>';
      return;
    }
    if (!SSHC.conns.length) {
      box.innerHTML = '<div class="ph">还没有 SSH 连接。<br>点上方「新建连接」添加一台远程主机（host / 端口 / 用户 / 密码或私钥）。</div>';
      return;
    }
    box.innerHTML = "";
    SSHC.conns.forEach(c => {
      const list = sshTabsOf(c);                            // 该连接的全部会话标签（同一服务器可多开）
      const open = list.length > 0;                         // 标签存在（可能是刷新后保留的未连接占位）
      const focused = list.some(t => t.host.classList.contains("active"));   // 当前正在前台看的那个
      const online = list.some(t => t.sshSid && SESS[t.sshSid]);
      const connecting = list.some(t => t.sshConnecting);
      const item = document.createElement("div");
      item.className = "ssh-item" + (open ? " open" : "") + (focused ? " active" : "") +
        (connecting ? " connecting" : "");
      item.dataset.id = c.id;
      item.innerHTML =
        '<div class="ssh-main">' +
          '<i class="bi bi-hdd-network"></i>' +
          '<div class="ssh-meta">' +
            '<div class="ssh-name">' + esc(c.name) +
              (list.length > 1 ? '<span class="ssh-sess-n" title="已打开 ' + list.length + ' 个会话">' + list.length + '</span>' : '') +
            '</div>' +
            '<div class="ssh-sub">' + esc(c.user || "root") + '@' + esc(c.host) + ':' + esc(String(c.port || 22)) +
              (c.remark ? ' · ' + esc(c.remark) : '') + '</div>' +
          '</div>' +
        '</div>' +
        '<div class="ssh-acts">' +
          (online
            ? '<button data-act="open" title="断开并关闭该连接的全部会话" class="ssh-stop"><i class="bi bi-stop-fill"></i></button>'
            : connecting
              ? '<button data-act="open" title="连接中…（点击查看进度）" class="ssh-connecting-btn"><i class="bi bi-arrow-repeat"></i></button>'
              : '<button data-act="open" title="' + (open ? "连接（标签已保留，当前未连接）" : "连接并打开终端") + '"><i class="bi bi-play-fill"></i></button>') +
          '<button data-act="hist" title="连接历史与每次连接时长"><i class="bi bi-clock-history"></i></button>' +
          '<button data-act="newterm" title="新开一个独立会话（同一服务器可同时开多个终端）"><i class="bi bi-terminal-plus"></i></button>' +
          '<button data-act="edit" title="编辑"><i class="bi bi-pencil-square"></i></button>' +
          '<button data-act="dup" title="复制连接"><i class="bi bi-files"></i></button>' +
          '<button data-act="del" title="删除"><i class="bi bi-trash"></i></button>' +
        '</div>';
      if (typeof openFolderManagerView === "function") {
        const _fmBtn = document.createElement("button");
        _fmBtn.title = "文件管理器（可视化浏览远程主机文件）";
        _fmBtn.innerHTML = '<i class="bi bi-folder2-open"></i>';
        _fmBtn.onclick = (e) => { e.stopPropagation(); openFolderManagerView(c); };
        item.querySelector(".ssh-acts").prepend(_fmBtn);
      }
      item.querySelector('[data-act="open"]').onclick = () => {
        if (!online) { connectSsh(c); return; }    // 未连接（没有标签，或只剩占位标签）→ 建连
        // 已连接：按钮是「停止」，断开并关闭该连接的所有会话标签
        list.slice().forEach(tab => {
          if (typeof closeTab === "function") { closeTab(tab); return; }
          try { if (typeof tab.onBeforeClose === "function") tab.onBeforeClose(); } catch (e) { /* 忽略 */ }
          try { tab.host.remove(); } catch (e) { /* 忽略 */ }
          const i = tabs.indexOf(tab);
          if (i >= 0) tabs.splice(i, 1);
        });
        renderTabsAll();
      };
      item.querySelector('[data-act="hist"]').onclick = (e) => sshHistPopOpen(c, e.currentTarget);
      item.querySelector('[data-act="newterm"]').onclick = () => sshNewSession(c);
      item.querySelector('[data-act="edit"]').onclick = () => openSshEditor(c);
      item.querySelector('[data-act="dup"]').onclick = () => openSshEditor(Object.assign({}, c, { id: "", name: c.name + " 副本" }));
      item.querySelector('[data-act="del"]').onclick = () => deleteSsh(c);
      // 整行可点（和「常用命令」项、数据库 / 文件夹管理器的做法一致）：
      // connectSsh 内部已覆盖三种情况——已连接 → 切到对应终端标签；只剩刷新恢复的
      // 占位标签 → 复用该标签建连；没打开过 → 新建标签并建连。
      // 右侧操作按钮各有自己的点击逻辑，这里用 closest 挡住冒泡，避免「点删除」顺带连一次。
      item.title = connecting ? "连接中…（点击查看进度）" : (open ? "点击切换到该终端" : "点击连接并在右侧打开终端");
      item.onclick = (e) => {
        if (e.target.closest && e.target.closest(".ssh-acts")) return;
        connectSsh(c);
      };
      box.appendChild(item);
    });
  }

  /* ---------- 侧栏高亮：已打开（open）/ 当前正在查看（active） ----------
     与数据库（dbcSyncOpenMarks）、文件夹管理器（fmSyncOpenMarks）完全同一套机制：
     标签的增删 / 切换统一走 00_preamble 的 renderTabsAll / activate，那里回调本函数，
     所以这里只按当前标签状态刷一遍样式即可。 */
  function sshSyncOpenMarks() {
    const box = $("sshList");
    if (!box) return;
    box.querySelectorAll(".ssh-item").forEach(item => {
      if (!item.dataset.id) return;                    // 「常用命令」项没有连接 id，不参与
      const c = SSHC.conns.find(x => x && x.id === item.dataset.id);
      const list = sshTabsOf(c);
      item.classList.toggle("open", list.length > 0);
      item.classList.toggle("active", list.some(t => t.host.classList.contains("active")));
      const badge = item.querySelector(".ssh-sess-n");
      if (list.length > 1) {
        if (badge) badge.textContent = list.length;
        else {
          const n = document.createElement("span");
          n.className = "ssh-sess-n";
          n.title = "已打开 " + list.length + " 个会话";
          n.textContent = list.length;
          const nm = item.querySelector(".ssh-name");
          if (nm) nm.appendChild(n);
        }
      } else if (badge) badge.remove();
    });
  }
  window.sshSyncOpenMarks = sshSyncOpenMarks;

  /* ---------------- 连接 / 编辑器区终端 ---------------- */

  /* ---------- 会话持久化：刷新后保留 SSH 标签，但不自动连接 ----------
     通用会话恢复（00_preamble 的 sessionSaveTabs）跳过了 SSH 终端，这里单独记
     一份「打开的连接 id」；刷新后按原顺序恢复成「未连接」的占位标签，等用户点击
     标签或「连接」按钮时才真正建连——避免刷新时在不知情的情况下占用服务器资源。 */
  const SSH_OPEN_KEY = "ide.session.sshTabs";
  function sshSessionAllowed() {
    return (typeof ideSettingGet !== "function") || !!ideSettingGet("restoreSession", true);
  }
  function sshSessionSave() {
    if (!sshSessionAllowed()) return;
    try {
      const ids = tabs.filter(t => t && t.isSshTerm && t.connId)
        .map(t => ({ id: t.connId, slot: sshSlotOf(t) }));
      localStorage.setItem(SSH_OPEN_KEY, JSON.stringify(ids));
    } catch (_) { /* localStorage 不可用则放弃 */ }
  }
  function sshCleanStaleTabs() {
    if (!SSHC.paramiko) return;
    // 旧版会话快照恢复出来的 ssh:<id> 空白标签（名字 / 图标都是路径，不是真正的终端），
    // 混在标签栏里会误导，这里统一清掉
    const stale = tabs.filter(t => t && !t.isSshTerm &&
      /^[\u0000-\u001f]*ssh:[^/]*$/i.test(String(t.path || "")));
    if (!stale.length) return;
    stale.forEach(t => {
      try { t.host.remove(); } catch (e) { /* 忽略 */ }
      const i = tabs.indexOf(t);
      if (i >= 0) tabs.splice(i, 1);
    });
    renderTabsAll();
    if (typeof sessionSaveTabs === "function") sessionSaveTabs();
  }
  /* 等通用会话恢复（00_preamble 的 sessionRestore）彻底结束再恢复 SSH 标签：
     两者是各自独立的异步流程，SSH 这边只依赖一个 /api/ssh/list 请求，往往先返回，
     于是会抢在文件标签建好之前激活占位标签 —— 表现为「一刷新就跳到远程终端标签」，
     而 activate() 又会触发占位标签的 onActivate（点击标签即连接），顺带把连接也建了。 */
  function whenSessionRestored(fn) {
    let done = false;
    const run = () => {
      if (done) return;
      done = true;
      document.removeEventListener("ide:session-restored", run);
      setTimeout(fn, 0);                            // 让出当前调用栈，等恢复流程彻底收尾
    };
    if (window.__ideSessionRestored) { run(); return; }
    document.addEventListener("ide:session-restored", run);
    setTimeout(run, 4000);                          // 兜底：会话恢复异常时也不能不恢复 SSH 标签
  }
  function sshSessionRestore() {
    if (!sshSessionAllowed() || !SSHC.paramiko) return;
    sshCleanStaleTabs();
    let recs;
    try { recs = JSON.parse(localStorage.getItem(SSH_OPEN_KEY) || "[]"); } catch (_) { return; }
    if (!Array.isArray(recs) || !recs.length) return;
    let first = null;
    recs.forEach(rec => {
      // 兼容旧版只存连接 id 字符串的快照
      const id = typeof rec === "string" ? rec : (rec && rec.id);
      const slot = (rec && Number(rec.slot)) || 1;
      const c = SSHC.conns.find(x => x && x.id === id);
      if (!c) return;
      // 单个连接数据异常不应拖垮整轮恢复
      try {
        const t = openSshPlaceholderTab(c, slot);  // 只恢复标签，不建连
        if (!first) first = t;
      } catch (e) { console.warn("SSH 标签恢复失败", id, e); }
    });
    // 占位标签的 host 只有 activate 才会加 .active（.cm-host 默认 display:none），
    // 没有激活就只剩一条标签栏、编辑区一片空白。已有其它标签被激活时不抢焦点；
    // 恢复过程的激活只负责「显示」，建连只由用户点标签 / 点「连接」按钮触发。
    if (!active) {
      const other = tabs.filter(t => t && !t.isSshTerm).pop();   // 有其它标签就优先显示它
      const t = other || first || tabs[tabs.length - 1];
      if (t) activate(t);
    }
  }

  /* 打开（或复用）一个 SSH 标签页，只建标签不建连：连接过程先在页内展示进度 */
  function sshEnsureTab(c, slot) {
    slot = slot || 1;
    const path = sshTabPath(c, slot);
    const exist = findTab(path);
    if (exist) return exist;
    const host = document.createElement("div");
    host.className = "cm-host ssh-host";
    const tab = {
      path: path, name: sshTabName(c, slot), host: host,
      // 图标颜色与左侧「终端连接」活动栏图标同源（--ide-c-ssh）
      iconHtml: '<i class="bi bi-hdd-network" style="color:var(--ide-c-ssh)"></i>',
      isSshTerm: true, connId: c.id, sshSlot: slot,
      // 必须带编辑组：mountHost 按 group 找容器，缺了 host 永远挂不进编辑区（页面一片空白）
      group: (typeof curGroup === "number" && curGroup >= 0) ? curGroup : 0,
    };
    tabs.push(tab);
    renderTabsAll();
    renderSshList();
    return tab;
  }

  /* 连接中 / 连接失败页的顶栏：标题 + 状态 + 关闭按钮 */
  function sshConnBar(tab, c, statusText) {
    const bar = document.createElement("div");
    bar.className = "ssh-term-bar";
    bar.innerHTML = '<span class="ssh-term-t"><i class="bi bi-hdd-network"></i> ' +
      esc(tab.name) + ' · ' + esc(c.user || "root") + '@' + esc(c.host) + ':' + esc(String(c.port || 22)) + '</span>';
    const st = document.createElement("span");
    st.className = "ssh-term-st";
    st.style.marginLeft = "auto";
    st.textContent = statusText;
    const closeBtn = document.createElement("button");
    closeBtn.className = "ssh-term-x";
    closeBtn.innerHTML = '<i class="bi bi-x-lg"></i>';
    closeBtn.title = "关闭标签";
    closeBtn.onclick = () => {
      if (typeof closeTab === "function") closeTab(tab);
      else tab.host.innerHTML = "";
    };
    bar.appendChild(st);
    bar.appendChild(closeBtn);
    return { bar, st };
  }
  /* 连接尚未建立时关闭标签：标记取消（请求返回后释放后端会话）并刷新侧栏 / 会话记录 */
  function sshConnBindClose(tab) {
    tab.onBeforeClose = () => {
      tab.sshCancelled = true;
      tab.sshConnecting = false;
      setTimeout(sshSessionSave, 0);
      setTimeout(renderSshList, 0);
    };
  }
  function buildSshLoading(tab, c) {
    tab.host.innerHTML = "";
    const wrap = document.createElement("div");
    wrap.className = "ssh-term-wrap";
    const head = sshConnBar(tab, c, "连接中…");
    const body = document.createElement("div");
    body.className = "ssh-connecting";
    body.innerHTML =
      '<div class="ssh-conn-ring"></div>' +
      '<div class="ssh-conn-t">正在连接 ' + esc((c.user || "root") + "@" + c.host + ":" + (c.port || 22)) + '</div>' +
      '<div class="ssh-conn-s">正在建立 SSH 会话，连接成功后会自动进入终端</div>' +
      '<div class="ssh-conn-bar"><span></span></div>';
    wrap.appendChild(head.bar);
    wrap.appendChild(body);
    tab.host.appendChild(wrap);
    sshConnBindClose(tab);
  }
  function buildSshConnError(tab, c, msg) {
    tab.host.innerHTML = "";
    const wrap = document.createElement("div");
    wrap.className = "ssh-term-wrap";
    const head = sshConnBar(tab, c, "连接失败");
    head.st.classList.add("bad");
    head.st.onclick = () => { if (!tab.sshConnecting) sshConnectTab(tab, c); };
    const body = document.createElement("div");
    body.className = "ssh-connecting ssh-conn-err";
    body.innerHTML =
      '<div class="ssh-conn-err-ico"><i class="bi bi-wifi-off"></i></div>' +
      '<div class="ssh-conn-t">连接 ' + esc((c.user || "root") + "@" + c.host + ":" + (c.port || 22)) + ' 失败</div>' +
      '<div class="ssh-conn-err-m">' + esc(msg || "连接失败") + '</div>' +
      '<div class="ssh-conn-err-act"><button class="g-btn ssh-retry"><i class="bi bi-arrow-clockwise"></i> 重试连接</button></div>';
    const retry = body.querySelector(".ssh-retry");
    if (retry) retry.onclick = () => { if (!tab.sshConnecting) sshConnectTab(tab, c); };
    wrap.appendChild(head.bar);
    wrap.appendChild(body);
    tab.host.appendChild(wrap);
    sshConnBindClose(tab);
  }

  /* 在指定标签上建立会话（新建会话 / 复用占位或失败标签共用） */
  async function sshConnectTab(tab, c) {
    tab.onUserClick = null;                        // 复用刷新后保留的占位标签：解除占位行为
    tab.onActivate = null;
    tab.sshPlaceholder = false;
    tab.sshCancelled = false;
    tab.sshConnecting = true;
    buildSshLoading(tab, c);                       // 先打开对应标签页，在页内显示连接进度
    activate(tab);
    renderSshList();                               // 侧栏项转为「已打开 / 连接中」
    sshSessionSave();
    let r;
    try { r = await api("/api/ssh/open", { method: "POST", body: JSON.stringify({ id: c.id }) }); }
    catch (e) { r = { error: (e && e.message) || "请求失败" }; }
    const closed = tab.sshCancelled || (typeof tabs !== "undefined" && tabs.indexOf(tab) < 0);
    if (r && !r.error && closed) {                 // 等待期间标签被关掉：释放刚建立的后端会话
      api("/api/ssh/close", { method: "POST", body: JSON.stringify({ id: r.id }) });
      tab.sshConnecting = false;
      return;
    }
    if (closed) { tab.sshConnecting = false; return; }
    tab.sshConnecting = false;
    if (!r || r.error) {                           // 失败：在标签内给出原因与重试入口
      buildSshConnError(tab, c, (r && r.error) || "连接失败");
      renderSshList();
      toast("连接失败：" + ((r && r.error) || "连接失败"), "err");
      return;
    }
    sshHistStart(c.id, r.id);                      // 记录一次连接开始，断开时写入时长
    tab.host.innerHTML = "";                       // 清掉进度页，换成真正的终端
    buildSshTerm(tab, c, r.id, r.home, r.cwd, r.sysinfo);
    sshSessionSave();
  }

  /* 建连前的并发闸门：超出浏览器连接上限就友好拒绝，避免占满连接池把整个页面拖死。
     正在建连中的请求也计入，防止用户连点瞬间并发建多个 SSH + SSE。 */
  function sshCanConnect(mode) {
    const alive = sshAliveCount(), busy = sshConnectingCount();
    if (busy >= SSH_MAX_CONNECTING) {
      toast("正在建立 SSH 连接，请稍等片刻再开", "warn");
      return false;
    }
    if (alive + busy >= SSH_MAX_SESSIONS) {
      toast("浏览器同域并发连接有限，最多同时打开 " + SSH_MAX_SESSIONS +
        " 个 SSH 会话；请先关闭一个再" + (mode === "new" ? "新开" : "连接"), "warn");
      return false;
    }
    return true;
  }

  /* 点连接项 / 整行：已有会话就聚焦，否则复用占位或失败标签、或新建第一个会话 */
  function connectSsh(c) {
    const list = sshTabsOf(c);
    const live = list.find(t => t.sshSid && SESS[t.sshSid] && SESS[t.sshSid].alive);
    if (live) { activate(live); return; }          // 已连接：聚焦
    const busy = list.find(t => t.sshConnecting);
    if (busy) { activate(busy); return; }          // 正在连接：聚焦进度页
    const idle = list.find(t => !t.sshSid || !SESS[t.sshSid] || !SESS[t.sshSid].alive);
    if (!idle && !sshCanConnect("open")) return;   // 要新建会话：先过并发闸门
    const tab = idle || sshEnsureTab(c, sshNextSlot(c));
    return sshConnectTab(tab, c);
  }

  /* 新开一个独立会话：同一台服务器可同时开多个终端，各自独立 shell */
  function sshNewSession(c) {
    if (!sshCanConnect("new")) return;
    const tab = sshEnsureTab(c, sshNextSlot(c));
    return sshConnectTab(tab, c);
  }

  function openSshTermTab(c, sid, home, cwd, sysinfo, slot) {
    const tab = sshEnsureTab(c, slot || 1);
    renderSshList();    // 侧栏该项立即转为「已打开」（绿色停止按钮 + 高亮）
    buildSshTerm(tab, c, sid, home, cwd, sysinfo);
    activate(tab);
    sshSessionSave();
  }

  /* ---------- 刷新后恢复的占位标签：只显示连接信息，点击才建连 ---------- */
  function openSshPlaceholderTab(c, slot) {
    slot = slot || 1;
    const path = sshTabPath(c, slot);
    const exist = findTab(path);
    if (exist) return exist;                        // 已存在（真实终端或占位）不重复建
    const host = document.createElement("div");
    host.className = "cm-host ssh-host";
    const tab = {
      path: path, name: sshTabName(c, slot), host: host,
      // 图标颜色与左侧「终端连接」活动栏图标同源（--ide-c-ssh）
      iconHtml: '<i class="bi bi-hdd-network" style="color:var(--ide-c-ssh)"></i>',
      isSshTerm: true, connId: c.id, sshSlot: slot, sshPlaceholder: true,
      // 与真实终端一致：mountHost 按 group 找容器
      group: (typeof curGroup === "number" && curGroup >= 0) ? curGroup : 0,
    };
    tab.onBeforeClose = () => { setTimeout(sshSessionSave, 0); };   // 关闭后同步持久化记录
    tabs.push(tab);
    renderTabsAll();
    buildSshPlaceholder(tab, c);
    renderSshList();                                // 侧栏显示为「已打开（未连接）」
    return tab;                                     // 调用方（会话恢复）可拿到它做兜底激活
  }

  function buildSshPlaceholder(tab, c) {
    const wrap = document.createElement("div");
    wrap.className = "ssh-term-wrap";
    const bar = document.createElement("div");
    bar.className = "ssh-term-bar";
    bar.innerHTML = '<span class="ssh-term-t"><i class="bi bi-hdd-network"></i> ' +
      esc(tab.name) + ' · ' + esc(c.user || "root") + '@' + esc(c.host) + ':' + esc(String(c.port || 22)) + '</span>';
    const st = document.createElement("span");
    st.className = "ssh-term-st";
    st.textContent = "未连接";
    bar.appendChild(st);
    const closeBtn = document.createElement("button");
    closeBtn.className = "ssh-term-x";
    closeBtn.innerHTML = '<i class="bi bi-x-lg"></i>';
    closeBtn.title = "关闭标签";
    closeBtn.onclick = () => { if (typeof closeTab === "function") closeTab(tab); };
    bar.appendChild(closeBtn);

    const body = document.createElement("div");
    body.className = "ssh-offline";
    body.innerHTML = '<i class="bi bi-plug"></i>' +
      '<div class="ssh-offline-t">上次打开的 SSH 标签已保留</div>' +
      '<div class="ssh-offline-s">刷新后不会自动连接；点击下方按钮或本标签即可连接</div>';
    const btn = document.createElement("button");
    btn.className = "g-btn";
    btn.innerHTML = '<i class="bi bi-play-fill"></i> 连接 ' + esc((c.user || "root") + "@" + c.host);
    body.appendChild(btn);

    wrap.appendChild(bar);
    wrap.appendChild(body);
    tab.host.appendChild(wrap);

    const go = () => {
      if (tab.sshBusy) return;
      tab.sshBusy = true;
      Promise.resolve(sshConnectTab(tab, c)).finally(() => { tab.sshBusy = false; });
    };
    btn.onclick = go;
    // 只有「用户点标签」才建连：不能挂到 onActivate 上，因为会话恢复、
    // 关闭其它标签时的兜底激活都会触发 onActivate —— 那不就成了刷新即自动连接。
    tab.onUserClick = go;
  }

  // 终端配色跟随界面主题（白天 / 黑夜），<html>.theme-light 由设置页切换
  function sshIsLight() { return document.documentElement.classList.contains("theme-light"); }
  function sshTermTheme() {
    return sshIsLight()
      ? { background: "#ffffff", foreground: "#333333", cursor: "#333333", cursorAccent: "#ffffff",
          selectionBackground: "#add6ff",
          black: "#000000", red: "#cd3131", green: "#00bc00", yellow: "#949800",
          blue: "#0451a5", magenta: "#bc05bc", cyan: "#0598bc", white: "#555555",
          brightBlack: "#666666", brightRed: "#cd3131", brightGreen: "#14ce14", brightYellow: "#b5ba00",
          brightBlue: "#0451a5", brightMagenta: "#bc05bc", brightCyan: "#0598bc", brightWhite: "#a5a5a5" }
      : { background: "#1e1e1e", foreground: "#d4d4d4", cursor: "#d4d4d4",
          selectionBackground: "#264f78", black: "#1e1e1e", brightBlack: "#666" };
  }

  // xterm 体积 ~284KB 且仅在真正打开 SSH 终端时才需要：按需加载，避免拖慢 IDE 首屏
  let _xtermReady = null;
  function ensureXterm() {
    if (window.Terminal && window.FitAddon && window.FitAddon.FitAddon) return Promise.resolve();
    if (!_xtermReady) {
      _xtermReady = new Promise((resolve, reject) => {
        const s1 = document.createElement("script");
        s1.src = "/static/vendor/xterm/lib/xterm.js";
        s1.onload = () => {
          const s2 = document.createElement("script");
          s2.src = "/static/vendor/xterm/lib/addon-fit.js";
          s2.onload = resolve;
          s2.onerror = reject;
          document.head.appendChild(s2);
        };
        s1.onerror = reject;
        document.head.appendChild(s1);
      });
    }
    return _xtermReady;
  }

  async function buildSshTerm(tab, c, sid, home, cwd, sysinfo) {
    try { await ensureXterm(); }
    catch (e) { toast("终端组件加载失败，请刷新重试", "err"); return; }
    const wrap = document.createElement("div");
    wrap.className = "ssh-term-wrap";
    const bar = document.createElement("div");
    bar.className = "ssh-term-bar";
    bar.innerHTML = '<span class="ssh-term-t"><i class="bi bi-hdd-network"></i> ' +
      esc(tab.name) + ' · ' + esc(c.user || "root") + '@' + esc(c.host) + ':' + esc(String(c.port || 22)) + '</span>';
    const aiBtn = document.createElement("button");
    aiBtn.className = "ssh-term-ai";
    aiBtn.innerHTML = (window.TermAI && window.TermAI.icon)
      ? window.TermAI.icon("bi-stars") + '<span>AI</span>'
      : '<i class="bi bi-stars"></i> AI';
    aiBtn.title = "AI 助手：用中文描述要执行的命令，判断风险并解读输出（Ctrl+Shift+I）";
    bar.appendChild(aiBtn);

    // 本地翻译按钮：一键翻译当前终端屏幕英文（离线词库，不联网；若已有选中则优先翻译选中部分）
    const trBtn = document.createElement("button");
    trBtn.className = "ssh-term-tr";
    trBtn.innerHTML = '<i class="bi bi-translate"></i> 翻译';
    trBtn.title = "本地翻译当前屏幕英文（离线词库，不联网；先选中则只翻译选中部分）";
    bar.appendChild(trBtn);

    const st = document.createElement("span");        // 连接状态徽标：连接中… / 已连接 / 已断开
    st.className = "ssh-term-st";
    st.textContent = "连接中…";
    bar.appendChild(st);

    const closeBtn = document.createElement("button");
    closeBtn.className = "ssh-term-x";
    closeBtn.innerHTML = '<i class="bi bi-x-lg"></i>';
    closeBtn.title = "断开并关闭";
    bar.appendChild(closeBtn);

    const termBox = document.createElement("div");
    termBox.className = "ssh-term-box";
    // fit 插件按 parent 的 height 算行数，且不扣除 parent 自身的 padding；
    // 这里再套一层无内边距的容器，让 fit 拿到真实可用高度，避免最后一行被裁掉
    const termInner = document.createElement("div");
    termInner.className = "ssh-term-inner";
    termBox.appendChild(termInner);
    wrap.appendChild(bar);
    wrap.appendChild(termBox);
    tab.host.appendChild(wrap);

    const term = new Terminal({
      fontSize: 13, fontFamily: 'Menlo, Consolas, "DejaVu Sans Mono", monospace',
      cursorBlink: true, scrollback: 5000,
      theme: sshTermTheme(),
    });
    const fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(termInner);
    try { fit.fit(); } catch (e) { /* 容器未布局时忽略 */ }

    const sess = SESS[sid] = { term, fit, es: null, cols: term.cols, rows: term.rows, tab: tab, alive: true,
      home: home || "", cwd: cwd || home || "", cwdBuf: "",
      sysinfo: sysinfo || null };                    // 远端 home / 当前目录 / 系统信息（状态栏、说明卡用）
    // 输出里的文件路径可点击：用自带的远程文件查看器 / 文件夹管理器打开（见 66_）
    if (typeof tpRegisterXtermLinks === "function") tpRegisterXtermLinks(term, c, sess);

    /* 实时延迟徽标：插在标题「… · root@host:port」右侧、AI 按钮左侧（终端标题栏空白区）。
       每 2.5s 通过 /api/ssh/ping 走现有 SSH 会话做一次空命令往返，测得端到端 RTT。
       颜色分级：<80ms 绿 / <200ms 黄 / ≥200ms 红；断开或探测失败显示 --。 */
    const pingEl = document.createElement("span");
    pingEl.className = "ssh-term-ping";
    pingEl.innerHTML = '<i class="bi bi-activity"></i> --';
    pingEl.title = "SSH 实时往返延迟";
    bar.insertBefore(pingEl, aiBtn);
    let pingBusy = false, pingPath = "/api/ssh/ping";
    async function sshPingTick() {
      if (!sess.alive || !document.body.contains(bar)) {
        clearInterval(sess.pingTimer);             // 会话关闭 / 标签移除：停掉定时器
        return;
      }
      // 只探测当前激活的会话：后台标签不产生延迟请求，避免多会话时请求叠加占满连接池；
      // 切回标签后最多 2.5 秒就会自动刷新徽标。
      if (pingBusy || document.hidden || active !== tab) return;
      pingBusy = true;
      try {
        let d = null, ms = 0;
        for (let attempt = 0; attempt < 2; attempt++) {
          const useStat = pingPath === "/api/ssh/fs/stat";
          const payload = useStat
            ? { id: c.id, path: sess.home || "." }  // 复用已有 SFTP 连接做一次 stat 往返
            : { id: sid };
          const t0 = performance.now();
          const r = await fetch(pingPath, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
          });
          if (r.status === 404 && !useStat) {       // 后端未重启、新路由未加载：降级到现有 stat 接口
            pingPath = "/api/ssh/fs/stat";
            continue;
          }
          d = await r.json();
          ms = Math.max(0, Math.round(performance.now() - t0));
          break;
        }
        if (!sess.alive) return;
        if (!d || d.error) {
          pingEl.className = "ssh-term-ping off";
          pingEl.innerHTML = '<i class="bi bi-activity"></i> --';
          pingEl.title = d && d.error ? "延迟探测失败：" + d.error : "延迟探测失败";
        } else {
          const lv = ms < 80 ? "good" : (ms < 200 ? "mid" : "bad");
          pingEl.className = "ssh-term-ping " + lv;
          pingEl.innerHTML = '<i class="bi bi-activity"></i> ' + ms + " ms";
          pingEl.title = "SSH 实时往返延迟：" + ms + " ms" +
            (d.ms != null ? "（远端 " + d.ms + " ms）" : "") + " · 每 2.5 秒刷新";
        }
      } catch (e) {
        if (sess.alive) {
          pingEl.className = "ssh-term-ping off";
          pingEl.innerHTML = '<i class="bi bi-activity"></i> --';
        }
      } finally {
        pingBusy = false;
      }
    }
    sess.pingTimer = setInterval(sshPingTick, 2500);
    sshPingTick();

    tab.sshSid = sid;                              // 侧栏「常用命令」通过 tab 找到当前会话
    tab.sshCwd = sess.cwd;
    // 侧栏按钮跟着会话状态走：openSshTermTab 里的 renderSshList 早于本函数执行，
    // 那时 tab.sshSid 还没赋值，会一直停在「播放」；这里补一次渲染，切成「停止」。
    renderSshList();
    if (active === tab) renderStatusRoot(tab);
    // 用真实尺寸纠正后端 PTY 大小
    api("/api/ssh/resize", { method: "POST", body: JSON.stringify({ id: sid, cols: term.cols, rows: term.rows }) });

    /* ---------- 断线重连：点击「已断开」状态徽标 ----------
       远端 exit / 网络掉线 / 后端重启都会把会话置为断开；此时徽标可点击，
       点一下就在同一标签内销毁旧会话并重新建连（标签位置、侧栏状态都不变）。 */
    let reconnecting = false;
    function setDead() {
      st.className = "ssh-term-st bad";
      st.innerHTML = '<i class="bi bi-arrow-clockwise"></i> 已断开';
      st.title = "点击重新连接";
      clearInterval(sess.pingTimer);                   // 断开：停止延迟探测并置灰
      pingEl.className = "ssh-term-ping off";
      pingEl.innerHTML = '<i class="bi bi-activity"></i> --';
      pingEl.title = "SSH 已断开";
      sshBadgeSync();                                  // 远端断开 / 网络掉线：活动栏已连接数减一
    }
    st.onclick = () => { if (!reconnecting && !sess.alive) doReconnect(); };
    async function doReconnect() {
      if (reconnecting || sess.alive) return;
      reconnecting = true;
      st.className = "ssh-term-st";
      st.textContent = "连接中…";
      st.title = "";
      const r = await api("/api/ssh/open", { method: "POST", body: JSON.stringify({ id: c.id }) });
      if (r.error) {                                  // 失败：保留旧画面，徽标仍可再次点击重试
        setDead();
        toast("重新连接失败：" + r.error, "err");
        reconnecting = false;
        return;
      }
      // 等待期间标签可能已被关闭：丢弃刚建立的新会话，避免留下后台 PTY 和野会话
      if (typeof tabs !== "undefined" && tabs.indexOf(tab) < 0) {
        api("/api/ssh/close", { method: "POST", body: JSON.stringify({ id: r.id }) });
        reconnecting = false;
        return;
      }
      // 新会话已就绪，释放旧会话的全部资源（输出收集 / 尺寸监听 / SSE / 后端 PTY / 终端实例）
      try { if (sess.capture && !sess.capture.done) sess.capture.finish(); } catch (e) { /* 忽略 */ }
      try { ro.disconnect(); } catch (e) { /* 忽略 */ }
      try { es.close(); } catch (e) { /* 忽略 */ }
      try { term.dispose(); } catch (e) { /* 忽略 */ }
      sshHistFinish(sid, "reconnect");
      api("/api/ssh/close", { method: "POST", body: JSON.stringify({ id: sid }) });
      delete SESS[sid];
      reconnecting = false;
      tab.host.innerHTML = "";                        // 清掉旧终端与 MOTD 卡片，随后在同一标签内重建
      buildSshTerm(tab, c, r.id, r.home, r.cwd, r.sysinfo);
      toast("已重新连接 " + (c.user || "root") + "@" + c.host, "ok");
    }

    /* ---------- AI 助手支撑：输出回读 + 人话拦截 ---------- */
    sess.dec = new TextDecoder();
    // 执行 AI 给出的命令后，把远端输出收集起来交给模型解读：
    // 首包到达后按「1.8s 无新输出」判定命令结束；一直没输出则 8s 结束；最长 20s 兜底。
    function sshRun(cmd) {
      return new Promise((resolve) => {
        const cap = { text: "", done: false, idle: null, max: null, tok: "" };
        const finish = () => {
          if (cap.done) return;
          cap.done = true;
          clearTimeout(cap.idle);
          clearTimeout(cap.max);
          if (sess.capture === cap) sess.capture = null;
          const raw = cap.text;
          const clean = (window.TermAI && window.TermAI.stripAnsi)
            ? window.TermAI.stripAnsi(raw) : raw;
          resolve({ stdout: clean, stderr: "", exit_code: null });
        };
        cap.finish = finish;
        // 哨兵：命令真正执行完（无论成败）shell 才打印它，收到后才把完整输出交给 AI 解读。
        // 字面量拆成两段 '__TP''DONE_xx__'，避免「回显已输入命令」里含完整哨兵被当成结束标记
        const rand = Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
        cap.tok = "__TPDONE_" + rand + "__";
        sess.capture = cap;
        cap.idle = setTimeout(finish, 20000);                 // 迟迟没有任何输出（如等待交互输入）
        cap.max = setTimeout(finish, 300000);                 // 兜底：tail -f / top 这类永不结束的命令
        // (cmd) 子 shell 包一层：命令结束（无论成败）后接着打印哨兵；cd 等副作用也不影响本次判定
        const wrapped = "(" + cmd + "); printf '%s\\n' '__TP''DONE_" + rand + "__'";
        api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: wrapped + "\r" }) })
          .catch(() => finish());
      });
    }

    /* ---------- 会话正文起点：跳过登录欢迎信息 ----------
       连上 SSH 后服务器会自动喷一段 MOTD（系统信息 / 可升级包 / 安全公告 / Last login），
       这不是用户的操作，不该出现在「分析本次会话」里。MOTD 结束时用 xterm 的 marker
       锚住当前提示符行，回读从该行开始；marker 会随 buffer 滚动自动跟随，若已被
       scrollback 挤出（isDisposed）说明欢迎信息早已滚掉，直接从 0 读即可。 */
    let bodyMark = null;
    function markSessionBody() {
      if (bodyMark && !bodyMark.isDisposed) return;
      try { bodyMark = term.registerMarker(0); } catch (e) { bodyMark = null; }
    }

    /* ---------- 整场会话回读（供「分析本次会话」） ----------
       xterm 的 buffer = scrollback（5000 行）+ 当前屏幕，正好是本场会话的全部内容；
       translateToString(true) 去掉行尾补白。从 bodyMark（欢迎信息结束处）之后开始读，
       登录欢迎信息不参与分析。极长会话只保留尾部（最新的状态最有价值），总长限制 400k 字符，
       服务端还会按「命令 + 报错」再做一次压缩。 */
    function sshTranscript() {
      try {
        const buf = term.buffer.active;
        const total = buf.length;
        if (!total) return "";
        let start = 0;
        if (bodyMark && !bodyMark.isDisposed) {
          start = Math.max(0, Math.min(bodyMark.line, total - 1));
        }
        const rows = [];
        for (let i = start; i < total; i++) {
          const line = buf.getLine(i);
          rows.push(line ? line.translateToString(true) : "");
        }
        while (rows.length && !rows[rows.length - 1].trim()) rows.pop();   // 光标下方是空行
        let text = rows.join("\n");
        if (text.length > 400000) text = text.slice(text.length - 400000);
        return text;
      } catch (e) { return ""; }
    }
    tab.sshTranscript = sshTranscript;          // 其它模块（如 AI 面板 / 内置终端）也能复用

    function aiOpts(prefill) {
      return {
        label: (c.user || "root") + "@" + c.host,
        env: "远程主机 " + (c.user || "root") + "@" + c.host + ":" + (c.port || 22) + "（SSH 连接的远程 Linux 服务器）",
        prefill: prefill || "",
        run: sshRun,
        transcript: sshTranscript,
        paste: (cmd) => {
          api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: cmd }) });
          try { term.focus(); } catch (e) { /* 忽略 */ }
        },
      };
    }
    /* ---------- AI 助手：右上角「AI」按钮打开可拖动的浮动面板 ---------- */
    function openAi(prefill) {
      if (!window.TermAI || typeof window.TermAI.openSsh !== "function") {
        toast("AI 模块未加载，请刷新页面后重试", "err");
        return;
      }
      const cur = $("taiPop");
      if (cur) {                                    // 已打开：带上这句话并聚焦
        const ta = cur.querySelector(".tai-pop-in");
        if (ta) {
          if (prefill) { ta.value = prefill; try { ta.setSelectionRange(prefill.length, prefill.length); } catch (e) {} }
          ta.focus();
        }
        return;
      }
      window.TermAI.openSsh(aiOpts(prefill || ""));
    }
    aiBtn.onclick = () => openAi("");
    // Ctrl+Shift+I：有面板就关，没有就打开（44_ 里的全局快捷键调用这里）
    tab.aiToggleMode = () => { if ($("taiPop")) window.TermAI.close(); else openAi(""); };

    // 本地跟踪当前输入行：中文需求回车不再丢给远端（远端会报 command not found），
    // 而是用 Ctrl+U 撤掉这一行并唤起 AI 面板。
    let lineBuf = "";
    function sendInput(d) {
      if (d && motdDone) markSessionBody();            // 兜底：用户已开始输入，正文起点就在眼前
      if (d.indexOf("\r") >= 0) {
        const text = (lineBuf + d.split("\r")[0]).replace(/\u007f/g, "");
        lineBuf = "";
        if (text.trim() && window.TermAI && window.TermAI.sshNatural(text)) {
          api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: "\u0015" }) });
          setTimeout(() => openAi(text.trim()), 80);
          return;                                        // 不把回车发给远端
        }
      } else if (d === "\u007f" || d === "\b") {
        lineBuf = lineBuf.slice(0, -1);
      } else if (d.charAt(0) === "\u001b") {
        lineBuf = "";                                    // 方向键 / 历史命令：跟踪失效，放弃这一行
      } else if (d >= " ") {
        lineBuf = (lineBuf + d).slice(-300);
      }
      api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: d }) });
    }
    term.onData(sendInput);

    /* ---------- 复制 / 粘贴支持 ----------
       xterm 默认把 Ctrl+V / Ctrl+C 当普通按键发给远端（出现 ^V / ^C）。
       本页多为 HTTP（navigator.clipboard 不可用），所以：
       · Ctrl+V 只拦下不让 ^V 发出去，粘贴交给浏览器原生 paste 事件 → xterm onData → 远端；
       · Ctrl+C 只复制（有选中时），不再发 ^C；中断改由 Ctrl+Z 发送（发 \x03 给远端）。 */
    function sshCopySel() {
      const sel = term.getSelection();
      if (!sel) return false;
      if (typeof copyText === "function") copyText(sel);   // 项目统一的复制（HTTP 下有 execCommand 兜底）
      else if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(sel).catch(() => {});
      try { term.clearSelection(); } catch (e) { /* 忽略 */ }
      return true;
    }
    function sshPaste(text) {
      if (!text) return;
      sendInput(text.replace(/\r\n/g, "\r").replace(/\n/g, "\r"));
      try { term.focus(); } catch (e) { /* 忽略 */ }
    }
    // 右键菜单「粘贴」用：HTTPS 下读系统剪贴板；HTTP 下读不到，提示直接按 Ctrl+V
    function sshReadClipboard() {
      if (navigator.clipboard && navigator.clipboard.readText) {
        navigator.clipboard.readText().then(sshPaste).catch(() => toast("浏览器拒绝了剪贴板读取，请直接按 Ctrl+V 粘贴", "warn"));
      } else {
        toast("HTTP 页面无法读取系统剪贴板，请直接按 Ctrl+V 粘贴", "info");
      }
    }
    term.attachCustomKeyEventHandler(ev => {
      if (ev.type !== "keydown") return true;
      const ctrl = ev.ctrlKey || ev.metaKey;
      if (ctrl && !ev.altKey && (ev.key === "c" || ev.key === "C")) {
        sshCopySel();                                      // Ctrl+C / Ctrl+Shift+C：有选中就复制，无选中不做任何事
        return false;                                      // 不再把 ^C 发给远端
      }
      if (ctrl && !ev.altKey && !ev.shiftKey && (ev.key === "z" || ev.key === "Z")) {
        api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: "\u0003" }) });
        lineBuf = "";                                      // Ctrl+Z：中断远端当前命令（原 Ctrl+C 的行为）
        return false;
      }
      if (ctrl && !ev.altKey && (ev.key === "v" || ev.key === "V")) {
        return false;                                      // Ctrl+V：拦下 ^V，粘贴由浏览器原生 paste 事件完成
      }
      return true;
    });
    // 挂到 tab 上：编辑器右键菜单（02_ 的 openEditorCtxMenu）识别 SSH 终端标签后，
    // 「复制 / 粘贴」直接走终端的选区和系统剪贴板，不再需要单独的右键菜单
    tab.sshHasSel = () => !!term.getSelection();
    tab.sshGetSel = () => term.getSelection() || "";
    tab.sshCopy = () => sshCopySel();
    tab.sshPasteFromClipboard = sshReadClipboard;

    // 抓取当前终端可见屏幕文本（xterm buffer 的 viewport 起始行开始 term.rows 行）
    function sshScreenText() {
      try {
        const buf = term.buffer.active;
        const start = Math.max(0, buf.viewportY || 0);
        const end = Math.min(buf.length, start + term.rows);
        const lines = [];
        for (let i = start; i < end; i++) {
          const ln = buf.getLine(i);
          if (!ln) continue;
          const s = String(ln.translateToString(true) || "").replace(/\s+$/, "");
          if (s.trim()) lines.push(s);
        }
        return lines.join("\n");
      } catch (e) { return ""; }
    }
    // 标题栏「翻译」按钮：一键翻译当前屏幕（或选中部分），零网络请求
    trBtn.onclick = () => {
      if (typeof ltPopShow !== "function") { toast("本地翻译模块未加载，请 Ctrl+F5 刷新页面", "err"); return; }
      let text = "";
      try { text = (term.getSelection() || "").trim(); } catch (e) { /* 忽略 */ }
      if (!text) text = sshScreenText().trim();
      if (!text) { toast("当前终端没有可翻译的内容", "warn"); return; }
      const r = trBtn.getBoundingClientRect();
      ltPopShow(text, r.right, r.bottom);
    };

    // 选中英文后浮出「译」小按钮：离线词库翻译，不联网不调 AI
    // 加定时器合并与长度上限，避免整页拖选时反复建按钮 / 大段翻译卡住网页
    let ltSelBtn = null, ltSelTimer = null;
    function ltSelBtnHide() { if (ltSelBtn) { ltSelBtn.remove(); ltSelBtn = null; } }
    term.element.addEventListener("mouseup", ev => {
      clearTimeout(ltSelTimer);
      ltSelBtnHide();
      if (ev.button !== 0 || typeof ltHasEnglish !== "function" || typeof ltPopShow !== "function") return;
      ltSelTimer = setTimeout(() => {
        ltSelTimer = null;
        const sel = term.getSelection() || "";
        if (!sel || sel.length > 12000 || !ltHasEnglish(sel.slice(0, 4000))) return;
        const b = document.createElement("button");
        b.className = "lt-sel-btn";
        b.innerHTML = '<i class="bi bi-translate"></i> 译';
        b.style.left = Math.max(6, Math.min(ev.clientX + 10, window.innerWidth - 56)) + "px";
        b.style.top = Math.max(6, ev.clientY - 34) + "px";
        b.onmousedown = e => { e.preventDefault(); e.stopPropagation(); };
        b.onclick = e => { e.stopPropagation(); const t = term.getSelection() || sel; ltSelBtnHide(); ltPopShow(t, ev.clientX, ev.clientY); };
        document.body.appendChild(b);
        ltSelBtn = b;
      }, 10);
    });
    term.element.addEventListener("contextmenu", () => { clearTimeout(ltSelTimer); ltSelBtnHide(); });
    tab.sshTranslate = () => trBtn.click();

    // 终端容器尺寸变化 → 重新适配并告知远端
    function syncFit() {
      try { fit.fit(); } catch (e) { return; }
      const nc = term.cols, nr = term.rows;
      if (nc !== sess.cols || nr !== sess.rows) {
        sess.cols = nc; sess.rows = nr;
        api("/api/ssh/resize", { method: "POST", body: JSON.stringify({ id: sid, cols: nc, rows: nr }) });
      }
    }
    const ro = new ResizeObserver(() => {
      if (!termInner.clientHeight) return;               // 标签未激活 / Agent 模式隐藏时尺寸为 0，不要按 0 去 fit
      syncFit();
      // 浏览器缩放（非整数像素比）下字模测量有半行偏差，布局稳定后再校正一次
      clearTimeout(sess._fitT);
      sess._fitT = setTimeout(syncFit, 250);
    });
    ro.observe(termBox);

    const es = new EventSource("/api/ssh/stream/" + sid);
    sess.es = es;

    /* ---------- 首次连接：首屏欢迎信息（MOTD）→ 中文说明卡片 ----------
       收集登录后的第一段输出，出现 shell 提示符（行尾 $ / #）或停顿 5 秒后，
       用本地规则解析 MOTD 生成中文说明（不走 AI，秒出）。 */
    let motdRaw = "", motdDone = false, motdTimer = null;
    function motdStrip(s) {
      if (window.TermAI && window.TermAI.stripAnsi) return window.TermAI.stripAnsi(s);
      return String(s).replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, "").replace(/\x1b\][^\x07]*(\x07|\x1b\\)/g, "");
    }
    function motdShowCard() {
      let card = wrap.querySelector(".ssh-motd");
      if (card) return card;
      card = document.createElement("div");
      card.className = "ssh-motd";
      card.innerHTML =
        '<div class="ssh-motd-head"><i class="bi bi-translate"></i><span>连接信息 · 中文说明</span>' +
          '<span class="ssh-motd-host">' + esc((c.user || "root") + "@" + c.host) + '</span>' +
          '<span class="ssh-motd-acts">' +
            '<button data-m="tgl" title="收起 / 展开"><i class="bi bi-chevron-up"></i></button>' +
            '<button data-m="x" title="关闭"><i class="bi bi-x-lg"></i></button>' +
          '</span></div>' +
        '<div class="ssh-motd-body"><span class="ssh-motd-txt"></span></div>';
      wrap.insertBefore(card, termBox);
      const body = card.querySelector(".ssh-motd-body");
      const toggleFold = () => {
        const hid = body.style.display === "none";
        body.style.display = hid ? "" : "none";
        card.classList.toggle("folded", !hid);
      };
      card.querySelector('[data-m="tgl"]').onclick = toggleFold;
      // 点标题栏任意位置（按钮除外）也能展开 / 收起
      card.querySelector(".ssh-motd-head").onclick = (e) => {
        if (e.target.closest("button")) return;
        toggleFold();
      };
      card.querySelector('[data-m="x"]').onclick = () => card.remove();
      return card;
    }
    /* 本地规则解析 MOTD（Ubuntu / Debian 风格欢迎信息），返回中文说明行数组 */
    function motdParse(s) {
      const lines = [];
      const g1 = re => { const m = s.match(re); return m ? m[1].trim() : ""; };
      // 系统版本（Welcome to Ubuntu 24.04.4 LTS (GNU/Linux ...) / Debian GNU/Linux ...）
      const sys = g1(/Welcome to ((?:Ubuntu|Debian|CentOS|AlmaLinux|Rocky|Fedora)[^\r\n]*)/i);
      if (sys) lines.push("**系统版本**：" + sys + "。");
      // 资源概览：直接从 System load: 字段行开始截取（标题与字段之间可能有空行，不能锚定标题）
      const si = s.match(/System\s+load\s*:[\s\S]*?(?=\n\s*\n|$)/);
      if (si) {
        const gb = re => { const m = si[0].match(re); return m ? m[1].trim() : ""; };
        const bits = [];
        const load = gb(/System load:\s*([0-9.]+)/);
        const procs = gb(/Processes:\s*(\d+)/);
        const disk = gb(/Usage of \/\s*:\s*([^\n]+)/);
        const mem = gb(/Memory usage:\s*([^\n]+)/);
        const swap = gb(/Swap usage:\s*([^\n]+)/);
        const users = gb(/Users logged in:\s*([^\n]+)/);
        const ip = gb(/IPv4 address for [^\s:]+:\s*([^\n]+)/);
        if (load) bits.push("负载 " + load);
        if (procs) bits.push("进程 " + procs + " 个");
        if (disk) {
          const dm = disk.match(/([0-9.]+%)\s*of\s*([0-9.]+\s*\S+)/);
          bits.push(dm ? "根分区已用 " + dm[1] + "（共 " + dm[2].trim() + "）" : "根分区 " + disk);
        }
        if (mem) bits.push("内存占用 " + mem);
        if (swap && !/^0%/.test(swap)) bits.push("Swap 已用 " + swap);
        if (users) bits.push(users + " 个用户在线");
        if (ip) bits.push("内网地址 " + ip);
        const zmb = s.match(/There\s+(?:is|are)\s+(\d+)\s+zombie\s+process/i);
        if (zmb && zmb[1] !== "0") bits.push("⚠️ 有 " + zmb[1] + " 个僵尸进程");
        if (bits.length) lines.push("**资源概览**：" + bits.join("，") + "。");
      }
      // 可更新软件包
      const upd = s.match(/(\d+)\s+updates?\s+can\s+be\s+applied\s+immediately/i);
      if (upd) {
        const sec = s.match(/(\d+)\s+of\s+these\s+updates\s+are\s+(?:standard\s+)?security\s+updates/i);
        lines.push("**可更新软件包**：⚠️ 共 **" + upd[1] + "** 个待安装更新" +
          (sec ? "，其中 **" + sec[1] + "** 个为安全更新" : "") +
          "，可运行 `apt list --upgradable` 查看，`apt upgrade` 安装。");
      }
      // ESM 扩展安全维护
      if (/Expanded\s+Security\s+Maintenance[\s\S]{0,160}?is\s+not\s+enabled/i.test(s)) {
        lines.push("**安全维护（ESM）**：⚠️ 扩展安全维护未启用，无法获取额外安全更新，可运行 `sudo pro status` 或访问 ubuntu.com/esm 了解开通方式。");
      }
      // 新版本可用
      const rel = s.match(/New\s+release:\s*([^\s]+)\s+available/i);
      if (rel) lines.push("**版本升级**：⚠️ 检测到新版本 **" + rel[1] + "** 可用，如需升级请运行 `do-release-upgrade`。");
      // 上次登录（服务器时间是英文格式，这里解析后按北京时间显示）
      const ll = s.match(/Last\s+login:\s*([^\r\n]+)/i);
      if (ll) {
        const lm = ll[1].match(/^(.*?\d{4})\s+from\s+(\S+)/);
        const from = lm ? lm[2] : "";
        const raw = (lm ? lm[1] : ll[1]).trim();
        // "Mon Oct 19 00:03:40 2026" → 手工解析，避免 Date 直接 parse 把 CST 当美国时区
        const MM = { Jan: "01", Feb: "02", Mar: "03", Apr: "04", May: "05", Jun: "06",
                     Jul: "07", Aug: "08", Sep: "09", Oct: "10", Nov: "11", Dec: "12" };
        let when = raw;
        const dm = raw.match(/^(\w{3})\s+(\w{3})\s+(\d{1,2})\s+(\d{2}):(\d{2})(?::(\d{2}))?\s+(\d{4})/);
        if (dm && MM[dm[2]]) {
          let h = +dm[4], min = +dm[5], sec = dm[6] ? +dm[6] : 0;
          const tz = (ll[1].match(/\b(UTC|GMT)\b/) || [])[1];      // 标注为 UTC/GMT 的换算到东八区
          if (tz) { h = (h + 8) % 24; }
          const pad = n => String(n).padStart(2, "0");
          when = dm[7] + "-" + MM[dm[2]] + "-" + pad(+dm[3]) + " " +
                 pad(h) + ":" + pad(min) + ":" + pad(sec) + "（北京时间）";
        }
        lines.push("**上次登录**：" + when + (from ? "，来自 " + from : "") + "。");
      }
      return lines;
    }
    function motdFinish() {
      if (motdDone) return;
      motdDone = true;
      clearTimeout(motdTimer);
      // 欢迎信息到此结束，之后才是会话正文。xterm 的 write 是异步解析的，这里给一点
      // 时间让最后一批数据落进 buffer，再锚定提示符行（write 回调里也会再兜一次）。
      setTimeout(markSessionBody, 120);
      const clean = motdStrip(motdRaw).replace(/\u0000/g, "").trim();
      let rows = clean.length >= 60 ? motdParse(clean) : [];
      // 服务器没输出 MOTD（只打印 Last login 或完全静默）时，用连接时探测到的
      // 系统信息补齐，保证「连接信息 · 中文说明」卡片始终有内容
      if (rows.length < 2 && sess.sysinfo) {
        const extra = sysInfoRows(sess.sysinfo);
        if (extra.length) rows = extra.concat(rows);
      }
      if (!rows.length) return;                        // 什么信息都没拿到就不弹卡片
      const txt = motdShowCard().querySelector(".ssh-motd-txt");
      // 最小渲染：**粗体**、`代码`、⚠️ 原样
      txt.innerHTML = esc(rows.join("\n"))
        .replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>")
        .replace(/`([^`\n]+)`/g, "<code>$1</code>");
    }
    function motdFeed(text) {
      if (motdDone || !text) return;
      motdRaw += text;
      if (motdRaw.length > 20000) { motdFinish(); return; }
      const clean = motdStrip(motdRaw).trim();
      // 行尾出现 $ / # 视为已到 shell 提示符，欢迎信息结束
      if (clean.length > 60 && /[$#]\s*$/.test(clean)) { motdFinish(); return; }
      clearTimeout(motdTimer);
      motdTimer = setTimeout(motdFinish, 5000);        // 输出停顿 5 秒也视为结束
    }
    sess.st = st;                                    // 状态徽标：收首包 / 断开时更新
    es.onmessage = ev => {
      let m; try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.eof) {                                     // 远端主动断开（服务器关闭连接 / exit 退出等）
        try { es.close(); } catch (e) { /* 已关闭 */ }   // 立即释放 SSE 长连接，别让 EventSource 自动重连占着连接
        sshHistFinish(sid, "eof");
        sess.alive = false;
        setDead();                                     // 徽标转为可点击的「已断开」，点击重连
        try { if (sess.capture && !sess.capture.done) sess.capture.finish(); } catch (e) { /* 忽略 */ }
        term.write("\r\n[33m[连接已关闭]\x1b[0m\r\n");
        toast((tab.name || "SSH") + " 连接已断开", "warn");
        return;
      }
      if (!m.data) return;
      if (!sess.alive) return;                         // 已主动关闭（term 已 dispose），别再往终端写
      if (!sess.up) {                                  // 收到首包：SSH 登录成功，状态转「已连接」
        sess.up = true;
        st.className = "ssh-term-st ok"; st.textContent = "已连接";
      }
      let text = "";
      try { text = sess.dec.decode(base64ToBytes(m.data), { stream: true }); } catch (e) { return; }
      // write 是异步解析：回调里 buffer 已更新，此时再锚定正文起点才落在提示符行
      term.write(text, () => { if (motdDone) markSessionBody(); });
      motdFeed(text);                                  // 首屏输出 → 中文说明
      sshTrackCwd(sess, text);                         // 提示符变化 → 状态栏显示远端当前目录
      const cap = sess.capture;                        // AI 执行命令后的输出回读
      if (cap && !cap.done && text) {
        const ti = cap.tok ? text.indexOf(cap.tok) : -1;
        if (ti >= 0) {                                 // 命令完整结束：截掉哨兵及之后的内容再解读
          cap.text += text.slice(0, ti);
          cap.finish();
        } else {
          cap.text += text;
          if (cap.text.length > 400000) cap.text = cap.text.slice(-400000);
          clearTimeout(cap.idle);
          cap.idle = setTimeout(cap.finish, 30000);    // 30s 无新输出才视为结束（长下载/编译不误判）
        }
      }
    };
    es.onerror = () => {                                 // SSE 意外断开（网络掉线 / 后端重启等）
      try { es.close(); } catch (e) { /* 已关闭 */ }
      if (sess.alive) {
        sshHistFinish(sid, "error");
        sess.alive = false;
        setDead();                                     // 徽标转为可点击的「已断开」，点击重连
        term.write("\r\n\x1b[33m[连接已断开]\x1b[0m\r\n");
        toast((tab.name || "SSH") + " 连接已断开", "warn");
      }
    };

    function doClose() {
      sshHistFinish(sid, "closed");
      sess.alive = false;                                // 主动关闭：不再触发「连接已断开」提示
      clearInterval(sess.pingTimer);
      clearTimeout(motdTimer);
      clearTimeout(sess._fitT);
      try { if (sess.capture && !sess.capture.done) sess.capture.finish(); } catch (e) { /* 忽略 */ }
      try { ro.disconnect(); } catch (e) {}
      try { es.close(); } catch (e) {}
      try { term.dispose(); } catch (e) {}
      api("/api/ssh/close", { method: "POST", body: JSON.stringify({ id: sid }) });
      delete SESS[sid];
      sshBadgeSync();                                  // 主动关闭：活动栏角标立即同步
      // 延后一拍再保存：走标签「×」关闭时，closeTab 会在 onBeforeClose 之后才把 tab 移出 tabs
      setTimeout(sshSessionSave, 0);
      // 延后一拍刷新侧栏：等 closeTab 把 tab 移出 tabs 后，该项才正确回到「未打开」状态
      setTimeout(renderSshList, 0);
    }
    // 顶栏「×」= 断开并关闭标签：走 closeTab 才会真正移除标签（onBeforeClose 再触发 doClose），
    // 只调 doClose 的话连接断了、标签却还留在标签栏，看起来像「关不掉」
    closeBtn.onclick = () => { if (typeof closeTab === "function") closeTab(tab); else doClose(); };
    tab.onBeforeClose = doClose;          // 点标签栏「×」关闭时由 00_preamble 的 closeTab 回调
  }

  /* ---------------- 新建 / 编辑 连接 ---------------- */
  function openSshEditor(conn) {
    const isEdit = !!(conn && conn.id);
    SSHC.editing = isEdit ? conn.id : null;
    const c = conn || {};
    const ov = $("modalOverlay");
    ov.innerHTML =
      '<div class="ssh-modal">' +
        '<div class="ssh-modal-head"><i class="bi bi-hdd-network"></i><span>' + (isEdit ? "编辑 SSH 连接" : "新建 SSH 连接") + '</span>' +
          '<button class="ssh-modal-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="ssh-form">' +
          row("名称", '<input class="ssh-in" id="sshName" spellcheck="false" placeholder="如 生产服务器" value="' + escAttr(c.name || "") + '">') +
          row("主机", '<input class="ssh-in" id="sshHost" spellcheck="false" placeholder="192.168.1.10 / example.com" value="' + escAttr(c.host || "") + '">') +
          row("端口", '<input class="ssh-in ssh-port" id="sshPort" spellcheck="false" placeholder="22" value="' + escAttr(c.port || "22") + '">') +
          row("用户", '<input class="ssh-in" id="sshUser" spellcheck="false" placeholder="root" value="' + escAttr(c.user || "root") + '">') +
          '<div class="ssh-row"><span class="ssh-lb">认证</span>' +
            '<select class="ssh-in" id="sshAuth">' +
              '<option value="password"' + (c.auth !== "key" ? " selected" : "") + '>密码</option>' +
              '<option value="key"' + (c.auth === "key" ? " selected" : "") + '>私钥</option>' +
            '</select></div>' +
          '<div class="ssh-row ssh-pwd-row"><span class="ssh-lb">密码</span>' +
            '<div class="ssh-pwd-wrap">' +
              '<input class="ssh-in" id="sshPwd" type="password" spellcheck="false" autocomplete="new-password" data-lpignore="true" data-1p-ignore placeholder="' +
                (isEdit && c.hasPassword ? "留空表示不修改（已保存 " + (c.hasPassword ? "●" : "") + "）" : "登录密码") + '">' +
              '<button type="button" class="ssh-eye" data-eye="sshPwd" title="查看密码" aria-label="查看密码"><i class="bi bi-eye"></i></button>' +
            '</div></div>' +
          '<div class="ssh-row ssh-key-row" style="display:none"><span class="ssh-lb">私钥</span>' +
            '<textarea class="ssh-in ssh-key" id="sshKey" spellcheck="false" placeholder="粘贴私钥内容（-----BEGIN ... PRIVATE KEY-----）">' + esc(c.key || "") + '</textarea></div>' +
          '<div class="ssh-row ssh-keypass-row" style="display:none"><span class="ssh-lb">私钥口令</span>' +
            '<input class="ssh-in" id="sshKeypass" type="password" spellcheck="false" autocomplete="new-password" data-lpignore="true" data-1p-ignore placeholder="留空表示不修改 / 私钥无口令"></div>' +
          row("备注", '<input class="ssh-in" id="sshRemark" spellcheck="false" placeholder="可选" value="' + escAttr(c.remark || "") + '">') +
        '</div>' +
        '<div class="ssh-tip"><i class="bi bi-info-circle"></i> 密码 / 私钥经传输层加密后落库；编辑时留空表示沿用已保存的值。</div>' +
        '<div class="ssh-modal-acts">' +
          '<button class="g-btn outline" id="sshTest"><i class="bi bi-plug"></i> 测试连接</button>' +
          '<span class="ssh-test-msg" id="sshTestMsg"></span>' +   /* 测试结果提示：成功 / 失败 */
          '<span class="ssh-sp"></span>' +
          '<button class="g-btn outline" id="sshCancel">取消</button>' +
          '<button class="g-btn" id="sshSave"><i class="bi bi-check-lg"></i> ' + (isEdit ? "保存" : "创建") + '</button>' +
        '</div>' +
      '</div>';
    ov.classList.add("show");
    sshSelUpgrade(ov);        // 认证方式下拉（密码 / 私钥）

    const authSel = ov.querySelector("#sshAuth");
    const pwdRow = ov.querySelector(".ssh-pwd-row");
    const keyRow = ov.querySelector(".ssh-key-row");
    const keypassRow = ov.querySelector(".ssh-keypass-row");
    const syncAuth = () => {
      const key = authSel.value === "key";
      pwdRow.style.display = key ? "none" : "";
      keyRow.style.display = key ? "" : "none";
      keypassRow.style.display = key ? "" : "none";
    };
    authSel.onchange = syncAuth; syncAuth();

    // 密码框后的 👁：点击切换明文 / 密文（只影响显示，提交的仍是输入框里的原值）
    ov.querySelectorAll(".ssh-eye").forEach(eye => {
      eye.onclick = () => {
        const inp = ov.querySelector("#" + eye.dataset.eye);
        if (!inp) return;
        const show = inp.type === "password";
        inp.type = show ? "text" : "password";
        eye.classList.toggle("on", show);
        eye.title = show ? "隐藏密码" : "查看密码";
        eye.setAttribute("aria-label", eye.title);
        eye.innerHTML = '<i class="bi ' + (show ? "bi-eye-slash" : "bi-eye") + '"></i>';
        try { inp.focus(); } catch (e) { /* 忽略 */ }
      };
    });

    const closeModal = () => { ov.classList.remove("show"); ov.innerHTML = ""; };
    ov.querySelector(".ssh-modal-x").onclick = closeModal;
    ov.querySelector("#sshCancel").onclick = closeModal;
    ov.querySelector("#sshTest").onclick = () => testSsh(ov, () => toast("连接测试成功", "ok"));
    ov.querySelector("#sshSave").onclick = () => saveSsh(ov, closeModal);
    // 改了任意输入就清掉上一次的测试结果，避免旧提示与实际配置不符
    ov.querySelector(".ssh-form").addEventListener("input", () => {
      const m = ov.querySelector("#sshTestMsg");
      if (m) { m.className = "ssh-test-msg"; m.textContent = ""; }
    });
  }
  function row(label, ctrl) {
    return '<div class="ssh-row"><span class="ssh-lb">' + label + '</span>' + ctrl + '</div>';
  }

  function collect(ov) {
    return {
      id: SSHC.editing || "",
      name: ov.querySelector("#sshName").value.trim() || ov.querySelector("#sshHost").value.trim(),
      host: ov.querySelector("#sshHost").value.trim(),
      port: parseInt(ov.querySelector("#sshPort").value, 10) || 22,
      user: ov.querySelector("#sshUser").value.trim() || "root",
      auth: ov.querySelector("#sshAuth").value,
      password: window.TP ? TP.encrypt(ov.querySelector("#sshPwd").value) : ov.querySelector("#sshPwd").value,
      key: window.TP ? TP.encrypt(ov.querySelector("#sshKey").value) : ov.querySelector("#sshKey").value,
      keypass: window.TP ? TP.encrypt(ov.querySelector("#sshKeypass").value) : ov.querySelector("#sshKeypass").value,
      remark: ov.querySelector("#sshRemark").value.trim(),
    };
  }
  /* 编辑时凭据留空 = 沿用已保存的值；只有没有已保存凭据时才算「没填」 */
  function sshCredError(ov, body) {
    const cur = body.id ? (SSHC.conns.find(c => c.id === body.id) || {}) : {};
    const hasPwd = !!ov.querySelector("#sshPwd").value;
    const hasKey = !!ov.querySelector("#sshKey").value.trim();
    if (body.auth === "key" && !hasKey && !cur.hasKey) return "请填写私钥";
    if (body.auth === "password" && !hasPwd && !cur.hasPassword) return "请填写密码";
    return "";
  }
  async function saveSsh(ov, closeModal) {
    const body = collect(ov);
    if (!body.host) { toast("请填写主机地址", "warn"); return; }
    const credErr = sshCredError(ov, body);
    if (credErr) { toast(credErr, "warn"); return; }
    // 后端把「显式传空串」当成清空凭据；编辑时留空必须整个字段都不传，
    // 这样只改名称 / 主机 / 备注也不会把已保存的密码或私钥清掉
    if (body.id) {
      if (!ov.querySelector("#sshPwd").value) delete body.password;
      if (!ov.querySelector("#sshKey").value.trim()) delete body.key;
      if (!ov.querySelector("#sshKeypass").value) delete body.keypass;
    }
    const d = await api("/api/ssh/save", { method: "POST", body: JSON.stringify(body) });
    if (d.error) { toast(d.error, "err"); return; }
    if (closeModal) closeModal();
    toast((body.id ? "已保存：" : "已创建：") + d.conn.name, "ok");
    loadSshConns();
  }
  async function testSsh(ov, ok) {
    const body = collect(ov);
    const btn = ov.querySelector("#sshTest");
    const msg = ov.querySelector("#sshTestMsg");
    const clearMsg = () => {
      if (!msg) return;
      msg.className = "ssh-test-msg";
      msg.removeAttribute("title");
      msg.textContent = "";
    };
    const showMsg = (kind, text) => {
      if (!msg) return;
      msg.className = "ssh-test-msg show " + kind;
      msg.title = text;                                  // 文案过长被省略时可悬停看全文
      msg.innerHTML = '<i class="bi ' + (kind === "ok" ? "bi-check-circle-fill" : "bi-x-circle-fill") + '"></i><span></span>';
      msg.querySelector("span").textContent = text;
    };
    if (!body.host) { clearMsg(); toast("请填写主机地址", "warn"); return; }
    const credErr = sshCredError(ov, body);
    if (credErr) { clearMsg(); toast(credErr, "warn"); return; }
    if (!btn || btn.disabled) return;                    // 测试中：忽略重复点击
    clearMsg();
    btn.disabled = true;
    btn.classList.add("loading");
    btn.innerHTML = '<i class="bi bi-arrow-repeat"></i> 测试中…';
    const t0 = Date.now();
    const d = await api("/api/ssh/test", { method: "POST", body: JSON.stringify(body) });
    // 本机 / 局域网连接往往几十毫秒就返回，补足一小段动效时间，避免「闪一下」看不出来
    const gap = 450 - (Date.now() - t0);
    if (d.ok && gap > 0) await new Promise(r => setTimeout(r, gap));
    btn.disabled = false;
    btn.classList.remove("loading");
    btn.innerHTML = '<i class="bi bi-plug"></i> 测试连接';
    if (d.ok) {
      showMsg("ok", "连接成功");
      if (ok) ok();
    } else {
      showMsg("err", "连接失败：" + (d.error || "未知错误"));
      toast("连接失败：" + (d.error || "未知错误"), "err");
    }
  }
  async function deleteSsh(c) {
    const ok = await uiConfirm("删除 SSH 连接", "确定删除「" + c.name + "」吗？此操作不可撤销。", "删除", true);
    if (!ok) return;
    const d = await api("/api/ssh/delete", { method: "POST", body: JSON.stringify({ id: c.id }) });
    if (d.error) { toast(d.error, "err"); return; }
    sshHistPopClose();
    sshHistDelete(c.id);
    sshHistPost("/api/ssh/history/clear", { conn_id: c.id });   // 兼容尚未重启的旧后端
    toast("已删除：" + c.name, "ok");
    loadSshConns();
  }

  /* ---------------- 常用命令：保存管理 + 一键发送到当前终端 ----------------
     命令保存在本机 localStorage；点击列表中的命令 → 发送到当前激活的 SSH
     终端并执行；悬浮按钮可「仅粘贴」（不回车）/ 编辑 / 删除。 */
  const SSH_CMDS_KEY = "ide.session.sshCmds";
  function sshCmdsLoad() {
    try { const a = JSON.parse(localStorage.getItem(SSH_CMDS_KEY) || "[]"); return Array.isArray(a) ? a : []; }
    catch (_) { return []; }
  }
  function sshCmdsSave(list) {
    try { localStorage.setItem(SSH_CMDS_KEY, JSON.stringify(list)); } catch (_) { /* 忽略 */ }
  }
  function activeSshSid() {
    try {
      if (typeof active !== "undefined" && active && active.isSshTerm &&
          active.sshSid && SESS[active.sshSid] && SESS[active.sshSid].alive) return active.sshSid;
    } catch (e) { /* 忽略 */ }
    const keys = Object.keys(SESS);                  // 兜底：任意一个还活着的 SSH 会话
    return keys.length ? keys[0] : "";
  }
  function sshCmdSend(m, exec) {
    sshCmdPopHide(0);
    const cmdText = String(m.cmd || "").trim();
    if (!cmdText) return;
    const sid = activeSshSid();
    if (!sid) { toast("请先连接并打开一个 SSH 终端", "warn"); return; }
    api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: cmdText + (exec ? "\r" : "") }) });
    const s = SESS[sid];
    try { if (s && s.term) s.term.focus(); } catch (e) { /* 忽略 */ }
    toast((exec ? "已在当前终端执行：" : "已粘贴到当前终端：") + (m.name || cmdText), "ok");
  }
  /* 常用命令悬停详情悬浮框：默认列表只显示两行（名称 + 命令首行，多余隐藏），
     鼠标划过时在条目右侧弹出完整名称与完整命令，并可一键用「本地命令知识库」分析命令功能。
     ---------------------------------------------------------------------------
     本地命令知识库（纯前端规则解析，不联网 / 不调用任何 AI）：
       · SSH_CMD_KB：主命令条目 { d:功能, a:{参数:说明}, r:基础风险 0低/1中/2高, n:注意事项 }
       · SSH_CMD_COMMON_ARGS：通用短参数说明
       · SSH_CMD_RISKS：危险模式正则 [{ re, level, why }]
     扩展方法：直接往 SSH_CMD_KB / SSH_CMD_RISKS 增删条目即可（也可在控制台修改
     window.SSH_CMD_KB），无需改动任何后端或重启服务，Ctrl+F5 生效。
     --------------------------------------------------------------------------- */
  const SSH_CMD_KB = {
    /* 文件与目录 */
    ls:       { d:"列出目录内容", r:0, a:{ "-l":"详细列表（权限/所有者/大小/时间）", "-a":"显示包含 . 开头的隐藏文件", "-h":"以 KB/MB/GB 易读单位显示大小", "-t":"按修改时间排序", "-S":"按文件大小排序", "-R":"递归列出子目录" } },
    cd:       { d:"切换当前工作目录", r:0 },
    pwd:      { d:"显示当前所在目录的完整路径", r:0 },
    mkdir:    { d:"创建目录", r:0, a:{ "-p":"自动创建多级父目录，已存在不报错" } },
    rmdir:    { d:"删除空目录", r:0 },
    touch:    { d:"创建空文件或更新文件时间戳", r:0 },
    cat:      { d:"查看 / 拼接输出文件内容", r:0, a:{ "-n":"显示行号", "-A":"显示不可见字符" } },
    less:     { d:"分页查看文件内容（支持上下翻页 / 搜索）", r:0 },
    more:     { d:"分页查看文件内容", r:0 },
    head:     { d:"查看文件开头若干行（默认 10 行）", r:0, a:{ "-n":"指定显示行数" } },
    tail:     { d:"查看文件末尾若干行（默认 10 行）", r:0, a:{ "-n":"指定显示行数", "-f":"持续跟踪文件新增内容，常用于实时看日志" } },
    cp:       { d:"复制文件或目录", r:1, a:{ "-r":"递归复制目录", "-R":"递归复制目录", "-p":"保留权限/属主/时间戳", "-f":"覆盖已存在文件不提示", "-i":"覆盖前逐个询问" } },
    mv:       { d:"移动或重命名文件 / 目录", r:1, a:{ "-f":"覆盖不提示", "-i":"覆盖前询问" } },
    rm:       { d:"删除文件或目录", r:2, a:{ "-r":"递归删除目录及其内容", "-R":"递归删除目录及其内容", "-f":"强制删除且不提示", "-i":"删除前逐个询问确认" }, n:"删除后通常无法恢复，执行前务必核对目标路径" },
    find:     { d:"按条件递归查找文件", r:0, a:{ "-name":"按文件名通配符匹配", "-type":"按类型（f 文件 / d 目录）", "-mtime":"按修改时间筛选", "-size":"按文件大小筛选", "-exec":"对查到的每个结果执行指定命令", "-delete":"直接删除匹配到的文件" } },
    tree:     { d:"以树状结构显示目录层级", r:0, a:{ "-L":"限制最大显示层级", "-d":"只显示目录" } },
    du:       { d:"统计目录 / 文件占用的磁盘空间", r:0, a:{ "-h":"易读单位", "-s":"只显示总计", "-d":"限制统计目录深度", "--max-depth":"限制统计目录深度" } },
    df:       { d:"查看各分区磁盘空间使用情况", r:0, a:{ "-h":"易读单位（GB/MB）", "-T":"显示文件系统类型", "-i":"显示 inode 使用情况" } },
    ln:       { d:"创建硬链接或软链接", r:0, a:{ "-s":"创建软链接（符号链接）", "-f":"覆盖已有同名链接" } },
    chmod:    { d:"修改文件或目录的读 / 写 / 执行权限", r:1, a:{ "-R":"递归应用到子目录与文件" }, n:"777 或递归放权会降低系统安全性，建议按需最小授权" },
    chown:    { d:"修改文件或目录的所有者 / 所属组", r:1, a:{ "-R":"递归应用" } },
    chgrp:    { d:"修改文件或目录的所属组", r:1, a:{ "-R":"递归应用" } },
    tar:      { d:"打包 / 解包归档文件", r:1, a:{ "-c":"创建归档", "-x":"解包归档", "-z":"使用 gzip 压缩或解压", "-j":"使用 bzip2 压缩或解压", "-f":"指定归档文件名", "-v":"显示处理过程", "-C":"切换到指定目录后再操作" } },
    zip:      { d:"压缩为 .zip 归档", r:0, a:{ "-r":"递归压缩目录", "-q":"静默模式" } },
    unzip:    { d:"解压 .zip 归档", r:0, a:{ "-d":"解压到指定目录", "-l":"只列出压缩包内容" } },
    gzip:     { d:"压缩文件（生成 .gz）", r:0, a:{ "-d":"解压", "-k":"保留原文件" } },
    gunzip:   { d:"解压 .gz 文件", r:0 },
    rsync:    { d:"高效同步 / 传输文件（支持增量与远程）", r:1, a:{ "-a":"归档模式，保留权限/属主/时间戳等", "-v":"详细输出", "-z":"传输时压缩", "-P":"显示进度并支持断点续传", "--delete":"删除目标端多出的文件", "-e":"指定远程 shell（如 ssh -p 2222）" }, n:"--delete 会删除目标端多余文件，务必确认源/目标目录" },
    scp:      { d:"通过 SSH 在本地与远程主机之间复制文件", r:0, a:{ "-r":"递归复制目录", "-P":"指定远程 SSH 端口", "-i":"指定私钥文件", "-p":"保留文件时间戳与权限" } },
    sftp:     { d:"基于 SSH 的安全文件传输交互客户端", r:0, a:{ "-P":"指定端口", "-i":"指定私钥" } },
    tee:      { d:"把标准输出同时写到屏幕和文件", r:0, a:{ "-a":"追加到文件末尾（默认覆盖）" } },

    /* 文本处理 */
    grep:     { d:"在文本或文件内容中搜索匹配的行", r:0, a:{ "-i":"忽略大小写", "-r":"递归搜索目录", "-R":"递归并跟随符号链接", "-n":"显示匹配行号", "-v":"反向匹配（排除）", "-E":"使用扩展正则表达式", "-c":"只输出匹配行数", "-l":"只输出文件名" } },
    sed:      { d:"流式文本编辑（替换 / 删除 / 提取行）", r:1, a:{ "-i":"直接改写原文件（加后缀则先备份）", "-e":"指定编辑脚本", "-n":"取消默认输出" }, n:"-i 会直接修改源文件，重要文件建议先备份" },
    awk:      { d:"按列 / 模式对文本进行扫描与格式化处理", r:0, a:{ "-F":"指定输入字段分隔符" } },
    cut:      { d:"按分隔符截取文本中的指定列", r:0, a:{ "-d":"指定分隔符", "-f":"指定字段序号", "-c":"按字符位置截取" } },
    sort:     { d:"对文本行进行排序", r:0, a:{ "-r":"逆序", "-n":"按数值大小排序", "-u":"去重后输出", "-k":"按指定列排序" } },
    uniq:     { d:"去除相邻重复行（通常配合 sort 使用）", r:0, a:{ "-c":"统计每行重复次数", "-d":"只显示重复行" } },
    wc:       { d:"统计行数 / 单词数 / 字节数", r:0, a:{ "-l":"只统计行数", "-c":"只统计字节数", "-w":"只统计单词数" } },
    echo:     { d:"输出文本或变量的值", r:0, a:{ "-e":"解释反斜杠转义", "-n":"不输出末尾换行" } },
    printf:   { d:"按指定格式输出文本", r:0 },
    diff:     { d:"逐行比较两个文件的差异", r:0, a:{ "-u":"以 unified 统一格式输出", "-r":"递归比较目录" } },
    tr:       { d:"转换或删除输入中的字符", r:0 },
    xargs:    { d:"把标准输出转换为另一条命令的参数", r:0, a:{ "-n":"每次传递的参数个数", "-I":"用占位符逐条替换执行", "-0":"以 NUL 分隔输入" } },

    /* 进程 / 系统状态 */
    ps:       { d:"查看当前运行的进程快照", r:0, a:{ "aux":"列出所有用户的完整进程信息", "-ef":"以完整格式列出全部进程" } },
    top:      { d:"实时动态查看进程与 CPU / 内存占用", r:0 },
    htop:     { d:"交互式实时查看进程与资源占用（top 增强版）", r:0 },
    kill:     { d:"向指定 PID 进程发送信号（默认请求终止）", r:1, a:{ "-9":"发送 SIGKILL 强制立即终止", "-l":"列出所有信号名称" }, n:"-9 不给进程保存/清理的机会，可能导致数据丢失" },
    pkill:    { d:"按进程名批量发送信号", r:1, a:{ "-9":"强制终止", "-f":"匹配完整命令行" } },
    killall:  { d:"按进程名批量终止进程", r:1, a:{ "-9":"强制终止" } },
    free:     { d:"查看物理内存与交换分区使用情况", r:0, a:{ "-h":"易读单位", "-m":"以 MB 显示", "-g":"以 GB 显示" } },
    uname:    { d:"显示内核版本与系统架构信息", r:0, a:{ "-a":"显示全部信息" } },
    uptime:   { d:"查看系统运行时长与平均负载", r:0 },
    whoami:   { d:"显示当前登录用户名", r:0 },
    id:       { d:"显示当前用户的 UID / GID 及所属组", r:0 },
    w:        { d:"查看当前在线用户及其正在执行的命令", r:0 },
    last:     { d:"查看历史登录记录", r:0 },
    lsof:     { d:"列出进程打开的文件与网络连接", r:0, a:{ "-i":"按网络地址/端口筛选", "-i :端口":"查看占用指定端口的进程" } },
    ss:       { d:"查看套接字与端口监听状态（netstat 替代）", r:0, a:{ "-t":"TCP", "-u":"UDP", "-l":"仅显示监听中", "-n":"以数字显示端口", "-p":"显示对应进程" } },
    netstat:  { d:"查看网络连接、监听端口与路由统计", r:0, a:{ "-tulnp":"列出所有 TCP/UDP 监听端口及对应进程", "-an":"以数字显示全部连接" } },
    date:     { d:"显示或设置系统日期与时间", r:0, a:{ "+格式":"按指定格式输出" } },
    cal:      { d:"显示日历", r:0 },
    history:  { d:"显示当前 shell 的历史命令记录", r:0 },
    clear:    { d:"清屏", r:0 },
    env:      { d:"显示或临时设置环境变量", r:0 },
    export:   { d:"导出环境变量供子进程继承", r:0 },
    source:   { d:"在当前 shell 中执行脚本（常用于加载配置）", r:0 },
    alias:    { d:"查看或定义命令别名", r:0 },
    crontab:  { d:"管理当前用户的定时任务", r:1, a:{ "-l":"列出定时任务", "-e":"编辑定时任务", "-r":"删除全部定时任务" } },
    journalctl:{ d:"查询 systemd 日志", r:0, a:{ "-u":"按服务名筛选", "-f":"实时跟踪", "--since":"按起始时间筛选", "-n":"显示最近 N 条" } },
    dmesg:    { d:"查看内核环形缓冲区日志（硬件 / 驱动信息）", r:0 },
    systemctl:{ d:"管理 systemd 服务与开机自启", r:1, a:{ "start":"启动服务", "stop":"停止服务", "restart":"重启服务", "status":"查看服务状态", "enable":"设置开机自启", "disable":"取消开机自启", "list-units":"列出所有服务单元" }, n:"stop / restart 服务会短暂中断相关业务" },
    service:  { d:"管理 SysV init 服务", r:1 },
    shutdown: { d:"关闭或重启系统", r:2, a:{ "-h":"关机", "-r":"重启", "now":"立即执行" }, n:"会中断所有服务及当前 SSH 连接" },
    reboot:   { d:"重启系统", r:2, n:"会中断所有服务及当前 SSH 连接" },
    poweroff: { d:"关闭系统电源", r:2, n:"会中断所有服务及当前 SSH 连接" },
    halt:     { d:"停止系统运行", r:2, n:"会中断所有服务及当前 SSH 连接" },

    /* 网络 */
    ping:     { d:"测试与目标主机的网络连通性与延迟", r:0, a:{ "-c":"指定发送 ICMP 包次数", "-i":"指定发送间隔秒数" } },
    traceroute:{ d:"追踪数据包到目标主机经过的路由节点", r:0 },
    curl:     { d:"通过 URL 传输数据（下载文件 / 调用接口）", r:0, a:{ "-s":"静默模式，不显示进度条", "-S":"静默但仍输出错误信息", "-f":"HTTP 错误时不输出正文并返回失败码", "-L":"跟随 3xx 重定向", "-X":"指定 HTTP 请求方法", "-H":"添加请求头", "-d":"发送 POST 请求体数据", "-o":"输出保存到指定文件", "-O":"以远端文件名保存", "-I":"只请求响应头", "-k":"跳过 SSL 证书校验", "-u":"提供 Basic 认证用户名:密码" }, n:"curl 输出通过管道交给 bash/sh 会直接执行远程脚本，务必先审阅内容" },
    wget:     { d:"从网络下载文件", r:0, a:{ "-q":"静默模式", "-O":"保存为指定文件名", "-c":"断点续传", "--no-check-certificate":"跳过 SSL 证书校验" } },
    ssh:      { d:"通过 SSH 登录远程主机或执行远程命令", r:0, a:{ "-p":"指定远程端口", "-i":"指定私钥文件", "-N":"不执行远程命令（常用于隧道转发）", "-L":"本地端口转发", "-R":"远程端口转发", "-v":"输出调试信息" } },
    nc:       { d:"netcat：读写网络连接，常用于端口探测 / 传输数据", r:1, a:{ "-l":"监听模式", "-z":"只扫描端口不发送数据", "-v":"详细输出", "-p":"指定本地端口" } },
    ip:       { d:"查看或配置网卡、IP 地址与路由", r:1, a:{ "addr":"查看 / 管理 IP 地址", "route":"查看 / 管理路由表", "link":"查看网卡链路状态" } },
    ifconfig: { d:"查看或配置网络接口（较旧工具）", r:1 },
    dig:      { d:"查询 DNS 解析记录", r:0, a:{ "+short":"仅输出简短结果" } },
    nslookup: { d:"查询 DNS 解析记录", r:0 },

    /* 权限 / 账户 / 防火墙 */
    sudo:     { d:"以超级用户（root）权限执行命令", r:2, a:{ "-i":"切换到 root 的登录 shell", "-u":"以指定用户身份执行", "-E":"保留当前环境变量" }, n:"提权后命令拥有最高系统权限，执行前请确认命令内容" },
    su:       { d:"切换用户身份", r:2, n:"切换到 root 后将拥有最高系统权限" },
    passwd:   { d:"修改用户密码", r:1 },
    useradd:  { d:"新建系统用户", r:1, a:{ "-m":"自动创建用户主目录", "-s":"指定登录 shell", "-g":"指定主组" } },
    usermod:  { d:"修改已有用户属性", r:1, a:{ "-aG":"追加到附加组", "-s":"修改登录 shell", "-L":"锁定账户" } },
    userdel:  { d:"删除系统用户", r:2, a:{ "-r":"同时删除用户主目录与邮件" } },
    ufw:      { d:"Ubuntu 防火墙（Uncomplicated Firewall）管理工具", r:2, a:{ "enable":"启用防火墙", "disable":"关闭防火墙", "allow":"放行指定端口/服务", "deny":"拒绝指定端口/服务", "status":"查看防火墙状态", "delete":"删除已有规则" }, n:"disable 会使主机防火墙失效；放行/拒绝规则需仔细核对端口" },
    "firewall-cmd": { d:"firewalld 防火墙管理工具", r:2, a:{ "--add-port":"放行端口", "--remove-port":"移除放行端口", "--list-all":"列出全部规则", "--reload":"重新加载规则" } },
    iptables: { d:"配置 Linux 内核 netfilter 防火墙规则", r:2, a:{ "-F":"清空所有规则链", "-L":"列出规则", "-A":"追加规则", "-I":"插入规则", "-D":"删除规则", "-P":"设置默认策略" }, n:"-F 清空规则可能导致主机失去防护甚至 SSH 断连" },

    /* 包管理 / 开发 / 容器 */
    apt:      { d:"Debian / Ubuntu 软件包管理工具", r:1, a:{ "update":"更新软件包索引", "upgrade":"升级已安装的软件包", "install":"安装软件包", "remove":"卸载软件包", "purge":"彻底卸载并删除配置", "search":"搜索软件包" } },
    "apt-get":{ d:"Debian / Ubuntu 软件包管理工具（脚本中常用）", r:1, a:{ "update":"更新软件包索引", "upgrade":"升级软件包", "install":"安装软件包", "remove":"卸载软件包", "autoremove":"清理不再需要的依赖" } },
    yum:      { d:"RHEL / CentOS 软件包管理工具", r:1, a:{ "install":"安装软件包", "update":"更新软件包", "remove":"卸载软件包" } },
    dnf:      { d:"RHEL / Fedora 新一代软件包管理工具", r:1, a:{ "install":"安装软件包", "upgrade":"升级软件包", "remove":"卸载软件包" } },
    pip:      { d:"Python 包管理工具", r:1, a:{ "install":"安装包", "uninstall":"卸载包", "list":"列出已安装包", "-r":"按 requirements.txt 批量安装", "-i":"指定镜像源" } },
    pip3:     { d:"Python 3 包管理工具", r:1, a:{ "install":"安装包", "uninstall":"卸载包", "list":"列出已安装包", "-r":"按 requirements.txt 批量安装" } },
    npm:      { d:"Node.js 包管理工具", r:1, a:{ "install":"安装依赖", "i":"安装依赖", "run":"执行 package.json 中的脚本", "start":"启动项目" } },
    docker:   { d:"Docker 容器管理工具", r:1, a:{ "ps":"列出容器", "images":"列出镜像", "logs":"查看容器日志", "exec":"在运行中的容器内执行命令", "run":"创建并启动容器", "stop":"停止容器", "rm":"删除容器", "compose":"多容器编排" } },
    git:      { d:"Git 版本控制工具", r:1, a:{ "status":"查看工作区状态", "pull":"拉取远程更新", "push":"推送到远程仓库", "commit":"提交更改", "log":"查看提交历史", "clone":"克隆远程仓库", "checkout":"切换分支或恢复文件", "reset":"重置当前分支指针", "clean":"清理未跟踪文件", "--force":"强制覆盖（push 时慎用）" } },
    make:     { d:"按 Makefile 执行构建任务", r:0 },
    python:   { d:"运行 Python 解释器或脚本", r:0, a:{ "-m":"以模块方式运行", "-c":"执行单行代码" } },
    python3:  { d:"运行 Python 3 解释器或脚本", r:0, a:{ "-m":"以模块方式运行", "-c":"执行单行代码" } },
    node:     { d:"运行 Node.js 脚本", r:0, a:{ "-e":"执行单行代码" } },
    bash:     { d:"用 Bash 解释执行脚本或命令串", r:1, a:{ "-c":"执行字符串形式的命令", "-x":"打印每条执行的命令（调试）" }, n:"从管道或远程读取脚本交给 bash 会直接执行其中任意命令" },
    sh:       { d:"用 POSIX shell 解释执行脚本", r:1, a:{ "-c":"执行字符串形式的命令" } },
    mysql:    { d:"MySQL 数据库命令行客户端", r:1, a:{ "-u":"指定用户名", "-p":"提示输入密码", "-h":"指定主机", "-P":"指定端口" } },
    psql:     { d:"PostgreSQL 数据库命令行客户端", r:1 },
    "redis-cli": { d:"Redis 命令行客户端", r:1, a:{ "-h":"指定主机", "-p":"指定端口", "-a":"指定密码（明文，慎用）" } },
  };
  window.SSH_CMD_KB = SSH_CMD_KB;                     // 暴露给控制台，便于自定义扩展命令条目

  /* 常见短参数的通用含义（当具体命令未定义该参数时兜底） */
  const SSH_CMD_COMMON_ARGS = {
    "-h":"显示帮助信息", "--help":"显示帮助信息",
    "-v":"显示详细过程 / 版本信息", "-V":"显示版本信息", "--version":"显示版本信息",
    "-q":"静默模式，减少输出", "--quiet":"静默模式，减少输出",
    "-f":"强制 / 后台执行（依命令而定）", "--force":"强制执行，跳过确认",
    "-r":"递归处理", "-R":"递归处理", "--recursive":"递归处理",
    "-i":"交互确认 / 指定身份文件", "-n":"非交互 / 指定数量",
    "-y":"自动回答 yes，跳过确认", "--yes":"自动回答 yes",
    "-o":"指定输出文件", "--output":"指定输出文件",
    "-d":"指定目录 / 调试模式", "-c":"指定命令 / 计数",
    "-p":"指定端口", "-P":"指定端口", "-u":"指定用户",
    "-s":"静默 / 指定 shell", "-t":"指定类型 / 分配终端",
    "-a":"全部 / 追加", "-l":"长格式 / 列出", "-w":"宽输出 / 监控",
    "-e":"指定表达式 / 编辑", "-x":"调试 / 详细追踪",
  };

  /* 危险模式规则库：命中即提升风险等级并给出原因 */
  const SSH_CMD_RISKS = [
    { re: /\brm\s+-[a-zA-Z]*[rf][a-zA-Z]*\s+(\/|\/\*|\*|~|\$HOME)(\s|$)/i, level: 2, why:"递归强制删除根目录、家目录或通配路径，可能彻底毁掉系统/数据" },
    { re: /\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r\b|\brm\s+-rf\b/i, level: 2, why:"包含 rm -rf 递归强制删除，文件删除后不可恢复" },
    { re: /\b(?:curl|wget)\b[^\n|;]*\|\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*(?:sudo\s+)?(?:ba)?sh\b/i, level: 2, why:"把网络下载内容直接交给 shell 执行，相当于运行未审阅的远程脚本" },
    { re: /\b(?:mkfs(?:\.\w+)?|fdisk|parted|wipefs)\b/i, level: 2, why:"涉及磁盘分区或格式化，会清除目标设备上的全部数据" },
    { re: /\bdd\s+if=/i, level: 2, why:"dd 按字节直接覆写，目标写错将造成不可逆的数据损坏" },
    { re: />\s*\/dev\/(?:sd|hd|nvme|vd|loop)/i, level: 2, why:"直接向裸块设备写入，会破坏分区表或文件系统" },
    { re: /:\s*\(\s*\)\s*\{[^}]*\}\s*;\s*:/, level: 2, why:"这是 fork 炸弹，会瞬间耗尽系统进程资源导致宕机" },
    { re: /\bchmod\s+(?:-R\s+)?(?:777|a\+rwx|o\+rwx|a=rwx)/i, level: 2, why:"设置全局可写/可执行权限，存在严重安全隐患" },
    { re: /\bchmod\s+-R\b/i, level: 1, why:"递归修改权限，可能波及大量文件" },
    { re: /\bchown\s+-R\b|\bchgrp\s+-R\b/i, level: 1, why:"递归修改属主/属组，影响面较大" },
    { re: /\b(?:iptables\s+-F|ufw\s+disable|firewall-cmd[^\n|;]*--remove-port)/i, level: 2, why:"清空防火墙规则或关闭防火墙，主机将失去网络防护" },
    { re: /\b(?:kill\s+-9|pkill\s+-9|killall\s+-9)\b/i, level: 1, why:"SIGKILL 强制终止进程，不给程序保存或清理的机会" },
    { re: /\b(?:shutdown|reboot|poweroff|halt)\b/i, level: 2, why:"会关机或重启系统，中断所有服务与当前 SSH 连接" },
    { re: /\b(?:userdel|usermod|passwd|useradd)\b/i, level: 1, why:"改动系统账户或密码，会影响登录与权限" },
    { re: /(?:password|passwd|secret|token|api[_-]?key)\s*[:=]/i, level: 1, why:"命令中出现明文凭据，会留在终端屏幕与历史记录中" },
    { re: /\bgit\s+(?:reset\s+--hard|clean\s+-[a-z]*f|push[^\n|;]*--force)/i, level: 1, why:"可能丢弃本地改动或强制覆盖远程提交历史" },
    { re: /\b(?:drop\s+(?:table|database)|truncate\s+table|delete\s+from)\b/i, level: 2, why:"包含不可逆的数据库删除 / 清空操作" },
    { re: />\s*\/(?:etc|usr|bin|sbin|boot)\//i, level: 1, why:"向系统目录写入文件，可能破坏系统配置" },
    { re: /\b(?:sudo|su\b)/i, level: 1, why:"使用了 root 提权，命令具备最高系统权限" },
  ];

  const SSH_RISK_LABEL = ["低", "中", "高"];
  const SSH_RISK_CLS   = ["low", "mid", "high"];

  /* 按 | && || ; & 切分命令段（忽略引号内的分隔符），并记录段间连接符 */
  function sshCmdSegments(cmd) {
    const segs = []; let cur = "", q = "", pending = "";
    const flush = () => {
      if (cur.trim()) { segs.push({ joiner: pending, text: cur.trim() }); pending = ""; }
      cur = "";
    };
    for (let i = 0; i < cmd.length; i++) {
      const ch = cmd[i], two = cmd.slice(i, i + 2);
      if (q) { cur += ch; if (ch === q) q = ""; continue; }
      if (ch === "'" || ch === '"') { q = ch; cur += ch; continue; }
      if (two === "&&" || two === "||") { flush(); pending = two; i++; continue; }
      if (ch === "|" || ch === ";" || (ch === "&" && cmd[i + 1] !== "&")) { flush(); pending = ch; continue; }
      cur += ch;
    }
    flush();
    return segs;
  }
  /* 按空白切词，保留引号内的整体 */
  function sshCmdTokens(s) {
    const out = []; let cur = "", q = "";
    for (let i = 0; i < s.length; i++) {
      const ch = s[i];
      if (q) { cur += ch; if (ch === q) q = ""; continue; }
      if (ch === "'" || ch === '"') { q = ch; cur += ch; continue; }
      if (/\s/.test(ch)) { if (cur) { out.push(cur); cur = ""; } continue; }
      cur += ch;
    }
    if (cur) out.push(cur);
    return out;
  }
  /* 剥离前置环境变量赋值与 sudo/env 等包装，取出主命令与其参数 */
  function sshCmdParseSeg(text) {
    const toks = sshCmdTokens(text), envs = [], wrap = [];
    let i = 0;
    while (i < toks.length) {
      if (/^[A-Za-z_][A-Za-z0-9_]*=/.test(toks[i])) { envs.push(toks[i]); i++; continue; }
      if (/^(sudo|env|command|nohup|time)$/.test(toks[i])) { wrap.push(toks[i]); i++; continue; }
      if (wrap.length && /^-[A-Za-z]/.test(toks[i])) {
        wrap.push(toks[i]);
        if (toks[i] === "-u" && i + 1 < toks.length) wrap.push(toks[++i]);
        i++; continue;
      }
      break;
    }
    const cmd = i < toks.length ? toks[i].replace(/^.*\//, "") : "";
    return { cmd, args: toks.slice(i + 1), envs, wrap };
  }
  /* 提取短/长参数并按原始写法分组（如 -fsSL -> {-f,-s,-S,-L}，展示时合并为一行） */
  function sshCmdFlagGroups(args) {
    const groups = [], byRaw = new Map();
    args.forEach(t => {
      const keys = [];
      if (/^--[A-Za-z][\w-]*(?:=.*)?$/.test(t)) keys.push(t.replace(/=.*$/, ""));
      else if (/^-[A-Za-z0-9]{2,}$/.test(t)) { for (const ch of t.slice(1)) keys.push("-" + ch); }
      else if (/^-[A-Za-z0-9]$/.test(t)) keys.push(t);
      if (!keys.length) return;
      if (!byRaw.has(t)) { const g = { raw: t, keys: [] }; byRaw.set(t, g); groups.push(g); }
      const g = byRaw.get(t);
      keys.forEach(k => { if (g.keys.indexOf(k) < 0) g.keys.push(k); });
    });
    return groups;
  }
  /* 本地规则库分析：返回结构化 HTML（功能 / 参数与结构 / 风险 / 注意） */
  function sshCmdAnalyzeRender(cmd) {
    const text = String(cmd || "").trim();
    if (!text) return '<span class="ssh-cmd-ai-err">命令为空，无法分析</span>';
    const parsed = sshCmdSegments(text).map(s => ({ joiner:s.joiner, ...sshCmdParseSeg(s.text) }));

    const funcs = [], argBits = [], structBits = [], reasons = [], notes = [];
    const uniqPush = (arr, v) => { if (v && arr.indexOf(v) < 0) arr.push(v); };
    let level = 0;

    parsed.forEach((p, idx) => {
      if (idx > 0) {
        const j = p.joiner;
        if (j === "|")      structBits.push('<b>管道 <code>|</code></b>：上一段的输出作为下一段的输入');
        else if (j === "&&") structBits.push('<b>成功继续 <code>&amp;&amp;</code></b>：上一段执行成功才运行下一段');
        else if (j === "||") structBits.push('<b>失败回退 <code>||</code></b>：上一段失败才运行下一段');
        else if (j === ";")  structBits.push('<b>顺序执行 <code>;</code></b>：依次执行，不管前一段是否成功');
        else if (j === "&")  structBits.push('<b>后台运行 <code>&amp;</code></b>：把命令放到后台执行');
      }
      const kb = p.cmd ? SSH_CMD_KB[p.cmd] : null;
      if (p.cmd) {
        let line = '<code>' + esc(p.cmd) + '</code> — ' +
          (kb ? esc(kb.d) : '本地库暂未收录该命令的功能说明');
        if (p.envs.length) line += '；前置环境变量 ' + p.envs.map(e => '<code>' + esc(e) + '</code>').join('、');
        if (p.wrap.indexOf("sudo") >= 0) line += '；以 <code>sudo</code> 提权执行';
        funcs.push(line);
        if (kb) {
          level = Math.max(level, kb.r || 0);
          if (kb.n) uniqPush(notes, esc(kb.n));
        }
      }
      const seen = new Set();
      sshCmdFlagGroups(p.args).forEach(g => {
        const ds = [];
        g.keys.forEach(k => {
          const d = (kb && kb.a && (kb.a[k] || kb.a[g.raw])) || SSH_CMD_COMMON_ARGS[k];
          if (d && ds.indexOf(d) < 0) ds.push(d);
        });
        const line = ds.join('；');
        if (line && !seen.has(line)) {
          seen.add(line);
          argBits.push('<code>' + esc(g.raw) + '</code> ' + esc(line));
        }
      });
      /* 位置参数（非 flag / 非重定向符号）作为操作对象展示 */
      const pos = p.args.filter((a, k) => !/^[-<>&|]/.test(a) && !(k > 0 && /^-/.test(p.args[k - 1])));
      if (pos.length) structBits.push('操作对象：' + pos.slice(0, 4).map(v => '<code>' + esc(v) + '</code>').join('、') + (pos.length > 4 ? ' 等' : ''));
    });

    /* 重定向说明 */
    const REDIRS = [
      [/2>&1|&>/g, '<code>2&gt;&amp;1</code> / <code>&amp;&gt;</code> 把错误输出合并到标准输出'],
      [/>>/g, '<code>&gt;&gt;</code> 追加写入文件末尾'],
      [/(?<!2)>(?!&)/g, '<code>&gt;</code> 覆盖写入文件（会清空原内容）'],
      [/<(?!<)/g, '<code>&lt;</code> 从文件重定向标准输入'],
    ];
    REDIRS.forEach(([re, desc]) => { if (re.test(text)) uniqPush(structBits, desc); });
    /* 命令替换 */
    if (/\$\([^)]+\)|`[^`]+`/.test(text)) uniqPush(structBits, '<b>命令替换 <code>$(…)</code></b>：先执行子命令，再把输出嵌入当前命令');

    /* 危险模式匹配 */
    SSH_CMD_RISKS.forEach(r => {
      if (r.re.test(text)) { level = Math.max(level, r.level); uniqPush(reasons, r.why); }
    });
    /* 覆盖写文件且写入了系统/重要路径时，补一条通用提醒 */
    if (/>\s*\//.test(text) && !reasons.some(x => x.indexOf("向系统目录写入") >= 0)) {
      uniqPush(notes, "命令使用 <code>&gt;</code> 覆盖写入文件，会清空目标文件原内容");
    }

    const html = [];
    html.push('<div class="ssh-cmd-ai-sec"><span class="ssh-cmd-ai-lb">功能</span>' + funcs.join('<br>') + '</div>');
    if (argBits.length) html.push('<div class="ssh-cmd-ai-sec"><span class="ssh-cmd-ai-lb">参数</span>' + argBits.join('<br>') + '</div>');
    if (structBits.length) html.push('<div class="ssh-cmd-ai-sec"><span class="ssh-cmd-ai-lb">结构</span>' + structBits.join('<br>') + '</div>');
    html.push('<div class="ssh-cmd-ai-sec"><span class="ssh-cmd-ai-lb">风险</span>' +
      '<span class="ssh-risk ' + SSH_RISK_CLS[level] + '">' + SSH_RISK_LABEL[level] + '风险</span>' +
      (reasons.length ? ' ' + reasons.map(esc).join('；') : ' 未匹配到明显的高危操作模式') + '</div>');
    if (notes.length) html.push('<div class="ssh-cmd-ai-sec"><span class="ssh-cmd-ai-lb">注意</span>' + notes.join('<br>') + '</div>');
    return html.join('');
  }
  function sshCmdPopClamp(pop, anchor) {
    if (!pop || !anchor) return;
    const rect = anchor.getBoundingClientRect();
    const pr = pop.getBoundingClientRect();
    const w = pr.width || 360, h = pr.height || 180, gap = 8;
    let left = rect.right + gap, top = rect.top - 4;
    if (left + w > window.innerWidth - 8) left = rect.left - w - gap;
    if (left < 8) left = Math.max(8, Math.min(window.innerWidth - w - 8, rect.left));
    if (top + h > window.innerHeight - 8) top = window.innerHeight - h - 8;
    if (top < 8) top = 8;
    pop.style.left = left + "px";
    pop.style.top = top + "px";
  }
  function sshCmdAnalyzeShow(cmd, pop, anchor) {
    const body = pop.querySelector(".ssh-cmd-ai-body");
    const btn = pop.querySelector('[data-a="analyze"]');
    if (!body || !btn) return;
    body.style.display = "";
    body.innerHTML = sshCmdAnalyzeRender(cmd);
    btn.classList.add("done");
    btn.innerHTML = '<i class="bi bi-journal-code"></i> 重新分析';
    sshCmdPopClamp(pop, anchor);
  }
  let sshCmdPop = null, sshCmdPopTimer = null;
  function sshCmdPopHide(delay) {
    clearTimeout(sshCmdPopTimer);
    sshCmdPopTimer = setTimeout(() => {
      if (sshCmdPop) { sshCmdPop.remove(); sshCmdPop = null; }
    }, delay || 0);
  }
  function sshCmdPopShow(m, anchor) {
    clearTimeout(sshCmdPopTimer);
    if (sshCmdPop) sshCmdPop.remove();
    const cmdText = String(m.cmd || "");
    const pop = document.createElement("div");
    pop.className = "ssh-cmd-pop";
    pop.innerHTML =
      '<div class="ssh-cmd-pop-hd"><i class="bi bi-terminal"></i><span>命令详情</span>' +
        '<button class="ssh-cmd-pop-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
      '<div class="ssh-cmd-pop-body">' +
        (m.name ? '<div class="ssh-cmd-pop-name">' + esc(m.name) + '</div>' : '') +
        '<pre class="ssh-cmd-pop-code">' + esc(cmdText) + '</pre>' +
      '</div>' +
      '<div class="ssh-cmd-ai">' +
        '<button class="ssh-cmd-ai-btn" data-a="analyze"><i class="bi bi-journal-code"></i> 本地库分析命令功能</button>' +
        '<div class="ssh-cmd-ai-body" style="display:none"></div>' +
      '</div>' +
      '<div class="ssh-cmd-pop-acts">' +
        '<button data-a="paste"><i class="bi bi-clipboard"></i> 仅粘贴</button>' +
        '<button data-a="run"><i class="bi bi-play-fill"></i> 执行</button>' +
        '<button data-a="edit"><i class="bi bi-pencil-square"></i> 编辑</button>' +
      '</div>';
    document.body.appendChild(pop);
    sshCmdPop = pop;
    pop.onmouseenter = () => clearTimeout(sshCmdPopTimer);      // 移入悬浮框不消失，方便选中复制
    pop.onmouseleave = () => sshCmdPopHide(150);
    pop.querySelector(".ssh-cmd-pop-x").onclick = () => sshCmdPopHide(0);
    pop.querySelector('[data-a="analyze"]').onclick = () => sshCmdAnalyzeShow(cmdText, pop, anchor);
    pop.querySelector('[data-a="paste"]').onclick = () => { sshCmdSend(m, false); sshCmdPopHide(0); };
    pop.querySelector('[data-a="run"]').onclick = () => { sshCmdSend(m, true); sshCmdPopHide(0); };
    pop.querySelector('[data-a="edit"]').onclick = () => { sshCmdPopHide(0); openSshCmdEditor(m); };
    sshCmdPopClamp(pop, anchor);
  }
  document.addEventListener("mousedown", e => {
    if (!sshCmdPop) return;
    if (e.target.closest && (e.target.closest(".ssh-cmd-pop") || e.target.closest(".ssh-cmd"))) return;
    sshCmdPopHide(0);
  }, true);

  function renderSshCmds() {
    sshCmdPopHide(0);
    const box = $("sshCmds");
    if (!box) return;
    const list = sshCmdsLoad();
    if (!list.length) {
      box.innerHTML = '<div class="ph">还没有常用命令。点上方 <b>+</b> 添加（如 df -h、docker ps），点击即可在当前 SSH 终端执行。</div>';
      return;
    }
    box.innerHTML = "";
    list.forEach(m => {
      const item = document.createElement("div");
      item.className = "ssh-item ssh-cmd";
      item.innerHTML =
        '<div class="ssh-main">' +
          '<i class="bi bi-terminal"></i>' +
          '<div class="ssh-meta">' +
            '<div class="ssh-name">' + esc(m.name || m.cmd) + '</div>' +
            (m.name ? '<div class="ssh-sub">' + esc(m.cmd) + '</div>' : '') +
          '</div>' +
        '</div>' +
        '<div class="ssh-acts">' +
          '<button data-act="paste" title="仅粘贴到终端，不执行"><i class="bi bi-clipboard"></i></button>' +
          '<button data-act="edit" title="编辑"><i class="bi bi-pencil-square"></i></button>' +
          '<button data-act="del" title="删除"><i class="bi bi-trash"></i></button>' +
        '</div>';
      item.onmouseenter = () => sshCmdPopShow(m, item);
      item.onmouseleave = () => sshCmdPopHide(150);
      item.querySelector(".ssh-main").onclick = () => sshCmdSend(m, true);   // 点击 = 发送并执行
      item.querySelector('[data-act="paste"]').onclick = e => { e.stopPropagation(); sshCmdSend(m, false); };
      item.querySelector('[data-act="edit"]').onclick = e => { e.stopPropagation(); openSshCmdEditor(m); };
      item.querySelector('[data-act="del"]').onclick = async e => {
        e.stopPropagation();
        const ok = await uiConfirm("删除常用命令", "确定删除「" + (m.name || m.cmd) + "」吗？", "删除", true);
        if (!ok) return;
        sshCmdsSave(sshCmdsLoad().filter(x => x.id !== m.id));
        renderSshCmds();
        toast("已删除常用命令", "ok");
      };
      box.appendChild(item);
    });
  }
  function openSshCmdEditor(item) {
    const isEdit = !!(item && item.id);
    const ov = $("modalOverlay");
    ov.innerHTML =
      '<div class="ssh-modal">' +
        '<div class="ssh-modal-head"><i class="bi bi-terminal"></i><span>' + (isEdit ? "编辑常用命令" : "新建常用命令") + '</span>' +
          '<button class="ssh-modal-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="ssh-form">' +
          row("名称", '<input class="ssh-in" id="sshCmdName" spellcheck="false" placeholder="可选，默认显示命令本身" value="' + escAttr(item && item.name || "") + '">') +
          '<div class="ssh-row"><span class="ssh-lb">命令</span>' +
            '<textarea class="ssh-in ssh-key" id="sshCmdText" spellcheck="false" placeholder="如：df -h">' + esc(item && item.cmd || "") + '</textarea></div>' +
        '</div>' +
        '<div class="ssh-tip"><i class="bi bi-info-circle"></i> 命令保存在本机浏览器；点击列表中的命令会在当前打开的 SSH 终端里执行。</div>' +
        '<div class="ssh-modal-acts"><span class="ssh-sp"></span>' +
          '<button class="g-btn outline" id="sshCmdCancel">取消</button>' +
          '<button class="g-btn" id="sshCmdSave"><i class="bi bi-check-lg"></i> ' + (isEdit ? "保存" : "添加") + '</button></div>' +
      '</div>';
    ov.classList.add("show");
    const close = () => { ov.classList.remove("show"); ov.innerHTML = ""; };
    ov.querySelector(".ssh-modal-x").onclick = close;
    ov.querySelector("#sshCmdCancel").onclick = close;
    ov.querySelector("#sshCmdSave").onclick = () => {
      const cmdText = ov.querySelector("#sshCmdText").value.replace(/\r?\n/g, " ").trim();
      if (!cmdText) { toast("请填写命令", "warn"); return; }
      const name = ov.querySelector("#sshCmdName").value.trim();
      const list = sshCmdsLoad();
      if (isEdit) {
        const it = list.find(x => x.id === item.id);
        if (it) { it.name = name; it.cmd = cmdText; }
      } else {
        list.push({ id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), name: name, cmd: cmdText });
      }
      sshCmdsSave(list);
      close();
      renderSshCmds();
      toast(isEdit ? "已保存常用命令" : "已添加常用命令", "ok");
    };
  }

  // 暴露给其它模块（如 44_ 终端 AI 助手的命令卡片「加入常用」按钮）：
  // 添加一条常用命令，已存在相同命令时去重不重复添加，返回 { added: bool }
  window.sshCmdsAdd = function (name, cmdText) {
    const c = String(cmdText || "").replace(/\r?\n/g, " ").trim();
    if (!c) return null;
    const list = sshCmdsLoad();
    const added = !list.some(x => x.cmd === c);
    if (added) {
      list.push({ id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), name: String(name || "").trim(), cmd: c });
      sshCmdsSave(list);
    }
    renderSshCmds();
    return { added: added };
  };

  /* ---------- 多连接并排分屏：把已打开的多个 SSH 终端放进不同编辑组 ----------
     复用 00_preamble 的动态分组机制（groupLayout / renderTabsAll / activate）：
     每个 SSH 终端占一个独立组，按 right（左右并排）或 down（上下堆叠）排列；
     终端自带 ResizeObserver 会在组尺寸变化后自动 fit 并同步后端 PTY 大小。 */
  function sshTileTerminals(dir) {
    const list = tabs.filter(t => t && t.isSshTerm && t.sshSid && SESS[t.sshSid] && SESS[t.sshSid].alive);
    if (list.length < 2) { toast("请先打开至少 2 个 SSH 终端（可点连接项的「新开会话」在同一服务器上多开，或「复制连接」连另一台），再一键并排分屏", "info"); return; }
    const maxG = tabs.reduce((m, t) => Math.max(m, t.group), -1);
    let gid = maxG + 1;
    const sshGroups = list.map(t => (t.group = gid++));
    // 保留其它（非 SSH 终端）标签原有的分组，SSH 组放在最前
    const otherGroups = [...new Set(tabs.filter(t => !list.includes(t)).map(t => t.group))].sort((a, b) => a - b);
    const rows = dir === "down" ? sshGroups.map(g => [g]) : [sshGroups];
    if (otherGroups.length) rows.push(otherGroups);
    groupLayout = rows;
    builtGroupKey = "\u0000tile";                 // 强制 rebuildGroups 按新布局重排
    renderTabsAll();
    list.forEach(t => activate(t));               // 逐个激活：每组各自显示对应终端
    sshSyncOpenMarks();
    toast("已并排显示 " + list.length + " 个 SSH 终端", "ok");
  }
  /* 合并回单个终端组（把所有已连接的 SSH 终端放回同一组） */
  function sshUntileTerminals() {
    const list = tabs.filter(t => t && t.isSshTerm && t.sshSid && SESS[t.sshSid] && SESS[t.sshSid].alive);
    if (list.length < 2) { toast("当前没有多个并排的 SSH 终端", "info"); return; }
    const g0 = list[0].group;
    list.forEach(t => { t.group = g0; });
    builtGroupKey = "\u0000until";                // layoutRows 会自动丢弃空组
    renderTabsAll();
    activate(list[0]);
    sshSyncOpenMarks();
    toast("已合并回单个终端组", "ok");
  }

  /* ---------------- 初始化 ---------------- */
  (function init() {
    const mk = $("sshNew"); if (mk) mk.onclick = () => openSshEditor(null);
    const tile = $("sshTile");
    if (tile) tile.onclick = () => {
      if (openMenuKey === "sshTile") { closeDrop(); return; }
      closeDrop();
      renderDrop([
        { label: "左右并排所有 SSH 终端", icon: "bi-layout-split", act: () => sshTileTerminals("right") },
        { label: "上下堆叠所有 SSH 终端", icon: "bi-distribute-vertical", act: () => sshTileTerminals("down") },
        { divider: true },
        { label: "合并回单个终端组", icon: "bi-list", act: () => sshUntileTerminals() },
      ], tile, "sshTile");
    };
    const rf = $("sshRefresh"); if (rf) rf.onclick = () => loadSshConns();
    const cn = $("sshCmdNew"); if (cn) cn.onclick = () => openSshCmdEditor(null);
    renderSshCmds();
    // 界面主题切换（黑夜 / 白天）时，实时刷新已打开远程终端的配色
    new MutationObserver(() => {
      const th = sshTermTheme();
      Object.keys(SESS).forEach(sid => { const s = SESS[sid]; if (s && s.term) s.term.options.theme = th; });
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
    // 活动栏图标：点击侧栏图标时刷新列表（showPanel 由通用机制驱动）
    const act = $("actSsh");
    if (act) act.onclick = () => { if (typeof showPanel === "function") showPanel("sshconn"); loadSshConns(); };
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", () => loadSshConns());
    } else {
      setTimeout(() => loadSshConns(), 0);
    }
  })();
})();
