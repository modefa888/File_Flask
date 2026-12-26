  /* ==================================================================
     终端 / 输出里的文件路径：可点击快捷打开（复用 IDE 自带的文件查看器 / 文件夹管理器）
       · 内置终端（13_）、底部输出面板（09_ / 10_）：文本 linkify 为 <a class="tp-link">
       · SSH 远程终端（38_，xterm.js）：registerLinkProvider，点击走远程文件查看器
       · 支持 :行号(:列号)、#L行号；目录 → 文件夹管理器定位；文件 → 编辑器打开并跳行
       · 须放在 16_（关闭大 IIFE）之前，才能复用闭包内的 openFile / openSshFileViewer /
         openFolderManagerView / aiGotoLine / esc / toast / baseName / ROOT 等
     ================================================================== */
  const TP_TOK = "/?(?:[\\p{L}\\p{N}_.@~+\\-]+/)+[\\p{L}\\p{N}_.@~+\\-/]*" +
    "|/[\\p{L}\\p{N}_.@~+\\-]+" +
    "|~?[\\p{L}\\p{N}_@~+\\-]+(?:\\.[\\p{L}\\p{N}]+)+";
  /* 1: URL 先吃掉，避免链接里的路径被当成文件；2: 路径 token；3/4/5: 行号列号 */
  const TP_SCAN_RE = new RegExp(
    "(https?://[^\\s<>\"'`\\]]+)|(" + TP_TOK + ")(?::(\\d+)(?::(\\d+))?|#L?(\\d+))?", "gu");

  /* 拆出路径与行号/列号：run.py:12:5、README.md#L10 */
  function tpSplit(text) {
    const s = String(text || "");
    let m = s.match(/^(.*?):(\d+)(?::(\d+))?$/);
    if (!m) m = s.match(/^(.*?)#L?(\d+)(?:-L?\d+)?$/);
    if (!m || !m[1]) return { path: s, line: 0, col: 0 };
    return { path: m[1], line: parseInt(m[2], 10) || 0, col: parseInt(m[3], 10) || 0 };
  }

  /* 严格判定 token 是否像「文件/目录路径」，宁可少认，也不要把版本号 / IP / 命令误变成链接 */
  function tpPathLike(t) {
    const s = String(t || "").trim();
    if (!s || s.length > 260 || /\s/.test(s)) return false;
    if (/^(https?:|mailto:|ftp:|www\.)/i.test(s)) return false;
    if (!/^~?\/?[\p{L}\p{N}_.@~+\-]+(?:\/[\p{L}\p{N}_.@~+\-]*)*$/u.test(s)) return false;
    const clean = s.replace(/\/+$/, "");
    if (!clean || clean === "/" || clean === "." || clean === "..") return false;
    if (/^\/api\//.test(clean) || /^\/static\//.test(clean)) return false;   // 站内接口路径，不是文件
    const base = clean.slice(clean.lastIndexOf("/") + 1).toLowerCase();
    if (/^\d+(?:\.\d+)+$/.test(base)) return false;                         // 版本号 / IP 尾段
    if (clean.startsWith("/")) {
      const segs = clean.split("/").filter(Boolean);
      if (!segs.length) return false;
      if (typeof AI_PATH_NAMES !== "undefined" && AI_PATH_NAMES.has(base)) return true;
      const dot = base.lastIndexOf(".");
      const ext = dot > 0 ? base.slice(dot + 1) : "";
      return segs.length >= 2 || (!!ext && typeof AI_PATH_EXT !== "undefined" && AI_PATH_EXT.has(ext));
    }
    return typeof aiBarePathLike === "function" ? aiBarePathLike(s) : false;
  }

  /* 扫描一段纯文本，返回所有可点击路径片段 [{ start, end, text, line, col }]（索引基于原文本） */
  function tpScan(text) {
    const s = String(text || "");
    if (!s) return [];
    const out = [];
    TP_SCAN_RE.lastIndex = 0;
    let m;
    while ((m = TP_SCAN_RE.exec(s))) {
      if (m[1]) continue;                                 // URL：跳过
      const tok = m[2], full = m[0], at = m.index;
      const prev = at > 0 ? s[at - 1] : "";
      // 前面是 @ : / 或字母数字时，说明是 root@host:/path 之类的大 token 的一部分，不认
      if (prev && /[@:/\w_\-.]/.test(prev)) continue;
      const sp = tpSplit(full);
      if (!tpPathLike(sp.path)) continue;
      out.push({ start: at, end: at + tok.length, text: tok,
        line: parseInt(m[3] || m[5], 10) || sp.line, col: parseInt(m[4], 10) || sp.col });
    }
    return out;
  }

  /* 纯文本 → 带可点击路径的 HTML（先整体转义防 XSS，再按命中片段包 <a>） */
  function tpLinkify(text, cwd) {
    const s = String(text == null ? "" : text);
    const hits = tpScan(s);
    if (!hits.length) return esc(s);
    let html = "", pos = 0;
    for (const h of hits) {
      if (h.start < pos) continue;
      html += esc(s.slice(pos, h.start));
      const q = escAttr(h.text);
      const sp = tpSplit(h.text);
      const attr = ' data-tp-path="' + q + '"' +
        (h.line ? ' data-tp-line="' + h.line + '"' : "") +
        (h.col ? ' data-tp-col="' + h.col + '"' : "") +
        (cwd ? ' data-tp-cwd="' + escAttr(cwd) + '"' : "");
      html += '<a class="tp-link"' + attr +
        ' title="点击打开 ' + q + (h.line ? "（第 " + h.line + " 行）" : "") + '">' +
        esc(h.text) + "</a>";
      pos = h.end;
    }
    html += esc(s.slice(pos));
    return html;
  }

  /* 相对路径 → 绝对路径（~ 按 home 展开，其余按 cwd 拼接，并归一化 . / ..） */
  function tpAbsPath(raw, cwd, home) {
    let p = String(raw || "");
    if (p === "~") p = home || "/";
    else if (p.startsWith("~/")) p = (home || "").replace(/\/+$/, "") + p.slice(1);
    else if (!p.startsWith("/")) p = (cwd || ROOT || "/").replace(/\/+$/, "") + "/" + p;
    const parts = [];
    for (const seg of p.split("/")) {
      if (!seg || seg === ".") continue;
      if (seg === "..") parts.pop();
      else parts.push(seg);
    }
    return "/" + parts.join("/");
  }

  /* 点击路径：先探测存在性与类型，再交给 IDE 自带的文件查看器 / 文件夹管理器打开 */
  async function tpOpen(raw, line, col, scope) {
    const sp = tpSplit(raw);
    const scopeObj = scope || { kind: "local" };
    const cwd = scopeObj.cwd || (scopeObj.kind === "local" ? ROOT : "");
    const home = scopeObj.home || "";
    const abs = tpAbsPath(sp.path, cwd, home);
    const ssh = scopeObj.kind === "ssh" ? scopeObj.conn : null;
    try {
      let exists = false, isDir = false, real = abs;
      if (ssh) {
        const r = await fetch("/api/ssh/fs/stat", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: ssh.id, path: abs }),
        });
        const d = await r.json().catch(() => ({}));
        if (d.error) { toast("远程路径探测失败：" + d.error, "warn"); return; }
        exists = !!d.exists; isDir = !!d.is_dir; real = d.path || abs;
      } else {
        const r = await fetch("/api/files/exists?path=" + encodeURIComponent(abs));
        const d = await r.json().catch(() => ({}));
        exists = !!d.exists; isDir = !!d.is_dir;
      }
      if (!exists) {
        toast((ssh ? "远程路径不存在：" : "路径不存在：") + abs, "warn");
        return;
      }
      const name = baseName(real);
      if (isDir) {
        if (typeof openFolderManagerView === "function") openFolderManagerView(ssh || null, real);
        else if (!ssh && typeof revealInTree === "function") revealInTree(real);
      } else {
        const tab = ssh
          ? (typeof openSshFileViewer === "function" ? openSshFileViewer(ssh, real, name) : null)
          : (await openFile(real, name));
        if (tab && (line || sp.line)) {
          const ln = line || sp.line, cl = col || sp.col;
          if (typeof aiGotoLine === "function") aiGotoLine(tab, ln, cl);
          else if (tab.cm) tab.cm.setCursor({ line: Math.max(0, ln - 1), ch: Math.max(0, (cl || 1) - 1) });
        }
      }
    } catch (e) {
      toast("打开路径失败：" + (e.message || e), "err");
    }
  }

  /* DOM 事件委托：内置终端 / 输出面板里的路径链接 */
  document.addEventListener("click", (e) => {
    const a = e.target && e.target.closest && e.target.closest("a.tp-link");
    if (!a) return;
    e.preventDefault();
    e.stopPropagation();
    tpOpen(a.dataset.tpPath, parseInt(a.dataset.tpLine, 10) || 0,
      parseInt(a.dataset.tpCol, 10) || 0,
      { kind: "local", cwd: a.dataset.tpCwd || ROOT });
  });

  /* xterm.js 的 buffer 行字符 → 列号映射（中文等宽字符占 2 列，不能直接用字符串下标） */
  function tpXtermLine(term, y) {
    const line = term.buffer.active.getLine(y - 1);
    if (!line) return null;
    let text = ""; const colOf = [];
    const len = typeof line.getLength === "function" ? line.getLength() : (line.length || 0);
    for (let x = 0; x < len; x++) {
      const cell = line.getCell(x);
      const ch = cell ? cell.getChars() : "";
      if (!ch) continue;
      for (const c of ch) { colOf.push(x); text += c; }
    }
    return { text, colOf };
  }

  /* 给 SSH xterm 终端注册链接提供者：点击输出里的路径 → 用自带的远程文件查看器打开 */
  function tpRegisterXtermLinks(term, conn, sess) {
    if (!term || typeof term.registerLinkProvider !== "function") return;
    term.registerLinkProvider({
      provideLinks(y, callback) {
        try {
          const info = tpXtermLine(term, y);
          if (!info) return callback(undefined);
          const hits = tpScan(info.text);
          const links = [];
          for (const h of hits) {
            const sx = info.colOf[h.start], ex = info.colOf[h.end - 1];
            if (sx == null || ex == null) continue;
            links.push({
              range: { start: { x: sx, y }, end: { x: ex + 1, y } },
              text: h.text,
              activate: (ev) => {
                if (ev && ev.preventDefault) ev.preventDefault();
                tpOpen(h.text, h.line, h.col, {
                  kind: "ssh", conn: conn, cwd: sess && sess.cwd, home: sess && sess.home,
                });
              },
            });
          }
          callback(links.length ? links : undefined);
        } catch (e) { callback(undefined); }
      },
    });
  }
