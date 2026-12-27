/* ==================================================================
   下载中心（编辑器区域标签页）
     · 任务：可视化勾选任意文件 / 文件夹 → 打包 → 下载，实时进度 / 速度 / 剩余时间；
     · 记录：全部下载历史，支持搜索 / 筛选 / 分页 / 导出 CSV / 清空；
     · 设置：默认下载目录（可视化选择）、断点续传、并发、限速、压缩级别、自动清理、标题违规字打码；
     · 续传：后端 /api/dl/stream/<id> 支持 Range（206），前端按已下载字节续传；
            浏览器支持 File System Access API 时用「另存为」句柄，可真正写盘续写。
     须放在 16_（关闭大 IIFE）之前，复用闭包内的 $ / esc / toast / findTab / tabs /
     activate / renderTabsAll / curGroup / currentWrap / edGroups / uiPrompt / uiConfirm。
   ================================================================== */
const DL_VIEW_PATH = "\u0000downloads";
const DL_ACTIVE = ["pending", "building", "ready", "downloading", "paused"];

const DL = {
  tasks: [], items: [], total: 0, page: 1, pages: 1, kw: "", status: "all",
  stats: {}, cfg: null, usage: null, tab: "act", sideTab: "all",
  running: {},          // 传输中：id -> {ctrl, bytes, total, speed, writable, useFs, chunks}
  handles: {},          // id -> FileSystemFileHandle（本页会话内有效）
  sel: {},              // 记录多选：id -> 1（仅当前列表内的选中项有效）
  pendingAuto: [],      // 新建后待自动开始的任务 id
  notify: null,         // 下载通知配置（/api/dl/notify）
  renamingId: "",       // 正在行内改名的任务 id（改名期间暂停列表重建，避免输入框失焦）
  maskTrie: null,       // 标题违规词前缀树（内置词库 + 自定义补充词）
  maskBaseText: "",     // 内置词库原文（自定义词变化时重建前缀树用）
  poll: null, view: "tasks", pick: null,
};

/* 注册侧栏面板（与 SSH / V2Ray 同一套做法：panels[id] 指向 .side-panel 的 id） */
if (typeof panels !== "undefined") panels.downloads = "downloadsPanel";
if (typeof titles !== "undefined") titles.downloads = "下载中心";

