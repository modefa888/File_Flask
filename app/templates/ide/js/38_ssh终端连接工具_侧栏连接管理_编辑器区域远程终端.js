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

  function api(path, opts) {
    return fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, opts))
      .then(r => r.json()).catch(() => ({ error: "请求失败" }));
  }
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
      const tab0 = findTab(SSH_VIEW_PREFIX + c.id);
      const open = !!tab0;                                  // 标签存在（可能是刷新后保留的未连接占位）
      const focused = !!(tab0 && tab0.host.classList.contains("active"));   // 当前正在前台看的那个
      const online = !!(tab0 && tab0.sshSid && SESS[tab0.sshSid]);
      const connecting = !!(tab0 && tab0.sshConnecting);
      const item = document.createElement("div");
      item.className = "ssh-item" + (open ? " open" : "") + (focused ? " active" : "") +
        (connecting ? " connecting" : "");
      item.dataset.id = c.id;
      item.innerHTML =
        '<div class="ssh-main">' +
          '<i class="bi bi-hdd-network"></i>' +
          '<div class="ssh-meta">' +
            '<div class="ssh-name">' + esc(c.name) + '</div>' +
            '<div class="ssh-sub">' + esc(c.user || "root") + '@' + esc(c.host) + ':' + esc(String(c.port || 22)) +
              (c.remark ? ' · ' + esc(c.remark) : '') + '</div>' +
          '</div>' +
        '</div>' +
        '<div class="ssh-acts">' +
          (online
            ? '<button data-act="open" title="断开并关闭终端" class="ssh-stop"><i class="bi bi-stop-fill"></i></button>'
            : connecting
              ? '<button data-act="open" title="连接中…（点击查看进度）" class="ssh-connecting-btn"><i class="bi bi-arrow-repeat"></i></button>'
              : '<button data-act="open" title="' + (open ? "连接（标签已保留，当前未连接）" : "连接并打开终端") + '"><i class="bi bi-play-fill"></i></button>') +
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
        // 已连接：按钮是「停止」，断开会话并关闭对应终端标签
        const tab = tab0;
        if (!tab) return;
        if (typeof closeTab === "function") { closeTab(tab); return; }
        try { if (typeof tab.onBeforeClose === "function") tab.onBeforeClose(); } catch (e) { /* 忽略 */ }
        try { tab.host.remove(); } catch (e) { /* 忽略 */ }
        const i = tabs.indexOf(tab);
        if (i >= 0) tabs.splice(i, 1);
        renderTabsAll();
      };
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
      const t = findTab(SSH_VIEW_PREFIX + item.dataset.id);
      item.classList.toggle("open", !!t);
      item.classList.toggle("active", !!(t && t.host.classList.contains("active")));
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
      const ids = tabs.filter(t => t && t.isSshTerm && t.connId).map(t => t.connId);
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
    let ids;
    try { ids = JSON.parse(localStorage.getItem(SSH_OPEN_KEY) || "[]"); } catch (_) { return; }
    if (!Array.isArray(ids) || !ids.length) return;
    let first = null;
    ids.forEach(id => {
      const c = SSHC.conns.find(x => x && x.id === id);
      if (!c) return;
      // 单个连接数据异常不应拖垮整轮恢复
      try {
        const t = openSshPlaceholderTab(c);        // 只恢复标签，不建连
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
  function sshEnsureTab(c) {
    const path = SSH_VIEW_PREFIX + c.id;
    const exist = findTab(path);
    if (exist) return exist;
    const host = document.createElement("div");
    host.className = "cm-host ssh-host";
    // 标签名清掉控制字符（\u0000 会被浏览器画成方框），空则退回 user@host
    let tn = String(c.name == null ? "" : c.name).replace(/[\u0000-\u001f\u007f]/g, "").trim();
    if (!tn || /^ssh:/.test(tn)) tn = (c.user || "root") + "@" + (c.host || "远程主机");
    const tab = {
      path: path, name: tn, host: host,
      // 图标颜色与左侧「终端连接」活动栏图标同源（--ide-c-ssh）
      iconHtml: '<i class="bi bi-hdd-network" style="color:var(--ide-c-ssh)"></i>',
      isSshTerm: true, connId: c.id,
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
    head.st.onclick = () => { if (!tab.sshConnecting) connectSsh(c); };
    const body = document.createElement("div");
    body.className = "ssh-connecting ssh-conn-err";
    body.innerHTML =
      '<div class="ssh-conn-err-ico"><i class="bi bi-wifi-off"></i></div>' +
      '<div class="ssh-conn-t">连接 ' + esc((c.user || "root") + "@" + c.host + ":" + (c.port || 22)) + ' 失败</div>' +
      '<div class="ssh-conn-err-m">' + esc(msg || "连接失败") + '</div>' +
      '<div class="ssh-conn-err-act"><button class="g-btn ssh-retry"><i class="bi bi-arrow-clockwise"></i> 重试连接</button></div>';
    const retry = body.querySelector(".ssh-retry");
    if (retry) retry.onclick = () => { if (!tab.sshConnecting) connectSsh(c); };
    wrap.appendChild(head.bar);
    wrap.appendChild(body);
    tab.host.appendChild(wrap);
    sshConnBindClose(tab);
  }

  async function connectSsh(c) {
    const existing = findTab(SSH_VIEW_PREFIX + c.id);
    if (existing && existing.sshSid && SESS[existing.sshSid]) { activate(existing); return; }   // 已连接：聚焦
    if (existing && existing.sshConnecting) { activate(existing); return; }                    // 正在连接：聚焦进度页
    const tab = existing || sshEnsureTab(c);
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
    tab.host.innerHTML = "";                       // 清掉进度页，换成真正的终端
    buildSshTerm(tab, c, r.id, r.home, r.cwd, r.sysinfo);
    sshSessionSave();
  }

  function openSshTermTab(c, sid, home, cwd, sysinfo) {
    const path = SSH_VIEW_PREFIX + c.id;
    const host = document.createElement("div");
    host.className = "cm-host ssh-host";
    // 标签名清掉控制字符（\u0000 会被浏览器画成方框），空则退回 user@host
    let tn = String(c.name == null ? "" : c.name).replace(/[\u0000-\u001f\u007f]/g, "").trim();
    if (!tn || /^ssh:/.test(tn)) tn = (c.user || "root") + "@" + (c.host || "远程主机");
    const tab = {
      path: path, name: tn, host: host,
      // 图标颜色与左侧「终端连接」活动栏图标同源（--ide-c-ssh）
      iconHtml: '<i class="bi bi-hdd-network" style="color:var(--ide-c-ssh)"></i>',
      isSshTerm: true, connId: c.id,
      // 必须带编辑组：mountHost 按 group 找容器，缺了 host 永远挂不进编辑区（页面一片空白）
      group: (typeof curGroup === "number" && curGroup >= 0) ? curGroup : 0,
    };
    tabs.push(tab);
    renderTabsAll();
    renderSshList();    // 侧栏该项立即转为「已打开」（绿色停止按钮 + 高亮）
    buildSshTerm(tab, c, sid, home, cwd, sysinfo);
    activate(tab);
    sshSessionSave();
  }

  /* ---------- 刷新后恢复的占位标签：只显示连接信息，点击才建连 ---------- */
  function openSshPlaceholderTab(c) {
    const path = SSH_VIEW_PREFIX + c.id;
    const exist = findTab(path);
    if (exist) return exist;                        // 已存在（真实终端或占位）不重复建
    const host = document.createElement("div");
    host.className = "cm-host ssh-host";
    let tn = String(c.name == null ? "" : c.name).replace(/[\u0000-\u001f\u007f]/g, "").trim();
    if (!tn || /^ssh:/.test(tn)) tn = (c.user || "root") + "@" + (c.host || "远程主机");
    const tab = {
      path: path, name: tn, host: host,
      // 图标颜色与左侧「终端连接」活动栏图标同源（--ide-c-ssh）
      iconHtml: '<i class="bi bi-hdd-network" style="color:var(--ide-c-ssh)"></i>',
      isSshTerm: true, connId: c.id, sshPlaceholder: true,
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
      Promise.resolve(connectSsh(c)).finally(() => { tab.sshBusy = false; });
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

  function buildSshTerm(tab, c, sid, home, cwd, sysinfo) {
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
    tab.sshCopy = () => sshCopySel();
    tab.sshPasteFromClipboard = sshReadClipboard;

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
        sess.alive = false;
        setDead();                                     // 徽标转为可点击的「已断开」，点击重连
        term.write("\r\n\x1b[33m[连接已断开]\x1b[0m\r\n");
        toast((tab.name || "SSH") + " 连接已断开", "warn");
      }
    };

    function doClose() {
      sess.alive = false;                                // 主动关闭：不再触发「连接已断开」提示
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
    const cmdText = String(m.cmd || "").trim();
    if (!cmdText) return;
    const sid = activeSshSid();
    if (!sid) { toast("请先连接并打开一个 SSH 终端", "warn"); return; }
    api("/api/ssh/input", { method: "POST", body: JSON.stringify({ id: sid, data: cmdText + (exec ? "\r" : "") }) });
    const s = SESS[sid];
    try { if (s && s.term) s.term.focus(); } catch (e) { /* 忽略 */ }
    toast((exec ? "已在当前终端执行：" : "已粘贴到当前终端：") + (m.name || cmdText), "ok");
  }
  function renderSshCmds() {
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

  /* ---------------- 初始化 ---------------- */
  (function init() {
    const mk = $("sshNew"); if (mk) mk.onclick = () => openSshEditor(null);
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
