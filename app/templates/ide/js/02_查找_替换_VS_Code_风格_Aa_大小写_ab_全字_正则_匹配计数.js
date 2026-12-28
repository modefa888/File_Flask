  /* ==================================================================
     查找 / 替换（VS Code 风格：Aa 大小写、ab 全字、.* 正则、匹配计数、
     上一个/下一个、可展开替换行、单个替换/全部替换）
     ================================================================== */
  const FF_MAX_MATCHES = 20000;      // 单次最多统计的匹配数，避免超大文件卡顿
  const FIND = {
    open: false, expanded: false,
    caseSensitive: false, wholeWord: false, regex: false,
    inSelection: false, selRange: null,        // 在选定内容中查找
    matches: [], index: -1, marks: [], curMark: null, timer: null, suspend: false,
  };

  const ffWrap = document.createElement("div");
  ffWrap.className = "ff-widget";
  ffWrap.innerHTML =
    '<button class="ff-expand" id="ffExpand" title="展开替换 (Ctrl+H)"><i class="bi bi-chevron-right"></i></button>' +
    '<div class="ff-row">' +
      '<input class="ff-input" id="ffFind" placeholder="查找" spellcheck="false" autocomplete="off">' +
      '<button class="ff-opt" data-opt="case" title="区分大小写 (Alt+C)">Aa</button>' +
      '<button class="ff-opt" data-opt="word" title="全字匹配 (Alt+W)">ab</button>' +
      '<button class="ff-opt" data-opt="regex" title="使用正则表达式 (Alt+R)">.*</button>' +
      '<button class="ff-opt" id="ffInSel" title="在选定内容中查找 (Alt+L)"><i class="bi bi-bounding-box"></i></button>' +
      '<span class="ff-count" id="ffCount"></span>' +
      '<button class="ff-nav" id="ffPrev" title="上一个 (Shift+Enter)">↑</button>' +
      '<button class="ff-nav" id="ffNext" title="下一个 (Enter)">↓</button>' +
      '<button class="ff-close" id="ffClose" title="关闭 (Esc)">×</button>' +
    '</div>' +
    '<div class="ff-row ff-replace-row">' +
      '<input class="ff-input" id="ffReplace" placeholder="替换" spellcheck="false" autocomplete="off">' +
      '<button class="ff-btn" id="ffReplaceOne" title="替换当前项">替换</button>' +
      '<button class="ff-btn" id="ffReplaceAll" title="全部替换">全部替换</button>' +
    '</div>';
  edGroups.appendChild(ffWrap);   // 初始挂点；打开查找时会被移入激活标签（见 ffOpen）

  const ffFind = $("ffFind"), ffReplace = $("ffReplace"), ffCount = $("ffCount");

  function ffEscape(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }

  // 生成查询：字符串 → 正则；正则模式直接用用户输入（非法时返回 "invalid"）
  function ffQuery() {
    const src = ffFind.value;
    if (!src) return null;
    if (FIND.regex) {
      try { return new RegExp(src, FIND.caseSensitive ? "g" : "gi"); } catch (_) { return "invalid"; }
    }
    let body = ffEscape(src);
    if (FIND.wholeWord) body = "\\b" + body + "\\b";
    try { return new RegExp(body, FIND.caseSensitive ? "g" : "gi"); } catch (_) { return "invalid"; }
  }

  function ffClearMarks() {
    FIND.marks.forEach(m => { try { m.clear(); } catch (_) {} });
    FIND.marks = [];
    if (FIND.curMark) { try { FIND.curMark.clear(); } catch (_) {} FIND.curMark = null; }
  }

  function ffSetCount(text, noMatch) {
    ffCount.textContent = text || "";
    ffFind.classList.toggle("no-match", !!noMatch);
  }

  // 当前光标之后（含）的第一个匹配，与 VS Code 行为一致
  function ffNearestIndex() {
    const cm = active && active.cm;
    if (!cm || !FIND.matches.length) return -1;
    const pos = cm.getCursor("start");
    for (let i = 0; i < FIND.matches.length; i++) {
      const f = FIND.matches[i].from;
      if (f.line > pos.line || (f.line === pos.line && f.ch >= pos.ch)) return i;
    }
    return 0;
  }

  function ffFocusCurrent(scroll) {
    const cm = active && active.cm;
    if (!cm || FIND.index < 0 || !FIND.matches.length) return;
    if (FIND.curMark) { try { FIND.curMark.clear(); } catch (_) {} FIND.curMark = null; }
    const m = FIND.matches[FIND.index];
    FIND.curMark = cm.markText(m.from, m.to, { className: "cm-find-cur" });
    ffSetCount("第 " + (FIND.index + 1) + " 项，共 " + FIND.matches.length + (FIND.capped ? "+" : "") + " 项", false);
    if (scroll !== false) {
      cm.setSelection(m.from, m.to, { scroll: false });
      cm.scrollIntoView({ from: m.from, to: m.to }, 80);
      scrollLineToComfort(cm, m.from.line);     // 匹配行停在视口偏上位置，上方保留上下文
    }
    $("ffPrev").classList.toggle("disabled", FIND.matches.length < 2);
    $("ffNext").classList.toggle("disabled", FIND.matches.length < 2);
  }

  // 全量搜索 + 高亮 + 计数（keep=true 时尽量保持当前项）
  function ffRender(keep) {
    const cm = active && active.cm;
    const prevFrom = (keep && FIND.index >= 0 && FIND.matches[FIND.index]) ? FIND.matches[FIND.index].from : null;
    ffClearMarks();
    FIND.matches = []; FIND.capped = false;
    if (!cm) { ffSetCount(""); return; }
    const q = ffQuery();
    if (!q) { FIND.index = -1; ffSetCount(""); return; }
    if (q === "invalid") { FIND.index = -1; ffSetCount("正则无效", true); return; }
    // 限定在选定区域内查找时，只扫描该范围
    const scope = (FIND.inSelection && FIND.selRange) ? FIND.selRange : null;
    const cur = cm.getSearchCursor(q, scope ? scope.from : { line: 0, ch: 0 });
    while (cur.findNext()) {
      const from = cur.from(), to = cur.to();
      if (scope && (from.line > scope.to.line || (from.line === scope.to.line && from.ch > scope.to.ch))) break;
      if (from.line === to.line && from.ch === to.ch) continue;   // 跳过空匹配
      FIND.matches.push({ from, to });
      FIND.marks.push(cm.markText(from, to, { className: "cm-find-hl" }));
      if (FIND.matches.length >= FF_MAX_MATCHES) { FIND.capped = true; break; }
    }
    if (!FIND.matches.length) { FIND.index = -1; ffSetCount("无结果", true); $("ffPrev").classList.add("disabled"); $("ffNext").classList.add("disabled"); return; }
    if (prevFrom) {
      let i = FIND.matches.findIndex(m => m.from.line === prevFrom.line && m.from.ch === prevFrom.ch);
      FIND.index = i >= 0 ? i : ffNearestIndex();
    } else {
      FIND.index = ffNearestIndex();
    }
    ffFocusCurrent(true);
  }

  function ffDebounced() {
    clearTimeout(FIND.timer);
    FIND.timer = setTimeout(() => { if (FIND.open) ffRender(true); }, 140);
  }

  function ffNext(dir) {
    if (!FIND.open) { ffOpen(false); return; }
    if (!FIND.matches.length) { ffRender(false); if (!FIND.matches.length) return; }
    FIND.index = (FIND.index + dir + FIND.matches.length) % FIND.matches.length;
    ffFocusCurrent(true);
  }

  function ffReplacementFor(text) {
    const rep = ffReplace.value;
    if (!FIND.regex) return rep;
    try { return text.replace(new RegExp(ffFind.value, FIND.caseSensitive ? "" : "i"), rep); }
    catch (_) { return rep; }
  }

  function ffDoReplaceOne() {
    const cm = active && active.cm;
    if (!cm) return;
    if (!FIND.matches.length || FIND.index < 0) { ffRender(false); if (FIND.index < 0) return; }
    const m = FIND.matches[FIND.index];
    const rep = ffReplacementFor(cm.getRange(m.from, m.to));
    FIND.suspend = true;
    cm.replaceRange(rep, m.from, m.to, "ff-replace");
    FIND.suspend = false;
    cm.setCursor({ line: m.from.line, ch: m.from.ch + rep.length });
    ffRender(false);
  }

  function ffDoReplaceAll() {
    const cm = active && active.cm;
    if (!cm) return;
    ffRender(true);
    if (!FIND.matches.length) { toast("没有可替换的内容", "warn"); return; }
    const list = FIND.matches.slice();
    FIND.suspend = true;
    cm.operation(() => {
      for (let i = list.length - 1; i >= 0; i--) {
        const m = list[i];
        cm.replaceRange(ffReplacementFor(cm.getRange(m.from, m.to)), m.from, m.to, "ff-replace");
      }
    });
    FIND.suspend = false;
    toast("已替换 " + list.length + " 处", "ok");
    ffRender(false);
  }

  // 在选定内容中查找：把搜索范围限制在当前选中的文本区间内
  function ffToggleInSelection() {
    const cm = active && active.cm;
    if (!cm) { toast("请先打开一个文件", "warn"); return; }
    if (FIND.inSelection) {
      FIND.inSelection = false; FIND.selRange = null;
    } else {
      const sel = cm.listSelections()[0];
      const from = sel.from(), to = sel.to();
      if (from.line === to.line && from.ch === to.ch) { toast("请先在编辑器中选中一段文本", "warn"); return; }
      FIND.inSelection = true; FIND.selRange = { from, to };
    }
    $("ffInSel").classList.toggle("active", FIND.inSelection);
    $("ffInSel").title = FIND.inSelection ? "取消限定范围（当前仅搜索选中区域）(Alt+L)" : "在选定内容中查找 (Alt+L)";
    if (FIND.open) ffRender(false);
  }

  function ffExpand(on) {
    FIND.expanded = (on === undefined) ? !FIND.expanded : !!on;
    ffWrap.classList.toggle("expanded", FIND.expanded);
    if (FIND.expanded) ffReplace.focus();
  }

  function ffOpen(withReplace) {
    if (!active || !active.cm) { toast("请先打开一个文件", "warn"); return; }
    const sel = active.cm.getSelection();
    if (sel && sel.indexOf("\n") < 0 && sel.length < 200) ffFind.value = sel;   // 用选中文本作查询
    FIND.open = true;
    active.host.appendChild(ffWrap);   // 跟随激活标签所在分屏
    ffWrap.classList.add("show");
    ffExpand(!!withReplace);
    ffFind.focus(); ffFind.select();
    ffRender(false);
  }

  function ffClose() {
    FIND.open = false; FIND.index = -1;
    clearTimeout(FIND.timer);
    ffWrap.classList.remove("show");
    ffClearMarks();
    const cm = active && active.cm;
    if (cm) cm.focus();
  }

  // 事件绑定
  ffFind.addEventListener("input", ffDebounced);
  ffFind.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); ffNext(e.shiftKey ? -1 : 1); }
    else if (e.key === "Escape") { e.preventDefault(); ffClose(); }
    else if (e.altKey && e.key.toLowerCase() === "c") { e.preventDefault(); ffToggleOpt("case"); }
    else if (e.altKey && e.key.toLowerCase() === "w") { e.preventDefault(); ffToggleOpt("word"); }
    else if (e.altKey && e.key.toLowerCase() === "r") { e.preventDefault(); ffToggleOpt("regex"); }
    else if (e.altKey && e.key.toLowerCase() === "l") { e.preventDefault(); ffToggleInSelection(); }
  });
  ffReplace.addEventListener("input", ffDebounced);
  ffReplace.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); ffDoReplaceOne(); }
    else if (e.key === "Escape") { e.preventDefault(); ffClose(); }
  });
  const FF_OPT_KEY = { case: "caseSensitive", word: "wholeWord", regex: "regex" };
  function ffToggleOpt(name) {
    const key = FF_OPT_KEY[name] || name;
    FIND[key] = !FIND[key];
    document.querySelectorAll(".ff-opt[data-opt]").forEach(b => b.classList.toggle("active", !!FIND[FF_OPT_KEY[b.dataset.opt]]));
    ffFind.focus();
    ffRender(false);
  }
  document.querySelectorAll(".ff-opt[data-opt]").forEach(b => { b.onclick = () => ffToggleOpt(b.dataset.opt); });
  $("ffInSel").onclick = ffToggleInSelection;
  $("ffNext").onclick = () => ffNext(1);
  $("ffPrev").onclick = () => ffNext(-1);
  $("ffClose").onclick = ffClose;
  $("ffExpand").onclick = () => ffExpand();
  $("ffReplaceOne").onclick = ffDoReplaceOne;
  $("ffReplaceAll").onclick = ffDoReplaceAll;

  // 标签切换 / 文档变化时同步刷新
  function ffOnTabChange() {
    // 选区范围属于某个文档，切换标签后失效，自动关闭限定
    if (FIND.inSelection) {
      FIND.inSelection = false; FIND.selRange = null;
      $("ffInSel").classList.remove("active");
    }
    if (FIND.open) ffRender(false); else ffClearMarks();
  }
  function ffOnDocChange() { if (FIND.open && !FIND.suspend) ffDebounced(); }

  /* ---------- 保存（带二次确认 + 增删行数） ---------- */
  function computeLineDiff(a, b) {
    // 文件以换行结尾时 split 会产生一个“幽灵空行”，会让纯删除被统计成 +1/-1，先去掉
    const strip = (s) => (s.endsWith("\n") ? s.slice(0, -1) : s);
    const A = strip(a).split("\n"), B = strip(b).split("\n"), n = A.length, m = B.length;
    if ((n + 1) * (m + 1) > 6000000) return null;
    const W = m + 1, dp = new Int32Array((n + 1) * W);
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
      dp[i * W + j] = A[i] === B[j] ? dp[(i + 1) * W + j + 1] + 1 : Math.max(dp[(i + 1) * W + j], dp[i * W + j + 1]);
    let i = 0, j = 0, add = 0, del = 0;
    // 注意：两个分支都必须推进游标，否则遇到“改动行”会死循环（曾导致 Ctrl+S 卡死页面）
    while (i < n && j < m) {
      if (A[i] === B[j]) { i++; j++; }
      else if (dp[(i + 1) * W + j] >= dp[i * W + j + 1]) { del++; i++; }
      else { add++; j++; }
    }
    while (i < n) { del++; i++; } while (j < m) { add++; j++; }
    return { add, del };
  }
  function showSaveConfirm(tab) {
    return new Promise((resolve) => {
      const overlay = $("saveConfirm");
      const diff = computeLineDiff(tab.original, tab.cm.getValue());
      const stats = diff
        ? '<div class="confirm-stats"><span class="cs-add">+ ' + diff.add + ' 行新增</span><span class="cs-del">- ' + diff.del + ' 行删除</span></div><div class="confirm-sub">共 ' + (diff.add + diff.del) + ' 处改动</div>'
        : '<div class="confirm-sub">文件较大，无法精确统计改动行数，仍要保存吗？</div>';
      overlay.innerHTML = '<div class="confirm-modal"><div class="confirm-title"><i class="bi bi-exclamation-triangle"></i> 确认保存修改</div><div class="confirm-body">' + esc(tab.name) + stats + '</div><div class="confirm-actions"><button class="cancel" id="scCancel">取消</button><button class="ok" id="scOk"><i class="bi bi-check-lg"></i> 确认保存</button></div></div>';
      overlay.classList.add("show");
      $("scCancel").onclick = () => { overlay.classList.remove("show"); resolve(false); };
      $("scOk").onclick = () => { overlay.classList.remove("show"); resolve(true); };
    });
  }
  async function saveTab(tab) {
    if (tab && tab.isSheet) { await saveSheetTab(tab); return; }   // 表格视图：走表格保存接口
    if (!tab || !tab.cm) return;
    if (tab.diff) { toast("差异视图为只读，不能保存", "warn"); return; }
    if (!tab.dirty) { toast("没有改动", "warn"); return; }
    // 插件内容文档（IDE.editors.open 的 content 模式）：不走 /api/files/save，
    // 由插件自己的 onSave 钩子决定内容写到哪里（可能根本不落盘）。
    if (typeof tab.pluginSave === "function") {
      try { await tab.pluginSave(tab); } catch (e) { toast("保存失败：" + (e.message || e), "err"); }
      return;
    }
    if (!(await showSaveConfirm(tab))) return;
    try {
      const r = await fetch("/api/files/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: tab.path, content: tab.cm.getValue() }) });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      tab.original = tab.cm.getValue(); tab.dirty = false; tab.el.classList.remove("dirty");
      refreshTreeDirty(); toast("已保存：" + tab.name, "ok");
      // 协作过的文件：保存时已把「共享前版本」备份到 data/collab_backups/
      if (d.backup) toast("已备份共享前版本：" + d.backup.split("/").pop() + "（data/collab_backups/）", "ok");
      if (tab.path === ROOT + "/.gitignore") loadGitignoreRules();   // 保存 .gitignore → 文件树灰色状态实时刷新
    } catch (e) { toast("保存失败：" + (e.message || e), "err"); }
  }

  /* ---------- 资源管理器右键菜单（仿 VS Code：打开/侧边打开/打开方式/文件操作/复制路径） ---------- */
  let ctxTarget = null;
  let treeSel = null;              // 最近点击的树节点：F2 / Delete / Ctrl+Enter 等快捷键的目标
  let fileClip = null;             // 文件剪贴板：{ mode: "cut"|"copy", path, name }
  let compareBase = null;          // 比较基准文件：{ path, name }
  const relPathOf = (p) => (ROOT && p.startsWith(ROOT + "/")) ? p.slice(ROOT.length + 1) : p;

  // 在侧边（新的编辑组）打开当前文件
  async function openFileToSide(path, name) {
    if (groupIds().length >= MAX_GROUPS) { toast("最多拆分 " + MAX_GROUPS + " 个编辑器", "warn"); return; }
    const newGid = tabs.reduce((m, t) => Math.max(m, t.group), -1) + 1;
    registerSplit(curGroup, newGid, "right");
    await openFile(path, name, newGid);
  }
  // 在文件管理器（浏览页）里打开某个目录
  function revealInManager(dir) { window.open("/?path=" + encodeURIComponent(dir), "_blank", "noopener"); }
  // 粘贴：把剪切/复制过的条目移动或复制到目标目录
  async function pasteClip(destDir) {
    if (!fileClip) { toast("剪贴板为空，请先剪切或复制一个文件", "info"); return; }
    const clip = fileClip;
    try {
      const r = await fetch(clip.mode === "cut" ? "/api/move" : "/api/copy", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: clip.path, dest_dir: destDir }),
      });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      if (clip.mode === "cut") fileClip = null;
      toast((clip.mode === "cut" ? "已移动到：" : "已复制到：") + destDir, "ok");
      refreshTree(destDir);                       // 整树重建，源目录/目标目录都会刷新
    } catch (e) { toast("粘贴失败：" + (e.message || e), "err"); }
  }
  function showCtxMenu(x, y, path, name, isDir) {
    ctxTarget = { path, name, isDir };
    const destDir = isDir ? path : dirName(path);
    const items = [];
    if (isDir) {
      items.push({ label: "在此新建文件", act: () => ctxAction("newfile") });
      items.push({ label: "在此新建文件夹", act: () => ctxAction("newfolder") });
    } else {
      items.push({ label: "打开", sc: "Enter", act: () => ctxAction("open") });
      items.push({ label: "在侧边打开", sc: "Ctrl+Enter", act: () => ctxAction("open-side") });
    }
    items.push({ label: "打开方式…", sub: () => {
      const list = [];
      // 文件夹没有「编辑器打开」可言（点了只会报「不是文件」），只给目录类入口
      if (!isDir) {
        const isSheet = /\.(xlsx|xlsm|xltx|xltm|xls|et|ett|csv|tsv)$/i.test(name);
        list.push({ label: isSheet ? "表格查看 / 编辑" : "编辑器打开", act: () => openFile(path, name) });
        if (/\.(csv|tsv)$/i.test(name)) {
          list.push({ label: "以文本编辑器打开", act: () => openFile(path, name, null, true) });
        }
        if (/\.(md|markdown|html|htm)$/i.test(name)) {
          list.push({ label: "渲染预览（Markdown / HTML）", act: async () => { await openFile(path, name); mdSetMode("preview"); } });
        }
      }
      // 文件夹浏览器（内置可视化浏览视图）：文件 → 打开所在目录，文件夹 → 打开它自己
      if (typeof openFolderManagerView === "function") {
        list.push({ label: "在文件夹浏览器中打开", act: () => openFolderManagerView(null, isDir ? path : destDir) });
      }
      // 调系统文件管理器只对目录有意义（文件是先开所在目录再选中）
      if (isDir) {
        list.push({ label: "在文件管理器中打开", act: () => revealInManager(destDir) });
      }
      return list;
    }});
    // 文件与文件夹都能加进 AI 对话：文件带内容，文件夹带目录结构（只列名称，不读内容）
    // 多选（Ctrl 点选 / Shift 范围选）时对整个选区生效——右键已选中项即批量操作，与 VS Code 一致
    const selItems = treeSelectedItems();
    items.push({
      label: selItems.length > 1
        ? "添加 " + selItems.length + " 项到 AI 对话"
        : (isDir ? "添加到 AI 对话（目录结构）" : "添加到 AI 对话"),
      act: () => selItems.length > 1
        ? aiAddManyFromTree(selItems)
        : aiAddFileFromTree(path, name, isDir),
    });
    if (!isDir) {
      // 以此文件建一个定时任务：自动推断解释器命令与工作目录，弹出新建悬浮框
      items.push({ label: "添加定时任务…", act: () => cronFromFile(path, name) });
      const isBase = !!(compareBase && compareBase.path === path);
      items.push({ divider: true });
      items.push({ label: isBase ? "已选为比较基准（点击取消）" : "选择以进行比较",
        act: () => ctxAction("compare-select") });
      if (compareBase && !isBase) {
        items.push({ label: "与「" + compareBase.name + "」比较", act: () => ctxAction("compare-with") });
      }
      items.push({ label: "打开时间线", act: () => ctxAction("timeline") });
    }
    items.push({ divider: true });
    if (typeof window.IDECollabSharePicker === "function") {
      // 批量分享共同编辑：弹出勾选框，根目录为该条目所在文件夹
      items.push({ label: "分享共同编辑…", icon: "bi-share",
        act: () => window.IDECollabSharePicker(isDir ? path : (path.slice(0, path.lastIndexOf("/")) || path)) });
    }
    if (!isDir) {
      items.push({ label: "剪切", sc: "Ctrl+X", act: () => ctxAction("cut") });
      items.push({ label: "复制", sc: "Ctrl+C", act: () => ctxAction("copy") });
    }
    items.push({ label: "粘贴", sc: "Ctrl+V", disabled: !fileClip, act: () => ctxAction("paste") });
    items.push({ divider: true });
    items.push({ label: "复制路径", sc: "Ctrl+Alt+C", act: () => copyText(path) });
    items.push({ label: "复制相对路径", sc: "Ctrl+Shift+Alt+C", act: () => copyText(relPathOf(path)) });
    items.push({ divider: true });
    items.push({ label: "编辑说明…", act: () => ctxAction("edit-hint") });
    items.push({ label: "重命名…", sc: "F2", act: () => ctxAction("rename") });
    items.push({ label: "属性", icon: "bi-info-circle", sc: "Alt+Enter", act: () => ctxAction("props") });
    items.push({ divider: true });
    const selCount = explorerPanel.querySelectorAll(".tree-row.selected").length;
    items.push({ label: selCount > 1 ? ("删除 " + selCount + " 项") : "删除", sc: "Delete", danger: true, act: () => ctxAction("delete") });
    renderDrop(items, null, "tree-ctx", { x, y });
  }
  /* 删除二次确认框里的「文件基础信息」区块：单文件拉 /api/properties 展示名称/类型/大小/修改时间，
     目录给出「将删除全部内容」提示，多选则列出清单（最多 8 条）。 */
  async function fileInfoHtml(targets) {
    if (targets.length > 1) {
      const lis = targets.slice(0, 8).map(t =>
        '<li class="di-li"><i class="bi ' + (t.isDir ? "bi-folder2" : "bi-file-earmark") + '"></i>' + esc(t.name) + "</li>").join("");
      return '<div class="del-info"><div class="di-sum">共 ' + targets.length + " 个项目将被删除：</div>" +
        '<ul class="di-list">' + lis + (targets.length > 8 ? '<li class="di-more">…还有 ' + (targets.length - 8) + " 项</li>" : "") + "</ul></div>";
    }
    const t = targets[0];
    let rows = '<tr><td class="di-k">名称</td><td class="di-v">' + esc(t.name) + "</td></tr>";
    try {
      const d = await (await fetch("/api/properties?path=" + encodeURIComponent(t.path) + (t.isDir ? "&light=1" : ""))).json();
      if (d && !d.error) {
        rows += '<tr><td class="di-k">类型</td><td class="di-v">' + (t.isDir ? "目录" : "文件" + (d.ext ? "（" + d.ext + "）" : "")) + "</td></tr>";
        if (t.isDir) rows += '<tr><td class="di-k">说明</td><td class="di-v">删除将包含其下全部内容</td></tr>';
        else rows += '<tr><td class="di-k">大小</td><td class="di-v">' + (d.size_str || "—") + "</td></tr>";
        rows += '<tr><td class="di-k">修改时间</td><td class="di-v">' + (d.modified || "—") + "</td></tr>";
      }
    } catch (_) {}
    return '<div class="del-info"><table class="di-tbl">' + rows + "</table></div>";
  }
  /* ---------- 属性（右键 → 属性 / Alt+Enter，仿 Windows 文件属性） ----------
     数据全部来自 /api/properties：基本（名称 / 类型 / 大小 / 占用磁盘）、位置（父目录 /
     相对路径 / 完整路径）、时间（修改 / 创建 / 访问）、权限与所有者，以及目录统计
     （子项数 / 递归文件数 / 最近改动 / 最大文件）或文件专属信息（图片宽高 / 行数 / MD5）。
     目录要递归统计可能耗时，所以先弹框再回填，用户中途关掉也不会报错。 */
  const propRow = (k, v) => (v === undefined || v === null || v === "")
    ? "" : '<tr><td class="di-k">' + esc(k) + '</td><td class="di-v">' + esc(String(v)) + "</td></tr>";
  function showFileProps(path, name, isDir) {
    const nm = name || baseName(path);
    // 连开两个属性框时，别让先发的请求回来后覆盖后一个框的内容
    const seq = String(Date.now()) + "_" + Math.random().toString(36).slice(2);
    // 先开框：表头几行立刻可见，其余等接口回来再回填
    uiModal({
      title: "属性 — " + nm,
      icon: "bi-info-circle",
      wide: true,
      hideCancel: true,
      okText: "关闭",
      html: '<div class="del-info" id="propBox" data-seq="' + seq + '"><table class="di-tbl">' +
        propRow("名称", nm) +
        propRow("类型", isDir ? "目录" : "文件") +
        propRow("完整路径", path) +
        '</table><div class="m-msg" id="propTip" style="margin-top:10px">正在读取' +
        (isDir ? "目录（需要递归统计大小，稍等）" : "文件") + "属性…</div></div>",
    });
    fetch("/api/properties?path=" + encodeURIComponent(path))
      .then(r => r.json())
      .then(d => {
        const box = document.getElementById("propBox");
        if (!box || box.dataset.seq !== seq) return;        // 弹框已关掉 / 已换成另一个
        if (!d || d.error) {
          const tip = document.getElementById("propTip");
          if (tip) tip.textContent = "读取失败：" + ((d && d.error) || "接口无响应");
          return;
        }
        const ex = d.extras || {};
        const rows = [
          propRow("名称", d.name || nm),
          propRow("类型", d.is_dir ? "目录"
            : "文件" + (d.ext ? "（" + d.ext.toUpperCase() + "）" : "")),
          propRow("MIME 类型", d.is_dir ? "" : d.mime_type),
          propRow("大小", d.size_str),
          // 稀疏文件 / 小文件对齐后，磁盘占用常与逻辑大小不同，两者都给出
          propRow(d.is_dir ? "" : "占用磁盘",
            (d.disk_size_str && d.disk_size && d.disk_size !== d.size) ? d.disk_size_str : ""),
          propRow("所在目录", d.parent),
          propRow("相对路径", relPathOf(d.path || path)),
          propRow("完整路径", d.path || path),
          propRow("权限", d.mode_str ? d.mode_str + (d.permissions ? "（" + d.permissions + "）" : "") : ""),
          propRow("所有者", d.owner ? d.owner + (d.group ? " · " + d.group : "") : ""),
          propRow("符号链接指向", d.is_symlink ? d.link_target : ""),
          propRow("修改时间", d.modified),
          // ctime 在 Linux 上是 inode 状态变更时间（chmod / 重命名都会刷新），不是创建时间
          propRow("状态变更时间", d.ctime),
          propRow("创建时间", d.created),
          propRow("访问时间", d.accessed),
          propRow("硬链接数", d.links),
          propRow("Inode", d.inode),
        ];
        if (d.is_dir) {
          rows.push(propRow("直接子项", (d.sub_dirs || 0) + " 个目录 / " + (d.sub_files || 0) + " 个文件"));
          rows.push(propRow("递归合计", (d.total_dirs || 0) + " 个目录 / " + (d.total_files || 0) + " 个文件"));
          rows.push(propRow("隐藏项", d.hidden ? d.hidden + " 个" : ""));
          rows.push(propRow("最近改动", d.newest));
          rows.push(propRow("最大文件", d.largest
            ? d.largest + (d.largest_size_str ? "（" + d.largest_size_str + "）" : "") : ""));
        } else {
          if (ex.image) {
            rows.push(propRow("图片尺寸",
              ex.image.width + " × " + ex.image.height + " px（" + ex.image.mode + "）"));
          }
          if (ex.text) rows.push(propRow("内容规模", ex.text.lines + " 行 · " + ex.text.chars + " 字符"));
          rows.push(propRow("MD5", ex.md5));
        }
        // 时间说明：mtime 早于 ctime 是正常现象（解压 / 复制保留 mtime，之后的 chmod、
        // 重命名、覆盖写只刷新 ctime），不解释一下容易被当成算错了
        let note = "";
        if (!d.created) {
          note += '<div class="di-note">当前系统不保存创建时间（Linux 的 st_ctime 是状态变更时间，' +
            "不是创建时间），故不显示该项。</div>";
        }
        if (d.ctime && d.modified && d.modified < d.ctime) {
          note += '<div class="di-note">修改时间早于状态变更时间是正常的：复制 / 解压会保留文件的' +
            "原修改时间，之后的 chmod、重命名、覆盖写等只刷新状态变更时间。</div>";
        }
        box.innerHTML = '<table class="di-tbl">' + rows.join("") + "</table>" + note;
      })
      .catch(e => {
        const tip = document.getElementById("propTip");
        if (tip) tip.textContent = "读取失败：" + (e.message || e);
      });
  }
  async function ctxAction(act) {
    if (!ctxTarget) return;
    const { path, name, isDir } = ctxTarget;
    if (act === "open") { openFile(path, name); return; }
    if (act === "open-side") { await openFileToSide(path, name); return; }
    if (act === "reveal") { revealInManager(isDir ? path : dirName(path)); return; }
    if (act === "cut" || act === "copy") {
      fileClip = { mode: act, path, name };
      toast((act === "cut" ? "已剪切：" : "已复制：") + name + "（右键目标文件夹 → 粘贴）", "ok");
      return;
    }
    if (act === "paste") { await pasteClip(isDir ? path : dirName(path)); return; }
    if (act === "compare-select") {
      if (compareBase && compareBase.path === path) { compareBase = null; toast("已取消比较基准", "info"); }
      else { compareBase = { path, name }; toast("已选择「" + name + "」为比较基准，右键另一个文件 → 与已选文件比较", "ok"); }
      return;
    }
    if (act === "compare-with") {
      if (!compareBase) { toast("请先用「选择以进行比较」选一个基准文件", "info"); return; }
      if (compareBase.path === path) { toast("请选择另一个文件进行比较", "warn"); return; }
      openCompareTab(compareBase.path, path);
      return;
    }
    if (act === "timeline") { await openFileTimeline(path, name); return; }
    if (act === "newfile" || act === "newfolder") {
      // 目标目录：对目录就是它自己，对文件是它所在目录（与 VS Code「在此新建」一致）
      const fd = isDir ? path : dirName(path);
      treeInlineCreate(fd, act === "newfolder");
      return;
    }
    if (act === "edit-hint") { await editFileHint(name); return; }
    if (act === "props") { await showFileProps(path, name, isDir); return; }
    if (act === "rename") {
      const nn = await uiPrompt("重命名", name, "输入新名称"); if (!nn || nn === name) return;
      fetch("/api/rename", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path, new_name: nn }) })
        .then(r => r.json()).then(d => { if (d.error) throw new Error(d.error); toast("已重命名", "ok"); refreshTree(dirName(path)); })
        .catch(e => toast("重命名失败：" + (e.message || e), "err"));
      return;
    }
    if (act === "delete") {
      // 多选时批量删除：选中多于一个 → 删除全部选中项；否则删除右键 / 当前项
      const selRows = [...explorerPanel.querySelectorAll(".tree-row.selected")];
      let targets = selRows.length > 1
        ? selRows.map(r => ({ path: r.dataset.path, name: r.dataset.name, isDir: r.dataset.isdir === "1" }))
        : [{ path, name, isDir }];
      // 若同时选中目录与其子项，只保留最上层路径，避免「父目录已移走 → 子项不存在」的多余报错
      const dirPaths = targets.filter(t => t.isDir).map(t => t.path);
      targets = targets.filter(t => !dirPaths.some(dp => t.path !== dp && t.path.startsWith(dp + "/")));
      const isBatch = targets.length > 1;
      const msg = isBatch
        ? "确定删除选中的 " + targets.length + " 个项目吗？此操作不可撤销。"
        : "确定删除 " + name + " ？此操作不可撤销。";
      const infoHtml = await fileInfoHtml(targets);
      if (!(await uiModal({ title: isBatch ? "批量删除确认" : "删除确认", icon: "bi-exclamation-triangle",
        html: '<div class="m-msg">' + esc(msg) + "</div>" + infoHtml, okText: "删除", danger: true }))) return;
      // 请求期间先关掉后台自动刷新的整树重建，保证下面捕获的行引用不会被中途换掉
      holdTreeRefresh(6000);
      // 删除进行中：在树行图标处显示旋转图标，文件真实删除后随行一起消失
      const rows = targets.map(t => {
        const row = document.querySelector('.tree-row[data-path="' + t.path.replace(/"/g, '\\"') + '"]');
        const ic = row ? row.querySelector(".ic") : null;
        if (ic) {
          ic._origHtml = ic.innerHTML;
          ic.innerHTML = '<i class="bi bi-arrow-clockwise tree-delete-spin"></i>';
          row.classList.add("tree-deleting");
        }
        return { row, ic };
      });
      fetch("/api/delete", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ paths: targets.map(t => t.path) }) })
        .then(r => r.json()).then(d => {
          if (d.error) throw new Error(d.error);
          // 本端已在 DOM 里精确移除了这些节点：让后台自动刷新跳过整树重建（仅更新签名基线），
          // 避免"删除成功 → 文件列表自己折叠/整树重绘"
          holdTreeRefresh(6000);
          const okCount = (d.deleted || []).length;
          if (d.errors && d.errors.length) {
            toast("已删除 " + okCount + " 项，" + d.errors.length + " 项失败：" + d.errors[0], "warn");
          } else {
            toast(isBatch ? ("已删除 " + okCount + " 项") : ("已删除：" + name), "ok");
          }
          // 直接从树里移除这些节点（目录连子容器），不重拉整棵树，避免展开状态/滚动位置抖动
          // 注意：带引号的属性选择器值不能套 CSS.escape（会把 . 转成 \. 导致匹配失败），直接拼接即可
          for (const { row } of rows) {
            if (!row) continue;
            const kids = row.nextElementSibling;
            if (kids && kids.classList.contains("tree-children")) kids.remove();
            row.remove();
          }
          loadGitStatus();                                    // 只刷新 Git 角标/更改列表，不动树
          targets.forEach(t => closeTabsForDeletedPath(t.path));   // 列表文件被删除时，自动关闭对应编辑标签
        })
        .catch(e => {
          // 删除失败：还原原图标和行状态
          for (const { row, ic } of rows) {
            if (ic) ic.innerHTML = ic._origHtml || "";
            if (row) row.classList.remove("tree-deleting");
          }
          toast("删除失败：" + (e.message || e), "err");
        });
    }
  }
  /* ---------- 资源管理器「空白处 / 项目根」右键菜单（仿 VS Code 工作区菜单） ----------
     与树节点菜单（showCtxMenu）共用 renderDrop 基建，但操作对象是整个文件夹：
     默认是工作区根目录；右键附加项目标题行时为目标项目，并可「从工作区移除」。 */
  // 在指定目录下新建文件 / 文件夹（空白区右键菜单 / 项目根标题行共用）：
  // 统一走树内联输入（仿 VS Code），不再弹模态框
  async function newEntryIn(dir, isDir) { return treeInlineCreate(dir, isDir); }
  function showTreeBgMenu(x, y, dir, wsRoot) {
    dir = dir || ROOT;
    if (!dir) return;
    const nm = baseName(dir) || dir;
    const items = [];
    items.push({ label: "新建文件…", icon: "bi-file-earmark-plus", act: () => newEntryIn(dir, false) });
    items.push({ label: "新建文件夹…", icon: "bi-folder-plus", act: () => newEntryIn(dir, true) });
    items.push({ divider: true });
    items.push({ label: "刷新", icon: "bi-arrow-clockwise", act: () => refreshTree() });
    // 展开 / 折叠合并为一个开关项：按当前是否有展开中的目录决定显示「全部折叠」还是「全部展开」，
    // 不论当时是哪种状态，点它总能切到另一种（与工具栏 sideTreeToggle 的图标/提示保持一致，见 syncTreeToggleBtn）
    {
      const anyOpen = treeHasOpenDirs();
      items.push({
        label: anyOpen ? "全部折叠" : "全部展开",
        icon: anyOpen ? "bi-arrows-collapse" : "bi-arrows-expand",
        act: () => (treeHasOpenDirs() ? treeCollapseAll() : treeExpandAll()),
      });
    }
    items.push({ divider: true });
    items.push({ label: "在集成终端中打开", icon: "bi-terminal", act: () => termOpenAt(dir) });
    items.push({ label: "在文件管理器中打开", icon: "bi-box-arrow-up-right", act: () => revealInManager(dir) });
    items.push({ divider: true });
    items.push({ label: "添加文件夹到工作区…", icon: "bi-folder-symlink", act: () => openFolderDialog({ mode: "add" }) });
    if (wsRoot) {
      items.push({ label: "将文件夹从工作区移除", icon: "bi-x-lg", danger: true, act: () => removeWorkspaceFolder(wsRoot) });
    }
    items.push({ divider: true });
    items.push({ label: "添加到 AI 对话（目录结构）", icon: "bi-chat-square-text", act: () => aiAddFileFromTree(dir, nm, true) });
    items.push({ label: "在文件夹中查找…", icon: "bi-search", sc: "Ctrl+Shift+F", act: () => openGrepSearch() });
    items.push({ divider: true });
    if (typeof window.IDECollabSharePicker === "function") {
      // 批量分享共同编辑：弹出勾选框，可勾选该文件夹下的文件/子文件夹
      items.push({ label: "分享共同编辑…", icon: "bi-share", act: () => window.IDECollabSharePicker(dir) });
    }
    items.push({ label: "粘贴", icon: "bi-clipboard", sc: "Ctrl+V", disabled: !fileClip, act: () => pasteClip(dir) });
    items.push({ divider: true });
    // 只留一个复制项：绝对路径（相对路径仍可用快捷键 Ctrl+Shift+Alt+C，不再占菜单位）
    items.push({ label: "复制路径", icon: "bi-link-45deg", sc: "Ctrl+Alt+C", act: () => copyText(dir) });
    renderDrop(items, null, "tree-bg-ctx", { x, y });
  }
  function closeTabSilent(tab) { tab.host.remove(); const i = tabs.indexOf(tab); if (i >= 0) tabs.splice(i, 1); renderTabsAll(); }

  // 文件 / 目录被删除后自动关闭对应标签页（含目录下所有子文件标签）。
  // 若被关闭的标签中有活动的，则激活同组剩余标签（行为与 closeTab 一致），避免留下空白编辑区。
  function closeTabsForDeletedPath(absPath) {
    absPath = canonPath(absPath);
    const hit = tabs.filter(t => t.path === absPath || t.path.startsWith(absPath + "/"));
    if (!hit.length) return;
    hit.forEach(t => { t.host.remove(); const i = tabs.indexOf(t); if (i >= 0) tabs.splice(i, 1); });
    renderTabsAll();
    const activeHit = hit.find(t => t === active || groupActive.get(t.group) === t);
    if (activeHit) {
      const g = activeHit.group;
      const rest = tabs.filter(t => t.group === g);
      const next = rest[rest.length - 1] || tabs[tabs.length - 1] || null;
      if (next) activate(next);
      else { active = null; groupActive.delete(g); curGroup = 0; $("breadcrumbs").innerHTML = ""; updateStatus(); ffClose(); }
    }
  }

  // AI 助手删除文件后（SSE result 事件的 changes 里 action=deleted），自动关闭对应标签页
  function aiCloseTabsForChanges(changes) {
    (changes || []).forEach(c => {
      if (!c || c.action !== "deleted" || !c.path) return;
      closeTabsForDeletedPath(ROOT + "/" + String(c.path).replace(/\\/g, "/"));
    });
  }

  // 编辑器右键「重命名…」：复用 /api/rename，同步更新标签、树与 Git 状态
  async function renameCurrentFile(path, name) {
    const nn = await uiPrompt("重命名", name, "输入新名称");
    if (!nn || nn === name) return;
    try {
      const r = await fetch("/api/rename", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path, new_name: nn }) });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      toast("已重命名：" + nn, "ok");
      const op = tabs.find(t => t.path === path);
      if (op) closeTabSilent(op);
      openFile(dirName(path) + "/" + nn, nn);
      refreshTree(dirName(path));
    } catch (e) { toast("重命名失败：" + (e.message || e), "err"); }
  }

  /* ---------- 标签拖拽：组内排序 / 跨组移动（分屏） ---------- */
  let dragTab = null;
  function clearDropHints() {
    document.querySelectorAll(".tab.drop-before, .tab.drop-after").forEach(el => el.classList.remove("drop-before", "drop-after"));
    groupBundles.forEach(b => b.el.classList.remove("drag-over"));
  }
  function setupTabDrag(el, tab) {
    el.draggable = true;
    el.addEventListener("dragstart", (e) => {
      dragTab = tab;
      e.dataTransfer.effectAllowed = "move";
      try { e.dataTransfer.setData("text/plain", tab.path || tab.name); } catch (_) {}
    });
    el.addEventListener("dragend", () => { dragTab = null; clearDropHints(); });
    el.addEventListener("dragover", (e) => {
      if (!dragTab || dragTab === tab) return;
      e.preventDefault(); e.dataTransfer.dropEffect = "move";
      const r = el.getBoundingClientRect();
      const after = e.clientX > r.left + r.width / 2;
      el.classList.toggle("drop-after", after);
      el.classList.toggle("drop-before", !after);
    });
    el.addEventListener("dragleave", () => el.classList.remove("drop-before", "drop-after"));
    el.addEventListener("drop", (e) => {
      if (!dragTab || dragTab === tab) return;
      e.preventDefault(); e.stopPropagation();
      const r = el.getBoundingClientRect();
      const after = e.clientX > r.left + r.width / 2;
      clearDropHints();
      const moved = dragTab; dragTab = null;
      const from = tabs.indexOf(moved);
      if (from < 0) return;
      tabs.splice(from, 1);
      moved.group = tab.group;
      tabs.splice(tabs.indexOf(tab) + (after ? 1 : 0), 0, moved);
      const b = groupBundles.get(moved.group);
      if (b && moved.host.parentElement !== b.wrap) b.wrap.appendChild(moved.host);
      renderTabsAll();
      activate(moved);
    });
  }
  function moveToGroup(tab, g) {
    if (!tab || tab.group === g) return;
    tab.group = g;
    const b = groupBundles.get(g);
    if (b) b.wrap.appendChild(tab.host);
    renderTabsAll();
    activate(tab);
  }
  function setupGroupDrop(zone, g) {
    zone.addEventListener("dragover", (e) => {
      if (!dragTab) return;
      e.preventDefault(); e.dataTransfer.dropEffect = "move";
      zone.classList.add("drag-over");
    });
    zone.addEventListener("dragleave", () => zone.classList.remove("drag-over"));
    zone.addEventListener("drop", (e) => {
      if (!dragTab) return;
      e.preventDefault();
      zone.classList.remove("drag-over");
      const t = dragTab; dragTab = null;
      moveToGroup(t, g);
    });
  }
  /* 拖拽落区与分屏宽度拖动已随组 DOM 动态创建（见 makeGroupDom / makeGroupSplitter） */
  /* 这里曾定义 function refreshTree(dirPath) 做「整树重置」，但它会静默覆盖
     00_preamble.js 里的同名实现（同一 IIFE 内后声明者生效），导致后台自动刷新时
     资源管理器整棵树被折叠。故删除：所有调用统一走 00_preamble 的保状态版本。 */
  // capture 阶段拦截：资源管理器树节点的 click 会 stopPropagation（冒泡阶段收不到），
  // 导致右键菜单点了别处也不消失；改在捕获阶段关闭即可覆盖所有点击。
  // 菜单自身 / 菜单栏的点击除外——它们各自的处理逻辑负责开合，避免误关破坏切换。
  document.addEventListener("click", (e) => {
    if (e.target.closest && (e.target.closest("#menuDrop") || e.target.closest("#menubar") || e.target.closest("#sshTile"))) return;
    $("ctxMenu").style.display = "none"; closeDrop();
  }, true);

  /* ---------- 自定义弹窗（Webview 下原生 prompt/confirm 不可用） ---------- */
  function uiModal(opts) {
    return new Promise((resolve) => {
      const ov = $("modalOverlay");
      const hasInput = opts.input !== undefined;
      ov.innerHTML =
        '<div class="ide-modal' + (opts.wide ? " wide" : "") + (opts.danger ? " danger" : "") + '">' +
          '<div class="m-title"><i class="bi ' + (opts.icon || "bi-info-circle") + '"></i><span>' + esc(opts.title || "") + "</span></div>" +
          '<div class="m-body">' + (opts.html || '<div class="m-msg">' + esc(opts.msg || "") + "</div>") +
          (hasInput ? '<input id="umInput" spellcheck="false" autocomplete="off">' : "") +
          "</div>" +
          '<div class="m-foot">' +
          (opts.hideCancel ? "" : '<button class="m-cancel" id="umCancel">' + (opts.cancelText || "取消") + "</button>") +
          '<button class="m-ok" id="umOk">' + (opts.okText || "确定") + "</button></div>" +
        "</div>";
      ov.classList.add("show");
      const openedAt = Date.now();
      const inp = $("umInput");
      if (inp) { inp.value = opts.input || ""; inp.placeholder = opts.placeholder || ""; }
      const close = (val) => { ov.classList.remove("show"); ov.innerHTML = ""; resolve(val); };
      $("umOk").onclick = () => close(inp ? inp.value.trim() : true);
      if (!opts.hideCancel) $("umCancel").onclick = () => close(inp ? null : false);
      /* 打开保护：触发弹窗的同一次点击 / 按键余波（冒泡或长按重复）不得把刚弹出的框立刻关掉。
         纯信息提示（hideCancel，如 uiAlert）点遮罩也不关闭，只能点「知道了」或按 Esc。 */
      ov.onmousedown = (e) => {
        if (opts.hideCancel) return;
        if (Date.now() - openedAt < 320) return;
        if (e.target === ov) close(inp ? null : false);
      };
      ov.onkeydown = (e) => {
        if (Date.now() - openedAt < 320) return;
        if (e.key === "Escape") { e.preventDefault(); close(inp ? null : false); }
        else if (e.key === "Enter") { e.preventDefault(); close(inp ? inp.value.trim() : true); }
      };
      setTimeout(() => {
        if (!ov.classList.contains("show")) return;
        const focusEl = inp || $("umOk");
        if (focusEl) focusEl.focus();
        if (inp) inp.select();
      }, 0);
    });
  }
  const uiPrompt = (title, value, placeholder) => uiModal({ title, icon: "bi-pencil-square", input: value || "", placeholder: placeholder || "", okText: "确定" });
  const uiConfirm = (title, msg, okText, danger) => uiModal({ title, icon: danger ? "bi-exclamation-triangle" : "bi-question-circle", msg, okText: okText || "确定", danger: !!danger });
  const uiAlert = (title, msg) => uiModal({ title, icon: "bi-info-circle", msg, hideCancel: true, okText: "知道了" });

  /* ---------- 帮助 → 关于 ----------
     按 IDE 实际具备的能力分组写，避免「关于」只有一句话时看不出这个页面能干什么。
     版本号来自后端 app/config.py 的 APP_VERSION（由 /ide 页面注入 window.__appVersion），
     取不到时回退占位值，避免显示 undefined。 */
  const IDE_VERSION = String(window.__appVersion || "1.0.0").replace(/^v/i, "");
  const ABOUT_GROUPS = [
    { icon: "bi-pencil-square", title: "编辑与浏览",
      items: "多标签 / 分屏、语法高亮、代码折叠、IntelliSense 自动补全、查找替换（正则 · 全字 · " +
             "区分大小写）、Markdown 三态预览、表格（xlsx / csv）编辑、图片 · 视频 · SQLite 直接查看" },
    { icon: "bi-terminal", title: "运行与终端",
      items: "F5 运行当前文件、Ctrl+F5 后台服务模式、输出日志实时推送、后台任务与历史日志、" +
             "运行环境探测与一键安装、多终端会话、终端 AI 助手、SSH 远程终端" },
    { icon: "bi-code-branch", title: "工程与协作",
      items: "Git 源代码管理（暂存 · 提交 · 差异 · 放弃改动）、实时协作编辑与版本对比、单文件分享、" +
             "文件时间线、后台改动自动刷新" },
    { icon: "bi-tools", title: "工具与扩展",
      items: "数据库连接（MySQL · PostgreSQL · SQLite · Redis · MongoDB）、HTTP 接口调试、" +
             "定时任务（cron）、进程资源管理器、文件夹管理器、插件系统（宿主 API 沙箱）" },
  ];
  function showAbout() {
    const groups = ABOUT_GROUPS.map((g) =>
      '<div class="ab-grp"><div class="ab-t"><i class="bi ' + g.icon + '"></i>' + esc(g.title) + "</div>" +
      '<div class="ab-d">' + esc(g.items) + "</div></div>").join("");
    uiModal({
      title: "关于",
      icon: "bi-info-circle",
      wide: true,
      hideCancel: true,
      okText: "知道了",
      html:
        '<div class="ab-head">' +
          '<div class="ab-logo"><i class="bi bi-code-slash"></i></div>' +
          '<div class="ab-name">在线项目 IDE<span class="ab-ver">v' + esc(IDE_VERSION) + "</span></div>" +
          '<div class="ab-sub">浏览器里的文件管理 + 代码编辑 + 运行调试工作台</div>' +
        "</div>" +
        '<div class="ab-grps">' + groups + "</div>" +
        '<div class="ab-foot">' +
          "安全与配置：命令安全策略 · 敏感字段传输加密 · .env 可视化编辑 · 通知（桌面 / 邮件）<br>" +
          "基于 CodeMirror 5 · xterm.js · Flask 构建　|　Ctrl+P 快速打开文件" +
        "</div>",
    });
  }

  /* 轻量二次确认悬浮框：贴着触发元素弹出（下方空间不足自动改上方）。
     点击弹窗外部 / Esc = 取消；返回 Promise<boolean>，用于 Git 面板等高频危险操作 */
  function uiConfirmPop(anchor, opts) {
    return new Promise((resolve) => {
      const old = document.getElementById("uiPopConfirm");
      if (old) old.remove();
      const pop = document.createElement("div");
      pop.className = "ui-pop-confirm" + (opts.danger ? " danger" : "") + (opts.wide ? " wide" : "");
      pop.id = "uiPopConfirm";
      pop.innerHTML =
        '<div class="upc-t"><i class="bi ' + (opts.danger ? "bi-exclamation-triangle" : "bi-question-circle") + '"></i><span>' + esc(opts.title || "确认操作") + '</span></div>' +
        '<div class="upc-m">' + esc(opts.msg || "") + '</div>' +
        // opts.html：调用方提供已转义的自定义内容（如待删除文件列表）
        (opts.html ? '<div class="upc-extra">' + opts.html + '</div>' : '') +
        '<div class="upc-f"><button class="upc-no">取消</button><button class="upc-ok"' + (opts.okDisabled ? " disabled" : "") + '>' + esc(opts.okText || "确定") + '</button></div>';
      document.body.appendChild(pop);
      const r = anchor.getBoundingClientRect();
      const pw = pop.offsetWidth, ph = pop.offsetHeight;
      let left, top;
      if (opts.at) {
        // 指定视口坐标锚点（例如从右键菜单旁弹出），同样做视口内收拢
        left = Math.max(6, Math.min(opts.at.left, window.innerWidth - pw - 8));
        top = Math.max(6, Math.min(opts.at.top, window.innerHeight - ph - 6));
      } else {
        left = Math.max(6, Math.min(r.left, window.innerWidth - pw - 8));
        top = r.bottom + 6;
        if (top + ph > window.innerHeight - 6) top = r.top - ph - 6;
      }
      pop.style.left = left + "px";
      pop.style.top = top + "px";
      const openedAt = Date.now();
      const done = (v) => {
        pop.remove();
        document.removeEventListener("mousedown", onDoc, true);
        document.removeEventListener("keydown", onKey, true);
        resolve(v);
      };
      // 打开保护：触发它的同一次点击余波不得立刻把刚弹出的确认框关掉
      const onDoc = (e) => {
        if (Date.now() - openedAt < 320) return;
        if (!pop.contains(e.target) && !anchor.contains(e.target)) done(false);
      };
      const onKey = (e) => {
        if (Date.now() - openedAt < 320) return;
        if (e.key === "Escape") done(false);
      };
      document.addEventListener("mousedown", onDoc, true);
      document.addEventListener("keydown", onKey, true);
      pop.querySelector(".upc-no").onclick = () => done(false);
      pop.querySelector(".upc-ok").onclick = () => { if (!opts.okDisabled) done(true); };
    });
  }
  // 导出给 IIFE 关闭后才加载的模块（48_ 音频 / 49_ 图片查看器）复用同一套二次确认悬浮框
  window.uiConfirmPop = uiConfirmPop;
  window.uiModal = uiModal;
  window.uiAlert = uiAlert;
  window.uiConfirm = uiConfirm;
  window.uiPrompt = uiPrompt;

  /* 全站接管原生 alert / confirm / prompt：统一改用自定义悬浮框，
     避免浏览器原生弹窗（带网站标题、系统按钮）破坏 IDE 视觉风格。
     返回值保持异步 Promise 语义，项目内调用点均已用 await / Promise.resolve 处理。 */
  window.alert = function (msg) {
    return uiAlert("提示", String(msg == null ? "" : msg));
  };
  window.confirm = function (msg) {
    return uiModal({ title: "确认操作", icon: "bi-question-circle", msg: String(msg == null ? "" : msg), okText: "确定" });
  };
  window.prompt = function (msg, value) {
    return uiModal({ title: "输入", icon: "bi-pencil-square", msg: String(msg == null ? "" : msg),
      input: value == null ? "" : String(value), okText: "确定" });
  };

  /* ---------- 菜单栏动作 ---------- */
  function cmCmd(name) {
    if (!active || !active.cm) { toast("请先打开一个文件", "warn"); return; }
    if (!CodeMirror.commands[name]) { toast("该命令当前不可用", "warn"); return; }
    active.cm.focus();
    active.cm.execCommand(name);
  }
  let fontPx = 13;
  function chFont(delta) {
    fontPx = delta === 0 ? 13 : Math.min(28, Math.max(10, fontPx + delta));
    document.querySelectorAll(".cm-host .CodeMirror").forEach(el => { el.style.fontSize = fontPx + "px"; });
    tabs.forEach(t => { if (t.cm) t.cm.refresh(); });
  }
  function toggleWrap() {
    if (!active || !active.cm) { toast("请先打开一个文件", "warn"); return; }
    const w = !active.cm.getOption("lineWrapping");
    active.cm.setOption("lineWrapping", w);
    toast(w ? "已开启自动换行" : "已关闭自动换行");
  }
  function selCurLine() {
    if (!active || !active.cm) return;
    const l = active.cm.getCursor().line;
    active.cm.setSelection({ line: l, ch: 0 }, { line: l, ch: active.cm.getLine(l).length });
    active.cm.focus();
  }

  /* ---------- 编辑增强：剪贴 / 行注释 / 行操作 / 大小写 / 行整理 ----------
     全部基于 CodeMirror 5 的 operation + replaceRange 实现，一次操作一次 Ctrl+Z 可撤销。 */
  function edCm() { return active && active.cm && !active.diff ? active.cm : null; }
  function edNeedCm() {
    const cm = edCm();
    if (!cm) { toast("请先打开一个可编辑的文件", "warn"); return null; }
    return cm;
  }
  // 选区覆盖的整行范围：选区结束正好落在下一行行首时，不计入那一整行
  function edLineRange(cm) {
    const a = cm.getCursor("from"), b = cm.getCursor("to");
    return { from: a.line, to: (b.line > a.line && b.ch === 0) ? b.line - 1 : b.line };
  }
  function edReplaceLines(cm, from, to, lines, selFrom, selTo) {
    cm.operation(() => {
      // 结束点取「最后一行行尾」而非「下一行行首」，避免吃掉行尾换行、把后续内容粘上来
      cm.replaceRange(lines.join("\n"),
        { line: from, ch: 0 },
        { line: to, ch: cm.getLine(to).length });
      if (selFrom != null) {
        const end = Math.min(selTo != null ? selTo : selFrom, cm.lineCount() - 1);
        cm.setSelection({ line: Math.min(selFrom, cm.lineCount() - 1), ch: 0 },
                        { line: end, ch: cm.getLine(end).length });
      }
    });
    cm.focus();
  }
  function edCut() {
    const cm = edNeedCm(); if (!cm) return;
    const r = edLineRange(cm), hadSel = cm.somethingSelected();
    const txt = hadSel ? cm.getSelection()
      : Array.from({ length: r.to - r.from + 1 }, (_, i) => cm.getLine(r.from + i)).join("\n");
    copyText(txt);
    if (hadSel) { cm.operation(() => { cm.replaceSelection(""); cm.focus(); }); }
    else edReplaceLines(cm, r.from, r.to, [""]);
    toast("已剪切" + (hadSel ? "选中内容" : "当前行"), "ok");
  }
  function edCopy() {
    const cm = edNeedCm(); if (!cm) return;
    const r = edLineRange(cm);
    const txt = cm.somethingSelected() ? cm.getSelection()
      : Array.from({ length: r.to - r.from + 1 }, (_, i) => cm.getLine(r.from + i)).join("\n");
    copyText(txt);
    toast("已复制" + (cm.somethingSelected() ? "选中内容" : "当前行"), "ok");
  }
  function edPaste() { if (edNeedCm()) pasteIntoEditor(active); }
  // 按文件类型选择注释符号：# / // / <!-- --> / /* */ / -- / REM
  function edCommentSpec() {
    const nm = String((active && active.name) || "").toLowerCase();
    const ext = nm.split(".").pop();
    if (["py", "sh", "bash", "zsh", "fish", "yml", "yaml", "toml", "ini", "conf",
         "properties", "rb", "pl", "r", "dockerfile", "makefile"].includes(ext) ||
        nm === "dockerfile" || nm === "makefile") return { line: "#" };
    if (["html", "htm", "xml", "svg", "vue", "svelte", "md", "markdown"].includes(ext))
      return { block: ["<!--", "-->"] };
    if (["css", "scss", "less", "sass"].includes(ext)) return { block: ["/*", "*/"] };
    if (["sql", "lua", "hs", "haskell", "ada"].includes(ext)) return { line: "--" };
    if (["bat", "cmd"].includes(ext)) return { line: "REM" };
    return { line: "//" };
  }
  function editToggleComment() {
    const cm = edNeedCm(); if (!cm) return;
    const spec = edCommentSpec(), isLine = !!spec.line, pre = spec.line || spec.block[0];
    const r = edLineRange(cm), lines = [];
    for (let i = r.from; i <= r.to; i++) lines.push(cm.getLine(i));
    const allCommented = lines.every(s => {
      const t = s.trim();
      if (!t) return true;
      if (isLine) return pre === "REM" ? /^rem\b/i.test(t) : t.startsWith(pre);
      return t.startsWith(spec.block[0]) && t.endsWith(spec.block[1]);
    });
    const out = lines.map(s => {
      if (!s.trim()) return s;
      const m = s.match(/^(\s*)(.*)$/), indent = m[1], body = m[2];
      if (allCommented) {
        if (isLine) {
          if (pre === "REM" && /^rem\b/i.test(body)) return indent + body.replace(/^rem\s?/i, "");
          if (body.startsWith(pre)) return indent + body.slice(pre.length).replace(/^ /, "");
        } else if (body.startsWith(spec.block[0]) && body.endsWith(spec.block[1])) {
          return indent + body.slice(spec.block[0].length, body.length - spec.block[1].length)
            .replace(/^ | $/g, "");
        }
        return s;
      }
      return isLine ? indent + pre + " " + body
                    : indent + spec.block[0] + " " + body + " " + spec.block[1];
    });
    edReplaceLines(cm, r.from, r.to, out, r.from, r.to);
  }
  function editMoveLine(dir) {
    const cm = edNeedCm(); if (!cm) return;
    const r = edLineRange(cm), last = cm.lineCount() - 1;
    if ((dir < 0 && r.from === 0) || (dir > 0 && r.to === last)) return;
    const lines = [];
    for (let i = r.from; i <= r.to; i++) lines.push(cm.getLine(i));
    const start = dir < 0 ? r.from - 1 : r.from;
    const end   = dir < 0 ? r.to : r.to + 1;
    // 上移 = 把上一行挪到选中块之后；下移 = 把下一行挪到选中块之前
    const order = dir < 0 ? lines.concat([cm.getLine(start)]) : [cm.getLine(end)].concat(lines);
    edReplaceLines(cm, start, end, order, start + (dir < 0 ? 0 : 1), end - (dir < 0 ? 1 : 0));
  }
  function editDuplicateLine() {
    const cm = edNeedCm(); if (!cm) return;
    const r = edLineRange(cm), lines = [];
    for (let i = r.from; i <= r.to; i++) lines.push(cm.getLine(i));
    const insertAt = r.to + 1;
    cm.operation(() => {
      cm.replaceRange("\n" + lines.join("\n"), { line: r.to, ch: cm.getLine(r.to).length });
      const last = insertAt + lines.length - 1;
      cm.setSelection({ line: insertAt, ch: 0 }, { line: last, ch: cm.getLine(last).length });
    });
    cm.focus();
  }
  function editDeleteLine() {
    const cm = edNeedCm(); if (!cm) return;
    const r = edLineRange(cm);
    cm.operation(() => {
      if (r.to < cm.lineCount() - 1) {
        cm.replaceRange("", { line: r.from, ch: 0 }, { line: r.to + 1, ch: 0 });
      } else if (r.from > 0) {
        // 删到文末时，从前一行行尾开始删，避免留下多余空行
        cm.replaceRange("", { line: r.from - 1, ch: cm.getLine(r.from - 1).length },
                            { line: r.to, ch: cm.getLine(r.to).length });
      } else {
        cm.replaceRange("", { line: 0, ch: 0 }, { line: r.to, ch: cm.getLine(r.to).length });
      }
      cm.setCursor({ line: Math.min(r.from, cm.lineCount() - 1), ch: 0 });
    });
    cm.focus();
  }
  function editCase(mode) {
    const cm = edNeedCm(); if (!cm) return;
    let from, to;
    if (cm.somethingSelected()) { from = cm.getCursor("from"); to = cm.getCursor("to"); }
    else { const w = cm.findWordAt(cm.getCursor()); from = w.anchor; to = w.head; }
    const s = cm.getRange(from, to);
    if (!s) { toast("请先选中文本或将光标放在单词上", "info"); return; }
    let out = s;
    if (mode === "upper") out = s.toUpperCase();
    else if (mode === "lower") out = s.toLowerCase();
    else if (mode === "title") out = s.replace(/[a-zA-Z]+/g, w => w[0].toUpperCase() + w.slice(1).toLowerCase());
    else if (mode === "camel") out = s.toLowerCase().replace(/[-_\s]+(.)?/g, (_, c) => c ? c.toUpperCase() : "");
    else if (mode === "snake") out = s.replace(/([a-z0-9])([A-Z])/g, "$1_$2").replace(/[\s-]+/g, "_").toLowerCase();
    const endCh = from.line === to.line ? from.ch + out.length : (out.split("\n").pop() || "").length;
    cm.operation(() => {
      cm.replaceRange(out, from, to);
      cm.setSelection(from, { line: to.line, ch: endCh });
    });
    cm.focus();
  }
  function editLineClean(kind) {
    const cm = edNeedCm(); if (!cm) return;
    const hasSel = cm.somethingSelected();
    const r = hasSel ? edLineRange(cm) : { from: 0, to: cm.lineCount() - 1 };
    const lines = [];
    for (let i = r.from; i <= r.to; i++) lines.push(cm.getLine(i));
    let out = lines, msg = "";
    if (kind === "sort-asc" || kind === "sort-desc") {
      if (lines.length < 2) { toast("请先选中至少两行再排序", "info"); return; }
      out = lines.slice().sort((a, b) => a.localeCompare(b, "zh-Hans-CN", { numeric: true, sensitivity: "base" }));
      if (kind === "sort-desc") out.reverse();
      msg = kind === "sort-asc" ? "已按升序排序" : "已按降序排序";
    } else if (kind === "dedup") {
      const seen = new Set();
      out = lines.filter(l => { if (seen.has(l)) return false; seen.add(l); return true; });
      msg = "已去除重复行";
    } else if (kind === "blank") {
      out = lines.filter(l => l.trim() !== "");
      msg = "已删除空行";
    } else if (kind === "trim") {
      out = lines.map(l => l.replace(/[ \t]+$/, ""));
      msg = "已去除行尾空格";
    }
    edReplaceLines(cm, r.from, r.to, out, r.from, r.from + out.length - 1);
    toast(msg + (hasSel ? "" : "（全文）") + "，Ctrl+Z 可撤销", "ok");
  }

  /* ---------- 选择增强（当前词 / 全部匹配 / 括号配对） ---------- */
  function edWordAtCursor(cm) {
    const pos = cm.getCursor(), line = cm.getLine(pos.line);
    const isWord = c => /[\w$]/.test(c);
    let i = Math.min(pos.ch, line.length), j = i;
    while (i > 0 && isWord(line[i - 1])) i--;
    while (j < line.length && isWord(line[j])) j++;
    return j > i ? { text: line.slice(i, j), from: { line: pos.line, ch: i }, to: { line: pos.line, ch: j } } : null;
  }
  function selWordAtCursor() {
    const cm = edNeedCm(); if (!cm) return;
    const w = edWordAtCursor(cm);
    if (!w) { toast("请将光标放在单词上", "info"); return; }
    cm.setSelection(w.from, w.to);
    cm.focus();
  }
  function selAllOccurrences() {
    const cm = edNeedCm(); if (!cm) return;
    const hadSel = cm.somethingSelected();
    const kw = hadSel ? cm.getSelection() : (edWordAtCursor(cm) || {}).text;
    if (!kw) { toast("请先选中文本或将光标放在单词上", "info"); return; }
    const ranges = [], sc = cm.getSearchCursor(kw, { line: 0, ch: 0 }, false);
    while (sc.findNext()) {
      const a = sc.from(), b = sc.to();
      // 未在编辑器里主动选中内容时，只匹配完整标识符，避免选中子串
      if (!hadSel) {
        const la = cm.getLine(a.line), lb = cm.getLine(b.line);
        if (a.ch > 0 && /[\w$]/.test(la[a.ch - 1])) continue;
        if (b.ch < lb.length && /[\w$]/.test(lb[b.ch])) continue;
      }
      ranges.push({ anchor: a, head: b });
      if (ranges.length >= 2000) break;
    }
    if (!ranges.length) { toast("没有找到相同的匹配项", "info"); return; }
    cm.setSelections(ranges, 0);
    cm.focus();
    toast("已选中 " + ranges.length + " 处相同内容", "ok");
  }
  function edMatchingBracket(cm) {
    const pos = cm.getCursor(), line = cm.getLine(pos.line);
    const probes = [pos,
      { line: pos.line, ch: Math.max(0, pos.ch - 1) },
      { line: pos.line, ch: Math.min(line.length, pos.ch + 1) }];
    for (const p of probes) {
      const m = cm.findMatchingBracket(p, false);
      if (m) return m;
    }
    return null;
  }
  function selBracketSpan() {
    const cm = edNeedCm(); if (!cm) return;
    const m = edMatchingBracket(cm);
    if (!m) { toast("光标不在成对的括号处", "info"); return; }
    const a = m.from, b = m.to;
    const first = (a.line < b.line || (a.line === b.line && a.ch <= b.ch)) ? a : b;
    const last = first === a ? b : a;
    cm.setSelection(first, { line: last.line, ch: last.ch + 1 });
    cm.focus();
  }
  function editJumpToBracket() {
    const cm = edNeedCm(); if (!cm) return;
    const m = edMatchingBracket(cm);
    if (!m) { toast("光标不在成对的括号处", "info"); return; }
    cm.setCursor(m.to);
    cm.focus();
  }
  function edFoldAtCursor() {
    const cm = edNeedCm(); if (!cm) return;
    cm.foldCode(cm.getCursor());
    cm.focus();
  }
  function edUnfoldAtCursor() {
    const cm = edNeedCm(); if (!cm) return;
    cm.foldCode(cm.getCursor(), null, "unfold");
    cm.focus();
  }

  async function gotoLine() {
    if (!active || !active.cm) { toast("请先打开一个文件", "warn"); return; }
    const s = await uiPrompt("跳转到行（1 - " + active.cm.lineCount() + "）", "", "输入行号");
    if (s === null) return;
    const n = parseInt(s, 10);
    if (!n || n < 1 || n > active.cm.lineCount()) { if (s) toast("行号无效", "warn"); return; }
    active.cm.setCursor({ line: n - 1, ch: 0 });
    active.cm.focus();
  }
  function openSearch() { showPanel("search"); setSearchMode("name"); $("searchInput").focus(); $("searchInput").select(); }
  function openGrepSearch() { showPanel("search"); setSearchMode("content"); $("searchInput").focus(); $("searchInput").select(); }
  function showShortcuts() {
    const KB = [
      { head: "通用", items: [
        ["Ctrl+S", "保存"], ["Ctrl+W", "关闭标签"], ["Ctrl+N", "新建文件"],
        ["Ctrl+B", "切换侧边栏"], ["Ctrl+P", "搜索文件名"], ["Ctrl+Shift+F", "在文件中搜索内容"],
        ["Ctrl+G", "跳转到行"], ["Ctrl+= / Ctrl+-", "缩放字体"], ["Alt+Z", "切换自动换行"],
        ["Ctrl+Shift+V", "预览 / 返回编辑（Markdown、HTML）"], ["Ctrl+Shift+M", "分屏预览：编辑+预览同时显示"],
        ["Ctrl+\\", "向右拆分编辑器：把当前文件在右侧新组打开（也可点标签栏右侧的分屏图标）"],
        ["Alt+\\", "向下拆分编辑器：把当前文件在下方新组打开（Alt+点击分屏图标同效）"],
        ["拖动分隔条", "拖动两块之间的分隔条调整宽度/高度，双击分隔条恢复均分"],
        ["Ctrl+K S", "保存全部"], ["Ctrl+K W", "关闭全部标签"], ["Ctrl+K U", "关闭已保存的标签"],
        ["标签栏 ⋯", "编辑器操作菜单：暂存更改 / 显示打开的编辑器 / 关闭等"],
        ["编辑器内右键", "撤销重做、剪切复制粘贴、查找替换、转到行、查找所有引用、保存 / 运行、Markdown 预览等"],
        ["资源管理器", "右键：打开 / 在侧边打开 / 打开方式… / 打开所在文件夹 / 选择以进行比较 / 打开时间线 / 剪切复制粘贴 / 复制路径 / 复制相对路径 / 重命名 / 属性 / 删除"],
        ["资源管理器空白处", "右键：新建文件 / 新建文件夹 / 刷新 / 全部展开折叠（同一个开关项）/ 在集成终端中打开 / 在文件管理器中打开 / 添加文件夹到工作区 / 添加到 AI 对话 / 在文件夹中查找 / 粘贴 / 复制路径"],
        ["资源管理器项目行", "右键项目标题行：同上，且附加项目可「将文件夹从工作区移除」"],
        ["资源管理器按键", "选中文件后：Enter 打开，Ctrl+Enter 侧边打开，F2 重命名，Delete 删除，Ctrl+C/X/V 复制剪切粘贴，Ctrl+Alt+C 复制路径，Ctrl+Shift+Alt+C 复制相对路径"],
      ]},
      { head: "运行", items: [
        ["F5", "运行当前文件（日志实时推送，超时可手动转后台）"],
        ["Ctrl+F5", "后台运行（服务模式：Web 服务等常驻程序，不超时、可停止）"],
        ["Ctrl+`", "显示 / 隐藏输出面板　拖动面板上沿可调整高度（双击恢复默认）"],
        ["菜单 · 运行", "运行环境管理…（也可点活动栏「运行环境」图标）"],
      ]},
      { head: "后台任务", items: [
        ["活动栏 · 后台任务", "查看运行中 / 已结束的任务：看日志、停止、清理"],
        ["—", "后台程序不随页面关闭而结束，重启本服务后也会自动接管"],
      ]},
      { head: "终端", items: [
        ["Ctrl+Shift+`", "新建 / 聚焦终端（可多开，最多 6 个）"],
        ["Enter", "执行命令"], ["↑ / ↓", "历史命令"],
        ["Ctrl+L", "清屏"], ["Ctrl+C", "终止当前命令"],
        ["菜单 · 终端", "运行所选文本 / 命令安全策略"],
      ]},
      { head: "查找 / 替换", items: [
        ["Ctrl+F", "查找"], ["Ctrl+H / Ctrl+Alt+F", "替换"],
        ["Enter / Shift+Enter", "下一个 / 上一个"], ["F3 / Shift+F3", "下一个 / 上一个"],
        ["Esc", "关闭"], ["Alt+C / Alt+W / Alt+R", "区分大小写 / 全字匹配 / 正则"],
        ["Alt+L", "在选定内容中查找 / 取消限定"], ["替换行内 Enter", "替换当前项"],
      ]},
      { head: "编辑增强（菜单 · 编辑）", items: [
        ["Ctrl+Alt+/", "切换行注释（按语言自动选 # / // / <!-- --> / /* */）"],
        ["Shift+Alt+F", "格式化 JSON 文档（菜单中另有「压缩 JSON」）"],
        ["Alt+↑ / Alt+↓", "向上 / 向下移动当前行或选中行"],
        ["Ctrl+Shift+Alt+↓", "复制当前行或选中行"], ["Ctrl+Shift+K", "删除当前行或选中行"],
        ["菜单 · 编辑", "行操作（排序 / 去重 / 删空行 / 去尾空格）、文本转换（大小写 / 驼峰 / 蛇形）"],
      ]},
      { head: "选择与导航（菜单 · 选择 / 查看 / 转到）", items: [
        ["Ctrl+Shift+L", "选中所有相同匹配（全字匹配）"],
        ["Ctrl+Shift+\\", "跳转到匹配括号"], ["Ctrl+Home / Ctrl+End", "跳转到文件开头 / 结尾"],
        ["Ctrl+Alt+] / Ctrl+Alt+[", "折叠 / 展开当前代码块"],
        ["Ctrl+\\ / Alt+\\", "向右 / 向下拆分编辑器"], ["Ctrl+J", "显示 / 隐藏底部面板"],
        ["Ctrl+Shift+P", "命令面板"], ["?", "快捷键速查面板"],
        ["菜单 · 界面布局", "切换侧边栏 / 底部面板 / 分屏 / 深浅主题"],
      ]},
    ];
    const html = KB.map(g =>
      '<div class="kb-group"><div class="kb-head">【' + esc(g.head) + '】</div><div class="kb-grid">' +
      g.items.map(it => "<kbd>" + esc(it[0]) + "</kbd><span>" + esc(it[1]) + "</span>").join("") +
      "</div></div>").join("");
    uiModal({ title: "键盘快捷方式", icon: "bi-keyboard", html, wide: true, hideCancel: true, okText: "知道了" });
  }

  /* ---------- 菜单栏下拉（文件/编辑/选择/查看/转到/运行/帮助） ---------- */
  const MENUS = {
    file: [
      { label: "新建文件", sc: "Ctrl+N", icon: "bi-file-earmark-plus", act: () => newInRoot(false) },
      { label: "新建文件夹", icon: "bi-folder-plus", act: () => newInRoot(true) },
      { label: "打开文件夹…", icon: "bi-folder-symlink", act: openFolderDialog },
      { label: "新建项目…", icon: "bi-diagram-3", act: newProjectFlow },
      { label: "最近打开", icon: "bi-clock-history", sub: () => {
          if (!RECENT.length) return [{ label: "（暂无最近打开的文件夹）", icon: "bi-dash", disabled: true }];
          return RECENT.map(f => f.exists ? ({
            label: f.path, icon: "bi-folder2",
            act: () => { location.href = "/ide?path=" + encodeURIComponent(f.path); },
          }) : ({
            label: f.path + "（已失效）", icon: "bi-exclamation-triangle",
            act: async () => {                         // 点击失效项 = 从记录中移除
              await fetch("/api/recent/folders/remove", {
                method: "POST", headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ path: f.path }),
              });
              await loadRecentFolders();
              toast("已移除失效记录：" + f.path, "ok");
            },
          }));
        } },
      { divider: true },
      { label: "保存", sc: "Ctrl+S", icon: "bi-check-lg", act: () => active && saveTab(active) },
      { label: "保存全部", sc: "Ctrl+K S", icon: "bi-check2-all", act: saveAllTabs },
      { divider: true },
      { label: "关闭标签", sc: "Ctrl+W", icon: "bi-x-lg", act: () => active && closeTab(active) },
      { label: "关闭所有标签", sc: "Ctrl+K W", icon: "bi-x-circle", act: () => closeGroupTabs(curGroup) },
      { label: "关闭已保存标签", sc: "Ctrl+K U", icon: "bi-x-octagon", act: () => closeGroupTabs(curGroup, true) },
      { divider: true },
      { label: "返回文件管理器", icon: "bi-house", act: () => { location.href = "/"; } },
    ],
    edit: [
      { label: "撤销", sc: "Ctrl+Z", icon: "bi-arrow-counterclockwise", act: () => cmCmd("undo") },
      { label: "重做", sc: "Ctrl+Y", icon: "bi-arrow-clockwise", act: () => cmCmd("redo") },
      { divider: true },
      { label: "剪切", sc: "Ctrl+X", icon: "bi-scissors", act: edCut },
      { label: "复制", sc: "Ctrl+C", icon: "bi-clipboard", act: edCopy },
      { label: "粘贴", sc: "Ctrl+V", icon: "bi-clipboard-plus", act: edPaste },
      { divider: true },
      { label: "查找", sc: "Ctrl+F", icon: "bi-search", act: () => ffOpen(false) },
      { label: "查找下一个", sc: "F3", icon: "bi-arrow-down", act: () => ffNext(1) },
      { label: "查找上一个", sc: "Shift+F3", icon: "bi-arrow-up", act: () => ffNext(-1) },
      { divider: true },
      { label: "替换", sc: "Ctrl+H", icon: "bi-arrow-left-right", act: () => ffOpen(true) },
      { divider: true },
      { label: "切换行注释", sc: "Ctrl+Alt+/", icon: "bi-code-slash", act: editToggleComment },
      { label: "格式化 JSON", sc: "Shift+Alt+F", icon: "bi-braces", act: () => jsonFormatDoc(null, false) },
      { label: "压缩 JSON", icon: "bi-filetype-json", act: () => jsonFormatDoc(null, true) },
      { divider: true },
      { label: "行操作", icon: "bi-list-ul", sub: () => [
        { label: "向上移动行", sc: "Alt+↑", icon: "bi-arrow-up", act: () => editMoveLine(-1) },
        { label: "向下移动行", sc: "Alt+↓", icon: "bi-arrow-down", act: () => editMoveLine(1) },
        { label: "复制行", sc: "Ctrl+Shift+Alt+↓", icon: "bi-files", act: editDuplicateLine },
        { label: "删除行", sc: "Ctrl+Shift+K", icon: "bi-trash3", act: editDeleteLine },
        { divider: true },
        { label: "行排序（升序）", icon: "bi-sort-alpha-down", act: () => editLineClean("sort-asc") },
        { label: "行排序（降序）", icon: "bi-sort-alpha-up", act: () => editLineClean("sort-desc") },
        { label: "行去重（保留首次）", icon: "bi-list-check", act: () => editLineClean("dedup") },
        { label: "删除空行", icon: "bi-text-paragraph", act: () => editLineClean("blank") },
        { label: "去除行尾空格", icon: "bi-text-left", act: () => editLineClean("trim") },
      ] },
      { label: "文本转换", icon: "bi-fonts", sub: () => [
        { label: "转为大写", icon: "bi-type", act: () => editCase("upper") },
        { label: "转为小写", icon: "bi-type", act: () => editCase("lower") },
        { label: "首字母大写", icon: "bi-type", act: () => editCase("title") },
        { divider: true },
        { label: "转为驼峰命名", icon: "bi-braces", act: () => editCase("camel") },
        { label: "转为蛇形命名", icon: "bi-braces", act: () => editCase("snake") },
      ] },
      { divider: true },
      { label: "折叠全部", sc: "Ctrl+Alt+Shift+]", icon: "bi-arrows-collapse", act: () => cmCmd("foldAll") },
      { label: "展开全部", sc: "Ctrl+Alt+Shift+[", icon: "bi-arrows-expand", act: () => cmCmd("unfoldAll") },
    ],
    sel: [
      { label: "全选", sc: "Ctrl+A", icon: "bi-textarea-t", act: () => cmCmd("selectAll") },
      { label: "选中当前行", icon: "bi-list-ul", act: selCurLine },
      { label: "选中当前单词", icon: "bi-type", act: selWordAtCursor },
      { divider: true },
      { label: "选中所有相同匹配", sc: "Ctrl+Shift+L", icon: "bi-textarea-t", act: selAllOccurrences },
      { label: "选中括号配对内容", icon: "bi-braces", act: selBracketSpan },
    ],
    view: [
      { label: "放大字体", sc: "Ctrl+=", icon: "bi-zoom-in", act: () => chFont(1) },
      { label: "缩小字体", sc: "Ctrl+-", icon: "bi-zoom-out", act: () => chFont(-1) },
      { label: "重置字体", icon: "bi-aspect-ratio", act: () => chFont(0) },
      { divider: true },
      { label: "切换自动换行", sc: "Alt+Z", icon: "bi-text-paragraph", act: toggleWrap },
      { label: "折叠当前代码块", sc: "Ctrl+Alt+]", icon: "bi-arrows-collapse", act: edFoldAtCursor },
      { label: "展开当前代码块", sc: "Ctrl+Alt+[", icon: "bi-arrows-expand", act: edUnfoldAtCursor },
      { divider: true },
      { label: "预览：编辑模式", icon: "bi-pencil", act: () => mdSetMode("edit") },
      { label: "预览：分屏（编辑+预览）", sc: "Ctrl+Shift+M", icon: "bi-layout-split", act: () => mdSetMode("split") },
      { label: "预览：预览 / 返回编辑", sc: "Ctrl+Shift+V", icon: "bi-eye", act: mdTogglePreview },
      { divider: true },
      { label: "界面布局", icon: "bi-layout-sidebar", sub: () => [
        { label: "切换侧边栏", sc: "Ctrl+B", icon: "bi-layout-sidebar", act: toggleSidebar },
        { label: "切换底部面板", sc: "Ctrl+J", icon: "bi-terminal", act: () => toggleBottom() },
        { divider: true },
        { label: "向右拆分编辑器", sc: "Ctrl+\\", icon: "bi-layout-split", act: () => splitEditor(null, "right") },
        { label: "向下拆分编辑器", sc: "Alt+\\", icon: "bi-layout-split", act: () => splitEditor(null, "down") },
        { divider: true },
        { label: "切换浅色 / 深色主题", icon: "bi-circle-half", act: () => window.ideToggleTheme && window.ideToggleTheme() },
      ] },
      { divider: true },
      { label: "命令面板", sc: "Ctrl+Shift+P", icon: "bi-command", act: () => window.__cmdkOpen && window.__cmdkOpen() },
      { label: "快捷键速查", sc: "?", icon: "bi-keyboard", act: () => window.__kbPanelToggle && window.__kbPanelToggle() },
      { label: "打开设置", sc: "Ctrl+,", icon: "bi-gear", act: openSettingsTab },
    ],
    goto: [
      { label: "跳转到行…", sc: "Ctrl+G", icon: "bi-hash", act: gotoLine },
      { label: "跳转到文件…", sc: "Ctrl+P", icon: "bi-file-earmark", act: openSearch },
      { divider: true },
      { label: "跳转到文件开头", sc: "Ctrl+Home", icon: "bi-skip-start", act: () => cmCmd("goDocStart") },
      { label: "跳转到文件结尾", sc: "Ctrl+End", icon: "bi-skip-end", act: () => cmCmd("goDocEnd") },
      { label: "跳转到匹配括号", sc: "Ctrl+Shift+\\", icon: "bi-braces", act: editJumpToBracket },
      { divider: true },
      { label: "在文件中搜索…", icon: "bi-search", act: openGrepSearch },
      { label: "查找所有引用", sc: "Shift+Alt+F12", icon: "bi-diagram-3", act: () => active && findReferencesOf(active) },
      { divider: true },
      { label: "后退", sc: "Alt+←", icon: "bi-arrow-left", act: () => navGo(-1) },
      { label: "前进", sc: "Alt+→", icon: "bi-arrow-right", act: () => navGo(1) },
    ],
    run: [
      { label: "运行当前文件", sc: "F5", icon: "bi-play-circle", act: () => runCurrentFile() },
      { label: "运行并传入参数…", icon: "bi-sliders", act: runWithArgs },
      { label: "调试运行（pdb）", sc: "Alt+F5", icon: "bi-bug", act: () => dbgStart() },
      { label: "切换断点（光标行）", sc: "F9", icon: "bi-record-circle", act: () => dbgToggleBpAtCursor() },
      { label: "停止调试", icon: "bi-stop-circle", act: () => dbgStop() },
      { divider: true },
      { label: "后台运行（服务模式）", sc: "Ctrl+F5", icon: "bi-broadcast", act: () => runBackground() },
      { label: "停止运行的程序", icon: "bi-stop-circle", act: () => stopBackground() },
      { label: "后台任务管理…", icon: "bi-play-btn", act: openRunnerPanel },
      { divider: true },
      { label: "运行环境管理…", sc: "", icon: "bi-cpu", act: openEnvPanel },
      { label: "重新检测运行环境", icon: "bi-arrow-clockwise", act: () => { openEnvPanel(); loadEnv(true); } },
      { divider: true },
      { label: "清空输出", icon: "bi-eraser", act: clearOutput },
      { label: "显示 / 隐藏输出面板", sc: "Ctrl+`", icon: "bi-terminal", act: () => toggleOutput() },
    ],
    term: [
      { label: "新建终端", sc: "Ctrl+Shift+`", icon: "bi-terminal", act: () => termNew() },
      { label: "运行所选文本", icon: "bi-play-fill", act: runSelectionInTerminal },
      { label: "终止正在运行的命令", icon: "bi-stop-circle", act: termKill },
      { divider: true },
      { label: "清空当前终端", icon: "bi-eraser", act: () => { if (curTerm) curTerm.body.innerHTML = ""; } },
      { label: "关闭当前终端", icon: "bi-x-lg", act: () => { if (curTerm) closeTerm(curTerm); } },
      { label: "关闭终端面板", icon: "bi-box-arrow-down", act: () => toggleBottom(false) },
      { divider: true },
      { label: "显示 / 隐藏底部面板", sc: "Ctrl+J", icon: "bi-distribute-vertical", act: () => toggleBottom() },
      { label: "命令安全策略…", icon: "bi-shield-check", act: showTermRules },
    ],
    help: [
      { label: "命令面板", sc: "Ctrl+Shift+P", icon: "bi-command", act: () => window.__cmdkOpen && window.__cmdkOpen() },
      { label: "快捷键速查面板", sc: "?", icon: "bi-keyboard", act: () => window.__kbPanelToggle && window.__kbPanelToggle() },
      { divider: true },
      { label: "键盘快捷方式", icon: "bi-keyboard", act: showShortcuts },
      { label: "关于", icon: "bi-info-circle", act: showAbout },
    ],
  };

  /* 菜单图标语义配色（深浅主题各自适配，见 css/16_菜单栏下拉.css） */
  const MENU_ICON_TONE = {
    "bi-play-circle": "run", "bi-play-fill": "run", "bi-check-lg": "run",
    "bi-sliders": "param", "bi-arrow-clockwise": "param", "bi-search": "param",
    "bi-arrow-down": "param", "bi-arrow-up": "param", "bi-zoom-in": "param",
    "bi-zoom-out": "param", "bi-eye": "param", "bi-hash": "param",
    "bi-bug": "debug", "bi-arrow-left-right": "debug", "bi-diagram-3": "debug",
    "bi-layout-split": "debug",
    "bi-stop-circle": "stop", "bi-record-circle": "stop", "bi-x-lg": "stop",
    "bi-broadcast": "bg", "bi-terminal": "bg", "bi-clock-history": "bg",
    "bi-layout-sidebar": "bg", "bi-house": "bg", "bi-keyboard": "bg",
    "bi-info-circle": "bg",
    "bi-play-btn": "task", "bi-textarea-t": "task", "bi-list-ul": "task",
    "bi-aspect-ratio": "task", "bi-text-paragraph": "task",
    "bi-cpu": "env", "bi-pencil": "env", "bi-folder-plus": "env",
    "bi-folder-symlink": "env", "bi-file-earmark": "env",
    "bi-file-earmark-plus": "env", "bi-folder2": "env",
    "bi-eraser": "clean",
    "bi-scissors": "param", "bi-clipboard": "param", "bi-clipboard-plus": "param",
    "bi-code-slash": "debug", "bi-braces": "debug", "bi-filetype-json": "debug",
    "bi-files": "task", "bi-trash3": "stop", "bi-fonts": "task", "bi-type": "task",
    "bi-sort-alpha-down": "task", "bi-sort-alpha-up": "task", "bi-list-check": "run",
    "bi-arrows-collapse": "muted", "bi-arrows-expand": "muted",
    "bi-check2-all": "run", "bi-x-circle": "stop", "bi-x-octagon": "muted",
    "bi-circle-half": "env", "bi-command": "param", "bi-gear": "muted",
    "bi-distribute-vertical": "bg", "bi-skip-start": "param", "bi-skip-end": "param",
    "bi-arrow-left": "param", "bi-arrow-right": "param",
    "bi-shield-check": "muted", "bi-box-arrow-down": "muted",
    "bi-dash": "muted", "bi-exclamation-triangle": "stop",
  };
  function menuIconHtml(icon) {
    if (!icon) return "";
    if (icon.startsWith("<")) return icon;
    const tone = MENU_ICON_TONE[icon] || "";
    return '<i class="bi ' + icon + (tone ? ' mi-ic-' + tone : '') + '"></i>';
  }

  const menuDrop = $("menuDrop");
  let openMenuKey = null;
  function closeDrop() {
    menuDrop.style.display = "none"; openMenuKey = null;
    document.querySelectorAll(".menubar span, .ed-tools").forEach(s => s.classList.remove("m-open"));
  }
  function renderDrop(items, anchor, key, at) {
    menuDrop.innerHTML = "";
    items.forEach(it => {
      if (it.divider) { const d = document.createElement("div"); d.className = "div"; menuDrop.appendChild(d); return; }
      const el = document.createElement("div");
      el.className = "mi" + (it.danger ? " danger" : "") + (it.disabled ? " disabled" : "");
      const subItems = it.sub ? ((typeof it.sub === "function" ? it.sub() : it.sub) || []) : null;
      el.innerHTML = menuIconHtml(it.icon) + '<span>' + it.label + "</span>" +
        (it.sc ? '<span class="sc">' + it.sc + "</span>" : "") +
        (subItems ? '<span class="sub-arrow"><i class="bi bi-chevron-right"></i></span>' : "");
      if (subItems) {
        // 二级子菜单：hover 展开（如「文件 → 最近打开」）
        el.classList.add("has-sub");
        const sub = document.createElement("div");
        sub.className = "menu-sub";
        subItems.forEach(s => {
          if (s.divider) { const sd = document.createElement("div"); sd.className = "div"; sub.appendChild(sd); return; }
          const se = document.createElement("div");
          se.className = "mi" + (s.disabled ? " disabled" : "");
          se.innerHTML = menuIconHtml(s.icon || "bi-folder2") + '<span class="lt-nm">' + esc(s.label) + "</span>" +
            (s.sc ? '<span class="sc">' + s.sc + "</span>" : "");
          if (s.act && !s.disabled) se.onclick = (ev) => { ev.stopPropagation(); closeDrop(); s.act(); };
          sub.appendChild(se);
        });
        el.appendChild(sub);
        // 展开前先量一下：右侧空间不够就翻到左边、下方空间不够就整体上移，
        // 避免子菜单贴着窗口边缘时显示不全
        el.addEventListener("mouseenter", () => {
          sub.classList.remove("open-left");
          sub.style.top = "";
          const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
          if (sub.getBoundingClientRect().right > vw - 6) sub.classList.add("open-left");
          const r = sub.getBoundingClientRect();
          let dy = 0;
          if (r.bottom > vh - 6) dy = Math.min(r.bottom - (vh - 6), Math.max(0, r.top - 6));
          if (dy > 0) sub.style.top = (-5 - dy) + "px";
        });
        el.onclick = (ev) => ev.stopPropagation();       // 父项本身无动作，仅展开子菜单
      } else if (!it.disabled) {
        el.onclick = (ev) => { ev.stopPropagation(); closeDrop(); it.act(); };
      }
      menuDrop.appendChild(el);
    });
    // at = {x, y} 时表示右键菜单，直接以鼠标位置为锚点
    const r = at ? { left: at.x, right: at.x, top: at.y, bottom: at.y } : anchor.getBoundingClientRect();
    menuDrop.style.display = "block";
    // 用真实尺寸定位：原先把菜单宽度写死成 280，菜单实际更窄时右侧会空出一大截
    const mw = menuDrop.offsetWidth, mh = menuDrop.offsetHeight;
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    const left = Math.max(6, Math.min(r.left, vw - mw - 6));
    let top = r.bottom + 2;
    if (top + mh > vh - 6) top = Math.max(6, Math.min(r.top - mh - 2, vh - 6 - mh));   // 贴底触发时向上展开
    menuDrop.style.left = left + "px";
    menuDrop.style.top = top + "px";
    openMenuKey = key;
    if (anchor && anchor.classList) anchor.classList.add("m-open");
  }
  function openDrop(key, anchor) { const items = MENUS[key]; if (!items) return; renderDrop(items, anchor, key); }
  $("menubar").addEventListener("click", (e) => {
    const sp = e.target.closest("span[data-menu]"); if (!sp) return;
    e.stopPropagation();
    const key = sp.dataset.menu;
    if (openMenuKey === key) closeDrop(); else { closeDrop(); openDrop(key, sp); }
  });
  $("menubar").addEventListener("mouseover", (e) => {
    const sp = e.target.closest("span[data-menu]");
    if (!sp || !openMenuKey || openMenuKey === sp.dataset.menu) return;
    closeDrop(); openDrop(sp.dataset.menu, sp);
  });

  /* ---------- 标题栏「当前时间」----------
     右上角显示 时:分:秒，每秒刷新，悬停给出完整日期与星期。
     用 setTimeout 对齐到整秒边界（setInterval 会累积漂移，秒数看起来会跳格）；
     标签页在后台被浏览器节流后切回来，靠 visibilitychange 立即补一次。 */
  (function initTitleClock() {
    const box = $("tbClock"), txt = $("tbClockText");
    if (!box || !txt) return;
    const p2 = n => String(n).padStart(2, "0");
    const WEEK = ["周日", "周一", "周二", "周三", "周四", "周五", "周六"];
    let timer = null;
    function tick() {
      const d = new Date();
      txt.textContent = p2(d.getHours()) + ":" + p2(d.getMinutes()) + ":" + p2(d.getSeconds());
      box.title = "当前时间：" + d.getFullYear() + "-" + p2(d.getMonth() + 1) + "-" + p2(d.getDate()) +
                  " " + WEEK[d.getDay()];
      timer = setTimeout(tick, 1000 - (Date.now() % 1000));   // 对齐到整秒
    }
    tick();
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) return;
      clearTimeout(timer); tick();                            // 从后台切回：先补一次，避免停在旧时间
    });
  })();

  /* ---------- 编辑器组操作菜单（标签栏右上角 ⋯，仿 VS Code） ---------- */
  /* 拆分编辑器：把当前组的活动文件复制到一个新的编辑组（同 VS Code，最多 4 组）
     dir = "right" 向右拆分（默认，Ctrl+\）；dir = "down" 向下拆分（Alt+\ 或 Alt+点拆分按钮） */
  const MAX_GROUPS = 4;
  async function splitEditor(gid, dir) {
    const g = gid == null ? curGroup : gid;
    const src = groupActive.get(g) || tabs.filter(t => t.group === g).pop() || active;
    if (!src) { toast("先打开一个文件，再拆分编辑器", "info"); return; }
    if (src.noSplit) { toast("该视图无法拆分", "info"); return; }   // 插件声明禁止拆分
    if (groupIds().length >= MAX_GROUPS) { toast("最多拆分 " + MAX_GROUPS + " 个编辑器", "warn"); return; }
    const newGid = tabs.reduce((m, t) => Math.max(m, t.group), -1) + 1;
    const sdir = dir === "down" ? "down" : "right";
    // 其它内部虚拟标签（设置页 \u0000settings、差异 / 更改汇总视图 path 含 \u0001 等）：
    // path 不是真实文件，按路径 openFile 必然会报「路径不存在或不是文件」，直接给出提示
    const isInternalVirtual = !src.pluginView &&
      (src.diff || src.allDiff || (typeof src.path === "string" && src.path.charCodeAt(0) < 32));
    if (isInternalVirtual) { toast("该视图不支持拆分", "info"); return; }
    registerSplit(g, newGid, sdir);   // 先登记新组位置，再打开内容
    // 插件自定义视图：path 是虚拟路径（\u0000plugin:…），改用插件登记过的 render 在新组重建一个独立实例
    if (src.pluginView) {
      const IDE = window.IDE;
      const v = (IDE && IDE.editors && typeof IDE.editors.split === "function")
        ? IDE.editors.split(src.pluginViewId, newGid) : null;
      if (!v) toast("该插件视图无法拆分", "warn");
      return;
    }
    await openFile(src.path, src.name, newGid);   // 新组必定新建，不会在两侧来回切换
  }
  async function saveAllTabs() {
    const dirty = tabs.filter(t => t.dirty);
    if (!dirty.length) { toast("没有未保存的修改", "info"); return; }
    for (const t of dirty) await saveTab(t);
  }
  async function closeGroupTabs(g, onlySaved) {
    const list = tabs.filter(t => t.group === g && (!onlySaved || !t.dirty));
    for (const t of list) { if (tabs.includes(t)) await closeTab(t); }
  }
  function openEditorMenu(anchor, g) {
    const items = [
      { label: "向右拆分编辑器", sc: "Ctrl+\\", icon: "bi-layout-split", act: () => splitEditor(g, "right") },
      { label: "向下拆分编辑器", sc: "Alt+\\", icon: "bi-distribute-vertical", act: () => splitEditor(g, "down") },
      { label: "暂存更改", icon: "bi-plus-lg", disabled: !gitState.isRepo,
        act: () => gitPost("/api/git/stage", { repo: gitState.repo, all: true }, "已暂存所有更改") },
      { label: "显示打开的编辑器", icon: "bi-collection", sub: () =>
          tabs.length
            ? tabs.map(t => ({
                label: groupLabel(t.group) + t.name + (t.dirty ? " ●" : ""),
                icon: t.iconHtml || iconFor((t.diff && t.relPath) ? baseName(t.relPath) : t.name, false), act: () => activate(t),
              }))
            : [{ label: "（没有打开的编辑器）", icon: "bi-dash", disabled: true }] },
      { divider: true },
      { label: "全部关闭", sc: "Ctrl+K W", icon: "bi-x-lg", act: () => closeGroupTabs(g) },
      { label: "关闭已保存", sc: "Ctrl+K U", icon: "bi-check2-square", act: () => closeGroupTabs(g, true) },
      { divider: true },
      { label: "保存全部", sc: "Ctrl+K S", icon: "bi-save", act: saveAllTabs },
    ];
    renderDrop(items, anchor, "edtools" + g);
  }

  /* ---------- 编辑器区域右键菜单（仿 VS Code，无图标、右侧显示快捷键） ---------- */
  // 光标处（或选中）的单词，「查找所有引用」用它做全项目搜索
  function wordAtCursor(cm) {
    if (!cm) return "";
    const sel = cm.getSelection();
    if (sel && !/\s/.test(sel.trim())) return sel.trim();
    try {
      const range = cm.findWordAt(cm.getCursor());
      return cm.getRange(range.anchor, range.head).trim();
    } catch (_) { return ""; }
  }
  function findReferencesOf(tab) {
    const w = wordAtCursor(tab && tab.cm);
    if (!w) { toast("请先把光标放在单词上，或选中一段文字", "info"); return; }
    showPanel("search");
    setSearchMode("content");
    $("searchInput").value = w;
    runSearch(w);
  }
  async function pasteIntoEditor(tab) {
    if (!tab || !tab.cm) return;
    try {
      const text = await navigator.clipboard.readText();
      if (text) tab.cm.replaceSelection(text);
      tab.cm.focus();
    } catch (_) {
      toast("浏览器未授权读取剪贴板，请用 Ctrl+V 粘贴", "warn");
    }
  }
  function pageSelText() {
    try {
      const s = window.getSelection();
      return s ? String(s.toString() || "").trim() : "";
    } catch (_) { return ""; }
  }
  /* ---------- JSON 格式优化显示（格式化 / 压缩，仿 VS Code「格式化文档」） ---------- */
  // 当前标签是否适合做 JSON 格式化：.json 等后缀直接认；其它后缀看内容开头是否为 { 或 [（另存的接口返回等）
  function jsonFmtTab(tab) {
    const t = tab || active;
    if (!t || !t.cm || t.diff || t.allDiff || t.pluginView) return null;
    if (typeof t.path === "string" && t.path.charCodeAt(0) < 32) return null;   // 设置页等内部虚拟视图
    if (["json", "jsonc", "json5", "map"].includes(getExt(t.name))) return t;
    const head = t.cm.getValue().slice(0, 2048).trimStart();
    return (head.startsWith("{") || head.startsWith("[")) ? t : null;
  }
  // 编辑器右上角浮动工具条（样式同 Markdown 预览工具条）：JSON 标签打开时挂到编辑器内，
  // cm-host 只在标签激活时显示，所以天然只作用于当前标签；非 JSON 文件不挂
  function jsonEnsureToolbar(tab) {
    if (!tab || !tab.cm || tab.jsonTb || !jsonFmtTab(tab)) return;
    const tb = document.createElement("div");
    tb.className = "json-toolbar";
    tb.innerHTML =
      '<button data-a="fmt" title="JSON 格式优化显示 (Shift+Alt+F)"><i class="bi bi-braces"></i>格式化</button>' +
      '<button data-a="min" title="压缩为单行"><i class="bi bi-arrows-collapse"></i>压缩</button>';
    tb.querySelectorAll("button").forEach(b => {
      b.addEventListener("mousedown", (e) => e.preventDefault());   // 不抢编辑器焦点
      b.addEventListener("click", () => jsonFormatDoc(tab, b.dataset.a === "min"));
    });
    tab.host.appendChild(tb);
    tab.jsonTb = tb;
  }
  // minify=false 美化缩进；true 压缩成单行。只改编辑器缓冲区（可 Ctrl+Z 撤销），保存后写入文件
  function jsonFormatDoc(tab, minify) {
    const t = tab || active;
    if (!t || !t.cm) { toast("先打开一个 JSON 文件", "info"); return; }
    if (!jsonFmtTab(t)) { toast("当前标签不是 JSON 文件", "info"); return; }
    const cm = t.cm, src = cm.getValue();
    let obj;
    try { obj = JSON.parse(src); }
    catch (e) { toast("JSON 解析失败：" + String(e.message || e).replace(/^JSON\.parse:?\s*/i, ""), "err"); return; }
    const out = minify ? JSON.stringify(obj) : JSON.stringify(obj, null, Math.max(2, IDE_SETTINGS.indent || 4));
    if (out === src) { toast(minify ? "内容已经是压缩格式" : "内容已经是格式化格式", "info"); return; }
    cm.operation(() => {
      cm.replaceRange(out, { line: 0, ch: 0 }, { line: cm.lineCount() - 1, ch: cm.getLine(cm.lineCount() - 1).length }, "*json-fmt");
    });
    cm.scrollIntoView({ line: 0, ch: 0 });
    cm.focus();
    toast(minify ? "JSON 已压缩为单行（Ctrl+Z 可撤销，保存后写入文件）" : "JSON 已格式化（Ctrl+Z 可撤销，保存后写入文件）", "ok");
  }
  function openEditorCtxMenu(tab, x, y) {
    const cm = tab.cm;
    const ro = !!tab.diff;                                    // 差异视图只读
    const hasSel = !!(cm && cm.somethingSelected());
    // 自定义视图（后台任务 / 数据库浏览 / SSH 终端…）没有 CodeMirror：
    // 这时改用页面上鼠标选中的文字，"复制"在详情、日志、表格里同样可用
    const pageSel = cm ? "" : pageSelText();
    // SSH 终端用 xterm 画布渲染，选区不在 window.getSelection 里，走 tab.sshGetSel
    const sshSel = (tab.isSshTerm && typeof tab.sshGetSel === "function") ? (tab.sshGetSel() || "") : "";
    const selText = hasSel ? cm.getSelection() : (sshSel || pageSel);
    const isMd = ["md", "markdown"].includes(getExt(tab.name));
    const items = [];
    if (!ro) {
      items.push({ label: "撤销", sc: "Ctrl+Z", disabled: !cm, act: () => { cm.undo(); cm.focus(); } });
      items.push({ label: "重做", sc: "Ctrl+Y", disabled: !cm, act: () => { cm.redo(); cm.focus(); } });
      items.push({ divider: true });
      items.push({ label: "剪切", sc: "Ctrl+X", disabled: !hasSel, act: () => { copyText(cm.getSelection()); cm.replaceSelection(""); cm.focus(); } });
      items.push({ label: "复制", sc: "Ctrl+C",
        disabled: !selText && !(tab.isSshTerm && typeof tab.sshHasSel === "function" && tab.sshHasSel()),
        act: () => (tab.isSshTerm && typeof tab.sshCopy === "function") ? tab.sshCopy() : copyText(selText) });
      items.push({ label: "粘贴", sc: "Ctrl+V",
        disabled: !cm && !(tab.isSshTerm && typeof tab.sshPasteFromClipboard === "function"),
        act: () => (tab.isSshTerm && typeof tab.sshPasteFromClipboard === "function") ? tab.sshPasteFromClipboard() : pasteIntoEditor(tab) });
      // 选中英文 → 本地词库翻译（离线、不调 AI）
      if (typeof ltHasEnglish === "function" && ltHasEnglish(selText)) {
        items.push({ label: "本地翻译", icon: "bi-translate",
          act: () => ltPopShow(selText, x, y) });
      }
      items.push({ divider: true });
    } else if (selText) {
      items.push({ label: "复制", sc: "Ctrl+C", act: () => copyText(selText) });
      // 只读区域（运行输出 / 日志）选中英文 → 本地翻译
      if (typeof ltHasEnglish === "function" && ltHasEnglish(selText)) {
        items.push({ label: "本地翻译", icon: "bi-translate", act: () => ltPopShow(selText, x, y) });
      }
      items.push({ divider: true });
    }
    items.push({ label: "查找", sc: "Ctrl+F", act: () => { activate(tab); ffOpen(false); } });
    items.push({ label: "替换", sc: "Ctrl+H", disabled: ro, act: () => { activate(tab); ffOpen(true); } });
    items.push({ divider: true });
    // 选中代码 → 作为「代码片段芯片」加到 AI 对话输入框（未选中时置灰）
    items.push({ label: "添加到 AI 对话", disabled: !hasSel, act: () => aiAddSelectionToChat(tab) });
    items.push({ label: "发送到协作聊天室", disabled: !selText, act: () => {
      var text = (selText || "").trim();
      if (!text) return;
      document.dispatchEvent(new CustomEvent("collab-send-chat", { detail: text }));
    } });
    items.push({ label: "批注选中代码", icon: "bi-chat-left-text", disabled: !selText, act: () => {
      var text = (selText || "").trim();
      if (!text) return;
      document.dispatchEvent(new CustomEvent("collab-annotate-selection", { detail: text }));
    } });
    items.push({ label: "查找所有引用", sc: "Shift+Alt+F12", disabled: ro,
      act: () => { activate(tab); findReferencesOf(tab); } });
    // 文件级操作：只保留最高频的「复制路径」（重命名 F2、时间线、相对路径等低频项走资源管理器右键）
    if (!tab.diff && !tab.displayPath) {
      items.push({ divider: true });
      items.push({ label: "复制路径", sc: "Ctrl+Alt+C", act: () => copyText(tab.path) });
    }
    if (!ro) {
      items.push({ divider: true });
      items.push({ label: "运行当前文件", sc: "F5", act: () => { activate(tab); runCurrentFile(); } });
    }
    if (isMd && !ro) {
      items.push({ divider: true });
      items.push({ label: "Markdown 预览", sc: "Ctrl+Shift+V", act: () => { activate(tab); mdTogglePreview(); } });
      items.push({ label: "Markdown 分屏预览", sc: "Ctrl+Shift+M", act: () => { activate(tab); mdSetMode("split"); } });
    }
    renderDrop(items, null, "editor-ctx", { x, y });
  }
  /* ---------- 标签右键菜单（仿 VS Code 标签页菜单：关闭系列 / 保存 / 复制路径 / 拆分等） ---------- */
  async function closeOtherTabs(tab) {
    for (const t of tabs.filter(t => t.group === tab.group && t !== tab)) {
      if (tabs.includes(t)) await closeTab(t);
    }
  }
  async function closeTabsToRight(tab) {
    const same = tabs.filter(t => t.group === tab.group);
    for (const t of same.slice(same.indexOf(tab) + 1)) {
      if (tabs.includes(t)) await closeTab(t);
    }
  }
  function openTabCtxMenu(tab, x, y) {
    const g = tab.group;
    const same = tabs.filter(t => t.group === g);
    const idx = same.indexOf(tab);
    // 真实文件才显示路径/定位/重命名类操作（差异视图、汇总、设置页、插件视图等虚拟标签没有对应文件）
    const real = !tab.diff && !tab.allDiff && !tab.displayPath && !tab.pluginView &&
      !(typeof tab.path === "string" && tab.path.charCodeAt(0) < 32);
    const items = [
      { label: "关闭", sc: "Ctrl+W", act: () => closeTab(tab) },
      { label: "关闭其他", disabled: same.length < 2, act: () => closeOtherTabs(tab) },
      { label: "关闭右侧", disabled: idx >= same.length - 1, act: () => closeTabsToRight(tab) },
      { label: "关闭全部", sc: "Ctrl+K W", act: () => closeGroupTabs(g) },
      { label: "关闭已保存", sc: "Ctrl+K U", act: () => closeGroupTabs(g, true) },
      { divider: true },
      { label: "保存", sc: "Ctrl+S", disabled: !tab.dirty, act: () => saveTab(tab) },
      { label: "保存全部", sc: "Ctrl+K S", disabled: !tabs.some(t => t.dirty), act: saveAllTabs },
    ];
    if (real) {
      items.push({ divider: true });
      items.push({ label: "在侧边打开", sc: "Ctrl+Enter", act: () => openFileToSide(tab.path, tab.name) });
      items.push({ label: "复制路径", sc: "Ctrl+Alt+C", act: () => copyText(tab.path) });
      items.push({ label: "复制相对路径", sc: "Ctrl+Shift+Alt+C", act: () => copyText(relPathOf(tab.path)) });
      items.push({ label: "在资源管理器中显示", act: () => revealInTree(tab.path) });
      items.push({ label: "打开时间线", act: () => openFileTimeline(tab.path, tab.name) });
      items.push({ divider: true });
      items.push({ label: "重命名…", sc: "F2", act: () => renameCurrentFile(tab.path, tab.name) });
    }
    items.push({ divider: true });
    items.push({ label: "向右拆分编辑器", sc: "Ctrl+\\", act: () => splitEditor(g, "right") });
    renderDrop(items, null, "tab-ctx", { x, y });
  }
  // 在编辑器（含差异视图）上右键：先激活该标签，再弹出菜单
  edGroups.addEventListener("contextmenu", (e) => {
    const tb = e.target && e.target.closest ? e.target.closest(".tab") : null;
    if (tb) {
      const tab = tabs.find(t => t.el === tb);
      if (tab) {
        e.preventDefault(); e.stopPropagation();
        activate(tab);
        openTabCtxMenu(tab, e.clientX, e.clientY);
        return;
      }
    }
    const host = e.target && e.target.closest ? e.target.closest(".cm-host") : null;
    if (!host) return;
    const tab = tabs.find(t => t.host === host);
    if (!tab) return;
    e.preventDefault(); e.stopPropagation();
    activate(tab);
    openEditorCtxMenu(tab, e.clientX, e.clientY);
  });
  document.addEventListener("contextmenu", () => closeDrop(), true);   // 在别处右键时收起菜单

  /* ---------- 侧边栏面板切换 ---------- */
  const panels = { explorer: "explorerPanel", search: "searchPanel", git: "gitPanel", run: "runPanel", runner: "runnerPanel", env: "envPanel", ext: "extPanel", dbconn: "dbconnPanel", api: "apiPanel", cron: "cronPanel", fm: "fmPanel", tools: "toolsPanel" };
  const titles = { explorer: "资源管理器", search: "搜索", git: "源代码管理", run: "运行和调试", runner: "后台任务", env: "运行环境", ext: "扩展", dbconn: "数据库", api: "API 调试", cron: "定时任务", fm: "文件夹管理器", tools: "联网搜索" };
  function showPanel(name) {
    // 未知面板（例如会话恢复时插件面板尚未注册、或插件已被卸载）回退到资源管理器，
    // 否则下面的循环会把所有面板隐藏却没有目标可显示，导致侧栏空白。
    if (!panels[name]) name = "explorer";
    // 被「设置 → 外观」停用的面板不可进入，回退到第一个仍启用的面板（会话恢复等途径的兜底）
    try {
      const dis = ideSettingGet("actDisabled", []);
      if (Array.isArray(dis) && dis.indexOf(name) >= 0) {
        let fb = null;
        document.querySelectorAll(".activitybar .act[data-panel]").forEach(a => {
          const p = a.dataset.panel;
          if (fb === null && panels[p] && dis.indexOf(p) < 0) fb = p;
        });
        if (fb) name = fb;
      }
    } catch (_) {}
    // 统一显式设置显示状态：隐藏时置 none，显示时清空内联样式交给 CSS（搜索面板需要 flex 布局）
    Object.keys(panels).forEach(k => {
      const el = $(panels[k]), on = (k === name);
      el.classList.toggle("active", on);
      el.style.display = on ? "" : "none";
    });
    if (typeof sessionSavePanel === "function") sessionSavePanel(name);
    $("sideTitle").textContent = titles[name];
    document.querySelectorAll(".activitybar .act[data-panel]").forEach(a => a.classList.toggle("active", a.dataset.panel === name));
    // 「新建文件 / 新建文件夹」与项目根目录行只在资源管理器面板显示，其他面板不显示；
    // 端口搜索框只在「后台任务」面板显示
    [$("sideNewFile"), $("sideNewFolder"), $("sideTreeToggle"), $("sideShowAll"), $("sideRefresh"), $("sideRoot")].forEach(b => { if (b) b.style.display = (name === "explorer") ? "" : "none"; });
    if ($("sidePortSearch")) $("sidePortSearch").style.display = (name === "runner") ? "block" : "none";   // CSS 默认隐藏，runner 面板显式放开
    // 面板切换后重排后台任务轮询：切走时如果是唯一可见界面就停，编辑区还开着标签则继续（见 11_）
    if (typeof runnerPollArm === "function") runnerPollArm(); else clearTimeout(RUNNER.timer);
    if (name !== "cron" && typeof CRON !== "undefined") clearTimeout(CRON.timer);
    // 面板内容加载：放在 showPanel 里（而不是只挂在活动栏点击事件上），
    // 这样会话恢复、代码调用等任何途径切到面板都会刷新内容，
    // 否则恢复到「API 调试」等面板时侧栏是空白，直到点一次按钮才渲染。
    if (name === "git" && typeof loadGitStatus === "function") loadGitStatus();
    if (name === "run" && typeof loadRuntimes === "function") loadRuntimes();
    if (name === "runner" && typeof loadRunnerList === "function") loadRunnerList().then(runnerTick);
    if (name === "env" && typeof loadEnv === "function") loadEnv(false);
    if (name === "dbconn" && typeof loadDbConns === "function") loadDbConns();
    if (name === "api" && typeof loadApiReqs === "function") loadApiReqs();
    if (name === "cron" && typeof loadCron === "function") loadCron().then(cronTick);
    if (name === "fm" && typeof fmLoadRemoteList === "function") fmLoadRemoteList();
    if (name === "v2ray" && typeof window.v2rayLoad === "function") window.v2rayLoad();
    if (name === "tools" && typeof window.toolsLoad === "function") window.toolsLoad();
    if (name === "tgbot" && typeof window.tgbSideRefresh === "function") window.tgbSideRefresh();
  }
  // 导出给 IIFE 关闭后才加载的模块（65_ 全局命令面板）复用，避免重复维护一份面板注册表
  window.showPanel = showPanel;
  document.getElementById("activitybar").addEventListener("click", (e) => {
    const a = e.target.closest(".act[data-panel]"); if (!a) return;
    const p = a.dataset.panel;
    // 再点一次当前面板则折叠侧栏（对所有活动栏图标生效，与 VS Code 行为一致）
    if (a.classList.contains("active") && !$("sidebar").classList.contains("collapsed")) { toggleSidebar(); return; }
    $("sidebar").classList.remove("collapsed");
    sidebarSyncState();   // 展开也要落盘：否则上次「收起」存的旧值会在刷新时把侧栏又收回去
    showPanel(p);   // 各面板的内容加载已收进 showPanel，这里不再重复调用
  });
  // 侧栏开合状态落 localStorage：无论从哪条路径改变开合（折叠按钮 / 活动栏图标 / 各面板展开），
  // 都统一走这里保存，避免某条路径漏存导致刷新后按旧值恢复错状态
  function sidebarSyncState() {
    try { localStorage.setItem("ide.sidebar.collapsed", $("sidebar").classList.contains("collapsed") ? "1" : "0"); } catch (_) {}
  }
  function toggleSidebar() {
    $("sidebar").classList.toggle("collapsed");
    // 保险：任何展开动作都清掉首帧预置类，避免它残留导致侧栏点不开
    document.documentElement.classList.remove("sb-pre");
    sidebarSyncState();
    const b = $("tbSide");
    if (b) b.classList.toggle("on", !$("sidebar").classList.contains("collapsed"));
  }
  // 恢复侧栏开合状态（会话恢复后调用）：上次是收起的就保持收起
  window.sidebarRestoreCollapsed = function () {
    let c = "0";
    try { c = localStorage.getItem("ide.sidebar.collapsed") || "0"; } catch (_) {}
    // 手机窄屏：侧栏是覆盖式抽屉，默认收起让编辑器占满宽度；点顶部按钮 / 活动栏图标仍可展开
    if (c === "1" || window.innerWidth <= 600) $("sidebar").classList.add("collapsed");
    // 首帧预置类使命完成：显示控制交给 #sidebar 上的 .collapsed，之后展开/收起才正常生效
    document.documentElement.classList.remove("sb-pre");
    const b = $("tbSide");
    if (b) b.classList.toggle("on", !$("sidebar").classList.contains("collapsed"));
  };
  $("sideCollapse").onclick = toggleSidebar;
  // 手机窄屏：侧栏是覆盖式抽屉，点抽屉外（编辑区 / 标题栏 / AI 面板）自动收起，
  // 避免它一直盖住代码；点侧栏自身或侧栏开关按钮时不干预。
  document.addEventListener("pointerdown", (e) => {
    if (window.innerWidth > 600) return;
    const sb = $("sidebar");
    if (!sb || sb.classList.contains("collapsed") || sb.contains(e.target)) return;
    if (e.target.closest && e.target.closest("#tbSide, #activitybar")) return;
    sb.classList.add("collapsed");
    document.documentElement.classList.remove("sb-pre");
    sidebarSyncState();
    const b = $("tbSide");
    if (b) b.classList.remove("on");
  }, true);
  // 页面加载时立即恢复上次的收起状态：如果等会话恢复（异步）再收，
  // 侧栏会先按默认状态画出「资源管理器」再收起，产生明显的抖动闪烁。
  window.sidebarRestoreCollapsed();

  /* ---------- 侧边栏宽度拖动（左搜索区 / 右编辑区） ---------- */
  const SIDEBAR_DEFAULT_W = 280;
  function refreshAllEditors() {
    tabs.forEach(t => {
      if (t.cm) t.cm.refresh();
      // 差异视图：窗口宽度变了要重新测量长行宽度，重算底部自定义水平滚动条
      if (t.diff && t.diffView === "diff") refreshDiffScrollbars(t);
    });
  }

  /* ---------- 底部面板高度拖动（输出 / 终端） ---------- */
  const BP_DEFAULT_H = 240;
  function applyBottomHeight(h, save) {
    const bp = $("bottomPanel");
    if (!bp) return 0;
    const ea = document.querySelector(".editorarea");
    const max = Math.max(120, (ea ? ea.clientHeight : window.innerHeight) - 140);   // 至少给编辑区留 140px
    const height = Math.max(80, Math.min(max, Math.round(h)));
    bp.style.height = height + "px";
    if (save) { try { localStorage.setItem("ide.bottomHeight", String(height)); } catch (_) {} }
    return height;
  }
  (function initBpSplitter() {
    const sp = $("bpSplitter");
    if (!sp) return;                       // 元素缺失时直接跳过，避免阻塞后续初始化
    try {
      const saved = parseInt(localStorage.getItem("ide.bottomHeight") || "0", 10);
      if (saved > 0) applyBottomHeight(saved, false);
    } catch (_) {}
    let startY = 0, startH = 0, raf = 0, dragging = false;
    const onMove = (e) => {
      if (!dragging) return;
      if (!(e.buttons & 1)) { onUp(); return; }   // 左键已松开（可能松在 iframe / 窗口外），立即结束拖动
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        applyBottomHeight(startH + (startY - e.clientY), false);   // 向上拖变高
        refreshAllEditors();
      });
      e.preventDefault();
    };
    const onUp = () => {
      if (!dragging) return;
      dragging = false;
      sp.classList.remove("dragging");
      document.body.classList.remove("resizing-v");
      document.removeEventListener("mousemove", onMove);
      document.removeEventListener("mouseup", onUp);
      applyBottomHeight($("bottomPanel").offsetHeight, true);
      refreshAllEditors();
    };
    sp.addEventListener("mousedown", (e) => {
      e.preventDefault();
      dragging = true;
      startY = e.clientY;
      startH = $("bottomPanel").offsetHeight || BP_DEFAULT_H;
      sp.classList.add("dragging");
      document.body.classList.add("resizing-v");
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
    sp.addEventListener("dblclick", () => {                 // 双击恢复默认高度
      applyBottomHeight(BP_DEFAULT_H, true);
      refreshAllEditors();
    });
  })();
  function applySidebarWidth(w, save) {
    const sb = $("sidebar");
    const max = Math.max(180, window.innerWidth - 340);        // 至少给编辑区留 340px
    const width = Math.max(172, Math.min(max, Math.round(w))); // 最小 172px：再窄按钮/标题文字会竖排挤压
    sb.style.width = width + "px";
    if (save) { try { localStorage.setItem("ide.sidebarWidth", String(width)); } catch (_) {} }
    return width;
  }
  (function initSplitter() {
    const sp = $("splitter");
    try {
      const saved = parseInt(localStorage.getItem("ide.sidebarWidth") || "0", 10);
      if (saved > 0) applySidebarWidth(saved, false);
    } catch (_) {}
    let dragging = false;
    const onMove = (e) => {
      if (!dragging) return;
      if (!(e.buttons & 1)) { onUp(); return; }   // 左键已松开（可能松在 iframe / 窗口外），立即结束拖动
      const left = $("activitybar").getBoundingClientRect().right;
      applySidebarWidth(e.clientX - left, false);
      e.preventDefault();
    };
    const onUp = () => {
      if (!dragging) return;
      dragging = false;
      sp.classList.remove("dragging");
      document.body.classList.remove("resizing");
      try { localStorage.setItem("ide.sidebarWidth", String(parseInt($("sidebar").style.width, 10) || SIDEBAR_DEFAULT_W)); } catch (_) {}
      refreshAllEditors();
    };
    sp.addEventListener("mousedown", (e) => {
      dragging = true;
      sp.classList.add("dragging");
      document.body.classList.add("resizing");
      e.preventDefault();
    });
    sp.addEventListener("dblclick", () => { applySidebarWidth(SIDEBAR_DEFAULT_W, true); refreshAllEditors(); });
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  })();