/* ---------------- 工具 ---------------- */
function dlA(s) { return esc(s).replace(/"/g, "&quot;"); }

/* ==================================================================
   标题违规字打码（✴）：开启设置 mask_title 后，把下载标题 / 来源中命中的
   违规词按字替换为 ✴。词库来自 /static/sensitive_words.txt（UTF-8，每行一词，
   # 开头为注释），仅在界面显示层替换，不改真实文件名、不写入记录、不影响复制。
   ================================================================== */
const DL_MASK_CHAR = "✴";
function dlMaskActive() { return !!(DL.cfg && DL.cfg.mask_title) && !!DL.maskTrie; }
function dlParseMaskWords(text) {
  const root = Object.create(null);
  let maxLen = 0, count = 0;
  String(text || "").split(/\r?\n/).forEach(function (line) {
    if (!line || line.charAt(0) === "#") return;
    line.split(/[,，、\s]+/).forEach(function (part) {
      const w = part.trim().toLowerCase();
      if (!w || w.length < 1 || (/^[\x00-\x7f]+$/.test(w) && w.length < 4)) return;  // 纯 ASCII 至少 4 字符，避免误伤 mp4 等
      let node = root;
      for (let i = 0; i < w.length; i++) {
        const ch = w.charAt(i);
        node = node[ch] || (node[ch] = Object.create(null));
      }
      if (!node.__end) { node.__end = 1; count++; }
      if (w.length > maxLen) maxLen = w.length;
    });
  });
  return { root: root, maxLen: maxLen, count: count };
}
let dlMaskLoading = null;
function dlBuildMaskTrie(extra) {
  DL.maskTrie = dlParseMaskWords((DL.maskBaseText || "") + "\n" + String(extra || ""));
  return DL.maskTrie;
}
/* 供其它模块（如设置 → 播放器）读取共用打码设置并加载词库 */
function dlMaskLoadCfg() {
  return fetch("/api/dl/settings", { credentials: "same-origin" })
    .then(function (r) { return r && r.ok ? r.json() : null; })
    .then(function (d) {
      if (d && d.settings) DL.cfg = d.settings;
      return DL.cfg;
    })
    .catch(function () { return DL.cfg; });
}
function dlEnsureMaskWords() {
  if (!DL.cfg || !DL.cfg.mask_title) return Promise.resolve(false);
  if (DL.maskTrie) {
    // 自定义补充词变化时重建（以已加载词库原文作缓存键）
    if (DL.maskTrie._extra !== (DL.cfg.mask_extra || "")) {
      DL.maskTrie = dlBuildMaskTrie(DL.cfg.mask_extra);
      DL.maskTrie._extra = DL.cfg.mask_extra || "";
    }
    return Promise.resolve(true);
  }
  if (dlMaskLoading) return dlMaskLoading;
  dlMaskLoading = fetch("/static/sensitive_words.txt", { cache: "force-cache" })
    .then(function (r) { return r && r.ok ? r.text() : ""; })
    .then(function (txt) {
      DL.maskBaseText = txt;
      DL.maskTrie = dlBuildMaskTrie(DL.cfg && DL.cfg.mask_extra);
      DL.maskTrie._extra = (DL.cfg && DL.cfg.mask_extra) || "";
      return DL.maskTrie.count > 0;
    })
    .catch(function () { return false; })
    .then(function (ok) { dlMaskLoading = null; return ok; });
  return dlMaskLoading;
}
function dlMaskTitle(s) {
  if (!dlMaskActive() || s == null) return s;
  const str = String(s);
  if (!str) return str;
  const low = str.toLowerCase(), root = DL.maskTrie.root, maxLen = DL.maskTrie.maxLen;
  let out = "", i = 0, hit = false;
  while (i < str.length) {
    let node = root, m = 0;
    for (let j = i; j < str.length && j - i < maxLen; j++) {
      node = node[low.charAt(j)];
      if (!node) break;
      if (node.__end) m = j - i + 1;    // 最长匹配优先，避免短词先截断
    }
    if (m) { out += DL_MASK_CHAR.repeat(m); i += m; hit = true; }
    else { out += str.charAt(i); i++; }
  }
  if (!hit) return str;
  // 严格模式：命中任意违规词就把整个标题打码（保留扩展名便于识别文件类型），
  // 防止人名、编号等未收录的上下文继续泄漏
  if (DL.cfg && DL.cfg.mask_strict) {
    const m = /(\.[a-z0-9]{1,8})$/i.exec(str);
    return DL_MASK_CHAR.repeat(m ? str.length - m[0].length : str.length) + (m ? m[0] : "");
  }
  return out;
}
function dlMaskA(s) { return dlA(dlMaskTitle(s)); }
function dlMaskRefresh() {
  if (DL.view === "tasks") dlRenderTasks();
  else if (DL.view === "records") dlRenderRecords();
  if (dlSideVisible()) dlSideRender();
  // 播放器模块的播放记录 / 流量列表共用同一套违规字打码设置
  if (typeof window.__idePlayerMaskRefresh === "function") window.__idePlayerMaskRefresh();
}

/* ==================================================================
   自定义下拉框：原生 <select> 只留作数据源（.value / change / data-cfg 全部照旧），
   收起态与展开菜单换成自绘样式，不再出现各系统原生弹层的白底 / 粗边框。
   ================================================================== */
function dlcSelSync(sel) {
  const wrap = sel && sel._dlcWrap;
  if (!wrap) return;
  const opt = sel.options[sel.selectedIndex] || null;
  const tx = wrap.querySelector(".dlc-sel-tx");
  if (tx) tx.textContent = opt ? String(opt.textContent || "").trim() : "";
  const dis = !!sel.disabled;
  wrap.classList.toggle("disabled", dis);
  const btn = wrap.querySelector(".dlc-sel-btn");
  if (btn) { btn.disabled = dis; btn.setAttribute("aria-disabled", dis ? "true" : "false"); }
  wrap.querySelectorAll(".dlc-sel-opt").forEach(function (b) {
    const on = b.dataset.v === sel.value;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
}

/* 把 root 内还没升级过的 select 包成自绘下拉（幂等，可重复调用） */
function dlcSelUpgrade(root) {
  const scope = root || document.getElementById("dlCenter");
  if (!scope || !scope.querySelectorAll) return;
  scope.querySelectorAll("select").forEach(function (sel) {
    if (sel._dlcWrap) { dlcSelSync(sel); return; }
    // 弹框底部 HTML 会被缓存后整段 innerHTML 还原：里面带着旧的组件节点，
    // 这里先摘掉，避免一个 select 套出两层自绘菜单
    if (sel.classList.contains("dlc-sel-native")) {
      const stale = sel.nextElementSibling;
      if (stale && stale.classList.contains("dlc-sel")) stale.remove();
      sel.classList.remove("dlc-sel-native");
    }
    const wrap = document.createElement("div");
    wrap.className = "dlc-sel";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "dlc-sel-btn";
    btn.setAttribute("aria-haspopup", "listbox");
    btn.setAttribute("aria-expanded", "false");
    btn.innerHTML = '<span class="dlc-sel-tx"></span><i class="bi bi-chevron-down"></i>';
    const menu = document.createElement("div");
    menu.className = "dlc-sel-menu";
    menu.setAttribute("role", "listbox");
    Array.from(sel.options).forEach(function (o) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "dlc-sel-opt";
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
    sel.classList.add("dlc-sel-native");
    sel.tabIndex = -1;                       // 焦点交给自绘按钮
    sel._dlcWrap = wrap;
    sel._dlcSync = function () { dlcSelSync(sel); };
    wrap._dlcSel = sel;
    sel.addEventListener("change", function () { dlcSelSync(sel); });
    // 点字段标题（label）不要激活隐藏的原生 select
    const field = sel.closest("label");
    if (field) {
      field.classList.add("dlc-sel-field");
      field.addEventListener("click", function (e) {
        if (e.target.closest(".dlc-sel") || sel.disabled) return;
        e.preventDefault();
        if (wrap.classList.contains("open")) dlcSelCloseOne(wrap);
        else dlcSelOpen(wrap);
      });
    }
    dlcSelSync(sel);
  });
}

function dlcSelCloseOne(wrap) {
  if (!wrap) return;
  wrap.classList.remove("open", "up");
  const btn = wrap.querySelector(".dlc-sel-btn");
  if (btn) btn.setAttribute("aria-expanded", "false");
  wrap.querySelectorAll(".dlc-sel-opt.kb").forEach(function (b) { b.classList.remove("kb"); });
}
function dlcSelCloseAll(except) {
  document.querySelectorAll(".dlc-sel.open").forEach(function (w) {
    if (w !== except) dlcSelCloseOne(w);
  });
}
/* 菜单按最长选项自适应，避免长文案被省略号截断 */
function dlcSelMenuWidth(menu, btnWidth) {
  const opt = menu.querySelector(".dlc-sel-opt");
  const ctx = document.createElement("canvas").getContext("2d");
  if (ctx && opt) ctx.font = getComputedStyle(opt).font || "12px sans-serif";
  let w = 0;
  menu.querySelectorAll(".dlc-sel-opt > span").forEach(function (sp) {
    if (ctx) w = Math.max(w, ctx.measureText(sp.textContent || "").width);
  });
  const cap = Math.max(150, Math.min(360, window.innerWidth - 16));
  return Math.min(cap, Math.max(Math.round(btnWidth), Math.ceil(w) + 76, 150));
}
function dlcSelOpen(wrap) {
  const sel = wrap._dlcSel;
  if (!sel || sel.disabled) return;
  dlcSelSync(sel);
  dlcSelCloseAll(wrap);
  const btn = wrap.querySelector(".dlc-sel-btn");
  const menu = wrap.querySelector(".dlc-sel-menu");
  wrap.classList.add("open");
  btn.setAttribute("aria-expanded", "true");
  const r = btn.getBoundingClientRect();
  const width = dlcSelMenuWidth(menu, r.width);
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
  const cur = menu.querySelector(".dlc-sel-opt.on") || menu.querySelector(".dlc-sel-opt");
  if (cur) cur.classList.add("kb");
}

document.addEventListener("click", function (e) {
  const t = e.target;
  if (!t || !t.closest) { dlcSelCloseAll(); return; }
  const opt = t.closest(".dlc-sel-opt");
  if (opt && !opt.disabled) {
    const wrap = opt.closest(".dlc-sel");
    const sel = wrap && wrap._dlcSel;
    if (sel) {
      sel.value = opt.dataset.v;
      sel.dispatchEvent(new Event("change", { bubbles: true }));
      dlcSelSync(sel);
    }
    dlcSelCloseOne(wrap);
    return;
  }
  const btn = t.closest(".dlc-sel-btn");
  if (btn) {
    const wrap = btn.closest(".dlc-sel");
    if (!wrap) return;
    if (wrap.classList.contains("open")) dlcSelCloseOne(wrap);
    else dlcSelOpen(wrap);
    return;
  }
  if (t.closest(".dlc-sel-field")) return;
  if (!t.closest(".dlc-sel")) dlcSelCloseAll();
});
/* 捕获阶段：下拉展开时 Esc 先收起菜单，不关掉整个弹窗 */
document.addEventListener("keydown", function (e) {
  const open = document.querySelector(".dlc-sel.open");
  if (!open) return;
  const opts = Array.from(open.querySelectorAll(".dlc-sel-opt:not([disabled])"));
  const cur = open.querySelector(".dlc-sel-opt.kb");
  if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    dlcSelCloseOne(open);
    const b = open.querySelector(".dlc-sel-btn");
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
  if (t && t.nodeType === 1 && t.closest && t.closest(".dlc-sel-menu")) return;
  dlcSelCloseAll();
}, true);
window.addEventListener("resize", function () { dlcSelCloseAll(); });
/* 下载文件名规则：留空 = 服务端自动识别；填了就必须符合通用命名规则，
   否则保存到磁盘时会被系统 / 服务端静默改名，这里提前拦住。返回错误文案，空串=合法。 */
function dlNameErr(name) {
  const s = String(name == null ? "" : name);
  if (!s.trim()) return "";                                   // 留空：自动识别
  if (s.length > 180) return "文件名最多 180 个字符（当前 " + s.length + " 个）";
  const bad = s.match(/[\\/:*?"<>|]/g);
  if (bad) return "不能包含 " + Array.from(new Set(bad)).join(" ") + " 这些字符";
  if (/[\u0000-\u001f\u007f]/.test(s)) return "不能包含换行、制表符等控制字符";
  if (/^[. ]/.test(s)) return "开头不能是空格或点号";
  if (/[. ]$/.test(s)) return "结尾不能是空格或点号";
  if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$/i.test(s)) return "「" + s + "」是系统保留名，请换一个";
  return "";
}
/* 兜底清洗：来源文件名（探测到的 Content-Disposition 名）里带非法字符时先净化再填入 */
function dlNameClean(name) {
  return String(name || "").replace(/[\\/:*?"<>|\u0000-\u001f\u007f]/g, "")
    .replace(/^[. ]+/, "").replace(/[. ]+$/, "").slice(0, 180);
}
/* 把链接框内容拆成链接列表（换行分隔；逗号仅在后接协议头时才算分隔符） */
function dlUrlLines(raw) {
  const urls = [];
  String(raw || "").split(/[\r\n]+/).forEach(function (line) {
    line.split(/,(?=\s*(?:https?|ftp|magnet):)/).forEach(function (s) {
      const t = s.trim();
      if (t) urls.push(t);
    });
  });
  return urls;
}
/* 自动解析形如 {"title":"标题","uri":"https://..."} 的字符串：
   支持单个对象、对象数组、多行 / 多个对象及普通链接混排；matched=false 时按普通链接处理。 */
function dlParseLinkMeta(raw) {
  const text = String(raw == null ? "" : raw).trim();
  const urls = [], titles = [];
  let matched = false;
  if (!text) return { urls: urls, titles: titles, matched: matched };

  const one = function (v) {
    if (!v || typeof v !== "object" || Array.isArray(v)) return null;
    const u = v.uri || v.url || v.link || v.href || v.src || v.download_url || v.downloadUrl;
    if (typeof u !== "string" || !/^(?:https?|ftp|magnet):/i.test(u.trim())) return null;
    const t = v.title || v.name || v.filename || v.fileName || v.file_name || v.file;
    return { url: u.trim(), title: typeof t === "string" ? dlNameClean(t) : "" };
  };
  const collect = function (v) {
    if (!v || typeof v !== "object") return;
    const it = one(v);
    if (it) {
      matched = true;
      urls.push(it.url);
      if (it.title) titles.push(it.title);
      return;
    }
    Object.keys(v).forEach(function (k) { collect(v[k]); });   // 支持 {"data":{...}} 这类嵌套
  };

  let candidates;
  try {
    const d = JSON.parse(text);
    candidates = Array.isArray(d) ? d : [d];
  } catch (_) {
    candidates = [];
    String(raw).split(/[\r\n]+/).forEach(function (line) {
      const t = line.trim();
      if (!t) return;
      try {
        const d = JSON.parse(t);
        candidates = candidates.concat(Array.isArray(d) ? d : [d]);
        return;
      } catch (_) { }
      const chunks = t.match(/\{[^{}]*\}/g) || [];            // 一行里夹着多个 JSON 对象
      chunks.forEach(function (chunk) {
        try { candidates.push(JSON.parse(chunk)); } catch (_) { }
      });
      if (!chunks.length) candidates.push(t);
    });
  }
  candidates.forEach(function (c) {
    if (typeof c === "string") {
      const t = c.trim();
      if (t.charAt(0) === "{" || t.charAt(0) === "[") {
        try { collect(JSON.parse(t)); return; } catch (_) { }   // 字符串里又套了一层 JSON
      }
      if (/^(?:https?|ftp|magnet):/i.test(t)) urls.push(t);
      return;
    }
    collect(c);
  });
  return { urls: urls, titles: titles, matched: matched };
}
/* 把链接框里的 JSON 规范化成纯链接；标题自动填入文件名（用户手改过则不覆盖）。 */
function dlUrlApplyTitle(title) {
  const P = DL.pick;
  const t = dlNameClean(title);
  if (!P || !t) return false;
  if (P.urlName && P.urlName !== P.autoTitle) return false;
  P.urlName = t;
  P.autoTitle = t;
  const nm = document.getElementById("dlPkUrlName");
  if (nm) nm.value = t;
  return true;
}
function dlUrlResolve() {
  const P = DL.pick;
  const raw = P ? (P.url || "") : "";
  const meta = dlParseLinkMeta(raw);
  const urls = (meta.matched && meta.urls.length) ? meta.urls : dlUrlLines(raw);
  if (meta.matched && meta.urls.length) {
    const norm = urls.join("\n");
    if (P && P.url !== norm) P.url = norm;
    const ta = document.getElementById("dlPkUrl");
    if (ta && ta.value !== norm) ta.value = norm;
    if (urls.length === 1) dlUrlApplyTitle(meta.titles[0] || "");
  }
  return { urls: urls, meta: meta };
}
function dlUrlParseHint(r) {
  return '<span style="color:var(--dlc-ok)"><i class="bi bi-magic"></i> 已自动解析 ' +
    r.urls.length + ' 个下载链接' +
    (r.urls.length === 1 && r.meta.titles.length
      ? '，标题「' + esc(r.meta.titles[0]) + '」已填入文件名'
      : (r.urls.length > 1 ? '（批量下载按链接自动命名）' : '')) + '</span>';
}
/* 粘贴 JSON 或手动点「解析」时走这里：输入框 / 状态 / 提示一次性同步。 */
function dlUrlParseApply(meta) {
  const P = DL.pick;
  if (!P || !meta || !meta.matched || !meta.urls.length) return false;
  const norm = meta.urls.join("\n");
  P.url = norm;
  const ta = document.getElementById("dlPkUrl");
  if (ta) ta.value = norm;
  if (meta.urls.length === 1) dlUrlApplyTitle(meta.titles[0] || "");
  const box = document.getElementById("dlPkUrlInfo");
  const hint = dlUrlParseHint({ urls: meta.urls, meta: meta });
  if (box) box.innerHTML = hint;
  P.probeInfo = hint;
  dlUrlNameCheck();
  return true;
}
function dlUrlParseNow() {
  const P = DL.pick;
  if (!P) return;
  if (!dlUrlParseApply(dlParseLinkMeta(P.url))) toast("未识别到 JSON 中的标题 / 链接", "warn");
}
function dlSize(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  const u = ["KB", "MB", "GB", "TB"];
  let i = -1;
  do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
  return (n < 10 ? n.toFixed(2) : n.toFixed(1)) + " " + u[i];
}
function dlSpeed(bps) { return (Number(bps) || 0) < 1 ? "" : dlSize(bps) + "/s"; }
function dlEta(sec) {
  if (!isFinite(sec) || sec <= 0) return "";
  if (sec < 60) return Math.ceil(sec) + " 秒";
  if (sec < 3600) return Math.floor(sec / 60) + " 分 " + Math.round(sec % 60) + " 秒";
  return Math.floor(sec / 3600) + " 小时 " + Math.round((sec % 3600) / 60) + " 分";
}
function dlIcon(task) {
  if (task.kind === "zip") return { i: "bi-file-earmark-zip", cls: "zip" };
  if (task.kind === "text") return { i: "bi-file-earmark-text", cls: "txt" };
  if (task.kind === "torrent") return { i: "bi-magnet", cls: "txt" };
  // 先按文件名扩展名识别（url / hls 任务的文件名可能是 xxx.mp4，不该显示地球）
  const ext = String(task.name || "").split(".").pop().toLowerCase();
  if (["mp4", "mkv", "webm", "avi", "mov", "flv"].indexOf(ext) >= 0) return { i: "bi-film", cls: "" };
  if (["mp3", "wav", "flac", "aac", "m4a", "ogg"].indexOf(ext) >= 0) return { i: "bi-music-note-beamed", cls: "" };
  if (["png", "jpg", "jpeg", "gif", "webp", "svg", "bmp"].indexOf(ext) >= 0) return { i: "bi-image", cls: "" };
  if (["zip", "rar", "7z", "tar", "gz"].indexOf(ext) >= 0) return { i: "bi-file-earmark-zip", cls: "zip" };
  if (["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx"].indexOf(ext) >= 0) return { i: "bi-file-earmark-text", cls: "txt" };
  if (task.kind === "url" || task.kind === "hls") return { i: "bi-globe2", cls: "" };
  return { i: "bi-file-earmark", cls: "" };
}
function dlStatusText(s, t) {
  if (t && t.exists === false && (s === "ready" || s === "done"))
    s = "cleaned";                                       // 产物文件已被删除 → 不再叫「已完成」
  else if (s === "ready" && t && dlIsRemote(t)) s = "done";   // 远程任务就绪 = 服务器端已完成
  return ({ pending: "排队中", building: "打包中", ready: "待下载", downloading: "下载中",
            paused: "已暂停", done: "已完成", failed: "失败", canceled: "已取消",
            probing: "解析中", merging: "合并中", cleaned: "文件已清理" })[s] || s;
}
/* 网络下载（服务器多线程抓取）与本地任务的区别 */
function dlIsRemote(t) { return !!t && (t.kind === "url" || t.kind === "torrent" || t.kind === "hls"); }
function dlDur(sec) {
  sec = Math.max(0, Math.round(Number(sec) || 0));
  const p = function (n) { return (n < 10 ? "0" : "") + n; };
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return h ? h + ":" + p(m) + ":" + p(s) : m + ":" + p(s);
}
function dlSrvPhase(t) {
  return dlIsRemote(t) && ["probing", "downloading", "merging"].indexOf(t.status) >= 0;
}
function dlSrvView(t) {
  /* 服务器端进度还值得展示：正在抓取、暂停在中间，或服务器已就绪（显示 100%） */
  if (!dlIsRemote(t)) return false;
  if (dlSrvPhase(t)) return true;
  if (t.status === "ready" || t.status === "done") return (t.srv_size || 0) > 0;
  return t.status === "paused" && (t.srv_done || 0) > 0 &&
    ((t.srv_size || 0) === 0 || (t.srv_done || 0) < (t.srv_size || 0));
}
/* 统一的进度 / 大小计算（侧栏条目与任务卡片共用）。
 * 注意：ffmpeg 拉流的加密 HLS，srv_size 是万分比（0~10000），不是字节数，不能当大小显示；
 *       普通 HLS 下载初期 srv_size 是估算值，可能为 0，此时显示「大小未知」。 */
function dlCalcProg(t, live, st) {
  const srv = dlSrvView(t);
  const ffPct = !!(srv && (t.meta || {}).enc && t.srv_size === 10000 &&
    (st === "downloading" || st === "paused"));
  const size = ffPct ? 0 : (srv ? (t.srv_size || 0) : (t.size || 0));
  const done = ffPct ? 0 : (srv ? (t.srv_done || 0) : (live ? live.bytes : (t.done || 0)));
  let pct = size > 0 ? Math.min(100, done * 100 / size) : 0;
  if (ffPct) pct = Math.min(99, (t.srv_done || 0) / 100);
  const noSize = ffPct || (srv && size === 0 && (st === "downloading" || st === "paused"));
  return { srv: srv, size: size, done: done, pct: pct, ffPct: ffPct, noSize: noSize };
}
function dlTaskClass(s, t) {
  if (t && t.exists === false && (s === "ready" || s === "done")) s = "cleaned";
  else if (t && dlIsRemote(t) && s === "ready") s = "done";   // 远程任务就绪 → 绿色已完成样式
  if (s === "downloading") return "running";
  if (s === "paused") return "paused";
  if (s === "done") return "done";
  if (s === "cleaned") return "cleaned";
  if (s === "failed" || s === "canceled") return "failed";
  return "";
}
/* 是否算「进行中」：远程任务 ready（服务器已抓好，等用户取回）不算 */
function dlIsActive(t) {
  if (DL.running[t.id]) return true;
  if (DL_ACTIVE.indexOf(t.status) < 0) return false;
  return !(dlIsRemote(t) && t.status === "ready");
}
async function dlReq(url, opt) {
  try {
    const r = await fetch(url, Object.assign({
      credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json" },
    }, opt || {}));
    let d = null;
    try { d = await r.json(); } catch (_) { }
    if (!d) return { ok: false, error: "HTTP " + r.status };
    if (!r.ok) return Object.assign({}, d, { ok: false, error: (d && d.error) || ("HTTP " + r.status) });
    return d;
  } catch (e) {
    return { ok: false, error: (e && e.message) || "网络异常" };
  }
}
async function dlProgress(id, offset, status) {
  try {
    await fetch("/api/dl/progress", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: id, offset: offset, status: status || "" }),
    });
  } catch (_) { /* 进度上报失败不影响下载本身 */ }
}

/* ---------------- 标签页 ---------------- */
function openDownloadCenter(view, opts) {
  // 定位请求：侧栏点任务卡片带过来的 id。用「到期时间戳」保存（见 dlApplyFocus）：
  // 列表会在轮询中整体重建 DOM，一次性加的 class 会被刷掉，所以每次渲染都重新挂高亮
  if (opts && opts.focusId) { DL.flashId = String(opts.focusId); DL.flashUntil = Date.now() + 6000; DL.flashScroll = true; }
  // 去重：会话恢复 / 外部重复调用可能残留多个下载中心标签，留一个，避免两份内容叠在一起
  const dups = tabs.filter(function (t) { return t.path === DL_VIEW_PATH; });
  if (dups.length > 1) {
    dups.slice(1).forEach(function (t) {
      try { t.host.remove(); } catch (_) { }
      const i = tabs.indexOf(t);
      if (i >= 0) tabs.splice(i, 1);
    });
    renderTabsAll();
  }
  let tab = findTab(DL_VIEW_PATH);
  if (!tab) {
    const host = document.createElement("div");
    host.className = "cm-host dlc-host";
    host.innerHTML = '<div class="dlc" id="dlCenter"></div>';
    const dw = (typeof currentWrap === "function") ? currentWrap() : null;
    (dw || edGroups).appendChild(host);
    tab = {
      path: DL_VIEW_PATH, host: host, cm: null, original: "", dirty: false,
      group: curGroup, name: "下载中心", displayPath: "下载中心", relPath: "",
      // 与左侧「下载中心」活动栏图标同色（--ide-c-downloads）
      iconHtml: '<i class="bi bi-cloud-arrow-down" style="color:var(--ide-c-downloads)"></i>',
      isDownloads: true,           // 会话恢复：刷新页面后按此标记重开（见 00_preamble sessionRestore）
    };
    tab.onBeforeClose = function () { dlStopAll(); dlPollStop(); return true; };
    tabs.push(tab);
    renderTabsAll();
    dlBuild();
  }
  activate(tab);
  // 清掉不在当前标签里的孤儿宿主（历史会话/重复打开残留，会导致两份内容上下叠在一起）
  document.querySelectorAll(".dlc-host").forEach(function (h) {
    if (h !== tab.host) { try { h.remove(); } catch (_) { } }
  });
  dlView(view || DL.view);     // 统一入口：同时同步左侧导航高亮 + 顶部工具行 + 内容区
  dlPollStart();
  dlReload(true);
  // 补一次环境检测：ffmpeg 已装好时旧失败任务不再显示「一键安装」入口
  dlLoadEnv().then(function () {
    if (DL.view === "tasks" && DL.env && DL.env.ffmpeg) dlRenderTasks();
  });
  return tab;
}
function downloadCenterVisible() {
  return !!findTab(DL_VIEW_PATH) && !!active && active.path === DL_VIEW_PATH;
}

function dlBuild() {
  const root = $("dlCenter");
  if (!root || root.dataset.built === "1") return;
  root.dataset.built = "1";
  root.innerHTML =
    '<div class="dlc-nav">' +
      '<div class="dlc-brand"><i class="bi bi-cloud-arrow-down"></i>' +
        '<div><b>下载中心</b><small>多文件 · 打包 · 断点续传</small></div></div>' +
      '<div class="dlc-navitem on" data-view="tasks"><i class="bi bi-list-task"></i><span>下载任务</span>' +
        '<span class="dlc-nbadge" id="dlNavActive" style="display:none">0</span></div>' +
      '<div class="dlc-navitem" data-view="records"><i class="bi bi-clock-history"></i><span>下载记录</span>' +
        '<span class="dlc-nbadge ghost" id="dlNavTotal">0</span></div>' +
      '<div class="dlc-navitem" data-view="settings"><i class="bi bi-sliders2"></i><span>设置</span></div>' +
      '<div class="dlc-navsep"></div>' +
      '<div class="dlc-navitem" data-view="tasks" data-act="new"><i class="bi bi-plus-circle"></i><span>新建下载</span></div>' +
      '<div class="dlc-navfoot">' +
        '<div class="dlc-urow"><span>产物占用</span><b id="dlNavUsage">-</b></div>' +
        '<div class="dlc-urow"><span>记录条数</span><b id="dlNavRec">-</b></div>' +
      '</div>' +
    '</div>' +
    '<div class="dlc-main">' +
      '<div class="dlc-head" id="dlHead"></div>' +
      '<div class="dlc-scroll" id="dlScroll"></div>' +
    '</div>';
  const scroll = $("dlScroll");
  scroll.addEventListener("click", dlOnClick);
  scroll.addEventListener("change", dlOnChange);
  scroll.addEventListener("input", dlOnInput);
  scroll.addEventListener("contextmenu", dlOnCtx);
  scroll.addEventListener("mouseover", dlOnFlashDismiss);   // 划过高亮卡 = 取消选中
  const head = $("dlHead");                 // 顶部工具行（新建 / 刷新 / 导出 / 清理 …）
  if (head) head.addEventListener("click", dlOnClick);
  root.querySelector(".dlc-nav").addEventListener("click", function (e) {
    const it = e.target.closest(".dlc-navitem");
    if (!it) return;
    if (it.dataset.act === "new") { dlPickOpen({}); return; }
    dlView(it.dataset.view);
  });
}

function dlView(v) {
  DL.view = v || "tasks";
  document.querySelectorAll("#dlCenter .dlc-navitem").forEach(function (n) {
    n.classList.toggle("on", n.dataset.view === DL.view && !n.dataset.act);
  });
  if (DL.view === "settings") {
    // 设置页等数据回来再画：先按旧数据画一遍、数据到了再整块重绘，
    // 会让开关/输入框明显闪一下（开关还会先显示"关"再滑成"开"）
    dlHeadRender();
    const box = $("dlScroll");
    if (box) {
      box.classList.remove("rec-mode");
      box.innerHTML = '<div class="dlc-loading">加载设置…</div>';
    }
    DL.settingsPending = true;
    dlLoadUsage();
    return;
  }
  dlRender();
  if (DL.view === "records") dlLoadRecords();
  else dlLoadTasks();
}

/* ---------------- 数据 ---------------- */
async function dlLoadTasks(silent) {
  const d = await dlReq("/api/dl/tasks?status=all&page_size=200");
  if (!d.ok) { if (!silent) toast("读取下载任务失败：" + (d.error || ""), "err"); return; }
  DL.tasks = d.items || [];
  DL.stats = d.stats || {};
  if (d.settings) DL.cfg = d.settings;
  if (DL.cfg && DL.cfg.mask_title) {
    dlEnsureMaskWords().then(function (ok) { if (ok) dlMaskRefresh(); });
  }
  dlPaintNav();
  if (DL.view === "tasks") dlRenderTasks();
  if (dlSideVisible()) dlSideRender();
  dlKickAuto();
}
function dlSideVisible() {
  const p = document.getElementById("downloadsPanel");
  const sb = document.getElementById("sidebar");
  return !!(p && p.classList.contains("active") && sb && !sb.classList.contains("collapsed"));
}
async function dlLoadRecords(silent) {
  const d = await dlReq("/api/dl/tasks?q=" + encodeURIComponent(DL.kw) +
    "&status=" + encodeURIComponent(DL.status) + "&page=" + DL.page + "&page_size=30");
  if (!d.ok) { if (!silent) toast("读取下载记录失败", "err"); return; }
  DL.items = (d.items || []).sort(dlByTsDesc);   // 记录页同样按创建时间稳定排序
  DL.total = d.total || 0;
  DL.pages = Math.max(1, Math.ceil(DL.total / 30));
  if (d.stats) DL.stats = d.stats;
  dlPaintNav();
  if (DL.view === "records") dlRenderRecords();
}
async function dlLoadUsage(silent) {
  const d = await dlReq("/api/dl/settings");       // 一次拿到设置 + 占用，打开设置页即可见
  if (!d.ok) {
    // 拿不到数据也要让页面可用，别卡在「加载设置…」
    if (DL.view === "settings" && !silent && DL.settingsPending) {
      DL.settingsPending = false;
      dlRenderSettings();
    }
    return;
  }
  DL.cfg = d.settings || DL.cfg;
  DL.usage = d.usage || null;
  if (DL.cfg && DL.cfg.mask_title) {
    dlEnsureMaskWords().then(function (ok) { if (ok) dlMaskRefresh(); });
  }
  dlPaintNav();
  if (DL.view !== "settings") return;
  DL.settingsPending = false;
  // silent = 轮询刷新：只更新占用数字，绝不重建页面
  //（1.5s 重建一次会让开关跳动、输入框失焦）
  if (silent) dlPaintUsage();
  else dlRenderSettings();
}
// 只刷新「存储 → 当前占用」这几个数字（不重建页面，避免开关跳动）
function dlPaintUsage() {
  const u = DL.usage;
  if (!u) return;
  const a = $("dlUArt"), b = $("dlUBytes"), r = $("dlURec"), d = $("dlUDisk");
  if (a) a.textContent = (u.artifacts || 0) + " 个";
  if (b) b.textContent = dlSize(u.artifact_bytes || 0);
  if (r) r.textContent = (u.records || 0) + " 条";
  const lbl = $("dlURecLbl");
  if (lbl) lbl.textContent = u.records_cleaned
    ? '记录条数 · 已清理 ' + u.records_cleaned : '记录条数';
  if (d) d.textContent = u.disk_free
    ? (dlSize(u.disk_free) + (u.disk_total ? ' / ' + dlSize(u.disk_total) : '')) : '—';
}
async function dlLoadEnv() {
  const d = await dlReq("/api/dl/env");
  if (d && d.ok) DL.env = d.env || {};
}
async function dlReload(silent) {
  if (DL.view === "records") return dlLoadRecords(silent);
  if (DL.view === "settings") return dlLoadUsage();
  return dlLoadTasks(silent);
}
function dlPaintNav() {
  // 与任务页口径一致：只数真正在传输的（实时进度或 downloading 状态）
  const act = DL.tasks.filter(function (t) { return !!DL.running[t.id] || t.status === "downloading"; }).length;
  const badge = $("dlNavActive");
  if (badge) { badge.textContent = act; badge.style.display = act ? "" : "none"; }
  const tb = $("dlNavTotal");
  if (tb) tb.textContent = (DL.stats && DL.stats.total) || 0;
  const u = $("dlNavUsage");
  if (u) u.textContent = DL.usage ? dlSize(DL.usage.artifact_bytes) : "-";
  const rc = $("dlNavRec");
  if (rc) rc.textContent = (DL.usage && DL.usage.records) || (DL.stats && DL.stats.total) || 0;
  const ab = $("actDlBadge");
  if (ab) { ab.textContent = act; ab.style.display = act ? "" : "none"; }
}
function dlKickAuto() {
  if (!DL.pendingAuto.length) return;
  const keep = [];
  DL.pendingAuto.forEach(function (id) {
    const t = (DL.tasks || []).filter(function (x) { return x.id === id; })[0];
    if (!t) return;
    if (t.status === "pending" || t.status === "building") { keep.push(id); return; }
    if (t.status === "ready" && !DL.running[id]) dlTransfer(t);
  });
  DL.pendingAuto = keep;
}
function dlPollStart() {
  if (DL.poll) return;
  DL.poll = setInterval(function () {
    if (document.hidden) return;
    const tabOn = downloadCenterVisible(), sideOn = dlSideVisible();
    if (!tabOn && !sideOn) return;
    const busy = Object.keys(DL.running).length > 0 || DL.pendingAuto.length > 0 ||
      (DL.tasks || []).some(dlIsActive);
    if (tabOn && DL.view === "records") { if (busy) dlLoadRecords(true); return; }
    if (tabOn && DL.view === "settings") { if (busy) dlLoadUsage(true); return; }
    dlLoadTasks(true);                               // 任务页 / 侧栏：保持进度新鲜
  }, 1500);
}
function dlPollStop() { if (DL.poll) { clearInterval(DL.poll); DL.poll = null; } }

/* ---------------- 侧栏面板（任务速览） ---------------- */
function dlSideRender() {
  const list = document.getElementById("dlsList");
  if (!list) return;
  const isAct = dlIsActive;
  const act = (DL.tasks || []).filter(isAct).sort(dlByTsDesc);
  const fin = (DL.tasks || []).filter(function (t) { return !isAct(t); }).sort(dlByTsDesc);
  const st = DL.stats || {};

  const sum = document.getElementById("dlsSum");
  if (sum) {
    sum.innerHTML =
      '<span><b>' + act.length + '</b> 进行中</span>' +
      '<span>完成 <b>' + (st.done || 0) + '</b></span>' +
      '<span>累计 <b>' + dlSize(st.done_bytes || 0) + '</b></span>';
  }

  // 状态 tab：全部 / 进行中 / 已结束
  const tabs = document.getElementById("dlsTabs");
  if (tabs) {
    const mk = function (k, label, n) {
      return '<button class="dls-tab' + (DL.sideTab === k ? " on" : "") +
        '" data-dls="stab" data-tab="' + k + '">' + label +
        (n ? ' <b>' + n + '</b>' : "") + '</button>';
    };
    tabs.innerHTML = mk("all", "全部", st.total || (act.length + fin.length)) +
      mk("act", "进行中", act.length) + mk("fin", "已结束", fin.length);
  }

  // 批量操作：全部暂停（正在传输数）/ 全部继续（已暂停数），数量与禁用态随轮询刷新，
  // 口径与完整面板顶部的 pause-all / resume-all 一致
  const pAll = document.getElementById("dlsPauseAll");
  const rAll = document.getElementById("dlsResumeAll");
  if (pAll) {
    const nRun = (DL.tasks || []).filter(function (t) { return !!DL.running[t.id] || t.status === "downloading"; }).length;
    pAll.querySelector("em").textContent = nRun;
    pAll.disabled = !nRun;
  }
  if (rAll) {
    const nPaused = (DL.tasks || []).filter(function (t) { return t.status === "paused"; }).length;
    rAll.querySelector("em").textContent = nPaused;
    rAll.disabled = !nPaused;
  }

  const tab = DL.sideTab;
  if (tab !== "all" && !act.length && !fin.length) {
    list.innerHTML =
      '<div class="dls-empty"><i class="bi bi-cloud-arrow-down"></i>' +
      '<b>还没有下载任务</b>' +
      '<p>点上面的「新建下载」，勾选文件或文件夹即可打包下载，支持暂停与断点续传。</p></div>';
  } else if (tab === "act") {
    list.innerHTML = act.length
      ? act.map(dlSideItem).join("")
      : '<div class="dls-empty"><i class="bi bi-hourglass-split"></i>' +
        '<b>没有进行中的任务</b><p>当前所有下载都已完成或已结束。</p></div>';
  } else if (tab === "fin") {
    list.innerHTML = fin.length
      ? fin.map(dlSideItem).join("")
      : '<div class="dls-empty"><i class="bi bi-check2-circle"></i>' +
        '<b>没有已结束的任务</b><p>完成的下载会出现在这里，可打开或删除。</p></div>';
  } else if (!act.length && !fin.length) {
    list.innerHTML =
      '<div class="dls-empty"><i class="bi bi-cloud-arrow-down"></i>' +
      '<b>还没有下载任务</b>' +
      '<p>点上面的「新建下载」，勾选文件或文件夹即可打包下载，支持暂停与断点续传。</p></div>';
  } else {
    let html = "";
    if (act.length) {
      html += '<div class="dls-sec">进行中 · ' + act.length + '</div>';
      html += act.map(dlSideItem).join("");
    }
    if (fin.length) {
      html += '<div class="dls-sec">已结束 · 共 ' + fin.length + ' 条</div>';
      html += fin.map(dlSideItem).join("");
    }
    list.innerHTML = html;
  }

  const foot = document.getElementById("dlsFoot");
  if (foot) {
    foot.innerHTML = '<span>共 <b>' + (st.total || 0) + '</b> 条记录</span>' +
      '<button class="dls-link" data-dls="open">完整面板 <i class="bi bi-chevron-right"></i></button>';
  }
}
function dlSideItem(t) {
  const live = DL.running[t.id];
  const st = live ? "downloading" : t.status;
  const pr = dlCalcProg(t, live, st);
  const size = pr.size, pct = pr.pct, noSize = pr.noSize;
  const speed = pr.srv ? (t.speed || 0) : (live ? live.speed : 0);
  const ic = dlIcon(t);
  let acts = "";
  if (st === "downloading") {
    acts = '<button class="dls-ico" data-dls="pause" data-id="' + dlA(t.id) +
      '" title="暂停（保留进度）"><i class="bi bi-pause-fill"></i></button>';
  } else if (st === "building" || st === "pending" || st === "probing" || st === "merging") {
    acts = '<span class="dls-tag">' + dlStatusText(st, t) + '</span>';
  } else {
    // 操作按钮鼠标划过才显示（CSS 控制 opacity）；打开/重新下载 + 删除
    // 只有真正完成的任务才给「播放 / 打开」：失败任务的 artifact 可能和别的任务同名，
    // 单看文件是否存在会把别人的产物当成自己的
    const finished = st === "ready" || st === "done";
    const main = (finished && t.exists && t.artifact)
      ? '<button class="dls-ico" data-dls="view" data-id="' + dlA(t.id) +
        '" title="用内置播放器 / 编辑器打开"><i class="bi bi-play-circle"></i></button>'
      : '<button class="dls-ico" data-dls="start" data-id="' + dlA(t.id) +
        '" title="重新根据链接下载到服务器"><i class="bi bi-arrow-repeat"></i></button>';
    acts = main +
      '<button class="dls-ico" data-dls="del" data-id="' + dlA(t.id) +
      '" title="删除任务（记录同时移除）"><i class="bi bi-trash3"></i></button>';
  }
  return '<div class="dls-item ' + dlTaskClass(st, t) + '" data-id="' + dlA(t.id) + '" title="' +
    dlMaskA(dlIsRemote(t) ? (t.url || t.name) : t.name) + '">' +
    '<div class="dls-top"><i class="bi ' + ic.i + '"></i>' +
      '<span class="dls-nm">' + esc(dlMaskTitle(t.name)) + '</span>' + acts + '</div>' +
    '<div class="dls-bar"><i style="width:' + pct.toFixed(1) + '%"></i></div>' +
    '<div class="dls-meta"><span>' + dlStatusText(st, t) +
      (speed > 0 ? " · " + dlSpeed(speed) : "") + '</span>' +
      '<span>' + (noSize ? (pct ? pct.toFixed(0) + "%" : "-")
        : (size ? pct.toFixed(0) + "% · " + dlSize(size) : "-")) + '</span></div>' +
  '</div>';
}

/* ---------------- 顶部工具行 ---------------- */
function dlHeadRender() {
  const el = $("dlHead");
  if (!el) return;
  if (DL.view === "tasks") {
    el.innerHTML =
      '<h2><i class="bi bi-list-task"></i>下载任务<span class="dlc-sub" id="dlQueSub"></span></h2>' +
      '<span class="dlc-sp"></span>' +
      '<button class="dlc-btn sm" data-act="cur"><i class="bi bi-file-earmark-arrow-down"></i>当前文件</button>' +
      '<button class="dlc-btn sm" data-act="refresh"><i class="bi bi-arrow-clockwise"></i>刷新</button>' +
      '<button class="dlc-btn primary" data-act="new"><i class="bi bi-plus-lg"></i>新建下载</button>';
  } else if (DL.view === "records") {
    el.innerHTML =
      '<h2><i class="bi bi-clock-history"></i>下载记录<span class="dlc-sub" id="dlQueSub"></span></h2>' +
      '<span class="dlc-sp"></span>' +
      '<button class="dlc-btn sm" data-act="export"><i class="bi bi-filetype-csv"></i>导出 CSV</button>' +
      '<button class="dlc-btn sm danger" data-act="clear"><i class="bi bi-trash3"></i>清空记录</button>' +
      '<button class="dlc-btn sm" data-act="refresh"><i class="bi bi-arrow-clockwise"></i>刷新</button>';
  } else {
    el.innerHTML =
      '<h2><i class="bi bi-sliders2"></i>下载设置<span class="dlc-sub">默认目录 · 续传 · 速度 · 清理</span></h2>' +
      '<span class="dlc-sp"></span>' +
      '<button class="dlc-btn sm danger" data-act="clean"><i class="bi bi-eraser"></i>清理产物</button>' +
      '<button class="dlc-btn sm" data-act="reset-cfg"><i class="bi bi-arrow-counterclockwise"></i>恢复默认</button>';
  }
}
function dlRender() {
  dlHeadRender();
  if (DL.view === "tasks") dlRenderTasks();
  else if (DL.view === "records") dlRenderRecords();
  else dlRenderSettings();
}
/* ---------------- 视图一：下载任务（正在下载 / 下载完成 双 tab） ---------------- */
function dlIsWaiting(t) {
  return ["pending", "building", "probing", "merging"].indexOf(t.status) >= 0;
}
/* 按创建时间倒序的稳定排序：进度高频刷新不改变列表顺序（多任务同下时来回换位的根治） */
function dlByTsDesc(a, b) {
  return String(b.ts || "").localeCompare(String(a.ts || ""));
}
function dlRenderTasks() {
  const box = $("dlScroll");
  if (!box || DL.renamingId) return;   // 行内改名中不重建列表（1.5s 轮询会冲掉输入框）
  // 正在列表里拖选文字时跳过本次重建：否则选区被 innerHTML 冲掉，页面看着像卡住
  try {
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.rangeCount) {
      const anc = sel.getRangeAt(0).commonAncestorContainer;
      const ancEl = anc && anc.nodeType === 1 ? anc : (anc ? anc.parentNode : null);
      if (ancEl && box.contains(ancEl)) return;
    }
  } catch (_) {}
  box.classList.remove("rec-mode");
  const st = DL.stats || {};
  // 「正在下载」只数真正在跑的：传输中 + 排队 / 解析 / 打包 / 合并；已暂停不算
  const run = DL.tasks.filter(function (t) {
    return !!DL.running[t.id] || t.status === "downloading" || dlIsWaiting(t);
  });
  // 已暂停的任务仍留在「正在下载」tab 列表里（方便继续），但不计入「正在下载」数量
  const paused = DL.tasks.filter(function (t) {
    return !DL.running[t.id] && t.status === "paused";
  });
  const actList = run.concat(paused).sort(dlByTsDesc);
  // 侧栏点击定位：目标任务不在当前 tab 时，自动切到它所在的分组（进行中 / 完成 / 失败）
  if (DL.flashId) {
    const ft = dlFindTask(DL.flashId);
    if (ft) {
      const g = (!DL.running[ft.id] && (ft.status === "failed" || ft.status === "canceled")) ? "fail"
        : (!!DL.running[ft.id] || ft.status === "downloading" || ft.status === "paused" ||
           dlIsWaiting(ft)) ? "act" : "fin";
      if (DL.tab !== g) DL.tab = g;
    }
  }
  const wait = DL.tasks.filter(dlIsWaiting).length;
  // 失败 / 取消单独一个 tab；fin 只留真正完成的
  const fail = DL.tasks.filter(function (t) {
    return !DL.running[t.id] && (t.status === "failed" || t.status === "canceled");
  });
  const fin = DL.tasks.filter(function (t) {
    return !DL.running[t.id] && t.status !== "downloading" && t.status !== "paused" && !dlIsWaiting(t) &&
      t.status !== "failed" && t.status !== "canceled";
  });
  // 各分组内按创建时间稳定排序：下载进度高频刷新不影响卡片位置
  run.sort(dlByTsDesc);
  fin.sort(dlByTsDesc);
  fail.sort(dlByTsDesc);
  if (DL.tab !== "fin" && DL.tab !== "fail") DL.tab = "act";
  const sub = $("dlQueSub");
  if (sub) sub.textContent = " · " + run.length + " 个正在下载 / 共 " + (st.total || 0) + " 条记录";

  // 总速度 / 总进度：只汇总真正在传输的任务，与任务卡片用同一套进度算法
  let sumSpeed = 0, sumSize = 0, sumDone = 0;
  DL.tasks.forEach(function (t) {
    const live = DL.running[t.id];
    const ts = live ? "downloading" : t.status;
    if (ts !== "downloading") return;
    const pr = dlCalcProg(t, live, ts);
    sumSpeed += Number(pr.srv ? (t.speed || 0) : (live ? live.speed : 0)) || 0;
    if (pr.size > 0) { sumSize += pr.size; sumDone += pr.done; }
  });
  const allSpeedText = dlSize(sumSpeed) + "/s";
  const allPctText = sumSize > 0 ? Math.min(100, sumDone * 100 / sumSize).toFixed(1) + "%" : "0%";

  let html =
    '<div class="dlc-stats">' +
      dlStatCard("bi-arrow-down-circle", "正在下载", run.length, "dlc-stat") +
      dlStatCard("bi-hourglass-split", "等待下载", wait, "dlc-stat warn") +
      dlStatCard("bi-check2-circle", "下载成功", st.done || 0, "dlc-stat ok") +
      dlStatCard("bi-exclamation-octagon", "下载失败", st.fail || 0, "dlc-stat bad") +
      dlStatCard("bi-speedometer2", "总下载速度", allSpeedText, "dlc-stat") +
      dlStatCard("bi-bar-chart-line", "总下载进度", allPctText, "dlc-stat ok") +
    '</div>' +
    '<div class="dlc-tabs">' +
      '<button class="dlc-tab' + (DL.tab === "act" ? " on" : "") + '" data-act="tab-act">' +
        '<i class="bi bi-arrow-down-circle"></i>正在下载<em>' + run.length + '</em></button>' +
      '<button class="dlc-tab' + (DL.tab === "fin" ? " on" : "") + '" data-act="tab-fin">' +
        '<i class="bi bi-check2-circle"></i>下载完成<em>' + fin.length + '</em></button>' +
      '<button class="dlc-tab' + (DL.tab === "fail" ? " on" : "") + '" data-act="tab-fail">' +
        '<i class="bi bi-x-circle"></i>下载失败<em' +
        (fail.length ? ' class="bad"' : '') + '>' + fail.length + '</em></button>' +
      '<span style="flex:1"></span>' +
      // 两个按钮常驻，各带数量：全部暂停（下载数）/ 全部继续（暂停数）
      '<button class="dlc-btn sm" data-act="pause-all" title="暂停所有正在传输的任务（排队中的不受影响）"' +
      (run.length ? '' : ' disabled') + '>' +
      '<i class="bi bi-pause-fill"></i>全部暂停<em>' + run.length + '</em></button>' +
      '<button class="dlc-btn sm" data-act="resume-all" title="继续所有已暂停的任务（断点续传）"' +
      (paused.length ? '' : ' disabled') + '>' +
      '<i class="bi bi-play-fill"></i>全部继续<em>' + paused.length + '</em></button>' +
    '</div>';
  const show = DL.tab === "act" ? actList : (DL.tab === "fail" ? fail : fin);
  if (!show.length) {
    html += DL.tab === "act"
      ? '<div class="dlc-empty"><div class="dlc-ebox"><i class="bi bi-cloud-arrow-down"></i></div>' +
        '<b>没有进行中的任务</b>' +
        '<p>点「新建下载」打开可视化目录选择器，勾选任意数量的文件与文件夹，' +
        '系统打包成 zip 后下载，全程可暂停并从断点继续。</p>' +
        '<button class="dlc-btn primary" data-act="new"><i class="bi bi-plus-lg"></i>新建下载</button></div>'
      : DL.tab === "fail"
      ? '<div class="dlc-empty"><div class="dlc-ebox"><i class="bi bi-emoji-smile"></i></div>' +
        '<b>没有失败的下载</b><p>下载失败 / 已取消的任务会出现在这里，可一键重试。</p></div>'
      : '<div class="dlc-empty"><div class="dlc-ebox"><i class="bi bi-check2-circle"></i></div>' +
        '<b>还没有已完成的下载</b><p>任务结束后会出现在这里，可随时重新下载到本机。</p></div>';
  } else {
    html += '<div class="dlc-list" id="dlQueList">' + show.map(dlTaskCard).join("") + '</div>';
  }
  box.innerHTML = html;
  dlApplyFocus();
}
/* 侧栏点击定位：任务卡滚进视口中央 + 高亮 6 秒。
 * 下载中心列表在轮询中会整体重建 DOM，所以高亮状态用到期时间戳（DL.flashUntil）保存，
 * 这里每次渲染都被调用，只要还没过期就重新把 class 挂到新生成的卡片上，避免被刷新掐断。 */
function dlApplyFocus() {
  if (!DL.flashId || Date.now() > DL.flashUntil) { DL.flashId = ""; DL.flashScroll = false; return; }
  const box = $("dlScroll");
  let card = null;
  if (box) box.querySelectorAll(".dlc-task").forEach(function (c) {
    if (!card && c.dataset.id === DL.flashId) card = c;
  });
  if (!card) return;                                   // 这条还没刷出来：等下次渲染
  if (DL.flashScroll) {                                // 滚动定位只做一次
    try { card.scrollIntoView({ behavior: "smooth", block: "center" }); } catch (_) { card.scrollIntoView(); }
    DL.flashScroll = false;
  }
  // 新节点的动画从头播；在 6s 窗口内视觉上始终保持高亮，不会被下一次刷新掐断
  card.classList.remove("dlc-flash");
  void card.offsetWidth;                               // 强制重排，保证连续点击也能重新触发
  card.classList.add("dlc-flash");
}
/* 放弃定位高亮：之后渲染不再重新挂 class，也不再强制切分组 */
function dlFlashClear() {
  DL.flashId = ""; DL.flashUntil = 0; DL.flashScroll = false;
  document.querySelectorAll("#dlScroll .dlc-task.dlc-flash").forEach(function (c) {
    c.classList.remove("dlc-flash");
  });
}
/* 鼠标划过高亮卡：立即取消选中效果，方便继续操作 / 切分组 tab */
function dlOnFlashDismiss(e) {
  if (!DL.flashId) return;
  const t = e.target.closest(".dlc-task");
  if (t && t.dataset.id === DL.flashId) dlFlashClear();
}
function dlStatCard(icon, label, val, cls) {
  return '<div class="' + cls + '"><div class="dlc-sic"><i class="bi ' + icon + '"></i></div>' +
    '<div><div class="dlc-sv">' + dlA(val) + '</div><div class="dlc-sl">' + label + '</div></div></div>';
}
function dlTaskCard(t) {
  const live = DL.running[t.id];
  const st = live ? "downloading" : t.status;
  const pr = dlCalcProg(t, live, st);
  const srv = pr.srv;
  const size = pr.size, done = pr.done, pct = pr.pct, noSize = pr.noSize;
  const ic = dlIcon(t);
  const waitBar = st === "building" || st === "probing" || st === "merging";
  const speed = srv ? (t.speed || 0) : (live ? live.speed : 0);
  const cleaned = t.exists === false && (st === "ready" || st === "done");
  return '<div class="dlc-task ' + dlTaskClass(st, t) + '" data-id="' + dlA(t.id) + '">' +
    '<div class="dlc-tico ' + ic.cls + '"><i class="bi ' + ic.i + '"></i></div>' +
    '<div class="dlc-tbody">' +
      '<div class="dlc-trow1">' +
        (cleaned
          ? '<span class="dlc-tname static" title="' + dlMaskA(t.name) + '（产物已清理，不可重命名）">' + esc(dlMaskTitle(t.name)) + '</span>'
          : '<span class="dlc-tname" data-act="rename" title="点击重命名">' + esc(dlMaskTitle(t.name)) + '</span>') +
        '<span class="dlc-pill ' + st + '">' + dlStatusText(st, t) + '</span>' +
        (t.opts && t.opts.proxy
          ? '<span class="dlc-pill proxy" title="经代理下载：' + dlA(t.opts.proxy) + '">' +
            '<i class="bi bi-hdd-network" style="font-size:10px"></i>代理</span>' : '') +
        (t.hits > 0 ? '<span class="dlc-tsize" title="下载次数"><i class="bi bi-arrow-repeat"></i>' + t.hits + '</span>' : '') +
        (noSize
          ? '<span class="dlc-tsize" title="该类型需下载完成后才能确定总大小">大小未知</span>'
          : '<span class="dlc-tsize">' + dlSize(size) + '</span>') +
      '</div>' +
      '<div class="dlc-trow2"><span class="dlc-path" title="' +
        dlMaskA(dlIsRemote(t) ? (t.url || "") : ((t.src || []).join(" | ") || t.src_dir || t.artifact)) + '">' +
        esc(dlMaskTitle(dlIsRemote(t) ? (t.url || "") : ((t.src || []).join(" | ") || t.src_dir || t.artifact || ""))) + '</span>' +
        '<span>' + esc(t.note || t.ts || "") + '</span></div>' +
      '<div class="dlc-bar' + (waitBar ? " building" : "") + '"><i style="width:' + pct.toFixed(2) + '%"></i></div>' +
      '<div class="dlc-trow3">' +
        '<span class="dlc-pct">' + pct.toFixed(1) + '%</span>' +
        '<span class="dlc-bytes">' + (noSize
          ? dlSize(done) + ' 已下载'
          : (st === "ready" || st === "done")
            ? dlSize(size || done)                       // 已完成：只显示一个存储大小
            : dlSize(done) + ' / ' + dlSize(size)) + '</span>' +
        '<span class="dlc-sp"></span>' +
        (t.error ? '<span class="dlc-terr" title="' + dlA(t.error) + '">' + esc(String(t.error)) + '</span>' : '') +
        (dlErrNeedFfmpeg(t)
          ? '<button class="dlc-instbtn" data-act="install-ffmpeg" title="一键安装 ffmpeg（国内镜像加速，用户级无需管理员权限）">' +
            '<i class="bi bi-download"></i>一键安装 ffmpeg</button>' : '') +
        '<span class="dlc-speed">' + dlSpeed(speed) + '</span>' +
        '<span class="dlc-eta">' + (speed > 0 ? dlEta((size - done) / speed) : "") + '</span>' +
      '</div>' +
    '</div>' +
    '<div class="dlc-tacts">' +
      ((st === "downloading" || st === "paused" || st === "merging") && !noSize
        ? '<span class="dlc-tpct" title="该任务下载进度">' + pct.toFixed(1) + '%</span>' : "") +
      dlTaskActs(t, st) + '</div>' +
  '</div>';
}
function dlHasSegs(t) {
  return !!t && (t.kind === "hls" || String(t.note || "").indexOf("HLS") === 0);
}
function dlSegsBtn() {
  return '<button class="dlc-iconbtn" data-act="segs" title="查看切片下载 / 重试情况"><i class="bi bi-stack"></i></button>';
}
function dlTaskActs(t, st) {
  let a = "";
  if (dlIsRemote(t)) {
    if (st === "probing" || st === "merging" || st === "pending") {
      return '<span class="dlc-tsize">' + (st === "merging" ? "合并中…" : "连接中…") + '</span>' +
        dlInfoBtn() +
        '<button class="dlc-iconbtn bad" data-act="cancel" title="取消"><i class="bi bi-x-lg"></i></button>';
    }
    if (st === "downloading") {
      return (dlHasSegs(t) ? dlSegsBtn() : "") +
        '<button class="dlc-iconbtn" data-act="pause" title="暂停（分片进度已保存，可续传）"><i class="bi bi-pause-fill"></i></button>' +
        dlInfoBtn() +
        '<button class="dlc-iconbtn bad" data-act="cancel" title="取消下载"><i class="bi bi-x-lg"></i></button>';
    }
    if (st === "paused" || st === "failed" || st === "canceled") {
      const retry = st === "failed";
      return (dlHasSegs(t) ? dlSegsBtn() : "") +
        '<button class="dlc-iconbtn" data-act="start" title="' +
        (retry ? "重试下载" : "继续下载（按分片断点续传）") +
        '"><i class="bi ' + (retry ? "bi-arrow-repeat" : "bi-play-fill") + '"></i></button>' +
        dlInfoBtn() +
        '<button class="dlc-iconbtn bad" data-act="delete" title="删除任务"><i class="bi bi-trash3"></i></button>';
    }
    // ready：产物还在 → 拉到本机；产物被清理 → 重新让服务器抓一遍（不再开空标签页）
    if (t.exists === false) {
      return '<button class="dlc-iconbtn" data-act="start" title="产物已被清理，点击重新下载"><i class="bi bi-arrow-repeat"></i></button>' +
        dlInfoBtn() +
        '<button class="dlc-iconbtn bad" data-act="delete" title="删除任务"><i class="bi bi-trash3"></i></button>';
    }
    return dlOpenBtn(t) +
      '<button class="dlc-iconbtn" data-act="native" title="下载到本机（支持续传）"><i class="bi bi-download"></i></button>' +
      '<button class="dlc-iconbtn" data-act="copy" title="复制下载链接"><i class="bi bi-link-45deg"></i></button>' +
      dlInfoBtn() +
      '<button class="dlc-iconbtn bad" data-act="delete" title="删除任务"><i class="bi bi-trash3"></i></button>';
  }
  if (st === "building" || st === "pending") {
    a += '<button class="dlc-iconbtn bad" data-act="cancel" title="取消打包"><i class="bi bi-x-lg"></i></button>';
  } else if (st === "downloading") {
    a += '<button class="dlc-iconbtn" data-act="pause" title="暂停（保留进度，可续传）"><i class="bi bi-pause-fill"></i></button>';
  } else if (st === "done") {
    // 本地任务已下载到浏览器：只留 复制链接 / 删除
    return '<button class="dlc-iconbtn" data-act="copy" title="复制下载链接"><i class="bi bi-link-45deg"></i></button>' +
      '<button class="dlc-iconbtn bad" data-act="delete" title="删除任务（记录同时移除）"><i class="bi bi-trash3"></i></button>';
  } else {
    const tip = (t.done > 0 && t.done < (t.size || 0)) ? "继续下载（从 " + dlSize(t.done) + " 续传）" : "开始下载";
    a += '<button class="dlc-iconbtn" data-act="start" title="' + dlA(tip) + '"><i class="bi bi-play-fill"></i></button>';
    if (t.done > 0) a += '<button class="dlc-iconbtn" data-act="reset" title="从头重新下载"><i class="bi bi-arrow-counterclockwise"></i></button>';
  }
  if (st !== "building" && st !== "pending" && t.exists) {
    a += dlOpenBtn(t);
    a += '<button class="dlc-iconbtn" data-act="native" title="浏览器 / 下载工具直链下载（支持续传）"><i class="bi bi-box-arrow-up-right"></i></button>';
    a += '<button class="dlc-iconbtn" data-act="copy" title="复制下载链接"><i class="bi bi-link-45deg"></i></button>';
  }
  a += dlInfoBtn();
  a += '<button class="dlc-iconbtn bad" data-act="delete" title="删除任务（记录同时移除）"><i class="bi bi-trash3"></i></button>';
  return a;
}
function dlPaintLive(id) {
  const card = document.querySelector('#dlQueList .dlc-task[data-id="' + id + '"]');
  if (!card) return;
  const st = DL.running[id];
  if (!st) return;
  const size = st.total || 0;
  const pct = size > 0 ? Math.min(100, st.bytes * 100 / size) : 0;
  const bar = card.querySelector(".dlc-bar > i");
  if (bar) bar.style.width = pct.toFixed(2) + "%";
  const p = card.querySelector(".dlc-pct");
  if (p) p.textContent = pct.toFixed(1) + "%";
  const tp = card.querySelector(".dlc-tpct");
  if (tp) tp.textContent = pct.toFixed(1) + "%";
  const b = card.querySelector(".dlc-bytes");
  if (b) b.textContent = dlSize(st.bytes) + " / " + dlSize(size);
  const s = card.querySelector(".dlc-speed");
  if (s) s.textContent = dlSpeed(st.speed);
  const e = card.querySelector(".dlc-eta");
  if (e) e.textContent = st.speed > 0 ? dlEta((size - st.bytes) / st.speed) : "";
}

/* ---------------- 一键安装 ffmpeg（下载中心失败任务用） ---------------- */
/* 任务报错里出现「未安装 ffmpeg」且当前环境还没装好 ffmpeg 时，提供一键安装入口 */
function dlErrNeedFfmpeg(t) {
  const e = String((t && t.error) || "");
  if (!e || !/ffmpeg/i.test(e)) return false;
  if (DL.env && DL.env.ffmpeg) return false;
  return /未安装|未装|请先安装|not found|no such file|missing/i.test(e);
}
const DL_INST = {
  tid: "", timer: 0, offset: 0, taskId: "", plan: null,
  lines: [], phase: "", done: false, ok: false, error: "", installed: [],
};
function dlInstMask() {
  let m = document.getElementById("dlcInstMask");
  if (!m) {
    m = document.createElement("div");
    m.id = "dlcInstMask";
    m.className = "dlc-mask";
    m.addEventListener("click", function (e) {
      if (e.target === m) return dlInstClose();
      const b = e.target.closest("[data-inst]");
      if (!b) return;
      const a = b.dataset.inst;
      if (a === "close") return dlInstClose();
      if (a === "cancel") return dlInstCancel();
      if (a === "retry") return dlInstRetry();
    });
    document.body.appendChild(m);
  }
  return m;
}
function dlInstShow() {
  const m = dlInstMask();
  if (!m.querySelector(".dlc-inst")) {
    const p = DL_INST.plan || {};
    const meta = (p.label ? esc(p.label) : "官方静态编译版") +
      (p.size ? " · " + esc(p.size) : "") +
      " · 安装到 " + esc(p.install_dir || "~/.local") +
      (p.note ? "（" + esc(p.note) + "）" : "");
    m.innerHTML =
      '<div class="dlc-pick dlc-inst">' +
        '<div class="dlc-pick-head">' +
          '<i class="bi bi-download"></i><b>一键安装 ffmpeg</b>' +
          '<small>用户级安装 · 无需管理员权限</small>' +
          '<span class="dlc-sp"></span>' +
          '<button class="dlc-info-x" data-inst="close" title="关闭"><i class="bi bi-x-lg"></i></button>' +
        '</div>' +
        '<div class="dlc-inst-body">' +
          '<div class="dlc-inst-meta">' + meta + '</div>' +
          '<div class="dlc-inst-log" id="dlcInstLog"></div>' +
        '</div>' +
        '<div class="dlc-inst-foot" id="dlcInstFoot"></div>' +
      '</div>';
  }
  m.classList.add("show");
  dlInstPaintLog();
  dlInstPaintFoot();
}
function dlInstClose() {
  const m = document.getElementById("dlcInstMask");
  if (m) { m.classList.remove("show"); m.innerHTML = ""; }
}
function dlInstPaintLog() {
  const log = document.getElementById("dlcInstLog");
  if (!log) return;
  if (!DL_INST.lines.length) {
    log.innerHTML = '<span class="dim">' + esc(DL_INST.phase || "等待输出…") + "</span>";
  } else {
    log.innerHTML = DL_INST.lines.map(function (l) {
      return '<span class="' + esc(l.c || "") + '">' + esc(l.m) + "</span>";
    }).join("\n");
  }
  log.scrollTop = log.scrollHeight;
}
function dlInstPaintFoot() {
  const foot = document.getElementById("dlcInstFoot");
  if (!foot) return;
  if (DL_INST.tid) {
    foot.innerHTML =
      '<span class="dlc-inst-state"><i class="bi bi-hourglass-split"></i>正在安装，可关闭窗口后台继续…</span>' +
      '<span class="dlc-sp"></span>' +
      '<button class="dlc-btn sm danger" data-inst="cancel"><i class="bi bi-x-circle"></i>取消安装</button>' +
      '<button class="dlc-btn sm" data-inst="close">后台运行</button>';
  } else if (DL_INST.done && DL_INST.ok) {
    foot.innerHTML =
      '<span class="dlc-inst-state ok"><i class="bi bi-check2-circle"></i>安装完成' +
      (DL_INST.installed.length ? "：" + esc(DL_INST.installed.join("  ")) : "") + "</span>" +
      '<span class="dlc-sp"></span>' +
      (DL_INST.taskId && dlFindTask(DL_INST.taskId)
        ? '<button class="dlc-btn sm primary" data-inst="retry"><i class="bi bi-arrow-repeat"></i>重试下载任务</button>'
        : "") +
      '<button class="dlc-btn sm" data-inst="close">关闭</button>';
  } else if (DL_INST.done) {
    foot.innerHTML =
      '<span class="dlc-inst-state err" title="' + dlA(DL_INST.error) + '">' +
        '<i class="bi bi-x-circle"></i>安装失败：' + esc(DL_INST.error || "未知错误") + "</span>" +
      '<span class="dlc-sp"></span>' +
      '<button class="dlc-btn sm" data-inst="close">关闭</button>';
  } else {
    foot.innerHTML =
      '<span class="dlc-inst-state"><i class="bi bi-hourglass-split"></i>正在启动安装任务…</span>' +
      '<span class="dlc-sp"></span>' +
      '<button class="dlc-btn sm" data-inst="close">后台运行</button>';
  }
}
async function dlInstCancel() {
  if (!DL_INST.tid) return;
  const d = await dlReq("/api/env/install/cancel", {
    method: "POST", body: JSON.stringify({ tid: DL_INST.tid }),
  });
  if (!d || d.error) toast((d && d.error) || "取消安装失败", "err");
  else toast("已请求取消安装", "warn");
}
function dlInstRetry() {
  const id = DL_INST.taskId;
  dlInstClose();
  const t = id ? dlFindTask(id) : null;
  if (!t) { toast("任务信息已过期，请刷新后重试", "warn"); return; }
  dlStartTask(t);
}
function dlInstPoll() {
  clearTimeout(DL_INST.timer);
  const tid = DL_INST.tid;
  if (!tid) return;
  fetch("/api/env/install/log?tid=" + encodeURIComponent(tid) + "&offset=" + DL_INST.offset, {
    credentials: "same-origin", cache: "no-store",
  })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (DL_INST.tid !== tid) return;
      if (!d || d.error) {
        DL_INST.tid = "";
        DL_INST.done = true; DL_INST.ok = false;
        DL_INST.error = (d && d.error) || "读取安装日志失败";
        DL_INST.lines.push({ c: "err", m: "✘ " + DL_INST.error });
        dlInstPaintLog(); dlInstPaintFoot();
        return;
      }
      DL_INST.offset = d.offset;
      (d.lines || []).forEach(function (l) { DL_INST.lines.push(l); });
      dlInstPaintLog();
      if (!d.done) { DL_INST.timer = setTimeout(dlInstPoll, 700); return; }
      DL_INST.tid = "";
      DL_INST.done = true;
      DL_INST.ok = !!d.ok;
      DL_INST.error = d.error || "";
      DL_INST.installed = d.installed || [];
      if (!d.ok) DL_INST.lines.push({ c: "err", m: "✘ 安装失败：" + (DL_INST.error || "未知错误") });
      dlInstPaintLog(); dlInstPaintFoot();
      if (d.ok) {
        toast("ffmpeg 安装完成，可重试下载任务", "ok");
        dlLoadEnv().then(function () { dlReload(true); });
      } else {
        toast("ffmpeg 安装失败：" + (DL_INST.error || ""), "err");
      }
    })
    .catch(function (e) {
      if (DL_INST.tid !== tid) return;
      DL_INST.tid = "";
      DL_INST.done = true; DL_INST.ok = false;
      DL_INST.error = (e && e.message) || String(e);
      DL_INST.lines.push({ c: "err", m: "✘ " + DL_INST.error });
      dlInstPaintLog(); dlInstPaintFoot();
    });
}
async function dlInstallFfmpeg(taskId) {
  if (taskId) DL_INST.taskId = taskId;
  if (DL_INST.tid) { dlInstShow(); return; }          // 已有安装任务在跑：直接看进度
  const d = await dlReq("/api/env/install?id=ffmpeg&resolve=0");
  if (!d || d.ok === false) { toast("获取安装方案失败：" + ((d && d.error) || "网络异常"), "err"); return; }
  if (!d.enabled) { toast("已禁用一键安装（config.ENABLE_AUTO_INSTALL / ENABLE_EXEC = False）", "err"); return; }
  const plans = d.plans || [];
  const plan = plans.filter(function (p) { return p.mode === "user"; })[0];
  if (!plan) {
    const sys = plans.filter(function (p) { return p.mode === "system" && p.command; })[0];
    toast(sys ? "没有可自动执行的安装方案，请在终端执行：" + sys.command : "没有可用的 ffmpeg 安装方案", "err");
    return;
  }
  if (!plan.enabled) { toast("已禁用一键安装（config.ENABLE_AUTO_INSTALL = False）", "err"); return; }
  const ok = await uiConfirm("一键安装 ffmpeg",
    (plan.label || "官方静态编译版") + (plan.size ? "（" + plan.size + "）" : "") + "\n" +
    "安装到：" + (plan.install_dir || "~/.local") + "，无需管理员权限。\n" +
    "下载完成后自动创建 ~/.local/bin/ffmpeg，装好即可重试该下载任务。",
    "开始安装", false);
  if (!ok) return;
  DL_INST.plan = plan;
  DL_INST.tid = ""; DL_INST.offset = 0; DL_INST.lines = [];
  DL_INST.done = false; DL_INST.ok = false; DL_INST.error = ""; DL_INST.installed = [];
  DL_INST.phase = "正在启动安装任务…";
  dlInstShow();
  const r = await dlReq("/api/env/install", {
    method: "POST", body: JSON.stringify({ id: "ffmpeg", key: plan.key, source: "panel" }),
  });
  if (!r || !r.tid) {
    DL_INST.done = true; DL_INST.ok = false;
    DL_INST.error = (r && r.error) || "启动安装任务失败";
    DL_INST.lines.push({ c: "err", m: "✘ " + DL_INST.error });
    dlInstPaintLog(); dlInstPaintFoot();
    toast("启动安装失败：" + DL_INST.error, "err");
    return;
  }
  DL_INST.tid = r.tid;
  DL_INST.phase = "";
  DL_INST.lines.push({ c: "h", m: r.title || "正在安装 ffmpeg…" });
  dlInstPaintLog(); dlInstPaintFoot();
  dlInstPoll();
}

/* ---------------- 视图二：下载记录 ---------------- */
function dlRenderRecords() {
  const box = $("dlScroll");
  if (!box) return;
  const sub = $("dlQueSub");
  if (sub) sub.textContent = " · 共 " + DL.total + " 条";
  box.classList.add("rec-mode");           // 工具行固定、只有表格滚动
  dlSelPrune();                            // 清掉已不在当前列表里的选中项
  const nSel = dlSelCount();
  let html =
    '<div class="dlc-tools">' +
      '<div class="dlc-search"><i class="bi bi-search"></i>' +
        '<input id="dlRecKw" type="text" spellcheck="false" autocomplete="off" ' +
        'placeholder="搜索文件名 / 来源路径 / 备注" value="' + dlA(DL.kw) + '"></div>' +
      '<select class="dlc-select" id="dlRecStatus">' +
        '<option value="all"' + (DL.status === "all" ? " selected" : "") + '>全部状态</option>' +
        '<option value="active"' + (DL.status === "active" ? " selected" : "") + '>进行中</option>' +
        '<option value="done"' + (DL.status === "done" ? " selected" : "") + '>已完成</option>' +
        '<option value="failed"' + (DL.status === "failed" ? " selected" : "") + '>失败 / 取消</option>' +
      '</select>' +
      '<span style="flex:1"></span>' +
      '<span class="dlc-selbar"' + (nSel ? "" : " hidden") + '>' +
        '已选 <b>' + nSel + '</b> 项' +
        '<button class="dlc-btn sm danger" data-act="sel-del"><i class="bi bi-trash3"></i>删除所选</button>' +
        '<button class="dlc-btn sm" data-act="sel-clear">取消选择</button>' +
      '</span>' +
      '<span style="font-size:11.5px;color:var(--dlc-dim)">共 ' + DL.total + ' 条</span>' +
    '</div>' +
    '<div class="dlc-recscroll">' +
    '<div class="dlc-tablewrap"><table class="dlc-table">' +
      '<thead><tr>' +
        '<th style="width:30px"><input type="checkbox" class="dlc-ck" id="dlSelAll" title="全选 / 全不选"></th>' +
        '<th style="width:112px">时间</th><th>文件 / 来源</th><th style="width:66px">类型</th>' +
        '<th style="width:82px">大小</th><th style="width:96px">进度</th>' +
        '<th style="width:80px">状态</th><th style="width:150px">操作</th>' +
      '</tr></thead><tbody>';
  if (!DL.items.length) {
    html += '<tr><td colspan="8"><div class="dlc-empty" style="padding:38px 0">' +
      '<div class="dlc-ebox"><i class="bi bi-inbox"></i></div><b>' +
      ((DL.kw || DL.status !== "all") ? "没有符合条件的记录" : "还没有下载记录") + '</b></div></td></tr>';
  }
  DL.items.forEach(function (t) {
    const live = DL.running[t.id];
    const st = live ? "downloading" : t.status;
    const srv = dlSrvView(t);
    const size = srv ? (t.srv_size || 0) : (t.size || 0);
    const done = srv ? (t.srv_done || 0) : (live ? live.bytes : (t.done || 0));
    const pct = size > 0 ? Math.min(100, done * 100 / size) : 0;
    const sel = !!DL.sel[t.id];
    html += '<tr class="dlc-rrow' + (sel ? " sel" : "") + '" data-id="' + dlA(t.id) + '">' +
      '<td style="text-align:center"><input type="checkbox" class="dlc-ck" data-id="' +
        dlA(t.id) + '"' + (sel ? " checked" : "") + '></td>' +
      '<td style="color:var(--dlc-dim);white-space:nowrap">' + esc(String(t.ts || "").slice(5)) + '</td>' +
      '<td><div class="dlc-fn" title="' + dlMaskA(t.name) + '">' + esc(dlMaskTitle(t.name)) + '</div>' +
        '<div class="dlc-fp" title="' + dlMaskA((t.src || []).join(" | ") || t.artifact) + '">' +
        esc(dlMaskTitle((t.src || []).join(" | ") || t.artifact || "")) + '</div></td>' +
      '<td>' + (({ zip: "zip 包", text: "文本", url: "链接", torrent: "磁力" })[t.kind] || "单文件") + '</td>' +
      '<td class="dlc-num">' + dlSize(size) + '</td>' +
      '<td class="dlc-num">' + (size ? pct.toFixed(0) + "%" : "-") + '</td>' +
      '<td><span class="dlc-pill ' + st + '">' + dlStatusText(st, t) + '</span></td>' +
      '<td>' +
        dlOpenBtn(t) +
        (!(st === "ready" || st === "done") && dlIsRemote(t)
          ? '<button class="dlc-iconbtn" data-act="start" title="重新根据链接下载到服务器（支持续传）"><i class="bi bi-arrow-repeat"></i></button>'
          : '') +
        ((st === "ready" || st === "done") && t.exists && dlIsRemote(t)
          ? '<button class="dlc-iconbtn" data-act="native" title="下载到本机"><i class="bi bi-download"></i></button>'
          : '') +
        '<button class="dlc-iconbtn" data-act="copy" title="复制下载链接"><i class="bi bi-link-45deg"></i></button>' +
        '<button class="dlc-iconbtn bad" data-act="delete" title="删除记录"><i class="bi bi-trash3"></i></button>' +
      '</td></tr>';
  });
  html += '</tbody></table></div>' +
    '<div class="dlc-pager">' +
      '<button class="dlc-btn sm" data-act="p-prev"' + (DL.page <= 1 ? " disabled" : "") + '>上一页</button>' +
      '<span><b>' + DL.page + '</b> / ' + DL.pages + '</span>' +
      '<button class="dlc-btn sm" data-act="p-next"' + (DL.page >= DL.pages ? " disabled" : "") + '>下一页</button>' +
    '</div>' +
    '</div>';
  box.innerHTML = html;
  dlcSelUpgrade(box);      // 记录视图的状态筛选下拉
}

/* ---------------- 视图三：设置 ---------------- */
function dlSw(key, on) {
  return '<label class="dlc-sw"><input type="checkbox" data-cfg="' + key + '" data-kind="bool"' +
    (on ? " checked" : "") + '><span></span></label>';
}
function dlSel(key, opts, val) {
  return '<select class="dlc-select" data-cfg="' + key + '" data-kind="str">' +
    opts.map(function (o) {
      return '<option value="' + dlA(o.v) + '"' +
        (String(val) === String(o.v) ? " selected" : "") + '>' + esc(o.t) + '</option>';
    }).join("") + '</select>';
}
function dlNum(key, val) {
  return '<input class="dlc-input" type="number" data-cfg="' + key +
    '" data-kind="num" value="' + dlA(val) + '">';
}
function dlSRow(label, desc, ctl) {
  return '<div class="dlc-srow"><div class="dlc-sinfo"><div class="dlc-slabel">' + label +
    '</div><div class="dlc-sdesc">' + desc + '</div></div><div class="dlc-sctl">' + ctl + '</div></div>';
}
function dlRenderSettings() {
  const box = $("dlScroll");
  if (!box) return;
  box.classList.remove("rec-mode");
  const c = DL.cfg || {};
  const u = DL.usage || {};
  box.innerHTML =
    '<div class="dlc-sec"><h3><i class="bi bi-folder2-open"></i>下载位置' +
      '<small>打包产物先落到这里，再下发给浏览器</small></h3>' +
      dlSRow("打包产物目录",
        "多文件 / 文件夹的 zip 先生成在这里；单文件直接读源文件，不额外占用空间",
        '<div class="dlc-pathbox"><span><bdi>' + esc(c.artifact_dir || "-") + '</bdi></span></div>' +
        '<button class="dlc-btn sm" data-act="pickdir"><i class="bi bi-folder2-open"></i>选择</button>') +
      dlSRow("产物保留天数", "超过这个天数的已结束任务会被自动清理（0 = 不自动清理）",
        dlNum("keep_days", c.keep_days)) +
      dlSRow("记录最多保留", "超出后自动删除最旧的已结束记录（进行中的任务不会被删）",
        dlNum("max_rows", c.max_rows)) +
    '</div>' +
    '<div class="dlc-sec"><h3><i class="bi bi-lightning-charge"></i>传输' +
      '<small>断点续传 · 并发 · 限速</small></h3>' +
      dlSRow("断点续传", "中断 / 暂停后从上次位置继续，而不是重新下载整个文件",
        dlSw("resume", c.resume)) +
      dlSRow("优先用「另存为」写盘",
        "浏览器支持时先选保存位置，边下边写；刷新页面后接着续写（不支持时自动退回内存方式）",
        dlSw("use_fs", c.use_fs)) +
      dlSRow("同时下载任务数", "同时进行的最大任务数（1–5）",
        dlSel("concurrency", [{ v: 1, t: "1 个" }, { v: 2, t: "2 个" }, { v: 3, t: "3 个" },
          { v: 4, t: "4 个" }, { v: 5, t: "5 个" }], c.concurrency)) +
      dlSRow("下载限速（KB/s）", "0 = 不限速；需要给别的程序留带宽时设置",
        dlNum("throttle_kbps", c.throttle_kbps)) +
      dlSRow("新建后自动开始", "打包完成后自动开始下载（关闭则只入队，等你点开始）",
        dlSw("auto_start", c.auto_start)) +
      dlSRow("完成 / 失败时提示", "右下角 Toast 提示下载结果", dlSw("notify", c.notify)) +
    '</div>' +
    '<div class="dlc-sec"><h3><i class="bi bi-file-earmark-zip"></i>打包' +
      '<small>新建下载时的默认打包方式</small></h3>' +
      dlSRow("压缩级别", "0 = 仅存储（最快、包最大）；6 = 默认；9 = 最高压缩（最慢）",
        dlSel("zip_level", [{ v: 0, t: "0 · 仅存储" }, { v: 1, t: "1 · 最快" }, { v: 3, t: "3" },
          { v: 6, t: "6 · 默认" }, { v: 9, t: "9 · 最高" }], c.zip_level)) +
      dlSRow("包含隐藏文件", "打包时带上 .env、.gitignore 这类点开头的文件",
        dlSw("include_hidden", c.include_hidden)) +
      dlSRow("保留目录结构", "关闭后所有文件平铺在压缩包根目录（重名自动加序号）",
        dlSw("keep_structure", c.keep_structure)) +
    '</div>' +
    '<div class="dlc-sec"><h3><i class="bi bi-globe2"></i>网络下载' +
      '<small>链接 / 磁力 的默认参数（服务器端多线程抓取）</small></h3>' +
      dlSRow("默认保存目录",
        "新建链接下载时落盘的位置；磁力 / BT 也下载到这里",
        '<div class="dlc-pathbox"><span><bdi>' + esc(c.save_dir || c.artifact_dir || "-") + '</bdi></span></div>' +
        '<button class="dlc-btn sm" data-act="picknetdir"><i class="bi bi-folder2-open"></i>选择</button>') +
      dlSRow("默认线程数", "HTTP / HTTPS 多线程分段下载的连接数（1–32，FTP 始终单连接）",
        dlNum("threads", c.threads)) +
      dlSRow("默认代理", "留空则走系统 / 环境变量代理；例：http://127.0.0.1:7890",
        '<input class="dlc-input" type="text" data-cfg="proxy" data-kind="str" ' +
        'placeholder="http://127.0.0.1:7890" value="' + dlA(c.proxy || "") + '" style="width:220px">') +
    '</div>' +
    '<div class="dlc-sec"><h3><i class="bi bi-eye-slash"></i>标题显示' +
      '<small>违规字打码 · 仅影响界面显示</small></h3>' +
      dlSRow("标题违规字打码（✴）",
        '开启后按内置违规词库（约 2.5 万条）把下载标题 / 来源中的违规字替换为 ✴ 显示；关闭则正常显示。' +
        '只改显示，不修改真实文件名、下载内容与「复制全部信息」，行内重命名仍使用原文件名。' +
        ' <a href="/static/sensitive_words.txt" target="_blank" rel="noopener">查看词库</a>',
        dlSw("mask_title", c.mask_title)) +
      dlSRow("命中即整行打码",
        '严格模式：只要标题命中任意一个违规词，就把整个标题打码（保留扩展名），避免未收录的人名 / 上下文继续泄漏',
        dlSw("mask_strict", c.mask_strict)) +
      dlSRow("自定义补充词",
        '词库总有漏网之鱼：把新遇到的违规词 / 黑话加到这里（每行一个或逗号分隔），保存后立即并入词库生效',
        '<textarea class="dlc-ta" id="dlMaskExtra" placeholder="每行一个或逗号分隔，例如：吃瓜、大秀、露脸"' +
        '>' + esc(c.mask_extra || "") + '</textarea>' +
        '<button class="dlc-btn sm" data-act="save-mask-extra" style="margin-top:6px">' +
        '<i class="bi bi-check2"></i>保存补充词</button>') +
    '</div>' +
    '<div class="dlc-sec"><h3><i class="bi bi-bell"></i>通知' +
      '<small>下载完成 / 失败时推送到桌面 · 邮件 · 群机器人</small></h3>' +
      dlSRow("启用通知",
        "一键开关；触发事件、推送账号与文案在「设置 → 下载通知」里配置",
        // 开关状态直接用已加载的 DL.notify 渲染；还不知道状态时先隐藏（pending），
        // 否则会先画出"关"再滑成"开"，看着像按钮在跳
        '<label class="dlc-sw' + (DL.notify ? "" : " pending") + '"><input type="checkbox" id="dcNotifySw"' +
        (DL.notify && DL.notify.enabled ? " checked" : "") + '><span></span></label>' +
        '<button class="dlc-btn sm" data-act="dln-open"><i class="bi bi-sliders2"></i> 详细设置</button>') +
    '</div>' +
    '<div class="dlc-sec"><h3><i class="bi bi-hdd-stack"></i>存储' +
      '<small>产物与记录占用</small></h3>' +
      '<div class="dlc-srow"><div class="dlc-sinfo"><div class="dlc-slabel">当前占用</div>' +
        '<div class="dlc-sdesc">只统计下载中心生成的产物文件，不含该目录里的其它文件</div>' +
        '<div class="dlc-usage">' +
          '<div><span>产物文件</span><b id="dlUArt">' + (u.artifacts || 0) + ' 个</b></div>' +
          '<div><span>下载占用</span><b id="dlUBytes">' + dlSize(u.artifact_bytes || 0) + '</b></div>' +
          '<div><span id="dlURecLbl">' + (u.records_cleaned
            ? '记录条数 · 已清理 ' + u.records_cleaned : '记录条数') +
            '</span><b id="dlURec">' + (u.records || 0) + ' 条</b></div>' +
          '<div><span>磁盘可用</span><b id="dlUDisk">' +
            (u.disk_free ? (dlSize(u.disk_free) + ' / ' + dlSize(u.disk_total)) : '—') +
            '</b></div>' +
        '</div></div>' +
        '<div class="dlc-sctl"><button class="dlc-btn sm danger" data-act="clean">' +
          '<i class="bi bi-eraser"></i>清理产物</button></div></div>' +
      '<div style="margin-top:10px;font-size:11px;color:var(--dlc-dim);line-height:1.8">' +
        '提示：单文件下载直接读源文件，不复制；「已清理」指记录还在但本地文件已删除。' +
        '磁盘可用 = 当前产物目录所在分区的剩余空间，与该目录里的其它文件无关。</div>' +
    '</div>';
  dlcSelUpgrade(box);      // 设置页里的数据配置下拉（并发 / 压缩级别 / 清理等）
  dlLoadNotify();          // 通知分区：拉配置 + 渲染可勾选的渠道账号
}

/* ---------------- 下载通知（详情在「设置 → 下载通知」，这里只放一个总开关） ---------------- */
async function dlLoadNotify() {
  const d = await dlReq("/api/dl/notify");
  if (d && d.ok && d.cfg) DL.notify = d.cfg;
  const sw = $("dcNotifySw");
  if (!sw) return;
  if (DL.notify) sw.checked = !!DL.notify.enabled;
  // 数据到了（或请求失败）就把开关显示出来：pending 状态是 visibility:hidden，不占动画
  const lb = sw.closest(".dlc-sw");
  if (lb) lb.classList.remove("pending");
}
async function dlSaveNotify(patch) {
  const d = await dlReq("/api/dl/notify", { method: "POST", body: JSON.stringify(patch || {}) });
  if (!d.ok) {
    toast("下载通知设置保存失败：" + (d.error || ""), "err");
    return false;
  }
  DL.notify = d.cfg;
  toast(patch && patch.enabled ? "已开启下载通知" : "已关闭下载通知", "ok");
  return true;
}

/* ---------------- 事件 ---------------- */
function dlFindTask(id) {
  return (DL.tasks || []).filter(function (x) { return x.id === id; })[0] ||
    (DL.items || []).filter(function (x) { return x.id === id; })[0] || null;
}
/* 「打开」按钮：产物存在时，用内置编辑器区打开（视频/音频/图片走内嵌播放器，
 * zip 走压缩包查看器，文本走编辑器）。产物路径是服务器绝对路径，/api/stream、
 * /api/preview 均支持任意绝对路径，openFile 能正确按扩展名分发。 */
function dlOpenBtn(t) {
  if (!t || !t.exists || !t.artifact) return "";
  // 未完成（失败 / 取消 / 暂停 / 进行中）的任务不给打开：产物路径可能是同名任务的文件
  if (t.status !== "ready" && t.status !== "done") return "";
  const ext = String(t.name || t.artifact || "").split(".").pop().toLowerCase();
  const media = ["mp4", "mkv", "webm", "avi", "mov", "flv", "m4v", "ts", "wmv",
    "mp3", "wav", "flac", "aac", "m4a", "ogg", "opus",
    "jpg", "jpeg", "png", "gif", "webp", "bmp", "svg"].indexOf(ext) >= 0;
  return '<button class="dlc-iconbtn" data-act="open" title="' +
    (media ? "用内置播放器打开" : "用内置编辑器打开") +
    '"><i class="bi ' + (media ? "bi-play-circle" : "bi-file-earmark-text") + '"></i></button>';
}
function dlOpenArtifact(id) {
  const t = dlFindTask(id);
  if (!t || !t.exists || !t.artifact) { toast("产物不存在或已被清理", "warn"); return; }
  if (typeof openFile !== "function") { toast("编辑器未就绪，请刷新页面", "err"); return; }
  openFile(t.artifact, t.name || String(t.artifact).split("/").pop());
}
/* ---------------- 任务详情（悬浮框，展示全部字段 + 完整报错） ---------------- */
function dlInfoBtn() {
  return '<button class="dlc-iconbtn" data-act="info" title="查看详情（全部信息 / 报错）">' +
    '<i class="bi bi-info-circle"></i></button>';
}
function dlCopyText(txt, okMsg) {
  const done = function () { toast(okMsg || "已复制", "ok"); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(txt).then(done).catch(function () { window.prompt("复制", txt); });
  } else if (typeof copyText === "function") {
    try { copyText(txt); done(); } catch (_) { window.prompt("复制", txt); }
  } else {
    window.prompt("复制", txt);
  }
}
function dlInfoRow(k, v, cls) {
  if (v === undefined || v === null || v === "") v = "-";
  return '<div class="dlc-ifrow' + (cls ? " " + cls : "") + '">' +
    '<span class="dlc-ifk">' + k + '</span><span class="dlc-ifv">' + v + '</span></div>';
}
function dlInfoOpen(id) {
  const t = dlFindTask(id);
  if (!t) { toast("任务信息已过期，请刷新", "warn"); return; }
  const live = DL.running[t.id];
  const st = live ? "downloading" : t.status;
  const pr = dlCalcProg(t, live, st);
  const meta = t.meta || {};
  const lines = [];                        // 「复制全部」用的纯文本
  const push = function (k, raw, html) {
    lines.push(k + "：" + (raw === undefined || raw === null ? "-" : raw));
    return dlInfoRow(k, html === undefined ? esc(String(raw === undefined || raw === null ? "-" : raw)) : html);
  };
  let body = "";
  body += push("任务 ID", t.id, '<code>' + esc(t.id) + '</code>');
  body += push("文件名", t.name, esc(dlMaskTitle(t.name)));
  body += push("状态", dlStatusText(st, t),
    '<span class="dlc-pill ' + st + '">' + dlStatusText(st, t) + '</span>');
  body += push("类型", t.kind);
  body += push("创建时间", t.ts);
  body += push("大小", pr.noSize ? "未知（ffmpeg 拉流中）" : dlSize(pr.size));
  body += push("已下载", dlSize(pr.done) + (pr.noSize ? "" : " · " + pr.pct.toFixed(1) + "%"));
  if (dlIsRemote(t)) {
    body += push("服务器进度",
      (t.srv_size ? dlSize(t.srv_done || 0) + " / " + dlSize(t.srv_size) : dlSize(t.srv_done || 0)));
    body += push("并发线程", t.threads);
  }
  body += push("下载次数", t.hits || 0);
  const srcTxt = dlIsRemote(t) ? (t.url || "")
    : ((t.src || []).join("\n") || t.src_dir || "");
  body += push("来源" + (dlIsRemote(t) ? "链接" : "路径"), srcTxt,
    '<span class="dlc-iflong">' + esc(dlMaskTitle(srcTxt || "-")) + '</span>' +
    (srcTxt ? ' <button class="dlc-mini" data-a="copy-src">复制</button>' : ''));
  body += push("保存目录", t.save_dir,
    '<span class="dlc-iflong">' + esc(dlMaskTitle(t.save_dir || "-")) + '</span>');
  body += push("产物文件", t.artifact,
    '<span class="dlc-iflong">' + esc(dlMaskTitle(t.artifact || "-")) + '</span>' +
    (t.exists ? ' <em class="dlc-ifok">存在</em>' : ' <em class="dlc-ifbad">已清理</em>'));
  body += push("备注", t.note);
  if (t.opts && t.opts.proxy)
    body += push("代理", t.opts.proxy,
      '<span class="dlc-iflong">' + esc(t.opts.proxy) + '</span>');
  if (meta && meta.ok) {
    body += push("HLS 信息",
      "分片 " + (meta.total || 0) + " 个 · 时长 " + Math.round(meta.duration || 0) + " 秒" +
      (meta.enc ? " · AES-128 加密（分片下载 · ffmpeg 解密拼接）" : " · 未加密"),
      esc("分片 " + (meta.total || 0) + " 个 · 时长 " + Math.round(meta.duration || 0) + " 秒" +
        (meta.enc ? " · AES-128 加密（分片下载 · ffmpeg 解密拼接）" : " · 未加密")));
  }
  if (Array.isArray(t.segs) && t.segs.length) {
    const doneSeg = t.segs.filter(function (s) { return s && s.done > 0; }).length;
    body += push("分段进度", doneSeg + " / " + t.segs.length,
      doneSeg + " / " + t.segs.length + " 段已下载");
  }
  const errTxt = String(t.error || "").trim();
  if (errTxt) {
    lines.push("错误信息：" + errTxt);
    body += '<div class="dlc-ifrow col"><span class="dlc-ifk">错误信息</span>' +
      '<div class="dlc-iferr" id="dlInfoErr">' + esc(errTxt) + '</div>' +
      '<div class="dlc-ifacts">' +
        '<button class="dlc-mini" data-a="copy-err"><i class="bi bi-clipboard"></i>复制报错</button>' +
        (dlErrNeedFfmpeg(t)
          ? '<button class="dlc-mini primary" data-a="install-ffmpeg"><i class="bi bi-download"></i>一键安装 ffmpeg</button>'
          : '') +
      '</div></div>';
  }
  const m = document.createElement("div");
  m.className = "dlc-mask";
  m.innerHTML =
    '<div class="dlc-info">' +
      '<div class="dlc-info-hd"><i class="bi bi-info-circle"></i><b>任务详情</b>' +
        '<span class="dlc-info-nm" title="' + dlMaskA(t.name || "") + '">' + esc(dlMaskTitle(t.name || "")) + '</span>' +
        '<button class="dlc-info-x" data-a="close" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
      '<div class="dlc-info-bd">' + body + '</div>' +
      '<div class="dlc-info-ft">' +
        '<button class="dlc-btn sm" data-a="copy-all"><i class="bi bi-clipboard-check"></i>复制全部信息</button>' +
        '<button class="dlc-btn sm" data-a="close">关闭</button>' +
      '</div>' +
    '</div>';
  document.body.appendChild(m);
  requestAnimationFrame(function () { m.classList.add("show"); });
  const close = function () {
    m.classList.remove("show");
    setTimeout(function () { m.remove(); }, 180);
    document.removeEventListener("keydown", onKey, true);
  };
  const onKey = function (ev) { if (ev.key === "Escape") { ev.stopPropagation(); close(); } };
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", function (ev) {
    if (ev.target === m) return close();
    const b = ev.target.closest("[data-a]");
    if (!b) return;
    const a = b.dataset.a;
    if (a === "close") return close();
    if (a === "copy-all") return dlCopyText(lines.join("\n"), "任务信息已复制");
    if (a === "copy-err") return dlCopyText(errTxt, "报错信息已复制");
    if (a === "install-ffmpeg") { close(); return dlInstallFfmpeg(id); }
    if (a === "copy-src") return dlCopyText(srcTxt, "来源已复制");
  });
}
/* 点击文件名 → 行内输入框；Enter / 失焦保存，Esc 取消 */
function dlBeginRename(nameEl, id) {
  const t = dlFindTask(id);
  if (!t || !nameEl || DL.renamingId) return;
  if (t.exists === false && (t.status === "ready" || t.status === "done")) {
    toast("产物已清理，无法重命名", "warn");
    return;
  }
  const old = String(t.name || "");
  DL.renamingId = id;
  nameEl.classList.add("editing");
  nameEl.innerHTML = '<input class="dlc-tname-input" type="text" maxlength="180" spellcheck="false" value="' + dlA(old) + '">';
  const input = nameEl.querySelector("input");
  if (!input) { DL.renamingId = ""; return; }
  input.focus();
  input.select();
  let done = false;
  const finish = async function (save) {
    if (done) return;
    done = true;
    const val = (input.value || "").trim();
    document.removeEventListener("mousedown", outside, true);
    DL.renamingId = "";
    if (!save || !val || val === old) { dlRenderTasks(); return; }
    try {
      const d = await dlReq("/api/dl/tasks/" + encodeURIComponent(id) + "/rename", {
        method: "POST", body: JSON.stringify({ name: val })
      });
      if (!d.ok) toast(d.error || "重命名失败", "err");
      else toast((d.file_renamed ? "已重命名文件和记录：" : "已重命名：") +
        (d.task && d.task.name || val), "ok");
    } catch (e) {
      toast("重命名失败：" + ((e && e.message) || e), "err");
    }
    dlReload(true);
  };
  const outside = function (e) { if (e.target !== input) finish(true); };
  document.addEventListener("mousedown", outside, true);
  input.addEventListener("click", function (e) { e.stopPropagation(); });
  input.addEventListener("keydown", function (e) {
    e.stopPropagation();
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
  });
  input.addEventListener("blur", function () { finish(true); }, { once: true });
}
function dlOnClick(e) {
  const el = e.target.closest("[data-act]");
  if (!el) return;
  const act = el.dataset.act;
  const row = el.closest("[data-id]");
  const id = row ? row.dataset.id : "";
  const t = id ? dlFindTask(id) : null;
  if (act === "rename") return dlBeginRename(el, id);
  if (act === "install-ffmpeg") return dlInstallFfmpeg(id);
  if (act === "new") return dlPickOpen({});
  // 「详细设置」→ 设置页的下载通知分区
  if (act === "dln-open") {
    if (typeof window.openSettingsTab === "function") window.openSettingsTab("sec-dl-notify");
    return;
  }
  if (act === "tab-act" || act === "tab-fin" || act === "tab-fail") {
    dlFlashClear();   // 手动切 tab = 放弃定位，之后渲染不再强制切回原分组
    DL.tab = act === "tab-act" ? "act" : (act === "tab-fail" ? "fail" : "fin");
    return dlRender();
  }
  if (act === "refresh") return dlReload();
  if (act === "cur") return dlAddCurrent();
  if (act === "export") { window.open("/api/dl/export.csv", "_blank"); return; }
  if (act === "clear") return dlClearRecords();
  if (act === "clean") return dlCleanArtifacts();
  if (act === "reset-cfg") return dlResetCfg();
  if (act === "save-mask-extra") {
    const ta = $("dlMaskExtra");
    return dlSaveCfg({ mask_extra: ta ? ta.value : "" });
  }
  if (act === "pickdir") return dlPickDir();
  if (act === "picknetdir") return dlPickNetDir();
  if (act === "p-prev") { if (DL.page > 1) { DL.page--; dlLoadRecords(); } return; }
  if (act === "p-next") { if (DL.page < DL.pages) { DL.page++; dlLoadRecords(); } return; }
  if (act === "sel-del") return dlDeleteSelected();
  if (act === "sel-clear") { DL.sel = {}; return dlSelRefresh(); }
  if (act === "pause-all") return dlPauseAll();
  if (act === "resume-all") return dlResumeAll();
  if (!t && (act === "start" || act === "retry")) { toast("任务信息已过期，请刷新", "warn"); return; }
  if (act === "start") return dlStartTask(t);
  if (act === "pause") return dlStopTask(id);
  if (act === "cancel") return dlTaskAction(id, "cancel").then(function () { dlReload(true); });
  if (act === "reset") return dlTaskAction(id, "reset").then(function () { dlReload(true); });
  if (act === "delete") return dlDeleteTask(id);
  if (act === "native") return dlConfirmNative(el, id);
  if (act === "open") return dlOpenArtifact(id);
  if (act === "info") return dlInfoOpen(id);
  if (act === "copy") return dlCopyLink(id);
  if (act === "segs") return dlSegsOpen(id);
}
let _dlRecTimer = 0;
function dlOnInput(e) {
  if (e.target.id !== "dlRecKw") return;
  clearTimeout(_dlRecTimer);
  const v = e.target.value;
  _dlRecTimer = setTimeout(function () {
    DL.kw = v.trim(); DL.page = 1; dlLoadRecords();
  }, 280);
}
function dlOnChange(e) {
  const ck = e.target.closest ? e.target.closest("input.dlc-ck") : null;
  if (ck) {                                  // 记录多选：单行勾选 / 表头全选
    if (ck.id === "dlSelAll") {
      DL.sel = {};
      if (ck.checked) DL.items.forEach(function (t) { DL.sel[t.id] = 1; });
    } else if (ck.dataset.id) {
      if (ck.checked) DL.sel[ck.dataset.id] = 1;
      else delete DL.sel[ck.dataset.id];
    }
    return dlSelRefresh();
  }
  if (e.target.id === "dlRecStatus") {
    DL.status = e.target.value || "all";
    DL.page = 1;
    return dlLoadRecords();
  }
  // 下载通知：只有总开关（详细设置在「设置 → 下载通知」）
  if (e.target.id === "dcNotifySw") {
    return dlSaveNotify({ enabled: !!e.target.checked });
  }
  const el = e.target.closest("[data-cfg]");
  if (!el) return;
  const key = el.dataset.cfg;
  const kind = el.dataset.kind;
  const val = kind === "bool" ? !!el.checked : (kind === "num" ? Number(el.value) : el.value);
  const patch = {};
  patch[key] = val;
  dlSaveCfg(patch);
}

