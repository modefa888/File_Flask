  /* ==================================================================
     Markdown 预览：编辑 / 分屏 / 预览 三种模式
     - 编辑：纯 CodeMirror
     - 分屏：左编辑右预览，实时刷新 + 滚动同步
     - 预览：整页渲染结果（保留后台编辑器，保存/查找不受影响）
     ================================================================== */
  // 轻量 Markdown 渲染器：先整体转义，代码块/行内代码/图片/链接用占位符
  // 保护起来最后还原，避免渲染结果里混入未转义的 HTML
  function renderMarkdown(src) {
    const stash = [];
    const keep = (h) => { stash.push(h); return "\u0000" + (stash.length - 1) + "\u0000"; };
    let text = String(src == null ? "" : src).replace(/\r\n?/g, "\n");
    // 围栏代码块先取出，内部不做任何语法处理
    text = text.replace(/```(\w*)[ \t]*\n([\s\S]*?)(?:\n[ \t]*```|$)/g,
      (m, lang, code) => "\n" + keep('<pre><code' + (lang ? ' class="lang-' + esc(lang) + '"' : "") + ">" + esc(code) + "</code></pre>") + "\n");
    text = esc(text);
    // 行内语法（内容均已转义）
    text = text.replace(/`([^`\n]+)`/g, (m, c) => keep("<code>" + c + "</code>"));
    text = text.replace(/!\[([^\]]*)\]\(([^)\s]+)\)/g, (m, alt, url) => keep('<img src="' + url.replace(/"/g, "") + '" alt="' + alt + '">'));
    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (m, t, url) => keep('<a href="' + url + '" target="_blank" rel="noopener">' + t + "</a>"));
    text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    text = text.replace(/(^|[^*\w])\*([^*\n]+)\*/g, "$1<em>$2</em>");
    text = text.replace(/~~([^~]+)~~/g, "<del>$1</del>");

    const lines = text.split("\n");
    const out = [];
    let i = 0;
    const isBlank = (l) => /^\s*$/.test(l);
    const isFence = (l) => /^\u0000\d+\u0000$/.test(l.trim());
    const taskMark = (h) => h.replace(/^\[( |x|X)\]\s+/, (m, c) => '<input type="checkbox" disabled' + (c.toLowerCase() === "x" ? " checked" : "") + "> ");
    while (i < lines.length) {
      const line = lines[i];
      if (isBlank(line)) { i++; continue; }
      if (isFence(line)) { out.push(line.trim()); i++; continue; }   // 代码块占位
      // 表格：当前行 |...| 且下一行是 |---| 分隔行
      if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1])) {
        const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map(c => c.trim());
        const heads = cells(line);
        const aligns = cells(lines[i + 1]).map(c => {
          const l = c.startsWith(":"), r = c.endsWith(":");
          return l && r ? "center" : r ? "right" : l ? "left" : "";
        });
        const al = (k) => aligns[k] ? ' style="text-align:' + aligns[k] + '"' : "";
        let html = "<table><thead><tr>" + heads.map((h, k) => "<th" + al(k) + ">" + h + "</th>").join("") + "</tr></thead><tbody>";
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          const row = cells(lines[i]);
          html += "<tr>" + heads.map((_, k) => "<td" + al(k) + ">" + (row[k] || "") + "</td>").join("") + "</tr>";
          i++;
        }
        out.push(html + "</tbody></table>"); continue;
      }
      let m = line.match(/^(#{1,6})\s+(.*)$/);
      if (m) { const n = m[1].length; out.push("<h" + n + ">" + m[2] + "</h" + n + ">"); i++; continue; }
      if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) { out.push("<hr>"); i++; continue; }
      if (/^\s*&gt;\s?/.test(line)) {   // esc 后 > 变成 &gt;
        const buf = [];
        while (i < lines.length && /^\s*&gt;\s?/.test(lines[i])) { buf.push(lines[i].replace(/^\s*&gt;\s?/, "")); i++; }
        out.push("<blockquote>" + buf.join("<br>") + "</blockquote>"); continue;
      }
      if (/^\s*[-*+]\s+/.test(line) || /^\s*\d+\.\s+/.test(line)) {
        const ordered = /^\s*\d+\.\s+/.test(line);
        const re = ordered ? /^\s*\d+\.\s+(.*)$/ : /^\s*[-*+]\s+(.*)$/;
        let html = ordered ? "<ol>" : "<ul>";
        while (i < lines.length && re.test(lines[i])) { html += "<li>" + taskMark(lines[i].replace(re, "$1")) + "</li>"; i++; }
        out.push(html + (ordered ? "</ol>" : "</ul>")); continue;
      }
      // 普通段落：连续非空行合并，行间 <br>
      const buf = [line]; i++;
      while (i < lines.length && !isBlank(lines[i]) && !isFence(lines[i]) &&
             !/^(#{1,6})\s+/.test(lines[i]) && !/^\s*[-*+]\s+/.test(lines[i]) &&
             !/^\s*\d+\.\s+/.test(lines[i]) && !/^\s*&gt;/.test(lines[i]) &&
             !/^\s*\|.*\|\s*$/.test(lines[i]) && !/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(lines[i])) {
        buf.push(lines[i]); i++;
      }
      out.push("<p>" + buf.join("<br>") + "</p>");
    }
    // 还原受保护片段（代码块 / 行内代码 / 图片 / 链接）
    return out.join("\n").replace(/\u0000(\d+)\u0000/g, (m, k) => stash[+k]);
  }

  // 文件原始内容服务地址（HTML 预览的资源基址，逐段编码保证中文/空格可用）
  function rawFileUrl(p) { return "/api/raw" + p.split("/").map(encodeURIComponent).join("/"); }

  // 把可预览标签页改造成 编辑/预览 双面板结构（CodeMirror 移入左侧面板）
  function setupPreviewTab(tab, previewEl, openHref) {
    const host = tab.host;
    const cmEl = host.querySelector(".CodeMirror");
    if (!cmEl) return;
    const wrap = document.createElement("div");
    wrap.className = "md-wrap mode-edit";
    const body = document.createElement("div");
    body.className = "md-body";
    const editPane = document.createElement("div");
    editPane.className = "md-edit";
    editPane.appendChild(cmEl);
    body.appendChild(editPane); body.appendChild(previewEl);
    wrap.appendChild(body);
    const tb = document.createElement("div");
    tb.className = "md-toolbar";
    tb.innerHTML =
      '<button data-m="edit" class="active" title="编辑模式"><i class="bi bi-pencil"></i>编辑</button>' +
      '<button data-m="split" title="分屏：左编辑右预览，实时同步 (Ctrl+Shift+M)"><i class="bi bi-layout-split"></i>分屏</button>' +
      '<button data-m="preview" title="预览模式 (Ctrl+Shift+V)"><i class="bi bi-eye"></i>预览</button>' +
      (openHref ? '<span class="md-tb-sep"></span><a href="' + openHref + '" target="_blank" rel="noopener" title="在新标签页打开（本机用，含路径）"><i class="bi bi-box-arrow-up-right"></i></a>' : "") +
      '<span class="md-tb-sep"></span>' +
      '<button class="md-share" title="分享文件：生成短链，并可查看/管理全部分享记录"><i class="bi bi-share"></i>分享</button>';
    tb.querySelectorAll("button").forEach(b => {
      b.addEventListener("mousedown", (e) => e.preventDefault());   // 不抢编辑器焦点
      if (b.dataset.m) b.addEventListener("click", () => setMdMode(tab, b.dataset.m));
    });
    const shareBtn = tb.querySelector(".md-share");
    if (shareBtn) shareBtn.addEventListener("click", () => {
      if (typeof openShareManager === "function") openShareManager(tab.path);
      else toast("分享模块未加载", "err");
    });
    wrap.appendChild(tb);
    host.appendChild(wrap);
    tab.mdWrap = wrap; tab.mdPreview = previewEl; tab.mdMode = "edit";
    // 分屏下编辑器滚动 → 预览按比例跟随
    tab.cm.on("scroll", () => {
      if (tab.mdMode !== "split" || !tab.mdPreview) return;
      const info = tab.cm.getScrollInfo();
      const max = info.height - info.clientHeight;
      const pmax = tab.mdPreview.scrollHeight - tab.mdPreview.clientHeight;
      if (max > 0 && pmax > 0) tab.mdPreview.scrollTop = (info.top / max) * pmax;
    });
  }
  function setupMarkdownView(tab) {
    const preview = document.createElement("div");
    preview.className = "md-preview scroll-thin";
    setupPreviewTab(tab, preview, rawFileUrl(tab.path));
  }
  function setupHtmlView(tab) {
    const preview = document.createElement("div");
    preview.className = "md-preview raw";
    const frame = document.createElement("iframe");
    frame.className = "md-frame";
    frame.setAttribute("sandbox", "allow-scripts allow-forms allow-popups allow-same-origin allow-modals");
    preview.appendChild(frame);
    setupPreviewTab(tab, preview, rawFileUrl(tab.path));
    tab.mdFrame = frame;
  }
  // .gitignore：浮动工具栏，点击弹出项目文件/文件夹选择器，自动插入忽略规则
  function setupGitignoreView(tab) {
    if (tab.host.querySelector(".gitignore-toolbar")) return;
    const tb = document.createElement("div");
    tb.className = "gitignore-toolbar";
    tb.innerHTML = '<button title="选择项目中的文件/文件夹，自动插入到 .gitignore"><i class="bi bi-folder-plus"></i>添加忽略路径</button>' +
      '<button title="把已被 .gitignore 忽略、但仍被 Git 跟踪的文件移出索引（本地文件保留）；提交并推送后才会从仓库删除"><i class="bi bi-box-arrow-up"></i>移出已忽略文件</button>';
    const [addBtn, cleanBtn] = tb.querySelectorAll("button");
    addBtn.addEventListener("mousedown", (e) => e.preventDefault());
    addBtn.addEventListener("click", () => showGitignorePicker(tab));
    cleanBtn.addEventListener("mousedown", (e) => e.preventDefault());
    cleanBtn.addEventListener("click", () => untrackIgnoredFiles(tab, []));
    tab.host.appendChild(tb);
  }

  /* 把「已被 .gitignore 忽略、但仍被 Git 跟踪」的文件移出索引（本地文件保留）。
     .gitignore 只对未跟踪文件生效：已提交过的文件必须 `git rm --cached` 再提交 / 推送，
     远端仓库里才会真正删除。patterns 传本次新增规则时只清理这些规则命中的文件。 */
  async function untrackIgnoredFiles(tab, patterns) {
    if (!tab || !tab.cm) return;
    if (tab.dirty) {
      await saveTab(tab);
      if (tab.dirty) { toast("请先保存 .gitignore 再清理", "warn"); return; }
    }
    const repo = (typeof gitState !== "undefined" && gitState.repo) ? gitState.repo : ROOT;
    try {
      const d = await fetch("/api/git/untrack-ignored", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ repo: repo, patterns: patterns || [] })
      }).then(r => r.json());
      if (d.error) { toast("移出索引失败：" + d.error, "err"); return; }
      const n = (d.removed || []).length;
      if (!n) { toast("没有需要移出的已忽略文件", "info"); return; }
      toast("已把 " + n + " 个已忽略文件移出 Git 索引（本地保留），请提交并推送", "ok");
      if (typeof loadGitStatus === "function") loadGitStatus();
      if (typeof loadGitignoreRules === "function") loadGitignoreRules();
    } catch (e) {
      toast("移出索引失败：" + (e.message || e), "err");
    }
  }

  /* requirements.txt：检测当前独立 venv 中哪些包已安装，在编辑器内显示并支持一键安装 */
  function setupRequirementsView(tab) {
    if (tab.host.querySelector(".req-toolbar")) return;

    // 添加自定义 gutter（保留原有行号）
    tab.cm.setOption("gutters", window.ideGutters(tab.cm, ["CodeMirror-linenumbers", "pip-status-gutter"]));
    tab.cm.refresh();

    const tb = document.createElement("div");
    tb.className = "req-toolbar";
    tb.innerHTML = '<span class="status"><i class="bi bi-info-circle"></i><span class="t">准备检测…</span></span>' +
      '<select class="index-select" title="安装时使用的 PyPI 镜像源">' +
      '<option value="">默认源</option>' +
      '<option value="tsinghua">清华</option>' +
      '<option value="aliyun">阿里云</option>' +
      '<option value="douban">豆瓣</option>' +
      '<option value="ustc">中科大</option>' +
      '<option value="tencent">腾讯</option>' +
      '<option value="huawei">华为</option>' +
      '<option value="pypi">PyPI 官方</option>' +
      '</select>' +
      '<button class="refresh" title="重新检测"><i class="bi bi-arrow-clockwise"></i>刷新</button>' +
      '<button class="install" title="安装所有缺失包" disabled><i class="bi bi-box-arrow-in-down"></i>一键安装缺失</button>' +
      '<button class="pkgmgr" title="包管理器：搜索 PyPI / 安装 / 升级 / 卸载 / 下载，自动同步 requirements.txt"><i class="bi bi-search"></i></button>';
    tab.host.appendChild(tb);

    tab.reqState = { checking: false, items: [], venv: null, error: null };

    const statusEl = tb.querySelector(".status");
    const textEl = tb.querySelector(".status .t");
    const indexSelect = tb.querySelector(".index-select");
    const refreshBtn = tb.querySelector("button.refresh");
    const installBtn = tb.querySelector("button.install");

    const savedIndex = localStorage.getItem("cb-pip-index");
    if (savedIndex && indexSelect.querySelector('option[value="' + savedIndex + '"]')) {
      indexSelect.value = savedIndex;
    }
    indexSelect.addEventListener("change", () => {
      localStorage.setItem("cb-pip-index", indexSelect.value);
    });

    function setSpin(el, on) {
      if (on) { if (!el.querySelector(".spin")) el.insertBefore(makeSpan('<i class="spin"></i>'), el.firstChild); }
      else { const s = el.querySelector(".spin"); if (s) s.remove(); }
    }

    function makeSpan(html) { const e = document.createElement("span"); e.innerHTML = html; return e; }

    function makeMarker(cls, title, handler) {
      const el = document.createElement("div");
      el.className = "cm-pip-" + cls;
      el.title = title;
      el.innerHTML = cls === "ok" ? "<i class=\"bi bi-check-circle\"></i>" :
                   cls === "miss" ? "<i class=\"bi bi-exclamation-triangle\"></i>" :
                   "<i class=\"bi bi-dot\"></i>";
      if (handler) el.addEventListener("click", handler);
      return el;
    }

    function render() {
      const st = tab.reqState;
      // 清空旧标记
      const last = tab.cm.lineCount();
      for (let i = 0; i < last; i++) tab.cm.setGutterMarker(i, "pip-status-gutter", null);

      if (st.error) {
        statusEl.className = "status err";
        textEl.textContent = st.error;
        installBtn.disabled = true;
        return;
      }
      if (st.checking) {
        statusEl.className = "status";
        textEl.textContent = "检测中…";
        installBtn.disabled = true;
        return;
      }

      const installed = st.items.filter(it => it.type === "req" && it.installed).length;
      const missing = st.items.filter(it => it.type === "req" && !it.installed).length;
      const skip = st.items.filter(it => it.type === "skip").length;
      statusEl.className = "status " + (missing ? "warn" : "ok");
      textEl.textContent = `venv：${baseName(st.venv || "未找到")} · ${installed} 已安装 / ${missing} 未安装` +
        (skip ? ` · ${skip} 行已跳过` : "");
      installBtn.disabled = missing === 0;

      st.items.forEach(it => {
        if (it.type === "skip") {
          tab.cm.setGutterMarker(it.line, "pip-status-gutter",
            makeMarker("skip", "注释 / 空行 / 选项"));
          return;
        }
        if (it.installed) {
          tab.cm.setGutterMarker(it.line, "pip-status-gutter",
            makeMarker("ok", `${it.name}${it.version ? " " + it.version : ""} 已安装`));
        } else {
          tab.cm.setGutterMarker(it.line, "pip-status-gutter",
            makeMarker("miss", `${it.name}${it.spec ? " " + it.spec : ""} 未安装\n点击安装单个包`,
              () => installPackages([it.name])));
        }
      });
    }

    async function check() {
      if (!tab.cm) return;
      tab.reqState.checking = true;
      tab.reqState.error = null;
      render();
      try {
        const r = await fetch("/api/pip/check", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: tab.path, content: tab.cm.getValue() })
        });
        const raw = await r.text();
        let d;
        try {
          d = JSON.parse(raw);
        } catch (parseErr) {
          if (raw.trim().startsWith("<")) {
            throw new Error("接口返回 HTML，说明后端还没加载新路由，请重启服务后刷新页面");
          }
          throw parseErr;
        }
        tab.reqState.checking = false;
        if (d.error) { tab.reqState.error = d.error; tab.reqState.items = []; tab.reqState.venv = null; }
        else { tab.reqState.items = d.items || []; tab.reqState.venv = d.venv; tab.reqState.error = null; }
      } catch (e) {
        tab.reqState.checking = false;
        tab.reqState.error = "检测失败：" + (e.message || e);
      }
      render();
    }

    async function installPackages(packages, allMissing) {
      if (tab.reqState.installing) return;
      tab.reqState.installing = true;
      installBtn.disabled = true;
      refreshBtn.disabled = true;
      setSpin(installBtn, true);
      const oldHtml = installBtn.innerHTML;
      installBtn.innerHTML = '<i class="spin"></i>安装中…';
      try {
        const body = { path: tab.path, index: indexSelect.value };
        if (allMissing) body.all_missing = true;
        else if (packages && packages.length) body.packages = packages;
        const r = await fetch("/api/pip/install", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body)
        });
        const raw = await r.text();
        let d;
        try {
          d = JSON.parse(raw);
        } catch (parseErr) {
          if (raw.trim().startsWith("<")) {
            throw new Error("接口返回 HTML，请重启服务后刷新页面");
          }
          throw parseErr;
        }
        if (d.ok && d.returncode === 0) toast("安装完成", "ok");
        else toast("安装失败：" + (d.error || d.stderr || "未知错误"), "err");
      } catch (e) {
        toast("安装失败：" + (e.message || e), "err");
      } finally {
        tab.reqState.installing = false;
        installBtn.innerHTML = oldHtml;
        refreshBtn.disabled = false;
        setSpin(installBtn, false);
        render();
        check();
      }
    }

    refreshBtn.addEventListener("click", () => check());
    installBtn.addEventListener("click", () => installPackages(null, true));
    // 包管理器浮层（53_）：搜索 / 安装 / 升级 / 卸载 / 下载，装完自动同步 requirements.txt
    const pmBtn = tb.querySelector("button.pkgmgr");
    if (pmBtn) pmBtn.addEventListener("click", () => {
      if (typeof window.openPkgManager === "function") window.openPkgManager(tab);
      else toast("包管理器模块未加载，请刷新页面", "warn");
    });
    tab.reqCheck = check;          // 浮层操作完成后回调：重新检测 gutter 状态
    tab.cm.on("change", () => {
      if (tab.reqTimer) clearTimeout(tab.reqTimer);
      tab.reqTimer = setTimeout(() => check(), 800);
    });

    check();
  }

  /* package.json：检测 node_modules 里哪些依赖已安装，在编辑器内显示并支持一键安装。
     与 requirements.txt 那条工具栏同一套样式（复用 .req-toolbar），额外带 npm-toolbar 便于区分 */
  function setupPackageJsonView(tab) {
    if (tab.host.querySelector(".npm-toolbar")) return;

    // 行首标记：与 requirements.txt 共用同一套 gutter 与样式（绿勾 / 黄三角），行号保留
    tab.cm.setOption("gutters", window.ideGutters(tab.cm, ["CodeMirror-linenumbers", "pip-status-gutter"]));
    tab.cm.refresh();

    const tb = document.createElement("div");
    tb.className = "req-toolbar npm-toolbar";
    tb.innerHTML = '<span class="status"><i class="bi bi-info-circle"></i><span class="t">准备检测…</span></span>' +
      '<select class="index-select" title="安装时使用的 npm 镜像源">' +
      '<option value="">默认源</option>' +
      '<option value="npmmirror">淘宝</option>' +
      '<option value="tencent">腾讯</option>' +
      '<option value="huawei">华为</option>' +
      '<option value="npm">npm 官方</option>' +
      '</select>' +
      '<button class="refresh" title="重新检测"><i class="bi bi-arrow-clockwise"></i>刷新</button>' +
      '<button class="install" title="安装 package.json 中所有缺失依赖" disabled><i class="bi bi-box-arrow-in-down"></i>一键安装缺失</button>';
    tab.host.appendChild(tb);

    tab.npmState = { checking: false, installing: false, data: null, error: null };

    const statusEl = tb.querySelector(".status");
    const textEl = tb.querySelector(".status .t");
    const indexSelect = tb.querySelector(".index-select");
    const refreshBtn = tb.querySelector("button.refresh");
    const installBtn = tb.querySelector("button.install");

    const savedReg = localStorage.getItem("cb-npm-registry");
    if (savedReg && indexSelect.querySelector('option[value="' + savedReg + '"]')) {
      indexSelect.value = savedReg;
    }
    indexSelect.addEventListener("change", () => {
      localStorage.setItem("cb-npm-registry", indexSelect.value);
    });

    function setSpin(el, on) {
      if (on) {
        if (!el.querySelector(".spin")) {
          const s = document.createElement("span");
          s.innerHTML = '<i class="spin"></i>';
          el.insertBefore(s, el.firstChild);
        }
      } else {
        const s = el.querySelector(".spin");
        if (s) s.remove();
      }
    }

    // package.json 是 JSON，行号得自己找：扫出各依赖段里 "name": "spec" 所在的行
    function scanDepLines() {
      const lines = (tab.cm ? tab.cm.getValue() : "").split(/\r?\n/);
      const found = {};
      let inDeps = false;
      for (let i = 0; i < lines.length; i++) {
        const t = lines[i].trim();
        if (/^"(dependencies|devDependencies|peerDependencies|optionalDependencies)"\s*:\s*\{/.test(t)) {
          inDeps = true;
          continue;
        }
        if (!inDeps) continue;
        if (t.charAt(0) === "}") { inDeps = false; continue; }
        const m = t.match(/^"([^"]+)"\s*:\s*"/);
        if (m) found[m[1]] = i;
      }
      return found;
    }

    function makeMarker(cls, title, handler) {
      const el = document.createElement("div");
      el.className = "cm-pip-" + cls;
      el.title = title;
      el.innerHTML = cls === "ok" ? '<i class="bi bi-check-circle"></i>'
                                  : '<i class="bi bi-exclamation-triangle"></i>';
      if (handler) el.addEventListener("click", handler);
      return el;
    }

    function clearMarks() {
      if (!tab.cm) return;
      const last = tab.cm.lineCount();
      for (let i = 0; i < last; i++) tab.cm.setGutterMarker(i, "pip-status-gutter", null);
    }

    function markLines(d) {
      if (!tab.cm || !d) return;
      const lines = scanDepLines();
      d.items.forEach(it => {
        const line = lines[it.name];
        if (line === undefined) return;     // 名字刚改过 / 不在依赖段里，找不到行就不标
        if (it.installed) {
          tab.cm.setGutterMarker(line, "pip-status-gutter",
            makeMarker("ok", it.name + (it.version ? " " + it.version : "") + " 已安装"));
        } else {
          tab.cm.setGutterMarker(line, "pip-status-gutter",
            makeMarker("miss", it.name + (it.spec ? " " + it.spec : "") + " 未安装\n点击单独安装",
              () => installPackages([it.name])));
        }
      });
    }

    function render() {
      const st = tab.npmState;
      const d = st.data;
      clearMarks();                          // 每次重绘先清旧标记，避免残留
      if (st.error) {
        statusEl.className = "status err";
        textEl.textContent = st.error;
        installBtn.disabled = true;
        return;
      }
      if (st.checking) {
        statusEl.className = "status";
        textEl.textContent = "检测中…";
        installBtn.disabled = true;
        return;
      }
      if (!d) {
        statusEl.className = "status";
        textEl.textContent = "准备检测…";
        installBtn.disabled = true;
        return;
      }
      if (!d.total) {
        statusEl.className = "status ok";
        textEl.textContent = "package.json 里没有声明依赖";
        installBtn.disabled = true;
        return;
      }
      const dev = d.items.filter(it => it.dev).length;
      statusEl.className = "status " + (d.missing ? "warn" : "ok");
      textEl.textContent = "node_modules：" + d.installed + " 已安装 / " + d.missing + " 未安装" +
        (dev ? " · " + dev + " 个 dev" : "") +
        (d.npm_ok ? "" : " · 未找到 npm");
      installBtn.disabled = d.missing === 0 || !d.npm_ok || st.installing;
      markLines(d);                          // 行首逐条标记（已装=绿勾 / 缺失=黄三角）
    }

    async function check() {
      tab.npmState.checking = true;
      tab.npmState.error = null;
      render();
      try {
        const r = await fetch("/api/npm/check", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: tab.path })
        });
        const raw = await r.text();
        let d;
        try {
          d = JSON.parse(raw);
        } catch (parseErr) {
          if (raw.trim().startsWith("<")) {
            throw new Error("接口返回 HTML，说明后端还没加载新路由，请重启服务后刷新页面");
          }
          throw parseErr;
        }
        tab.npmState.checking = false;
        if (d.error) { tab.npmState.error = d.error; tab.npmState.data = null; }
        else { tab.npmState.data = d; tab.npmState.error = null; }
      } catch (e) {
        tab.npmState.checking = false;
        tab.npmState.error = "检测失败：" + (e.message || e);
      }
      render();
    }

    async function installPackages(packages, allMissing) {
      if (tab.npmState.installing) return;
      tab.npmState.installing = true;
      const oldHtml = installBtn.innerHTML;
      installBtn.disabled = true;
      refreshBtn.disabled = true;
      installBtn.innerHTML = '<i class="spin"></i>安装中…';
      setSpin(installBtn, true);
      try {
        const body = { path: tab.path, registry: indexSelect.value };
        if (allMissing) body.all_missing = true;
        else if (packages && packages.length) body.packages = packages;
        const r = await fetch("/api/npm/install", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body)
        });
        const raw = await r.text();
        let d;
        try {
          d = JSON.parse(raw);
        } catch (parseErr) {
          if (raw.trim().startsWith("<")) {
            throw new Error("接口返回 HTML，请重启服务后刷新页面");
          }
          throw parseErr;
        }
        if (d.ok) toast("npm 安装完成", "ok");
        else {
          const tail = (d.stderr || "").trim().split("\n").slice(-2).join(" ");
          toast("安装失败：" + (d.error || tail || "未知错误"), "err");
        }
      } catch (e) {
        toast("安装失败：" + (e.message || e), "err");
      } finally {
        tab.npmState.installing = false;
        installBtn.innerHTML = oldHtml;
        refreshBtn.disabled = false;
        setSpin(installBtn, false);
        render();
        check();          // 装完立刻重检，数字马上就对
      }
    }

    refreshBtn.addEventListener("click", () => check());
    installBtn.addEventListener("click", () => installPackages(null, true));
    // 依赖名/版本可能刚被编辑，改动后自动重检
    tab.cm.on("change", () => {
      if (tab.npmTimer) clearTimeout(tab.npmTimer);
      tab.npmTimer = setTimeout(() => check(), 800);
    });

    check();
  }

  /* 启动按钮：在「程序入口」那一行的行号「前面」放 ▶ / ⏸，点它运行、暂停或继续当前文件。
     入口按各语言常见写法识别；识别不到就不标 —— 宁可不显，也不标错行。 */
  const RUN_BTN_TABS = [];          // 已挂启动按钮的标签
  let RUNNING_TASKS = {};           // target → taskId，由 10_ 运行模块同步过来
  let RUNNING_PAUSED = {};          // target → true（已挂起），由 10_ 运行模块同步过来

  // 运行状态只有 10_ 运行模块知道（RUNBG / LOGS），这里只负责画：它推送状态，按钮跟着变
  function redrawRunButtons() {
    RUN_BTN_TABS.forEach(t => { if (t.runBtnMark) t.runBtnMark(); });
  }
  window.setRunningTargets = function (map) {
    RUNNING_TASKS = map || {};
    redrawRunButtons();
  };
  window.setRunningPaused = function (map) {
    RUNNING_PAUSED = map || {};
    redrawRunButtons();
  };
  /* 行内 / 悬浮按钮共用入口：没在跑 → 运行 / 调试运行（文件设了断点时）；在跑 → 暂停（SIGSTOP）；已暂停 → 继续（SIGCONT）。
     暂停态与后端任务表统一由 10_ 维护，停止仍可用底部面板的 ⊘ 或「后台任务」面板。 */
  function runBtnClick(tab) {
    const target = tab.displayPath || tab.path;
    if (!RUNNING_TASKS[target]) {
      if (active !== tab) activate(tab);        // runCurrentFile / dbgStart 用的是 active，先切过来
      // 该文件的调试会话进行中（程序没跑完）→ 不重复启动，只唤起底部调试面板；
      // 已结束等待（DBG.finished）不算进行中 → 走下面的 dbgStart，确认后停止旧的并重新调试
      if (DBG.id && !DBG.done && !DBG.finished && DBG.target === target) { toggleBottom(true, "debug"); return; }
      // 文件设了断点 → 这个键变成「调试运行」：启动 pdb 并注入断点（见 62_ dbgStart）；
      // 没断点 → 普通运行。想普通运行设了断点的文件：清掉断点，或用运行菜单 / 后台模式。
      if (getExt(target) === "py" && dbgBpOf(target).length) { dbgStart(); return; }
      runCurrentFile();
      return;
    }
    if (typeof toggleRunPause === "function") toggleRunPause(target);
  }

  function setupRunButtonView(tab) {
    if (tab.runBtnReady) return;                 // 每个标签只挂一次
    tab.runBtnReady = true;
    RUN_BTN_TABS.push(tab);

    /* ▶ 列按需显隐：找到入口行才占位，找不到就撤掉（不再常驻 20px 空白）。
       只增删 run-btn-gutter，保留既有列（dbg-bp-col 断点列 / foldgutter 折叠列）——
       之前整表替换会把断点列挤掉，run.py 这类可运行文件就没法点断点了 */
    function setRunGutter(on) {
      const cm = tab.cm;
      const cur = (cm.getOption("gutters") || []);
      if (cur.includes("run-btn-gutter") === !!on) return;           // 状态没变不重建（mark 在每次输入都会跑）
      const next = cur.filter(g => g !== "run-btn-gutter");
      if (on) {
        const li = next.indexOf("CodeMirror-linenumbers");
        next.splice(li < 0 ? next.length : li, 0, "run-btn-gutter");   // ▶ 在行号前面
      }
      cm.setOption("gutters", next);
      cm.refresh();
    }
    tab.runBtnGutter = setRunGutter;

    const ext = getExt(tab.displayPath || tab.path);
    const PATTERNS = {
      py: [/^if\s+__name__\s*==\s*['"]__main__['"]\s*:/, /\.run\s*\(/, /\.serve_forever\s*\(/],
      js: [/\.listen\s*\(/, /createServer\s*\(/, /\.serve\s*\(/],
      mjs: [/\.listen\s*\(/, /createServer\s*\(/],
      cjs: [/\.listen\s*\(/, /createServer\s*\(/],
      rb: [/^if\s+__FILE__\s*==\s*\$0/, /\.run\b/],
      php: [/^<\?php/, /->run\s*\(/],
      sh: [/^#!\s*\/bin\//],
      bash: [/^#!\s*\/bin\//],
      r: [/^#!/],
      pl: [/use\s+strict/],
      lua: [/io\.read\s*\(/],
    };
    const pats = PATTERNS[ext] || [];

    function findEntry() {
      if (!pats.length || !tab.cm) return -1;
      const lines = tab.cm.getValue().split(/\r?\n/);
      for (let i = 0; i < lines.length; i++) {
        const t = lines[i].trim();
        if (!t) continue;
        for (let k = 0; k < pats.length; k++) {
          if (pats[k].test(t)) return i;
        }
      }
      return -1;
    }

    function mark() {
      if (!tab.cm) return;
      const line = findEntry();
      if (tab.runBtnGutter) tab.runBtnGutter(line >= 0);        // 有入口才占 20px 列宽
      /* 只清掉上一次标记的那一行：之前每次 mark 都全文件逐行 setGutterMarker(null)，
         而 CodeMirror 对每次调用都会做一次 gutter 变更处理——几千行的文件每敲一个字
         都是 O(全文) 次，输入明显卡顿。标记记在行句柄上，编辑后索引漂移也能准确清掉 */
      if (tab._runMarkedHandle) {
        const old = tab.cm.getLineNumber(tab._runMarkedHandle);
        if (old != null) { try { tab.cm.setGutterMarker(old, "run-btn-gutter", null); } catch (_) { /* 行已删除 */ } }
        tab._runMarkedHandle = null;
      }
      if (line < 0) {                            // 识别不到入口：行内按钮没了，悬浮按钮也要藏起来
        tab.entryLine = -1;
        updateFloatRun();
        return;
      }
      const target = tab.displayPath || tab.path;
      const running = !!RUNNING_TASKS[target];
      const paused = !!RUNNING_PAUSED[target];
      // 程序已结束（DBG.finished）不算调试中：按钮回到「调试运行 / 运行」，点击走确认重启
      const debugging = !running && DBG.id && !DBG.done && !DBG.finished && DBG.target === target;
      const hasBp = !running && !debugging && getExt(target) === "py" && dbgBpOf(target).length > 0;
      const label = (RUN_LABELS[ext] || ext) + " " + baseName(target);
      const el = document.createElement("div");
      el.className = "cm-run-btn" + (running ? (paused ? " paused" : " running")
                                             : (debugging || hasBp) ? " debugging" : "");
      el.title = paused ? "继续：" + label + "（已暂停）"
               : running ? "暂停：" + label + "（正在运行）"
               : debugging ? "调试中：" + label + "（点击打开调试面板）"
               : hasBp ? "调试运行：" + label + "（已设 " + dbgBpOf(target).length + " 个断点，启动 pdb 并注入）"
               : "运行：" + label;
      el.innerHTML = '<i class="bi ' + (running && !paused ? "bi-pause-fill"
                                           : (debugging || hasBp) ? "bi-bug-fill" : "bi-play-fill") + '"></i>';
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        runBtnClick(tab);
      });
      tab.cm.setGutterMarker(line, "run-btn-gutter", el);
      tab._runMarkedHandle = tab.cm.getLineHandle(line);   // 记住标记所在的行句柄，下次精准清除
      tab.entryLine = line;                      // 记录入口行，供悬浮按钮判断可见性
      updateFloatRun();                          // 运行状态 / 入口行变化时同步悬浮按钮
    }
    tab.runBtnMark = mark;

    /* —— 悬浮启动按钮：入口行滚出可视区时固定悬浮在编辑器底部，不用滚动到底去找 —— */
    function updateFloatRun() {
      const cm = tab.cm;
      if (!cm) return;
      const wrap = cm.getWrapperElement();
      let btn = tab.floatRunBtn;
      if (!btn || btn.parentNode !== wrap) {     // 首次创建，或标签重建后重新挂载
        if (btn && btn.parentNode) btn.parentNode.removeChild(btn);
        btn = document.createElement("div");
        btn.className = "cm-run-float-btn";
        btn.style.cssText = "position:absolute;left:50%;transform:translateX(-50%);bottom:12px;z-index:30;display:none;align-items:center;gap:6px;padding:7px 16px;border-radius:999px;color:#fff;font-size:12px;line-height:1;cursor:pointer;box-shadow:0 4px 16px rgba(0,0,0,.4);border:1px solid rgba(255,255,255,.2);white-space:nowrap;user-select:none;";
        btn.addEventListener("click", (e) => {
          e.stopPropagation();
          runBtnClick(tab);                       // 没在跑 → 运行；在跑 → 暂停；已暂停 → 继续
        });
        wrap.appendChild(btn);                    // 挂在 CodeMirror wrapper 内：固定于可视区，不随内容滚动
        tab.floatRunBtn = btn;
      }
      if (tab.entryLine < 0) { btn.style.display = "none"; return; }
      const target = tab.displayPath || tab.path;
      const running = !!RUNNING_TASKS[target];
      const paused = !!RUNNING_PAUSED[target];
      // 调试态优先于断点态：该文件的 pdb 会话进行中显示「调试中」，否则有断点显示「调试运行」；
      // 程序已结束（DBG.finished）不算调试中 → 回到「调试运行 / 运行」，点击走确认重启
      const debugging = !running && !paused && DBG.id && !DBG.done && !DBG.finished && DBG.target === target;
      const hasBp = !running && !paused && !debugging && getExt(target) === "py" && dbgBpOf(target).length > 0;
      const label = (RUN_LABELS[ext] || ext) + " " + baseName(target);
      btn.classList.toggle("running", running && !paused);
      btn.classList.toggle("paused", running && paused);
      btn.classList.toggle("debugging", debugging || hasBp);
      btn.innerHTML = "";
      const icon = document.createElement("i");
      icon.className = "bi " + (running && !paused ? "bi-pause-fill"
                                 : (debugging || hasBp) ? "bi-bug-fill" : "bi-play-fill");
      const txt = document.createElement("span");
      txt.textContent = (running ? (paused ? "继续 " : "暂停 ")
                        : debugging ? "调试中 " : hasBp ? "调试运行 " : "运行 ") + label;
      btn.appendChild(icon);
      btn.appendChild(txt);
      btn.title = paused ? "继续：" + label + "（已暂停）"
                : running ? "暂停：" + label + "（正在运行）"
                : debugging ? "调试中：" + label + "（点击打开调试面板）"
                : hasBp ? "调试运行：" + label + "（已设 " + dbgBpOf(target).length + " 个断点，启动 pdb 并注入）"
                : "运行：" + label;
      // 入口行在可视区内 → 隐藏（行内 ▶ 已可见）；滚出 → 悬浮显示
      let inView = false;
      try {
        const coords = cm.charCoords({ line: tab.entryLine, ch: 0 });
        const rect = wrap.getBoundingClientRect();
        inView = coords.top >= rect.top && coords.top <= rect.bottom;
      } catch (err) { inView = false; }
      btn.style.display = inView ? "none" : "flex";
    }

    mark();
    tab.cm.on("scroll", updateFloatRun);          // 滚动时实时切换「行内 / 悬浮」
    tab.cm.on("change", () => {
      if (tab.runTimer) clearTimeout(tab.runTimer);
      tab.runTimer = setTimeout(mark, 400);       // 行号会随编辑变化，稍后重扫
    });
  }

  // 解析 .gitignore 内容为归一化规则列表（去掉注释 / 空行 / 前后斜杠 / 取反规则）
  function parseGitignoreRules(text) {
    return (text || "").split(/\r?\n/).map(l => l.trim())
      .filter(l => l && !l.startsWith("#") && !l.startsWith("!"))
      .map(l => l.replace(/^\/+/, "").replace(/\/+$/, ""))
      .filter(l => l.length > 0);
  }
  // 判断某个文件/目录是否已被现有规则覆盖
  function giRuleMatches(rule, rel, name) {
    if (rule === rel || rule === name) return true;          // 全路径或文件名精确匹配
    if (rule.indexOf("*") >= 0) {                            // 通配符（* 不跨路径段）
      const re = new RegExp("^" + rule.split("*")
        .map(s => s.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join("[^/]*") + "$");
      if (re.test(rel) || re.test(name)) return true;
    }
    return rel.startsWith(rule + "/");                       // 目录规则覆盖其下所有内容
  }
  async function showGitignorePicker(tab) {
    const selected = new Set();
    const baseText = tab.cm ? tab.cm.getValue() : "";
    const existingRules = parseGitignoreRules(baseText);
    const tree = document.createElement("div");
    tree.className = "gi-tree";
    const loading = document.createElement("div");
    loading.className = "gi-empty"; loading.textContent = "加载中…";
    tree.appendChild(loading);
    const html = '<div class="gi-picker"><div class="gi-tree"></div><div style="color:#9d9d9d;font-size:12px;">勾选 / 取消勾选会实时写入下方 .gitignore（已存在的规则不会重复添加）；点「插入」保存，点「取消」还原。</div></div>';
    const modal = uiModal({
      title: "选择要忽略的文件/文件夹", icon: "bi-folder-plus", html, wide: true,
      okText: "插入", cancelText: "取消"
    });
    const body = document.querySelector("#modalOverlay .ide-modal .m-body");
    if (!body) return;
    body.querySelector(".gi-tree").replaceWith(tree);
    // 勾选变化时实时更新 .gitignore：以打开弹窗时的内容为基线重新拼装，
    // 这样勾选 / 取消勾选都幂等，既不会重复追加，也不会打乱用户原有规则。
    const norm = r => String(r || "").replace(/^\/+/, "").replace(/\/+$/, "");
    // 本次真正需要新增的规则（去掉已有规则覆盖的、以及被父目录覆盖的子项）
    const computeAdditions = () => {
      const isCovered = (rule) => {
        const n = norm(rule);
        return existingRules.some(r => r === n || giRuleMatches(r, n, baseName(n)));
      };
      const add = Array.from(selected).filter(r => !isCovered(r)).sort();
      return add.filter(r => {
        const n = norm(r);
        return !add.some(o => o !== r && n.startsWith(norm(o) + "/"));
      });
    };
    const syncPreview = () => {
      if (!tab.cm) return;
      const keep = computeAdditions();
      let text = baseText;
      if (keep.length) {
        text = text.replace(/\s+$/, "");
        text += (text ? "\n" : "") + keep.join("\n") + "\n";
      }
      tab.cm.setValue(text);
    };
    await renderGiTree(tree, ROOT, 0, selected, existingRules, syncPreview);
    const res = await modal;
    if (!res) {                                     // 取消：还原打开弹窗前的 .gitignore 内容
      if (tab.cm) {
        tab.cm.setValue(baseText);
        if (tab.original === baseText) {
          tab.dirty = false;
          if (tab.el) tab.el.classList.remove("dirty");
        }
      }
      return;
    }
    const keep = computeAdditions();
    if (!selected.size) { toast("未选择任何文件/文件夹", "warn"); return; }
    // 规则已在预览阶段写入编辑器，这里只走标准保存流程（弹「确认保存修改」，落盘并刷新忽略状态）
    await saveTab(tab);
    // 新增规则若命中了「已提交到仓库」的文件，自动移出索引（本地保留）：
    // 否则 .gitignore 对已跟踪文件不生效，GitHub 上也不会消失
    if (keep.length && !tab.dirty) await untrackIgnoredFiles(tab, keep);
  }
  async function renderGiTree(container, path, depth, selected, existingRules, onChange) {
    try {
      const d = await apiFiles(path, true);
      const items = (d.items || [])
        .filter(it => !(path === ROOT && it.name === ".gitignore"))
        .sort((a, b) => (b.is_dir - a.is_dir) || a.name.localeCompare(b.name, "zh"));
      container.textContent = "";
      if (!items.length) { container.innerHTML = '<div class="gi-empty">空文件夹</div>'; return; }
      for (const it of items) {
        const rel = path === ROOT ? it.name : path.substring(ROOT.length + 1) + "/" + it.name;
        const rule = it.is_dir ? rel + "/" : rel;
        const row = document.createElement("div");
        row.className = "gi-row";
        row.style.paddingLeft = (8 + depth * 18) + "px";
        row.dataset.rel = rule;
        row.dataset.isdir = it.is_dir ? "1" : "0";

        const twist = document.createElement("span");
        twist.className = "gi-tw";
        if (it.is_dir) {
          twist.innerHTML = '<i class="bi bi-chevron-right"></i>';
        }
        row.appendChild(twist);

        const cb = document.createElement("input");
        cb.type = "checkbox";
        row.appendChild(cb);

        const nm = document.createElement("span");
        nm.className = "gi-name";
        nm.textContent = it.name;
        row.appendChild(nm);

        // 已存在于 .gitignore 的规则自动勾选；不计入待插入集合，避免重复写入
        if (existingRules && existingRules.some(r => giRuleMatches(r, rel, it.name))) {
          cb.checked = true;
          const hint = document.createElement("span");
          hint.className = "gi-hint";
          hint.textContent = "已在文件中";
          row.appendChild(hint);
        }

        const update = () => {
          if (cb.checked) selected.add(rule); else selected.delete(rule);
          if (onChange) onChange();                  // 实时写入 .gitignore 预览
        };
        cb.addEventListener("change", (e) => { e.stopPropagation(); update(); });
        row.addEventListener("click", (e) => {
          if (e.target === cb || e.target.closest("input")) return;
          if (!it.is_dir) { cb.checked = !cb.checked; update(); return; }
          let body = row._body;
          if (!body) {
            body = document.createElement("div");
            body.style.display = "none";
            row._body = body;
            row.after(body);
            renderGiTree(body, path + "/" + it.name, depth + 1, selected, existingRules, onChange);
          }
          const open = body.style.display === "none";
          body.style.display = open ? "" : "none";
          const twi = twist.querySelector("i");
          if (twi) twi.className = "bi " + (open ? "bi-chevron-down" : "bi-chevron-right");
        });
        container.appendChild(row);
      }
    } catch (e) {
      container.innerHTML = '<div class="gi-empty">加载失败：' + esc(e.message || e) + "</div>";
    }
  }
  function insertAtCursor(cm, text) {
    if (!cm) return;
    const doc = cm.getDoc();
    const cursor = doc.getCursor();
    doc.replaceRange(text, cursor);
    cm.focus();
  }
  function renderMdPreview(tab) {
    if (!tab.mdPreview || !tab.cm) return;
    tab.mdPreview.innerHTML = renderMarkdown(tab.cm.getValue());
  }
  // 根相对路径（/xxx）在 HTML 预览里怎么解析：
  //   1) 页面所在目录下确实存在同名条目 → 按“站点根 = 页面所在目录”解析（静态站常见约定）
  //   2) 否则保持站点根语义（例如 Flask 项目里的 /static/... 由应用根提供，
  //      若一律改写成 /api/raw/<页面目录>/... 会让所有样式与脚本 404、预览变成裸页面）
  const _previewRootCache = new Map();          // "dir\u0001seg" -> Promise<boolean>
  function previewUseDirAsRoot(dir, seg) {
    const key = dir + "\u0001" + seg;
    if (!_previewRootCache.has(key)) {
      _previewRootCache.set(key,
        fetch("/api/files?path=" + encodeURIComponent(dir))
          .then(r => r.json())
          .then(d => !d.error && (d.items || []).some(x => x.name === seg))
          .catch(() => false));
    }
    return _previewRootCache.get(key);
  }

  // 组装 HTML 预览文档：注入 <base> 指向 raw 服务（相对路径按页面目录解析）；
  // useDir=true 时再把根相对路径 /xxx 也按页面目录改写
  function buildHtmlPreviewDoc(tab, useDir) {
    let src = tab.cm.getValue();
    const dir = tab.path.slice(0, tab.path.lastIndexOf("/")) || "/";
    const base = rawFileUrl(dir) + "/";
    if (useDir) {
      src = src.replace(/(\s(?:href|src|action|poster)\s*=\s*)(["'])\/(?!\/)([^"']*)\2/gi,
        (m, pre, q, rest) => pre + q + base + rest + q);
    }
    const baseTag = '<base href="' + base + '">';
    if (/<head[^>]*>/i.test(src)) src = src.replace(/<head[^>]*>/i, (m) => m + "\n" + baseTag);
    else src = baseTag + src;
    return src;
  }
  function renderHtmlPreview(tab) {
    if (!tab.mdFrame || !tab.cm) return;
    const src = tab.cm.getValue();
    const dir = tab.path.slice(0, tab.path.lastIndexOf("/")) || "/";
    const m = src.match(/(?:\s(?:href|src|action|poster)\s*=\s*)(["'])\/(?!\/)([^"'?#]*)/i);
    const seg = m ? m[2].split("/")[0] : "";
    const seq = (tab._hpSeq = (tab._hpSeq || 0) + 1);
    const paint = (useDir) => {
      if (seq !== tab._hpSeq || !tab.mdFrame) return;   // 期间已重新刷新 / 标签已关闭
      tab.mdFrame.srcdoc = buildHtmlPreviewDoc(tab, useDir);
    };
    if (!seg) { paint(true); return; }
    previewUseDirAsRoot(dir, seg).then(paint, () => paint(true));
  }
  function renderPreviewNow(tab) {
    if (tab.mdFrame) renderHtmlPreview(tab);
    else if (tab.mdPreview) renderMdPreview(tab);
  }
  function schedulePreviewUpdate(tab) {
    clearTimeout(tab._mdT);
    tab._mdT = setTimeout(() => renderPreviewNow(tab), tab.mdFrame ? 400 : 250);
  }
  function setMdMode(tab, mode) {
    if (!tab.mdWrap) return;
    tab.mdMode = mode;
    tab.mdWrap.classList.remove("mode-edit", "mode-split", "mode-preview");
    tab.mdWrap.classList.add("mode-" + mode);
    tab.mdWrap.querySelectorAll(".md-toolbar button").forEach(b => b.classList.toggle("active", b.dataset.m === mode));
    if (mode !== "edit") renderPreviewNow(tab);
    scheduleRefresh(tab);   // 面板显隐变化后重绘，避免编辑器尺寸错位
  }
  // 菜单 / 快捷键入口：只作用于当前活动的可预览标签
  function mdSetMode(mode) {
    if (!active || !active.mdWrap) { toast("当前标签不支持预览（仅 Markdown / HTML）", "warn"); return; }
    setMdMode(active, mode);
  }
  function mdTogglePreview() {
    if (!active || !active.mdWrap) { toast("当前标签不支持预览（仅 Markdown / HTML）", "warn"); return; }
    setMdMode(active, active.mdMode === "preview" ? "edit" : "preview");
  }

  /* ---------- 面包屑 / 状态栏 ---------- */
  /* 面包屑只显示「相对当前工作区的路径」：/home/xxx/项目/... 这类绝对路径前缀不再展示
     （对齐 VS Code / Trae 的观感）。命中最长的工作区根（主项目或附加项目）；
     工作区之外的绝对路径按原样分层；非路径的显示名（设置 / 定时任务 / 插件视图标题）只做纯文本。
     每一级都可点击：点开 = 列出「该级所在目录」的同级条目（见下方「面包屑下拉」）。 */
  function isAbsPath(p) { return /^\//.test(p) || /^[a-zA-Z]:[\\/]/.test(p); }
  function normPath(p) { return String(p == null ? "" : p).replace(/\\/g, "/").replace(/(.)\/+$/, "$1"); }
  /* 命中最长的工作区根（主项目 / 附加项目）；返回 "" 表示不在任何工作区内 */
  function wsRootOf(norm) {
    const roots = [ROOT].concat(typeof extraRoots !== "undefined" ? extraRoots : [])
      .filter(r => typeof r === "string" && r).map(normPath);
    let hit = "";
    roots.forEach(base => {
      const ok = norm === base || norm.startsWith(base === "/" ? "/" : base + "/");
      if (ok && base.length > hit.length) hit = base;
    });
    return hit;
  }
  function parentOf(p) {
    const s = normPath(p);
    const i = s.lastIndexOf("/");
    if (i < 0) return s;
    const head = s.slice(0, i);
    if (!head) return "/";
    return /^[a-zA-Z]:$/.test(head) ? head + "/" : head;
  }
  /* 面包屑层级：[{name, dir}]；dir 为该级的绝对路径（可点击开同级列表），非路径显示名为 ""（不可点） */
  function breadcrumbTrail(path) {
    const norm = normPath(path);
    if (!norm) return [];
    if (!isAbsPath(norm)) return [{ name: norm, dir: "" }];
    const hit = wsRootOf(norm);
    const rel = (hit ? norm.slice(hit.length) : norm).replace(/^\/+/, "");
    if (!rel) return hit ? [{ name: baseName(hit) || hit, dir: hit }] : [];   // 路径即工作区根本身
    let acc = hit === "/" ? "" : hit;
    return rel.split("/").filter(Boolean).map(n => {
      acc = acc ? acc + "/" + n : "/" + n;
      return { name: n, dir: acc };
    });
  }
  /* 下拉浮层标题用的短路径：项目名 / 子目录 / … */
  function shortDirLabel(p) {
    const norm = normPath(p);
    if (!norm) return "";
    const hit = wsRootOf(norm);
    if (!hit) return norm;
    const rel = norm.slice(hit.length).replace(/^\/+/, "");
    const rootName = baseName(hit) || hit;
    return rel ? rootName + " / " + rel.split("/").join(" / ") : rootName;
  }
  function renderBreadcrumbs(path) {
    const box = $("breadcrumbs");
    const trail = breadcrumbTrail(path);
    box.innerHTML = "";
    trail.forEach((t, i) => {
      const last = i === trail.length - 1;
      const el = document.createElement("span");
      el.className = "bc" + (last ? " cur" : "") + (t.dir ? " clickable" : "");
      el.textContent = t.name;
      if (t.dir) { el.dataset.dir = t.dir; el.title = t.dir; }   // 悬停看完整路径，点击列出同级
      box.appendChild(el);
      if (!last) {
        const sep = document.createElement("span");
        sep.className = "sep"; sep.textContent = "/";
        box.appendChild(sep);
      }
    });
    bcPopClose();                     // 面包屑重绘（切标签 / 关标签）时收起可能开着的下拉
    $("sbPath").textContent = baseName(path);
  }

  /* ---------- 面包屑下拉：点某一级 → 列出该级的同级条目（仿 VS Code / Trae 的面包屑选择器） ---------- */
  var bcPop = null;          // 浮层元素（懒创建）
  var bcPopAnchor = null;    // 当前高亮 / 定位用的面包屑节点
  var bcPopCur = null;       // 当前列出的目录：{dir, curPath}
  var bcPopHist = [];        // 钻入历史，供「← 返回上一级」用
  var bcPopRows = [];        // 当前可点条目（键盘上下移动用）
  var bcPopKb = -1;          // 键盘光标下标（-1 = 未选中）

  function bcPopEl() {
    if (bcPop) return bcPop;
    bcPop = document.createElement("div");
    bcPop.className = "bc-pop";
    document.body.appendChild(bcPop);
    bcPop.addEventListener("click", (e) => {
      if (e.target.closest(".bc-pop-back")) { bcPopBack(); return; }
      const row = e.target.closest(".bc-pop-item");
      if (!row) return;
      if (row.dataset.isdir === "1") bcPopDrill(row.dataset.dir);   // 文件夹：钻进去看子项
      else { const p = row.dataset.dir; bcPopClose(); openFile(p, baseName(p)); }
    });
    // 点浮层以外 → 关闭；点其它面包屑层级时交给它自己的 click 处理，避免「关了又开」闪一下
    document.addEventListener("mousedown", (e) => {
      if (!bcPop.classList.contains("open")) return;
      if (bcPop.contains(e.target)) return;
      if (e.target.closest && e.target.closest("#breadcrumbs .bc.clickable")) return;
      bcPopClose();
    }, true);
    document.addEventListener("keydown", (e) => {
      if (!bcPop.classList.contains("open")) return;
      if (e.key === "Escape") { e.preventDefault(); bcPopClose(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); bcPopMove(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); bcPopMove(-1); }
      else if (e.key === "Enter" && bcPopKb >= 0) { e.preventDefault(); bcPopRows[bcPopKb].click(); }
    }, true);
    window.addEventListener("resize", bcPopClose);
    return bcPop;
  }
  function bcPopClose() {
    if (bcPop) bcPop.classList.remove("open");
    if (bcPopAnchor) bcPopAnchor.classList.remove("sel");
    bcPopAnchor = null; bcPopCur = null; bcPopHist = []; bcPopRows = []; bcPopKb = -1;
  }
  function bcPopMove(step) {
    if (!bcPopRows.length) return;
    bcPopKb = bcPopKb < 0 ? (step > 0 ? 0 : bcPopRows.length - 1)
                          : Math.max(0, Math.min(bcPopRows.length - 1, bcPopKb + step));
    bcPopRows.forEach((r, i) => r.classList.toggle("kb", i === bcPopKb));
    const r = bcPopRows[bcPopKb];
    if (r && r.scrollIntoView) r.scrollIntoView({ block: "nearest" });
  }
  /* 贴着触发它的那一级下方显示，右边 / 下边放不下就自动收进来 */
  function bcPopPlace() {
    if (!bcPop || !bcPop.classList.contains("open")) return;
    const el = bcPop;
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    el.style.maxWidth = (vw - 16) + "px";
    const a = bcPopAnchor || $("breadcrumbs");
    const r = a ? a.getBoundingClientRect() : { left: 8, top: 40, bottom: 60 };
    const w = el.offsetWidth, h = el.offsetHeight;
    const left = Math.max(6, Math.min(r.left, vw - w - 6));
    let top = r.bottom + 2;
    if (top + h > vh - 6) top = Math.max(6, r.top - h - 2);
    el.style.left = left + "px";
    el.style.top = top + "px";
  }
  /* 列出 dir 的条目；curPath 命中哪条就标成「当前」（点击的那一级 / 正在编辑的文件） */
  async function bcPopList(dir, curPath) {
    const el = bcPopEl();
    bcPopCur = { dir: dir, curPath: curPath || "" };
    el.classList.add("open");
    el.innerHTML =
      '<div class="bc-pop-head">' +
        '<button class="bc-pop-back" title="返回上一级"' + (bcPopHist.length ? "" : " hidden") + '><i class="bi bi-arrow-left"></i></button>' +
        '<span class="bc-pop-path"></span>' +
      '</div>' +
      '<div class="bc-pop-body"><div class="bc-pop-empty">加载中…</div></div>';
    el.querySelector(".bc-pop-path").textContent = shortDirLabel(dir) || dir;
    bcPopRows = []; bcPopKb = -1;
    bcPopPlace();
    let items = [];
    try {
      const d = await apiFiles(dir, showHidden);
      items = (d.items || [])
        .filter(it => showAllFiles || !TREE_IGNORE.has(it.name))   // 与资源管理器一致：隐藏依赖目录
        .sort((a, b) => (b.is_dir - a.is_dir) || a.name.localeCompare(b.name, "zh"));
    } catch (e) {
      const b = el.querySelector(".bc-pop-body");
      if (b) b.innerHTML = '<div class="bc-pop-empty">无法读取该目录</div>';
      bcPopPlace();
      return;
    }
    if (!bcPop || !bcPop.classList.contains("open") || bcPopCur.dir !== dir) return;   // 期间已关闭 / 已换目录
    const body = el.querySelector(".bc-pop-body");
    body.innerHTML = "";
    if (!items.length) body.innerHTML = '<div class="bc-pop-empty">这个文件夹是空的</div>';
    items.forEach(it => {
      // /api/files 的 path 可能是「相对当前目录」的，统一换算成绝对路径（与主资源管理器一致）
      const abs = it.abs_path || (isAbsPath(it.path) ? it.path : (dir === "/" ? "/" + it.name : dir + "/" + it.name));
      const row = document.createElement("div");
      row.className = "bc-pop-item" + (abs === curPath ? " cur" : "");
      row.dataset.dir = abs;
      row.dataset.isdir = it.is_dir ? "1" : "0";
      row.innerHTML = '<span class="ic">' + iconFor(it.name, !!it.is_dir) + '</span><span class="nm"></span>';
      row.querySelector(".nm").textContent = it.name;   // textContent：文件名里的 & < 等原样显示
      body.appendChild(row);
      bcPopRows.push(row);
    });
    bcPopPlace();
  }
  function bcPopOpen(crumbEl) {
    const dir = crumbEl && crumbEl.dataset ? crumbEl.dataset.dir : "";
    if (!dir) return;
    if (bcPopAnchor && bcPopAnchor !== crumbEl) bcPopAnchor.classList.remove("sel");
    bcPopAnchor = crumbEl;
    crumbEl.classList.add("sel");
    bcPopHist = [];
    bcPopList(parentOf(dir), dir);     // 同级 = 所在目录的条目，且把点击的这一级标成当前
  }
  function bcPopDrill(dir) {
    if (bcPopCur) bcPopHist.push(bcPopCur);
    bcPopList(dir, "");                // 钻进文件夹：列它的子项
  }
  function bcPopBack() {
    const prev = bcPopHist.pop();
    if (!prev) { bcPopClose(); return; }
    bcPopList(prev.dir, prev.curPath);
  }
  // 面包屑点击（委托到 document：不依赖脚本初始化时机）
  document.addEventListener("click", (e) => {
    if (!e.target || !e.target.closest) return;
    const bc = e.target.closest("#breadcrumbs .bc.clickable");
    if (!bc) return;
    if (bc.classList.contains("sel")) { bcPopClose(); return; }   // 再点同一级 → 收起
    bcPopOpen(bc);
  });
  function updateStatus() {
    const posEl = $("sbPos"), langEl = $("sbLang");
    if (!active || !active.cm) {
      if (posEl && posEl.textContent !== "行 1, 列 1") posEl.textContent = "行 1, 列 1";
      if (langEl && langEl.textContent !== "纯文本") langEl.textContent = "纯文本";
      return;
    }
    const c = active.cm.getCursor();
    const posTxt = "行 " + (c.line + 1) + ", 列 " + (c.ch + 1);
    const ext = getExt(active.name);
    const names = { js: "JavaScript", py: "Python", html: "HTML", htm: "HTML", css: "CSS", scss: "SCSS", json: "JSON", md: "Markdown", xml: "XML", c: "C", cpp: "C/C++", h: "C/C++", java: "Java", go: "Go", rs: "Rust", php: "PHP", rb: "Ruby", sh: "Shell", yml: "YAML", sql: "SQL", lua: "Lua" };
    // 插件内容文档（IDE.editors.open 的 content 模式）自带语言标签，优先显示
    const langTxt = active.langLabel || names[ext] || (ext ? ext.toUpperCase() : "纯文本");
    // 只在文本真的变化时才写 DOM（切标签时两个标签的「行 1, 列 1」等经常相同）
    if (posEl && posEl.textContent !== posTxt) posEl.textContent = posTxt;
    if (langEl && langEl.textContent !== langTxt) langEl.textContent = langTxt;
  }
  function refreshTreeDirty() {
    // 没有任何脏标签时只需一次查询确认树上也没有残留 dirty 标记，干净工作区不再遍历整棵树
    const dirtyPaths = new Set();
    tabs.forEach(t => { if (t && t.dirty && t.path) dirtyPaths.add(t.path); });
    if (!dirtyPaths.size && !document.querySelector(".tree-row.dirty")) return;
    document.querySelectorAll(".tree-row").forEach(r => {
      const want = dirtyPaths.has(r.dataset.path);
      if (r.classList.contains("dirty") !== want) r.classList.toggle("dirty", want);
    });
  }
