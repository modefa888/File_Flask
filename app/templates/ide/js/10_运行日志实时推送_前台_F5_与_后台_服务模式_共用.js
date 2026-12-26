  /* ==================================================================
     运行日志实时推送：前台(F5) 与 后台(服务模式) 共用
     用 SSE（EventSource）建立一条长连接，后端一有输出就推过来；
     日志再多也只有 1 次请求，不会像轮询那样刷出成百上千条
     /api/run/log 记录。SSE 断开时自动退回轮询兜底。
     ================================================================== */
  const RUNBG = { id: null, name: "", target: "", mode: "fg", timeout: 0, args: "", es: null, promoted: false };

  /* ---------- 运行日志：底部面板的动态标签，每个任务一个，互不覆盖 ----------
     - Ctrl+F5 后台运行 / 「查看日志」→ 生成「任务名」标签并实时推送；
     - 多个任务各自一个标签，切换查看，历史互不覆盖；
     - F5 前台运行（会结束的脚本）输出仍走「输出」面板。 */
  const LOGS = {};                    // taskId -> { name, el, buf:[{m,c}], offset, es, timer, done, promoted }
  const LOG_BUF_MAX = 3000;           // 每个标签在内存中保留的行数
  let currentLogId = null;            // 当前显示的日志标签

  function runLineClass(c) {
    return c === "err" ? "op-err" : c === "head" ? "op-cmd"
         : c === "ok" ? "op-ok" : c === "dim" ? "op-dim" : "";
  }

  function logPush(id, m, cls) {
    const L = LOGS[id];
    if (!L) return;
    if (typeof curHist !== "undefined" && curHist && curHist.taskId === id) histPush(curHist, m, cls || "");
    L.buf.push({ m: String(m), c: cls || "" });
    if (L.buf.length > LOG_BUF_MAX) L.buf.splice(0, 500);
    if (currentLogId !== id) return;
    const body = $("logBody");
    const d = document.createElement("div");
    d.className = "log-line" + (cls ? " " + cls : "");
    d.innerHTML = (typeof tpLinkify === "function") ? tpLinkify(m, ROOT) : esc(String(m));
    body.appendChild(d);
    if (typeof opFindNewLine === "function") opFindNewLine(d);      // 搜索条开着时新行实时参与匹配
    while (body.childElementCount > LOG_BUF_MAX) {                  // 超上限淘汰最旧的行
      const gone = body.firstElementChild;
      if (gone && typeof opFindDropLine === "function") opFindDropLine(gone);   // 命中行被淘汰要扣计数
      if (gone) gone.remove();
    }
    // 用户停在底部附近才自动滚动，往上翻历史时不打扰
    const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 60;
    if (nearBottom) body.scrollTop = body.scrollHeight;
  }

  // 确保某任务的日志标签存在并选中（不存在则创建）。auto=true 表示刷新后自动恢复，
  // 此时不强行打开已被用户关闭的底部面板；quiet=true 表示只建标签、完全不碰底部面板。
  function ensureLogTab(t, auto, quiet) {
    let L = LOGS[t.id];
    if (!L) {
      // replay：这个标签是「回看一个早就结束的任务」建立的历史视图（刷新后恢复时常见）。
      // 此时回放末尾的 done 帧是旧结果，不能再弹一次「已手动终止」之类的提示。
      L = LOGS[t.id] = { name: t.name || "运行", buf: [], offset: 0, es: null, timer: null,
                        done: false, promoted: false, target: t.target || "",
                        replay: t.running === false };
      const el = document.createElement("button");
      el.className = "bp-tab bp-log-tab";
      el.dataset.task = t.id;
      el.title = L.name + " 的运行日志（点 × 关闭）";
      el.innerHTML = '<span class="lt-nm">' + esc(L.name) + '</span><span class="lt-x"><i class="bi bi-x"></i></span>';
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        if (e.target.closest(".lt-x")) { closeLogTab(t.id); return; }
        selectLogTab(t.id);
      });
      $("bpLogTabs").appendChild(el);
      $("bpLogTabs").style.display = "";                // 首个标签出现时显示容器
      L.el = el;
    }
    if (t.target) L.target = t.target;                  // 供启动按钮判断「这个文件是否在跑」
    if (t.running === true) L.replay = false;           // 中途发现它其实在跑 → 之后结束要正常提示
    selectLogTab(t.id, auto, quiet);
    return L;
  }

  function selectLogTab(id, auto, quiet) {
    currentLogId = id;
    // 记住"正在看哪个任务的日志"，刷新后据此把输出面板接回来
    try { localStorage.setItem("ide.run.lastLog", id); } catch (e) { /* 隐私模式等，忽略 */ }
    document.querySelectorAll(".bp-log-tab").forEach(b => b.classList.toggle("active", b.dataset.task === id));
    // 重绘该任务的完整缓冲（切换标签时）
    const L = LOGS[id], body = $("logBody");
    body.innerHTML = "";
    if (L) {
      const frag = document.createDocumentFragment();
      L.buf.forEach(l => {
        const d = document.createElement("div");
        d.className = "log-line" + (l.c ? " " + l.c : "");
        d.innerHTML = (typeof tpLinkify === "function") ? tpLinkify(l.m, ROOT) : esc(String(l.m));
        frag.appendChild(d);
      });
      body.appendChild(frag);
    }
    body.scrollTop = body.scrollHeight;
    if (typeof opFindRescan === "function") opFindRescan();   // 切换日志标签：缓冲重绘后让命中有黄底 / 红字
    // quiet：在「后台任务」面板点启动 / 重启时用 —— 只选中标签，不弹底部面板（输出看那里的实时日志）
    if (quiet) { /* 不动底部面板 */ }
    else if (auto) autoShowBottom("log");    // 刷新自动恢复时不打扰已关闭的面板
    else toggleBottom(true, "log");
    bpKillMode();                                      // 切换日志标签时刷新右侧按钮状态
  }

  // 结束一个日志标签：标签变灰（保留内容可回看），断开推送
  function endLog(id, d) {
    const L = LOGS[id];
    if (!L || L.done) return;
    L.done = true;
    if (L.es) { try { L.es.close(); } catch (e) { /* 忽略 */ } L.es = null; }
    clearTimeout(L.timer);
    if (L.el) L.el.classList.add("ended");
    histFinishTaskId(id, (d && d.exit_code !== null && d.exit_code !== undefined) ? d.exit_code
                   : (d && (d.stopped_by_user || d.timed_out)) ? 1 : 0);
    // 只有「本会话里亲眼看着它结束」才提示；刷新后恢复历史标签属于回看，不重复打扰
    if (!L.replay && d && (d.stopped_by_user || d.timed_out || d.exit_code !== null)) {
      toast(d.stopped_by_user ? "已手动终止：" + L.name
           : d.timed_out ? "执行超时已终止：" + L.name
           : (d.exit_code === 0 ? "运行完成：" : "进程已退出（代码 " + d.exit_code + "）：") + L.name,
           d.stopped_by_user || d.timed_out ? "warn" : (d.exit_code === 0 ? "ok" : "warn"));
      // 后台任务运行结束：把本次日志交给「AI 分享项目报错」浮框（仅报错时自动弹出）
      if (typeof opAiOnFinish === "function") {
        opAiOnFinish({
          target: L.target || "", name: L.name || "",
          exit_code: (d.exit_code !== null && d.exit_code !== undefined) ? d.exit_code : 1,
          duration: d.duration || 0,
          stopped: !!(d.stopped_by_user || d.timed_out),
          lines: (L.buf || []).map(x => x.m).join("\n"),
        });
      }
    }
    if (RUNBG.id === id && RUNBG.mode === "bg") bgReset();
    loadRunnerList({ silent: true });
    syncRunButtons();
  }

  function closeLogTab(id) {
    const L = LOGS[id];
    if (!L) return;
    if (L.es) { try { L.es.close(); } catch (e) { /* 忽略 */ } }
    clearTimeout(L.timer);
    if (L.el) L.el.remove();
    delete LOGS[id];
    if (RUNBG.id === id) bgReset();
    if (currentLogId === id) {
      currentLogId = null;
      const rest = Object.keys(LOGS);
      if (rest.length) selectLogTab(rest[rest.length - 1]);
      else {
        setBottomPane("output");
        $("bpLogTabs").style.display = "none";
        try { localStorage.removeItem("ide.run.lastLog"); } catch (e) { /* 忽略 */ }
      }
    }
  }

  /* 同一入口文件只保留一个日志标签：启动 / 重启前，先把该文件旧的日志标签关掉（避免标签堆积）。 */
  function closeLogTabsForTarget(target, exceptId) {
    if (!target) return;
    Object.keys(LOGS).forEach(id => {
      const L = LOGS[id];
      if (L && L.target === target && id !== exceptId) closeLogTab(id);
    });
  }

  // 单个任务的实时日志流（SSE，断线退回轮询）
  function streamLog(id) {
    const L = LOGS[id];
    if (!L || L.es || L.done) return;
    if (!window.EventSource) { pollLog(id); return; }
    let es;
    try {
      es = new EventSource("/api/run/stream?id=" + encodeURIComponent(id) + "&offset=" + L.offset);
    } catch (e) { pollLog(id); return; }
    L.es = es;
    es.onmessage = ev => {
      let d; try { d = JSON.parse(ev.data); } catch (e) { return; }
      L.offset = d.offset || L.offset;
      (d.lines || []).forEach(l => logPush(id, l.m, runLineClass(l.c)));
      if (d.mode === "bg") L.promoted = true;
      if (d.done) endLog(id, d);
    };
    es.onerror = () => {
      try { es.close(); } catch (e) { /* 忽略 */ }
      if (L.es === es) L.es = null;
      if (!L.done) L.timer = setTimeout(() => pollLog(id), 500);   // 断线退回轮询，不丢日志
    };
  }

  // 兜底：轮询单个任务的增量日志
  function pollLog(id) {
    const L = LOGS[id];
    if (!L || L.done) return;
    fetch("/api/run/log?id=" + encodeURIComponent(id) + "&offset=" + L.offset)
      .then(r => r.json())
      .then(d => {
        if (!LOGS[id] || LOGS[id].done) return;
        L.offset = d.offset || L.offset;
        (d.lines || []).forEach(l => logPush(id, l.m, runLineClass(l.c)));
        if (d.done) { endLog(id, d); return; }
        L.timer = setTimeout(() => pollLog(id), 800);
      })
      .catch(() => { if (LOGS[id] && !LOGS[id].done) L.timer = setTimeout(() => pollLog(id), 1500); });
  }

  // 终止按钮的目标：跟随当前所在标签——输出=前台运行，运行日志=当前查看的任务，终端=由 termKill 处理
  function activeKillId() {
    if (bottomPane === "term" || bottomPane === "debug") return null;   // 调试页签的 ⊘ 由 dbgStop 处理
    if (bottomPane === "log") {
      return (currentLogId && LOGS[currentLogId] && !LOGS[currentLogId].done) ? currentLogId : null;
    }
    if (RUNBG.id && (!LOGS[RUNBG.id] || !LOGS[RUNBG.id].done)) return RUNBG.id;
    return null;
  }

  // 底部面板右侧按钮随当前标签变化：清空=清当前内容；⊘=仅在有可终止对象时显示
  function bpKillMode() {
    const clear = $("bpClear"), kill = $("bpKill"), toBg = $("bpToBg");
    if (!clear || !kill) return;
    const noBg = () => { if (toBg) toBg.style.display = "none"; };
    if (bottomPane === "term") {
      kill.style.display = "";
      kill.classList.remove("danger");
      kill.innerHTML = '<i class="bi bi-x-circle"></i>';
      kill.title = "结束当前终端会话";
      noBg();
    } else if (bottomPane === "log") {
      const L = currentLogId ? LOGS[currentLogId] : null;
      const running = !!(L && !L.done);
      kill.style.display = running ? "" : "none";
      kill.classList.toggle("danger", running);
      kill.innerHTML = '<i class="bi bi-stop-fill"></i>';
      kill.title = running ? "终止「" + L.name + "」" : "";
      noBg();                                          // 后台任务 / 日志标签无需再转
    } else if (bottomPane === "debug") {
      // DBG 定义在 62_（本模块之后加载），页面初始化阶段可能还在 TDZ，故用 try 兜住
      let running = false;
      try { running = !!(DBG.id && !DBG.done); } catch (_) { /* 模块尚未加载 */ }
      kill.style.display = running ? "" : "none";
      kill.classList.toggle("danger", running);
      kill.innerHTML = '<i class="bi bi-stop-fill"></i>';
      kill.title = running ? "停止调试会话" : "";
      noBg();
    } else {                                           // 输出
      // 前台运行中，或已转后台但仍在运行（输出面板显示的就是它的输出）→ 都显示 ⊘
      const running = !!(RUNBG.id && (!LOGS[RUNBG.id] || !LOGS[RUNBG.id].done));
      kill.style.display = running ? "" : "none";
      kill.classList.toggle("danger", running);
      kill.innerHTML = '<i class="bi bi-stop-fill"></i>';
      kill.title = running ? "终止正在运行的程序" + (RUNBG.mode === "bg" ? "（已转后台）" : "") : "";
      // 「转后台」只在仍是前台且确实在跑时出现（超时不再自动转，这里是唯一入口）
      if (toBg) {
        toBg.style.display = (running && RUNBG.mode !== "bg") ? "" : "none";
        toBg.title = "转为后台运行（不再计时，可在「后台任务」查看）";
      }
    }
  }

  // 手动把前台运行中的任务转为后台（超时不再自动转，这里就是那个手动入口）。
  // 转成后后端会推送 mode=bg 的帧，applyFgData 会接着建「运行日志」标签继续跟踪。
  if ($("bpToBg")) {
    $("bpToBg").onclick = async () => {
      const tid = RUNBG.id;
      if (!tid || RUNBG.mode === "bg") return;
      try {
        const r = await fetch("/api/run/promote", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ id: tid })
        });
        const d = await r.json();
        if (d.error) { toast("转后台失败：" + d.error, "err"); return; }
        toast("已转为后台运行，可在「后台任务」面板结束", "ok");
      } catch (e) {
        toast("转后台失败：" + (e.message || e), "err");
      }
    };
  }

  // 前台运行结束后清理状态（后台任务由 endLog 负责）
  function bgReset() {
    RUNBG.id = null; RUNBG.mode = "fg"; RUNBG.timeout = 0; RUNBG.promoted = false;
    clearTimeout(RUNBG.timer);
    if (RUNBG.es) { try { RUNBG.es.close(); } catch (e) { /* 忽略 */ } RUNBG.es = null; }
    bpKillMode();
    syncRunButtons();
  }

  /* 把「当前在跑哪些文件」推给启动按钮（01_ 文件里画 ▶ / ⏸）。
     前台看 RUNBG，后台看未结束的日志标签 —— 两处都要带上原始文件路径。 */
  function runningTargets() {
    const map = {};
    if (RUNBG.id && RUNBG.target) map[RUNBG.target] = RUNBG.id;
    Object.keys(LOGS).forEach(id => {
      const L = LOGS[id];
      if (L && !L.done && L.target) map[L.target] = id;
    });
    /* 刷新后恢复：后端持久化了任务，本次会话还没有对应的日志标签，
       但程序其实仍在跑 —— 不把它们算进去，行号旁的按钮会退回 ▶（点了还会重复启动）。 */
    ((RUNNER && (RUNNER.all || RUNNER.tasks)) || []).forEach(t => {
      if (t.running && t.target) map[t.target] = t.id;
    });
    return map;
  }

  /* ---------- 启动按钮的「暂停 / 继续」 ----------
     /api/run/pause 用 SIGSTOP 挂起进程组（CPU 归零、端口仍占用），
     /api/run/resume 用 SIGCONT 从挂起点恢复。F5 前台任务不一定出现在后台任务
     列表里，所以按入口文件在本地记一份暂停态，与后端任务表的 paused 合并后推给 01_。 */
  const RUN_PAUSED = {};                             // target → true（本地记录，任务结束自动清）

  function runningPausedTargets() {
    const live = runningTargets();
    Object.keys(RUN_PAUSED).forEach(t => { if (!live[t]) delete RUN_PAUSED[t]; });
    const map = {};
    Object.keys(live).forEach(t => { if (RUN_PAUSED[t]) map[t] = true; });
    ((RUNNER && (RUNNER.all || RUNNER.tasks)) || []).forEach(t => {
      if (t && t.running && t.paused && t.target) map[t.target] = true;
    });
    return map;
  }

  async function toggleRunPause(target) {
    const id = runningTargets()[target];
    if (!id) { toast("当前没有正在运行的程序", "warn"); return; }
    const paused = !!runningPausedTargets()[target];
    try {
      const r = await fetch(paused ? "/api/run/resume" : "/api/run/pause", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: id }),
      });
      const d = await r.json();
      if (d.error) { toast((paused ? "继续" : "暂停") + "失败：" + d.error, "err"); return; }
      if (paused) delete RUN_PAUSED[target]; else RUN_PAUSED[target] = true;
      toast(paused ? "已继续运行" : "已暂停运行（进程挂起，端口仍占用）", paused ? "ok" : "warn");
      syncRunButtons();
      loadRunnerList({ silent: true });              // 同步「后台任务」面板里的暂停态
    } catch (e) {
      toast((paused ? "继续" : "暂停") + "失败：" + (e.message || e), "err");
    }
  }

  function syncRunButtons() {
    if (typeof window.setRunningPaused === "function") window.setRunningPaused(runningPausedTargets());
    if (typeof window.setRunningTargets === "function") window.setRunningTargets(runningTargets());
  }
  window.syncRunButtons = syncRunButtons;              // 11_ 后台任务面板恢复任务后也要刷一次

  /* ---------- 「这个文件是不是已经有任务在跑」 ----------
     必须按入口文件判断，不能拿 RUNBG.id 当依据：RUNBG 的含义是
     「底部面板当前在看谁的日志」（点「查看日志」、以及刷新后接回输出都会设置它），
     它完全可能是另一个项目的任务 —— 拿它判断就会在运行别的项目时误报
     「当前正在运行 xxx，要停止它并重新运行吗？」。
     后端启动时也同样是按入口文件去重的（run.py 的 _replace_task）。 */
  function sameRunPath(a, b) {
    const norm = p => String(p || "").trim().replace(/\\/g, "/").replace(/\/+$/, "");
    const x = norm(a), y = norm(b);
    if (!x || !y) return false;
    if (x === y) return true;
    const xa = x.charAt(0) === "/", ya = y.charAt(0) === "/";
    if (xa === ya) return false;                       // 都是绝对（或都是相对）路径 → 必须完全相等
    return xa ? x.endsWith("/" + y) : y.endsWith("/" + x);   // 一个是另一个的相对路径
  }
  function runningTaskFor(target) {
    const t = ((RUNNER && (RUNNER.all || RUNNER.tasks)) || [])
      .filter(x => x && x.running && sameRunPath(x.target, target))[0];
    if (t) return t;
    // 刚启动的前台任务可能还没进入列表：如果看的正好是它，也算
    if (RUNBG.id && sameRunPath(RUNBG.target, target)) {
      return { id: RUNBG.id, name: RUNBG.name, target: RUNBG.target };
    }
    return null;
  }
  async function stopRunTask(id) {                     // 按 id 终止（可能不是当前正在查看日志的那个任务）
    if (!id) return;
    try {
      const r = await fetch("/api/run/stop", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: id }),
      });
      const d = await r.json();
      if (d.error) toast(d.error, "err");
    } catch (e) {
      toast("终止失败：" + (e.message || e), "err");
    }
  }

  /* 刷新后：若后端仍有前台任务在跑，「输出」面板显示的就是它的输出 ——
     接回 RUNBG，从 offset 0 回放历史，再继续实时推送（不然刷新后这块是空的）。 */
  function restoreFgOnLoad(tasks) {
    if (RUNBG.id) return;                              // 本次会话已在跟踪，不重复接管
    const fg = (tasks || []).filter(t => t.running && (t.mode || "fg") === "fg")[0];
    if (!fg) return;
    RUNBG.id = fg.id; RUNBG.offset = 0;
    RUNBG.name = fg.name || ""; RUNBG.target = fg.target || "";
    RUNBG.mode = "fg"; RUNBG.timeout = 0; RUNBG.args = ""; RUNBG.promoted = false;
    viewHist = null;
    if (typeof opAiReset === "function") opAiReset();            // 刷新接回：清掉上一次的 AI 分析结论
    $("opBody").innerHTML = ""; $("bpTitle").textContent = "";   // 接回时也先清空，不与旧内容累计
    histReattach(fg.target, fg.id, "fg");              // 刷新接回：认领已有记录，不新建（否则每刷新一次多一条）
    autoShowBottom("output");                          // 用户上次已关闭底部面板则不自动弹出（内容照常回放，重开后可见）
    opLine("$ " + fg.command + "    （工作目录：" + fg.cwd + "）", "op-cmd");
    opLine("  pid " + (fg.pid || "-") + " · 刷新前就在运行，已接回输出并继续跟踪", "op-dim");
    bpKillMode();
    fgStream();                                        // offset 0：回放历史 + 继续推送
    syncRunButtons();
  }
  window.restoreFgOnLoad = restoreFgOnLoad;

  // F5 前台运行：输出走「输出」面板（会结束的脚本，打印完就退出）
  // opts.quiet=true：启动后不自动弹出底部面板（在「后台任务」面板点启动 / 重启时用，
  // 输出看该面板右侧的实时日志；底部面板本来开着就照常写进去，只是不再抢着弹出来）。
  function startRunStream(d, target, mode, argsStr, opts) {
    const quiet = !!(opts && opts.quiet);
    if (typeof opAiReset === "function") opAiReset();   // 新一轮运行：收起并清空上次的 AI 分析结论
    RUNBG.id = d.id; RUNBG.offset = 0;
    RUNBG.name = baseName(target); RUNBG.target = target;
    RUNBG.mode = mode; RUNBG.timeout = d.timeout || 0; RUNBG.args = argsStr || "";
    RUNBG.promoted = false;
    closeLogTabsForTarget(target, d.id);               // 同一文件的旧日志标签先关掉，避免堆积
    syncRunButtons();                                  // 启动按钮变成 ⏸
    if (mode === "fg") {
      viewHist = null;
      $("opBody").innerHTML = ""; $("bpTitle").textContent = "";   // 每次运行先清空，不与上次累计
      if (typeof opFindReset === "function") opFindReset();
      histAdd(target, d.id, "fg");                     // 新建运行记录（右侧悬浮列表）
      if (!quiet) toggleBottom(true, "output");
      opLine("$ " + d.command + "    （工作目录：" + d.cwd + "）", "op-cmd");
      opLine("  pid " + d.pid + " · 超时提醒 " + (d.timeout || 0) + "s（到点只提醒，不会自动转后台或终止；可点右上「↓」手动转后台）", "op-dim");
      bpKillMode();
      fgStream();
      return;
    }
    // 后台运行：生成「任务名」日志标签并实时推送
    RUNBG.id = d.id; RUNBG.name = baseName(target);
    histAdd(target, d.id, "bg");                       // 后台运行也进运行记录
    ensureLogTab({ id: d.id, name: baseName(target), target: target }, false, quiet);
    logPush(d.id, "▶ 后台运行：" + baseName(target) + "（pid " + d.pid + "）· 点右上 ⊘ 可终止", "op-cmd");
    bpKillMode();
    streamLog(d.id);
    loadRunnerList({ silent: true });                  // 同步「后台任务」面板与角标
  }

  // 前台运行的 SSE 流：行写「输出」面板；若超时转后台，后续切到日志标签
  function fgStream() {
    clearTimeout(RUNBG.timer);
    if (!RUNBG.id) return;
    if (!window.EventSource) { fgPoll(); return; }
    const tid = RUNBG.id;
    let es;
    try {
      es = new EventSource("/api/run/stream?id=" + encodeURIComponent(tid) + "&offset=" + RUNBG.offset);
    } catch (e) { fgPoll(); return; }
    RUNBG.es = es;
    es.onmessage = ev => {
      if (tid !== RUNBG.id) { try { es.close(); } catch (e) { /* 忽略 */ } return; }
      let d; try { d = JSON.parse(ev.data); } catch (e) { return; }
      applyFgData(d);
    };
    es.onerror = () => {
      try { es.close(); } catch (e) { /* 忽略 */ }
      if (RUNBG.es === es) RUNBG.es = null;
      if (tid !== RUNBG.id) return;
      RUNBG.timer = setTimeout(fgPoll, 500);
    };
  }

  function fgPoll() {
    clearTimeout(RUNBG.timer);
    if (!RUNBG.id) return;
    const tid = RUNBG.id;
    fetch("/api/run/log?id=" + encodeURIComponent(tid) + "&offset=" + RUNBG.offset)
      .then(r => r.json())
      .then(d => {
        if (tid !== RUNBG.id) return;
        if (applyFgData(d)) return;
        RUNBG.timer = setTimeout(fgPoll, 400);
      })
      .catch(e => {
        if (tid !== RUNBG.id) return;
        opLine("✘ 读取运行输出失败：" + (e.message || e), "op-err");
        bgReset();
      });
  }

  // 前台运行的一帧数据：写「输出」面板；超时转后台时把任务转给日志标签
  function applyFgData(d) {
    if (d.error) { opLine("✘ " + d.error, "op-err"); bgReset(); return true; }
    RUNBG.offset = d.offset;
    (d.lines || []).forEach(l => opLine(l.m, runLineClass(l.c)));
    if (d.mode) RUNBG.mode = d.mode;
    if (d.mode === "bg" && !RUNBG.promoted) {
      // 转后台（由用户点右上「↓」手动触发）：建日志标签接续跟踪，输出面板保留已打印内容
      RUNBG.promoted = true;
      ensureLogTab({ id: RUNBG.id, name: RUNBG.name, target: RUNBG.target });
      logPush(RUNBG.id, "⏱ 已转为后台运行，后续日志请看「运行日志」标签", "op-head");
      streamLog(RUNBG.id);
      bpKillMode();                                    // 已转后台 → 收起「转后台」按钮
      syncRunButtons();                                // 前台转后台，按钮保持 ⏸
    }
    if (d.done) {
      const okExit = d.exit_code === 0;
      histFinish(d.exit_code);                         // 运行记录标记结束状态
      if (typeof window.svcTaskEnded === "function") window.svcTaskEnded();   // 一键隧道：后端已自动关闭，收起按钮与本地缓存
      opLine((okExit ? "✔ " : "✘ ") + "进程已退出，代码 " + d.exit_code +
             " · 用时 " + d.duration + "s", okExit ? "op-ok op-result" : "op-err op-result");
      // 运行完：把本次输出交给「AI 分享项目报错」浮框（仅报错时自动弹出）
      if (typeof opAiOnFinish === "function") {
        const lines = (curHist ? curHist.buf : []).map(l => l.m).join("\n");
        opAiOnFinish({
          target: RUNBG.target, name: RUNBG.name, exit_code: d.exit_code,
          duration: d.duration, stopped: !!(d.stopped_by_user || d.timed_out), lines: lines,
        });
      }
      toast(okExit ? "运行完成" : "运行结束（退出码 " + d.exit_code + "）", okExit ? "ok" : "warn");
      bgReset();
      loadRunnerList({ silent: true });
      return true;
    }
    return false;
  }

  async function runBackground(argsStr) {
    if (!active || !active.cm || active.diff) { toast("请先打开一个可运行的文件", "warn"); return; }
    const target = active.displayPath || active.path;
    const ext = getExt(target);
    if (!RUN_LABELS[ext]) { toast("暂不支持直接运行 ." + ext + " 文件", "warn"); return; }
    if (active.dirty) {
      const ok = await uiConfirm("运行前保存", "文件有未保存的修改，是否先保存再运行？", "保存并运行", false);
      if (!ok) return;
      try { await saveQuiet(active); } catch (e) { toast("保存失败：" + (e.message || e), "err"); return; }
    }
    try {
      const r = await fetch("/api/run", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: target, args: argsStr || "", background: true }),
      });
      const d = await r.json();
      if (d.error) { toast("启动失败：" + d.error, "err"); return; }
      startRunStream(d, target, "bg", argsStr);
      toast("已在后台运行：" + RUNBG.name, "ok");
    } catch (e) {
      toast("启动失败：" + (e.message || e), "err");
    }
  }

  async function stopBackground(silent) {
    const id = activeKillId();
    if (!id) { if (!silent) toast("当前没有正在运行的程序", "warn"); return; }
    try {
      const r = await fetch("/api/run/stop", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id }),
      });
      const d = await r.json();
      if (d.error) { toast(d.error, "err"); return; }
      if (!silent) toast("已发送终止信号…", "warn");
    } catch (e) {
      toast("终止失败：" + (e.message || e), "err");
    }
  }

  function loadRuntimes() {
    fetch("/api/run/runtimes").then(r => r.json()).then(d => {
      const items = d.runtimes || [];
      const avail = items.filter(x => x.available);
      $("runRuntimes").textContent = avail.length
        ? "可用：" + avail.map(x => x.label).join(" / ")
        : "未检测到可用的解释器（Python / Node / Bash 等）";
      const list = $("runList");
      list.innerHTML = "";
      items.forEach(it => {
        const row = document.createElement("div");
        row.className = "run-item";
        row.title = it.available ? it.path : "未安装";
        row.innerHTML = '<span class="dot' + (it.available ? "" : " off") + '"></span>' +
          '<span>' + esc(it.label) + '</span>' +
          '<span class="run-exe">' + esc(it.exts.map(e => "." + e).join(" ")) + '</span>';
        list.appendChild(row);
      });
      const more = document.createElement("div");
      more.className = "run-item";
      more.style.cursor = "pointer";
      more.innerHTML = '<i class="bi bi-cpu"></i> <span>运行环境管理…</span>';
      more.onclick = openEnvPanel;
      list.appendChild(more);
    }).catch(() => { $("runRuntimes").textContent = "运行时检测失败"; });
  }