/* ---------------- 任务操作 ---------------- */
async function dlTaskAction(id, action, extra) {
  const d = await dlReq("/api/dl/tasks/" + encodeURIComponent(id) + "/action", {
    method: "POST",
    body: JSON.stringify(Object.assign({ action: action }, extra || {})),
  });
  if (!d.ok) { toast(d.error || "操作失败", "err"); return null; }
  return d.task || null;
}

/* ---------------- 切片查看：m3u8 分片下载 / 重试情况 ---------------- */
let _dlSegsTimer = 0;
function dlSegsMask() {
  let m = document.getElementById("dlcSegsMask");
  if (!m) {
    m = document.createElement("div");
    m.id = "dlcSegsMask";
    m.className = "dlc-mask";
    m.addEventListener("click", function (e) {
      if (e.target === m || e.target.closest("[data-segs]")) dlSegsClose();
    });
    document.body.appendChild(m);
  }
  return m;
}
function dlSegsClose() {
  clearInterval(_dlSegsTimer);
  const m = document.getElementById("dlcSegsMask");
  if (m) { m.classList.remove("show"); m.innerHTML = ""; }
}
async function dlSegsOpen(id) {
  const m = dlSegsMask();
  m.innerHTML = '<div class="dlc-pick dlc-segs"><div class="dlc-loading">加载中…</div></div>';
  m.classList.add("show");
  clearInterval(_dlSegsTimer);
  const tick = function () {
    const mm = document.getElementById("dlcSegsMask");
    if (!mm || !mm.classList.contains("show")) { clearInterval(_dlSegsTimer); return; }
    dlSegsPaint(id);
  };
  await dlSegsPaint(id);
  _dlSegsTimer = setInterval(tick, 2000);
}
const SEGS_ST_TXT = { ok: "已完成", run: "下载中", retry: "重试中", wait: "等待", fail: "失败" };
async function dlSegsPaint(id) {
  const m = document.getElementById("dlcSegsMask");
  const box = m ? m.querySelector(".dlc-segs") : null;
  if (!box) return;
  const d = await dlReq("/api/dl/tasks/" + encodeURIComponent(id) + "/segs")
    .catch(function () { return null; });
  if (!d || !d.ok) {
    box.innerHTML = '<div class="dlc-loading">' + esc((d && d.error) || "加载失败") + '</div>';
    return;
  }
  const sv = d.segs;
  let head = '<div class="dlc-segs-head">' +
    '<i class="bi bi-stack"></i><b class="dlc-segs-title">' + esc(dlMaskTitle(d.name || "任务")) + '</b>' +
    '<span class="dlc-pill ' + esc(d.status || "") + '">' + esc(dlStatusText(d.status || "", null)) + '</span>' +
    '<span class="dlc-sp"></span>' +
    '<button class="dlc-iconbtn" data-segs="close" title="关闭"><i class="bi bi-x-lg"></i></button>' +
    '</div>';
  let body = "";
  if (sv && sv.mode === "ffmpeg") {
    // 加密流：展示 ffmpeg 整体拉流指标
    const run = d.status === "downloading";
    const stale = run && sv.ts > 0 && (Date.now() / 1000 - sv.ts) > 8;
    const total = Number(sv.total) || 0;
    const cells = [];
    if (sv.out_time) cells.push(["已处理时长", sv.out_time]);
    if (total > 0) cells.push(["总时长", dlDur(total)]);
    if (sv.speed) cells.push(["拉流速度", sv.speed + "（相对时长）"]);
    if (sv.bitrate) cells.push(["平均码率", sv.bitrate]);
    if (sv.size) cells.push(["已产出", dlSize(Number(sv.size) || 0)]);
    body = '<div class="dlc-ffstat">' +
      '<div class="dlc-ffrow"><span>整体进度</span><b>' + (sv.percent || 0) + '%</b></div>' +
      '<div class="dlc-bar"><i style="width:' + (sv.percent || 0) + '%"></i></div>' +
      (cells.length
        ? '<div class="dlc-ffgrid">' + cells.map(function (c) {
            return '<div><label>' + esc(c[0]) + '</label><b>' + esc(c[1]) + '</b></div>';
          }).join("") + '</div>'
        : '<div class="dlc-loading">正在启动 ffmpeg，等待第一个进度包…</div>') +
      (stale ? '<p class="dlc-ffwarn"><i class="bi bi-exclamation-triangle"></i> ' +
        Math.round(Date.now() / 1000 - sv.ts) + ' 秒没有新进度——大概率是源站限速，只能慢慢等；不是程序卡死。</p>' : '') +
      '<p class="dlc-ffnote">该任务为加密 HLS 流，由 ffmpeg 单连接整体拉流解密封装，' +
      '不按切片下载，因此没有单切片状态。速度取决于源站，暂停后继续会从头重新下载。</p>' +
      '</div>';
  } else if (!sv || !sv.segs || !Object.keys(sv.segs).length) {
    body = '<div class="dlc-segs-empty">' +
      '<i class="bi bi-inbox"></i><b>暂无切片信息</b>' +
      '<p>分片台账在下载过程中生成；任务合并完成后切片数据会随临时目录清理。</p>' +
      '</div>';
  } else {
    const segs = sv.segs;
    const keys = Object.keys(segs).sort(function (a, b) {
      return (parseInt(a, 10) || 0) - (parseInt(b, 10) || 0);
    });
    const cnt = { ok: 0, run: 0, retry: 0, wait: 0, fail: 0 };
    keys.forEach(function (k) {
      const s = segs[k] || {};
      const st = s.st || "wait";
      cnt[st] = (cnt[st] || 0) + 1;
    });
    const retryN = keys.filter(function (k) { return (segs[k].tries || 0) > 0; }).length;
    body = '<div class="dlc-segs-sum">' +
      '<span>共 <b>' + keys.length + '</b> 片</span>' +
      '<span class="ok"><i class="bi bi-check2"></i>完成 ' + (cnt.ok || 0) + '</span>' +
      '<span class="run"><i class="bi bi-arrow-down"></i>下载中 ' + (cnt.run || 0) + '</span>' +
      '<span class="retry"><i class="bi bi-arrow-repeat"></i>重试中 ' + (cnt.retry || 0) + '</span>' +
      '<span class="wait"><i class="bi bi-hourglass"></i>等待 ' + (cnt.wait || 0) + '</span>' +
      '<span class="bad"><i class="bi bi-x"></i>失败 ' + (cnt.fail || 0) + '</span>' +
      (retryN ? '<span class="warn"><i class="bi bi-history"></i>触发过重试 ' + retryN + ' 片</span>' : '') +
      '</div>';
    body += '<div class="dlc-segs-grid">';
    keys.forEach(function (k) {
      const s = segs[k] || {};
      const st = s.st || "wait";
      const isInit = k === "init";
      const label = isInit ? "init" : (parseInt(k, 10) + 1);
      const bits = ["#" + label + " · " + (SEGS_ST_TXT[st] || st)];
      if (s.tries > 0) bits.push("尝试 " + (s.tries + (st === "fail" ? 0 : 1)) + " 次");
      if (s.size) bits.push(dlSize(s.size));
      if (s.err) bits.push(s.err);
      body += '<div class="dlc-segc ' + esc(st) + '" title="' + dlA(bits.join(" · ")) + '">' +
        esc(String(label)) +
        (s.tries > 0 && st !== "fail" ? '<u>' + s.tries + '</u>' : '') +
        (st === "fail" ? '<i class="bi bi-x"></i>' : '') +
        '</div>';
    });
    body += '</div>';
  }
  box.innerHTML = head + '<div class="dlc-segs-body">' + body + '</div>';
}

