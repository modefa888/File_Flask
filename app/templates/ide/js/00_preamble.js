(function () {
  "use strict";
  /* ---------- 统一中文错误文案 ----------
     浏览器原生 fetch 异常、HTTP 状态码、Python 异常等英文技术信息一律转换为
     自定义中文提示；已是中文的后端自定义错误原样保留。 */
  (function () {
    if (window.__ideErrZhInstalled) return;
    window.__ideErrZhInstalled = true;
    const HTTP_ZH = {
      400: "请求参数有误，请检查填写内容后重试",
      401: "登录状态已失效或没有访问权限，请重新登录",
      403: "没有访问权限，请联系管理员",
      404: "找不到对应的资源或接口，请稍后重试",
      405: "当前操作不被服务支持",
      408: "请求超时，请稍后重试",
      413: "内容过大，请精简后重试",
      429: "请求过于频繁，请稍后再试",
      500: "服务处理出错，请稍后重试",
      502: "服务暂时不可用，请稍后重试",
      503: "服务正在维护或繁忙，请稍后重试",
      504: "服务响应超时，请稍后重试"
    };
    function ideHttpErr(status, fallback) {
      return HTTP_ZH[Number(status)] || fallback || "服务请求失败，请稍后重试";
    }
    function ideErrText(raw, fallback) {
      const dft = fallback || "操作失败，请稍后重试";
      let s = "";
      try { s = String(raw == null ? "" : (raw.message || raw.error || raw)); }
      catch (_) { s = ""; }
      s = String(s || "").trim();
      if (!s) return dft;
      const enErr = /Failed to fetch|NetworkError|Load failed|Connection refused|ECONN|ERR_|TypeError|ReferenceError|SyntaxError|AbortError|Unexpected|Internal Server Error|Bad Gateway/i;
      // 后端已给出的自定义中文错误直接展示
      if (/[\u4e00-\u9fa5]/.test(s) && !enErr.test(s)) return s;
      if (/Failed to fetch|NetworkError|Load failed|Connection refused|ECONN|ERR_CONNECTION|ERR_NAME_NOT_RESOLVED|ERR_NETWORK|ERR_PROXY|ERR_EMPTY_RESPONSE/i.test(s)) {
        return "无法连接到服务，请检查网络或确认服务已启动后重试";
      }
      if (/AbortError|aborted/i.test(s)) return "操作已取消";
      if (/timed?\s*out|Timeout/i.test(s)) return "请求超时，请稍后重试";
      if (/SSL|certificate|CERT_/i.test(s)) return "安全证书校验失败，请检查代理或网络设置";
      if (/Unexpected token|JSON|SyntaxError|parse error/i.test(s)) return "服务返回的数据格式异常，请稍后重试";
      const m = s.match(/\b(4\d{2}|5\d{2})\b/);
      if (m && HTTP_ZH[m[1]]) return HTTP_ZH[m[1]];
      return dft;
    }
    window.ideHttpErr = ideHttpErr;
    window.ideErrText = ideErrText;
  })();

  /* 单设备登录：账号在其它设备登录后，本页后续接口会返回 401 + kicked，
     统一跳回登录页并说明原因（IDE 各模块的轮询请求很多，不接管就会满屏 401）。
     同时把所有 /api/ 请求的网络层英文异常统一替换为自定义中文提示。 */
  (function () {
    if (window.__kickedGuardInstalled || typeof window.fetch !== "function") return;
    window.__kickedGuardInstalled = true;
    const _fetch = window.fetch;
    window.fetch = function (input, init) {
      let p = _fetch.apply(this, arguments);
      let isApi = false;
      try {
        const url = typeof input === "string" ? input : ((input && input.url) || "");
        isApi = url.indexOf("/api/") >= 0;
      } catch (e) { return p; }
      if (!isApi) return p;
      p = p.catch(function (e) {
        if (e && (e.name === "AbortError" || /abort/i.test(String(e.message || "")))) throw e;
        try {
          if (e && typeof e === "object" && "message" in e) {
            e.message = window.ideErrText(e, "无法连接到服务，请检查网络或确认服务已启动后重试");
          }
        } catch (_) {}
        throw e;
      });
      p.then(res => {
        if (!res || res.status !== 401) return;
        res.clone().json().then(d => {
          if (d && d.login_required) {
            const nxt = encodeURIComponent(location.pathname + location.search);
            location.href = "/login?" + (d.kicked ? "kicked=1&" : "") + "next=" + nxt;
          }
        }).catch(() => { });
      }).catch(() => { });
      return p;
    };
  })();

  /* ---------- 主线程卡顿探针（只记录，不影响交互） ----------
     反复切换标签/面板偶发卡死时，浏览器主线程被同步任务阻塞，前端自己无法在卡死瞬间
     发出请求；这里用 longtask 观测器把 >2s 的长任务连同当前标签写到 localStorage，
     下次页面正常打开时再把上次残留的记录上报到 /api/ide/diag，写进服务端日志，
     便于定位到底是哪一次切换 / 哪个标签触发了阻塞。 */
  (function initStallProbe() {
    const KEY = "ide.perf.stall";
    try {
      const raw = localStorage.getItem(KEY);
      if (raw) {
        localStorage.removeItem(KEY);
        fetch("/api/ide/diag", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind: "stall", data: raw }),
        }).catch(() => {});
      }
    } catch (_) {}
    try {
      new PerformanceObserver(list => {
        for (const e of list.getEntries()) {
          if (e.duration < 2000) continue;
          try {
            localStorage.setItem(KEY, JSON.stringify({
              at: Date.now(), duration: Math.round(e.duration), name: e.name,
              active: window.__ideLastActive || "", url: location.pathname + location.search,
            }));
          } catch (_) {}
        }
      }).observe({ entryTypes: ["longtask"] });
    } catch (_) {}
  })();

  /* ---------- 诊断上报（只记录现场，不影响交互） ----------
     1) jserror   ：全局捕获未处理异常 / Promise 拒绝，连同当前标签一起上报；
     2) deadclick ：点了标签或右上角 ← → 后 600ms 内激活标签没有变化（页面「点了没反应」），
                    把点击位置最上层元素 + 所有可能挡住页面的全屏 fixed 层一起上报，
                    用来区分「被透明遮罩挡住」还是「事件处理抛错」。
     上报汇总到 logs/ide_diag.log（见 routes/common/pages.py 的 /api/ide/diag）。 */
  (function initDiagReporter() {
    const sent = Object.create(null);
    let sentCount = 0;
    function desc(el) {
      if (!el) return "null";
      if (el.nodeType !== 1) return String(el.nodeName || "text");
      let s = el.tagName.toLowerCase();
      if (el.id) s += "#" + el.id;
      const c = (typeof el.className === "string" ? el.className : "").trim();
      if (c) s += "." + c.split(/\s+/).slice(0, 4).join(".");
      return s.slice(0, 120);
    }
    function send(kind, obj) {
      try {
        // 点击失效类事件同时交给全局看门狗（99_）：连续失败时自动恢复界面响应
        if ((kind === "deadclick" || kind === "blocked") &&
            typeof window.__ideWatchdogAlert === "function") {
          window.__ideWatchdogAlert(kind, obj);
        }
      } catch (_) {}
      try {
        if (sentCount >= 12) return;
        const raw = JSON.stringify(Object.assign({ kind: kind }, obj || {})).slice(0, 1800);
        const key = kind + "|" + raw.slice(0, 80);
        if (sent[key]) return;
        sent[key] = 1; sentCount++;
        fetch("/api/ide/diag", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind: kind, data: raw }), keepalive: true,
        }).catch(() => {});
      } catch (_) {}
    }
    window.__ideDiag = send;
    window.__ideDiagError = function (where, err) {
      send("jserror", {
        where: String(where || "").slice(0, 60),
        msg: String((err && err.message) || err || "").slice(0, 240),
        stack: err && err.stack ? String(err.stack).split("\n").slice(0, 5).join(" | ").slice(0, 900) : "",
        active: window.__ideLastActive || "",
      });
    };
    window.addEventListener("error", function (e) {
      const err = e && e.error;
      send("jserror", {
        where: ((e && e.filename) || "").split("/").pop() + ":" + ((e && e.lineno) || 0) + ":" + ((e && e.colno) || 0),
        msg: String((e && e.message) || (err && err.message) || "error").slice(0, 240),
        stack: err && err.stack ? String(err.stack).split("\n").slice(0, 5).join(" | ").slice(0, 900) : "",
        active: window.__ideLastActive || "",
        restoring: !!window.__ideRestoringSession,
      });
    }, true);
    window.addEventListener("unhandledrejection", function (e) {
      const r = e && e.reason;
      send("jserror", {
        where: "unhandledrejection",
        msg: String((r && r.message) || r || "").slice(0, 240),
        stack: r && r.stack ? String(r.stack).split("\n").slice(0, 5).join(" | ").slice(0, 900) : "",
        active: window.__ideLastActive || "",
      });
    });
    /* 全屏 fixed 层盘点：命中「覆盖大部分视口 + pointer-events 不为 none」的可见元素 */
    function overlays() {
      const out = [], vw = innerWidth * innerHeight;
      if (!vw) return out;
      let all;
      try { all = document.querySelectorAll("body *"); } catch (_) { return out; }
      for (let i = 0; i < all.length && out.length < 6; i++) {
        const n = all[i];
        let cs;
        try { cs = getComputedStyle(n); } catch (_) { continue; }
        if (cs.position !== "fixed" || cs.display === "none" || cs.visibility === "hidden" ||
            cs.pointerEvents === "none" || parseFloat(cs.opacity || "1") < 0.05) continue;
        const r = n.getBoundingClientRect();
        if (r.width * r.height < vw * 0.6) continue;
        out.push(desc(n) + " z=" + cs.zIndex + " pe=" + cs.pointerEvents);
      }
      return out;
    }
    let down = null;
    document.addEventListener("pointerdown", function (e) {
      try {
        if (down && down.timer) { try { clearTimeout(down.timer); } catch (_) {} }
        const t = e.target;
        const hit = t && t.closest ? t.closest(".tab, #tbNavBack, #tbNavFwd") : null;
        if (hit) {
          down = { x: e.clientX, y: e.clientY, kind: hit.id || "tab", cls: desc(hit),
                   seq: window.__ideNavSeq || 0 };
          // pointerdown 后浏览器应派发 click；500ms 内连 click 都没收到 → 事件被吞了
          // （按下瞬间节点被替换 / 拖拽态卡住 / 指针捕获被别的元素占着），单独上报
          const rec = down;
          rec.timer = setTimeout(function () {
            if (down !== rec) return;
            send("noclick", {
              on: rec.cls, x: Math.round(rec.x), y: Math.round(rec.y),
              top: desc(document.elementFromPoint(rec.x, rec.y)),
              active: window.__ideLastActive || "",
            });
          }, 500);
          return;
        }
        down = null;
        // 事件目标不是标签/箭头，但点击坐标恰好落在某个标签或箭头矩形内 →
        // 说明点击被别的元素（通常是透明遮罩层）截走了，立即上报现场
        const x = e.clientX, y = e.clientY;
        const cands = document.querySelectorAll(".tab, #tbNavBack, #tbNavFwd");
        for (let i = 0; i < cands.length; i++) {
          const r = cands[i].getBoundingClientRect();
          if (x >= r.left && x <= r.right && y >= r.top && y <= r.bottom) {
            send("blocked", {
              hit: desc(t), expected: desc(cands[i]), x: Math.round(x), y: Math.round(y),
              overlays: overlays(),
              active: window.__ideLastActive || "",
              restoring: !!window.__ideRestoringSession,
            });
            break;
          }
        }
      } catch (_) { down = null; }
    }, true);
    document.addEventListener("click", function (e) {
      const d = down; down = null;
      if (!d) return;
      if (d.timer) { try { clearTimeout(d.timer); } catch (_) {} }
      try { if (e.target && e.target.closest && e.target.closest(".t-close")) return; } catch (_) {}
      const checkDead = function (attempt) {
        if ((window.__ideNavSeq || 0) !== d.seq) return;   // 激活标签变了 → 正常
        // 点击目标还在切换冷却队列里（慢设备上冷却可达数百毫秒）：再等一轮，别误报
        if (window.__ideSwitchPending && (attempt || 0) < 3) {
          setTimeout(function () { checkDead((attempt || 0) + 1); }, 700);
          return;
        }
        const top = document.elementFromPoint(d.x, d.y);
        send("deadclick", {
          touched: d.cls, x: Math.round(d.x), y: Math.round(d.y),
          top: desc(top),
          overlays: overlays(),
          active: window.__ideLastActive || "",
          tabs: document.querySelectorAll(".tab").length,
          navBackDisabled: !!($("tbNavBack") && $("tbNavBack").disabled),
          navFwdDisabled: !!($("tbNavFwd") && $("tbNavFwd").disabled),
          restoring: !!window.__ideRestoringSession,
        });
      };
      setTimeout(function () { checkDead(0); }, 600);
    }, true);
  })();

  /* 组装编辑器左侧 gutters：自动并入「代码折叠」列。
     背景：requirements.txt / package.json / 可运行文件等模块会用自己的 setOption("gutters", …)
     整份覆盖 gutters；若这里不带上折叠列，行号旁的折叠三角会整列消失。
     折叠列是否出现取决于该标签的 foldGutter 选项（大文件时为 false，不显示）。 */
  window.ideGutters = function (cm, list) {
    const base = (list || []).filter(g => g !== "CodeMirror-foldgutter");
    const fold = cm && cm.getOption && cm.getOption("foldGutter") ? ["CodeMirror-foldgutter"] : [];
    return fold.concat(base);
  };
  const BASE = "/static/vendor/codemirror/mode/";
  /* ---------- 路径混淆 + 本地持久化 ----------
     1) 用 ?path=<明文> 打开 IDE 后，把明文 URL 立即替换成 ?id=<混淆token>，地址栏不再暴露路径；
     2) 明文路径写入 localStorage，下次访问 /ide 不带参数时自动恢复上次的文件夹。
     混淆方式：字符 code 加 XOR 偏移 + Base64。纯前端、无密钥，仅用于视觉遮挡。 */
  const LAST_PATH_KEY = "ide_last_path";
  const PATH_OBFUS_KEY = 0x5f;
  function obfuscatePath(raw) {
    try {
      const s = String(raw || "").replace(/\/+$/, "");
      if (!s) return "";
      const bytes = new Uint8Array(s.length);
      for (let i = 0; i < s.length; i++) { bytes[i] = (s.charCodeAt(i) ^ PATH_OBFUS_KEY) & 0xff; }
      return btoa(String.fromCharCode.apply(null, Array.from(bytes)));
    } catch (e) { return ""; }
  }
  function deobfuscatePath(id) {
    try {
      const bytes = Uint8Array.from(atob(String(id || "")), c => c.charCodeAt(0));
      let s = "";
      for (let i = 0; i < bytes.length; i++) { s += String.fromCharCode(bytes[i] ^ PATH_OBFUS_KEY); }
      return s.replace(/\/+$/, "");
    } catch (e) { return ""; }
  }
  // 工作区根目录：?path 优先，其次 localStorage（不带参数访问时自动恢复上次项目）；
  // 去掉尾部斜杠，否则文件树会拼出 "a//b" 这种路径，与搜索/新建等入口的标准路径对不上，
  // 同一个文件会被当成两个文件重复打开
  // ?file=<绝对路径>：启动后自动打开指定文件（首页预览「用编辑器打开」用）。
  // 必须在下面 history.replaceState 把 URL 换成 ?id= 之前读出来。
  const INITIAL_FILE = (new URLSearchParams(location.search).get("file") || "").trim();
  const ROOT = (() => {
    let raw = (new URLSearchParams(location.search).get("path") || "").trim();
    if (!raw) {
      try { raw = localStorage.getItem(LAST_PATH_KEY) || ""; } catch (e) {}
    }
    return raw.length > 1 ? raw.replace(/\/+$/, "") : raw;
  })();
  // 打开 IDE 后：把路径持久化到 localStorage，并把 URL 替换成 ?id=<token>（不显示明文路径）
  if (ROOT) {
    try { localStorage.setItem(LAST_PATH_KEY, ROOT); } catch (e) {}
    try {
      const tok = obfuscatePath(ROOT);
      if (tok) history.replaceState(null, "", "/ide?id=" + encodeURIComponent(tok));
    } catch (e) {}
  }

  const $ = (id) => document.getElementById(id);
  const explorerPanel = $("explorerPanel");
  const welcome = $("welcome");
  /* 宿主动作 → 插件事件总线的广播入口。
     编辑器切换标签、打开/关闭文件都会广播，插件可用 IDE.events.on(...) 订阅。
     用 try 包裹：插件系统（20_）未加载 / 出错时不影响编辑区本身。 */
  function ideEmit(name, data) {
    try {
      if (typeof window !== "undefined" && window.IDE && window.IDE.events &&
          typeof window.IDE.events.emit === "function") {
        window.IDE.events.emit(name, data || {});
      }
    } catch (_) {}
  }
  // 欢迎页（空编辑器占位）里的常用操作：点击即触发对应动作。
  // 目标函数均为同 IIFE 内的函数声明（整段 <script> 解析时已提升），点击时调用安全。
  if (welcome) {
    welcome.addEventListener("click", (e) => {
      const el = e.target.closest("[data-act]");
      if (!el || !welcome.contains(el)) return;
      const act = el.dataset.act;
      if (act === "quickOpen" && typeof quickOpen === "function") quickOpen("");
      else if (act === "searchContent" && typeof openGrepSearch === "function") openGrepSearch();
      else if (act === "gotoLine" && typeof gotoLine === "function") gotoLine();
      else if (act === "newFile" && typeof newInRoot === "function") newInRoot(false);
      else if (act === "save" && typeof saveTab === "function") { if (active) saveTab(active); else toast("请先打开一个文件", "warn"); }
      else if (act === "run" && typeof runCurrentFile === "function") runCurrentFile();
      else if (act === "terminal" && typeof toggleBottom === "function") toggleBottom(undefined, "terminal");
      else if (act === "shortcuts" && typeof showShortcuts === "function") showShortcuts();
      else if (act === "recentClear") {
        try { localStorage.setItem("ide.recentFiles", "[]"); } catch (_) {}
        renderWelcomeExtra();
      }
    });
    // 最近打开的文件 / 扩展命令入口（委托到 welcome 容器，内容每次重绘不用重绑）
    welcome.addEventListener("click", (e) => {
      const rc = e.target.closest("[data-recent]");
      if (rc && welcome.contains(rc)) {
        const p = rc.dataset.recent;
        if (p && typeof openFile === "function") openFile(p, baseName(p));
        return;
      }
      const cb = e.target.closest("[data-cmd]");
      if (cb && welcome.contains(cb)) {
        if (window.IDE && typeof window.IDE.executeCommand === "function") window.IDE.executeCommand(cb.dataset.cmd);
        return;
      }
      const pp = e.target.closest("[data-panel]");
      if (pp && welcome.contains(pp)) {
        if (typeof showPanel === "function" && panels && panels[pp.dataset.panel]) showPanel(pp.dataset.panel);
      }
    });
  }

  /* ---------- 欢迎页扩展区块：最近打开 + 扩展（插件）入口 ----------
     无打开标签时欢迎页不只是快捷键列表：
     - 「最近打开」读 localStorage ide.recentFiles（openFile 维护），点击直接打开；
     - 「扩展入口」列已启用插件及其注册的命令（点命令执行）与侧栏面板（点打开面板）。
     渲染时机：启动、打开/关闭标签、插件激活/停用。 */
  let _wcRenderSeq = 0;
  function renderWelcomeExtra() {
    const box = $("welcomeExtra");
    if (!box) return;
    const seq = ++_wcRenderSeq;
    // ---- 最近打开（同步读 localStorage，先渲染）----
    let recents = [];
    try { recents = JSON.parse(localStorage.getItem("ide.recentFiles") || "[]"); } catch (_) { recents = []; }
    recents = Array.isArray(recents) ? recents.filter(r => r && r.path).slice(0, 8) : [];
    let html = "";
    if (recents.length) {
      html += '<div class="wc-sec">' +
        '<div class="wc-sec-head"><span class="wc-sec-title">最近打开</span>' +
          '<button class="wc-sec-act" data-act="recentClear" title="清空最近打开记录">清空</button></div>' +
        '<div class="wc-recent-list">' +
        recents.map(r => {
          const dir = dirName(r.path);
          return '<button class="wc-recent-row" data-recent="' + esc(r.path) + '" title="' + esc(r.path) + '">' +
            '<span class="wc-recent-ic">' + iconFor(r.name || baseName(r.path), false) + '</span>' +
            '<span class="wc-recent-name">' + esc(r.name || baseName(r.path)) + '</span>' +
            '<span class="wc-recent-path">' + esc(dir) + '</span>' +
            '</button>';
        }).join("") +
        '</div></div>';
    }
    // ---- 扩展入口（异步拉插件列表，带竞态防护：期间重渲染则丢弃本次结果）----
    box.innerHTML = html;
    if (window.IDE && typeof IDE.api === "object" && IDE.api.get) {
      IDE.api.get("/api/plugins").then(list => {
        if (seq !== _wcRenderSeq) return;                 // 已有更新一次的渲染，丢弃本次
        const plugs = (list || []).filter(p => p.enabled);
        if (!plugs.length) { if (!html) box.innerHTML = ""; return; }
        let ph = '<div class="wc-sec">' +
          '<div class="wc-sec-head"><span class="wc-sec-title">扩展入口</span>' +
            '<span class="wc-sec-act wc-sec-hint">' + plugs.length + ' 个已启用</span></div>' +
          '<div class="wc-plug-list">';
        plugs.forEach(p => {
          const cmds = (typeof IDE.getCommands === "function") ? IDE.getCommands(p.id).slice(0, 4) : [];
          const extra = Math.max(0, ((IDE.getCommands ? IDE.getCommands(p.id).length : 0)) - cmds.length);
          const chips = cmds.map(c =>
            '<button class="wc-cmd-chip" data-cmd="' + esc(c.id) + '" title="执行命令：' + esc(c.title) + '">' +
            esc(c.title.replace(/^Demo:\s*/, "")) + '</button>').join("");
          const panelChip = (p.contributes && Array.isArray(p.contributes.panels) && p.contributes.panels[0])
            ? '<button class="wc-cmd-chip wc-cmd-panel" data-panel="' + esc(p.contributes.panels[0].id) + '" title="打开侧栏面板：' + esc(p.contributes.panels[0].title || p.contributes.panels[0].id) + '">' +
              '<i class="bi bi-layout-sidebar-inset"></i> ' + esc(p.contributes.panels[0].title || "面板") + '</button>'
            : "";
          ph += '<div class="wc-plug-row">' +
            '<span class="wc-plug-ic"><i class="bi ' + esc(_plIconFor(p) || "bi-puzzle") + '"></i></span>' +
            '<span class="wc-plug-name">' + esc(p.name || p.id) + '</span>' +
            '<span class="wc-plug-cmds">' + panelChip + chips +
            (extra > 0 ? '<span class="wc-plug-more" title="更多命令在命令面板 Ctrl+Shift+P">+' + extra + '</span>' : "") +
            '</span></div>';
        });
        ph += '</div></div>';
        box.innerHTML = html + ph;
      }).catch(() => {});
    }
  }
  // 插件图标（renderWelcomeExtra 在 00_ 中，无法直接访问 20_ 的 _plIcons，走 window.IDE 上的公开映射）
  function _plIconFor(p) {
    if (!p) return "";
    if (typeof p.icon === "string" && p.icon) return p.icon;
    if (p.contributes && Array.isArray(p.contributes.panels) && p.contributes.panels[0] && p.contributes.panels[0].icon) {
      return p.contributes.panels[0].icon;
    }
    return "";
  }
  // 分屏：动态多组。tab.group 为组 id（递增不复用），组按 id 升序横向排列，空组自动消失
  const edGroups = $("edGroups");
  let curGroup = 0;                  // 焦点所在组：新打开的文件进入该组
  let groupBundles = new Map();      // gid -> { el, tabbar, wrap }
  const groupActive = new Map();     // gid -> 该组当前显示的标签
  let builtGroupKey = "\u0000init";

  // 打开的标签页
  const tabs = [];         // {path, name, host, cm, original, dirty}
  let active = null;
  let openSeq = 0;         // 打开文件序号：异步加载完成后对比，防止快速连点时旧请求抢焦点

  /* ---------- 工具 ---------- */
  function toast(msg, type) {
    const t = $("toast");
    t.textContent = msg;
    t.className = "ide-toast show " + (type || "");
    setTimeout(() => { t.className = "ide-toast " + (type || ""); }, 2200);
  }
  function esc(s) { s = s == null ? "" : String(s); return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"); }
  function getExt(name) { const i = name.lastIndexOf("."); return i >= 0 ? name.substring(i + 1).toLowerCase() : ""; }
  function baseName(p) { p = String(p == null ? "" : p); return p.split("/").pop() || p; }
  function dirName(p) { const i = p.lastIndexOf("/"); return i > 0 ? p.substring(0, i) : (i === 0 ? "/" : p); }

  /* ---------- 文件树 ---------- */
  // 全局设置 JSON（localStorage "ide.settings"）通用读写：所有开关型设置统一收口，永久保存
  function ideSettingGet(k, def) {
    try { const s = JSON.parse(localStorage.getItem("ide.settings") || "{}"); return (s && s[k] !== undefined) ? s[k] : def; } catch (_) { return def; }
  }
  function ideSettingSet(k, v) {
    try {
      const s = JSON.parse(localStorage.getItem("ide.settings") || "{}");
      s[k] = v; localStorage.setItem("ide.settings", JSON.stringify(s));
    } catch (_) { }
  }
  // 是否使用浅色（白色背景）主题：由「设置 → 外观 → 界面主题」写入 localStorage
  // 统一走设置页的判定（支持「跟随系统」）；设置页模块尚未加载完成时退回原始值
  function ideThemeLight() { return (typeof ideIsLight === "function") ? ideIsLight() : ideSettingGet("theme", "dark") === "light"; }
  /* ---------- 会话持久化：侧边栏面板 + 底部面板 + 打开的文件标签 ---------- */
  function sessionSavePanel(name) {
    if (!ideSettingGet("restoreSession", true)) return;
    try { localStorage.setItem("ide.session.panel", name); } catch (_) {}
  }
  // 底部面板（输出 / 终端 / 运行日志）：记录显隐状态与当前标签，刷新后原样恢复
  function sessionSaveBottom() {
    if (!ideSettingGet("restoreSession", true)) return;
    try {
      const p = $("bottomPanel");
      const tab = document.querySelector(".bp-tab[data-pane].active");
      localStorage.setItem("ide.session.bottom", JSON.stringify({
        show: !!(p && p.classList.contains("show")),
        pane: (typeof bottomPane === "string" ? bottomPane : (tab ? tab.dataset.pane : "output")) || "output",
      }));
    } catch (_) {}
  }
  // 只有「真实的源码文件标签」和「设置页」才值得恢复：
  // 跳过 diff 视图 / 打开更改汇总 / 文件比较等内部标签（它们的 path 是带 \u0001 的内部 key，用 openFile 去读必然报错）。
  function sessionIsRestorable(t) {
    if (!t || !t.path) return false;
    if (t.pluginView) return false;   // 插件自定义视图：不参与会话恢复（由插件激活时自行打开）
    if (t.isSshTerm) return false;    // SSH 终端：刷新后连接已断开，恢复出来只是空壳
    if (t.diff || t.allDiff) return false;
    if (t.path.indexOf("\u0001") >= 0) return false;   // 内部 key：差异 / 比较视图
    return true;
  }
  // 上次会话的完整标签顺序：必须在「恢复开始之前」就读出来。
  // 恢复途中每 openFile / activate 一次都会调用 sessionSaveTabs，如果那时才读，
  // 拿到的只是「已恢复的这一小撮标签」——晚一步建标签的插件 / 工具视图不在里面，
  // 于是每刷新一次，它们就漂到末尾一次（用户看到的「标签自己移动」）。
  const SESSION_ORDER_SNAP = (() => {
    try {
      const raw = JSON.parse(localStorage.getItem("ide.session.tabOrder") || "[]");
      return Array.isArray(raw) ? raw : [];
    } catch (_) { return []; }
  })();
  /* 有上次的标签要恢复：在恢复真正开始之前（首屏与资源管理器初始化期间）先别让欢迎页闪出来，
     否则刷新时是「欢迎页 → 标签栏」两次整屏切换。恢复结束 / 兜底超时后自动放开。 */
  window.__ideRestorePending = (() => {
    try {
      if (!ideSettingGet("restoreSession", true)) return false;
      return !!String(localStorage.getItem("ide.session.tabs") || "").trim();
    } catch (_) { return false; }
  })();
  if (window.__ideRestorePending) {
    setTimeout(() => {   // 兜底：恢复流程异常中断时不能把欢迎页永久藏住
      if (!window.__ideRestorePending) return;
      window.__ideRestorePending = false;
      try { if (typeof rebuildGroups === "function") rebuildGroups(); } catch (_) {}
    }, 12000);
  }
  function sessionSaveTabs() {
    if (!ideSettingGet("restoreSession", true)) return;
    // 恢复途中不落盘：此时 tabs 只有一部分，写进去会把完整快照改成残缺快照，
    // 连下次刷新要用的顺序 / 激活标签都会被破坏
    if (window.__ideRestoringSession) return;
    try {
      const list = tabs.filter(sessionIsRestorable).map(t => {
        const o = { path: t.path, name: t.name, group: t.group };
        if (t.isSettings) {
          o.isSettings = true;
          try { o.settingsSec = localStorage.getItem("ide.session.settingsSec") || ""; } catch (_) {}
        }
        if (t.isDownloads && typeof window.dlCurrentView === "function") o.view = window.dlCurrentView();
        if (t.isTunnelWeb) o.webUrl = t.tnlWebUrl || "";   // 内网穿透网页面板：记住上次打开的网址
        return o;
      });
      localStorage.setItem("ide.session.tabs", JSON.stringify(list));
      // 完整标签顺序（含不参与内容恢复的插件视图，如「扩展自定义插件」）：
      // 这些视图由各自模块稍后重建，恢复时要靠它插回原位，否则每次刷新位置都会漂。
      // name 是给「没有 path 的虚拟标签」兜底匹配用的（见 tabOrderKeyOf）
      localStorage.setItem("ide.session.tabOrder",
        JSON.stringify(tabs.map(t => ({ path: t.path || "", pluginId: t.pluginViewId || "", name: t.name || "" }))));
      localStorage.setItem("ide.session.activeTab", (active && sessionIsRestorable(active)) ? active.path : "");
    } catch (_) {}
  }
  // 快速反复切换标签时把快照落盘合并成一次，避免每次 activate 都同步写三大块 localStorage
  let _sessionSaveTimer = null;
  function scheduleSessionSaveTabs() {
    if (_sessionSaveTimer) return;
    _sessionSaveTimer = setTimeout(() => { _sessionSaveTimer = null; sessionSaveTabs(); }, 60);
  }
  window.addEventListener("beforeunload", () => { if (_sessionSaveTimer) { clearTimeout(_sessionSaveTimer); _sessionSaveTimer = null; sessionSaveTabs(); } });
  // 会话恢复完成信号：SSH 等「刷新后不自动连接」的模块必须等它结束后再恢复自己的标签，
  // 否则会抢在文件标签之前拿到 active（刷新后焦点莫名跳到远程终端）。
  function markSessionRestored() {
    window.__ideSessionRestored = true;
    try { document.dispatchEvent(new CustomEvent("ide:session-restored")); } catch (_) {}
  }
  async function sessionRestore() {
    if (!ideSettingGet("restoreSession", true)) {
      window.__ideRestorePending = false;
      try { rebuildGroups(); } catch (_) {}
      ideEmit("sessionRestored"); markSessionRestored(); return;
    }
    window.__ideRestorePending = false;   // 真正开始恢复：改由 __ideRestoringSession 控制标签栏行为
    window.__ideRestoringSession = true;
    // 兜底：某个恢复步骤卡住（接口不返回等）时，不能永久禁止标签落盘
    setTimeout(() => { window.__ideRestoringSession = false; }, 15000);
    try {
      const panel = localStorage.getItem("ide.session.panel");
      // 「终端连接」是工具面板，刷新后自动弹出来很打扰（连接本身也已断开），直接忽略。
      if (panel && panel !== "sshconn" && typeof showPanel === "function") showPanel(panel);
      // 侧栏开合状态：上次收起的就保持收起（showPanel 只负责内容加载，不强制展开侧栏）
      if (typeof window.sidebarRestoreCollapsed === "function") window.sidebarRestoreCollapsed();
      if (panel === "search" && typeof window.sessionRestoreSearch === "function") window.sessionRestoreSearch();
      // 数据库连接面板：连接列表是懒加载的（点侧栏图标才拉取），会话恢复时要主动补一次，否则刷新后左栏空白
      if (panel === "dbconn" && typeof loadDbConns === "function") loadDbConns();
      // 定时任务面板：同样懒加载，恢复会话时补一次并启动自动刷新
      if (panel === "cron" && typeof loadCron === "function") loadCron().then(cronTick);
      const raw = localStorage.getItem("ide.session.tabs");
      const list = raw ? JSON.parse(raw) : [];
      const activePath = localStorage.getItem("ide.session.activeTab") || "";
      for (const t of list) {
        if (!t || !t.path) continue;
        try {  // 单个标签恢复失败（如某视图初始化异常）不能中断循环，否则后续标签全被丢弃
        if (t.isSettings && typeof window.openSettingsTab === "function") {
          let sec = t.settingsSec || "";
          try { sec = localStorage.getItem("ide.session.settingsSec") || sec; } catch (_) {}
          window.openSettingsTab(sec);
          continue;
        }
        // 数据库连接视图（虚拟路径 \u0000db:<连接 id>）：不是真实文件，走 openFile 必然报「路径不存在」。
        // 先加载连接列表，再按 id 还原成数据库视图标签。
        if (typeof DBC_VIEW_PREFIX === "string" && t.path.indexOf(DBC_VIEW_PREFIX) === 0) {
          if (typeof loadDbConns === "function") await loadDbConns();
          const dbcConn = (typeof dbcFind === "function") ? dbcFind(t.path.slice(DBC_VIEW_PREFIX.length)) : null;
          if (dbcConn && typeof openDbView === "function") openDbView(dbcConn);
          continue;
        }
        // API 调试视图（虚拟路径 \u0000http:<请求 id>）：集合存 localStorage，按 id 还原成请求标签
        if (typeof API_VIEW_PREFIX === "string" && t.path.indexOf(API_VIEW_PREFIX) === 0) {
          const apiReq = (typeof apiFind === "function") ? apiFind(t.path.slice(API_VIEW_PREFIX.length)) : null;
          if (apiReq && typeof apiOpen === "function") apiOpen(apiReq.id);
          continue;
        }
        // 运行环境「运行管理」大页（虚拟路径 \u0000envview）：不是真实文件，直接按原样重开
        // （筛选 / 展开项 / AI 方案面板由 12_ 的 ENV.view / ENV.ai 自己维护，这里只负责把标签建回来）
        if (t.path === "\u0000envview" && typeof envViewOpen === "function") { envViewOpen(); continue; }
        // V2Ray 代理管理大页（虚拟路径 \u0000v2ray）：直接重开（所在分区由模块自己的 localStorage 恢复）
        if (t.path === "\u0000v2ray" && typeof window.v2rayRestoreView === "function") { window.v2rayRestoreView(); continue; }
        // 定时任务管理大页（虚拟路径 \u0000cron）：不是真实文件，直接重开这个大页
        if (t.path === "\u0000cron" && typeof cronOpenView === "function") { cronOpenView(); continue; }
        // 后台任务管理面板（虚拟路径 \u0000runner）：同样直接重开
        if (t.path === "\u0000runner" && typeof openRunnerView === "function") { openRunnerView(); continue; }
        // 文件夹管理器可视化查看（虚拟路径 \u0000fm）：直接重开，当前目录由模块自己记在 localStorage
        if (t.path === "\u0000fm" && typeof openFolderManagerView === "function") { openFolderManagerView(); continue; }
        // 下载中心（虚拟路径 \u0000downloads）：直接重开，子视图（任务 / 记录 / 设置）由会话快照带上
        if (t.path === "\u0000downloads") {
          try { if (typeof window.openDownloadCenter === "function") window.openDownloadCenter(t.view); } catch (e) {}
          continue;
        }
        // 数据采集工作台（虚拟路径 \u0000scraper）：直接重开；选择器草稿由模块自己的 localStorage 恢复
        if (t.path === "\u0000scraper") {
          try { if (typeof window.openScraperWorkbench === "function") window.openScraperWorkbench(); } catch (e) {}
          continue;
        }
        // TG Bot 可视化编排工作台（虚拟路径 \u0000tgbot）：直接重开；上次选中的 Bot 由模块自己恢复。
        // keepPanel：恢复标签时不要抢侧栏面板，保留刷新前用户停在的面板（如源代码管理 / 资源管理器）。
        if (t.path === "\u0000tgbot") {
          try { if (typeof window.openTgBotWorkbench === "function") window.openTgBotWorkbench(undefined, { keepPanel: true }); } catch (e) {}
          continue;
        }
        // 内网穿透网页面板（虚拟路径 \u0000tunnel:web）：按快照里的网址重开
        if (t.path === "\u0000tunnel:web") {
          try { if (typeof window.openTunnelWebPanel === "function") window.openTunnelWebPanel(t.webUrl, true); } catch (e) {}
          continue;
        }
        // 远程文件管理器（虚拟路径 \u0000sshfm:<连接id>）：按 id 找回 SSH 连接后重开。
        // 必须 await：内部要等连接列表返回再建标签并 activate 自己，不 await 的话它会晚于
        // 下面的「恢复上次活动标签」，刷新后焦点就被远程标签抢走（当前页被切走）。
        if (typeof FM_SSHFM_PREFIX === "string" && t.path.indexOf(FM_SSHFM_PREFIX) === 0 && typeof openSshFileManagerById === "function") { await openSshFileManagerById(t.path.slice(FM_SSHFM_PREFIX.length)); continue; }
        // 远程文件查看器（虚拟路径 \u0000sshfile:<连接id>:<绝对路径>）：同样按 id 找回连接后重开（同样要 await）
        if (typeof FM_SSHFILE_PREFIX === "string" && t.path.indexOf(FM_SSHFILE_PREFIX) === 0) {
          const _fmRest = t.path.slice(FM_SSHFILE_PREFIX.length);
          const _fmI = _fmRest.indexOf(":");
          if (_fmI > 0 && typeof openSshFileRestored === "function") await openSshFileRestored(_fmRest.slice(0, _fmI), _fmRest.slice(_fmI + 1));
          continue;
        }
        // 旧版会话快照里可能存了 "ssh:<id>"（不带 \u0000 前缀的 SSH 终端假标签）：跳过不恢复
        if (/^[\u0000-\u001f]*ssh:[^/]*$/i.test(String(t.path || ""))) continue;
        if (t.path.indexOf("\u0001") >= 0) continue;
        // 其它内部虚拟视图（\u0000 前缀，如未识别的工具视图）：不是真实文件，直接跳过。
        // 否则 openFile 会去后端读一个不存在的路径，刷新后冒出「路径不存在」的错误标签
        if (t.path.indexOf("\u0000") >= 0) continue;
        // 单个文件读取挂住时不能让整个会话恢复卡死（最多等 10s 就继续下一个）
        let rTimer = null;
        await Promise.race([
          openFile(t.path, t.name, t.group || 0).catch(() => {}),
          new Promise(resolve => { rTimer = setTimeout(resolve, 10000); }),
        ]);
        if (rTimer) clearTimeout(rTimer);
        // 先把第一个恢复出来的标签显示上，避免整段恢复过程编辑区一片空白；
        // 恢复结束后会统一切到上次的活动标签（只切一次，不会逐个文件闪）
        if (!active && tabs.length) activate(tabs[tabs.length - 1]);
        } catch (_) {}  // 本条恢复失败：跳过，继续恢复下一个标签
      }
      if (activePath && activePath.indexOf("\u0001") < 0) {
        const tab = findTab(activePath);
        if (tab) activate(tab);
      }
      // 恢复途中文件标签一律「只建不激活」，快照里没有活动标签时兜底激活最后一个，
      // 否则刷新后标签都在、编辑区却是一片空白
      if (!active && tabs.length) activate(tabs[tabs.length - 1]);
      // 底部面板：恢复上次的显隐状态与当前标签（输出 / 终端 / 运行日志）
      try {
        const bp = JSON.parse(localStorage.getItem("ide.session.bottom") || "");
        if (bp && bp.show && typeof toggleBottom === "function") toggleBottom(true, bp.pane || "output");
      } catch (_) {}
    } catch (_) {}
    // 恢复阶段结束：从这里开始，标签变动才重新写回快照
    window.__ideRestoringSession = false;
    window.__ideRestorePending = false;
    // 没恢复出任何标签时把欢迎页放出来（恢复期间它是藏着的）
    try { rebuildGroups(); } catch (_) {}
    // 按上次的完整顺序把标签摆回去（文件标签已按快照重建，晚建的插件 / 工具视图要补位）
    scheduleTabOrderRestore();
    // 顺序摆好后再把当前标签滚进可视区（恢复途中滚动被屏蔽，避免标签栏来回滑）
    if (active) scrollTabIntoView(active);
    // 会话恢复结束（含失败）：依赖「标签已就位」的模块（如 API 管理面板）此时再建标签，
    // 否则它们会在文件 / V2Ray 等标签恢复之前抢先插入，刷新后标签顺序每次都不同
    ideEmit("sessionRestored");
    try { if (typeof window.__ideNavSync === "function") window.__ideNavSync(); } catch (_) {}
    markSessionRestored();
  }
  /* ---------------- 标签顺序复原 ----------------
     会话恢复只保证「文件标签」按快照顺序重建；工具 / 插件视图（V2Ray 大页、后台任务、
     扩展自定义插件、API 请求、数据库视图…）由各自模块在恢复中或恢复后才建标签，
     一律 push 到末尾 —— 刷新一次位置就漂一次。
     这里用 SESSION_ORDER_SNAP 把它们插回原位：快照里没有的标签（用户恢复后新开的）
     保持相对顺序、继续排在末尾，不会被乱动。 */
  function tabOrderKeyOf(t) {
    if (!t) return "";
    if (t.pluginViewId) return "p:" + t.pluginViewId;
    if (t.path) return "f:" + String(t.path);
    return "n:" + String(t.name || "");
  }
  function tabOrderKeyOfSaved(o) {
    if (!o) return "";
    if (o.pluginId) return "p:" + o.pluginId;
    if (o.path) return "f:" + String(o.path);
    return "n:" + String(o.name || "");
  }
  function applyTabOrder() {
    if (!SESSION_ORDER_SNAP.length || tabs.length < 2) return false;
    // 同一个 key 可能在快照里出现多次（比如同时开了两个「扩展自定义插件」视图）：
    // 按出现顺序排队，先出现的标签拿先出现的位置，不会互相抢同一个坑
    const queues = new Map();
    const nameQueues = new Map();      // 兜底：同一视图重建后 id / 路径变了，但标题没变
    SESSION_ORDER_SNAP.forEach((o, i) => {
      const k = tabOrderKeyOfSaved(o);
      if (k) {
        if (!queues.has(k)) queues.set(k, []);
        queues.get(k).push(i);
      }
      const nm = String((o && o.name) || "");
      if (nm) {
        if (!nameQueues.has(nm)) nameQueues.set(nm, []);
        nameQueues.get(nm).push(i);
      }
    });
    if (!queues.size) return false;
    const before = tabs.map(tabOrderKeyOf).join("\u0001");
    const pos = new Map(tabs.map((t, i) => [t, i]));
    const take = (m, key) => {
      const q = m.get(key);
      return (q && q.length) ? q.shift() : -1;
    };
    const rankOf = new Map();
    tabs.forEach(t => {
      let r = take(queues, tabOrderKeyOf(t));
      if (r < 0) r = take(nameQueues, String(t.name || ""));
      rankOf.set(t, r < 0 ? 1e9 : r);   // 快照里没有的：排到最后，保持相对顺序
    });
    tabs.sort((a, b) => (rankOf.get(a) - rankOf.get(b)) || (pos.get(a) - pos.get(b)));
    if (tabs.map(tabOrderKeyOf).join("\u0001") === before) return false;
    // 只把已有节点搬到新位置：整条标签栏重建会让恢复过程来回闪（用户看到的「抖动」）
    if (tabs.some(t => !t.el)) renderTabsAll();
    else syncTabOrderDom();
    // 顺序变了就把修正后的完整顺序写回快照：否则中间某个模块（如扩展面板恢复）
    // 早一步落盘的「残缺快照」会一直留到下次刷新，下次又少一排标签的位置
    try { sessionSaveTabs(); } catch (_) {}
    return true;
  }
  // 各模块建标签的时间点不一致（接口快慢不同），恢复后多补几拍；用户一动手就停，别跟人抢
  function scheduleTabOrderRestore() {
    const delays = [0, 120, 400, 900, 1600, 2600, 4000, 6000, 8000];
    let i = 0, stopped = false, timer = null;
    // 打开这段时间窗：晚到的插件 / 工具视图标签在 renderTabsAll 里立刻归位，
    // 直接出现在最终位置，而不是「先冒到末尾、再被定时器搬回去」（那就是肉眼看到的第三处抖动）
    window.__ideOrderRestoring = true;
    const stop = () => {
      stopped = true;
      window.__ideOrderRestoring = false;
      if (timer) clearTimeout(timer);
      document.removeEventListener("pointerdown", stop, true);
      document.removeEventListener("keydown", stop, true);
    };
    document.addEventListener("pointerdown", stop, true);
    document.addEventListener("keydown", stop, true);
    const tick = () => {
      if (stopped) return;
      try { applyTabOrder(); } catch (_) {}
      if (++i < delays.length) timer = setTimeout(tick, delays[i]);
      else stop();
    };
    if (delays[0] > 0) timer = setTimeout(tick, delays[0]);
    else tick();
  }
  // IDE 树中隐藏的目录：各类语言/工具的依赖与缓存目录（对任何项目生效）
  // 「显示全部」开关：开启后依赖目录（node_modules 等）也会显示，可手动展开，「全部展开」会跳过
  // 初始值从全局设置恢复（设置页 → 文件 → 显示全部；资源管理器眼睛图标与之联动）
  let showAllFiles = !!ideSettingGet("showAllFiles", false);
  let showHidden = showAllFiles;
  const TREE_IGNORE = new Set([
    "node_modules",                      // Node.js / 前端
    "__pycache__", ".venv", "venv", ".pytest_cache", ".mypy_cache",  // Python
    "vendor", "Pods",                    // PHP Composer / Go / iOS CocoaPods
    ".gradle",                           // Java / Gradle
    ".terraform",                        // Terraform
    ".git", ".svn", ".hg",               // 版本控制元数据
    ".idea", ".vscode",                  // 编辑器配置
  ]);
  // 文件 / 文件夹的中文说明：内置基础说明（JSON）+ 用户自定义说明（数据库）两层。
  //   SPECIAL_NAME_BASE   —— /static/special_hints.json 的内置基础说明（只读，随代码维护）
  //   SPECIAL_NAME_CUSTOM —— 界面上自定义的说明（存 store.db，同名覆盖基础说明）
  //   SPECIAL_NAME_HINTS  —— 两者合并后的结果，渲染文件树时直接用这个
  let SPECIAL_NAME_BASE = {};
  let SPECIAL_NAME_CUSTOM = {};
  let SPECIAL_NAME_HINTS = {};

  /* 系统 AI 模块的启用状态：设置页可单独停用某模块，停用后「后端接口 + 前端入口」都不可用。
     这里缓存一份，功能模块（SQL 的一句话生成、新建项目的 AI 生成…）据此决定入口是否显示。 */
  let SYS_AI_OFF = [];
  const SYS_AI_OFF_HOOKS = [];
  function sysAiOff(mod) { return SYS_AI_OFF.indexOf(mod) >= 0; }
  function onSysAiOffChange(fn) { SYS_AI_OFF_HOOKS.push(fn); try { fn(); } catch (e) { /* 忽略 */ } }
  window.refreshSysAiOff = async function () {
    try {
      const r = await fetch("/api/ai/config");
      const d = await r.json();
      SYS_AI_OFF = (d && d.sys && d.sys.off) || [];
    } catch (e) { SYS_AI_OFF = []; }
    SYS_AI_OFF_HOOKS.forEach(fn => { try { fn(); } catch (e) { /* 忽略 */ } });
  };
  window.sysAiOff = sysAiOff;
  window.onSysAiOffChange = onSysAiOffChange;

  async function apiFiles(path, showHidden) {
    const url = "/api/files?path=" + encodeURIComponent(path) + (showHidden ? "&hidden=1" : "");
    const r = await fetch(url);
    const d = await r.json();
    if (d.error) throw new Error(d.error);
    return d;
  }
  // 合并两层说明：自定义（数据库）优先于内置（JSON）
  function mergeNameHints() {
    SPECIAL_NAME_HINTS = Object.assign({}, SPECIAL_NAME_BASE);
    Object.keys(SPECIAL_NAME_CUSTOM).forEach((k) => {
      if (SPECIAL_NAME_CUSTOM[k]) SPECIAL_NAME_HINTS[k] = SPECIAL_NAME_CUSTOM[k];
    });
  }
  // 加载「内置基础说明（JSON）+ 自定义说明（数据库）」并合并
  async function loadSpecialHints() {
    try {
      const r = await fetch("/static/special_hints.json");
      if (r.ok) SPECIAL_NAME_BASE = await r.json();
    } catch (e) { /* 加载失败时维持空映射，即不显示说明 */ }
    try {
      const r = await fetch("/api/file_hints");
      if (r.ok) { const d = await r.json(); SPECIAL_NAME_CUSTOM = (d && d.hints) || {}; }
    } catch (e) { SPECIAL_NAME_CUSTOM = {}; }
    mergeNameHints();
  }
  // 保存一条自定义说明（hint 为空 = 删除自定义项、回落到内置基础说明）
  async function saveFileHint(name, hint) {
    const r = await fetch("/api/file_hints", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name, hint: hint }),
    });
    const d = await r.json();
    if (d.error) throw new Error(d.error);
    SPECIAL_NAME_CUSTOM = (d && d.hints) || {};
    mergeNameHints();
    refreshNameHintInTree(name);
  }
  // 就地刷新文件树里某个名称的说明（不重建整棵树）
  function refreshNameHintInTree(name) {
    explorerPanel.querySelectorAll(".tree-row").forEach((row) => {
      if (row.dataset.name !== name) return;
      const nm = row.querySelector(".nm");
      if (!nm) return;
      const text = SPECIAL_NAME_HINTS[name] || "";
      let hintEl = row.querySelector(".nm-hint");
      if (!text) { if (hintEl) hintEl.remove(); return; }
      if (!hintEl) {
        hintEl = document.createElement("span");
        hintEl.className = "nm-hint";
        nm.after(hintEl);
      }
      hintEl.textContent = text;
    });
  }
  // 右键菜单「编辑说明…」入口：自定义说明存数据库，留空则恢复内置基础说明
  async function editFileHint(name) {
    const cur = SPECIAL_NAME_CUSTOM[name] || SPECIAL_NAME_BASE[name] || "";
    const v = await uiPrompt("编辑说明：" + name, cur, "输入说明文字（留空恢复默认）");
    if (v === null) return;                       // 取消
    try {
      await saveFileHint(name, v);
      toast(v ? "已保存说明" : "已恢复默认说明", "ok");
    } catch (e) { toast("保存说明失败：" + (e.message || e), "err"); }
  }
  async function loadChildren(path, container, depth) {
    const spinner = document.createElement("div");
    spinner.className = "tree-row"; spinner.style.paddingLeft = (depth * 14 + 8) + "px";
    spinner.innerHTML = '<span class="twist"></span><span class="ic"><i class="bi bi-hourglass-split"></i></span><span class="nm">加载中…</span>';
    container.appendChild(spinner);
    try {
      const d = await apiFiles(path, showHidden);
      spinner.remove();
      // 附加项目（_strict）：后端遇到失效路径会「逐级回退到最近存在的上级目录」并照常返回 200，
      // 这里必须识别出来 —— 否则会把别的目录的内容当成该项目的（历史现象：子项目里显示主项目内容）。
      // 用响应里的 current_path_abs（回退后的实际目录）与请求路径比对即可判断是否发生了回退。
      if (container._strict && d.current_path_abs &&
          d.current_path_abs.replace(/\/+$/, "") !== String(path).replace(/\/+$/, "")) {
        throw new Error("路径不存在：" + path);
      }
      // 剔除依赖 / 环境目录（任何项目通用）：node_modules、venv、__pycache__ 等
      const items = (d.items || [])
        .filter(it => showAllFiles || !TREE_IGNORE.has(it.name))
        .sort((a, b) => (b.is_dir - a.is_dir) || a.name.localeCompare(b.name, "zh"));
      if (!items.length) {
        // 空目录：不插入任何占位行（展开后一片空白即表示空），
        // 只把该行的展开/收起三角藏起来；目录行本身照常可以点选 / 右键 / 收起。
        // 用 visibility 而非删除：保留 16px 占位，缩进对齐不受影响。
        const hostRow = container.previousElementSibling;
        const tw = hostRow && hostRow.querySelector(".twist");
        if (tw) tw.style.visibility = "hidden";
        return;
      }
      items.forEach(it => renderNode(it, container, depth + 1));
      applyGitDecorations(gitState.last);          // 新加载的节点也套用 Git 状态着色
    } catch (e) {
      spinner.remove();
      const er = document.createElement("div");
      er.className = "tree-row"; er.style.paddingLeft = (depth * 14 + 26) + "px"; er.style.color = "#c66";
      er.innerHTML = '<span class="nm">' + esc(e.message || "加载失败") + "</span>";
      container.appendChild(er);
    }
  }
  /* ---------- 树内联新建（仿 VS Code：在树里就地输入名称，取代模态框） ----------
     流程：目标目录自动展开并加载 → 在其子项最前面插入一个带输入框的临时行
     （默认名已填入并选中主名）→ Enter 确认 / Esc 取消 / 失焦确认。 */
  let treeNewRow = null;                  // 当前打开的内联新建行（同时只允许一个）
  // 关闭时打上 _cancelled：移除带焦点的输入框会触发 blur，若不标记会被当成「失焦确认」误创建
  function treeNewRowClose() {
    if (treeNewRow) { treeNewRow._cancelled = true; treeNewRow.remove(); treeNewRow = null; }
  }
  /* 取得某个目录的子容器：主项目根 / 附加项目分区根 / 普通目录行 */
  function treeKidsOf(dir) {
    if (!dir) return null;
    if (dir === ROOT) return explorerPanel.querySelector(":scope > .tree-children");
    const ws = [...explorerPanel.querySelectorAll(".tree-ws")].find(s => s.dataset.wsRoot === dir);
    if (ws) return ws.querySelector(":scope > .tree-children");
    const row = [...explorerPanel.querySelectorAll(".tree-row")].find(r => r.dataset.path === dir);
    if (!row) return null;
    const kids = row.nextElementSibling;
    return (kids && kids.classList.contains("tree-children")) ? kids : null;
  }
  // 行 / 子项的层级深度（renderNode 用 paddingLeft = depth*14+8 记录，与 treeWalkExpand 同一算法）
  const treeDepthOf = (row) => Math.round((parseFloat(row.style.paddingLeft || "8") - 8) / 14);
  /* 展开并（首次）加载目标目录，保证内联行有地方可插：与点击目录行的展开逻辑保持一致 */
  async function treeEnsureOpen(dir) {
    if (!dir || dir === ROOT) return;      // 主项目根始终展开
    const ws = [...explorerPanel.querySelectorAll(".tree-ws")].find(s => s.dataset.wsRoot === dir);
    if (ws) {
      const kids = ws.querySelector(":scope > .tree-children");
      if (!kids) return;
      if (!kids.classList.contains("open")) {
        kids.classList.add("open");
        const t = ws.querySelector(".tree-ws-head .twist i"); if (t) t.className = "bi bi-chevron-down";
        treeOpenDirs.add(dir); saveTreeOpenDirs();
      }
      if (!kids._loaded) { kids._loaded = true; await loadChildren(dir, kids, 0); }
      return;
    }
    const row = [...explorerPanel.querySelectorAll(".tree-row")].find(r => r.dataset.path === dir);
    if (!row) return;
    const kids = row.nextElementSibling;
    if (!kids || !kids.classList.contains("tree-children")) return;
    if (!kids.classList.contains("open")) {
      kids.classList.add("open");
      const t = row.querySelector(".twist i"); if (t) t.className = "bi bi-chevron-down";
      treeOpenDirs.add(dir); saveTreeOpenDirs();
    }
    if (!kids._loaded) { kids._loaded = true; await loadChildren(dir, kids, treeDepthOf(row)); }
  }
  /* 在 dir 下就地新建（isDir=true 新建文件夹），失败时把输入行放回来方便改名重试 */
  async function treeInlineCreate(dir, isDir, initialName) {
    dir = dir || ROOT;
    if (!dir) { toast("请先打开一个文件夹", "warn"); return; }
    treeNewRowClose();
    await treeEnsureOpen(dir);
    const box = treeKidsOf(dir);
    if (!box) { toast("找不到目标文件夹，请刷新资源管理器后重试", "err"); return; }
    // 子项层级：主项目根 / 附加项目分区根的子项为 1，普通目录为其行深度 + 1
    let depth = 1;
    if (dir !== ROOT && ![...explorerPanel.querySelectorAll(".tree-ws")].some(s => s.dataset.wsRoot === dir)) {
      const row = [...explorerPanel.querySelectorAll(".tree-row")].find(r => r.dataset.path === dir);
      if (row) depth = treeDepthOf(row) + 1;
    }
    const defName = initialName || (isDir ? "新建文件夹" : "新建文件.txt");
    const row = document.createElement("div");
    row.className = "tree-row tree-new";
    row.style.paddingLeft = (depth * 14 + 8) + "px";
    row.innerHTML = '<span class="twist"></span><span class="ic">' + iconFor(defName, isDir) + "</span>" +
      '<input class="tree-new-input" spellcheck="false" autocomplete="off">';
    const inp = row.querySelector(".tree-new-input");
    inp.value = defName;
    box.insertBefore(row, box.firstChild);          // 与 VS Code 一致：新项出现在同级最前面
    treeNewRow = row;
    // 输入期间抑制「后台变更自动刷新」的整树重建，否则打字打到一半整行会被刷掉
    holdTreeRefresh(60000);
    inp.addEventListener("input", () => {
      holdTreeRefresh(60000);                       // 边输入边续期，避免长时间输入时被自动刷新刷掉
      if (isDir) return;
      const ic = row.querySelector(".ic"), v = inp.value.trim();
      if (ic && v) ic.innerHTML = iconFor(v, false);   // 图标跟着扩展名实时变化（仿 VS Code）
    });
    inp.addEventListener("click", (e) => e.stopPropagation());
    inp.addEventListener("keydown", (e) => {
      e.stopPropagation();                          // 别让 F2 / Esc 等资源管理器快捷键接管
      if (e.key === "Enter") { e.preventDefault(); finish(true); }
      else if (e.key === "Escape") { e.preventDefault(); finish(false); }
    });
    inp.addEventListener("blur", () => finish(true));   // 失焦即确认（仿 VS Code）
    inp.focus();
    if (row.scrollIntoView) row.scrollIntoView({ block: "nearest" });   // 新建行可能在可视区之外
    // 默认名只选中主名，扩展名留在后面（新建文件.txt → 选中「新建文件」）
    const dot = isDir ? -1 : defName.lastIndexOf(".");
    if (dot > 0) inp.setSelectionRange(0, dot); else inp.select();
    let done = false;                               // Enter 与随后触发的 blur 只允许提交一次
    async function finish(commit) {
      if (done || row._cancelled) return;           // 已被新一轮输入 / 整树重建收走：不要提交
      done = true;
      const name = inp.value.trim();
      treeNewRowClose();
      treeQuietUntil = 0;                           // 收手后恢复正常自动刷新
      if (!commit || !name) return;
      if (/[\/\\]/.test(name)) { toast("名称不能包含 / 或 \\", "err"); return; }
      try {
        const r = await fetch("/api/files/create", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: dir, name: name, is_dir: !!isDir }),
        });
        const d = await r.json();
        if (d.error) throw new Error(d.error);
        toast("已创建：" + name, "ok");
        const newPath = d.path || (dir + "/" + name);
        treeSel = { path: newPath, name: name, isDir: !!isDir };   // 让刷新后新项呈选中态
        treeAnchor = newPath;
        await refreshTree();
        if (!isDir) openFile(newPath, name);
      } catch (e) {
        toast("创建失败：" + (e.message || e), "err");
        treeInlineCreate(dir, isDir, name);         // 失败：带着刚输入的名字放回输入行，方便改名重试
      }
    }
  }
  /* Seti 官方文件图标（microsoft/vscode theme-seti，本地化于 /static/vendor/seti/）：
     文件按官方映射渲染字形+官方配色；文件夹用 bootstrap 近似 VS Code 默认样式 */
  const _si = (cls, color) => '<i class="bi ' + cls + '" style="color:' + color + '"></i>';
  let SETI = null;
  fetch("/static/vendor/seti/seti-icons.json").then(r => r.ok ? r.json() : Promise.reject(new Error("http " + r.status))).then(j => {
    if (!j || !j.iconDefinitions) return;
    SETI = { defs: j.iconDefinitions, names: j.fileNames || {}, exts: j.fileExtensions || {},
             langs: j.languageIds || {}, fileDef: j.file || "_default" };
    // 仅当树已渲染（首屏用了兜底图标）时才重绘；启动早期 ROOT/树未就绪则跳过，
    // 否则会与 initTree 并发建树（这正是树显示两遍的根因）
    if (typeof refreshTree === "function" && typeof ROOT !== "undefined" && ROOT &&
        explorerPanel.querySelector(".tree-children")) {
      try { refreshTree(); } catch (e) {}
    }
  }).catch(() => {});
  /* 后台「所有图标 → 自定义」配置的图标规则：命中就用规则里的图标覆盖 Seti / Bootstrap 内置图标。
     {match:'ext'|'name', value, icon, color}；icon 可以是 bi-xxx，也可以是 Seti 图标键（如 _markdown）。
     文件名规则优先于扩展名规则。 */
  const CUSTOM_ICONS = { names: {}, exts: {} };
  let CUSTOM_AI = {};        // AI 生成图标：id -> 内联 SVG（只含规则用到的）
  function _customIconHtml(ov) {
    const icon = String((ov && ov.icon) || "");
    const color = (ov && ov.color) || "";
    if (!icon) return "";
    // 后台 AI 生成的图标：ai:ai_xxx（内联 SVG，随字号缩放）
    // keep=true（生成时选了「保留原色」）用 SVG 自带配色；否则没给颜色就用默认蓝，避免继承正文灰
    if (icon.indexOf("ai:") === 0) {
      const e = CUSTOM_AI[icon.slice(3)];
      if (!e || !e.svg) return "";
      const c = e.keep ? "" : (color || "#519aba");
      return '<span class="ai-ic"' + (c ? ' style="color:' + c + '"' : '') + '>' + e.svg + "</span>";
    }
    // 阿里图标库：ali:icon-xxx（字形由注入的 iconfont CSS 提供）
    if (icon.indexOf("ali:") === 0) {
      return '<i class="iconfont ' + icon.slice(4) + '"' +
        (color ? ' style="color:' + color + '"' : '') + '></i>';
    }
    if (icon.indexOf("bi-") === 0) return _si(icon, color || "#9da8ab");
    const def = SETI && SETI.defs ? SETI.defs[icon] : null;
    if (def && def.fontCharacter) {
      const code = String(def.fontCharacter).replace(/\\+/g, "");
      return '<span class="seti-ic" style="color:' + (color || def.fontColor || "#9da8ab") + '">&#x' + code + ";</span>";
    }
    return "";     // Seti 数据未就绪：先按内置图标渲染，SETI 到位后会整体重绘
  }
  fetch("/api/icons/custom").then(r => r.ok ? r.json() : Promise.reject(new Error("http " + r.status))).then(d => {
    // 阿里图标库：把后台配置的 CSS 注入页面（ali: 图标靠它显示字形）
    (d && d.iconfont || []).forEach(l => {
      if (!l || !l.url) return;
      if (document.querySelector('link[data-ali-icon="' + l.url + '"]')) return;
      const lk = document.createElement("link");
      lk.rel = "stylesheet";
      lk.href = l.url;
      lk.setAttribute("data-ali-icon", l.url);
      document.head.appendChild(lk);
    });
    CUSTOM_AI = (d && d.ai) || {};   // AI 图标的 SVG 内容（只下发规则引用到的）
    (d && d.rules || []).forEach(r => {
      if (!r || !r.value || !r.icon) return;
      if (r.match === "name") CUSTOM_ICONS.names[r.value] = r;
      else CUSTOM_ICONS.exts[r.value] = r;
    });
    // 规则到位：文件树 / 标签栏重绘一次（首屏可能已经用内置图标画过了）
    if (typeof refreshTree === "function" && typeof ROOT !== "undefined" && ROOT &&
        explorerPanel.querySelector(".tree-children")) {
      try { refreshTree(); } catch (e) {}
    }
    if (typeof renderTabsAll === "function" && typeof tabs !== "undefined" && tabs.length) {
      try { renderTabsAll(); } catch (e) {}
    }
  }).catch(() => {});
  const SETI_LANG = {   // 常见扩展名 → 语言 ID（vs-seti 主题按 languageId 映射）
    py: "python", pyw: "python", ipy: "python",
    js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "javascript",
    ts: "typescript", tsx: "typescript",
    html: "html", htm: "html", css: "css", scss: "scss", sass: "sass", less: "less",
    json: "json", md: "markdown", markdown: "markdown",
    yml: "yaml", yaml: "yaml", sh: "shellscript", bash: "shellscript", zsh: "shellscript",
    xml: "xml", xsl: "xml",
    gitignore: "ignore", gitattributes: "ignore", gitmodules: "ignore", dockerignore: "ignore",
    // ↓ 补齐语言图标：seti 的 languageIds 收录了这些语言，但本表此前只列了上面 14 种，
    // 于是 .go/.rs/.java 等只能在 iconFor 里落到「通用灰色文件」兜底（表现为「没有图标」）。
    // 映射值必须是 seti-icons.json 的 languageIds 里真实存在的键，否则查不到图标。
    go: "go",
    mod: "go", sum: "go",
    rs: "rust",
    java: "java", jar: "java",
    php: "php", phtml: "php",
    rb: "ruby", rake: "ruby", gemspec: "ruby", erb: "erb",
    c: "c", h: "c",
    cpp: "cpp", cc: "cpp", cxx: "cpp", hpp: "cpp", hh: "cpp", inl: "cpp",
    cs: "csharp", csx: "csharp",
    kt: "kotlin", kts: "kotlin",
    swift: "swift",
    lua: "lua",
    r: "r",
    dart: "dart",
    vue: "vue",
    ex: "elixir", exs: "elixir",
    hs: "haskell", lhs: "haskell",
    jl: "julia",
    pl: "perl", pm: "perl",
    tf: "terraform", tfvars: "terraform",
    gradle: "gradle",
    groovy: "groovy", gvy: "groovy",
    clj: "clojure", cljs: "clojure", cljc: "clojure", edn: "clojure",
    elm: "elm",
    fs: "fsharp", fsx: "fsharp", fsi: "fsharp",
    m: "objective-c", mm: "objective-cpp",
    ml: "ocaml", mli: "ocaml",
    bat: "bat", cmd: "bat",
    ps1: "powershell", psm1: "powershell", psd1: "powershell",
    tex: "latex", ltx: "latex", sty: "latex", cls: "latex", bib: "latex",
    properties: "properties", dotenv: "dotenv",
    styl: "stylus", pcss: "postcss",
    handlebars: "handlebars", hbs: "handlebars",
    njk: "nunjucks", mustache: "mustache",
  };
  // 表格类扩展名 → 官方图标别名：.et/.ett（WPS）等 SETI 未收录，复用 xls/csv 的官方表格图标
  const SHEET_ICON_ALIAS = {
    et: "xls", ett: "xls", xlsx: "xls", xlsm: "xls", xltx: "xls", xltm: "xls", xlsb: "xls", ods: "xls",
    tsv: "csv",
  };
  // 文件名 → 图标键：Go 项目里 go.mod / go.sum 等没有独立语言 ID（seti 的 fileNames 也未收录），
  // 统一借用 languageIds.go 的 _go2 图标，与 .go 文件保持同一视觉
  const SETI_NAME_ALIAS = {
    "go.mod": "_go2", "go.sum": "_go2", "go.work": "_go2", "go.work.sum": "_go2",
  };
  function iconFor(name, isDir) {
    if (isDir) return _si("bi-folder2", "#c09553");
    const lower = name.toLowerCase();
    const ext = getExt(lower);
    // 后台「所有图标 → 自定义」配置的规则优先（文件名 > 扩展名）
    const _ov = CUSTOM_ICONS.names[lower] || CUSTOM_ICONS.exts[ext];
    if (_ov) {
      const _h = _customIconHtml(_ov);
      if (_h) return _h;
    }
    const setiExt = SHEET_ICON_ALIAS[ext] || ext;   // 表格格式统一取官方表格图标
    if (SETI) {
      let def = SETI.defs[SETI.names[lower]] || SETI.defs[SETI_NAME_ALIAS[lower]] || SETI.defs[SETI.exts[setiExt]];
      if (!def && SETI_LANG[ext]) def = SETI.defs[SETI.langs[SETI_LANG[ext]]];
      if (def && def.fontCharacter) {
        const code = String(def.fontCharacter).replace(/\\+/g, "");
        return '<span class="seti-ic" style="color:' + (def.fontColor || "#9da8ab") + '">&#x' + code + ";</span>";
      }
    }
    // bootstrap 兜底（映射未加载或未命中时）
    if (lower.startsWith("dockerfile")) return _si("bi-file-earmark-code", "#438eec");
    if (ext === "spec") return _si("bi-gear", "#a074c4");
    const map = {
      py:    ["bi-filetype-py", "#519aba"],
      // Go：bootstrap-icons v1.10.5 没有 filetype-go，用代码文档图标 + Go 官方色兜底
      // （正常渲染由上面的 SETI 分支负责，这里只覆盖图标数据尚未加载完的首屏瞬间）
      go:    ["bi-file-earmark-code", "#00add8"],
      mod:   ["bi-file-earmark-code", "#00add8"], sum: ["bi-file-earmark-code", "#00add8"],
      // Go：bootstrap-icons v1.10.5 没有 filetype-go，用代码文档图标 + Go 官方色兜底
      // （正常渲染由上面的 SETI 分支负责，这里只覆盖图标数据尚未加载完的首屏瞬间）
      go:    ["bi-file-earmark-code", "#00add8"],
      mod:   ["bi-file-earmark-code", "#00add8"], sum: ["bi-file-earmark-code", "#00add8"],
      html:  ["bi-filetype-html", "#e37933"], htm: ["bi-filetype-html", "#e37933"],
      css:   ["bi-filetype-css", "#519aba"], scss: ["bi-filetype-css", "#e37933"], less: ["bi-filetype-css", "#519aba"],
      js:    ["bi-filetype-js", "#cbcb41"], mjs: ["bi-filetype-js", "#cbcb41"], cjs: ["bi-filetype-js", "#cbcb41"],
      jsx:   ["bi-filetype-js", "#519aba"], ts: ["bi-filetype-js", "#519aba"], tsx: ["bi-filetype-js", "#519aba"],
      json:  ["bi-filetype-json", "#cbcb41"],
      md:    ["bi-filetype-md", "#519aba"], markdown: ["bi-filetype-md", "#519aba"],
      yml:   ["bi-filetype-yml", "#a074c4"], yaml: ["bi-filetype-yml", "#a074c4"],
      txt:   ["bi-file-earmark-text", "#6d8086"], log: ["bi-file-text", "#6d8086"], lrc: ["bi-file-text", "#6d8086"],
      ini:   ["bi-gear", "#6d8086"], cfg: ["bi-gear", "#6d8086"], conf: ["bi-gear", "#6d8086"],
      env:   ["bi-gear", "#6d8086"], toml: ["bi-gear", "#6d8086"],
      sh:    ["bi-terminal", "#4ec9b0"], bash: ["bi-terminal", "#4ec9b0"], zsh: ["bi-terminal", "#4ec9b0"],
      bat:   ["bi-terminal", "#4ec9b0"], cmd: ["bi-terminal", "#4ec9b0"], ps1: ["bi-terminal", "#4ec9b0"],
      sql:   ["bi-database", "#519aba"],
      // SQLite 数据库文件（与后端 _SQLITE_EXTS 一致）：seti 主题未收录这些扩展名，
      // 这里不显式指定就会落到默认的通用文件图标
      db:    ["bi-database", "#519aba"], sqlite: ["bi-database", "#519aba"],
      sqlite3: ["bi-database", "#519aba"], db3: ["bi-database", "#519aba"],
      xls:   ["bi-file-earmark-spreadsheet", "#8dc149"], xlsx: ["bi-file-earmark-spreadsheet", "#8dc149"],
      xlsm:  ["bi-file-earmark-spreadsheet", "#8dc149"], xlsb: ["bi-file-earmark-spreadsheet", "#8dc149"],
      et:    ["bi-file-earmark-spreadsheet", "#8dc149"], ett: ["bi-file-earmark-spreadsheet", "#8dc149"],
      ods:   ["bi-file-earmark-spreadsheet", "#8dc149"],
      csv:   ["bi-file-earmark-spreadsheet", "#8dc149"], tsv: ["bi-file-earmark-spreadsheet", "#8dc149"],
      png:   ["bi-image", "#a074c4"], jpg: ["bi-image", "#a074c4"], jpeg: ["bi-image", "#a074c4"],
      gif:   ["bi-image", "#a074c4"], svg: ["bi-image", "#a074c4"], webp: ["bi-image", "#a074c4"],
      bmp:   ["bi-image", "#a074c4"], ico: ["bi-image", "#a074c4"],
      mp4:   ["bi-film", "#dd7e2e"], webm: ["bi-film", "#dd7e2e"], mkv: ["bi-film", "#dd7e2e"],
      avi:   ["bi-film", "#dd7e2e"], mov: ["bi-film", "#dd7e2e"],
      mp3:   ["bi-music-note", "#519aba"], wav: ["bi-music-note", "#519aba"], flac: ["bi-music-note", "#519aba"],
      aac:   ["bi-music-note", "#519aba"], m4a: ["bi-music-note", "#519aba"], ogg: ["bi-music-note", "#519aba"],
      // 播放列表（HLS m3u8 / m3u）：文本格式，用「播放」图标 + 视频橙区分于普通文本
      m3u:   ["bi-file-earmark-play", "#dd7e2e"], m3u8: ["bi-file-earmark-play", "#dd7e2e"],
      zip:   ["bi-file-earmark-zip", "#b5895f"], tar: ["bi-file-earmark-zip", "#b5895f"],
      gz:    ["bi-file-earmark-zip", "#b5895f"], rar: ["bi-file-earmark-zip", "#b5895f"], "7z": ["bi-file-earmark-zip", "#b5895f"],
    };
    const hit = map[ext];
    if (hit) return _si(hit[0], hit[1]);
    if (name.startsWith(".")) return _si("bi-file-earmark", "#6d8086");   // 其它隐藏文件
    return _si("bi-file-earmark", "#8a8a8a");
  }
  /* ---------- .gitignore 规则引擎（文件树中被忽略的条目灰色显示） ---------- */
  let giRules = null;                              // null=未加载；[]=无 .gitignore 或为空
  function giGlobRe(pat) {
    let p = pat, pre = "", post = "";
    if (p.startsWith("**/")) { pre = "(?:[^/]*/)*"; p = p.slice(3); }
    if (p.endsWith("/**")) { post = "(?:/.*)?"; p = p.slice(0, -3); }
    p = p.replace(/\/\*\*\//g, "/(?:[^/]*/)*");    // a/**/b
    let re = "";
    for (const c of p) {
      if (c === "*") re += "[^/]*";
      else if (c === "?") re += "[^/]";
      else re += c.replace(/[.+^${}()|[\]\\]/g, "\\$&");
    }
    return new RegExp("^" + pre + re + post + "$");
  }
  function parseGitignoreFull(text) {
    const rules = [];
    String(text || "").split("\n").forEach(raw => {
      let s = raw.replace(/\r$/, "").trim();
      if (!s || s.startsWith("#")) return;
      let negated = false;
      if (s.startsWith("!")) { negated = true; s = s.slice(1); }
      let dirOnly = false;
      if (s.endsWith("/")) { dirOnly = true; s = s.slice(0, -1); }
      if (!s) return;
      const anchored = s.includes("/");            // 含 / 的模式锚定到根，否则匹配任意层级的同名
      if (s.startsWith("/")) s = s.slice(1);
      if (!s) return;
      rules.push({ negated, dirOnly, anchored, re: giGlobRe(s) });
    });
    return rules;
  }
  function giMatchOne(rule, rel, isDir) {
    if (rule.dirOnly && !isDir) return false;      // 目录规则只作用于目录（文件经由祖先目录被忽略）
    return rule.re.test(rule.anchored ? rel : rel.substring(rel.lastIndexOf("/") + 1));
  }
  function isGitIgnored(rel, isDir) {              // rel：相对 ROOT 的路径
    if (!giRules || !giRules.length || !rel) return false;
    const segs = rel.split("/");
    let ignored = false, prefix = "";
    for (let i = 0; i < segs.length; i++) {        // 逐段下溯：祖先目录被忽略 → 子项同样忽略
      prefix = prefix ? prefix + "/" + segs[i] : segs[i];
      for (const r of giRules) {
        if (giMatchOne(r, prefix, i < segs.length - 1 ? true : isDir)) ignored = !r.negated;
      }
    }
    return ignored;
  }
  function loadGitignoreRules() {                  // 读取根 .gitignore 并重算树中灰色状态
    return loadFileText(ROOT + "/.gitignore", ".gitignore")
      .then(d => { giRules = parseGitignoreFull(d.text); })
      .catch(() => { giRules = []; })
      .then(() => applyGiDecorations());
  }
  function applyGiDecorations() {                  // 对已渲染的树行重算灰色状态（无需重新拉目录）
    if (!giRules) return;
    document.querySelectorAll(".tree-row").forEach(r => {
      const full = r.dataset.path;
      if (!full) return;
      const isDir = r.dataset.isdir === "1";
      const dim = (isDir && TREE_IGNORE.has(r.dataset.name)) ||
        isGitIgnored(full.startsWith(ROOT + "/") ? full.slice(ROOT.length + 1) : full, isDir);
      r.classList.toggle("tree-ignored", dim);
    });
  }

  // ---------- 资源管理器多选支持（Shift 范围选择 / Ctrl 点选累加） ----------
  let treeAnchor = null;          // 范围选择的锚点行路径（普通点击 / Ctrl 点击更新，Shift 点击沿用）
  // 文件树展开状态持久化：记住展开的目录路径（含附加项目分区根），
  // 刷新页面后逐层恢复之前的展开状态。存入 ide.settings 的 treeOpenDirs。
  let treeOpenDirs = (() => {
    const v = ideSettingGet("treeOpenDirs", []);
    return new Set(Array.isArray(v) ? v.filter(x => typeof x === "string" && x) : []);
  })();
  function saveTreeOpenDirs() {
    let arr = [...treeOpenDirs];
    if (arr.length > 800) arr = arr.slice(-800);   // 防止长期使用无限增长
    ideSettingSet("treeOpenDirs", arr);
  }
  function visibleTreeRows() {    // 当前可见（所有祖先目录均已展开）的树行，按 DOM 顺序
    return [...explorerPanel.querySelectorAll(".tree-row")].filter(r => {
      let p = r.parentElement;
      while (p && p !== explorerPanel) {
        if (p.classList.contains("tree-children") && !p.classList.contains("open")) return false;
        p = p.parentElement;
      }
      return true;
    });
  }
  function setTreeSelFromRow(r) { // 让 treeSel 指向某行（供 F2 / Delete / Ctrl+C 等快捷键使用）
    if (r) treeSel = { path: r.dataset.path, name: r.dataset.name, isDir: r.dataset.isdir === "1" };
  }
  // 编辑区全部关闭（只剩欢迎页）时清掉文件树高亮：没有打开任何文件，左侧不该还有一行亮着
  function clearTreeSelHighlight() {
    treeSel = null;
    treeAnchor = null;
    explorerPanel.querySelectorAll(".tree-row.selected").forEach((r) => {
      r.classList.remove("selected");
      try { r.blur(); } catch (_) {}   // 顺带清掉 :focus 的内描边，避免亮色残留
    });
  }
  function treeSelectedItems() {  // 当前选中的树行（按 DOM 顺序）：供「添加到 AI 对话」等批量操作使用
    return [...explorerPanel.querySelectorAll(".tree-row.selected")]
      .map(r => ({ path: r.dataset.path, name: r.dataset.name, isDir: r.dataset.isdir === "1" }));
  }

  function renderNode(it, container, depth) {
    const full = (it.path && it.path.startsWith("/")) ? it.path : container._base + "/" + it.name;
    const row = document.createElement("div");
    row.className = "tree-row";
    row.tabIndex = -1;                       // 可聚焦：F2 / Delete / Ctrl+Enter 等快捷键作用于选中项
    row.style.paddingLeft = (depth * 14 + 8) + "px";
    row.dataset.path = full;
    row.dataset.name = it.name;
    row.dataset.isdir = it.is_dir ? "1" : "0";
    // 依赖目录弱化显示，可手动展开（仅「全部展开」会跳过）；.gitignore 命中的条目同样灰色
    const isIgnored = (it.is_dir && TREE_IGNORE.has(it.name)) ||
      (giRules && giRules.length && isGitIgnored(full.startsWith(ROOT + "/") ? full.slice(ROOT.length + 1) : full, !!it.is_dir));
    if (isIgnored) row.classList.add("tree-ignored");
    const twist = it.is_dir ? '<span class="twist"><i class="bi bi-chevron-right"></i></span>' : '<span class="twist"></span>';
    const hint = SPECIAL_NAME_HINTS[it.name] ? '<span class="nm-hint">' + esc(SPECIAL_NAME_HINTS[it.name]) + '</span>' : "";
    row.innerHTML = twist + '<span class="ic">' + iconFor(it.name, it.is_dir) + '</span><span class="nm">' + esc(it.name) + '</span>' + hint;
    container.appendChild(row);

    const kids = document.createElement("div");
    kids.className = "tree-children"; kids._base = full; kids._loaded = false;
    container.appendChild(kids);

    row.addEventListener("click", (e) => {
      e.stopPropagation();
      const allSel = () => [...explorerPanel.querySelectorAll(".tree-row.selected")];
      const focusRow = () => { try { row.focus({ preventScroll: true }); } catch (_) { row.focus(); } };

      // Shift+点击：从「锚点」到当前行做范围选择（不打开文件 / 不展开目录）
      if (e.shiftKey && treeAnchor) {
        const vis = visibleTreeRows();
        const iA = vis.findIndex(r => r.dataset.path === treeAnchor);
        const iB = vis.findIndex(r => r.dataset.path === full);
        if (iA >= 0 && iB >= 0) {
          allSel().forEach(r => r.classList.remove("selected"));
          const [s, t] = iA < iB ? [iA, iB] : [iB, iA];
          for (let i = s; i <= t; i++) vis[i].classList.add("selected");
          setTreeSelFromRow(row);
          focusRow();
          return;
        }
      }

      // Ctrl / Cmd+点击：切换当前行的选中状态（累加多选，不打开文件 / 不展开目录）
      if (e.ctrlKey || e.metaKey) {
        const nowSel = row.classList.toggle("selected");
        treeAnchor = full;
        setTreeSelFromRow(nowSel ? row : (allSel().slice(-1)[0] || row));
        focusRow();
        return;
      }

      // 普通点击：清空其它选中，只选中当前行（保持原有「打开文件 / 展开目录」行为）
      allSel().forEach(r => r.classList.remove("selected"));
      row.classList.add("selected");
      treeAnchor = full;
      // 记录选中项并让其可聚焦：这样 F2 / Delete / Ctrl+Enter / Ctrl+C 等按键才作用于资源管理器
      setTreeSelFromRow(row);
      focusRow();
      if (it.is_dir) {
        const willOpen = !kids.classList.contains("open");
        kids.classList.toggle("open", willOpen);
        row.querySelector(".twist i").className = "bi " + (willOpen ? "bi-chevron-down" : "bi-chevron-right");
        if (willOpen) {
          treeOpenDirs.add(full);                       // 展开状态持久化
          if (!kids._loaded) { kids._loaded = true; loadChildren(full, kids, depth); }
        } else {
          treeOpenDirs.delete(full);
        }
        saveTreeOpenDirs();
      } else {
        openFile(full, it.name);
      }
    });
    row.addEventListener("contextmenu", (e) => {
      e.preventDefault(); e.stopPropagation();
      // 右键：若该行不在多选集合里，则先把它变成唯一选中项（与 VS Code 一致，避免批量操作误伤其它选中项）
      if (!row.classList.contains("selected")) {
        explorerPanel.querySelectorAll(".tree-row.selected").forEach(r => r.classList.remove("selected"));
        row.classList.add("selected");
        treeAnchor = full;
        setTreeSelFromRow(row);
        try { row.focus({ preventScroll: true }); } catch (_) { row.focus(); }
      }
      showCtxMenu(e.clientX, e.clientY, full, it.name, it.is_dir);
    });
  }

  /* ---------- 全部展开 / 全部折叠 ---------- */
  // 递归展开：目录未加载过则先异步加载再继续深入
  async function treeWalkExpand(container) {
    const rows = [...container.children].filter(el =>
      el.classList.contains("tree-row") && el.dataset.isdir === "1");
    for (const row of rows) {
      if (TREE_IGNORE.has(row.dataset.name)) continue;   // 依赖目录不参与全部展开
      const kids = row.nextElementSibling;
      if (!kids || !kids.classList.contains("tree-children")) continue;
      const twist = row.querySelector(".twist i");
      if (twist) twist.className = "bi bi-chevron-down";
      kids.classList.add("open");
      const depth = (parseFloat(row.style.paddingLeft) - 8) / 14;
      if (!kids._loaded) { kids._loaded = true; await loadChildren(kids._base, kids, depth); }
      await treeWalkExpand(kids);
    }
  }
  async function treeExpandAll() {
    const root = ROOT && explorerPanel.querySelector(".tree-children");
    if (root) await treeWalkExpand(root).catch(e => toast("展开失败：" + (e.message || e), "err"));
    syncTreeOpenDirsFromDom();   // 展开状态持久化
    syncTreeToggleBtn();
  }
  function treeCollapseAll() {
    explorerPanel.querySelectorAll(".tree-children.open").forEach(k => {
      const row = k.previousElementSibling;
      // 根容器（前一个兄弟不是 tree-row）保持展开，否则整棵树会被隐藏
      if (!row || !row.classList.contains("tree-row")) return;
      k.classList.remove("open");
      const t = row.querySelector(".twist i");
      if (t) t.className = "bi bi-chevron-right";
    });
    syncTreeOpenDirsFromDom();   // 折叠状态持久化
    syncTreeToggleBtn();
  }
  /* 从当前 DOM 收集展开中的目录路径并持久化（全部展开 / 全部折叠后调用） */
  function syncTreeOpenDirsFromDom() {
    treeOpenDirs = new Set();
    explorerPanel.querySelectorAll(".tree-children.open").forEach(k => {
      // 根容器（前一个兄弟不是 tree-row，主项目根 / 未加载分区）不计入
      if (k._base && k.previousElementSibling && k.previousElementSibling.classList.contains("tree-row")) treeOpenDirs.add(k._base);
    });
    saveTreeOpenDirs();
  }
  /* 树上是否有展开着的子目录（根容器不算）——用于切换按钮状态 */
  function treeHasOpenDirs() {
    const open = explorerPanel.querySelectorAll(".tree-children.open");
    for (const k of open) {
      const row = k.previousElementSibling;
      if (row && row.classList.contains("tree-row")) return true;
    }
    return false;
  }
  function syncTreeToggleBtn() {
    const btn = $("sideTreeToggle");
    const anyOpen = treeHasOpenDirs();
    btn.querySelector("i").className = anyOpen ? "bi bi-arrows-collapse" : "bi bi-arrows-expand";
    btn.title = anyOpen ? "全部折叠" : "全部展开";
  }

  /* ---------- 抑制「后台变更自动刷新」的整树重建（配合 19_ 的轮询） ----------
     本端已经在 DOM 里精确增删过节点时（如删除文件），再整树重建只会打断展开状态、
     造成"文件列表自己折叠"的观感；调用后一段时间内只更新轮询签名基线、不重建。 */
  let treeQuietUntil = 0;
  function holdTreeRefresh(ms) { treeQuietUntil = Date.now() + (ms || 6000); }

  /* ---------- 刷新资源管理器：重建目录树并恢复刷新前展开的目录 ----------
     同时保留：选中项（自动刷新时不打断用户当前操作）与滚动位置
     注意：全项目「唯一」的 refreshTree 实现在这里；其它文件不要再声明同名函数，
           否则会静默覆盖它（同一 IIFE 内后声明者生效），自动刷新就会把整棵树折叠。 */
  async function refreshTree() {
    if (!ROOT) return;
    treeNewRowClose();                 // 重建会连带删掉内联新建行，先主动收掉（避免其失焦后误提交）
    const openBases = new Set();
    explorerPanel.querySelectorAll(".tree-children.open").forEach(k => { if (k._base) openBases.add(k._base); });
    const prevScroll = explorerPanel.scrollTop;
    const prevSelPath = treeSel ? treeSel.path : "";
    treeSel = null;
    treeAnchor = null;
    explorerPanel.innerHTML = "";
    const root = document.createElement("div");
    root.className = "tree-children open"; root._base = ROOT; root._loaded = true;
    explorerPanel.appendChild(root);
    try {
      await loadChildren(ROOT, root, 0);
      // 恢复刷新前处于展开状态的目录（逐层异步加载，与单击展开行为一致）
      const restore = async (container) => {
        for (const kids of container.children) {
          if (!kids.classList || !kids.classList.contains("tree-children")) continue;
          const row = kids.previousElementSibling;
          if (!row || !row.classList.contains("tree-row")) continue;
          if (kids._base && openBases.has(kids._base)) {
            kids.classList.add("open");
            const t = row.querySelector(".twist i");
            if (t) t.className = "bi bi-chevron-down";
            if (!kids._loaded) {
              kids._loaded = true;
              const pad = parseFloat(row.style.paddingLeft);
              const depth = isNaN(pad) ? 0 : (pad - 8) / 14;
              await loadChildren(kids._base, kids, depth);
            }
            await restore(kids);
          }
        }
      };
      await restore(root);
      renderExtraRoots(openBases);            // 附加项目分区一并重建（openBases 已记录其展开态）
      // 恢复选中项与滚动位置
      if (prevSelPath) {
        const row = [...explorerPanel.querySelectorAll(".tree-row")].find(r => r.dataset.path === prevSelPath);
        if (row) {
          row.classList.add("selected");
          treeSel = { path: prevSelPath, name: row.dataset.name, isDir: row.dataset.isdir === "1" };
          treeAnchor = prevSelPath;
        }
      }
      explorerPanel.scrollTop = prevScroll;
    } catch (e) { toast("刷新失败：" + (e.message || e), "err"); }
    syncTreeToggleBtn();
  }
  $("sideRefresh").onclick = () => refreshTree();

  /* ---------- 资源管理器空白处 / 项目根标题行右键菜单（仿 VS Code 工作区菜单） ----------
     树节点的右键菜单在 renderNode 里（showCtxMenu）；这里补上「空白区域」与项目根标题行，
     两者都以整个工作区根目录为操作对象。 */
  explorerPanel.addEventListener("contextmenu", (e) => {
    if (!ROOT) return;
    if (e.target.closest && e.target.closest(".tree-row")) return;   // 行内右键由各行的处理器负责
    e.preventDefault();
    showTreeBgMenu(e.clientX, e.clientY, ROOT, null);
  });
  {
    const sr = $("sideRoot");
    if (sr) sr.addEventListener("contextmenu", (e) => {
      if (!ROOT) return;
      e.preventDefault();
      showTreeBgMenu(e.clientX, e.clientY, ROOT, null);
    });
  }

  /* ---------- 拖拽文件到资源管理器：直接上传到松开位置的目录 ----------
     落在目录行 → 上传到该目录；落在文件行 → 其父目录；空白区域 → 项目根。
     简单检查：非法文件名 / 超过 25MB / 空文件会被跳过并提示；同名不覆盖（后端自动加 -1 序号）。
     只处理普通文件（dataTransfer.files），拖入整个文件夹时不展开递归上传。 */
  {
    const FILE_NAME_FORBIDDEN = /[<>:"|?*\\/]/;
    let dropDir = null;
    const dirOfRow = (row) => {
      if (!row || !row.dataset || !row.dataset.path) return ROOT;
      if (row.dataset.isdir === "1") return row.dataset.path;   // 目录行 → 该目录
      const p = row.dataset.path, i = p.lastIndexOf("/");
       // 文件行 → 其父目录
      return i > 0 ? p.slice(0, i) : ROOT;
    };
    const clearHl = () => {
      explorerPanel.querySelectorAll(".tree-drop").forEach(r => r.classList.remove("tree-drop"));
      explorerPanel.classList.remove("tree-dropping");
    };
    explorerPanel.addEventListener("dragover", (e) => {
      if (!ROOT || ![...(e.dataTransfer && e.dataTransfer.types || [])].includes("Files")) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
      clearHl();
      const row = e.target.closest && e.target.closest(".tree-row");
      if (row) { dropDir = dirOfRow(row); row.classList.add("tree-drop"); }
      else { dropDir = ROOT; explorerPanel.classList.add("tree-dropping"); }
    });
    explorerPanel.addEventListener("dragleave", (e) => {
      if (!explorerPanel.contains(e.relatedTarget)) clearHl();
    });
    explorerPanel.addEventListener("drop", (e) => {
      const files = [...(e.dataTransfer && e.dataTransfer.files || [])];
      if (!ROOT || !files.length) return;
      e.preventDefault();
      clearHl();
      const dir = dropDir || ROOT;
      dropDir = null;
      uploadDroppedFiles(files, dir);
    });
    async function uploadDroppedFiles(fileList, dir) {
      const ok = [], reasons = [];
      for (const f of fileList) {
        if (f.size > 25 * 1024 * 1024) { reasons.push(f.name + "：超过 25MB"); continue; }
        if (!f.size) { reasons.push(f.name + "：空文件"); continue; }
        if (FILE_NAME_FORBIDDEN.test(f.name)) { reasons.push(f.name + "：文件名含非法字符"); continue; }
        ok.push(f);
      }
      if (!ok.length) { toast("没有可上传的文件：" + reasons.join("；"), "err"); return; }
      // 上传前的二次确认：展示目标目录与待上传文件的基础信息（名称 / 大小 / 类型）
      const upRows = ok.map(f => {
        const ext = getExt(f.name);
        return '<tr><td class="di-k"><i class="bi bi-file-earmark"></i></td>' +
          '<td class="di-v">' + esc(f.name) + "</td>" +
          '<td class="di-v di-sz">' + (f.size ? (f.size / 1024 >= 1 ? (f.size / 1024).toFixed(1) + " KB" : f.size + " B") : "—") + "</td>" +
          '<td class="di-v">' + (ext ? "文件（" + esc(ext) + "）" : "文件") + "</td></tr>";
      }).join("");
      const upInfo =
        '<div class="del-info">' +
        '<div class="di-sum">上传到目录：<b>' + esc(baseName(dir) || dir) + "</b>（" + esc(dir) + "）</div>" +
        '<table class="di-tbl">' + upRows + "</table>" +
        (reasons.length ? '<div class="di-note">以下文件将被跳过：' + esc(reasons.join("；")) + "</div>" : "") +
        "</div>";
      const confirmed = await uiModal({
        title: "确认上传", icon: "bi-cloud-upload",
        html: '<div class="m-msg">确定上传这 ' + ok.length + " 个文件吗？</div>" + upInfo,
        okText: "上传", danger: false,
      });
      if (!confirmed) { toast("已取消上传", "info"); return; }
      const fd = new FormData();
      fd.append("dir", dir);
      ok.forEach(f => fd.append("files", f));
      toast("正在上传 " + ok.length + " 个文件到 " + baseName(dir) + " …");
      try {
        const r = await fetch("/api/files/upload", { method: "POST", body: fd });
        const d = await r.json();
        if (!r.ok || d.error) throw new Error(d.error || ("HTTP " + r.status));
        const skips = (d.skipped || []).map(s => s.name + "：" + s.reason);
        toast("已上传 " + (d.uploaded || []).length + " 个文件到 " + baseName(dir) +
          (skips.length ? "，跳过：" + skips.join("；") : ""), skips.length ? "err" : "ok");
        refreshTree();
      } catch (err) {
        toast("上传失败：" + (err.message || err), "err");
      }
    }
  }

  /* ---------- 多根工作区：在主项目之外追加更多项目，资源管理器里同级显示 ----------
     附加项目持久记忆（ide.settings 的 extraRoots），刷新页面后仍在；
     点击折叠占位区 / 无主项目引导卡里的「打开文件夹…」即可追加。
     注意：搜索 / Git / 终端等仍以主项目（ROOT）为准，附加项目主要提供浏览与编辑。 */
  let extraRoots = (() => {
    const v = ideSettingGet("extraRoots", []);
    // 只接受绝对路径：早期「打开文件夹」支持手输，可能存进了相对路径（如 "m3u8_web"），
    // 那种路径会失效并被后端回退，表现为「子项目里显示的是别的项目内容」，这里顺手清掉。
    // 同时排除当前主项目 ROOT：历史记录里可能残留同路径，会让资源管理器里
    // 同一个目录既当主项目又当附加项目显示两次。
    const raw = Array.isArray(v) ? v : [];
    const list = raw.filter(x => typeof x === "string" && x.startsWith("/") && x !== ROOT);
    if (list.length !== raw.length) ideSettingSet("extraRoots", list);
    return list;
  })();
  function saveExtraRoots() { ideSettingSet("extraRoots", extraRoots); }

  /* 渲染一个「附加项目」分区：标题行（点击折叠 / 展开）+ 文件树容器 */
  function renderWorkspaceFolder(base, opts) {
    const open = !opts || opts.open !== false;
    const sec = document.createElement("div");
    sec.className = "tree-ws";
    sec.dataset.wsRoot = base;
    const head = document.createElement("div");
    head.className = "tree-row tree-ws-head";
    head.tabIndex = -1;
    head.style.paddingLeft = "4px";
    head.innerHTML =
      '<span class="twist"><i class="bi ' + (open ? "bi-chevron-down" : "bi-chevron-right") + '"></i></span>' +
      '<span class="ic">' + iconFor(baseName(base) || base, true) + '</span>' +
      '<span class="nm">' + esc(baseName(base) || base) + '</span>' +
      '<span class="ws-rm" title="从工作区移除该项目"><i class="bi bi-x-lg"></i></span>';
    const kids = document.createElement("div");
    kids.className = "tree-children" + (open ? " open" : "");
    kids._base = base; kids._loaded = false;
    kids._strict = true;   // 附加项目：路径失效要报错，不接受后端「向上回退」后的内容
    sec.appendChild(head); sec.appendChild(kids);
    head.addEventListener("click", (e) => {
      if (e.target.closest(".ws-rm")) return;
      const show = !kids.classList.contains("open");
      kids.classList.toggle("open", show);
      head.querySelector(".twist i").className = "bi " + (show ? "bi-chevron-down" : "bi-chevron-right");
      if (show) {
        treeOpenDirs.add(base);   // 分区展开状态持久化
        if (!kids._loaded) { kids._loaded = true; loadChildren(base, kids, 0); }
      } else {
        treeOpenDirs.delete(base);
      }
      saveTreeOpenDirs();
    });
    // 从工作区移除该项目：标题行 × 与右键菜单共用同一实现
    head.querySelector(".ws-rm").addEventListener("click", (e) => {
      e.stopPropagation();
      removeWorkspaceFolder(base);
    });
    // 右键附加项目标题行：弹出「工作区分区」菜单（含「将文件夹从工作区移除」）
    head.addEventListener("contextmenu", (e) => {
      e.preventDefault(); e.stopPropagation();
      showTreeBgMenu(e.clientX, e.clientY, base, base);
    });
    explorerPanel.appendChild(sec);
    if (open) { kids._loaded = true; loadChildren(base, kids, 0); }
    return kids;
  }
  function updateSideRootName() {   // 根目录行显示主项目名 + 附加项目数
    if (!ROOT) return;
    const n = extraRoots.length;
    $("sideRootName").textContent = (baseName(ROOT) || ROOT) + (n ? "（+" + n + " 个项目）" : "");
  }
  /* initTree / refreshTree 共用：主树渲染完后把附加项目分区补回来
     （refreshTree 传 openBases 按运行时 DOM 恢复；initTree 不传则按持久化的展开状态决定） */
  function renderExtraRoots(openBases) {
    extraRoots.forEach(b => renderWorkspaceFolder(b, { open: openBases ? openBases.has(b) : treeOpenDirs.has(b) }));
    updateSideRootName();
  }
  function addWorkspaceFolder(path) {
    if (!path || !String(path).startsWith("/")) { toast("只能添加绝对路径的文件夹", "err"); return false; }
    if (path === ROOT) { toast("该文件夹已是主项目"); return false; }
    if (extraRoots.includes(path)) { toast("该项目已在工作区中"); return false; }
    extraRoots.push(path); saveExtraRoots();
    renderWorkspaceFolder(path, { open: true });
    updateSideRootName();
    toast("已添加项目：" + (baseName(path) || path), "ok");
    return true;
  }
  /* 从工作区移除一个附加项目（标题行 × 与右键菜单共用）：清持久化 + 移除对应 DOM 分区 */
  function removeWorkspaceFolder(base) {
    if (!base || !extraRoots.includes(base)) return;
    extraRoots = extraRoots.filter(x => x !== base); saveExtraRoots();
    const sec = [...explorerPanel.querySelectorAll(".tree-ws")].find(s => s.dataset.wsRoot === base);
    if (sec) sec.remove();
    updateSideRootName();
    toast("已从工作区移除：" + (baseName(base) || base));
  }
  /* 追加项目后确保它真的看得见：文件树折叠时先自动展开，再滚动到该项目分区。
     （折叠状态下 #explorerPanel 是 display:none，新分区会被藏起来，看起来像「点了没反应」） */
  function revealWorkspaceFolder(base) {
    if (ideSettingGet("explorerCollapsed", false)) {
      ideSettingSet("explorerCollapsed", false);
      explorerPanel.classList.remove("tree-hidden");
      const op = $("sideRootOpen"); if (op) op.style.display = "none";
      const chev = $("sideRootChevron"); if (chev) chev.className = "bi bi-chevron-down";
    }
    const sec = [...explorerPanel.querySelectorAll(".tree-ws")].find(s => s.dataset.wsRoot === base);
    if (sec && sec.scrollIntoView) sec.scrollIntoView({ block: "nearest" });
  }

  /* 页面加载后恢复持久化的展开状态：只在 treeOpenDirs 里的目录逐层展开（懒加载），
     覆盖主项目树与附加项目分区；已删除 / 不存在的路径自动跳过（不清理也无副作用） */
  async function restoreTreeOpenDirs() {
    const walk = async (container) => {
      const rows = [...container.children].filter(el => el.classList.contains("tree-row") && el.dataset.isdir === "1");
      for (const row of rows) {
        if (!treeOpenDirs.has(row.dataset.path)) continue;
        const kids = row.nextElementSibling;
        if (!kids || !kids.classList.contains("tree-children")) continue;
        kids.classList.add("open");
        const t = row.querySelector(".twist i");
        if (t) t.className = "bi bi-chevron-down";
        if (!kids._loaded) {
          kids._loaded = true;
          const pad = parseFloat(row.style.paddingLeft);
          await loadChildren(kids._base, kids, isNaN(pad) ? 0 : (pad - 8) / 14);
        }
        await walk(kids);
      }
    };
    // 顶层容器：主项目根 + 各附加项目分区
    const tops = [];
    explorerPanel.querySelectorAll(":scope > .tree-children, :scope > .tree-ws > .tree-children")
      .forEach(k => tops.push(k));
    for (const k of tops) await walk(k);
    syncTreeToggleBtn();
  }

  // 状态栏：显示当前打开的文件夹绝对路径（超长时省略，悬停看全文）
  function renderStatusRoot() {
    const el = $("sbRoot");
    if (!el) return;
    const txt = el.querySelector(".sb-root-txt");
    if (txt) txt.textContent = ROOT || "未打开文件夹";
    el.title = ROOT ? "当前打开的文件夹：" + ROOT : "当前没有打开文件夹";
  }

  async function initTree() {
    renderStatusRoot();                // 状态栏显示当前文件夹绝对路径
    if (ROOT) addRecentFolder(ROOT);   // 通过 URL 直接打开的文件夹也记入「最近打开」
    if (!ROOT) {
      // 空工作区：居中的引导卡片（比左上角挤两行字更清晰美观）
      explorerPanel.style.display = "flex";          // 让引导卡片在面板内垂直居中
      explorerPanel.style.flexDirection = "column";
      explorerPanel.innerHTML =
        '<div class="empty-workspace">' +
          '<i class="bi bi-folder2-open"></i>' +
          '<div class="ew-title">未打开文件夹</div>' +
          '<div class="ew-sub">选择一个文件夹，开始浏览与编辑</div>' +
          '<button class="g-btn outline" id="ewOpenBtn"><i class="bi bi-folder-symlink"></i> 打开文件夹…</button>' +
        '</div>';
      const btn = $("ewOpenBtn");
      if (btn) btn.onclick = () => openFolderDialog();
      explorerPanel.classList.remove("tree-hidden");   // 无工作区视图始终可见
      $("sideRootOpen").style.display = "none";        // 空工作区不需要折叠占位区
      return;
    }
    updateSideRootName();
    // 折叠占位区里的「打开文件夹」入口（绑定一次即可，onclick 重复赋值无副作用）
    const _openBtn = $("sideOpenFolderBtn");
    if (_openBtn) _openBtn.onclick = () => openFolderDialog();
    // 全局配置最优先：构建 / 加载树之前就应用折叠状态，
    // 避免先看到「加载中…」再闪一下才收起。
    // 注意：用类名（tree-hidden）而非内联 display，否则会被 showPanel 的显隐管理清掉
    const _explorerCollapsed = !!ideSettingGet("explorerCollapsed", false);
    explorerPanel.classList.toggle("tree-hidden", _explorerCollapsed);
    $("sideRootOpen").style.display = _explorerCollapsed ? "" : "none";
    {
      const chev = $("sideRootChevron");
      if (chev) chev.className = "bi " + (_explorerCollapsed ? "bi-chevron-right" : "bi-chevron-down");
    }
    // 根目录行点击 = 折叠 / 展开整个文件树（仿 VS Code 根目录折叠），状态持久记忆
    $("sideRoot").onclick = () => {
      const tree = $("explorerPanel");
      const show = tree.classList.contains("tree-hidden");   // 当前是收起 → 展开
      tree.classList.toggle("tree-hidden", !show);
      $("sideRootOpen").style.display = show ? "none" : "";  // 折叠时显示「打开文件夹」占位区
      const chev = $("sideRootChevron");
      if (chev) chev.className = "bi " + (show ? "bi-chevron-down" : "bi-chevron-right");
      ideSettingSet("explorerCollapsed", !show);
    };
    $("tbTitle").textContent = "在线项目 IDE — " + baseName(ROOT);
    const _wp = $("welcomeProj");
    if (_wp) _wp.textContent = "项目：" + baseName(ROOT) + "　·　从左侧资源管理器选择文件开始编辑";
    explorerPanel.innerHTML = "";                 // 防御重复建树：先清空再追加（并发触发时只保留最后一次）
    const root = document.createElement("div");
    root.className = "tree-children open"; root._base = ROOT; root._loaded = true;
    explorerPanel.appendChild(root);
    await loadChildren(ROOT, root, 0);
    renderExtraRoots();                      // 主项目树之后渲染附加项目分区（同级显示）
    await restoreTreeOpenDirs().catch(() => {});   // 恢复上次刷新前的展开状态（含附加项目分区）
    syncTreeToggleBtn();
  }

  /* ---------- CodeMirror 模式动态加载 ---------- */
  const MODES = {
    js: ["javascript", "javascript.min.js"], ts: ["javascript", "javascript.min.js"], jsx: ["javascript", "javascript.min.js"],
    json: ["javascript", "javascript.min.js"], mjs: ["javascript", "javascript.min.js"], cjs: ["javascript", "javascript.min.js"],
    py: ["python", "python.min.js"], html: ["htmlmixed", "htmlmixed.min.js"], htm: ["htmlmixed", "htmlmixed.min.js"],
    xml: ["xml", "xml.min.js"], css: ["css", "css.min.js"], scss: ["css", "css.min.js"], less: ["css", "css.min.js"],
    md: ["markdown", "markdown.min.js"], c: ["clike", "clike.min.js"], cpp: ["clike", "clike.min.js"], h: ["clike", "clike.min.js"],
    hpp: ["clike", "clike.min.js"], java: ["clike", "clike.min.js"], cs: ["clike", "clike.min.js"], go: ["go", "go.min.js"],
    rs: ["clike", "clike.min.js"], php: ["php", "php.min.js"], rb: ["ruby", "ruby.min.js"], sh: ["shell", "shell.min.js"],
    bash: ["shell", "shell.min.js"], yml: ["yaml", "yaml.min.js"], yaml: ["yaml", "yaml.min.js"],
    toml: ["properties", "properties.min.js"], ini: ["properties", "properties.min.js"], conf: ["properties", "properties.min.js"],
    sql: ["sql", "sql.min.js"], lua: ["lua", "lua.min.js"],
  };
  const _loaded = new Set(), _promises = {};
  function ensureMode(ext) {
    const m = MODES[ext]; if (!m) return Promise.resolve(null);
    const [mode, rel] = m;
    if (_loaded.has(mode)) return Promise.resolve(mode);
    if (_promises[mode]) return _promises[mode];
    const deps = mode === "htmlmixed" ? ["xml.min.js", "css.min.js", "javascript.min.js"] : [];
    const p = new Promise((resolve) => {
      let settled = false;
      const finish = () => { if (settled) return; settled = true; _loaded.add(mode); resolve(mode); };
      let pending = deps.length + 1;
      const done = () => { if (--pending === 0) finish(); };
      const loadOne = (r) => {
        const s = document.createElement("script");
        s.src = BASE + r;
        s.onload = done;
        // 失败也按完成处理：退化为纯文本，由 openFile 决定默认 mode，绝不让编辑器永久卡「正在加载」
        s.onerror = done;
        document.head.appendChild(s);
      };
      loadOne(rel); deps.forEach(loadOne);
      // 兜底：脚本事件没来（缓存命中未触发 onload / 请求被中断）也不能让 Promise 悬空
      setTimeout(finish, 4000);
    });
    _promises[mode] = p; return p;
  }

  /* ---------- 打开/切换标签 ---------- */
  function findTab(path) { return tabs.find(t => t.path === path); }
  // 供 14_ 的「← → 导航历史」同步切换已打开标签使用（无需重新读盘 / 无异步锁）
  window.__ideFindTab = findTab;
  window.__ideActivateTab = activate;
  // 供 99_ 全局看门狗自愈使用：重新激活当前标签（修正空白编辑器 / 状态错位），
  // 直接调 activate 而非模拟点击，不会触发 onUserClick（不会重连 SSH 等）
  window.__ideReactivateActive = function () {
    try { if (active) { activate(active); return true; } } catch (_) {}
    return false;
  };

  // 大文件阈值：超过则关闭语法高亮与全量脏值比对，保证流畅
  const BIG_FILE_BYTES = 400 * 1024;

  // 查找/替换对话框的中文文案（CodeMirror 的 phrases 选项）
  const CM_PHRASES = {
    "Search:": "查找：",
    "Replace:": "替换：",
    "Replace with:": "替换为：",
    "Replace all:": "全部替换为：",
    "Replace?": "是否替换？",
    "With:": "替换为：",
    "(Use /re/ syntax for regexp search)": "（支持 /正则/ 语法）",
    "All": "全部",
    "Yes": "是",
    "No": "否",
    "Stop": "停止",
  };

  // raw=1：后端直接返回纯文本，省去 base64(膨胀33%) + JSON解析 + atob，大文件快很多
  async function loadFileText(path, name) {
    let r;
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 15000);   // 请求挂住时给明确提示，而非永久「正在加载」
      try { r = await fetch("/api/preview?path=" + encodeURIComponent(path) + "&raw=1", { signal: ctrl.signal }); }
      finally { clearTimeout(timer); }
    } catch (e) {
      return { error: e && e.name === "AbortError" ? "加载超时（请检查网络或刷新重试）" : ("网络错误：" + (e && e.message || e)) };
    }
    let body = "";
    if (r.headers.get("X-Preview-Type") === "text") {
      body = await r.text();
      return { text: body, size: parseInt(r.headers.get("X-File-Size") || "0", 10) || 0 };
    }
    // 后端未升级（没有 raw 支持）时，回退到老的 JSON + base64 接口，保证仍能打开文件
    try { body = await r.text(); } catch (_) {}
    if (r.ok) {
      try {
        const d = JSON.parse(body);
        if (d.type === "text" && d.content) {
          const bytes = Uint8Array.from(atob(d.content), c => c.charCodeAt(0));
          return { text: new TextDecoder("utf-8").decode(bytes), size: bytes.length };
        }
        if (!d.type) return { unsupported: true };
      } catch (_) {}
      return { unsupported: true };
    }
    // 后端统一提示结构：error=结论、code=原因、hint=怎么处理、detail=原始错误
    let msg = "服务器响应异常 (HTTP " + r.status + ")", code = "", hint = "", detail = "";
    try {
      const d = JSON.parse(body);
      if (d) {
        if (d.error) msg = d.error;
        code = d.code || ""; hint = d.hint || ""; detail = d.detail || "";
      }
    } catch (_) {}
    return { error: msg, code: code, hint: hint, detail: detail };
  }

  // 多次延迟重绘：字体/CSS 延迟就绪或容器刚显示时，避免编辑器空白或行号错位。
  // 快速来回切换时每个标签会反复排队刷新：这里按标签合并（新一轮取消上一轮未执行的定时器），
  // 并在切换离开 / 关闭时取消，避免对已隐藏或已销毁的编辑器做无谓的 refresh。
  function cancelRefresh(tab) {
    const p = tab && tab._refreshPending;
    if (!p) return;
    tab._refreshPending = null;
    if (p.raf) { try { cancelAnimationFrame(p.raf); } catch (_) {} p.raf = 0; }
    if (p.t300) { clearTimeout(p.t300); p.t300 = 0; }
  }
  function scheduleRefresh(tab) {
    if (!tab || !tab.cm) return;
    cancelRefresh(tab);
    const p = { raf: 0, t300: 0 };
    tab._refreshPending = p;
    const fire = () => {
      if (tab._refreshPending !== p || !tab.cm) return;
      try { tab.cm.refresh(); } catch (_) {}
    };
    const done = () => {
      if (!p.raf && !p.t300 && tab._refreshPending === p) tab._refreshPending = null;
    };
    p.raf = requestAnimationFrame(() => { p.raf = 0; fire(); done(); });
    p.t300 = setTimeout(() => { p.t300 = 0; fire(); done(); }, 300);
  }

  function fmtSize(n) {
    if (!n) return "0 B";
    const u = ["B", "KB", "MB", "GB"];
    let i = 0, v = n;
    while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
    return (i === 0 ? v : v.toFixed(1)) + " " + u[i];
  }

  // 路径规范化：不同入口可能给出 "a//b"、"a/./b"、相对路径等写法，
  // 统一成绝对路径后才能命中同一个标签（否则同一文件会被重复打开）
  function canonPath(p) {
    if (!p) return p;
    let s = String(p).replace(/\\/g, "/");
    if (!s.startsWith("/") && ROOT) s = ROOT + "/" + s;   // 相对路径补上工作区前缀
    const parts = [];
    s.split("/").forEach(seg => {
      if (!seg || seg === ".") return;
      if (seg === "..") { parts.pop(); return; }
      parts.push(seg);
    });
    return (s.startsWith("/") ? "/" : "") + parts.join("/");
  }
  // 标签名里混进 \u0000 之类的不可见字符时，浏览器会把它画成一个方框（看起来像坏图标）。
  // 这里统一清掉控制字符；清完为空则退回文件名。
  function cleanTabName(name, path) {
    let s = String(name == null ? "" : name).replace(/[\u0000-\u001f\u007f]/g, "").trim();
    if (!s) {
      const p2 = String(path || "").replace(/[\u0000-\u001f\u007f]/g, "");
      s = /^ssh:/.test(p2) ? "SSH 终端" : baseName(p2);
    }
    return s;
  }
  /* ---------- 打不开的文件：权限类错误给「一键获取访问权限」 ----------
     典型报错：无法读取文件: [Errno 13] Permission denied: '/opt/xxx/INSTALL.md'
     原因：运行服务的用户对该文件没有读权限。点按钮由服务端补读权限（chmod，必要时免密 sudo），
     成功后关掉失败标签并按原编辑组重新打开；失败则给出可复制的修复命令。 */
  const PERM_ERR_RE = /permission\s*denied|errno\s*13|eacces|无法读取文件|没有权限|读取权限|权限不足/i;
  function permFixCmd(path) {
    return "sudo chmod a+r '" + String(path || "").replace(/'/g, "'\\''") + "'";
  }
  // msg/code/hint 来自后端统一提示结构（/api/preview）：
  // code=denied 时才给「补权限」按钮；其余（二进制、超大、读取失败）只展示结论 + 处理建议
  function renderOpenError(host, tab, path, name, msg, code, hint) {
    const perm = code === "denied" || PERM_ERR_RE.test(String(msg || ""));
    if (!perm) {
      host.innerHTML = '<div style="padding:30px;color:#c66;">无法打开：' + esc(msg) +
        (hint ? '<div style="margin-top:8px;font-size:12px;color:#888;line-height:1.8;">' + esc(hint) + '</div>' : '') +
        '</div>';
      return;
    }
    host.innerHTML =
      '<div style="padding:30px;">' +
        '<div style="color:#c66;">无法打开：' + esc(msg) + '</div>' +
        '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px;">' +
          '<button class="env-btn primary" data-oe="grant"><i class="bi bi-shield-lock"></i> 一键获取访问权限</button>' +
          '<button class="env-btn" data-oe="copy"><i class="bi bi-clipboard"></i> 复制修复命令</button>' +
          '<button class="env-btn" data-oe="retry"><i class="bi bi-arrow-clockwise"></i> 重新打开</button>' +
        '</div>' +
        '<div data-oe="tip" style="margin-top:10px;font-size:12px;color:#888;line-height:1.8;">' +
          '当前运行服务的用户没有该文件的读取权限。点「一键获取访问权限」会自动补上读权限并重新打开；' +
          '若服务器未配置免密 sudo，请复制命令到服务器终端执行后点「重新打开」。' +
        '</div>' +
      '</div>';
    // 摘掉失败标签，按原编辑组重新走一遍正常打开流程（语法高亮 / 专属视图等照旧）
    const reopen = () => {
      const g = tab.group;
      if (typeof closeTabSilent === "function") closeTabSilent(tab);
      else { tab.host.remove(); const i = tabs.indexOf(tab); if (i >= 0) tabs.splice(i, 1); renderTabsAll(); }
      openFile(path, name, g, true);
    };
    host.querySelector('[data-oe="retry"]').onclick = reopen;
    const tip = host.querySelector('[data-oe="tip"]');
    const btnGrant = host.querySelector('[data-oe="grant"]');
    const btnCopy = host.querySelector('[data-oe="copy"]');
    btnCopy.onclick = () => copyText(permFixCmd(path));
    btnGrant.onclick = async () => {
      if (btnGrant.disabled) return;
      btnGrant.disabled = true;
      const oldHtml = btnGrant.innerHTML;
      btnGrant.innerHTML = '<i class="bi bi-hourglass-split"></i> 正在授权…';
      try {
        const r = await fetch("/api/file/grant-access", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: path })
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok || !d.ok) throw new Error(d.error || ("HTTP " + r.status));
        toast("已获取访问权限（权限 " + (d.mode || "—") + "），正在重新打开…", "ok");
        reopen();
      } catch (e) {
        btnGrant.disabled = false;
        btnGrant.innerHTML = oldHtml;
        const cmd = permFixCmd(path);
        if (tip) {
          tip.innerHTML = '<span style="color:#c66;">' + esc(e.message || e) + '</span>' +
            '<br>可在服务器终端执行：<code style="color:#4fc1ff;">' + esc(cmd) + '</code>';
        }
        toast("授权失败，请按提示手动执行命令", "err");
      }
    };
  }
  async function openFile(path, name, forceGroup, forceText) {
    // SSH 终端的虚拟路径（\u0000ssh:<连接 id>）不是文件：误走 openFile 会生成一个
    // 图标是私有区字形（显示成方框）、名字是路径的假标签。这里直接拦下。
    const rawP = String(path || "").replace(/[\u0000-\u001f\u007f]/g, "");
    if (rawP.indexOf("ssh:") === 0 && rawP.indexOf("/") < 0) {
      toast("这是 SSH 终端标签，请在左侧「终端连接」里打开对应会话", "info");
      return null;
    }
    path = canonPath(path);
    name = cleanTabName(name, path);
    // forceGroup 指定目标编辑组（拆分编辑器用）；不指定时全局查找已有标签并聚焦
    let tab = forceGroup == null ? findTab(path) : tabs.find(t => t.path === path && t.group === forceGroup);
    // 播放器全局唯一：已存在视频标签页时（正在播放另一个视频），复用该标签页切换到新视频，
    // 旧播放器由 setupVideoView 开头的 _vpvCleanupRun 暂停并释放流（DOM 摘除不会自动停），「播放另一个自动切换播放」；
    // 点的就是当前视频则只聚焦。其余文件类型不受影响。
    if (!forceText && (window.IDE_VIDEO_EXTS || []).includes(getExt(name)) && typeof window.setupVideoView === "function") {
      const vt = tabs.find(t => t.isVideo);
      if (vt) {
        if (vt.path !== path) {
          vt.path = path; vt.name = name; vt.dirty = false; vt.big = false; vt.cm = null;
          renderTabsAll();
          activate(vt);
          setupVideoView(vt, vt.host, path, name);
        } else {
          activate(vt);
        }
        return;
      }
    }
    // 音频播放器同理：全局只留一个音频标签页，换歌时复用（播放列表由 48_ 音频播放器负责）
    if (!forceText && (window.IDE_AUDIO_EXTS || []).includes(getExt(name)) && typeof window.setupAudioView === "function") {
      const at = tabs.find(t => t.isAudio);
      if (at) {
        if (at.path !== path) {
          at.path = path; at.name = name; at.dirty = false; at.big = false; at.cm = null;
          renderTabsAll();
          activate(at);
          setupAudioView(at, at.host, path, name);
        } else {
          activate(at);
        }
        return;
      }
    }
    if (!tab) {
      const host = document.createElement("div");
      host.className = "cm-host";
      const grp = forceGroup == null ? curGroup : forceGroup;
      tab = { path, name, host, cm: null, original: "", dirty: false, big: false, group: grp };
      tabs.push(tab);
      renderTabsAll();
      const seq = ++openSeq;           // 本次打开的序号；await 期间用户又点了别的文件则 seq 过期
      const wasActive = active;        // 记录打开前的活动标签，用于判断用户是否中途切换
      // 会话恢复期间「只建不显示」：所有标签先在后台建好，最后统一激活上次的标签。
      // 否则恢复 N 个标签就会把编辑器切 N 次（逐个文件闪过去），标签栏也跟着抖。
      const restoring = !!window.__ideRestoringSession;
      // 只切 host 显示（同组其它 host 先取消 active，避免两个「加载中」同时可见）；
      // 完整 activate 留到内容就绪后，避免 CodeMirror 在不可见容器里测量出错
      if (!restoring) {
        tabs.forEach(t => { if (t !== tab && t.group === grp) t.host.classList.remove("active"); });
        host.classList.add("active");
        host.innerHTML = '<div style="padding:30px;color:#888;">正在加载 ' + esc(name) + ' …</div>';
      }
      try {
        const ext = getExt(name);
        // 图片类型：标签页内嵌图片查看器（缩放 / 拖拽 / 旋转 / 镜像 / 同目录切换，实现见 49_）
        if (["png", "jpg", "jpeg", "gif", "webp", "bmp", "ico", "svg", "avif"].includes(ext)) {
          tab.isImage = true;
          activate(tab);   // 先挂载到编辑组，查看器才能拿到容器尺寸做「适应窗口」
          if (typeof window.setupImageView === "function") {
            window.setupImageView(tab, host, path, name, {
              // 加载失败：后端会给出统一提示（没权限 / 超大 / 不是有效图片），交给统一错误面板
              onError: d => renderOpenError(host, tab, path, name, d.error, d.code, d.hint),
            });
            return;
          }
          // 兜底：49_ 未加载时用旧的简单预览（点击图片切换 1:1 / 适应窗口）
          const url = "/api/preview?path=" + encodeURIComponent(path) + "&raw=1";
          host.innerHTML =
            '<div class="img-preview"><img alt="' + esc(name) + '" src="' + url + '">' +
            '<div class="ip-err" style="display:none;">图片加载失败（可能超出 50MB 预览限制）</div></div>';
          const im = host.querySelector("img");
          im.addEventListener("error", () => {
            im.style.display = "none";
            host.querySelector(".ip-err").style.display = "block";
            fetch("/api/preview?path=" + encodeURIComponent(path))
              .then(r => r.json().catch(() => null))
              .then(d => {
                if (d && d.error) { renderOpenError(host, tab, path, name, d.error, d.code, d.hint); return; }
                const tip = host.querySelector(".ip-err");
                if (tip) tip.textContent = "图片解析失败：文件可能已损坏，或不是浏览器支持的图片格式";
              })
              .catch(() => {});
          });
          im.addEventListener("click", () => im.classList.toggle("zoom"));
          return;
        }
        // SQLite 数据库：只读表格查看器（表列表 + 分页数据），不做文本编辑
        if (["db", "sqlite", "sqlite3", "db3"].includes(ext)) {
          activate(tab);   // activate 是本闭包内函数，须在这里调用（同图片分支）
          setupSqliteView(tab, host, path, name);
          return;
        }
        // 电子表格：可编辑表格视图（xlsx/xlsm 读写、csv/tsv 读写、xls/et 只读）
        if (!forceText && ["xlsx", "xlsm", "xltx", "xltm", "xls", "et", "ett", "csv", "tsv"].includes(ext)) {
          activate(tab);
          setupSheetView(tab, host, path, name);
          return;
        }
        // 视频类型：标签页内嵌播放器（实现见 22_视频播放器 js，交互参考文件管理器桌面版）
        if (!forceText && (window.IDE_VIDEO_EXTS || []).includes(ext) && typeof window.setupVideoView === "function") {
          activate(tab);
          setupVideoView(tab, host, path, name);
          return;
        }
        // 音频类型：标签页内嵌音频播放器（实现见 48_音频播放器 js）
        if (!forceText && (window.IDE_AUDIO_EXTS || []).includes(ext) && typeof window.setupAudioView === "function") {
          activate(tab);
          setupAudioView(tab, host, path, name);
          return;
        }
        // 压缩包：标签页内嵌查看器（zip / rar 可浏览，其它格式只给下载，实现见 50_）
        if (!forceText && (window.IDE_ARCHIVE_EXTS || []).includes(ext) && typeof window.setupArchiveView === "function") {
          activate(tab);
          window.setupArchiveView(tab, host, path, name);
          return;
        }
        // 只等文件内容；语言模式脚本改为异步套用（见下方），避免它的脚本事件没来时编辑器永久卡在「正在加载」
        const res = await loadFileText(path, name);
        // 不支持 / 打开失败：同样要走激活（否则只有内容切了、标签不高亮、面包屑还是旧文件）；
        // 竞态防护与正常路径一致：用户已切走就不抢焦点，提示信息留在后台标签里
        if (res.unsupported || res.error) {
          if (res.unsupported) {
            host.innerHTML = '<div style="padding:30px;color:#888;">该文件类型（' + ext + '）不支持文本编辑，预览请用文件管理器。</div>';
          } else {
            // 统一提示：结论 + 处理建议；权限类错误附带「一键获取访问权限」
            renderOpenError(host, tab, path, name, res.error, res.code, res.hint);
          }
          if (active === tab) return;
          if (seq === openSeq && active === wasActive) activate(tab);
          return;
        }
        const text = res.text;
        const big = text.length > BIG_FILE_BYTES;
        tab.original = text;
        tab.big = big;
        host.innerHTML = "";
        // 容器此刻已可见（active），CodeMirror 才能测量正确，避免内容压住行号/错位
        // 先用 text/plain 让内容立即可见；语法高亮稍后异步套上，慢/失败也只是退化为纯文本
        const cm = CodeMirror(host, {
          value: text, mode: "text/plain", theme: ideCmTheme(),
          lineNumbers: IDE_SETTINGS.showLineNumbers !== false,
          lineWrapping: IDE_SETTINGS.lineWrap, indentUnit: IDE_SETTINGS.indent, tabSize: IDE_SETTINGS.indent,
          styleActiveLine: IDE_SETTINGS.activeLine && !big, matchBrackets: !big, autoCloseBrackets: true,
          phrases: CM_PHRASES,
          // 代码折叠：行号旁出现 − / + 折叠三角，可折叠/展开函数体、代码块、注释块、按缩进折叠（如 python）。
          // 大文件关闭折叠，避免逐行计算卡顿。折叠控制列放在行号左侧（仿 VS Code）。
          // 断点不再占独立列：行号本身即断点列——悬停行号出现幽灵红点、点击行号切换断点
          // （gutterClick 见 62_ 调试模块，红点用 addLineClass("gutter") + CSS 画在行号位置）
          gutters: big ? ["CodeMirror-linenumbers"]
                       : ["CodeMirror-foldgutter", "CodeMirror-linenumbers"],
          foldGutter: !big,
          foldOptions: {
            minFoldSize: 1, widget: "…",
            // 空行 / 纯空白行不折叠：不显示折叠箭头、点击也不生效（行号前不出现无意义箭头）
            rangeFinder: function (cm2, start) {
              const text = cm2.getLine(start.line);
              if (!text || !text.trim()) return null;
              return CodeMirror.fold.auto(cm2, start);
            }
          },
          extraKeys: {
            "Ctrl-Alt-]": function (c) { c.foldCode(c.getCursor()); },                 // 折叠光标所在块（再按展开）
            "Cmd-Alt-]":  function (c) { c.foldCode(c.getCursor()); },
            "Ctrl-Alt-[": function (c) { c.foldCode(c.getCursor(), null, "unfold"); },  // 展开光标所在块
            "Cmd-Alt-[":  function (c) { c.foldCode(c.getCursor(), null, "unfold"); },
            "Ctrl-Alt-Shift-]": function (c) { CodeMirror.commands.foldAll(c); },        // 折叠全部
            "Ctrl-Alt-Shift-[": function (c) { CodeMirror.commands.unfoldAll(c); },      // 展开全部
            // JSON 格式优化显示（实现见 02_ 编辑器菜单模块；非 JSON 文件给出提示）
            "Shift-Alt-F": function (c) { if (typeof jsonFormatDoc === "function") jsonFormatDoc(null, false); }
          }
        });
        tab.cm = cm;
        if (typeof dbgBindGutter === "function") dbgBindGutter(cm);   // 断点列点击（实现见 62_ 调试模块）
        // 已折叠的行：整行浅蓝底（含行号槽），展开后自动撤销。折叠状态取自 foldcode
        // 创建的 __isFold TextMarker；用官方 addLineClass 把类持久化到行对象上，
        // 虚拟滚动 / 重绘 / 换主题都不会丢，行号随编辑漂移时也能正确跟随。
        (function () {
          const CLS = "cm-folded-line";
          let marked = [], timer = null;
          function foldLines() {
            const out = [];
            cm.getAllMarks().forEach(m => {
              if (!m.__isFold) return;
              const at = m.find();
              if (!at || !at.from) return;
              const h = cm.getLineHandle(at.from.line);
              if (h && out.indexOf(h) < 0) out.push(h);
            });
            return out;
          }
          function apply() {
            timer = null;
            const next = foldLines();
            marked.forEach(h => {
              if (next.indexOf(h) >= 0) return;
              try { cm.removeLineClass(h, "background", CLS); cm.removeLineClass(h, "gutter", CLS); } catch (_) {}
            });
            next.forEach(h => {
              if (marked.indexOf(h) >= 0) return;     // 已高亮的行不重复打类
              try { cm.addLineClass(h, "background", CLS); cm.addLineClass(h, "gutter", CLS); } catch (_) {}
            });
            marked = next;
          }
          function schedule() { if (!timer) timer = setTimeout(apply, 0); }
          cm.on("fold", schedule);
          cm.on("unfold", schedule);
          cm.on("change", schedule);
          cm.on("swapDoc", schedule);
        })();
        // JSON 文件：在编辑器右上角挂「格式化 / 压缩」浮动工具条（样式同 Markdown 预览工具条，实现见 02_）
        if (typeof jsonEnsureToolbar === "function") jsonEnsureToolbar(tab);
        // 语法模式异步套用：内容先可见，模式脚本即使慢/失败也不再阻塞打开
        if (!big) ensureMode(ext).then(m => { if (m && tab.cm === cm) { cm.setOption("mode", m); scheduleRefresh(tab); } }).catch(() => {});
        // 代码补全（仿 VS Code IntelliSense）：候选来源与触发逻辑见 37_ 模块
        if (typeof cmAttachCompletion === "function") cmAttachCompletion(tab.cm, ext);
        if (big) toast("文件较大（" + fmtSize(res.size || text.length) + "），已关闭语法高亮以保证编辑流畅", "warn");
        tab.cm.on("change", () => {
          if (tab.big) {
            // 大文件不做全量字符串比对（每次按键 getValue 会卡）
            if (!tab.dirty) { tab.dirty = true; tab.el.classList.add("dirty"); refreshTreeDirty(); }
          } else {
            tab.dirty = tab.cm.getValue() !== tab.original;
            tab.el.classList.toggle("dirty", tab.dirty);
          }
          if (tab === active) { updateStatus(); ffOnDocChange(); }
          if (tab.mdMode === "split") schedulePreviewUpdate(tab);   // 分屏模式：编辑时实时刷新预览
        });
        tab.cm.on("cursorActivity", () => { if (tab === active) updateStatus(); });
        // 光标/焦点在哪一侧编辑器，新文件就打开到哪一侧（同 VS Code 焦点组行为）
        tab.cm.on("focus", () => { curGroup = tab.group; });
        if (["md", "markdown"].includes(ext)) setupMarkdownView(tab);
        else if (["html", "htm"].includes(ext)) setupHtmlView(tab);
        else if (name === ".gitignore") setupGitignoreView(tab);
        else if (name.toLowerCase() === "requirements.txt") setupRequirementsView(tab);
        else if (name.toLowerCase() === "package.json") setupPackageJsonView(tab);
        // 可运行文件（py / js / sh / rb …）：在「程序入口」那一行的行首加「▶ 启动」按钮
        else if (typeof RUN_LABELS !== "undefined" && RUN_LABELS[ext]) setupRunButtonView(tab);
        // .env / .env.local / .env.example 等：可视化编辑浮框（setupEnvView 见 23_ 文件）
        else if (/^\.env(\.[A-Za-z0-9_-]+)?$/.test(name)) setupEnvView(tab);
        // IPTV 播放列表（m3u / m3u8）：右上角挂「▶ 播放」按钮，
        // 点击在当前标签页内切成频道播放器（实现见 51_IPTV播放列表_m3u_内嵌播放.js）
        else if ((window.IDE_IPTV_EXTS || []).includes(ext) && typeof window.setupM3uView === "function") window.setupM3uView(tab);
        // 竞态防护：加载期间用户又点了其它文件（activate 过别的标签 / 又发起新打开），
        // 则本次不抢焦点，只把内容挂好留在后台标签里（用户最后一次点击优先）
        if (active === tab) { scheduleRefresh(tab); }
        else if (!restoring && seq === openSeq && active === wasActive) { activate(tab); scheduleRefresh(tab); }
        else { tab.host.classList.remove("active"); }
      } catch (e) {
        host.innerHTML = '<div style="padding:30px;color:#c66;">无法打开：' + esc(e.message || e) + '</div>';
        // 出错也一样守规矩：用户已切到别的文件就不抢焦点，错误信息留在后台标签里
        if (!restoring && (active === tab || (seq === openSeq && active === wasActive))) host.classList.add("active");
      }
    } else {
      activate(tab);
    }
    refreshTreeDirty();
    navPush(path, name);   // 右上角 ← → 导航历史
    // 记录最近打开（Quick Open 面板「最近打开」数据源）
    try {
      const rec = JSON.parse(localStorage.getItem("ide.recentFiles") || "[]").filter(f => f.path !== path);
      rec.unshift({ path, name });
      localStorage.setItem("ide.recentFiles", JSON.stringify(rec.slice(0, 12)));
    } catch (_) {}
    sessionSaveTabs();
    renderWelcomeExtra();   // 最近打开列表跟随变化（欢迎页可见与否由 rebuildGroups 决定，刷新无副作用）
    ideEmit("fileOpened", { path: path, name: name });   // 广播给插件
    return tab;   // 调用方（如 openFileAt 定位行）可直接拿到标签，避免再按路径查一遍
  }
  // 把标签的编辑器容器挂到所属编辑组；组布局重建时的兜底挂载也走这里
  function mountHost(tab) {
    const b = groupBundles.get(tab.group);
    if (b && tab.host.parentElement !== b.wrap) b.wrap.appendChild(tab.host);
  }
  function renderTab(tab) {
    // 同一标签的旧节点先摘掉，避免重复挂载（标签栏出现重影/点击错位）
    if (tab.el && tab.el.parentNode) tab.el.parentNode.removeChild(tab.el);
    const el = document.createElement("div");
    // 数据库连接标签和其它标签长一样：不加左侧类型色边、也不改底色（类型只体现在图标颜色上）
    el.className = "tab" + (tab.dirty ? " dirty" : "");
    // 差异标签的 name 带 "@提交哈希" 后缀（如 ide.html@895cd54），直接匹配取不到类型图标，
    // 用 relPath 的真实文件名来取图标；大小 1.4em 由 .t-ic 规则统一控制
    const tabName = cleanTabName(tab.name, tab.path);
    const iconName = (tab.diff && tab.relPath) ? baseName(tab.relPath) : tabName;
    const isSshTab = String(tab.path || "").indexOf("\u0000ssh:") === 0;
    const ic = tab.iconHtml || (isSshTab
      ? '<i class="bi bi-hdd-network" style="color:var(--ide-c-ssh)"></i>'   // SSH 会话：统一用服务器图标（与侧栏「终端连接」同色）
      : iconFor(iconName, false));                 // 汇总标签页可自带图标
    el.innerHTML = '<span class="t-ic">' + ic + '</span><span class="t-nm">' + esc(tabName) + '</span><span class="t-dot"></span><span class="t-close"><i class="bi bi-x"></i></span>';
    // closeTab 是 async：出错时别静默吞掉（表现为「点 × 没反应」），打到控制台便于排查
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      if (e.target.closest(".t-close")) Promise.resolve(closeTab(tab)).catch(err => console.error("关闭标签失败", err));
      else {
        // 走统一节流入口：快速来回点标签时限制切换频率并合并到最后一次点击；
        // onUserClick（SSH 占位标签建连）在真正完成切换时由 doUserSwitch 调用
        requestUserSwitch(tab);
      }
    });
    setupTabDrag(el, tab);
    const bundle = groupBundles.get(tab.group);
    if (bundle) bundle.tabbar.appendChild(el);
    if (tab === groupActive.get(tab.group)) el.classList.add("active");
    tab.el = el;
    tab._domSig = tabDomSig(tab);   // 记下本次渲染对应的字段快照，供 renderTabsAll 判断能否复用节点
    // 协作标记：由 43_ 协作模块按会话状态打标（解耦；未加载协作模块时无副作用）
    if (typeof window.IDECollabTabMark === "function") window.IDECollabTabMark(el, tab);
    // 标签名被改名 / 换文件（如视频播放器原位切换）时，浏览器标题跟随刷新
    if (active === tab) syncDocTitle();
  }
  // 视频播放器播放列表原位切换时同步标签页（22 号视频播放器 js 调用）：
  // 更新 path/name 并重绘标签节点；当前激活时顺带刷新面包屑与状态栏
  window.IDE_SYNC_VIDEO_TAB = function (tab, path, name) {
    tab.path = path; tab.name = name; tab.dirty = false; tab.big = false; tab.cm = null;
    if (tab.el) renderTab(tab);   // 重绘标签节点（带新文件名与图标）
    if (active === tab) { renderBreadcrumbs(tab.displayPath || tab.path); updateStatus(); revealInTree(tab.path); }
    sessionSaveTabs();
  };
  // 文件图标（seti + 后台自定义图标）：导出给 IIFE 关闭后才加载的模块复用（50_ 压缩包查看器等），
  // 保证标签页里的列表图标与左侧资源管理器完全一致
  window.ideIconFor = iconFor;
  // 语法高亮模式加载 + 主题判定：供 IIFE 外的只读代码预览（50_ 压缩包查看器）复用同一套 CodeMirror 模式
  window.ideEnsureMode = ensureMode;
  window.ideThemeLight = ideThemeLight;

  /* 没有打开任何标签页时，把面包屑栏（含底部那条分隔线）整条藏起来 ——
     否则欢迎页上方会留一条空横线，像是标签栏没画完。有标签（含设置 / 后台任务等
     虚拟标签）时照常显示，内容由 renderBreadcrumbs 填。 */
  function syncCrumbsBar() {
    const bar = document.querySelector(".editorarea .breadcrumbs");
    if (bar) bar.classList.toggle("hidden", !tabs.length);
  }
  syncCrumbsBar();   // 首屏（此时还没恢复任何标签页）先把空面包屑栏藏掉
  /* 标签节点签名：只有这几个字段会体现在标签 DOM 上（标题 / 图标 / 未保存圆点 / 差异标记）。
     签名没变就复用原节点 → renderTabsAll 不再「先清空整条标签栏再全部重建」。
     刷新恢复时每打开一个标签都会调一次 renderTabsAll，全量重建会让标签栏反复重绘、
     滚动位置被顶回开头，看起来就是「标签在抖」。 */
  function tabDomSig(t) {
    return [t.name || "", t.path || "", t.relPath || "", t.iconHtml || "",
            t.dirty ? "1" : "0", t.diff ? "1" : "0", String(t.group)].join("\u0002");
  }
  /* 按 tabs 数组顺序重排各组标签栏里的节点：insertBefore 只搬动已有节点，
     不创建 / 不销毁 → 不闪、不丢 hover、不重置横向滚动位置。 */
  function syncTabOrderDom() {
    const byGroup = new Map();
    tabs.forEach(t => {
      if (!t.el) return;
      if (!byGroup.has(t.group)) byGroup.set(t.group, []);
      byGroup.get(t.group).push(t.el);
    });
    byGroup.forEach((els, gid) => {
      const b = groupBundles.get(gid);
      if (!b) return;
      const bar = b.tabbar, live = new Set(els), sl = bar.scrollLeft;
      [...bar.children].forEach(el => { if (!live.has(el)) el.remove(); });   // 清掉已关闭标签的残留节点
      let ref = bar.firstElementChild;
      els.forEach(el => {
        if (el === ref) ref = ref.nextElementSibling;
        else bar.insertBefore(el, ref);
      });
      bar.scrollLeft = sl;   // 重排不能把标签栏的滚动位置顶回去
    });
  }
  function renderTabsAll() {
    rebuildGroups();
    // 标签栏是 tabs 的唯一投影：内容变了的标签才重建节点，其余复用（顺序由 syncTabOrderDom 调）
    tabs.forEach(t => { if (!t.el || t._domSig !== tabDomSig(t)) renderTab(t); });
    syncTabOrderDom();
    // 复用旧节点时不会执行 renderTab 里的「是否激活」判断，这里统一对齐一次，避免高亮残留
    tabs.forEach(t => { if (t.el) t.el.classList.toggle("active", groupActive.get(t.group) === t); });
    tabs.forEach(t => { if (t.el) mountHost(t); });
    if (typeof apiSyncOpenMarks === "function") apiSyncOpenMarks();   // 标签栏重建后刷新 API 已打开标记
    if (typeof dbcSyncOpenMarks === "function") dbcSyncOpenMarks();   // 数据库侧栏「已打开」高亮跟随标签
    if (typeof fmSyncOpenMarks === "function") fmSyncOpenMarks();     // 文件夹管理器侧栏「已打开」高亮跟随标签
    if (typeof sshSyncOpenMarks === "function") sshSyncOpenMarks();   // SSH 终端侧栏「已打开」高亮跟随标签
    syncCrumbsBar();                                                  // 空标签页时藏掉面包屑那条线
    // 恢复窗口内：新标签（插件 / 工具视图）直接插到最终位置，不再先冒到末尾再被搬走
    if (window.__ideOrderRestoring && !window.__ideOrderApplying) {
      window.__ideOrderApplying = true;
      try { applyTabOrder(); } catch (_) {}
      finally { window.__ideOrderApplying = false; }
    }
  }
  /* ---------- 动态编辑组：组按「行」排布，每行内可并排多个组 ----------
     向右拆分：与源组同行、插在其右侧；向下拆分：在源组所在行的下方新起一行 */
  let groupLayout = [];              // [[gid, gid...], [gid...]] 行 → 组
  function groupIds() { return [...new Set(tabs.map(t => t.group))].sort((a, b) => a - b); }
  // 布局与「当前真正存在的组」对齐：丢弃已关闭的组与空行，补上未登记的组
  function layoutRows() {
    const present = new Set(groupIds());
    const rows = [];
    groupLayout.forEach(row => {
      const kept = row.filter(g => present.has(g));
      kept.forEach(g => present.delete(g));
      if (kept.length) rows.push(kept);
    });
    if (present.size) {
      const rest = [...present].sort((a, b) => a - b);
      if (rows.length) rows[rows.length - 1].push(...rest); else rows.push(rest);
    }
    groupLayout = rows;
    return rows;
  }
  function flatGroupIds() { return layoutRows().flat(); }
  function groupLabel(g) { const i = flatGroupIds().indexOf(g); return i <= 0 ? "" : "组" + (i + 1) + " · "; }
  // 登记一次拆分：dir='right' 同行插到源组右侧；dir='down' 在源组所在行下方新起一行
  function registerSplit(srcGid, newGid, dir) {
    const rows = layoutRows();
    const ri = rows.findIndex(row => row.includes(srcGid));
    if (ri < 0) { groupLayout = rows.concat([[newGid]]); }
    else if (dir === "down") { groupLayout = rows.slice(0, ri + 1).concat([[newGid]], rows.slice(ri + 1)); }
    else {
      const row = rows[ri].slice();
      row.splice(row.indexOf(srcGid) + 1, 0, newGid);
      groupLayout = rows.slice();
      groupLayout[ri] = row;
    }
    builtGroupKey = "\u0000split";   // 强制按新布局重排
  }
  function currentWrap() {
    const b = groupBundles.get(curGroup);
    if (b) return b.wrap;
    const first = groupBundles.values().next();
    return first.done ? null : first.value.wrap;
  }
  function makeGroupDom(gid) {
    const el = document.createElement("div");
    el.className = "editor-group";
    const tbar = document.createElement("div");
    tbar.className = "tabbar scroll-thin";
    // 标签栏隐藏了滚动条，用滚轮也能横向浏览标签（鼠标用户无需拖滚动条）
    tbar.addEventListener("wheel", (e) => {
      if (!e.deltaY || tbar.scrollWidth <= tbar.clientWidth) return;
      tbar.scrollLeft += e.deltaY;
      e.preventDefault();
    }, { passive: false });
    const splitBtn = document.createElement("button");
    splitBtn.type = "button"; splitBtn.className = "ed-tools ed-split";
    splitBtn.title = "向右拆分编辑器 (Ctrl+\\)；按住 Alt 点击 = 向下拆分 (Alt+\\)";
    splitBtn.innerHTML = '<i class="bi bi-layout-split"></i>';
    // Alt+点击 = 向下拆分（与 VS Code 「向下拆分编辑器」对应）
    splitBtn.addEventListener("click", (e) => { e.stopPropagation(); splitEditor(gid, e.altKey ? "down" : "right"); });
    const toolsBtn = document.createElement("button");
    toolsBtn.type = "button"; toolsBtn.className = "ed-tools"; toolsBtn.title = "编辑器操作";
    toolsBtn.innerHTML = '<i class="bi bi-three-dots"></i>';
    toolsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      const key = "edtools" + gid;
      if (openMenuKey === key) closeDrop();
      else { closeDrop(); openEditorMenu(toolsBtn, gid); }
    });
    const wrap = document.createElement("div");
    wrap.className = "editor-host-wrap";
    const row = document.createElement("div");
    row.className = "tab-row";
    row.append(tbar, splitBtn, toolsBtn);
    el.append(row, wrap);
    setupGroupDrop(wrap, gid);
    setupGroupDrop(tbar, gid);
    return { el, tabbar: tbar, wrap };
  }
  // 分隔条拖动：文档级 mousemove/mouseup 只注册一次，避免每次重建布局都堆积监听器
  let _dragSep = null;
  document.addEventListener("mousemove", (e) => {
    if (!_dragSep) return;
    if (!(e.buttons & 1)) { const s = _dragSep; _dragSep = null; s.end(); return; }   // 左键已松开，结束拖动
    _dragSep.move(e);
  });
  document.addEventListener("mouseup", () => { if (_dragSep) { const s = _dragSep; _dragSep = null; s.end(); } });

  function makeGroupSplitter() {          // 行内：左右两块调宽度
    const sp = document.createElement("div");
    sp.className = "gsep"; sp.title = "拖动调整分屏宽度（双击恢复默认）";
    let sx = 0, wL = 0, total = 0;
    sp.addEventListener("mousedown", (e) => {
      if (!sp.previousElementSibling || !sp.nextElementSibling) return;
      sx = e.clientX; wL = sp.previousElementSibling.getBoundingClientRect().width;
      total = (sp.parentElement || edGroups).getBoundingClientRect().width;
      sp.classList.add("dragging"); document.body.classList.add("resizing-x");
      _dragSep = {
        move: (ev) => {
          const left = sp.previousElementSibling, right = sp.nextElementSibling;
          if (!left || !right) return;
          const pct = Math.min(80, Math.max(10, (wL + ev.clientX - sx) / total * 100));
          left.style.flex = "0 0 " + pct + "%";
          right.style.flex = "1 1 0";
        },
        end: () => { sp.classList.remove("dragging"); document.body.classList.remove("resizing-x"); },
      };
      e.preventDefault();
    });
    sp.addEventListener("dblclick", () => {
      if (sp.previousElementSibling) sp.previousElementSibling.style.flex = "";
      if (sp.nextElementSibling) sp.nextElementSibling.style.flex = "";
    });
    return sp;
  }
  function makeRowSplitter() {            // 行间：上下两块调高度
    const sp = document.createElement("div");
    sp.className = "gsep-h"; sp.title = "拖动调整上下分屏高度（双击恢复默认）";
    let sy = 0, hT = 0, total = 0;
    sp.addEventListener("mousedown", (e) => {
      if (!sp.previousElementSibling || !sp.nextElementSibling) return;
      sy = e.clientY; hT = sp.previousElementSibling.getBoundingClientRect().height;
      total = (sp.parentElement || edGroups).getBoundingClientRect().height;
      sp.classList.add("dragging"); document.body.classList.add("resizing-y");
      _dragSep = {
        move: (ev) => {
          const top = sp.previousElementSibling, bottom = sp.nextElementSibling;
          if (!top || !bottom) return;
          const pct = Math.min(85, Math.max(15, (hT + ev.clientY - sy) / total * 100));
          top.style.flex = "0 0 " + pct + "%";
          bottom.style.flex = "1 1 0";
        },
        end: () => { sp.classList.remove("dragging"); document.body.classList.remove("resizing-y"); },
      };
      e.preventDefault();
    });
    sp.addEventListener("dblclick", () => {
      if (sp.previousElementSibling) sp.previousElementSibling.style.flex = "";
      if (sp.nextElementSibling) sp.nextElementSibling.style.flex = "";
    });
    return sp;
  }
  // 组集合/排布变化时重建布局（复用已有组 DOM，尺寸设置得以保留），并把各标签内容区挂回所属组
  function rebuildGroups() {
    const rows = layoutRows();
    const flat = rows.flat();
    // 会话恢复中（或马上要恢复）先藏住欢迎页：避免「欢迎页 → 标签栏」整屏闪一次
    const waitingRestore = window.__ideRestoringSession || window.__ideRestorePending;
    welcome.style.display = (flat.length || waitingRestore) ? "none" : "flex";
    // 编辑区已关闭（只剩欢迎页）时，文件树不再保留高亮
    if (!flat.length && !waitingRestore) clearTreeSelHighlight();
    const key = rows.map(r => r.join("+")).join("|");
    if (key === builtGroupKey) return;
    builtGroupKey = key;
    edGroups.innerHTML = "";
    const next = new Map();
    rows.forEach((row, ri) => {
      if (ri > 0) edGroups.appendChild(makeRowSplitter());
      const rowEl = document.createElement("div");
      rowEl.className = "ed-row";
      row.forEach((gid, i) => {
        if (i > 0) rowEl.appendChild(makeGroupSplitter());
        let b = groupBundles.get(gid);
        if (!b) b = makeGroupDom(gid);
        next.set(gid, b);
        rowEl.appendChild(b.el);
      });
      edGroups.appendChild(rowEl);
    });
    groupBundles = next;
    edGroups.appendChild(welcome);   // innerHTML 清空会把 welcome 一并移除，需挂回
    tabs.forEach(mountHost);
    if (active && tabs.includes(active)) {
      groupBundles.forEach((b, gid) => b.el.classList.toggle("active-group", gid === active.group));
      if (active.cm) scheduleRefresh(active);
    }
  }
  // 打开/切换文件时，把激活标签滚进标签栏可视区（标签多时不再“藏在”滚动区域外）
  function scrollTabIntoView(tab) {
    // 恢复途中逐个标签激活会反复横向拖动标签栏（看起来就是「标签在左右滑动」），
    // 等恢复结束、顺序摆好之后再滚一次到当前标签
    if (window.__ideRestoringSession) return;
    const el = tab && tab.el, bar = el && el.parentElement;
    if (!el || !bar || bar.scrollWidth <= bar.clientWidth) return;
    const r = el.getBoundingClientRect(), br = bar.getBoundingClientRect();
    if (r.left < br.left) bar.scrollLeft -= (br.left - r.left);
    else if (r.right > br.right) bar.scrollLeft += (r.right - br.right);
  }
  /* 资源管理器联动：激活标签时在树中选中对应文件，并逐级展开未打开的祖先目录 */
  let revealSeq = 0;
  async function revealInTree(abs) {
    if (!ROOT || !abs || !abs.startsWith(ROOT + "/")) return;
    const seq = ++revealSeq;
    const segs = abs.slice(ROOT.length + 1).split("/");
    let base = ROOT;
    for (let i = 0; i < segs.length - 1; i++) {       // 逐级展开祖先目录
      base += "/" + segs[i];
      const row = [...explorerPanel.querySelectorAll(".tree-row")]
        .find(r => r.dataset.path === base && r.dataset.isdir === "1");
      if (!row) return;
      const kids = row.nextElementSibling;
      if (!kids || !kids.classList.contains("tree-children")) return;
      if (!kids.classList.contains("open")) {
        const twist = row.querySelector(".twist i");
        if (twist) twist.className = "bi bi-chevron-down";
        kids.classList.add("open");
        if (!kids._loaded) {
          kids._loaded = true;
          try { await loadChildren(kids._base, kids, (parseFloat(row.style.paddingLeft) - 8) / 14); }
          catch (_) { kids._loaded = false; return; }
        }
      }
      if (seq !== revealSeq) return;                    // 期间用户已切换其它文件，放弃本次
    }
    const target = [...explorerPanel.querySelectorAll(".tree-row")].find(r => r.dataset.path === abs);
    if (!target) return;
    document.querySelectorAll(".tree-row.selected").forEach(r => r.classList.remove("selected"));
    target.classList.add("selected");
    treeSel = { path: abs, name: segs[segs.length - 1], isDir: false };
    treeAnchor = abs;
    target.scrollIntoView({ block: "nearest" });
  }

  // 浏览器标签页标题实时跟随当前激活标签：如「在线项目 IDE — 设置」；
  // 没有激活标签（全部关闭）时回退为纯「在线项目 IDE」。
  // cleanTabName 用于剥掉差异标签的 @提交哈希等后缀，与标签栏显示保持一致
  function syncDocTitle() {
    document.title = active && active.name
      ? "在线项目 IDE — " + cleanTabName(active.name, active.path)
      : "在线项目 IDE";
  }

  /* ---------- 用户切换标签节流（防快速来回点标签/箭头把页面拖卡） ----------
     问题：反复快速点标签栏里的两个标签（或右上角 ← →）时，每次点击都会完整执行一遍
     activate：mountHost / 切类 / CodeMirror refresh / 文件树 revealInTree / 各插件 onActivate…
     极短时间叠加大量重活容易让主线程忙不过来，表现为网页卡死。
     做法：相邻两次「用户主动切换」至少间隔一个冷却时间；冷却期内的多次点击合并成一个
     待切目标（只保留最后一次），冷却结束只切一次，既限制频率又不丢最后一次点击。
     冷却时间按上一次切换的实测耗时（量到下一帧绘制完成）自适应：
     慢机器上切换本身要花上百毫秒时，自动拉长间隔，给浏览器留出处理输入 / 绘制的时间，
     避免连续点击把主线程占满。对正常操作（间隔 >150ms 且切换很快）完全无感。
     程序内部调用 activate（打开文件、恢复会话、关闭兜底等）不受此限制。 */
  const TAB_SWITCH_MIN_MS = 150;
  const TAB_SWITCH_MAX_MS = 600;
  let lastUserSwitchAt = 0;
  let lastSwitchCostMs = 0;
  let pendingSwitchTab = null;
  let pendingSwitchTimer = 0;

  function switchNowMs() {
    try { return (typeof performance !== "undefined" && performance.now) ? performance.now() : Date.now(); }
    catch (_) { return Date.now(); }
  }
  function userSwitchCooldown() {
    // 约 2.5 倍于上次切换的实测耗时：连续点击时主线程占用不超过一半左右，
    // 剩余时间给点击响应与画面绘制（正常机器上切换很快，150ms 下限主导，基本无感）
    return Math.min(TAB_SWITCH_MAX_MS,
      Math.max(TAB_SWITCH_MIN_MS, Math.round(lastSwitchCostMs * 2.5)));
  }
  /* 切换耗时的实测：不只看 activate 同步返回的时间，而是量到「下一帧绘制完成」——
     资源管理器高亮、CodeMirror 延迟 refresh、布局重算等都在切完后才发生，只量同步部分会低估 */
  let switchCostSeq = 0;
  function scheduleSwitchCostProbe(startAt) {
    const seq = ++switchCostSeq;
    const finish = () => {
      if (seq !== switchCostSeq) return;       // 期间已发生更新的切换，本次测量作废
      if (document.hidden) return;
      const wall = Math.max(0, switchNowMs() - startAt);
      lastSwitchCostMs = Math.max(0, wall - 16);   // 扣掉正常的一帧间隔
    };
    try {
      requestAnimationFrame(function () {
        setTimeout(finish, 0);
      });
    } catch (_) { finish(); }
  }

  function doUserSwitch(tab) {
    if (!tab) return;
    // 目标已经是当前激活标签：没有可见变化，跳过节流冷却后的整套 activate
    //（否则快速来回点时会出现「冷却结束又重激活一次当前标签」的白干）
    if (active === tab) {
      pendingSwitchTab = null;
      window.__ideSwitchPending = false;
      window.__ideNavSeq = (window.__ideNavSeq || 0) + 1;   // 点击已受理（停留在当前标签），避免被点击探针误判为 deadclick
      if (typeof tab.onUserClick === "function") {
        try { tab.onUserClick(); } catch (_) {}
      }
      return;
    }
    const t0 = switchNowMs();
    try { activate(tab); }
    finally {
      lastSwitchCostMs = Math.max(0, switchNowMs() - t0);
      lastUserSwitchAt = Date.now();
      window.__ideSwitchPending = false;
    }
    scheduleSwitchCostProbe(t0);
    // 「仅用户点击标签才执行」的钩子（SSH 占位标签靠它建连）；
    // 注意：不能在 activate 通用钩子 onActivate 里做，会话恢复 / 兜底激活不该建连
    if (typeof tab.onUserClick === "function") {
      try { tab.onUserClick(); } catch (_) {}
    }
  }

  function requestUserSwitch(tab) {
    if (!tab) return;
    if (tabs.indexOf(tab) < 0) return;
    // 点击当前已激活标签：没有可见变化，直接受理（取消尚未执行的其它切换目标），
    // 不进入冷却排队，也不重复执行整套 activate
    if (tab === active) {
      if (pendingSwitchTimer) { clearTimeout(pendingSwitchTimer); pendingSwitchTimer = 0; }
      pendingSwitchTab = null;
      window.__ideSwitchPending = false;
      window.__ideNavSeq = (window.__ideNavSeq || 0) + 1;
      if (typeof tab.onUserClick === "function") {
        try { tab.onUserClick(); } catch (_) {}
      }
      return;
    }
    const now = Date.now();
    const cooldown = userSwitchCooldown();
    const gap = now - lastUserSwitchAt;
    if (gap >= cooldown) {
      if (pendingSwitchTimer) { clearTimeout(pendingSwitchTimer); pendingSwitchTimer = 0; }
      pendingSwitchTab = null;
      window.__ideSwitchPending = false;
      doUserSwitch(tab);
      return;
    }
    // 冷却期内：只记住最后一个目标，冷却结束后统一切一次
    pendingSwitchTab = tab;
    if (pendingSwitchTimer) return;
    window.__ideSwitchPending = true;   // 供点击探测判断「切换还在冷却队列里」，避免慢设备上误报 deadclick
    pendingSwitchTimer = setTimeout(function () {
      pendingSwitchTimer = 0;
      const t = pendingSwitchTab;
      pendingSwitchTab = null;
      if (!t || tabs.indexOf(t) < 0) { window.__ideSwitchPending = false; return; }   // 期间目标标签已被关闭
      doUserSwitch(t);
    }, Math.max(0, cooldown - gap));
  }
  // 供 14_ 的导航箭头（← →）复用同一节流入口
  window.__ideRequestUserSwitch = requestUserSwitch;

  // 每一步单独兜底：某个子系统（树高亮 / 查找面板 / 插件钩子…）抛错不能中断切换，
  // 否则「点了标签/箭头没反应」会一直持续下去，整页看起来像卡死。
  function activateStep(tag, fn) {
    try { return fn(); } catch (e) {
      try { if (window.__ideDiag) window.__ideDiag("activate", {
        step: tag, err: String((e && e.message) || e).slice(0, 200),
        stack: e && e.stack ? String(e.stack).split("\n").slice(0, 4).join(" | ").slice(0, 700) : "",
        active: window.__ideLastActive || "",
      }); } catch (_) {}
    }
  }

  /* 切换后的「非立刻可见」刷新合并：树高亮 / 树脏标 / 查找结果 / 侧栏标记等
     放到下一轮事件循环统一执行，期间又切换了就直接跳过（交给最后一次切换的任务）。
     这样快速来回点时，点击处理本身只做「显示哪个编辑器」这件必须同步完成的事。 */
  let postActivateTimer = 0;
  let postActivateTab = null;
  function schedulePostActivate(tab) {
    postActivateTab = tab;
    if (postActivateTimer) return;
    postActivateTimer = setTimeout(function () {
      postActivateTimer = 0;
      const t = postActivateTab;
      postActivateTab = null;
      if (!t || active !== t) return;
      const step = activateStep;
      step("dirty", () => refreshTreeDirty());
      step("ff", () => ffOnTabChange());
      step("reveal", () => revealInTree(t.path));   // 树列表跟随当前打开的文件高亮
      step("dbc", () => { if (typeof dbcSyncOpenMarks === "function") dbcSyncOpenMarks(); });   // 数据库侧栏高亮跟随当前标签
      step("api", () => { if (typeof apiSyncOpenMarks === "function") apiSyncOpenMarks(); });   // API 调试侧栏高亮跟随当前标签
      step("fm", () => { if (typeof fmSyncOpenMarks === "function") fmSyncOpenMarks(); });      // 文件夹管理器侧栏高亮跟随当前标签
      step("ssh", () => { if (typeof sshSyncOpenMarks === "function") sshSyncOpenMarks(); });   // SSH 终端侧栏高亮跟随当前标签
    }, 0);
  }

  /* 浏览器标签页标题同步合并：document.title 赋值会触发一次样式/文本更新，
     在节点多 + 慢设备上开销明显；快速来回切时没必要每个中间标签都改一次标题，
     停止切换 100ms 后再按最终激活标签更新一次。 */
  let docTitleTimer = 0;
  function scheduleDocTitleSync() {
    if (docTitleTimer) clearTimeout(docTitleTimer);
    docTitleTimer = setTimeout(function () {
      docTitleTimer = 0;
      activateStep("title", () => syncDocTitle());
    }, 100);
  }

  function activate(tab) {
    if (!tab) return;
    try { window.__ideLastActive = (tab.name || "") + " | " + (tab.path || ""); } catch (_) {}
    const step = activateStep;
    step("mountHost", () => mountHost(tab));   // 编辑器容器必须先在所属组里，切换才会真正显示内容
    step("tabClass", () => tabs.forEach(t => {
      if (t === tab || t.group !== tab.group) return;
      if (t.host) t.host.classList.remove("active");
      if (t.el) t.el.classList.remove("active");
      cancelRefresh(t);   // 已隐藏的标签不再排队 CodeMirror refresh
    }));
    step("showHost", () => { if (tab.host) tab.host.classList.add("active"); if (tab.el) tab.el.classList.add("active"); });
    active = tab; curGroup = tab.group; groupActive.set(tab.group, tab);
    window.__ideNavSeq = (window.__ideNavSeq || 0) + 1;   // 激活序号：点击探针据此判断「点了有没有反应」
    // 拆分按钮只跟当前激活组走
    step("groupActive", () => groupBundles.forEach((b, gid) => b.el.classList.toggle("active-group", gid === tab.group)));
    // 切换显示后重绘，修正隐藏期间创建/变更导致的尺寸测量偏差
    step("refresh", () => scheduleRefresh(tab));
    // SSH 终端：面包屑 / 状态栏显示「SSH 终端 / 连接名」，
    // 否则会把 \u0000ssh:<id> 原样画出来（开头的 \u0000 控制字符显示成一个方框）
    step("crumbs", () => {
      if (String(tab.path || "").indexOf("\u0000ssh:") === 0) renderBreadcrumbs("SSH 终端/" + (tab.name || ""));
      else renderBreadcrumbs(tab.displayPath || tab.path);
    });
    step("status", () => updateStatus());
    step("scrollTab", () => scrollTabIntoView(tab));
    step("saveSession", () => scheduleSessionSaveTabs());
    // 广播「当前标签已切换」给插件（状态栏自定义项、面板等据此刷新）
    step("emit", () => ideEmit("activeTabChanged", {
      path: tab.path, name: tab.name, group: tab.group, pluginView: !!tab.pluginView
    }));
    step("onActivate", () => { if (active && typeof active.onActivate === "function") active.onActivate(); });
    step("runner", () => { if (typeof runnerViewOnActivate === "function") runnerViewOnActivate(); });
    step("fmActivate", () => { if (active && typeof active.onFmActivate === "function") active.onFmActivate(); });
    step("navSync", () => { if (typeof window.__ideNavSync === "function") window.__ideNavSync(); });  // 校准 ← → 可用状态
    schedulePostActivate(tab);   // 树高亮 / 树脏标 / 查找面板 / 侧栏高亮：合并到下一轮事件循环
    scheduleDocTitleSync();      // 浏览器标签页标题：合并防抖
  }
  async function closeTab(tab) {
    const i = tabs.indexOf(tab);
    if (i < 0) return;
    if (tab.dirty && !(await uiConfirm("关闭标签", "文件 " + tab.name + " 有未保存的修改，确定不保存并关闭？", "不保存并关闭", true))) return;
    // 自定义标签（如插件视图）的关闭钩子：可异步，返回 false 可取消关闭
    if (typeof tab.onBeforeClose === "function") {
      let ok = true;
      try { ok = await tab.onBeforeClose(); } catch (e) { console.error(e); }
      if (ok === false) return;
    }
    const g = tab.group;
    cancelRefresh(tab);
    tab.host.remove(); tabs.splice(i, 1);
    renderTabsAll();
    if (active === tab || groupActive.get(g) === tab) {
      const rest = tabs.filter(t => t.group === g);
      const next = rest[rest.length - 1] || tabs[tabs.length - 1] || null;
      if (next) activate(next);
      else { active = null; groupActive.delete(g); curGroup = 0; $("breadcrumbs").innerHTML = ""; updateStatus(); ffClose(); syncDocTitle(); }
    }
    sessionSaveTabs();
    renderWelcomeExtra();   // 空编辑器时欢迎页重新可见，刷新最近打开 / 扩展入口
    ideEmit("fileClosed", { path: tab.path, name: tab.name });   // 广播给插件
  }

  // URL 带 ?file= 时自动打开该文件：延迟到所有脚本执行完，
  // 确保 openFile 与各编辑器模块（表格 / IPTV / 视频）都已就绪
  if (INITIAL_FILE) {
    setTimeout(function () {
      try { openFile(INITIAL_FILE, baseName(INITIAL_FILE)); }
      catch (e) { console.error("打开 URL 指定文件失败", e); }
    }, 0);
  }