/* 任务创建至今多少分钟（ts 形如 "2026-10-30 18:23:09"）；解析不了返回 0 */
function dlTaskAgeMin(t) {
  const s = String((t && t.ts) || "").trim();
  if (!s) return 0;
  const ms = Date.parse(s.replace(" ", "T"));
  if (!ms) return 0;
  return Math.max(0, (Date.now() - ms) / 60000);
}
async function dlStartTask(t) {
  if (!t || DL.running[t.id]) return;
  if (dlIsRemote(t)) {
    // 网络下载由服务器完成；已就绪且产物还在 → 直接拉到本机
    // 产物已被清理（重启清理 / 手动清理）→ 不开新标签页，改为让服务器重新抓一遍
    if ((t.status === "ready" || t.status === "done") && t.exists !== false) return dlNative(t.id);
    // 播放链接是带时效签名的临时地址：任务放置过久后旧的 URL 基本已失效，
    // 重试只会再失败一次，这里先提示用户重新复制链接
    const ageMin = dlTaskAgeMin(t);
    if (ageMin > 20) {
      const ok = await uiConfirm("链接可能已过期",
        "这条任务创建于 " + Math.round(ageMin) + " 分钟前，播放链接的签名有效期通常只有 20~30 分钟，" +
        "继续重试大概率仍会失败。\n建议回网站重新复制一条新的播放链接新建任务。仍要重试吗？", "仍要重试", false);
      if (!ok) return;
    }
    await dlTaskAction(t.id, "start");
    return dlReload(true);
  }
  if (t.status === "building" || t.status === "pending") { toast("还在打包，请稍候", "warn"); return; }
  if (!t.exists) { toast("产物已被清理，请重新创建任务", "err"); return; }
  const cfg = DL.cfg || {};
  const max = Math.max(1, Number(cfg.concurrency) || 2);
  if (Object.keys(DL.running).length >= max) {
    toast("已达同时下载上限（" + max + " 个），先暂停一个再试", "warn");
    return;
  }
  // 用后端返回的最新任务（已下完的任务会被重置游标），避免拿旧的 done 去续传
  const nt = await dlTaskAction(t.id, "start");
  dlTransfer(nt || t);
}

function dlStopTask(id) {
  const t = dlFindTask(id);
  if (t && dlIsRemote(t)) {                     // 服务器端下载：让引擎停下并保存分片进度
    dlTaskAction(id, "pause").then(function () { dlReload(true); });
    return;
  }
  const st = DL.running[id];
  if (!st) { toast("该任务当前没有在传输", "warn"); return; }
  try { st.ctrl.abort(); } catch (_) { }
}
function dlStopAll() {
  Object.keys(DL.running).forEach(function (id) {
    try { DL.running[id].ctrl.abort(); } catch (_) { }
  });
}
/* 全部暂停：正在传输的远程任务交给服务器暂停（保存分片进度），本地任务中断客户端请求 */
async function dlPauseAll() {
  const targets = (DL.tasks || []).filter(function (t) {
    return !!DL.running[t.id] || t.status === "downloading";
  });
  if (!targets.length) { toast("没有正在传输的任务", "info"); return; }
  for (let i = 0; i < targets.length; i++) {
    const t = targets[i];
    try {
      if (dlIsRemote(t)) await dlTaskAction(t.id, "pause");
      else {
        const st = DL.running[t.id];
        if (st) { try { st.ctrl.abort(); } catch (_) { } }
      }
    } catch (_) { }
  }
  toast("已暂停 " + targets.length + " 个任务", "ok");
  dlReload(true);
}
/* 全部继续：把所有已暂停的任务重新入队（服务器按并发数逐个恢复，断点续传） */
async function dlResumeAll() {
  const targets = (DL.tasks || []).filter(function (t) { return t.status === "paused"; });
  if (!targets.length) { toast("没有已暂停的任务", "info"); return; }
  for (let i = 0; i < targets.length; i++) {
    try { await dlTaskAction(targets[i].id, "start"); } catch (_) { }
  }
  toast("已继续 " + targets.length + " 个任务", "ok");
  dlReload(true);
}

async function dlDeleteTask(id) {
  const res = await dlAskDelSel(1, true);
  if (!res || !res.ok) return;
  const d = await dlReq("/api/dl/tasks/" + encodeURIComponent(id) + "/action", {
    method: "POST", body: JSON.stringify({
      action: "delete", keep_file: !res.delFiles,
    }),
  });
  if (!d.ok) { toast(d.error || "删除失败", "err"); return; }
  delete DL.running[id];
  delete DL.handles[id];
  toast("已删除", "ok");
  dlReload(true);
}

/* ---------------- 记录多选：勾选 / 全选 / 批量删除 ---------------- */
function dlSelCount() { return Object.keys(DL.sel).length; }
function dlSelPrune() {                       // 只保留当前列表里存在的选中项
  const ids = {};
  (DL.items || []).forEach(function (t) { ids[t.id] = 1; });
  Object.keys(DL.sel).forEach(function (id) { if (!ids[id]) delete DL.sel[id]; });
}
function dlSelRefresh() {                     // 不重绘表格，只刷新选中相关 UI
  const n = dlSelCount();
  const bar = document.querySelector("#dlScroll .dlc-selbar");
  if (bar) {
    bar.hidden = n === 0;
    const b = bar.querySelector("b");
    if (b) b.textContent = n;
  }
  const all = document.getElementById("dlSelAll");
  if (all) {
    all.checked = n > 0 && DL.items.length > 0 && n === DL.items.length;
    all.indeterminate = n > 0 && n < DL.items.length;
  }
  document.querySelectorAll("#dlScroll .dlc-rrow").forEach(function (tr) {
    const on = !!DL.sel[tr.dataset.id];
    tr.classList.toggle("sel", on);
    const ck = tr.querySelector("input.dlc-ck");
    if (ck) ck.checked = on;               // 同步行内勾选框（全选 / 全不选 / 右键菜单触发时）
  });
}
/* 删除确认（带「是否删除本地下载内容」勾选，默认不勾选）：
 * 返回 Promise<{ok:true, delFiles:boolean}> 或 {ok:false} */
function dlAskDelSel(n, single) {
  return new Promise(function (resolve) {
    const m = document.createElement("div");
    m.className = "dlc-mask";
    m.innerHTML =
      '<div class="dlc-delbox">' +
        '<div class="dlc-cpop-tt"><i class="bi bi-exclamation-triangle"></i>' +
          (single ? "删除下载任务" : "批量删除下载记录") + '</div>' +
        '<div class="dlc-cpop-msg" id="dlDelMsg"></div>' +
        '<label class="dlc-delck"><input type="checkbox" id="dlDelFilesChk">' +
          '<span>同时删除本地下载的内容（服务器上的文件）</span></label>' +
        '<div class="dlc-cpop-btns">' +
          '<button class="dlc-cpop-no">取消</button>' +
          '<button class="dlc-cpop-ok"><i class="bi bi-trash3"></i>删除</button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(m);
    const msg = m.querySelector("#dlDelMsg");
    const ck = m.querySelector("#dlDelFilesChk");
    const paintMsg = function () {
      const who = single ? '这条记录' : ('选中的 <b>' + n + '</b> 条记录');
      msg.innerHTML = ck.checked
        ? '将删除' + who + '，<b>本地下载的文件会被一并删除</b>（来源源文件不受影响）。'
        : '将只删除' + who + '，本地下载的文件会保留，源文件不受影响。';
      msg.classList.toggle("warn", ck.checked);
    };
    ck.addEventListener("change", paintMsg);
    paintMsg();
    requestAnimationFrame(function () { m.classList.add("show"); });
    const onKey = function (ev) {
      if (ev.key === "Escape") { ev.stopPropagation(); done({ ok: false }); }
    };
    const done = function (val) {
      m.classList.remove("show");
      setTimeout(function () { m.remove(); }, 180);
      document.removeEventListener("keydown", onKey, true);
      resolve(val);
    };
    document.addEventListener("keydown", onKey, true);
    m.addEventListener("click", function (ev) {
      if (ev.target === m) return done({ ok: false });
      if (ev.target.closest(".dlc-cpop-no")) return done({ ok: false });
      if (ev.target.closest(".dlc-cpop-ok")) {
        return done({ ok: true, delFiles: m.querySelector("#dlDelFilesChk").checked });
      }
    });
  });
}
async function dlDeleteSelected() {
  const ids = Object.keys(DL.sel);
  if (!ids.length) { toast("请先勾选要删除的记录", "warn"); return; }
  const res = await dlAskDelSel(ids.length);
  if (!res || !res.ok) return;
  const keepFile = !res.delFiles;               // 勾选 = 连产物一起删；不勾 = 只删记录
  let okN = 0, failN = 0;
  for (let i = 0; i < ids.length; i++) {
    try {
      const d = await dlReq("/api/dl/tasks/" + encodeURIComponent(ids[i]) + "/action",
        { method: "POST", body: JSON.stringify({ action: "delete", keep_file: keepFile }) });
      if (d.ok) { okN++; delete DL.running[ids[i]]; delete DL.handles[ids[i]]; }
      else failN++;
    } catch (_) { failN++; }
  }
  DL.sel = {};
  toast("已删除 " + okN + " 条记录" +
    (keepFile ? "及对应文件" : "（服务器文件已保留）") +
    (failN ? "，失败 " + failN + " 条" : ""), failN ? "warn" : "ok");
  dlReload(true);
}

/* ---------------- 右键菜单：复用 IDE 菜单组件 renderDrop（与编辑器菜单同一套样式与定位） ---------------- */
function dlCtxOpen(e, id) {
  const t = id ? dlFindTask(id) : null;
  const px = e.clientX, py = e.clientY;        // 右键坐标：确认悬浮框的定位锚点
  const items = [];
  if (t) {
    if (t.exists) items.push({ label: "打开 / 播放", icon: "bi-play-circle", act: () => dlOpenArtifact(id) });
    if (t.exists) items.push({ label: "下载到本机", icon: "bi-download",
      act: () => dlConfirmNative({ x: px, y: py }, id) });
    if (!t.exists && dlIsRemote(t))
      items.push({ label: "重新下载到服务器", icon: "bi-arrow-repeat", act: () => dlStartTask(t) });
    items.push({ label: "复制下载链接", icon: "bi-link-45deg", act: () => dlCopyLink(id) });
    items.push({ divider: true });
    items.push({ label: "查看详情", icon: "bi-info-circle", act: () => dlInfoOpen(id) });
    items.push({ label: "删除记录", icon: "bi-trash3", danger: true, act: () => dlDeleteTask(id) });
  } else {
    items.push({ label: "全选 / 全不选", icon: "bi-check2-all", act: () => {
      const all = document.getElementById("dlSelAll");
      if (all) { all.checked = dlSelCount() !== DL.items.length; dlOnChange({ target: all }); }
    } });
  }
  if (dlSelCount() > 0) {
    items.push({ divider: true });
    items.push({ label: "删除所选（" + dlSelCount() + " 条）", icon: "bi-trash3", danger: true,
      act: () => dlDeleteSelected() });
  }
  renderDrop(items, null, "dl-ctx", { x: e.clientX, y: e.clientY });
}
function dlOnCtx(e) {
  if (!e.target.closest(".dlc-tablewrap")) return;   // 只接管记录表格区域
  e.preventDefault();
  e.stopPropagation();   // 下载中心是编辑器里的一个 cm-host 标签：不阻断冒泡的话，
                         // 02_ 的 edGroups contextmenu 会再弹「保存 / 运行当前文件」菜单
  const row = e.target.closest(".dlc-rrow");
  dlCtxOpen(e, row && row.dataset.id ? row.dataset.id : "");
}

async function dlClearRecords() {
  const ok = await uiConfirm("清空下载记录",
    "只清除已结束（已完成 / 失败 / 取消）的记录，进行中的任务会保留。", "清空", true);
  if (!ok) return;
  const d = await dlReq("/api/dl/clean", { method: "POST", body: JSON.stringify({ what: "finished" }) });
  if (!d.ok) { toast(d.error || "清空失败", "err"); return; }
  toast(d.message || "已清空", "ok");
  DL.page = 1;
  dlLoadTasks(true);
  if (DL.view === "records") dlLoadRecords();
}

/* 清理产物确认：可勾选是否连带删除已结束的下载记录，默认只清理文件 */
function dlAskCleanArtifacts() {
  return new Promise(function (resolve) {
    const u = DL.usage || {};
    const m = document.createElement("div");
    m.className = "dlc-mask";
    m.innerHTML =
      '<div class="dlc-delbox">' +
        '<div class="dlc-cpop-tt"><i class="bi bi-eraser"></i>清理产物文件</div>' +
        '<div class="dlc-cpop-msg">将删除已结束任务的产物文件：<b>' + (u.artifacts || 0) +
          '</b> 个 / <b>' + dlSize(u.artifact_bytes) + '</b>。</div>' +
        '<label class="dlc-delck"><input type="checkbox" id="dlCleanRecChk">' +
          '<span>同时删除对应的下载记录（不勾选则只清理文件、保留记录）</span></label>' +
        '<div class="dlc-cpop-btns">' +
          '<button class="dlc-cpop-no">取消</button>' +
          '<button class="dlc-cpop-ok"><i class="bi bi-eraser"></i>清理</button></div>' +
      '</div>';
    document.body.appendChild(m);
    const done = function (val) {
      m.classList.remove("show");
      setTimeout(function () { m.remove(); }, 180);
      document.removeEventListener("keydown", onKey, true);
      resolve(val);
    };
    const onKey = function (ev) { if (ev.key === "Escape") { ev.stopPropagation(); done({ ok: false }); } };
    document.addEventListener("keydown", onKey, true);
    m.addEventListener("click", function (ev) {
      if (ev.target === m) return done({ ok: false });
      if (ev.target.closest(".dlc-cpop-no")) return done({ ok: false });
      if (ev.target.closest(".dlc-cpop-ok")) {
        return done({ ok: true, delRecords: !!m.querySelector("#dlCleanRecChk").checked });
      }
    });
    requestAnimationFrame(function () { m.classList.add("show"); });
  });
}
async function dlCleanArtifacts() {
  const res = await dlAskCleanArtifacts();
  if (!res || !res.ok) return;
  const d = await dlReq("/api/dl/clean", { method: "POST", body: JSON.stringify({ what: "artifacts" }) });
  if (!d.ok) { toast(d.error || "清理失败", "err"); return; }
  let msg = d.message || "已清理";
  if (res.delRecords) {
    const r = await dlReq("/api/dl/clean", { method: "POST", body: JSON.stringify({ what: "finished" }) });
    if (r.ok) msg += "，" + (r.message || "已清除记录");
    else toast(r.error || "清除记录失败", "warn");
  }
  toast(msg, "ok");
  dlLoadUsage();
  dlLoadTasks(true);
  if (DL.view === "records") dlLoadRecords();
}

const DL_CFG_DEFAULT = {
  keep_days: 7, max_rows: 500, resume: true, use_fs: true, auto_start: true,
  notify: true, concurrency: 2, throttle_kbps: 0, zip_level: 6, threads: 2,
  include_hidden: false, keep_structure: true,
  mask_title: false, mask_strict: false, mask_extra: "",
};

async function dlSaveCfg(patch, silent) {
  const d = await dlReq("/api/dl/settings", { method: "POST", body: JSON.stringify(patch) });
  if (!d.ok) { toast(d.error || "保存失败", "err"); return; }
  DL.cfg = d.settings || DL.cfg;
  DL.usage = d.usage || DL.usage;
  dlPaintNav();
  const maskPatch = "mask_title" in patch || "mask_strict" in patch || "mask_extra" in patch;
  if (DL.cfg && DL.cfg.mask_title && maskPatch) {
    await dlEnsureMaskWords();   // 同时处理自定义补充词变化后的前缀树重建
  }
  if (maskPatch) dlMaskRefresh();
  if (!silent) toast("设置已保存", "ok");
}
async function dlResetCfg() {
  const ok = await uiConfirm("恢复默认设置", "所有下载设置（除产物目录外）恢复为默认值。", "恢复", false);
  if (!ok) return;
  const patch = Object.assign({}, DL_CFG_DEFAULT);
  patch.artifact_dir = (DL.cfg || {}).artifact_dir;
  const d = await dlReq("/api/dl/settings", { method: "POST", body: JSON.stringify(patch) });
  if (!d.ok) { toast(d.error || "恢复失败", "err"); return; }
  DL.cfg = d.settings;
  toast("已恢复默认", "ok");
  dlRenderSettings();
  dlMaskRefresh();
}

async function dlAddCurrent() {
  const p = (typeof active !== "undefined" && active && active.path) || "";
  if (!p || p.charAt(0) === "\u0000") { toast("请先在编辑器里打开一个文件", "warn"); return; }
  const d = await dlReq("/api/dl/tasks", {
    method: "POST", body: JSON.stringify({ paths: [p], kind: "file" }),
  });
  if (!d.ok) { toast(d.error || "创建失败", "err"); return; }
  toast("已加入下载：" + d.task.name, "ok");
  if (DL.view !== "tasks") dlView("tasks");
  await dlLoadTasks(true);
  if ((DL.cfg || {}).auto_start) DL.pendingAuto.push(d.task.id);
  dlKickAuto();
}

/* ---------------- 下载按钮二次确认悬浮框 ---------------- */
function dlConfirmClose() {
  const p = document.getElementById("dlcCpop");
  if (p) p.remove();
  document.removeEventListener("mousedown", dlConfirmOut, true);
  document.removeEventListener("keydown", dlConfirmKey, true);
  window.removeEventListener("resize", dlConfirmClose);
  window.removeEventListener("scroll", dlConfirmClose, true);
}
function dlConfirmOut(e) {
  const p = document.getElementById("dlcCpop");
  if (p && !p.contains(e.target)) dlConfirmClose();
}
function dlConfirmKey(e) {
  if (e.key === "Escape") { e.stopPropagation(); dlConfirmClose(); }
}
function dlConfirmNative(btn, id) {
  const t = dlFindTask(id) || {};
  const old = document.getElementById("dlcCpop");
  if (old && old._btn === btn) return dlConfirmClose();      // 再点同一按钮 → 关闭
  dlConfirmClose();
  const p = document.createElement("div");
  p.id = "dlcCpop";
  p._btn = btn;
  p.innerHTML =
    '<div class="dlc-cpop-tt"><i class="bi bi-download"></i>下载到本机</div>' +
    '<div class="dlc-cpop-nm" title="' + dlMaskA(t.name || id) + '">' + esc(dlMaskTitle(t.name || id)) + '</div>' +
    '<div class="dlc-cpop-msg">将交给浏览器 / 下载工具直链下载' +
      (t.size ? "（" + dlSize(t.size) + "）" : "") + '，确定继续？</div>' +
    '<div class="dlc-cpop-btns">' +
      '<button class="dlc-cpop-ok"><i class="bi bi-check-lg"></i>确认下载</button>' +
      '<button class="dlc-cpop-no">取消</button>' +
    '</div>';
  document.body.appendChild(p);
  const pr = p.getBoundingClientRect();
  let top, left;
  if (btn && typeof btn.getBoundingClientRect === "function") {
    const r = btn.getBoundingClientRect();       // 按钮触发：浮框贴按钮上方
    top = r.top - pr.height - 8;
    if (top < 8) top = Math.min(r.bottom + 8, window.innerHeight - pr.height - 8);
    left = Math.min(Math.max(8, r.left + r.width / 2 - pr.width / 2),
                    window.innerWidth - pr.width - 8);
  } else {
    // 右键菜单触发：菜单项点击后即被移除，改用右键坐标定位
    const pt = (btn && typeof btn.x === "number") ? btn
      : { x: window.innerWidth / 2, y: window.innerHeight / 2 };
    top = pt.y - pr.height - 10;
    if (top < 8) top = Math.min(pt.y + 10, window.innerHeight - pr.height - 8);
    left = Math.min(Math.max(8, pt.x - pr.width / 2), window.innerWidth - pr.width - 8);
  }
  p.style.top = Math.max(8, top) + "px";
  p.style.left = left + "px";
  p.querySelector(".dlc-cpop-ok").addEventListener("click", function () {
    dlConfirmClose();
    dlNative(id);
  });
  p.querySelector(".dlc-cpop-no").addEventListener("click", dlConfirmClose);
  document.addEventListener("mousedown", dlConfirmOut, true);
  document.addEventListener("keydown", dlConfirmKey, true);
  window.addEventListener("resize", dlConfirmClose);
  window.addEventListener("scroll", dlConfirmClose, true);
}
function dlNative(id) {
  const url = "/api/dl/stream/" + encodeURIComponent(id);
  const w = window.open(url, "_blank");
  if (!w) { window.location.href = url; }
  toast("已交给浏览器下载（可断点续传）", "ok");
}
function dlCopyLink(id) {
  const url = location.origin + "/api/dl/stream/" + encodeURIComponent(id);
  const done = function () { toast("下载链接已复制（需登录态，也可给 aria2 / IDM 用）", "ok"); };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url).then(done).catch(function () { window.prompt("复制下载链接", url); });
  } else if (typeof copyText === "function") {
    try { copyText(url); done(); } catch (_) { window.prompt("复制下载链接", url); }
  } else {
    window.prompt("复制下载链接", url);
  }
}

/* ---------------- 传输引擎（断点续传） ---------------- */
async function dlTransfer(t) {
  if (!t || DL.running[t.id]) return;
  const cfg = DL.cfg || {};
  const size = t.size || 0;
  let start = 0;
  if (cfg.resume !== false && t.done > 0 && t.done < size) start = t.done;

  let writable = null, useFs = false, chunks = null;
  // 1) 优先 File System Access API：真正写盘 + 可跨刷新续写
  if (window.showSaveFilePicker && cfg.use_fs !== false) {
    try {
      let h = DL.handles[t.id] || null;
      if (!h) {
        h = await window.showSaveFilePicker({ suggestedName: t.name });
        DL.handles[t.id] = h;
      }
      writable = await h.createWritable({ keepExistingData: start > 0 });
      if (start > 0 && writable.seek) await writable.seek(start);
      useFs = true;
    } catch (e) {
      if (e && e.name === "AbortError") { toast("已取消选择保存位置", "warn"); return; }
      writable = null;
      useFs = false;
    }
  }
  if (!useFs) {
    if (start > 0 && !DL.handles[t.id]) start = 0;      // 内存方式无法跨会话续写
    if (size > 1.5 * 1024 * 1024 * 1024 && !DL.handles[t.id]) {
      toast("文件超过 1.5GB，已改用浏览器原生下载（同样支持续传）", "warn");
      dlNative(t.id);
      return;
    }
    chunks = [];
  }

  const ctrl = new AbortController();
  const state = {
    ctrl: ctrl, bytes: start, total: size, speed: 0,
    lastT: performance.now(), lastB: start, writable: writable, useFs: useFs, chunks: chunks,
  };
  DL.running[t.id] = state;
  DL.tasks.forEach(function (x) { if (x.id === t.id) x.status = "downloading"; });
  if (DL.view === "tasks") dlRenderTasks();
  dlProgress(t.id, start, "downloading");

  let lastPost = 0, lastPaint = 0, got = start, completed = false;
  try {
    const res = await fetch("/api/dl/stream/" + encodeURIComponent(t.id), {
      method: "GET",
      headers: start > 0 ? { Range: "bytes=" + start + "-" } : {},
      signal: ctrl.signal, credentials: "same-origin", cache: "no-store",
    });
    if (res.status === 409) throw new Error("还在打包，请稍候再试");
    if (res.status === 410) throw new Error("产物已被清理，请重新创建任务");
    if (!res.ok && res.status !== 206) throw new Error("下载失败（HTTP " + res.status + "）");
    const cl = parseInt(res.headers.get("Content-Length") || "0", 10) || 0;
    if (!state.total) state.total = start + cl;

    const reader = res.body.getReader();
    const limit = Math.max(0, Number(cfg.throttle_kbps) || 0) * 1024;   // 字节/秒
    const tStart = performance.now();
    for (;;) {
      const r = await reader.read();
      if (r.done) break;
      const chunk = r.value;
      if (!chunk || !chunk.length) continue;
      if (useFs) await writable.write(chunk);
      else chunks.push(chunk);
      got += chunk.length;
      state.bytes = got;
      const now = performance.now();
      if (now - state.lastT >= 400) {
        state.speed = (got - state.lastB) / ((now - state.lastT) / 1000);
        state.lastT = now;
        state.lastB = got;
      }
      if (limit > 0) {
        const expect = (got - start) / limit * 1000;
        const spent = now - tStart;
        if (expect > spent) {
          await new Promise(function (r2) { setTimeout(r2, Math.min(600, expect - spent)); });
        }
      }
      if (now - lastPaint > 220) { lastPaint = now; dlPaintLive(t.id); }
      if (Date.now() - lastPost > 2000) { lastPost = Date.now(); dlProgress(t.id, got, ""); }
    }

    if (useFs && writable) {
      await writable.close();
    } else {
      const blob = new Blob(chunks, { type: "application/octet-stream" });
      chunks = null;
      dlSaveBlob(blob, t.name);
    }
    await dlProgress(t.id, state.total || got, "done");
    completed = true;
    delete DL.running[t.id];
    DL.handles[t.id] = null;
    if (cfg.notify !== false) toast("下载完成：" + t.name + "（" + dlSize(state.total || got) + "）", "ok");
  } catch (e) {
    const msg = (e && e.message) || "下载中断";
    if (useFs && writable) { try { await writable.close(); } catch (_) { } }
    delete DL.running[t.id];
    if (e && e.name === "AbortError") {
      await dlProgress(t.id, got, "paused");
      toast("已暂停（已保存 " + dlSize(got) + "，可继续续传）", "warn");
    } else {
      await dlProgress(t.id, got, "paused");
      toast(msg, "err");
    }
  } finally {
    if (DL.running[t.id]) delete DL.running[t.id];
    DL.tasks.forEach(function (x) {
      if (x.id === t.id) { x.status = completed ? "done" : "paused"; x.done = got; }
    });
    dlLoadTasks(true);
  }
}

function dlSaveBlob(blob, name) {
  try {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = name || "download";
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    setTimeout(function () {
      try { URL.revokeObjectURL(url); a.remove(); } catch (_) { }
    }, 4000);
  } catch (e) {
    toast("保存文件失败：" + (e.message || e), "err");
  }
}
/* ---------------- 可视化目录选择器 ---------------- */
function dlPickOpen(opts) {
  opts = opts || {};
  const P = DL.pick = {
    mode: opts.mode || "files", tab: (opts.mode === "dir" ? "files" : (opts.tab || "files")),
    cb: opts.cb || null, dirFor: "",
    path: opts.path || (typeof ROOT !== "undefined" ? ROOT : ""),
    sep: "/", parent: null, items: [], roots: [], recent: [], sel: [],
    q: "", hidden: false, adv: false,
    url: "", urlName: "", autoTitle: "", threads: (DL.cfg || {}).threads || 2,
    saveDir: opts.saveDir || (DL.cfg || {}).save_dir || (DL.cfg || {}).artifact_dir || "",
    referer: "", cookie: "", proxy: "", urlAdv: false,
    probe: null, probeInfo: "", footHtml: "", footVal: null,
  };
  let mask = document.getElementById("dlcPickMask");
  if (!mask) {
    mask = document.createElement("div");
    mask.id = "dlcPickMask";
    mask.className = "dlc-mask";
    document.body.appendChild(mask);
  }
  const isDir = P.mode === "dir";
  mask.innerHTML =
    '<div class="dlc-pick">' +
      '<div class="dlc-pick-head">' +
        '<i class="bi ' + (isDir ? "bi-folder2-open" : "bi-cloud-arrow-down") + '"></i>' +
        '<b>' + (isDir ? "选择下载产物目录" : "选择要下载的内容") + '</b>' +
        '<small>' + (isDir ? "打包生成的 zip 会落在这个目录下"
          : "可勾选多个文件与文件夹，文件夹会连同子目录一起打包") + '</small>' +
        '<span style="flex:1"></span>' +
        '<button class="dlc-iconbtn" data-pk="close" title="关闭"><i class="bi bi-x-lg"></i></button>' +
      '</div>' +
      '<div class="dlc-pick-body">' +
        '<div class="dlc-pick-side" id="dlPkSide"></div>' +
        '<div class="dlc-pick-main">' +
          '<div class="dlc-pick-tools">' +
            '<button class="dlc-iconbtn" data-pk="up" title="上一级"><i class="bi bi-arrow-up"></i></button>' +
            '<div class="dlc-crumb" id="dlPkCrumb"></div>' +
            '<button class="dlc-iconbtn" data-pk="new" title="新建文件夹"><i class="bi bi-folder-plus"></i></button>' +
            '<button class="dlc-iconbtn" data-pk="refresh" title="刷新"><i class="bi bi-arrow-clockwise"></i></button>' +
          '</div>' +
          '<div class="dlc-pick-tools" style="padding-top:0;border-bottom:0">' +
            '<div class="dlc-search" style="max-width:none"><i class="bi bi-search"></i>' +
              '<input id="dlPkQ" type="text" placeholder="在当前目录中筛选" spellcheck="false" autocomplete="off"></div>' +
            '<label class="dlc-btn sm" style="cursor:pointer"><input type="checkbox" id="dlPkHidden"> 显示隐藏</label>' +
            (isDir ? "" : '<button class="dlc-btn sm" data-pk="all"><i class="bi bi-check2-square"></i>全选</button>') +
          '</div>' +
          '<div class="dlc-plist" id="dlPkList"></div>' +
        '</div>' +
      '</div>' +
      '<div class="dlc-pick-foot">' +
        (isDir
          ? '<div class="dlc-pick-acts"><span class="dlc-pick-sum" id="dlPkSum"></span>' +
            '<button class="dlc-btn" data-pk="close">取消</button>' +
            '<button class="dlc-btn primary" data-pk="ok"><i class="bi bi-check2"></i>使用此目录</button></div>'
          : '<div class="dlc-pick-opts">' +
              '<label>打包方式 <select class="dlc-select" id="dlPkKind">' +
                '<option value="auto">自动（单个文件直传，其余打包）</option>' +
                '<option value="zip">全部打包成 zip</option>' +
                '<option value="file">不打包（只支持单个文件）</option>' +
              '</select></label>' +
              '<label>压缩包名 <input class="dlc-input" id="dlPkName" type="text" ' +
                'placeholder="留空自动命名" style="width:200px"></label>' +
              '<button class="dlc-btn sm" data-pk="adv"><i class="bi bi-sliders2"></i>高级选项</button>' +
            '</div>' +
            '<div class="dlc-pick-adv" id="dlPkAdv">' +
              '<label>压缩级别 <select class="dlc-select" id="dlPkLevel">' +
                '<option value="0">0 · 仅存储</option><option value="1">1 · 最快</option>' +
                '<option value="3">3</option><option value="6" selected>6 · 默认</option>' +
                '<option value="9">9 · 最高</option></select></label>' +
              '<label><input type="checkbox" id="dlPkStruct" checked> 保留目录结构</label>' +
              '<label><input type="checkbox" id="dlPkIncHidden"> 包含隐藏文件</label>' +
            '</div>' +
            '<div class="dlc-pick-acts">' +
              '<span class="dlc-pick-sum" id="dlPkSum"></span>' +
              '<button class="dlc-btn" data-pk="close">取消</button>' +
              '<button class="dlc-btn primary" data-pk="ok"><i class="bi bi-download"></i>开始下载</button>' +
            '</div>') +
      '</div>' +
    '</div>';

  // 顶部标签：本机文件 / 链接·磁力（目录选择模式下不显示）
  if (!isDir) {
    const headEl = mask.querySelector(".dlc-pick-head");
    if (headEl) {
      headEl.insertAdjacentHTML("afterend",
        '<div class="dlc-pick-tabs">' +
          '<div class="dlc-tab on" data-pk="tab" data-tab="url"><i class="bi bi-globe2"></i>链接 / 磁力</div>' +
          '<div class="dlc-tab" data-pk="tab" data-tab="files"><i class="bi bi-hdd"></i>本机文件</div>' +
          '<span style="flex:1"></span>' +
          '<span class="dlc-tab-hint">本机文件 = 打包下载；链接 = 服务器多线程抓取</span>' +
        '</div>');
    }
    const footEl = mask.querySelector(".dlc-pick-foot");
    if (footEl) footEl.insertAdjacentHTML("beforebegin", '<div class="dlc-pick-urlpage" id="dlPkUrlPage" hidden></div>');
  }

  dlcSelUpgrade(mask);     // 新建下载弹框：打包方式 / 压缩级别
  mask.classList.add("show");
  const cfg = DL.cfg || {};
  const lv = document.getElementById("dlPkLevel");
  if (lv) {
    lv.value = String(cfg.zip_level === undefined ? 6 : cfg.zip_level);
    if (lv._dlcSync) lv._dlcSync();
  }
  const st = document.getElementById("dlPkStruct");
  if (st) st.checked = cfg.keep_structure !== false;
  const hd = document.getElementById("dlPkIncHidden");
  if (hd) hd.checked = !!cfg.include_hidden;

  mask.onclick = function (e) {
    const tabEl = e.target.closest(".dlc-tab");
    if (tabEl) { dlPickTabSet(tabEl.dataset.tab); return; }
    const b = e.target.closest("[data-pk]");
    if (b) { dlPickAction(b.dataset.pk, b.dataset.path || ""); return; }
    const item = e.target.closest(".dlc-pitem");
    if (item) { dlPickItem(item); return; }
    if (e.target === mask) dlPickClose();
  };
  mask.ondblclick = function (e) {
    const item = e.target.closest(".dlc-pitem");
    if (item && item.dataset.dir === "1") dlPickLoad(item.dataset.path);
  };
  mask.onchange = function (e) {
    const P = DL.pick;
    if (!P) return;
    if (e.target.id === "dlPkHidden") {
      P.hidden = !!e.target.checked;
      dlPickLoad(P.path);
    }
    if (e.target.id === "dlPkKind") dlPickSum();
    if (e.target.id === "dlPkThreads") {
      P.threads = Number(e.target.value) || 2;
      dlSaveCfg({ threads: P.threads }, true).catch(() => {});   // 记住为下次新建任务的默认线程数
    }
    if (e.target.id === "dlPkUrlName") P.urlName = e.target.value;
    if (e.target.id === "dlPkReferer") P.referer = e.target.value;
    if (e.target.id === "dlPkCookie") P.cookie = e.target.value;
    if (e.target.id === "dlPkProxy") P.proxy = e.target.value;
  };
  mask.oninput = function (e) {
    const P = DL.pick;
    if (!P) return;
    const id = e.target.id;
    if (id === "dlPkQ") { P.q = e.target.value.trim().toLowerCase(); dlPickRenderList(); return; }
    if (id === "dlPkUrl") {
      P.url = e.target.value;
      dlUrlParseApply(dlParseLinkMeta(e.target.value));   // 实时解析 JSON 字符串
      dlUrlNameCheck();
      return;
    }
    if (id === "dlPkUrlName") { P.urlName = e.target.value; dlUrlNameCheck(); return; }
    if (id === "dlPkReferer") { P.referer = e.target.value; return; }
    if (id === "dlPkCookie") { P.cookie = e.target.value; return; }
    if (id === "dlPkProxy") { P.proxy = e.target.value; return; }
  };
  // 粘贴事件也接管一次：有些输入法 / 自动化只触发 paste 不触发 input
  mask.onpaste = function (e) {
    const t = e.target;
    if (!t || t.id !== "dlPkUrl") return;
    const txt = (e.clipboardData && e.clipboardData.getData("text")) || "";
    const meta = dlParseLinkMeta(txt);
    if (!meta.matched || !meta.urls.length) return;
    e.preventDefault();
    dlUrlParseApply(meta);
  };
  if (!DL.pickEsc) {
    DL.pickEsc = true;
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape" || !DL.pick) return;
      const m = document.getElementById("dlcPickMask");
      if (m && m.classList.contains("show")) dlPickClose();
    }, true);
  }
  dlLoadEnv();                       // 刷新 aria2 检测状态（磁力 / BT 用）
  if (!isDir) dlPickTabSet("url");   // 打开默认停在「链接 / 磁力」
  else if (P.tab === "url") dlPickTabSet("url");
  dlPickLoad(P.path || (typeof ROOT !== "undefined" ? ROOT : ""));
}

function dlPickClose() {
  const m = document.getElementById("dlcPickMask");
  if (m) { m.classList.remove("show"); m.innerHTML = ""; }
  DL.pick = null;
}

/* ---------------- 标签切换：本机文件 ↔ 链接 / 磁力 ---------------- */
function dlPickFooter() {
  const m = document.getElementById("dlcPickMask");
  return m ? m.querySelector(".dlc-pick-foot") : null;
}
function dlPickFootSave() {
  const P = DL.pick, foot = dlPickFooter();
  if (!P || !foot) return;
  P.footHtml = foot.innerHTML;
  const g = function (id) { const el = document.getElementById(id); return el ? el.value : ""; };
  const c = function (id) { const el = document.getElementById(id); return el ? el.checked : false; };
  P.footVal = { kind: g("dlPkKind"), name: g("dlPkName"), level: g("dlPkLevel"),
                struct: c("dlPkStruct"), inc: c("dlPkIncHidden") };
}
function dlPickFootRestore() {
  const P = DL.pick, foot = dlPickFooter();
  if (!P || !foot || !P.footHtml) return;
  foot.innerHTML = P.footHtml;
  dlcSelUpgrade(foot);
  const v = P.footVal || {};
  const s = function (id, val) {
    const el = document.getElementById(id);
    if (el && val) {
      el.value = val;
      if (el._dlcSync) el._dlcSync();
    }
  };
  const k = function (id, on) { const el = document.getElementById(id); if (el) el.checked = !!on; };
  s("dlPkKind", v.kind); s("dlPkName", v.name); s("dlPkLevel", v.level);
  k("dlPkStruct", v.struct); k("dlPkIncHidden", v.inc);
}
function dlPickTabsShow(on) {
  document.querySelectorAll("#dlcPickMask .dlc-pick-tabs").forEach(function (t) {
    t.style.display = on ? "" : "none";
  });
}
function dlPickTabSet(tab) {
  const P = DL.pick;
  if (!P) return;
  const next = tab === "url" ? "url" : "files";
  const m = document.getElementById("dlcPickMask");
  const body = m ? m.querySelector(".dlc-pick-body") : null;
  const page = document.getElementById("dlPkUrlPage");
  const foot = dlPickFooter();
  document.querySelectorAll("#dlcPickMask .dlc-tab").forEach(function (t) {
    t.classList.toggle("on", t.dataset.tab === next);
  });
  if (next === "url") {
    dlPickFootSave();
    if (body) body.style.display = "none";
    if (page) { page.hidden = false; page.innerHTML = dlUrlPageHtml(); dlcSelUpgrade(page); }
    if (foot) foot.innerHTML = dlUrlFootHtml();
    dlUrlNameCheck();              // 回填已有文件名时同步校验状态
  } else {
    if (body) body.style.display = "";
    if (page) page.hidden = true;
    if (foot) {
      if (P.mode === "dir") foot.innerHTML = dlDirFootHtml();
      else { foot.innerHTML = P.footHtml || ""; dlPickFootRestore(); }
    }
    dlPickRenderSide();
    dlPickRenderList();
    dlPickSum();
  }
  P.tab = next;
}
function dlUrlFootHtml() {
  return '<div class="dlc-pick-acts">' +
    '<span class="dlc-pick-sum">服务器端多线程抓取，支持断点续传</span>' +
    '<button class="dlc-btn" data-pk="close">取消</button>' +
    '<button class="dlc-btn primary" data-pk="url-ok"><i class="bi bi-cloud-arrow-down"></i>开始下载</button>' +
  '</div>';
}
function dlDirFootHtml() {
  return '<div class="dlc-pick-acts">' +
    '<span class="dlc-pick-sum">选中的目录将作为保存位置</span>' +
    '<button class="dlc-btn" data-pk="close">取消</button>' +
    '<button class="dlc-btn primary" data-pk="ok"><i class="bi bi-check2"></i>使用此目录</button>' +
  '</div>';
}
/* 实时校验文件名：提示规则 / 标红输入框 / 不合法时禁用「开始下载」。返回错误文案。 */
function dlUrlNameCheck() {
  const P = DL.pick;
  const inp = document.getElementById("dlPkUrlName");
  const hint = document.getElementById("dlPkUrlNameHint");
  if (!inp || !hint) return "";
  // 批量（多个链接）时文件名不生效，按链接自动命名，不做拦截
  const many = dlUrlLines(P ? P.url : "").length > 1;
  const err = many ? "" : dlNameErr(inp.value);
  inp.classList.toggle("bad", !!err);
  hint.className = "dlc-namehint" + (err ? " bad" : "");
  if (err) {
    hint.innerHTML = '<i class="bi bi-exclamation-circle"></i> ' + esc(err) + "，改好才能开始下载";
  } else if (many) {
    hint.innerHTML = '<i class="bi bi-info-circle"></i> 批量下载按链接自动命名，这个文件名不生效';
  } else {
    hint.innerHTML = '<i class="bi bi-info-circle"></i> 可用中文 / 英文 / 数字 / 空格 / 点号等；' +
      "不能含 \\ / : * ? \" &lt; &gt; | ，首尾不能是空格或点号，最长 180 字；留空则由服务器自动识别";
  }
  const btn = document.querySelector('#dlcPickMask [data-pk="url-ok"]');
  if (btn) {
    btn.disabled = !!err;
    btn.title = err || "";
  }
  return err;
}
function dlUrlPageHtml() {
  const P = DL.pick || {};
  const c = DL.cfg || {};
  const th = [1, 2, 4, 8, 12, 16, 24, 32];
  const cur = Number(P.threads || c.threads || 2);
  const opts = th.map(function (n) {
    return '<option value="' + n + '"' + (n === cur ? " selected" : "") + '>' + n + ' 线程</option>';
  }).join("");
  const env = DL.env || {};
  const demo =
    "示例（粘贴后自动解析）：\n" +
    '{"title":"标题","url":"https://site/a.mp4"} → 标题 + 链接\n' +
    '{"title":"剧集","uri":"https://site/index.m3u8"} → m3u8 自动转 MP4\n' +
    "https://site/a.mp4 → 直链（一行一个可批量）\n" +
    "magnet:?xt=urn:btih:… → 磁力（需 aria2）\n" +
    '[{"title":"A","url":"https://a/1.mp4"}] → 批量 JSON';
  return '<div class="dlc-url">' +
    '<div class="dlc-url-t">下载链接</div>' +
    '<textarea id="dlPkUrl" spellcheck="false" placeholder="' + dlA(demo) + '">' + esc(P.url || "") + '</textarea>' +
    '<div class="dlc-urlrow">' +
      '<span class="dlc-urllab">保存到</span>' +
      '<div class="dlc-pathbox"><span><bdi>' + esc(P.saveDir || c.save_dir || c.artifact_dir || "-") + '</bdi></span></div>' +
      '<button class="dlc-btn sm" data-pk="url-dir"><i class="bi bi-folder2-open"></i>选择</button>' +
      '<button class="dlc-btn sm" data-pk="probe"><i class="bi bi-search"></i>探测</button>' +
      '<button class="dlc-btn sm" data-pk="url-parse" title="解析粘贴的 JSON 字符串"><i class="bi bi-magic"></i>解析</button>' +
    '</div>' +
    '<div class="dlc-urlinfo" id="dlPkUrlInfo">' + (P.probeInfo ||
      '<span style="color:var(--dlc-dim)">点「探测」可先看文件大小、是否支持多线程</span>') + '</div>' +
    '<div class="dlc-urlrow">' +
      '<label class="dlc-namefield"><span class="dlc-namelab">文件名</span>' +
        '<input class="dlc-input" id="dlPkUrlName" type="text" maxlength="180" spellcheck="false"' +
        ' placeholder="留空自动识别（可含空格、点号）" value="' + dlA(P.urlName || "") + '"></label>' +
      '<label>线程数 <select class="dlc-select" id="dlPkThreads">' + opts + '</select></label>' +
      '<button class="dlc-btn sm" data-pk="url-adv"><i class="bi bi-sliders2"></i>高级</button>' +
    '</div>' +
    '<div class="dlc-namehint" id="dlPkUrlNameHint"></div>' +
    '<div class="dlc-urladv' + (P.urlAdv ? " show" : "") + '" id="dlPkUrlAdv">' +
      '<label>Referer <input class="dlc-input" id="dlPkReferer" type="text" style="width:200px" value="' + dlA(P.referer || "") + '"></label>' +
      '<label>Cookie <input class="dlc-input" id="dlPkCookie" type="text" style="width:200px" value="' + dlA(P.cookie || "") + '"></label>' +
      '<label>代理 <input class="dlc-input" id="dlPkProxy" type="text" placeholder="http://127.0.0.1:7890" style="width:200px" value="' + dlA(P.proxy || "") + '"></label>' +
    '</div>' +
    '<div class="dlc-urlhint"><i class="bi bi-info-circle"></i> 下载由服务器端完成（多线程分段 + 断点续传），' +
      '完成后可直接在本机任务里「下载到本机」，也可以去文件管理器里直接使用；磁力 / BT 需要服务器已安装 aria2' +
      (env.aria2 ? '（已检测到 aria2c）' : '（<b style="color:var(--dlc-warn)">未检测到 aria2c</b>）') +
      '；m3u8 视频会自动下载全部分片并无损拼接封装为 MP4（加密流需 ffmpeg' +
      (env.ffmpeg ? '，已检测到 ffmpeg）' : '，<b style="color:var(--dlc-warn)">未检测到 ffmpeg，将拼接为 TS</b>）') + '。</div>' +
  '</div>';
}
async function dlPickProbe() {
  const P = DL.pick;
  if (!P) return;
  const box = document.getElementById("dlPkUrlInfo");
  const r = dlUrlResolve();                     // 探测前先归一化 JSON 字符串，避免把整段发给后端
  const url = r.urls[0] || "";
  if (!url) { if (box) box.innerHTML = '<span style="color:var(--dlc-warn)">先填链接再探测</span>'; return; }
  if (box) box.innerHTML = '<span>正在解析…</span>';
  const d = await dlReq("/api/dl/probe", { method: "POST", body: JSON.stringify({
    url: url, opts: { referer: P.referer, cookie: P.cookie, proxy: P.proxy } }) });
  if (!box) return;
  if (!d.ok) { box.innerHTML = '<span style="color:var(--dlc-bad)">' + esc((d.error) || "探测失败") + '</span>'; return; }
  const i = d.info || {};
  P.probe = i;
  if (i.hls) {
    P.probeInfo =
      'HLS 视频流（m3u8）· <b>' + (i.segs || 0) + '</b> 个分片 · 时长 <b>' + dlDur(i.duration) + '</b> · ' +
      (i.enc ? '加密流（AES-128）· ' : '') +
      (i.ffmpeg
        ? '<b style="color:var(--dlc-ok)">将自动拼接封装为 MP4</b>'
        : '<b style="color:var(--dlc-warn)">服务器未装 ffmpeg，将拼接为 TS</b>');
  } else {
    P.probeInfo =
      '文件名 <b>' + esc(i.name || "-") + '</b> · 大小 <b>' + dlSize(i.size || 0) + '</b> · ' +
      (i.range ? '<b style="color:var(--dlc-ok)">支持多线程分段</b>' : '<b style="color:var(--dlc-warn)">不支持分段（单线程）</b>') +
      (i.type ? ' · ' + esc(i.type) : "");
  }
  const probed = dlNameClean(i.name);            // 探测名可能带非法字符，先净化再回填
  if (!P.urlName && probed) P.urlName = probed;
  if (probed && P.urlName === probed) P.autoTitle = probed;
  box.innerHTML = P.probeInfo;
  const nm = document.getElementById("dlPkUrlName");
  if (nm && !nm.value && probed) nm.value = probed;
  dlUrlNameCheck();
}
async function dlUrlConfirm() {
  const P = DL.pick;
  if (!P) return;
  const raw = (P.url || "").trim();
  if (!raw) { toast("请先粘贴下载链接", "warn"); return; }
  // 先识别 {"title":...,"uri":...} 这类字符串；其余按行拆分批量。
  // 逗号只在后面紧跟新链接协议头时才算分隔符——很多直链签名里带逗号
  // （如 cdn77 的 secure=哈希,过期时间），不能见逗号就拆。
  const urls = dlUrlResolve().urls;
  if (urls.length > 20) { toast("一次最多 20 个链接", "warn"); return; }
  // 文件名不符合规则时不允许提交（按钮此时也是禁用态，这里再兜一层）
  const nameErr = dlUrlNameCheck();
  if (nameErr) {
    toast("文件名不合规：" + nameErr, "warn");
    const nmEl = document.getElementById("dlPkUrlName");
    if (nmEl) nmEl.focus();
    return;
  }
  const btn = document.querySelector('#dlcPickMask [data-pk="url-ok"]');
  if (btn) btn.disabled = true;
  let ok = 0, errMsg = "";
  for (let k = 0; k < urls.length; k++) {
    const u = urls[k];
    const body = function (force) {
      return JSON.stringify({
        url: u, save_dir: P.saveDir, filename: urls.length === 1 ? P.urlName : "",
        threads: P.threads, force: !!force,
        opts: { referer: P.referer, cookie: P.cookie, proxy: P.proxy } });
    };
    let d = await dlReq("/api/dl/url", { method: "POST", body: body(false) });
    // 同一链接只允许一个任务：已存在时弹框确认是否删掉旧任务重新下载
    if (d && d.need_confirm) {
      const old = (d.items && d.items[0]) || {};
      const stTxt = old.status ? ("（" + dlStatusText(old.status, old) + "）") : "";
      const ask = "该链接已存在下载任务" + (d.count > 1 ? "（共 " + d.count + " 个）" : "") + "：\n\n" +
        (old.name || u) + stTxt + "\n\n是否删除旧任务，并开始一个新的下载任务？";
      // 自定义弹窗（不用 uiConfirm：它会把 msg 整体 esc，\n 无法换行 → 用 uiModal 的 html + pre-wrap）
      const ok = await uiModal({
        title: "已存在下载任务",
        icon: "bi-exclamation-triangle",
        html: '<div class="m-msg" style="white-space:pre-wrap">' + esc(ask) + "</div>",
        okText: "删除并重新下载",
        danger: true });
      if (!ok) { errMsg = "已跳过重复链接"; continue; }
      d = await dlReq("/api/dl/url", { method: "POST", body: body(true) });
    }
    if (d && d.ok) ok++; else errMsg = (d && d.error) || "创建失败";
  }
  if (btn) btn.disabled = false;
  if (!ok) { toast(errMsg || "创建失败", "err"); return; }
  dlPickClose();
  toast("已开始下载：" + ok + " 个链接（服务器端多线程）", "ok");
  if (DL.view !== "tasks") dlView("tasks");
  dlLoadTasks(true);
}

async function dlPickLoad(path) {
  const P = DL.pick;
  if (!P) return;
  const list = document.getElementById("dlPkList");
  if (list) list.innerHTML = '<div class="dlc-loading">读取目录…</div>';
  const d = await dlReq("/api/dl/browse?path=" + encodeURIComponent(path || "") +
    "&hidden=" + (P.hidden ? 1 : 0));
  if (!DL.pick) return;
  if (!d.ok) {
    if (list) list.innerHTML = '<div class="dlc-loading" style="color:var(--dlc-bad)">' +
      esc(d.error || "读取目录失败") + "</div>";
    return;
  }
  P.path = d.path;
  P.parent = d.parent;
  P.sep = d.sep || "/";
  P.items = d.items || [];
  P.roots = d.roots || [];
  P.recent = d.recent || [];
  dlPickRenderSide();
  dlPickRenderList();
  dlPickSum();
}

function dlPickRenderSide() {
  const P = DL.pick;
  const side = document.getElementById("dlPkSide");
  if (!P || !side) return;
  let h = '<h4>快捷位置</h4>';
  (P.roots || []).forEach(function (r) {
    h += '<div class="dlc-root' + (r.path === P.path ? " on" : "") + '" data-pk="goto" data-path="' +
      dlA(r.path) + '"><i class="bi ' + (r.icon || "bi-folder2") + '"></i>' +
      '<span><bdi>' + esc(r.name) + '</bdi></span></div>';
  });
  if ((P.recent || []).length) {
    h += '<h4>最近使用</h4>';
    P.recent.forEach(function (r) {
      h += '<div class="dlc-root" data-pk="goto" data-path="' + dlA(r.path) + '">' +
        '<i class="bi bi-clock-history"></i><span><bdi>' + esc(r.path) + '</bdi></span></div>';
    });
  }
  if (P.mode !== "dir") {
    h += '<h4>已选 <span style="color:var(--dlc-acc)">' + P.sel.length + '</span></h4>' +
      '<div class="dlc-selbox">';
    if (!P.sel.length) h += '<div class="dlc-selnone">还没有选择内容</div>';
    P.sel.forEach(function (s) {
      h += '<div class="dlc-selitem"><i class="bi ' + (s.is_dir ? "bi-folder-fill" : "bi-file-earmark") + '"></i>' +
        '<span title="' + dlA(s.path) + '">' + esc(s.name) + '</span>' +
        '<button class="dlc-x2" data-pk="unsel" data-path="' + dlA(s.path) + '" title="移除">' +
        '<i class="bi bi-x"></i></button></div>';
    });
    h += "</div>";
  }
  side.innerHTML = h;
}

/* 当前列表里真正可见的条目（跟随搜索框 / 目录模式）；全选、取消全选只作用于它们 */
function dlPickVisibleItems() {
  const P = DL.pick;
  if (!P) return [];
  const kw = P.q || "";
  return (P.items || []).filter(function (it) {
    if (P.mode === "dir" && !it.is_dir) return false;
    return !kw || String(it.name || "").toLowerCase().indexOf(kw) >= 0;
  });
}
function dlPickAllBtnSync() {
  const P = DL.pick;
  const b = document.querySelector('#dlcPickMask [data-pk="all"]');
  if (!P || !b) return;
  const vis = dlPickVisibleItems();
  const selMap = {};
  P.sel.forEach(function (s) { selMap[s.path] = 1; });
  const all = vis.length > 0 && vis.every(function (it) { return !!selMap[it.path]; });
  b.innerHTML = '<i class="bi ' + (all ? "bi-x-square" : "bi-check2-square") + '"></i>' +
    (all ? "取消全选" : "全选");
  b.title = all ? "取消勾选当前列表中的全部条目" : "勾选当前列表中的全部条目";
}
function dlPickRenderList() {
  const P = DL.pick;
  const list = document.getElementById("dlPkList");
  const crumb = document.getElementById("dlPkCrumb");
  if (!P || !list) return;
  dlPickAllBtnSync();
  if (crumb) {
    let c = '<a data-pk="goto" data-path="' + dlA(P.sep) + '">' + esc(P.sep) + "</a>";
    let acc = "";
    String(P.path || "").split(P.sep).filter(Boolean).forEach(function (p) {
      acc += P.sep + p;
      c += '<i class="bi bi-chevron-right"></i><a data-pk="goto" data-path="' + dlA(acc) + '">' + esc(p) + "</a>";
    });
    crumb.innerHTML = c;
  }
  const selMap = {};
  P.sel.forEach(function (s) { selMap[s.path] = 1; });
  const kw = P.q || "";
  const items = (P.items || []).filter(function (it) {
    if (P.mode === "dir" && !it.is_dir) return false;
    return !kw || it.name.toLowerCase().indexOf(kw) >= 0;
  });
  if (!items.length) {
    list.innerHTML = '<div class="dlc-loading">' +
      (kw ? "没有匹配的内容" : (P.mode === "dir" ? "这个目录里没有子文件夹" : "这个目录是空的")) + "</div>";
    return;
  }
  list.innerHTML = items.map(function (it) {
    const sel = !!selMap[it.path];
    return '<div class="dlc-pitem' + (it.is_dir ? " dir" : "") + (sel ? " sel" : "") +
      '" data-pk="pick" data-path="' + dlA(it.path) + '" data-dir="' + (it.is_dir ? 1 : 0) +
      '" data-name="' + dlA(it.name) + '" data-size="' + (it.size || 0) + '">' +
      '<span class="dlc-cb"><i class="bi bi-check"></i></span>' +
      '<i class="bi ' + (it.is_dir ? "bi-folder-fill" : dlIcon({ name: it.name }).i) + '"></i>' +
      '<span class="dlc-pname">' + esc(it.name) + "</span>" +
      (it.is_dir ? "" : '<span class="dlc-psize">' + dlSize(it.size) + "</span>") +
      (it.is_dir ? '<span class="dlc-penter" data-pk="enter" data-path="' + dlA(it.path) +
        '" title="进入此目录"><i class="bi bi-chevron-right"></i></span>' : "") +
      "</div>";
  }).join("");
}

function dlPickItem(item) {
  const P = DL.pick;
  if (!P) return;
  const path = item.dataset.path;
  const isDir = item.dataset.dir === "1";
  if (P.mode === "dir") { if (isDir) dlPickLoad(path); return; }
  const i = P.sel.findIndex(function (s) { return s.path === path; });
  if (i >= 0) P.sel.splice(i, 1);
  else P.sel.push({ path: path, name: item.dataset.name, is_dir: isDir, size: Number(item.dataset.size) || 0 });
  item.classList.toggle("sel", i < 0);
  dlPickRenderSide();
  dlPickSum();
  dlPickAllBtnSync();
}

function dlPickSum() {
  const P = DL.pick;
  const el = document.getElementById("dlPkSum");
  if (!P || !el) return;
  if (P.mode === "dir") {
    el.innerHTML = "当前目录：<b>" + esc(P.path) + "</b>";
    return;
  }
  const kind = (document.getElementById("dlPkKind") || {}).value || "auto";
  let bytes = 0;
  P.sel.forEach(function (s) { bytes += s.size || 0; });
  const names = P.sel.map(function (s) { return s.name; });
  const out = kind === "file" ? names[0] : "";
  el.innerHTML = P.sel.length
    ? "已选 <b>" + P.sel.length + "</b> 项 · 约 " + dlSize(bytes) +
      (out ? " · 直传 <b>" + esc(out) + "</b>" : "")
    : "勾选文件或文件夹后开始下载";
}

async function dlPickAction(act, path) {
  const P = DL.pick;
  if (!P) return;
  if (act === "close") return dlPickClose();
  if (act === "tab") return dlPickTabSet(P.tab === "url" ? "files" : "url");
  if (act === "url-dir") {
    P.dirFor = "url";
    P.mode = "dir";
    dlPickTabSet("files");
    dlPickTabsShow(false);
    return;
  }
  if (act === "url-adv") {
    P.urlAdv = !P.urlAdv;
    const adv = document.getElementById("dlPkUrlAdv");
    if (adv) adv.classList.toggle("show", P.urlAdv);
    return;
  }
  if (act === "url-parse") return dlUrlParseNow();
  if (act === "probe") return dlPickProbe();
  if (act === "url-ok") return dlUrlConfirm();
  if (act === "goto" || act === "enter") return dlPickLoad(path);
  if (act === "up") return dlPickLoad(P.parent || P.sep);
  if (act === "refresh") return dlPickLoad(P.path);
  if (act === "adv") {
    const box = document.getElementById("dlPkAdv");
    if (box) box.classList.toggle("show");
    return;
  }
  if (act === "pick") {                              // 点整行任意位置都能勾选 / 取消
    const i = P.sel.findIndex(function (s) { return s.path === path; });
    if (i >= 0) P.sel.splice(i, 1);
    else {
      const it = (P.items || []).find(function (x) { return x.path === path; });
      if (it) P.sel.push({ path: it.path, name: it.name, is_dir: it.is_dir, size: it.size || 0 });
    }
    dlPickRenderList();
    dlPickRenderSide();
    dlPickSum();
    return;
  }
  if (act === "unsel") {
    P.sel = P.sel.filter(function (s) { return s.path !== path; });
    dlPickRenderSide();
    dlPickRenderList();
    dlPickSum();
    return;
  }
  if (act === "all") {
    const vis = dlPickVisibleItems();
    const selMap = {};
    P.sel.forEach(function (s) { selMap[s.path] = 1; });
    const all = vis.length > 0 && vis.every(function (it) { return !!selMap[it.path]; });
    if (all) {                                   // 已全选 → 取消当前列表的勾选
      const visPaths = {};
      vis.forEach(function (it) { visPaths[it.path] = 1; });
      P.sel = P.sel.filter(function (s) { return !visPaths[s.path]; });
    } else {                                     // 否则补齐勾选（不清空其它目录已选的项）
      vis.forEach(function (it) {
        if (!selMap[it.path]) {
          P.sel.push({ path: it.path, name: it.name, is_dir: it.is_dir, size: it.size || 0 });
        }
      });
    }
    dlPickRenderSide();
    dlPickRenderList();
    dlPickSum();
    return;
  }
  if (act === "new") {
    const name = await uiPrompt("新建文件夹", "", "文件夹名称");
    if (!name) return;
    const d = await dlReq("/api/dl/mkdir", { method: "POST", body: JSON.stringify({ path: P.path, name: name }) });
    if (!d.ok) { toast(d.error || "创建失败", "err"); return; }
    toast("已创建：" + name, "ok");
    return dlPickLoad(P.path);
  }
  if (act === "ok") return dlPickConfirm();
}

async function dlPickConfirm() {
  const P = DL.pick;
  if (!P) return;
  if (P.mode === "dir") {
    const p = P.path;
    if (P.dirFor === "url") {
      P.saveDir = p;
      P.dirFor = "";
      P.mode = "files";
      P.tab = "url";
      dlPickTabsShow(true);
      dlPickTabSet("url");
      return;
    }
    const cb = P.cb;
    dlPickClose();
    if (cb) cb(p);
    return;
  }
  if (!P.sel.length) { toast("请先勾选要下载的文件或文件夹", "warn"); return; }
  const kindEl = document.getElementById("dlPkKind");
  const nameEl = document.getElementById("dlPkName");
  const lvEl = document.getElementById("dlPkLevel");
  const stEl = document.getElementById("dlPkStruct");
  const hdEl = document.getElementById("dlPkIncHidden");
  const kind = (kindEl && kindEl.value) || "auto";
  const hasDir = P.sel.some(function (s) { return s.is_dir; });
  if (kind === "file" && (P.sel.length > 1 || hasDir)) {
    toast("「不打包」只支持单个文件，已自动改用打包", "warn");
  }
  const btn = document.querySelector('#dlcPickMask [data-pk="ok"]');
  if (btn) btn.disabled = true;
  const d = await dlReq("/api/dl/tasks", {
    method: "POST",
    body: JSON.stringify({
      paths: P.sel.map(function (s) { return s.path; }),
      kind: kind,
      name: ((nameEl && nameEl.value) || "").trim(),
      opts: {
        zip_level: Number((lvEl && lvEl.value) || 6),
        keep_structure: !stEl || stEl.checked,
        include_hidden: !!(hdEl && hdEl.checked),
      },
    }),
  });
  if (btn) btn.disabled = false;
  if (!d.ok) { toast(d.error || "创建失败", "err"); return; }
  dlPickClose();
  toast("已创建下载任务：" + d.task.name, "ok");
  if (DL.view !== "tasks") dlView("tasks");
  await dlLoadTasks(true);
  if ((DL.cfg || {}).auto_start) DL.pendingAuto.push(d.task.id);
  dlKickAuto();
}

function dlPickDir() {
  dlPickOpen({
    mode: "dir",
    path: (DL.cfg || {}).artifact_dir || "",
    cb: function (p) {
      dlSaveCfg({ artifact_dir: p });
      setTimeout(dlRenderSettings, 60);
    },
  });
}
function dlPickNetDir() {
  dlPickOpen({
    mode: "dir",
    path: (DL.cfg || {}).save_dir || (DL.cfg || {}).artifact_dir || "",
    cb: function (p) {
      dlSaveCfg({ save_dir: p });
      setTimeout(dlRenderSettings, 60);
    },
  });
}

/* ---------------- 初始化：活动栏入口 ---------------- */
(function dlInit() {
  const panel = document.getElementById("downloadsPanel");
  const newBtn = document.getElementById("dlsNew");
  const openBtn = document.getElementById("dlsOpen");
  const refreshBtn = document.getElementById("dlsRefresh");
  const pauseAllBtn = document.getElementById("dlsPauseAll");
  const resumeAllBtn = document.getElementById("dlsResumeAll");
  if (newBtn) newBtn.addEventListener("click", function () { dlPickOpen({}); });
  if (openBtn) openBtn.addEventListener("click", function () { openDownloadCenter(); });
  if (refreshBtn) refreshBtn.addEventListener("click", function () { dlLoadTasks(); });
  if (pauseAllBtn) pauseAllBtn.addEventListener("click", dlPauseAll);
  if (resumeAllBtn) resumeAllBtn.addEventListener("click", dlResumeAll);

  if (panel) {
    panel.addEventListener("click", function (e) {
      const b = e.target.closest("[data-dls]");
      if (b) {
        const act = b.dataset.dls;
        const id = b.dataset.id || "";
        if (act === "stab") { DL.sideTab = b.dataset.tab === "act" || b.dataset.tab === "fin" ? b.dataset.tab : "all"; return dlSideRender(); }
        if (act === "open") return openDownloadCenter();
        if (act === "view") return dlOpenArtifact(id);
        if (act === "del") return dlDeleteTask(id);
        if (act === "start") {
          const tt = id ? dlFindTask(id) : null;
          return dlStartTask(tt);
        }
        if (act === "pause") return dlStopTask(id);
        return;
      }
      // 点任务卡片 → 完整面板，并定位到这条任务（滚动 + 高亮）
      const it = e.target.closest(".dls-item");
      if (it && it.dataset.id) openDownloadCenter("tasks", { focusId: it.dataset.id });
      else if (it) openDownloadCenter();
    });
  }

  // 活动栏图标：交给 02_ 的 showPanel 打开侧栏面板，这里只负责切过去之后渲染一次
  const act = document.getElementById("actDownloads");
  if (act) {
    act.addEventListener("click", function () {
      setTimeout(function () {
        dlSideRender();
        dlPollStart();
        if (!(DL.tasks || []).length) dlLoadTasks(true);
      }, 0);
    });
  }

  dlSideRender();
  dlPollStart();          // 轮询本身很轻：两个界面都没显示时直接 return
  window.openDownloadCenter = openDownloadCenter;
  window.dlCurrentView = function () { return DL.view; };   // 会话恢复时记下子视图（任务 / 记录 / 设置）
  window.openDownloadsPanel = function () {
    if (typeof showPanel === "function") showPanel("downloads");
    setTimeout(dlSideRender, 0);
  };
})();
