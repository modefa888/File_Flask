  /* ==================================================================
     定时任务（参考青龙面板）：
       · 侧栏列出所有任务，可启用 / 停用、立即运行、停止、编辑、删除；
       · 任务类型三选一：Shell 命令 / 代码片段（python·node·bash）/ AI 固定提示词；
       · 编辑器里校验 cron 表达式并实时显示「下次运行时间」；
       · 每次执行都留一条记录（状态 / 退出码 / 耗时），可回看完整日志。
     后端：/api/cron/*（services/ide/cronsvc.py 每 5s 扫描一次调度）。
     var 声明，避免 showPanel 提前调用时命中 TDZ。
     ================================================================== */
  var CRON = { timer: null, tasks: [], editing: null, runs: [], runTask: null, logRun: null, logOffset: 0, logTimer: null,
              chanCfg: null, editChRaw: "", editKind: "command", tplTarget: null, tryFields: null,
              trySnap: null, notifyTpl: null, notifyRun: null,
              prevCh: "", prevText: null, webCfg: null };

  const CRON_PRESETS = [
    ["每分钟", "* * * * *"], ["每 5 分钟", "*/5 * * * *"], ["每 30 分钟", "*/30 * * * *"],
    ["每小时", "0 * * * *"], ["每天 0 点", "0 0 * * *"], ["每天 9 点", "0 9 * * *"],
    ["每周一 9 点", "0 9 * * 1"], ["每月 1 号", "0 0 1 * *"],
  ];
  const CRON_STATUS = {
    running: ["执行中", "run"], success: ["成功", "ok"], fail: ["失败", "bad"],
    killed: ["已停止", "bad"], timeout: ["超时", "warn"],
  };
  /* 任务级「通知内容」：值必须与后端 crondb.NOTIFY_MODES 一致 */
  const CRON_TASK_NOTIFY_MODES = [
    ["status", "仅执行结果"],
    ["output", "执行结果 + 脚本输出"],
    ["output_only", "仅脚本输出"],
    ["custom", "自定义模板"],
  ];
  /* 任务级自定义模板可用变量（与后端 cronsvc._notify_parts 的 vars_ 对应） */
  const CRON_TASK_NOTIFY_VARS = [
    ["task", "任务名称", "任务名称"],
    ["event", "事件：执行失败 / 执行超时 / 执行成功", "事件"],
    ["status", "状态：成功 / 失败 / 超时", "状态"],
    ["exit", "退出码", "退出码"],
    ["duration", "耗时（如 3.2s）", "耗时"],
    ["attempt", "重试进度（如 第 1/3 次）", "重试进度"],
    ["run", "执行记录 ID", "执行记录 ID"],
    ["date", "日期 YYYY-MM-DD", "日期"],
    ["time", "时间 HH:MM", "时间"],
    ["output", "脚本输出（末尾若干行，受「输出行数」限制）", "脚本输出"],
  ];
  /* 任务级「通知渠道」：值必须与后端 crondb.NOTIFY_CHANNELS 一致。
     任务里只列「设置 → 定时任务通知」已启用的渠道，可以只发其中几个；
     未指定（空）= 跟随通知设置里的全部已启用渠道。 */
  const CRON_TASK_NOTIFY_CHANNELS = [
    ["desktop", "桌面通知", "bi-bell"],
    ["email", "邮件", "bi-envelope"],
    ["dingtalk", "钉钉机器人", "bi-chat-dots"],
    ["telegram", "Telegram", "bi-telegram"],
    ["pushplus", "PushPlus", "bi-wechat"],
    ["web", "网页版", "bi-globe2"],
  ];
  /* ==================================================================
     自定义下拉框：原生 <select> 留作数据源（.value / change 全部照旧），
     收起态与菜单换成自绘样式。弹框里的「系统动作」选项是异步填充的，
     用 cdlSelRebuild() 重建菜单。
     ================================================================== */
  function cdlSelSync(sel) {
    const wrap = sel && sel._cdlWrap;
    if (!wrap) return;
    const opt = sel.options[sel.selectedIndex] || null;
    const tx = wrap.querySelector(".cdl-sel-tx");
    if (tx) tx.textContent = opt ? String(opt.textContent || "").trim() : "";
    const dis = !!sel.disabled;
    wrap.classList.toggle("disabled", dis);
    const btn = wrap.querySelector(".cdl-sel-btn");
    if (btn) { btn.disabled = dis; btn.setAttribute("aria-disabled", dis ? "true" : "false"); }
    wrap.querySelectorAll(".cdl-sel-opt").forEach(function (b) {
      const on = b.dataset.v === sel.value;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
  }
  function cdlSelFill(sel, menu) {
    menu.innerHTML = "";
    Array.from(sel.options).forEach(function (o) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "cdl-sel-opt";
      b.dataset.v = o.value;
      b.setAttribute("role", "option");
      b.innerHTML = '<span>' + esc(String(o.textContent || "").trim()) + '</span>' +
        '<i class="bi bi-check2"></i>';
      if (o.disabled) b.disabled = true;
      menu.appendChild(b);
    });
  }
  function cdlSelRebuild(sel) {
    const wrap = sel && sel._cdlWrap;
    if (!wrap) return;
    cdlSelFill(sel, wrap.querySelector(".cdl-sel-menu"));
    cdlSelSync(sel);
  }
  function cdlSelUpgrade(root) {
    const scope = root || document.getElementById("cronView");
    if (!scope || !scope.querySelectorAll) return;
    scope.querySelectorAll("select").forEach(function (sel) {
      if (sel._cdlWrap) { cdlSelSync(sel); return; }
      const wrap = document.createElement("div");
      wrap.className = "cdl-sel";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "cdl-sel-btn";
      btn.setAttribute("aria-haspopup", "listbox");
      btn.setAttribute("aria-expanded", "false");
      btn.innerHTML = '<span class="cdl-sel-tx"></span><i class="bi bi-chevron-down"></i>';
      const menu = document.createElement("div");
      menu.className = "cdl-sel-menu";
      menu.setAttribute("role", "listbox");
      cdlSelFill(sel, menu);
      wrap.appendChild(btn);
      wrap.appendChild(menu);
      sel.parentNode.insertBefore(wrap, sel.nextSibling);
      sel.classList.add("cdl-sel-native");
      sel.tabIndex = -1;
      sel._cdlWrap = wrap;
      sel._cdlSync = function () { cdlSelSync(sel); };
      wrap._cdlSel = sel;
      sel.addEventListener("change", function () { cdlSelSync(sel); });
      const field = sel.closest("label");
      if (field) {
        field.classList.add("cdl-sel-field");
        field.addEventListener("click", function (e) {
          if (e.target.closest(".cdl-sel") || sel.disabled) return;
          e.preventDefault();
          if (wrap.classList.contains("open")) cdlSelCloseOne(wrap);
          else cdlSelOpen(wrap);
        });
      }
      cdlSelSync(sel);
    });
  }
  function cdlSelCloseOne(wrap) {
    if (!wrap) return;
    wrap.classList.remove("open", "up");
    const btn = wrap.querySelector(".cdl-sel-btn");
    if (btn) btn.setAttribute("aria-expanded", "false");
    wrap.querySelectorAll(".cdl-sel-opt.kb").forEach(function (b) { b.classList.remove("kb"); });
  }
  function cdlSelCloseAll(except) {
    document.querySelectorAll(".cdl-sel.open").forEach(function (w) {
      if (w !== except) cdlSelCloseOne(w);
    });
  }
  /* 菜单按最长选项自适应宽度，长文案不会被省略号截断；最多 360px 且不超出屏幕 */
  function cdlSelMenuWidth(menu, btnWidth) {
    const opt = menu.querySelector(".cdl-sel-opt");
    const ctx = document.createElement("canvas").getContext("2d");
    if (ctx && opt) ctx.font = getComputedStyle(opt).font || "12px sans-serif";
    let w = 0;
    menu.querySelectorAll(".cdl-sel-opt > span").forEach(function (sp) {
      if (ctx) w = Math.max(w, ctx.measureText(sp.textContent || "").width);
    });
    const cap = Math.max(120, Math.min(360, window.innerWidth - 16));
    return Math.min(cap, Math.max(Math.round(btnWidth), Math.ceil(w) + 72, 120));
  }
  function cdlSelOpen(wrap) {
    const sel = wrap._cdlSel;
    if (!sel || sel.disabled) return;
    cdlSelSync(sel);
    cdlSelCloseAll(wrap);
    const btn = wrap.querySelector(".cdl-sel-btn");
    const menu = wrap.querySelector(".cdl-sel-menu");
    wrap.classList.add("open");
    btn.setAttribute("aria-expanded", "true");
    const r = btn.getBoundingClientRect();
    const width = cdlSelMenuWidth(menu, r.width);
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
    const cur = menu.querySelector(".cdl-sel-opt.on") || menu.querySelector(".cdl-sel-opt");
    if (cur) cur.classList.add("kb");
  }
  document.addEventListener("click", function (e) {
    const t = e.target;
    if (!t || !t.closest) { cdlSelCloseAll(); return; }
    const opt = t.closest(".cdl-sel-opt");
    if (opt && !opt.disabled) {
      const wrap = opt.closest(".cdl-sel");
      const sel = wrap && wrap._cdlSel;
      if (sel) {
        sel.value = opt.dataset.v;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
        cdlSelSync(sel);
      }
      cdlSelCloseOne(wrap);
      return;
    }
    const btn = t.closest(".cdl-sel-btn");
    if (btn) {
      const wrap = btn.closest(".cdl-sel");
      if (!wrap) return;
      if (wrap.classList.contains("open")) cdlSelCloseOne(wrap);
      else cdlSelOpen(wrap);
      return;
    }
    if (t.closest(".cdl-sel-field")) return;
    if (!t.closest(".cdl-sel")) cdlSelCloseAll();
  });
  document.addEventListener("keydown", function (e) {
    const open = document.querySelector(".cdl-sel.open");
    if (!open) return;
    const opts = Array.from(open.querySelectorAll(".cdl-sel-opt:not([disabled])"));
    const cur = open.querySelector(".cdl-sel-opt.kb");
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopPropagation();
      cdlSelCloseOne(open);
      const b = open.querySelector(".cdl-sel-btn");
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
    if (t && t.nodeType === 1 && t.closest && t.closest(".cdl-sel-menu")) return;
    cdlSelCloseAll();
  }, true);
  window.addEventListener("resize", function () { cdlSelCloseAll(); });

  function cronTaskChannelName(key) {
    const hit = CRON_TASK_NOTIFY_CHANNELS.find(c => c[0] === key);
    return hit ? hit[1] : key;
  }
  /* 把文本里的 http(s) 地址变成可点链接（网页版通知的地址就靠它） */
  function cronLinkify(text) {
    return esc(text).replace(/(https?:\/\/[^\s<]+)/g,
      '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
  }
  /* 网页版通知的地址藏在 detail 里（"已生成：http://…"），这里抠出来供一键复制 */
  function cronWebUrlOf(detail) {
    const m = String(detail || "").match(/https?:\/\/[^\s"'<>]+/);
    return m ? m[0] : "";
  }
  /* 复制一段文本（剪贴板不可用时退回 textarea 方案） */
  function cronCopyText(text, okMsg) {
    if (!text) { toast("没有可复制的地址", "warn"); return; }
    const done = () => toast(okMsg || ("已复制：" + text), "ok");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => cronTryCopyFallback(text, done));
    } else {
      cronTryCopyFallback(text, done);
    }
  }
  /* 通知记录里的点击：网页版渠道 / 复制按钮 → 复制地址；其余区域 → 展开明细 */
  function cronNotifyAreaClick(e) {
    const closest = sel => (e.target && e.target.closest ? e.target.closest(sel) : null);
    const copyBtn = closest("[data-copy-web]");
    if (copyBtn) {
      e.stopPropagation();
      cronCopyText(copyBtn.dataset.copyWeb, "网页通知地址已复制，可直接粘贴到浏览器");
      return;
    }
    const webChip = closest(".cr-nf-ch.has-url");
    if (webChip) {                                 // 点「网页版」= 新标签页打开通知页
      e.stopPropagation();
      const u = webChip.dataset.webUrl;
      if (u) window.open(u, "_blank", "noopener");
      return;
    }
    const hit = closest(".cr-nf-chs, .cr-nf-body");
    if (hit) hit.parentElement.classList.toggle("open");
  }
  /* 任务类型：命令 / 代码片段 / AI 提示词 / 系统接口（值必须与后端 crondb.KINDS 一致） */
  const CRON_TASK_KINDS = [
    ["command", "Shell 命令", "bi-terminal"],
    ["code", "代码片段", "bi-code-slash"],
    ["ai", "AI 提示词", "bi-stars"],
    ["system", "系统接口", "bi-plug"],
  ];
  /* 代码片段支持的语言（值必须与后端 crondb.LANGS 一致） */
  const CRON_CODE_LANGS = [
    ["python", "Python"],
    ["node", "Node.js"],
    ["bash", "Shell"],
  ];
  /* 固定提示词预设：适合「每天学一点」这类不需要外部输入的任务，点一下填进输入框 */
  const CRON_AI_PRESETS = [
    ["每日知识点", "请挑一个后端 / 前端开发里容易被忽视但很重要的知识点（避开烂大街的面试题），" +
      "按「结论 → 原理 → 代码示例 → 常见坑」四段式讲清楚，控制在 600 字以内。"],
    ["英文技术表达", "请给出 5 个程序员日常沟通里高频的英文表达，每条包含：英文短语、中文释义、" +
      "一句真实场景例句，并指出中文母语者最容易用错的地方。"],
    ["算法小题", "请出一道中等难度的算法题（LeetCode 风格）：题目描述、输入输出示例、提示，" +
      "再给一段带注释的 Python 参考实现和时间 / 空间复杂度分析。不要直接剧透在最前面。"],
    ["代码审查清单", "请给出 8 条日常 Code Review 检查项，按「正确性 / 可读性 / 性能 / 安全」分类，" +
      "每条一句话说明该怎么看、常见反例是什么。"],
  ];
  /* AI 一键生成的示例描述：点一下填进输入框并直接生成 */
  const CRON_AI_SAMPLES = [
    "每天早上 8 点讲一道算法题，结果发到钉钉",
    "每天 9 点备份项目目录到 backup 文件夹",
    "每周一 10 点统计昨天日志里的报错条数",
  ];
  /* 当前编辑中的任务类型（弹窗里切换用，保存 / 试运行时读取） */
  const cronEditKind = () => CRON.editKind || "command";
  function cronKindLabel(kind) {
    const hit = CRON_TASK_KINDS.find(k => k[0] === kind);
    return hit ? hit[1] : "Shell 命令";
  }
  function cronLangLabel(lang) {
    const hit = CRON_CODE_LANGS.find(l => l[0] === lang);
    return hit ? hit[1] : "Python";
  }
  /* 取当前编辑内容的「命令摘要」：AI 生成通知文案 / 预览等场景只关心它 */
  function cronCurrentCommandText() {
    const kind = cronEditKind();
    if (kind === "code") {
      const code = $("cronCode") ? $("cronCode").value : "";
      return "[" + cronLangLabel($("cronLang") ? $("cronLang").value : "python") + " 代码] " +
        code.split("\n").filter(l => l.trim()).length + " 行";
    }
    if (kind === "ai") {
      const p = $("cronPrompt") ? $("cronPrompt").value.trim() : "";
      return "AI 提示词：" + (p.length > 120 ? p.slice(0, 120) + "…" : p);
    }
    return $("cronCmd") ? $("cronCmd").value.trim() : "";
  }
  /* 渲染渠道 chips（CRON.chanCfg 来自 /api/cron/settings 的 notify.channels） */
  function cronTaskChannelsRender() {
    const box = $("cronNotifyChannels");
    if (!box) return;
    if (!CRON.chanCfg) {                            // 还没拿到 / 读取失败：保持原值不动
      box.dataset.ready = "0";
      box.innerHTML = '<span class="cd-ch-empty">渠道配置读取失败，' +
        '<a href="javascript:void(0)" id="cronNotifyChRetry">重试</a>（保存时会保持原设置）</span>';
      const rt = $("cronNotifyChRetry");
      if (rt) rt.onclick = () => { box.innerHTML = '<span class="cd-ch-empty">加载中…</span>'; cronTaskChannelsLoad(); };
      cronTaskChannelsSync();
      return;
    }
    const enabled = CRON.chanCfg;
    const avail = CRON_TASK_NOTIFY_CHANNELS.filter(c => enabled[c[0]]);
    box.dataset.ready = "1";
    if (!avail.length) {                            // 全局一个都没开：提示去设置里开
      box.innerHTML = '<span class="cd-ch-empty">「设置 → 定时任务通知」里还没有启用任何渠道，' +
        '<a href="javascript:void(0)" id="cronNotifyChGo">去开启</a></span>';
      const go = $("cronNotifyChGo");
      if (go) go.onclick = () => {
        cronCloseModal();
        if (typeof cronOpenSettings === "function") cronOpenSettings();
      };
      cronTaskChannelsSync();
      return;
    }
    const raw = String(CRON.editChRaw || "").split(",").filter(Boolean);
    // 任务没指定过 = 全选；指定过的只勾其中仍然启用的
    let picked = raw.length ? raw.filter(k => enabled[k]) : avail.map(c => c[0]);
    if (!picked.length) picked = avail.map(c => c[0]);
    box.innerHTML = avail.map(([key, name, icon]) =>
      '<button type="button" class="cd-chip' + (picked.indexOf(key) >= 0 ? " on" : "") + '" data-cch="' + key + '">' +
        '<i class="bi ' + icon + '"></i>' + esc(name) + '</button>').join("");
    box.querySelectorAll(".cd-chip").forEach(b => {
      b.onclick = () => { b.classList.toggle("on"); cronTaskChannelsSync(); };
    });
    cronTaskChannelsSync();
  }
  function cronTaskChannelsSync() {
    const box = $("cronNotifyChannels");
    const hint = $("cronNotifyChHint");
    if (!box || !hint) return;
    const chips = [...box.querySelectorAll(".cd-chip")];
    if (!chips.length) { hint.textContent = ""; return; }
    const on = chips.filter(c => c.classList.contains("on")).length;
    hint.textContent = on === chips.length
      ? "发送到全部已启用渠道（共 " + chips.length + " 个）。"
      : (on === 0
        ? "一个都没勾：仍按全部已启用渠道发送；要完全不发请关掉上面的「执行后发送通知」。"
        : "只发送到勾选的 " + on + " / " + chips.length + " 个渠道。");
    // 勾了网页版：说明地址在哪拿、会影响哪些渠道
    if (chips.some(c => c.dataset.cch === "web" && c.classList.contains("on"))) {
      hint.textContent += " 网页版会生成 /n/… 页面（正文按 Markdown 渲染，任务详情右上角可复制地址），" +
        "同时其它渠道的正文末尾会自动附上这个地址。";
    }
    if (typeof cronTryPreview === "function") cronTryPreview();   // 渠道一变，预览 tab 跟着变
  }
  function cronTaskChannelsLoad() {
    if (CRON.chanCfg) cronTaskChannelsRender();     // 先用上次拿到的渲染，避免闪烁
    // 每次都拉一遍：「设置 → 定时任务通知」里可能刚改过渠道 / 全局模板
    fetch("/api/cron/settings").then(r => r.json()).then(d => {
      const nf = (d && d.notify) || {};
      // 全局模板：任务模板留空时「通知预览」要用它（与真实发送的回退逻辑一致）
      if (nf.template && typeof nf.template === "object") CRON.notifyTpl = nf.template;
      // 网页版配置：预览里的页面地址 / 保留天数要用
      if (nf.web && typeof nf.web === "object") CRON.webCfg = nf.web;
      const ch = nf.channels;
      if (ch && typeof ch === "object") {
        CRON.chanCfg = ch;
        cronTaskChannelsRender();
        // 大页详情里的「通知渠道 / 未通知」要按全局已启用渠道判断：配置一回来就重绘一次
        if ($("cvDetail")) cronViewPaintDetail(true);
      }
    }).catch(() => { if (!CRON.chanCfg) cronTaskChannelsRender(); });
  }
  /* 收集当前勾选的渠道：null = 界面没就绪（保存时沿用原值），"" = 跟随通知设置 */
  function cronTaskChannelsValue() {
    const box = $("cronNotifyChannels");
    if (!box || box.dataset.ready !== "1") return null;
    const chips = [...box.querySelectorAll(".cd-chip")];
    if (!chips.length) return null;
    const on = chips.filter(c => c.classList.contains("on")).map(c => c.dataset.cch);
    return (on.length === 0 || on.length === chips.length) ? "" : on.join(",");
  }
  /* 切换「通知内容」时，按模式显示输出行数 / 自定义模板 */
  function cronTaskNotifySync() {
    const sel = $("cronNotifyContent");
    if (!sel) return;
    cdlSelSync(sel);                            // 值 / 禁用态可能被代码改过，先对齐文案
    const chk = $("cronNotify");
    const on = chk ? chk.checked : true;
    const mode = sel.value;
    const linesEl = $("cronNotifyLines");
    const linesWrap = linesEl && linesEl.closest ? linesEl.closest(".cd-notify-lines") : null;
    const tplRow = $("cronNotifyTplRow");
    const hint = $("cronNotifyHint");
    const chEl = $("cronNotifyChannels");
    const chWrap = chEl && chEl.closest ? chEl.closest(".cd-ch") : null;   // 渠道多选块
    if (sel) sel.disabled = !on;                    // 关掉通知后内容选择也置灰，避免以为仍在生效
    if (linesWrap) linesWrap.style.display = (on && mode !== "status") ? "" : "none";
    if (tplRow) tplRow.style.display = (on && mode === "custom") ? "" : "none";
    if (chWrap) chWrap.style.display = on ? "" : "none";
    if (hint) {
      hint.textContent = !on
        ? "关闭后该任务不再发送任何执行通知（「设置 → 定时任务通知」里的开关仍会生效）。"
        : (mode === "status"
          ? "只发送任务名 + 成功 / 失败 + 退出码 + 耗时，不包含脚本输出。"
          : (mode === "custom"
            ? "用下面的模板决定通知内容，可用 {output} 引用脚本输出；留空则回退到全局模板。"
            : "会把命令最后几行输出一起发到通知渠道（桌面 / 邮件 / 钉钉 / Telegram / PushPlus）。"));
    }
    cronTryPreview();                                // 切到 / 离开自定义模板时同步预览显隐
  }

  function cronStatusInfo(s) { return CRON_STATUS[s] || [s || "-", ""]; }
  function cronFmtTime(ts) {
    if (!ts) return "-";
    const d = new Date(ts * 1000), p2 = n => String(n).padStart(2, "0");
    return (d.getMonth() + 1) + "-" + p2(d.getDate()) + " " + p2(d.getHours()) + ":" + p2(d.getMinutes()) + ":" + p2(d.getSeconds());
  }
  function cronFmtDur(ms) {
    ms = Math.max(0, Math.round(ms || 0));
    if (ms < 1000) return ms + "ms";
    if (ms < 60000) return (ms / 1000).toFixed(1) + "s";
    const m = Math.floor(ms / 60000);
    return m + "m" + Math.round((ms % 60000) / 1000) + "s";
  }
  function cronAct(url, body) {
    return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
                        body: JSON.stringify(body || {}) })
      .then(r => r.json()).catch(() => ({ error: "请求失败" }));
  }

  /* ---------- 列表 ---------- */
  async function loadCron(opts) {
    try {
      const r = await fetch("/api/cron/tasks");
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      CRON.tasks = d.tasks || [];
      cronSetBadge(CRON.tasks.length, d.running || 0);
      renderCronList();
      // 编辑区大页也开着时：只刷新统计与表格，保留详情里的日志与滚动位置
      if (typeof cronViewPaintHead === "function" && $("cvTbody")) {
        cronViewPaintHead(); cronViewPaintRows();
      }
    } catch (e) {
      const hint = $("cronHint");
      if (hint && !(opts && opts.silent)) hint.textContent = "读取定时任务失败：" + (e.message || e);
    }
  }
  /* ---------- 活动栏角标：定时任务数量 ----------
     只统计「已启用」的任务个数，停用的不计入；
     悬停提示再给出「启用 N 个 / 共 M 个 · K 个执行中」。 */
  function cronSetBadge(total, running) {
    const el = $("actCronBadge");
    if (!el) return;
    const list = CRON.tasks || [];
    const n = list.filter(x => x.enabled).length;
    const all = list.length;
    const run = (running == null) ? list.filter(x => x.running).length : running;
    if (n > 0) { el.textContent = n > 99 ? "99+" : n; el.style.display = ""; }
    else el.style.display = "none";
    const act = el.closest ? el.closest(".act") : null;
    if (act) {                                       // 悬停提示补上数量，原始标题只记一次
      if (!act.dataset.baseTitle) act.dataset.baseTitle = act.title || "";
      act.title = n
        ? act.dataset.baseTitle + "（启用 " + n + " 个 / 共 " + all + " 个" + (run > 0 ? " · " + run + " 个执行中" : "") + "）"
        : act.dataset.baseTitle;
    }
  }
  /* 编辑区「定时任务管理面板」刷新时同步角标。
     注：以前只有调用处没有这个定义，抛出的 ReferenceError 会被外层 catch 静默吞掉，
     表现为大页里增删任务后角标不更新。 */
  function cronUpdateBadge() { cronSetBadge(); }
  function renderCronList() {
    const box = $("cronList");
    if (!box) return;
    const list = CRON.tasks || [];
    /* 汇总行：与下载中心侧栏的 .dls-sum 同一套（共 N 个 · 启用 N · 运行中 N） */
    const sum = $("cronSum");
    if (sum) {
      const nOn = list.filter(x => x.enabled).length;
      const nRun = list.filter(x => x.running).length;
      sum.innerHTML = '<span>共 <b>' + list.length + '</b> 个</span>' +
        '<span>启用 <b>' + nOn + '</b></span>' +
        '<span>运行中 <b>' + nRun + '</b></span>';
    }
    if (!list.length) {
      box.innerHTML = '<div class="cron-empty"><i class="bi bi-alarm"></i>' +
        '<b>还没有定时任务</b>' +
        '<p>点上面的「新建任务」，用 cron 表达式设定运行时间（如 <code>0 9 * * *</code> 表示每天 9 点）。</p></div>';
      return;
    }
    box.innerHTML = "";
    list.forEach(t => {
      const st = t.running ? "running" : (t.last_status || "");
      const [sText, sCls] = st ? cronStatusInfo(st) : ["未运行", ""];
      const item = document.createElement("div");
      item.className = "cron-item" + (t.enabled ? "" : " off") + (t.running ? " running" : "");
      item.setAttribute("data-tid", t.id);
      item.innerHTML =
        '<div class="ci-top">' +
          '<label class="ci-switch" title="' + (t.enabled ? "已启用，点击停用" : "已停用，点击启用") + '">' +
            '<input type="checkbox" data-act="toggle"' + (t.enabled ? " checked" : "") + '><span></span></label>' +
          '<span class="ci-name" title="' + escAttr(t.name) + '">' + esc(t.name) + '</span>' +
          (sText ? '<span class="ci-st ' + sCls + '">' + esc(sText) + '</span>' : "") +
        '</div>' +
        '<div class="ci-cron"><i class="bi bi-clock-history"></i><code>' + esc(t.cron) + '</code>' +
          (t.next && t.next.length ? '<span class="ci-next" title="接下来的运行时间">下次 ' + esc(t.next[0]) + '</span>' : "") +
        '</div>' +
        '<div class="ci-cmd" title="' + escAttr(t.command) + '">' +
          (t.kind === "code" || t.kind === "ai" ? "" : "$ ") + esc(t.command) + '</div>' +
        '<div class="ci-meta">' +
          '<span class="ci-last">' +
            (t.last_at ? '上次 ' + cronFmtTime(t.last_at) + ' · ' + cronFmtDur(t.last_ms) : '从未运行过') +
          '</span>' +
          (t.last_at ? '<span class="ci-count">共 ' + (t.run_count || 0) + ' 次 · 成功 ' + (t.ok_count || 0) + '</span>' : '') +
        '</div>' +
        '<div class="ci-acts">' +
          (t.running
            ? '<button data-act="stop" class="ci-btn v-stop" title="停止本次执行"><i class="bi bi-stop-fill"></i></button>'
            : '<button data-act="run" class="ci-btn v-run" title="立即运行一次"><i class="bi bi-play-fill"></i></button>') +
          '<button data-act="runs" class="ci-btn v-log" title="执行记录与日志"><i class="bi bi-list-ul"></i></button>' +
          '<button data-act="edit" class="ci-btn v-edit" title="编辑任务"><i class="bi bi-pencil-square"></i></button>' +
          '<button data-act="del" class="ci-btn v-del" title="删除任务"><i class="bi bi-trash"></i></button>' +
        '</div>';
      const bind = (act, fn) => { const b = item.querySelector('[data-act="' + act + '"]'); if (b) b.onclick = fn; };
      bind("toggle", () => cronToggle(t));
      bind("run", () => cronRun(t));
      bind("stop", () => cronStop(t));
      bind("runs", () => cronOpenRuns(t));
      bind("edit", () => cronOpenEditor(t));
      bind("del", () => cronDelete(t));
      box.appendChild(item);
    });
  }

  /* ---------- 操作 ---------- */
  async function cronToggle(t) {
    const d = await cronAct("/api/cron/toggle", { id: t.id, enabled: !t.enabled });
    if (d.error) { toast(d.error, "err"); loadCron({ silent: true }); return; }
    t.enabled = d.task.enabled; t.next = d.task.next;
    renderCronList();
    toast(t.enabled ? "已启用：" + t.name : "已停用：" + t.name, "ok");
  }
  async function cronRun(t) {
    const d = await cronAct("/api/cron/run", { id: t.id });
    if (d.error) { toast(d.error, "err"); return; }
    toast("已开始执行：" + t.name, "ok");
    loadCron({ silent: true });
    // 执行记录浮层正开着这个任务：刷新到最新一次（刚启动的那条）并自动跟踪日志
    if (CRON.runTask && CRON.runTask.id === t.id) cronOpenRuns(t, false);
  }
  async function cronStop(t) {
    const d = await cronAct("/api/cron/stop", { id: t.id });
    if (d.error) { toast(d.error, "err"); return; }
    toast("已停止：" + t.name, "warn");
    loadCron({ silent: true });
  }
  async function cronDelete(t) {
    const ok = await uiConfirm("删除定时任务",
      "确定删除「" + t.name + "」吗？它的执行记录与日志文件会一起清掉，此操作不可撤销。", "删除", true);
    if (!ok) return;
    const d = await cronAct("/api/cron/delete", { id: t.id });
    if (d.error) { toast(d.error, "err"); return; }
    if (CRON.runTask && CRON.runTask.id === t.id) cronCloseModal();
    CRON.tasks = CRON.tasks.filter(x => x.id !== t.id);
    renderCronList();
    cronSetBadge();                                  // 任务少了一个：角标重算
    if (!CRON.tasks.length) renderCronList();
    toast("已删除：" + t.name, "ok");
  }

  /* ---------- 编辑器（浮层表单） ---------- */
  function cronEnsureModal() {
    let ov = $("cronModal");
    if (ov) return ov;
    ov = document.createElement("div");
    ov.className = "cron-modal-overlay";
    ov.id = "cronModal";
    ov.style.display = "none";
    document.body.appendChild(ov);
    ov.addEventListener("mousedown", (e) => { if (e.target === ov) cronCloseModal(); });
    return ov;
  }
  function cronCloseModal() {
    cronCloseOutputSpec();                            // 顺带收起「输出规范」浮层
    const ov = $("cronModal");
    if (ov) { ov.style.display = "none"; ov.innerHTML = ""; }
    clearTimeout(CRON.logTimer);
    CRON.logTimer = null;
    CRON.runTask = null; CRON.logRun = null;
  }
  /* t：编辑已有任务；prefill：新建时的预填内容（如从文件右键「添加定时任务」带过来） */
  function cronOpenEditor(t, prefill) {
    cronCloseOutputSpec();                            // 重开表单时先收起上一次的规范浮层
    const ov = cronEnsureModal();
    CRON.editing = t || null;
    const isNew = !t;
    const src = t || prefill || {};
    const val = (k, d) => {
      const v = src[k];
      return (v !== undefined && v !== null && v !== "") ? v : d;
    };
    // 任务类型：命令 / 代码片段 / AI 提示词
    const kind = CRON_TASK_KINDS.some(k => k[0] === src.kind) ? src.kind : "command";
    const lang = CRON_CODE_LANGS.some(l => l[0] === src.lang) ? src.lang : "python";
    CRON.editKind = kind;
    // 通知内容：默认「仅执行结果」+ 开启通知（与后端默认一致）
    const nOn = src.notify !== false && src.notify !== 0;
    const nMode = CRON_TASK_NOTIFY_MODES.some(m => m[0] === src.notify_content) ? src.notify_content : "status";
    const nLines = (src.notify_lines === 0 || src.notify_lines) ? src.notify_lines : 20;
    const nTitle = src.notify_title || "";
    const nBody = src.notify_body || "";
    // 通知渠道：原值（逗号分隔，空 = 跟随通知设置里的全部已启用渠道）
    CRON.editChRaw = String(src.notify_channels || "");
    CRON.tryFields = null;                           // 本次试运行解析出的 JSON 字段
    CRON.trySnap = null;                             // 本次试运行的输出快照（通知预览用）
    CRON.prevCh = "";                                // 通知预览默认看第一个渠道
    CRON.prevText = null;
    ov.innerHTML =
      '<div class="cron-dialog">' +
        '<div class="cd-head"><i class="bi bi-alarm"></i><span>' + (isNew ? "新建定时任务" : "编辑定时任务") + '</span>' +
          '<button class="cd-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="cd-body">' +
          '<div class="cd-aig" id="cronAiGenBox">' +
            '<div class="cd-aig-head"><i class="bi bi-magic"></i><span>AI 一键生成</span>' +
              '<span class="cd-aig-tip">用一句话描述，自动填好名称 / 类型 / 时间 / 内容</span></div>' +
            '<textarea id="cronAiDesc" rows="2" spellcheck="false" ' +
              'placeholder="例如：每天早上 8 点讲一道算法题，把结果发到钉钉"></textarea>' +
            '<div class="cd-aig-foot">' +
              '<div class="cd-presets cd-aig-samples" id="cronAiSamples">' + CRON_AI_SAMPLES.map((s, i) =>
                '<button type="button" data-i="' + i + '">' + esc(s) + '</button>').join("") + '</div>' +
              '<button type="button" class="cd-btn primary cd-aig-go" id="cronAiGen">' +
                '<i class="bi bi-stars"></i> 生成</button>' +
            '</div>' +
            '<div class="cd-hint" id="cronAiGenHint">生成后仍可手动修改任意字段；没配 AI 接口时会提示去设置里配。</div>' +
          '</div>' +
          '<div class="cd-fold">' +
            '<button type="button" class="cd-fold-btn" id="cronFoldBtn" ' +
              'title="折叠 / 展开下面的基础设置（不影响通知内容等其它模块）">' +
              '<i class="bi bi-chevron-up"></i><span>基础设置</span>' +
              '<span class="cd-fold-tip" id="cronFoldTip"></span></button>' +
          '</div>' +
          '<div class="cd-fold-body" id="cronFoldBody">' +
          '<div class="cd-row"><label>任务名称</label>' +
            '<input id="cronName" placeholder="例如：每日备份" value="' + escAttr(val("name", "")) + '"></div>' +
          '<div class="cd-row"><label>任务类型</label>' +
            '<div class="cd-kinds" id="cronKind">' + CRON_TASK_KINDS.map(k =>
              '<button type="button" data-kind="' + k[0] + '"' + (kind === k[0] ? ' class="on"' : "") +
                ' title="' + escAttr(k[1]) + '"><i class="bi ' + k[2] + '"></i>' + esc(k[1]) + '</button>').join("") +
            '</div>' +
            '<div class="cd-hint" id="cronKindHint"></div></div>' +
          '<div class="cd-kind-pane" id="cronPaneCommand"' + (kind === "command" ? "" : ' style="display:none"') + '>' +
            '<div class="cd-row cd-cmd-row">' +
              '<div class="cd-cmd-head"><label>执行命令</label>' +
                '<button type="button" class="cd-mini cd-pick-file" id="cronPickFile" ' +
                  'title="浏览服务器上的脚本文件，按类型自动填入命令与工作目录（会替换当前命令）">' +
                  '<i class="bi bi-folder2-open"></i> 选择运行文件</button></div>' +
              '<textarea id="cronCmd" rows="3" spellcheck="false" placeholder="例如：python /path/to/job.py &gt;&gt; out.log 2&gt;&amp;1">' +
                esc(val("command", "")) + '</textarea>' +
              '<div class="cd-hint">点「选择运行文件」可浏览服务器目录；选中脚本后自动填好解释器与路径，' +
                '工作目录为空时一并补上，仍可手动改命令。</div>' +
            '</div>' +
          '</div>' +
          '<div class="cd-kind-pane" id="cronPaneCode"' + (kind === "code" ? "" : ' style="display:none"') + '>' +
            '<div class="cd-row cd-code-row">' +
              '<label>代码语言</label>' +
              '<select id="cronLang" class="cd-select">' + CRON_CODE_LANGS.map(l =>
                '<option value="' + l[0] + '"' + (lang === l[0] ? " selected" : "") + '>' + esc(l[1]) + '</option>'
              ).join("") + '</select>' +
            '</div>' +
            '<div class="cd-row"><label>代码（保存后每次执行都会用对应解释器运行）</label>' +
              '<textarea id="cronCode" rows="10" spellcheck="false" class="cd-code" ' +
                'placeholder="# 例如&#10;import datetime&#10;print(\'cron ok\', datetime.datetime.now())">' +
                (kind === "code" ? esc(val("content", "")) : "") + '</textarea>' +
              '<div class="cd-hint">执行时会把代码写成任务目录下的脚本文件，用 ' +
                '<code>python</code> / <code>node</code> / <code>bash</code> 运行；工作目录取下面的「工作目录」。</div>' +
            '</div>' +
          '</div>' +
          '<div class="cd-kind-pane" id="cronPaneAi"' + (kind === "ai" ? "" : ' style="display:none"') + '>' +
            '<div class="cd-row"><label>固定提示词（到点把这段发给 AI）</label>' +
              '<textarea id="cronPrompt" rows="6" spellcheck="false" placeholder="例如：请用「结论 → 原理 → 代码示例 → 常见坑」讲一个后端知识点，控制在 600 字以内。">' +
                (kind === "ai" ? esc(val("content", "")) : "") + '</textarea>' +
              '<div class="cd-presets cd-ai-presets" id="cronAiPresets">' + CRON_AI_PRESETS.map((p, i) =>
                '<button type="button" data-k="' + i + '">' + esc(p[0]) + '</button>').join("") + '</div>' +
            '</div>' +
            '<div class="cd-row"><label>系统提示（可选，留空用内置）</label>' +
              '<textarea id="cronAiSys" rows="2" spellcheck="false" placeholder="例如：你是我的技术学习教练，回答要短、要能落地。">' +
                esc(val("ai_sys", "")) + '</textarea></div>' +
            '<div class="cd-hint">模型走「设置 → 系统 AI → 定时任务 AI 提示词」（未单独指定时跟随 AI 助手）；' +
              '输出会写进执行日志。想把内容直接推到微信 / 钉钉 / Telegram，' +
              '把下面的「通知内容」选成「仅脚本输出」即可。「超时」留 0 时按 180 秒上限。</div>' +
          '</div>' +
          '<div class="cd-kind-pane" id="cronPaneSystem"' + (kind === "system" ? "" : ' style="display:none"') + '>' +
            '<div class="cd-row"><label>系统接口动作</label>' +
              '<select id="cronSysAction" class="cd-select"><option value="">加载中…</option></select>' +
            '</div>' +
            '<div class="cd-hint">到点直接调用系统内置接口（如两个积分模块的全部签到），' +
              '不起子进程，输出写进执行日志；想把输出推到微信 / 钉钉 / Telegram，' +
              '把下面的「通知内容」选成「仅脚本输出」。自定义模板可用 ' +
              '{action} {ok} {total} {success} {already} {failed} {credit} {detail}（每账号一行）等变量。</div>' +
          '</div>' +
          '<div class="cd-row"><label>cron 表达式 <span class="cd-lbl-tip">分 时 日 月 周</span></label>' +
            '<div class="cd-cron-row"><input id="cronExpr" placeholder="0 9 * * *" spellcheck="false" autocomplete="off" value="' +
              escAttr(val("cron", "")) + '"><span class="cd-cron-tip" id="cronExprTip"></span></div>' +
            '<div class="cd-presets">' + CRON_PRESETS.map(([n, e]) =>
              '<button type="button" data-expr="' + escAttr(e) + '">' + esc(n) + '</button>').join("") + '</div></div>' +
          '<div class="cd-row2">' +
            '<div class="cd-row"><label>工作目录（可选）</label>' +
              '<input id="cronCwd" placeholder="' + escAttr(typeof ROOT !== "undefined" ? ROOT : "") + '" value="' +
                escAttr(val("cwd", "")) + '"></div>' +
            '<div class="cd-row cd-row-sm"><label>超时（秒，0 不限）</label>' +
              '<input id="cronTimeout" type="number" min="0" step="1" value="' + escAttr(val("timeout", 0)) + '"></div>' +
          '</div>' +
          '<div class="cd-row"><label>备注（可选）</label>' +
            '<input id="cronRemark" placeholder="给自己看的说明" value="' + escAttr(val("remark", "")) + '"></div>' +
          '</div>' +
          '<div class="cd-row cd-notify">' +
            '<div class="cd-notify-head">' +
              '<label>通知内容</label>' +
              '<span class="cd-nh-right">' +
                '<button type="button" class="cd-try-btn cd-out-spec" id="cronOutSpec" ' +
                  'title="查看脚本输出规范：按规范输出，通知里可直接引用字段">' +
                  '<i class="bi bi-braces"></i> 输出规范</button>' +
                '<button type="button" class="cd-try-btn" id="cronTryRun" title="用上面的命令试跑一次（不写执行记录、不发通知），先看看脚本输出什么">' +
                  '<i class="bi bi-play-circle"></i> 测试运行</button>' +
                '<label class="cd-check"><input type="checkbox" id="cronNotify"' + (nOn ? " checked" : "") +
                  '> 执行后发送通知</label>' +
              '</span>' +
            '</div>' +
            '<div class="cd-notify-row">' +
              '<select id="cronNotifyContent" class="cd-select">' +
                CRON_TASK_NOTIFY_MODES.map(m =>
                  '<option value="' + m[0] + '"' + (nMode === m[0] ? " selected" : "") + '>' + esc(m[1]) + '</option>'
                ).join("") +
              '</select>' +
              '<span class="cd-notify-lines"' + ((nOn && nMode !== "status") ? "" : ' style="display:none"') +
                '><label for="cronNotifyLines">末尾行数</label>' +
                '<input id="cronNotifyLines" type="number" min="0" max="200" step="1" value="' + escAttr(nLines) +
                  '" title="附带脚本输出时取日志末尾多少行（0 = 不限，仍受长度上限约束）"></span>' +
            '</div>' +
            '<div class="cd-ch">' +
              '<div class="cd-ch-head"><span>通知渠道</span>' +
                '<span class="cd-ch-tip">只列「设置 → 定时任务通知」里已启用的</span></div>' +
              '<div class="cd-chips" id="cronNotifyChannels"><span class="cd-ch-empty">加载中…</span></div>' +
              '<div class="cd-hint" id="cronNotifyChHint"></div>' +
            '</div>' +
            '<div class="cd-hint" id="cronNotifyHint">用「脚本输出」可把命令最后几行输出一起发到通知渠道（桌面 / 邮件 / 钉钉 / Telegram / PushPlus）。</div>' +
            '<div class="cd-try" id="cronTryBox" style="display:none">' +
              '<div class="cd-try-head">' +
                '<span class="cd-try-st" id="cronTryStatus"></span>' +
                '<span class="cd-spacer"></span>' +
                '<button type="button" class="cd-mini ai" id="cronTryAi" title="用 AI 根据这次输出生成一版好看的通知文案（保留 {task} 等变量）">' +
                  '<i class="bi bi-stars"></i> AI 生成文案</button>' +
                '<button type="button" class="cd-mini" id="cronTryToTpl" title="不用 AI：按万能公式一键生成自定义标题 + 正文（含状态、关键字段、脚本输出）">一键生成标题+正文</button>' +
                '<button type="button" class="cd-mini" id="cronTryCopy">复制输出</button>' +
                '<button type="button" class="cd-mini" id="cronTryClear">收起</button>' +
              '</div>' +
              '<pre class="cd-try-out scroll-thin" id="cronTryOut"></pre>' +
              '<div class="cd-hint" id="cronTryHint"></div>' +
            '</div>' +
          '</div>' +
          '<div class="cd-notify-tpl" id="cronNotifyTplRow"' +
            ((nOn && nMode === "custom") ? "" : ' style="display:none"') + '>' +
            '<div class="cd-row"><label>自定义标题（可选，留空 = 用「设置 → 定时任务通知」里的全局模板）</label>' +
              '<input id="cronNotifyTitle" placeholder="定时任务{event} · {task}" value="' + escAttr(nTitle) + '"></div>' +
            '<div class="cd-row"><label>自定义正文（可选，可用下方变量）</label>' +
              '<textarea id="cronNotifyBody" rows="3" spellcheck="false" placeholder="任务「{task}」{event}。&#10;{output}">' +
                esc(nBody) + '</textarea></div>' +
            '<div class="cd-nvars">' + CRON_TASK_NOTIFY_VARS.map(v =>
              '<button type="button" class="cd-nvar" data-var="{' + v[0] + '}" title="' + escAttr(v[2]) + '">{' +
                v[0] + '}</button>').join("") + '</div>' +
            '<div class="cd-nvars" id="cronJsonVars" style="display:none"></div>' +
            '<div class="cd-hint" id="cronJsonHint">脚本输出是 JSON 对象时，点上面的「测试运行」会把字段变成可点变量（如 {order_count}），发送通知时自动替换。</div>' +
            // 通知预览放在自定义标题 / 正文下面：改模板能立刻看到最终效果
            '<div class="cd-try-prev" id="cronTryPrev" style="display:none">' +
              '<div class="cd-try-prev-h"><i class="bi bi-send"></i> 通知预览' +
                '<div class="cd-prev-tabs" id="cronPrevTabs"></div></div>' +
              '<div class="cd-prev-stage" id="cronPrevStage"></div>' +
            '</div>' +
          '</div>' +
          '<label class="cd-check"><input type="checkbox" id="cronEnabled"' + (val("enabled", true) ? " checked" : "") +
            '> 创建后立即启用</label>' +
          '<div class="cd-err" id="cronFormErr"></div>' +
        '</div>' +
        '<div class="cd-foot">' +
          '<span class="cd-spacer"></span>' +
          '<button class="cd-btn" id="cronCancel">取消</button>' +
          '<button class="cd-btn primary" id="cronSave">保存</button>' +
        '</div>' +
      '</div>';
    ov.style.display = "flex";
    // 任务类型切换：只显示对应的输入区，并同步「测试运行」按钮文案
    const kindBtns = [...ov.querySelectorAll("#cronKind button")];
    const paneOf = { command: $("cronPaneCommand"), code: $("cronPaneCode"),
                     ai: $("cronPaneAi"), system: $("cronPaneSystem") };
    const kindHints = {
      command: "执行一条 shell 命令（支持多行，会用 bash -lc 在下面的工作目录里运行）。",
      code: "直接写代码：每次执行用对应解释器运行，输出会自动写进执行日志（不用自己重定向）。",
      ai: "固定提示词任务：到点把提示词发给 AI，输出写进执行日志；适合每日学习、知识点讲解、例行总结。",
      system: "系统级接口任务：到点直接调用系统内置功能（如全部签到），不起子进程，输出写进执行日志。",
    };
    const syncKind = () => {
      const cur = cronEditKind();
      kindBtns.forEach(b => b.classList.toggle("on", b.dataset.kind === cur));
      Object.keys(paneOf).forEach(k => {
        if (paneOf[k]) paneOf[k].style.display = (k === cur ? "" : "none");
      });
      const hint = $("cronKindHint");
      if (hint) hint.textContent = kindHints[cur] || "";
      const tb = $("cronTryRun");
      if (tb) {
        tb.innerHTML = '<i class="bi bi-play-circle"></i> ' + (cur === "ai" ? "测试提问" : "测试运行");
        tb.title = cur === "ai"
          ? "用这段提示词问一次模型（不写执行记录、不发通知），先看看输出什么"
          : "用上面的内容试跑一次（不写执行记录、不发通知），先看看输出什么";
      }
    };
    kindBtns.forEach(b => {
      b.onclick = () => { CRON.editKind = b.dataset.kind; syncKind(); };
    });
    syncKind();
    // 「选择运行文件」：浏览服务器目录 → 用 /api/cron/suggest 推断解释器与工作目录 → 填入表单
    const pickBtn = $("cronPickFile");
    if (pickBtn) pickBtn.onclick = async () => {
      const cwdInput = $("cronCwd");
      const cwdVal = cwdInput ? cwdInput.value.trim() : "";
      const start = /^\//.test(cwdVal) ? cwdVal
        : ((typeof ROOT !== "undefined" && ROOT && ROOT.startsWith("/")) ? ROOT : "/");
      const picked = await cronPickRunFile(start);
      if (!picked) return;
      let sug = {};
      try {
        const r = await fetch("/api/cron/suggest", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: picked }),
        });
        sug = await r.json();
        if (sug.error) sug = {};
      } catch (_) { sug = {}; }
      const cmd = $("cronCmd");
      if (cmd) { cmd.value = sug.command || picked; cmd.focus(); }
      if (cwdInput && !cwdInput.value.trim() && sug.cwd) cwdInput.value = sug.cwd;
      const nameInput = $("cronName");
      if (nameInput && !nameInput.value.trim() && sug.name) nameInput.value = sug.name;
      toast(sug.runner ? ("已按 " + sug.runner + " 填入命令，可继续修改后保存")
                       : "已填入文件路径，可补全命令后保存", "ok");
    };
    // 「输出规范」：点开悬浮说明（再点一次关闭）
    const specBtn = $("cronOutSpec");
    if (specBtn) specBtn.onclick = (e) => {
      e.stopPropagation();
      cronShowOutputSpec(specBtn);
    };
    // 系统接口动作下拉：从后端拉注册表；编辑已有任务时默认选中原动作
    const sysSel = $("cronSysAction");
    if (sysSel) {
      const curAction = String(src.content || "");
      fetch("/api/cron/system-actions").then(r => r.json()).then(d => {
        const acts = (d && d.actions) || [];
        sysSel.innerHTML = acts.length ? acts.map(a =>
          '<option value="' + escAttr(a.id) + '"' + (a.id === curAction ? " selected" : "") + '>' +
          esc(a.label) + '</option>').join("")
          : '<option value="">（暂无可用动作）</option>';
        if (acts.some(a => a.id === curAction)) sysSel.value = curAction;
        cdlSelRebuild(sysSel);                 // 选项是异步填进去的，菜单跟着重建
      }).catch(() => {
        sysSel.innerHTML = '<option value="">（动作列表加载失败）</option>';
        cdlSelRebuild(sysSel);
      });
    }
    // AI 提示词预设：点一下填进输入框（已有内容时追加到末尾，方便组合）
    ov.querySelectorAll("#cronAiPresets button").forEach(b => {
      b.onclick = () => {
        const p = CRON_AI_PRESETS[parseInt(b.dataset.k, 10)];
        const el = $("cronPrompt");
        if (!p || !el) return;
        el.value = el.value.trim() ? (el.value.replace(/\s*$/, "") + "\n\n" + p[1]) : p[1];
        el.focus();
        el.selectionStart = el.selectionEnd = el.value.length;
      };
    });
    const exprEl = $("cronExpr");
    const validate = () => {
      const expr = exprEl.value.trim();
      const tip = $("cronExprTip");
      if (!expr) { tip.textContent = ""; tip.className = "cd-cron-tip"; return; }
      cronAct("/api/cron/validate", { cron: expr }).then(d => {
        if (d.ok) {
          tip.textContent = (d.next && d.next.length) ? "下次 " + d.next[0].slice(5) : "未来 5 年内不会触发";
          tip.className = "cd-cron-tip ok";
        } else {
          tip.textContent = d.tip || "表达式非法";
          tip.className = "cd-cron-tip bad";
        }
      });
    };
    exprEl.addEventListener("input", validate);
    if (exprEl.value.trim()) validate();
    // ---------- AI 一键生成：一句话 → 回填名称 / 类型 / 时间 / 内容 / 通知方式 ----------
    const applyDraft = (d) => {
      const setV = (id, v) => {
        const el = $(id);
        if (el && v !== undefined && v !== null && String(v) !== "") {
          el.value = v;
          if (el._cdlSync) el._cdlSync();
        }
      };
      setV("cronName", d.name);
      if (CRON_TASK_KINDS.some(k => k[0] === d.kind)) CRON.editKind = d.kind;
      if (CRON_CODE_LANGS.some(l => l[0] === d.lang) && $("cronLang")) {
        const lg = $("cronLang");
        lg.value = d.lang;
        cdlSelSync(lg);
      }
      setV("cronExpr", d.cron);
      // 内容只落到对应类型的输入框，别覆盖用户在别的类型里已经写的东西
      if (d.kind === "code") setV("cronCode", d.content);
      else if (d.kind === "ai") setV("cronPrompt", d.content);
      else setV("cronCmd", d.command);
      setV("cronCwd", d.cwd);
      if (d.timeout !== undefined && d.timeout !== null && $("cronTimeout")) {
        $("cronTimeout").value = d.timeout;
      }
      setV("cronRemark", d.remark);
      const nc = $("cronNotifyContent");
      if (nc && d.notify_content) { nc.value = d.notify_content; cronTaskNotifySync(); }
      syncKind();
      validate();
    };
    const genDraft = async () => {
      const btn = $("cronAiGen"), hint = $("cronAiGenHint");
      const desc = $("cronAiDesc") ? $("cronAiDesc").value.trim() : "";
      if (!desc) {
        toast("先用一句话描述你想要的任务", "warn");
        if ($("cronAiDesc")) $("cronAiDesc").focus();
        return;
      }
      if (!btn || btn.disabled) return;
      const old = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = '<i class="bi bi-stars"></i> 生成中…';
      if (hint) { hint.className = "cd-hint"; hint.textContent = "正在理解你的需求…"; }
      try {
        const d = await cronAct("/api/cron/ai-draft", { desc: desc, cwd: $("cronCwd").value.trim() });
        if (d.error) {
          if (hint) { hint.className = "cd-hint bad-hint"; hint.textContent = d.error; }
          return;
        }
        applyDraft(d.draft || {});
        if (hint) {
          hint.className = "cd-hint";
          const bits = [];
          if (d.reason) bits.push(d.reason);
          if (d.warning) bits.push("⚠ " + d.warning);
          bits.push("已填好，检查后点「保存」即可。");
          hint.textContent = bits.join(" ");
        }
        toast("AI 已生成任务配置", "ok");
      } catch (e) {
        if (hint) {
          hint.className = "cd-hint bad-hint";
          hint.textContent = "生成失败：" + (e && e.message ? e.message : e);
        }
      } finally {
        btn.disabled = false;
        btn.innerHTML = old;
      }
    };
    if ($("cronAiGen")) $("cronAiGen").onclick = genDraft;
    ov.querySelectorAll("#cronAiSamples button").forEach(b => {
      b.onclick = () => {
        const s = CRON_AI_SAMPLES[parseInt(b.dataset.i, 10)];
        if (!s || !$("cronAiDesc")) return;
        $("cronAiDesc").value = s;
        genDraft();                            // 点示例直接生成，省一步
      };
    });
    // 只绑 cron 预设（AI 提示词预设也用了 .cd-presets 样式，靠 data-expr 区分）
    ov.querySelectorAll(".cd-presets button[data-expr]").forEach(b => {
      b.onclick = () => { exprEl.value = b.dataset.expr; validate(); };
    });
    // 基础设置折叠：只收「任务名称 → 备注」这一段，通知内容 / 底部按钮等其它模块不折叠
    const foldBtn = $("cronFoldBtn"), foldBody = $("cronFoldBody");
    const setFold = (on) => {
      if (foldBody) foldBody.classList.toggle("folded", !!on);
      if (foldBtn) foldBtn.classList.toggle("folded", !!on);
      const tip = $("cronFoldTip");
      if (tip) tip.textContent = on ? "已收起" : "";
    };
    if (foldBtn && foldBody) foldBtn.onclick = () => setFold(!foldBody.classList.contains("folded"));
    setFold(false);                                  // 每次打开默认展开，保证能直接编辑
    cdlSelUpgrade(ov);        // 任务编辑弹框：语言 / 系统动作 / 通知内容
    ov.querySelector(".cd-x").onclick = cronCloseModal;
    $("cronCancel").onclick = cronCloseModal;
    $("cronSave").onclick = cronSave;
    // 通知内容切换：按模式显示「输出行数」/「自定义模板」并同步提示文案
    const nSel = $("cronNotifyContent"), nChk = $("cronNotify");
    if (nSel) nSel.onchange = cronTaskNotifySync;
    if (nChk) nChk.onchange = cronTaskNotifySync;
    cronTaskNotifySync();
    cronTaskChannelsLoad();                          // 渠道 chips：异步拉全局已启用渠道后渲染
    // 试运行：跑一次脚本，输出直接显示在「通知内容」下方，便于据此写自定义模板
    const tryBtn = $("cronTryRun");
    if (tryBtn) tryBtn.onclick = cronTryRun;
    const tryCopy = $("cronTryCopy");
    if (tryCopy) tryCopy.onclick = cronTryCopy;
    const tryTpl = $("cronTryToTpl");
    if (tryTpl) tryTpl.onclick = cronTryToTpl;
    const tryAi = $("cronTryAi");
    if (tryAi) tryAi.onclick = cronTryAi;
    const tryClear = $("cronTryClear");
    if (tryClear) tryClear.onclick = () => { const b = $("cronTryBox"); if (b) b.style.display = "none"; };

    CRON.tplTarget = null;                           // 变量按钮插入到最后聚焦的输入框
    ["cronNotifyTitle", "cronNotifyBody"].forEach(id => {
      const el = $(id);
      if (!el) return;
      el.addEventListener("focus", () => { CRON.tplTarget = el; });
      el.addEventListener("input", cronTryPreviewSoon);   // 改模板即时刷新「通知预览」
    });
    ov.querySelectorAll(".cd-nvar").forEach(b => { b.onclick = () => cronInsertVar(b.dataset.var); });
    setTimeout(() => { const n = $("cronName"); if (n) n.focus(); }, 30);
  }
  /* ---------- 试运行（只看输出，不写记录、不发通知） ---------- */
  /* 往自定义标题 / 正文的光标处插入一个模板变量 */
  function cronInsertVar(token) {
    const el = CRON.tplTarget || $("cronNotifyBody");
    if (!el) return;
    const s = el.selectionStart == null ? el.value.length : el.selectionStart;
    const e2 = el.selectionEnd == null ? s : el.selectionEnd;
    el.value = el.value.slice(0, s) + token + el.value.slice(e2);
    el.focus();
    el.selectionStart = el.selectionEnd = s + token.length;
  }
  /* 脚本输出是 JSON 对象时，把顶层字段做成可点变量（发送时后端同样会展开） */
  function cronTryRenderFields(fields) {
    const box = $("cronJsonVars");
    if (!box) return;
    const keys = Object.keys(fields || {});
    CRON.tryFields = fields || {};
    if (!keys.length) { box.style.display = "none"; box.innerHTML = ""; return; }
    box.style.display = "";
    box.innerHTML = '<span class="cd-nvars-lbl">输出字段</span>' + keys.map(k =>
      '<button type="button" class="cd-nvar out" data-var="{' + escAttr(k) + '}" title="' +
        escAttr(String(fields[k]).slice(0, 200)) + '">{' + esc(k) + '}</button>').join("");
    box.querySelectorAll(".cd-nvar").forEach(b => { b.onclick = () => cronInsertVar(b.dataset.var); });
  }
  var cronPrevTimer = null;
  /* 记住这次试运行的结果，供「通知预览」在本地渲染 */
  function cronTrySnapshot(d) {
    CRON.trySnap = {
      ok: !!d.ok, exit: d.exit_code, dur: d.duration || 0,
      tail: d.tail || "", fields: d.fields || {},
    };
  }
  /* 按当前模板 + 最近一次试运行结果渲染通知预览：改标题/正文即时刷新，不用重跑脚本 */
  function cronTryPreview() {
    const box = $("cronTryPrev");
    if (!box) return;
    const sel = $("cronNotifyContent");
    if (sel && sel.value !== "custom") { box.style.display = "none"; return; }
    const snap = CRON.trySnap;
    if (!snap) { box.style.display = "none"; return; }
    // 还没拿到全局模板时用默认模板（与后端 DEFAULT_CFG 一致），保证预览不空着
    const gt = CRON.notifyTpl || {
      title: "定时任务{event} · {task}",
      body: "任务「{task}」{event}。\n退出码：{exit}\n耗时：{duration}\n时间：{date} {time}\n执行记录：{run}",
    };
    const tVal = (($("cronNotifyTitle") || {}).value || "").trim();
    const bVal = ($("cronNotifyBody") || {}).value || "";
    const tTpl = tVal || String(gt.title || "").trim();
    const bTpl = bVal.trim() || String(gt.body || "").trim();
    if (!tTpl && !bTpl) { box.style.display = "none"; return; }
    const name = (($("cronName") || {}).value || "").trim() || "（未命名任务）";
    const now = new Date(), p2 = n => String(n).padStart(2, "0");
    const vars = {
      task: name,
      event: snap.ok ? "执行成功" : "执行失败",
      status: snap.ok ? "成功" : "失败",
      exit: snap.exit == null ? "无" : String(snap.exit),
      duration: (Math.max(0, snap.dur || 0) / 1000).toFixed(1) + "s",
      run: "（试运行）", attempt: "",
      date: now.getFullYear() + "-" + p2(now.getMonth() + 1) + "-" + p2(now.getDate()),
      time: p2(now.getHours()) + ":" + p2(now.getMinutes()),
      output: snap.tail,
    };
    Object.keys(snap.fields).forEach(k => { if (!(k in vars)) vars[k] = snap.fields[k]; });
    const sub = s => String(s || "").replace(/\{([A-Za-z_][A-Za-z0-9_]*)\}/g,
      (m, k) => (k in vars ? String(vars[k]) : m));
    box.style.display = "";
    CRON.prevText = { t: sub(tTpl) || "（无标题）", b: sub(bTpl) || "（正文为空）" };
    cronPrevPaint();
  }

  /* ---------- 通知预览：按渠道 tab 切换不同呈现 ---------- */
  /* 本次会走的渠道（与后端一致：任务勾选 ∩ 全局已启用；没勾 = 全部已启用） */
  function cronPrevChannels() {
    const box = $("cronNotifyChannels");
    const picked = box ? [...box.querySelectorAll(".cd-chip.on")].map(c => c.dataset.cch) : [];
    let chs = picked;
    if (!chs.length) {
      chs = CRON.chanCfg
        ? CRON_TASK_NOTIFY_CHANNELS.filter(c => CRON.chanCfg[c[0]]).map(c => c[0])
        : ["desktop"];
    }
    const order = CRON_TASK_NOTIFY_CHANNELS.map(c => c[0]);
    return chs.filter(k => order.indexOf(k) >= 0)
      .sort((a, b) => order.indexOf(a) - order.indexOf(b));
  }
  /* 网页版地址：编辑已有任务有真实令牌；新建时给个占位（保存后才生成） */
  function cronPrevWebUrl() {
    const base = String((CRON.webCfg || {}).base_url || "").replace(/\/+$/, "") || location.origin;
    const tok = (CRON.editing && CRON.editing.web_token) || "";
    return base + "/n/" + (tok || "保存后生成");
  }
  /* 其它渠道末尾追加的网页通知入口：预览里显示成 a 标签（点击新标签打开），
     不再把长地址摊在正文里。文案 / 固定跳转地址取「设置 → 网页版设置」。 */
  function cronPrevFootHtml() {
    const w = CRON.webCfg || {};
    if (w.link_enabled === false) return "";
    const days = w.retention_days || 7;
    const text = String(w.link_text || "").trim() || "网页通知";
    const fixed = String(w.link_url || "").trim();
    const url = fixed || cronPrevWebUrl();
    const pending = !fixed && url.indexOf("保存后生成") >= 0;
    return "\n\n" + '<span class="pv-foot-sep">━━━━━━━━━━━━━━</span>\n' +
      (pending
        ? '<span class="pv-web-link pending" title="保存任务后才会生成真实地址">🔗 ' + esc(text) + '</span>'
        : '<a class="pv-web-link" href="' + escAttr(url) + '" target="_blank" rel="noopener noreferrer" ' +
          'title="' + escAttr(url) + '">🔗 ' + esc(text) + '</a>') +
      ' <span class="pv-foot-tip">（排版更完整 · 保留 ' + days + ' 天）</span>';
  }
  /* 正文里的链接渲染（纯文本渠道预览用）：
     裸 URL / Markdown [文字](url) / <a href="url">文字</a>（HTML / Telegram parse_mode 写法）
     统一转成可点链接。先整体转义再按白名单还原链接，不会引入 XSS。 */
  function cronLinkifyText(text) {
    const stash = [];
    const keep = h => { stash.push(h); return "\u0001" + (stash.length - 1) + "\u0001"; };
    let s = esc(text);
    // 1) <a href="https://…">文字</a>（esc 后是 &lt;a …&gt;）
    s = s.replace(/&lt;a\s+[^&]*?href=(?:"|')?(https?:\/\/[^"'\s&]+)(?:"|')?[^&]*?&gt;([\s\S]*?)&lt;\/a&gt;/gi,
      (m, url, txt) => keep('<a href="' + url + '" target="_blank" rel="noopener noreferrer">' +
        (String(txt).trim() || url) + '</a>'));
    // 2) Markdown 链接
    s = s.replace(/\[([^\]\n]{1,120})\]\((https?:\/\/[^\s)]+)\)/g,
      (m, txt, url) => keep('<a href="' + url + '" target="_blank" rel="noopener noreferrer">' +
        (txt || url) + '</a>'));
    // 3) 裸 URL（前面排除字母数字 / 引号 / 等号，避免把属性里的地址又包一层）
    s = s.replace(/(^|[^A-Za-z0-9"'=\/])(https?:\/\/[^\s<]+)/g, (m, pre, url) =>
      pre + keep('<a href="' + url + '" target="_blank" rel="noopener noreferrer">' + url + '</a>'));
    return s.replace(/\u0001(\d+)\u0001/g, (m, i) => stash[+i] || "");
  }
  /* 把各种链接写法统一成 Markdown 链接，交给 renderMarkdown 渲染（网页版预览用） */
  function cronMdSource(text) {
    let s = String(text || "");
    s = s.replace(/<a\s+[^>]*href=["']?(https?:\/\/[^"'\s>]+)["']?[^>]*>([\s\S]*?)<\/a>/gi,
      (m, url, txt) => "[" + (String(txt).replace(/<[^>]*>/g, "").trim() || url) + "](" + url + ")");
    const stash = [];                              // 已有的 markdown 链接先保护起来
    s = s.replace(/\[([^\]\n]{1,120})\]\((https?:\/\/[^\s)]+)\)/g, m => {
      stash.push(m); return "\u0002" + (stash.length - 1) + "\u0002";
    });
    s = s.replace(/(^|[^A-Za-z0-9"'=\/(])(https?:\/\/[^\s<)]+)/g, (m, pre, url) =>
      pre + "[" + url + "](" + url + ")");
    return s.replace(/\u0002(\d+)\u0002/g, (m, i) => stash[+i] || "");
  }
  function cronPrevMd(text) {
    const s = cronMdSource(text);
    if (typeof renderMarkdown === "function") return renderMarkdown(s);
    return esc(s).replace(/\n/g, "<br>");
  }
  function cronPrevPaint() {
    const stage = $("cronPrevStage"), tabs = $("cronPrevTabs");
    if (!stage) return;
    const t = (CRON.prevText || {}).t || "";
    const b = (CRON.prevText || {}).b || "";
    const chs = cronPrevChannels();
    if (!chs.length) {
      if (tabs) tabs.innerHTML = "";
      stage.innerHTML = '<div class="pv-empty">还没有可用的通知渠道：' +
        '先到「设置 → 定时任务通知」里启用至少一个</div>';
      return;
    }
    if (chs.indexOf(CRON.prevCh) < 0) CRON.prevCh = chs[0];
    if (tabs) {
      tabs.innerHTML = chs.map(k => {
        const meta = CRON_TASK_NOTIFY_CHANNELS.find(c => c[0] === k) || [k, k, "bi-bell"];
        return '<button type="button" class="cd-prev-tab' + (k === CRON.prevCh ? " on" : "") +
          '" data-ch="' + k + '" title="查看' + escAttr(meta[1]) + '的呈现效果">' +
          '<i class="bi ' + meta[2] + '"></i>' + esc(meta[1]) + '</button>';
      }).join("");
      tabs.querySelectorAll(".cd-prev-tab").forEach(btn => {
        btn.onclick = () => { CRON.prevCh = btn.dataset.ch; cronPrevPaint(); };
      });
    }
    const ch = CRON.prevCh;
    // 网页版渠道也在本次发送范围内时，其它渠道的正文末尾会带上入口（与真实发送一致）
    const foot = (ch !== "web" && chs.indexOf("web") >= 0) ? cronPrevFootHtml() : "";
    if (ch === "web") {
      stage.innerHTML =
        '<div class="pv-web">' +
          '<div class="pv-web-bar"><span class="pv-web-dots"><i></i><i></i><i></i></span>' +
            '<code>' + esc(cronPrevWebUrl()) + '</code></div>' +
          '<div class="pv-web-page">' +
            '<div class="pv-web-badge"><span></span>定时任务通知</div>' +
            '<h3 class="pv-web-title">' + esc(t) + '</h3>' +
            '<div class="pv-md">' + cronPrevMd(b) + '</div>' +
          '</div>' +
        '</div>';
      return;
    }
    if (ch === "desktop") {
      stage.innerHTML =
        '<div class="pv-desk">' +
          '<div class="pv-desk-head"><i class="bi bi-bell-fill"></i><b>File_Flask</b>' +
            '<span class="pv-desk-time">刚刚</span></div>' +
          '<div class="pv-desk-title">' + esc(t) + '</div>' +
          '<pre class="pv-desk-body">' + cronLinkifyText(b) + foot + '</pre>' +
        '</div>';
      return;
    }
    if (ch === "email") {
      stage.innerHTML =
        '<div class="pv-mail">' +
          '<div class="pv-mail-head">' +
            '<div class="pv-mail-sub">' + esc(t) + '</div>' +
            '<div class="pv-mail-meta">File_Flask &lt;no-reply@local&gt;</div>' +
          '</div>' +
          '<pre class="pv-mail-body">' + cronLinkifyText(b) + foot + '</pre>' +
        '</div>';
      return;
    }
    const meta = CRON_TASK_NOTIFY_CHANNELS.find(c => c[0] === ch) || [ch, ch, "bi-chat-dots"];
    stage.innerHTML =
      '<div class="pv-chat pv-chat-' + ch + '">' +
        '<div class="pv-chat-head"><i class="bi ' + meta[2] + '"></i>' + esc(meta[1]) + '</div>' +
        '<div class="pv-bubble">' +
          '<div class="pv-bubble-t">' + esc(t) + '</div>' +
          '<pre class="pv-bubble-b">' + cronLinkifyText(b) + foot + '</pre>' +
        '</div>' +
      '</div>';
  }
  function cronTryPreviewSoon() {
    clearTimeout(cronPrevTimer);
    cronPrevTimer = setTimeout(cronTryPreview, 250);
  }
  async function cronTryRun() {
    const btn = $("cronTryRun"), box = $("cronTryBox"), out = $("cronTryOut");
    const st = $("cronTryStatus"), hint = $("cronTryHint");
    if (!btn || !box || !out) return;
    const kind = cronEditKind();
    const cmd = $("cronCmd") ? $("cronCmd").value.trim() : "";
    const code = $("cronCode") ? $("cronCode").value : "";
    const prompt = $("cronPrompt") ? $("cronPrompt").value.trim() : "";
    const sysAction = $("cronSysAction") ? $("cronSysAction").value : "";
    if (kind === "command" && !cmd) { toast("请先填写执行命令", "warn"); $("cronCmd").focus(); return; }
    if (kind === "code" && !code.trim()) { toast("请先填写要执行的代码", "warn"); $("cronCode").focus(); return; }
    if (kind === "ai" && !prompt) { toast("请先填写固定提示词", "warn"); $("cronPrompt").focus(); return; }
    if (kind === "system" && !sysAction) { toast("请先选择系统接口动作", "warn"); return; }
    // 预览口径跟「末尾行数」一致（用 output / output_only / custom 时才有意义，status 也给个预览）
    let lines = 20;
    const ln = $("cronNotifyLines");
    if (ln && String(ln.value).trim() !== "") {
      const n = parseInt(ln.value, 10);
      lines = isNaN(n) ? 20 : Math.max(0, Math.min(n, 200));
    }
    box.style.display = "";
    out.textContent = "";
    if (hint) hint.textContent = "";
    st.className = "cd-try-st";
    st.textContent = "运行中…（最多等 120 秒）";
    btn.disabled = true;
    try {
      const d = await cronAct("/api/cron/dry-run", {
        kind: kind,
        lang: $("cronLang") ? $("cronLang").value : "python",
        content: kind === "code" ? code : (kind === "ai" ? prompt : (kind === "system" ? sysAction : "")),
        ai_sys: $("cronAiSys") ? $("cronAiSys").value.trim() : "",
        command: cmd,
        cwd: $("cronCwd").value.trim(),
        timeout: parseInt($("cronTimeout").value, 10) || 0,
        lines: lines,
        name: $("cronName").value.trim(),
        // 「自定义模板」模式下后端会顺手渲染一条通知预览（不发送）
        notify_content: $("cronNotifyContent") ? $("cronNotifyContent").value : "status",
        notify_title: $("cronNotifyTitle") ? $("cronNotifyTitle").value.trim() : "",
        notify_body: $("cronNotifyBody") ? $("cronNotifyBody").value.trim() : "",
      });
      if (d.error) {
        st.className = "cd-try-st bad";
        st.textContent = "试运行失败：" + d.error;
        return;
      }
      const ok = !!d.ok;
      st.className = "cd-try-st " + (ok ? "ok" : "bad");
      st.textContent = (d.timed_out ? "运行超时，已被终止" : (ok ? "执行成功" : "执行失败")) +
        " · 退出码 " + (d.exit_code == null ? "-" : d.exit_code) +
        " · 耗时 " + cronFmtDur(d.duration) +
        (d.truncated ? " · 输出过长，只显示末尾部分" : "");
      out.textContent = d.output || "（脚本没有任何输出）";
      cronTryRenderFields(d.fields);
      cronTrySnapshot(d);                          // 记下这次输出，改模板时本地即时重渲染预览
      cronTryPreview();
      if (hint) {
        const tailN = d.tail ? String(d.tail).split("\n").length : 0;
        const nf = Object.keys(d.fields || {}).length;
        hint.textContent = !d.tail
          ? "脚本没有输出：通知内容选「仅脚本输出」时会回退成执行结果。"
          : "通知里会带上末尾 " + (lines ? Math.min(lines, tailN) : tailN) + " 行输出；" +
            "想自定义文案可切到「自定义模板」，用 {output} 引用这段输出。";
        if (nf) hint.textContent += "已解析出 " + nf + " 个输出字段，可在「自定义模板」里点选插入。";
      }
    } catch (e) {
      st.className = "cd-try-st bad";
      st.textContent = "试运行失败：" + (e && e.message ? e.message : e);
    } finally {
      btn.disabled = false;
    }
  }
  function cronTryCopy() {
    const out = $("cronTryOut");
    const text = out ? out.textContent : "";
    if (!text) { toast("还没有输出可复制", "warn"); return; }
    const done = () => toast("已复制脚本输出", "ok");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done).catch(() => cronTryCopyFallback(text, done));
    } else {
      cronTryCopyFallback(text, done);
    }
  }
  function cronTryCopyFallback(text, done) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed"; ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand("copy"); done(); }
    catch (_) { toast("复制失败，请手动选中文本", "err"); }
    ta.remove();
  }
  /* 万能通知公式（纯本地，不调用 AI）：一键生成「自定义标题 + 自定义正文」。
     公式 = 身份（任务 / 时间） + 状态（成败 / 退出码 / 耗时） + 关键指标（脚本 JSON 字段自动带入） + 原始输出。
     模板里保留 {task} / {event} 等变量，之后每次执行都会替换成当次真实结果，做到一次生成、长期通用。 */
  function cronTryToTpl() {
    const sel = $("cronNotifyContent");
    if (sel && sel.value !== "custom") sel.value = "custom";
    if (sel) cronTaskNotifySync();

    const snap = CRON.trySnap;
    const fields = (snap && snap.fields) || CRON.tryFields || {};
    // 只取合法的 JSON 字段名，最多 6 个，避免把噪声字段塞进模板
    const keys = Object.keys(fields)
      .filter(k => /^[A-Za-z_][A-Za-z0-9_]*$/.test(k)).slice(0, 6);

    // 标题公式：任务 · 状态（· 前两个关键指标）
    const tEl = $("cronNotifyTitle");
    if (tEl) {
      const metric = keys.slice(0, 2).map(k => k + " {" + k + "}").join(" · ");
      tEl.value = "{task} · {event}" + (metric ? " · " + metric : "");
    }

    // 正文公式：四段式——身份 / 状态 / 关键数据 / 原始输出（每段带 emoji 图标，纯文本渠道也能显示）
    const bEl = $("cronNotifyBody");
    if (bEl) {
      const lines = [
        "📋 【任务】{task}",
        "🔔 【状态】{event} · 退出码 {exit} · 耗时 {duration}",
        "🕐 【时间】{date} {time}",
      ];
      if (keys.length) {
        lines.push("📊 【关键数据】");
        keys.forEach(k => lines.push("  • " + k + "：{" + k + "}"));
      }
      lines.push("📄 【脚本输出】", "{output}");
      bEl.value = lines.join("\n");
    }

    cronTryPreview();                       // 直接赋值不触发 input，手动刷一次预览
    toast("已按万能公式生成标题和正文，微调后保存即可", "ok");
  }

  /* AI 生成一版好看的自定义通知文案（需要先在「设置 → AI 助手」配好接口） */
  async function cronTryAi() {
    const btn = $("cronTryAi");
    const snap = CRON.trySnap;
    if (!snap) { toast("先点「测试运行」，让 AI 知道这次会输出什么", "warn"); return; }
    const cmd = cronCurrentCommandText();
    if (!cmd) { toast("请先填写任务内容", "warn"); return; }
    if (!btn || btn.disabled) return;
    const old = btn.innerHTML;
    btn.disabled = true;
    btn.innerHTML = '<i class="bi bi-stars"></i> 生成中…';
    try {
      const d = await cronAct("/api/cron/notify-ai", {
        name: $("cronName").value.trim(),
        command: cmd,
        output: snap.tail || "",
        fields: snap.fields || {},
        ok: !!snap.ok, exit: snap.exit, duration: snap.dur,
        channels: cronTryChannelNames(),
      });
      if (d.error) { toast(d.error, "err"); return; }
      if (!d.title && !d.body) { toast("AI 没有返回可用文案，请重试", "warn"); return; }
      const sel = $("cronNotifyContent");
      if (sel) { sel.value = "custom"; cronTaskNotifySync(); }
      const tEl = $("cronNotifyTitle"), bEl = $("cronNotifyBody");
      if (tEl && d.title) tEl.value = d.title;
      if (bEl && d.body) bEl.value = d.body;
      cronTryPreview();                          // 直接赋值不会触发 input 事件，这里手动刷预览
      toast("AI 文案已填好，微调后保存即可", "ok");
    } catch (e) {
      toast("AI 生成失败：" + (e && e.message ? e.message : e), "err");
    } finally {
      btn.disabled = false;
      btn.innerHTML = old;
    }
  }
  function cronTryChannelNames() {
    const box = $("cronNotifyChannels");
    if (!box) return "";
    return [...box.querySelectorAll(".cd-chip.on")]
      .map(c => c.textContent.trim()).filter(Boolean).join("、");
  }

  async function cronSave() {
    const err = $("cronFormErr");
    // 输出行数：留空用默认 20，填 0 表示不限行（仍受单条通知长度上限约束）
    let nLines = 20;
    const lnEl = $("cronNotifyLines");
    if (lnEl && String(lnEl.value).trim() !== "") {
      const n = parseInt(lnEl.value, 10);
      nLines = isNaN(n) ? 20 : Math.max(0, Math.min(n, 200));
    }
    // 通知渠道：界面还没就绪（加载中 / 读取失败）时保持原值，避免误清空
    const chVal = cronTaskChannelsValue();
    const nChannels = chVal === null ? String(CRON.editChRaw || "") : chVal;
    const kind = cronEditKind();
    const body = {
      id: CRON.editing ? CRON.editing.id : "",
      name: $("cronName").value.trim(),
      kind: kind,
      lang: $("cronLang") ? $("cronLang").value : "python",
      content: kind === "code" ? ($("cronCode") ? $("cronCode").value : "")
        : (kind === "ai" ? ($("cronPrompt") ? $("cronPrompt").value.trim() : "")
        : (kind === "system" ? ($("cronSysAction") ? $("cronSysAction").value : "") : "")),
      ai_sys: $("cronAiSys") ? $("cronAiSys").value.trim() : "",
      command: $("cronCmd") ? $("cronCmd").value.trim() : "",
      cron: $("cronExpr").value.trim(),
      cwd: $("cronCwd").value.trim(),
      remark: $("cronRemark").value.trim(),
      timeout: parseInt($("cronTimeout").value, 10) || 0,
      enabled: $("cronEnabled").checked,
      // 通知：是否发送 + 内容（仅结果 / 带脚本输出 / 仅输出 / 自定义模板）
      notify: $("cronNotify") ? $("cronNotify").checked : true,
      notify_content: $("cronNotifyContent") ? $("cronNotifyContent").value : "status",
      notify_lines: nLines,
      notify_title: $("cronNotifyTitle") ? $("cronNotifyTitle").value.trim() : "",
      notify_body: $("cronNotifyBody") ? $("cronNotifyBody").value.trim() : "",
      notify_channels: nChannels,
    };
    if (!body.name) { err.textContent = "请填写任务名称"; return; }
    if (kind === "command" && !body.command) { err.textContent = "请填写要执行的命令"; return; }
    if (kind === "code" && !body.content.trim()) { err.textContent = "请填写要执行的代码"; return; }
    if (kind === "ai" && !body.content.trim()) { err.textContent = "请填写固定的 AI 提示词"; return; }
    if (kind === "system" && !body.content.trim()) { err.textContent = "请选择要执行的系统接口动作"; return; }
    if (!body.cron) { err.textContent = "请填写 cron 表达式"; return; }
    err.textContent = "";
    const d = await cronAct("/api/cron/save", body);
    if (d.error) { err.textContent = d.error; return; }
    cronCloseModal();
    toast((CRON.editing ? "已保存：" : "已创建：") + d.task.name, "ok");
    loadCron({ silent: true });
  }

  /* 脚本输出规范（悬浮说明）：告诉写脚本的人 / AI 该怎么输出，
     这样执行日志好读，JSON 字段还能自动变成通知模板变量。
     浮层挂 body + fixed 定位，避免被弹窗的 overflow 裁剪。 */
  const CRON_SPEC_JSON = '{"ok": true, "total": 12, "success": 11, "failed": 1, "detail": "3 个账号积分已到账"}';
  const CRON_SPEC_TEXT =
    "脚本输出规范：\n" +
    "1. 退出码 0 = 成功，非 0 = 失败（会触发失败通知）。\n" +
    "2. stdout 就是执行日志，stderr 也会一并收集，不会被吞掉。\n" +
    "3. 推荐最后一行输出单行 JSON，例如：\n" +
    "   " + CRON_SPEC_JSON + "\n" +
    "   字段会自动变成通知变量 {ok} {total} {success} {failed} {detail}。\n" +
    "4. 纯文本时每行一条结果，例如：账号 a@b.com 签到成功，积分 +5\n" +
    "5. 不要输出 ANSI 颜色码、\\r 进度条、超长单行，以及密码 / Token 等敏感信息。";

  function cronCloseOutputSpec() {
    const pop = document.querySelector(".cron-spec-pop");
    if (pop) pop.remove();
    document.removeEventListener("mousedown", cronSpecOutside, true);
    document.removeEventListener("keydown", cronSpecKey, true);
    window.removeEventListener("resize", cronCloseOutputSpec);
  }
  function cronSpecKey(e) {
    if (e.key === "Escape") {
      e.preventDefault();
      e.stopImmediatePropagation();
      cronCloseOutputSpec();
    }
  }
  function cronSpecOutside(e) {
    const pop = document.querySelector(".cron-spec-pop");
    if (!pop) return;
    if (pop.contains(e.target)) return;
    if (e.target && e.target.closest && e.target.closest("#cronOutSpec")) return;
    cronCloseOutputSpec();
  }
  function cronShowOutputSpec(anchor) {
    if (document.querySelector(".cron-spec-pop")) { cronCloseOutputSpec(); return; }   // 再点一次收起
    const pop = document.createElement("div");
    pop.className = "cron-spec-pop";
    pop.innerHTML =
      '<div class="csp-head"><i class="bi bi-braces"></i><span>脚本输出规范</span>' +
        '<button type="button" class="csp-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
      '<div class="csp-body scroll-thin">' +
        '<div class="csp-lead">定时任务会把脚本输出写进执行日志；按下面的约定输出，' +
          '日志更好读，字段还能直接在通知里引用。</div>' +
        '<div class="csp-sec"><div class="csp-t"><i class="bi bi-check-circle"></i>基本约定</div>' +
          '<ul class="csp-ul">' +
            '<li>退出码 <code>0</code> = 成功，非 <code>0</code> = 失败（会触发失败 / 超时通知）。</li>' +
            '<li><code>stdout</code> 就是日志正文，<code>stderr</code> 也会一并收集，不会被吞掉。</li>' +
            '<li>每次输出一段简短摘要即可，避免整篇日志或进度条。</li>' +
          '</ul></div>' +
        '<div class="csp-sec"><div class="csp-t"><i class="bi bi-braces"></i>推荐：最后一行输出单行 JSON</div>' +
          '<pre class="csp-code">' + esc(CRON_SPEC_JSON) + '</pre>' +
          '<div class="csp-hint">输出是 JSON 对象时，字段会自动变成通知变量：' +
            '<code>{ok}</code> <code>{total}</code> <code>{success}</code> <code>{failed}</code> <code>{detail}</code>，' +
            '可在「通知内容 → 自定义模板」里直接使用。</div></div>' +
        '<div class="csp-sec"><div class="csp-t"><i class="bi bi-list-ul"></i>纯文本也可以</div>' +
          '<pre class="csp-code">账号 a@b.com 签到成功，积分 +5\n账号 c@d.com 已签到，跳过</pre>' +
          '<div class="csp-hint">每行一条结果；需要固定解析时用 <code>key=value</code>，例如 <code>success=11</code>。</div></div>' +
        '<div class="csp-sec"><div class="csp-t bad"><i class="bi bi-exclamation-triangle"></i>不建议</div>' +
          '<ul class="csp-ul">' +
            '<li>ANSI 颜色码、<code>\\r</code> 进度条、超长单行（通知里会很难读）。</li>' +
            '<li>输出密码 / Token 等敏感信息（会进日志和通知）。</li>' +
          '</ul></div>' +
        '<div class="csp-sec"><div class="csp-t"><i class="bi bi-bell"></i>和通知怎么配合</div>' +
          '<ul class="csp-ul">' +
            '<li>「仅脚本输出」：把日志末尾 N 行直接发到通知渠道。</li>' +
            '<li>「自定义模板」：<code>{output}</code> 嵌全文，JSON 字段当变量。</li>' +
            '<li>末尾行数和长度上限在「设置 → 定时任务通知」里调。</li>' +
          '</ul></div>' +
      '</div>' +
      '<div class="csp-foot"><span class="csp-spacer"></span>' +
        '<button type="button" class="csp-btn" data-act="copy-spec"><i class="bi bi-clipboard-check"></i> 复制规范</button>' +
        '<button type="button" class="csp-btn" data-act="copy-json"><i class="bi bi-clipboard"></i> 复制示例</button>' +
        '<button type="button" class="csp-btn primary" data-act="close">知道了</button></div>';
    document.body.appendChild(pop);
    // 先按按钮定位：默认放在按钮下方并右对齐，空间不够就翻到上方
    const r = anchor.getBoundingClientRect();
    const w = Math.min(420, window.innerWidth - 24);
    pop.style.width = w + "px";
    const h = pop.offsetHeight;
    let left = Math.round(r.right - w);
    left = Math.max(12, Math.min(left, window.innerWidth - w - 12));
    let top = Math.round(r.bottom + 8);
    if (top + h > window.innerHeight - 12) top = Math.max(12, Math.round(r.top - h - 8));
    pop.style.left = left + "px";
    pop.style.top = top + "px";
    pop.querySelector(".csp-x").onclick = () => cronCloseOutputSpec();
    pop.querySelector('[data-act="close"]').onclick = () => cronCloseOutputSpec();
    pop.querySelector('[data-act="copy-json"]').onclick = () => cronCopyText(CRON_SPEC_JSON, "JSON 示例已复制");
    pop.querySelector('[data-act="copy-spec"]').onclick =
      () => cronCopyText(CRON_SPEC_TEXT, "输出规范已复制，可直接发给脚本作者或 AI");
    document.addEventListener("mousedown", cronSpecOutside, true);
    document.addEventListener("keydown", cronSpecKey, true);
    window.addEventListener("resize", cronCloseOutputSpec);
  }

  /* 可视化选择「运行文件」：浏览服务器目录，单击文件选中，确认后返回绝对路径。
     独立浮层，不复用 cronEnsureModal()，避免清空正在编辑的任务表单；
     Escape 在捕获阶段拦截，防止顺带关掉底层的任务编辑器。 */
  function cronPickRunFile(startPath) {
    return new Promise((resolve) => {
      const ov = document.createElement("div");
      ov.className = "cron-modal-overlay";
      const box = document.createElement("div");
      box.className = "cron-dialog cron-pick-dialog";
      box.innerHTML =
        '<div class="cd-head"><i class="bi bi-file-earmark-play"></i><span>选择运行文件</span>' +
          '<button type="button" class="cd-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="cd-body cd-pick-body">' +
          '<div class="fp-bar">' +
            '<button type="button" class="fp-nav fp-up" title="上一级"><i class="bi bi-arrow-up"></i></button>' +
            '<div class="fp-path" title="当前目录"></div>' +
            '<button type="button" class="fp-nav fp-project">当前项目</button>' +
            '<button type="button" class="fp-nav fp-root">根目录</button>' +
          '</div>' +
          '<div class="fp-filter"><i class="bi bi-search"></i>' +
            '<input type="text" class="fp-filter-input" spellcheck="false" ' +
              'placeholder="按文件名过滤，例如 job.py"></div>' +
          '<div class="fp-notice" hidden></div>' +
          '<div class="fp-list"></div>' +
          '<div class="cd-hint">单击文件夹进入目录，单击文件选中（再点一次取消，双击直接确定）。' +
            '可浏览服务器全盘，选中的是真实路径。</div>' +
        '</div>' +
        '<div class="cd-foot"><span class="cd-pick-detail"></span><span class="cd-spacer"></span>' +
          '<button type="button" class="cd-btn" data-act="cancel">取消</button>' +
          '<button type="button" class="cd-btn primary" data-act="ok" disabled>使用此文件</button></div>';
      ov.appendChild(box);
      document.body.appendChild(ov);
      const list = box.querySelector(".fp-list");
      const pathEl = box.querySelector(".fp-path");
      const noticeEl = box.querySelector(".fp-notice");
      const filterEl = box.querySelector(".fp-filter-input");
      const okBtn = box.querySelector('[data-act="ok"]');
      const detailEl = box.querySelector(".cd-pick-detail");
      let cur = String(startPath || "").replace(/\/+$/, "");
      if (!cur.startsWith("/")) {
        cur = (typeof ROOT !== "undefined" && ROOT && ROOT.startsWith("/"))
          ? ROOT.replace(/\/+$/, "") : "/";
      }
      if (!cur) cur = "/";
      let selected = "";
      let lastItems = [];
      let busy = false;

      function onKey(e) {
        if (e.key === "Escape") {
          e.preventDefault();
          e.stopImmediatePropagation();
          close(null);
        } else if (e.key === "Enter" && document.activeElement !== filterEl && selected) {
          e.preventDefault();
          e.stopImmediatePropagation();
          close(selected);
        }
      }
      function close(val) {
        document.removeEventListener("keydown", onKey, true);
        ov.remove();
        resolve(val);
      }
      function notice(msg) {
        noticeEl.textContent = msg || "";
        noticeEl.hidden = !msg;
      }
      const parentOf = (p) => {
        const s = String(p || "").replace(/\/+$/, "");
        const i = s.lastIndexOf("/");
        return i <= 0 ? "/" : s.slice(0, i);
      };
      const fullOf = (it) => (it.path && it.path.startsWith("/"))
        ? it.path : (cur === "/" ? "/" + it.name : cur + "/" + it.name);
      function mark() {
        list.querySelectorAll(".fp-item").forEach(el =>
          el.classList.toggle("picked", el.dataset.path === selected));
        okBtn.disabled = !selected;
        detailEl.textContent = selected || "";
      }
      function render() {
        const q = filterEl.value.trim().toLowerCase();
        const hit = lastItems.filter(it => !q || String(it.name).toLowerCase().includes(q));
        const dirs = hit.filter(it => it.is_dir).sort((a, b) => a.name.localeCompare(b.name, "zh"));
        const files = hit.filter(it => !it.is_dir).sort((a, b) => a.name.localeCompare(b.name, "zh"));
        if (!dirs.length && !files.length) {
          list.innerHTML = '<div class="fp-empty">' + (q ? "没有匹配的文件或文件夹" : "这个文件夹是空的") + '</div>';
          return;
        }
        const exes = ["py", "sh", "js", "ts", "php", "go", "rb", "lua", "pl", "ps1", "bat", "cmd"];
        list.innerHTML =
          dirs.map(it => '<div class="fp-item fp-dir" data-path="' + escAttr(fullOf(it)) + '">' +
            '<i class="bi bi-folder2"></i><span class="fp-name">' + esc(it.name) + '</span>' +
            '<span class="fp-kind">文件夹</span></div>').join("") +
          files.map(it => {
            const p = fullOf(it);
            const ext = String(it.name).split(".").pop().toLowerCase();
            const icon = exes.includes(ext) ? "bi-file-earmark-code" : "bi-file-earmark";
            return '<div class="fp-item fp-file' + (p === selected ? " picked" : "") +
              '" data-path="' + escAttr(p) + '">' +
              '<i class="bi ' + icon + '"></i><span class="fp-name">' + esc(it.name) + '</span>' +
              '<span class="fp-kind">' + (ext && ext !== String(it.name).toLowerCase() ? "." + ext : "文件") +
              '</span></div>';
          }).join("");
        list.querySelectorAll(".fp-item").forEach(el => {
          el.onclick = () => {
            if (el.classList.contains("fp-dir")) { go(el.dataset.path); return; }
            selected = (selected === el.dataset.path) ? "" : el.dataset.path;
            mark();
          };
          el.ondblclick = () => {
            if (el.classList.contains("fp-file")) close(el.dataset.path);
          };
        });
      }
      async function go(path) {
        if (busy) return;
        let target = String(path || "").replace(/\/+$/, "");
        if (!target.startsWith("/")) {
          target = (typeof ROOT !== "undefined" && ROOT && ROOT.startsWith("/"))
            ? ROOT.replace(/\/+$/, "") : "/";
        }
        if (!target) target = "/";
        busy = true;
        pathEl.textContent = target;
        filterEl.value = "";
        notice("");
        list.innerHTML = '<div class="fp-empty">加载中…</div>';
        try {
          const d = await apiFiles(target, false);
          const actual = String(d.current_path_abs || "").replace(/\/+$/, "");
          if (actual && actual !== target) {
            cur = actual;
            pathEl.textContent = actual;
            notice("「" + target + "」不存在，已回到 " + actual);
          } else {
            cur = target;
          }
          lastItems = d.items || [];
          render();
          list.scrollTop = 0;
          mark();
        } catch (e) {
          lastItems = [];
          list.innerHTML = '<div class="fp-empty fp-err">' + esc(e.message || "无法读取该目录") + '</div>';
        } finally {
          busy = false;
        }
      }

      box.querySelector(".fp-up").onclick = () => go(parentOf(cur));
      box.querySelector(".fp-project").onclick = () => {
        if (typeof ROOT !== "undefined" && ROOT) go(ROOT);
      };
      box.querySelector(".fp-root").onclick = () => go("/");
      box.querySelector(".cd-x").onclick = () => close(null);
      box.querySelector('[data-act="cancel"]').onclick = () => close(null);
      okBtn.onclick = () => { if (selected) close(selected); };
      filterEl.oninput = render;
      ov.onmousedown = (e) => { if (e.target === ov) close(null); };
      document.addEventListener("keydown", onKey, true);
      go(cur);
      filterEl.focus();
    });
  }

  /* 从文件右键「添加定时任务…」：按文件类型推断解释器，预填名称 / 命令 / 工作目录。
     任务名称默认取【项目文件夹名】（当前打开的项目根目录名，如 File_Flask），
     项目没打开时退回文件所在目录名，再退回文件名。 */
  const cronLastSeg = (p) => String(p || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
  async function cronFromFile(path, name) {
    let sug = {};
    try {
      const r = await fetch("/api/cron/suggest", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: path }),
      });
      sug = await r.json();
      if (sug.error) sug = {};
    } catch (_) { sug = {}; }
    const proj = (typeof ROOT !== "undefined" && ROOT) ? cronLastSeg(ROOT) : "";
    const fallback = cronLastSeg(sug.cwd || path);
    const stem = String(name || "").replace(/\.[^.]+$/, "") || name || "定时任务";
    cronOpenEditor(null, {
      name: proj || fallback || stem,
      command: sug.command || path,
      cwd: sug.cwd || (typeof ROOT !== "undefined" ? ROOT : ""),
      cron: "0 0 * * *",                     // 默认每天 0 点，进编辑器可直接改
      timeout: 0,
      enabled: true,
    });
    toast(sug.runner ? ("已按 " + sug.runner + " 预填命令，改成需要的时间后保存即可")
                     : "已预填文件路径，补全命令与时间后保存即可", "info");
  }

  /* ---------- 执行记录 + 日志 ---------- */
  async function cronOpenRuns(t, keepLog) {
    const ov = cronEnsureModal();
    CRON.runTask = t;
    if (!keepLog || !ov.querySelector(".cron-runs-dialog")) {
      const pre = CRON.logRun ? CRON.logRun.id : "";
      CRON.logRun = null; CRON.logOffset = 0; CRON.notifyRun = null; CRON.notifyKey = undefined;
      ov.innerHTML =
        '<div class="cron-dialog cron-runs-dialog">' +
          '<div class="cd-head"><i class="bi bi-list-ul"></i><span></span>' +
            '<button class="cd-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
          '<div class="cr-body">' +
            '<div class="cr-list scroll-thin" id="cronRunList"><div class="ph">加载中…</div></div>' +
            '<div class="cr-logwrap">' +
              '<div class="cr-log-head"><span id="cronLogTitle">选择左侧的一条记录查看日志</span>' +
                '<span class="cd-spacer"></span>' +
                '<button class="cr-mini" id="cronLogRefresh" title="刷新日志"><i class="bi bi-arrow-clockwise"></i></button>' +
              '</div>' +
              '<pre class="cr-log scroll-thin" id="cronLog"></pre>' +
              '<div class="cr-nf" id="cronNotify">' +
                '<div class="cr-nf-head" id="cronNotifyHead" title="点击折叠 / 展开">' +
                  '<i class="bi bi-bell"></i><span>通知记录</span>' +
                  '<span class="cr-nf-sum" id="cronNotifySum"></span>' +
                  '<span class="cd-spacer"></span>' +
                  '<button class="cr-mini" id="cronNotifyRefresh" title="刷新通知记录"><i class="bi bi-arrow-clockwise"></i></button>' +
                  '<i class="bi bi-chevron-down cr-nf-arrow"></i>' +
                '</div>' +
                '<div class="cr-nf-list scroll-thin" id="cronNotifyList"></div>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="cd-foot"><span class="cd-spacer"></span>' +
            '<button class="cd-btn" id="cronRunsClear" title="清空非运行中的执行记录">清空记录</button>' +
            '<button class="cd-btn" id="cronRunsClose">关闭</button></div>' +
        '</div>';
      ov.style.display = "flex";
      ov.querySelector(".cd-x").onclick = cronCloseModal;
      $("cronRunsClose").onclick = cronCloseModal;
      $("cronRunsClear").onclick = async () => {
        const ok = await uiConfirm("清空执行记录", "确定清空「" + t.name + "」的历史执行记录与日志吗？（正在运行的会保留）", "清空", true);
        if (!ok) return;
        const d = await cronAct("/api/cron/clear-runs", { id: t.id });
        if (d.error) { toast(d.error, "err"); return; }
        toast("已清空 " + (d.removed || 0) + " 条记录", "ok");
        cronLoadRuns(t, pre);
      };
      $("cronLogRefresh").onclick = () => cronLoadLog(CRON.logRun, true);
      // 通知记录：点标题折叠 / 展开，刷新按钮重新拉取当前这次执行的推送结果
      const nfHead = $("cronNotifyHead"), nfBox = $("cronNotify");
      if (nfHead && nfBox) {
        nfHead.onclick = (e) => {
          if (e.target.closest("button")) return;
          nfBox.classList.toggle("off");
        };
      }
      const nfBtn = $("cronNotifyRefresh");
      if (nfBtn) {
        nfBtn.onclick = (e) => {
          e.stopPropagation();
          cronLoadNotify(CRON.logRun);
        };
      }
    }
    ov.querySelector(".cd-head span").textContent = "执行记录 · " + t.name;
    cronLoadRuns(t, keepLog ? (CRON.logRun ? CRON.logRun.id : "") : "");
  }
  async function cronLoadRuns(t, selectId) {
    const r = await fetch("/api/cron/runs?task_id=" + encodeURIComponent(t.id) + "&limit=60");
    const d = await r.json().catch(() => ({}));
    const runs = d.runs || [];
    CRON.runs = runs;
    const box = $("cronRunList");
    if (!box) return;
    if (!runs.length) {
      box.innerHTML = '<div class="ph">还没有执行记录</div>';
      $("cronLogTitle").textContent = "还没有执行记录";
      cronPaintLog($("cronLog"), "");
      const nf = $("cronNotifyList");
      if (nf) nf.innerHTML = '<div class="cr-nf-empty">还没有执行记录</div>';
      return;
    }
    box.innerHTML = "";
    const target = runs.find(x => x.id === selectId) || runs[0];
    runs.forEach(x => {
      const [sText, sCls] = cronStatusInfo(x.status);
      const row = document.createElement("div");
      row.className = "cr-row" + (target && x.id === target.id ? " on" : "");
      row.setAttribute("data-rid", x.id);
      const byManual = x.trigger === "manual";
      row.innerHTML = '<span class="cr-dot ' + sCls + '"></span>' +
        '<div class="cr-row-m"><div class="cr-row-t">' + esc(cronFmtTime(x.started_at)) +
          ' <span class="cr-by" title="' + (byManual ? "手动触发" : "定时触发") + '">' +
            '<i class="bi ' + (byManual ? "bi-hand-index" : "bi-clock") + '"></i>' +
            (byManual ? "手动" : "定时") + '</span></div>' +
          '<div class="cr-row-s">' + esc(sText) + (x.status !== "running" ? " · " + cronFmtDur(x.duration) : "") + '</div></div>';
      row.onclick = () => {
        box.querySelectorAll(".cr-row").forEach(e => e.classList.remove("on"));
        row.classList.add("on");
        cronLoadLog(x);
      };
      box.appendChild(row);
    });
    if (target) cronLoadLog(target);
  }
  /* ---------- 日志按输出类型着色 ----------
     把日志按行拆成 <div class="cr-line 类型">，用不同背景色区分：
     命令回显 / 执行头 / 分隔标题 / 成功 / 失败 / JSON 结构化输出（样式见 36_定时任务.css）。 */
  function cronLogLineCls(line) {
    const t = line.trim();
    if (!t) return "";
    /* 执行头 / 结束行：只有脚本自己打印的结构性行才染色，
       带时间戳的普通输出（如「[时间] Flexus 实例…」）仍按内容判类型 */
    if (/^\[\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\]/.test(t) &&
        /开始执行|执行完成|执行失败|执行超时|已停止|执行中断|已中断|安排重试|自动重试/.test(t)) {
      if (/成功|执行完成|已完成/.test(t) && !/失败|超时|错误/.test(t)) return "head ok";
      if (/失败|超时|错误|中断/.test(t)) return "head err";
      return "head";
    }
    /* 命令回显（脚本里以「$ 」开头的行） */
    if (/^\$ /.test(t)) return "cmd";
    /* 分隔标题：------ 系统接口输出（xxx） ------ */
    if (/^[-=]{3,}.*[-=]{3,}$/.test(t)) return "sec";
    /* JSON / 结构化输出：单独一行的括号、{"key" 开头、带缩进的 "key": value
       这一条必须排在成功 / 失败关键词之前，否则 '"success": 0' 会被整行染绿；
       括号判定要求整行只有括号，避免把「[2026-11-21 …] 输出」误当成 JSON */
    if (/^[\{\}\[\]]\s*,?$/.test(t) || /^[{\[]\s*"/.test(t) || /^"[^"]+"\s*:/.test(t)) return "json";
    /* 结果标记行优先：「✓ … failed 0」不能因为出现 failed 就判成失败 */
    if (/^[✓✔]|✅/.test(t)) return "ok";
    if (/^[✗✘]|❌/.test(t)) return "err";
    /* 失败 / 错误 */
    if (/Traceback|Exception|Error\b|error:|failed|failure|失败|超时|错误|退出码 [1-9]/.test(t)) return "err";
    /* 成功 / 完成 */
    if (/success|\bok\b|成功|已完成|done\b/.test(t)) return "ok";
    return "";
  }
  /* 不同类型之间补一行空隙（.cr-line.gap）：否则命令 / 输出 / 结果块挤在一起看不清界线。
     state 跨增量调用保存上一行的类型，避免在分块拉取时把同一个块切断。
     原文里本来就有空行时不再重复补，免得空白过多。 */
  /* 悬停提示文案：鼠标停在任意一行日志上都能看到这行属于哪种输出（title 由 16_ 统一美化） */
  const CRON_LOG_TYPE = {
    "": "普通输出",
    cmd: "命令回显",
    head: "执行开始",
    "head ok": "执行完成",
    "head err": "执行失败 / 超时",
    sec: "分区标题",
    ok: "成功输出",
    err: "错误输出",
    json: "JSON / 结构化输出"
  };
  function cronLogLinesHtml(text, extra, state) {
    const lines = String(text == null ? "" : text).split("\n");
    if (lines.length && lines[lines.length - 1] === "") lines.pop();
    const st = state || {};
    let out = "";
    lines.forEach(function (l) {
      const cls = cronLogLineCls(l);
      const has = l.trim() !== "";
      if (has && st.prev && st.prev !== cls && !st.lastEmpty) out += '<div class="cr-line gap"></div>';
      out += '<div class="cr-line' + (cls ? " " + cls : "") + (extra ? " " + extra : "") +
        '" title="' + (CRON_LOG_TYPE[cls] || "普通输出") + '">' +
        (l ? esc(l) : "") + '</div>';
      /* 普通输出行也记成一种类型（out），这样「普通输出 → 成功 / 失败」之间同样留白 */
      if (has) st.prev = cls || "out";
      st.lastEmpty = !has;
    });
    return out;
  }
  /* 增量追加：只渲染到最后一个换行为止的完整行，
     剩下半行留作临时行（下次拉取时先移除再加），避免 JSON 半行被提前染色后闪烁 */
  function cronAppendLog(pre, chunk) {
    if (!pre) return;
    const buf = (pre.__tail || "") + chunk;
    const i = buf.lastIndexOf("\n");
    const done = i >= 0 ? buf.slice(0, i + 1) : "";
    const tail = i >= 0 ? buf.slice(i + 1) : buf;
    pre.__tail = tail;
    pre.__logState = pre.__logState || { prev: "", lastEmpty: true };
    const old = pre.querySelector(".cr-line.is-tail");
    if (old) old.remove();
    if (done) pre.insertAdjacentHTML("beforeend", cronLogLinesHtml(done, "", pre.__logState));
    /* 临时半行不补空隙：它随时会被移除重画，插了会在下一次残留一条空行 */
    if (tail) pre.insertAdjacentHTML("beforeend", cronLogLinesHtml(tail, "is-tail"));
    /* 行数上限：长任务每秒追加，不裁剪会让 <pre> 里的 DOM 节点无限增长。
       保留最近 2000 行（与运行日志一致），移除最早的完整行。 */
    const lines = pre.querySelectorAll(".cr-line");
    const MAX = 2000;
    if (lines.length > MAX) {
      for (let k = 0; k < lines.length - MAX; k++) {
        if (lines[k].parentNode) lines[k].parentNode.removeChild(lines[k]);
      }
    }
  }
  /* 整段重绘（切换记录 / 详情重建） */
  function cronPaintLog(pre, text) {
    if (!pre) return;
    pre.__tail = "";
    pre.__logState = { prev: "", lastEmpty: true };
    pre.innerHTML = cronLogLinesHtml(text, "", pre.__logState);
  }
  function cronLoadLog(run, force) {
    if (!run) return;
    CRON.logRun = run;
    const pre = $("cronLog");
    const title = $("cronLogTitle");
    if (!pre) return;
    if (force) { CRON.logOffset = 0; cronPaintLog(pre, ""); }
    const [sText] = cronStatusInfo(run.status);
    title.textContent = cronFmtTime(run.started_at) + " · " + sText +
      (run.exit_code === null || run.exit_code === undefined ? "" : " · 退出码 " + run.exit_code);
    cronLoadNotify(run);
    clearTimeout(CRON.logTimer);
    const pull = () => {
      fetch("/api/cron/log?run_id=" + encodeURIComponent(run.id) + "&offset=" + CRON.logOffset)
        .then(r => r.json()).then(d => {
          if (d.error) { cronAppendLog(pre, "\n[读取失败] " + d.error + "\n"); return; }
          if (d.text) {
            CRON.logOffset = d.offset;
            const nearBottom = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 60;
            cronAppendLog(pre, d.text);
            if (nearBottom) pre.scrollTop = pre.scrollHeight;
          }
          if (d.running) CRON.logTimer = setTimeout(pull, 1000);
          else {
            cronRefreshRunRow(run.id, d.status);
            // 通知是在执行结束后才发的：稍等一下再拉一次，避免停在「没有通知」
            setTimeout(() => {
              if (CRON.logRun && CRON.logRun.id === run.id && $("cronNotifyList")) cronLoadNotify(run);
            }, 1200);
          }
        }).catch(() => { CRON.logTimer = setTimeout(pull, 1500); });
    };
    pull();
  }
  function cronRefreshRunRow(rid, status) {
    const [sText, sCls] = cronStatusInfo(status);
    const row = document.querySelector('#cronRunList .cr-row[data-rid="' + rid + '"]');
    if (row) {                                    // 执行结束：是圆点和文字一起更新，别只换个颜色
      const dot = row.querySelector(".cr-dot");
      if (dot) dot.className = "cr-dot " + sCls;
      const sEl = row.querySelector(".cr-row-s");
      if (sEl) sEl.textContent = sText;
    }
    if (CRON.logRun && CRON.logRun.id === rid) {   // 日志标题里的状态也跟着改
      CRON.logRun.status = status;
      const title = $("cronLogTitle");
      if (title) {
        title.textContent = cronFmtTime(CRON.logRun.started_at) + " · " + sText +
          (CRON.logRun.exit_code === null || CRON.logRun.exit_code === undefined
            ? "" : " · 退出码 " + CRON.logRun.exit_code);
      }
    }
    loadCron({ silent: true });
  }

  /* ---------- 通知记录（本次执行推送了哪些渠道、成功与否） ---------- */
  const CRON_NF_CH = { desktop: "桌面", email: "邮件", smtp: "邮件",
                       dingtalk: "钉钉", telegram: "Telegram", pushplus: "PushPlus",
                       web: "网页版" };
  const CRON_NF_EVENT = { success: ["执行成功", "ok"], fail: ["执行失败", "bad"],
                          timeout: ["执行超时", "warn"], retry: ["安排重试", "warn"] };
  const CRON_NF_SKIP = { disabled: "通知总开关未开启", "event-off": "该事件未勾选",
                         "task-off": "任务关闭了「执行后发送通知」" };
  async function cronLoadNotify(run) {
    const list = $("cronNotifyList");
    if (!list || !run) return;
    // 同一条执行重复刷新时保留已有内容（不再闪「加载中」），否则高度会一跳一跳
    const sameRun = CRON.notifyRun === run.id && CRON.notifyKey !== undefined;
    CRON.notifyRun = run.id;
    if (!sameRun) {
      CRON.notifyKey = null;
      const sum = $("cronNotifySum");
      if (sum) sum.textContent = "";
      list.innerHTML = '<div class="cr-nf-empty">加载中…</div>';
    }
    let key, recs = null, errText = "";
    try {
      // 读该次执行日志旁的 .notify.json：只含这一次执行自己的通知，不会混进别的任务
      const r = await fetch("/api/cron/notify-log?run_id=" + encodeURIComponent(run.id));
      const d = await r.json().catch(() => ({}));
      if (CRON.notifyRun !== run.id) return;       // 期间切了别的执行记录：丢弃
      if (!r.ok && !d.error) errText = "通知记录接口不可用，请重启服务后重试";
      else if (d.error) errText = String(d.error);
      else recs = d.records || [];
    } catch (_) {
      if (CRON.notifyRun !== run.id) return;
      errText = "通知记录加载失败";
    }
    if (errText) {
      key = "err:" + errText;
      if (key === CRON.notifyKey) return;
      CRON.notifyKey = key;
      list.innerHTML = '<div class="cr-nf-empty">' + esc(errText) + '</div>';
      return;
    }
    key = run.id + "|" + JSON.stringify(recs);
    if (key === CRON.notifyKey) return;            // 数据没变：不重绘，避免布局抖动
    CRON.notifyKey = key;
    cronRenderNotify(recs);
  }
  function cronRenderNotify(recs) {
    const list = $("cronNotifyList"), sum = $("cronNotifySum");
    if (!list) return;
    if (!recs.length) {
      if (sum) sum.textContent = "";
      list.innerHTML = '<div class="cr-nf-empty">本次执行没有通知记录' +
        '<div>可能是该事件没勾选 / 通知总开关关闭，或这条执行早于功能更新' +
        '（从更新后新发起的执行开始记录）。</div></div>';
      return;
    }
    let okN = 0, badN = 0;
    recs.forEach(r => {
      const chs = Object.keys(r.channels || {});
      if (!chs.length) return;
      if (chs.every(k => (r.channels[k] || {}).ok)) okN++;
      else badN++;
    });
    if (sum) sum.textContent = "共 " + recs.length + " 条" + (okN + badN ? " · 成功 " + okN + " / 失败 " + badN : "");
    list.innerHTML = cronNotifyItemsHtml(recs);
    // 点网页版渠道 / 「复制」→ 复制地址；点其它区域 → 展开明细
    list.onclick = cronNotifyAreaClick;
  }
  /* 通知条目 HTML（抽屉与大页详情共用；样式见 .cr-nf-*） */
  function cronNotifyItemsHtml(recs) {
    return recs.map(r => {
      const [evText, evCls] = CRON_NF_EVENT[r.event] || ["通知", ""];
      const chs = Object.keys(r.channels || {});
      const chips = chs.length
        ? chs.map(k => {
            const c = r.channels[k] || {};
            // 网页版：地址可一键复制（点 chip 就复制，不用展开明细）
            const webUrl = k === "web" ? cronWebUrlOf(c.detail) : "";
            return '<span class="cr-nf-ch ' + (c.ok ? "ok" : "bad") + (webUrl ? " has-url" : "") + '"' +
              (webUrl
                ? ' data-web-url="' + escAttr(webUrl) + '" title="点击在新标签页打开网页版通知：' +
                  escAttr(webUrl) + '"'
                : ' title="' + escAttr(c.detail || "") + '"') +
              '><i class="bi ' + (c.ok ? "bi-check-circle" : "bi-x-circle") +
              '"></i>' + esc(CRON_NF_CH[k] || k) +
              (webUrl ? '<i class="bi bi-clipboard"></i>' : "") + '</span>';
          }).join("")
        : '<span class="cr-nf-ch skip"><i class="bi bi-slash-circle"></i>' +
            esc(CRON_NF_SKIP[r.skipped] || (r.skipped ? "未发送" : "没有启用的渠道")) + '</span>';
      const title = String(r.title || "").trim() || (r.skipped ? "未发送通知" : "（无标题）");
      const body = String(r.body || "").trim();
      // 这条通知整体成没成功（渠道都没启用时按「未发送」算）。
      // 逐个渠道分开显示、各自用自己的颜色：成功的绿、失败的红，一眼看出谁挂了。
      const okN = chs.filter(k => (r.channels[k] || {}).ok).length;
      const badN = chs.length - okN;
      let rCls = "skip", rIco = "bi-slash-circle", rHtml = "";
      if (!chs.length) {
        rHtml = '<span class="skip"><i class="bi bi-exclamation-triangle-fill"></i>未发送：' +
          esc(CRON_NF_SKIP[r.skipped] || (r.skipped ? "本次未推送" : "没有启用的渠道")) + '</span>';
      } else {
        rHtml = chs.map(k => {
          const c = r.channels[k] || {};
          // 成功 → 对勾；失败 → 叉（每个渠道各自一枚图标，颜色随成功 / 失败）
          return '<span class="' + (c.ok ? "ok" : "bad") + '">' +
            '<i class="bi ' + (c.ok ? "bi-check-circle-fill" : "bi-x-circle-fill") + '"></i>' +
            esc(CRON_NF_CH[k] || k) + (c.ok ? " 成功" : " 失败") + '</span>';
        }).join('<span class="cr-nf-sep">·</span>');
        if (!badN) { rCls = "ok"; rIco = "bi-check-circle"; }
        else if (!okN) { rCls = "bad"; rIco = "bi-x-circle"; rHtml += '<span class="cr-nf-hint">（点渠道看原因）</span>'; }
        else { rCls = "warn"; rIco = "bi-exclamation-triangle"; }
      }
      // 展开后逐渠道显示发送结果（成功是「已发送」，失败是接口返回的错误原因）
      const detail = chs.length
        ? '<div class="cr-nf-detail">' + chs.map(k => {
            const c = r.channels[k] || {};
            const dlUrl = k === "web" ? cronWebUrlOf(c.detail) : "";
            return '<div class="cr-nf-dl ' + (c.ok ? "ok" : "bad") + '">' +
              '<i class="bi ' + (c.ok ? "bi-check-circle" : "bi-x-circle") + '"></i>' +
              '<b>' + esc(CRON_NF_CH[k] || k) + '</b>' +
              '<span>' + cronLinkify(c.detail || (c.ok ? "已发送" : "发送失败")) + '</span>' +
              (dlUrl ? '<button type="button" class="cr-nf-copy" data-copy-web="' + escAttr(dlUrl) +
                '" title="复制网页地址"><i class="bi bi-clipboard"></i> 复制</button>' : "") +
              '</div>';
          }).join("") + '</div>'
        : "";
      return '<div class="cr-nf-item">' +
        '<div class="cr-nf-top">' +
          '<span class="cr-nf-ev ' + evCls + '">' + evText + '</span>' +
          '<span class="cr-nf-t" title="' + esc(title) + '">' + esc(title) + '</span>' +
          '<span class="cr-nf-time">' + cronFmtTime(r.ts) + '</span>' +
        '</div>' +
        '<div class="cr-nf-chs" title="点击展开 / 收起发送明细">' + chips + '</div>' +
        (body ? '<div class="cr-nf-body" title="点击展开 / 收起">' + esc(body) + '</div>' : "") +
        '<div class="cr-nf-result ' + rCls + '"><i class="bi ' + rIco + '"></i>' +
          '<span class="cr-nf-rlist">' + rHtml + '</span></div>' +
        detail +
      '</div>';
    }).join("");
  }

  function cronTick() {                             // 面板可见时刷新状态（运行中 2s，空闲 5s）
    clearTimeout(CRON.timer);
    if (!$("cronPanel") || !$("cronPanel").classList.contains("active")) return;
    const busy = (CRON.tasks || []).some(t => t.running);
    CRON.timer = setTimeout(async () => {
      // 出错也要续期：否则一次请求失败后侧栏就再也不刷新了
      try { await loadCron({ silent: true }); } catch (e) { console.warn("[cron] 侧栏刷新失败", e); }
      cronTick();
    }, busy ? 2000 : 5000);
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && $("cronModal") && $("cronModal").style.display !== "none") cronCloseModal();
  });

  /* ==================================================================
     编辑区「定时任务管理」大页（标签页形式）
       · 顶部：统计概览 + 搜索 / 状态筛选 + 刷新 / 新建
       · 勾选若干行 → 批量启用 / 停用 / 运行 / 删除
       · 中部表格：名称 / 计划(含下次运行) / 状态 / 命令 / 上次运行 / 操作
       · 右侧详情：任务信息 + 执行记录 + 实时日志（点记录即看）
     数据全部走 /api/cron/*，与侧栏、悬浮框共用同一套状态。
     ================================================================== */
  const CRON_VIEW_PATH = "\u0000cron";
  CRON.view = { sel: {}, kw: "", filter: "all", cur: "", runs: [], logRun: null,
                logOffset: 0, log: "", logTimer: null, timer: null, dsig: "", batchN: 0,
                notify: null, nfOpen: false };            // 通知记录默认收起，点标题右侧箭头再展开

  function cronOpenView(tid) {
    let tab = findTab(CRON_VIEW_PATH);
    if (!tab) {
      const host = document.createElement("div");
      host.className = "cm-host cron-view-host";
      host.innerHTML = '<div class="cron-view" id="cronView"></div>';
      const dw = currentWrap();
      (dw || edGroups).appendChild(host);
      tab = {
        path: CRON_VIEW_PATH, host: host, cm: null, original: "", dirty: false,
        group: curGroup, name: "定时任务", displayPath: "定时任务", relPath: "",
        // 与左侧「定时任务」活动栏图标同色（--ide-c-cron）
        iconHtml: '<i class="bi bi-alarm" style="color:var(--ide-c-cron)"></i>',
      };
      tab.onBeforeClose = () => {
        clearTimeout(CRON.view.timer); clearTimeout(CRON.view.logTimer);
        CRON.view.timer = CRON.view.logTimer = null;
        return true;
      };
      // 切回本标签时立刻同步一次（否则要等一个周期才看到最新状态）
      tab.onActivate = () => cronViewOnActivate();
      tabs.push(tab);
      renderTabsAll();
    }
    activate(tab);
    // catch 兜底：首次渲染若报错也要把轮询救起来，否则界面会一直停在打开时的状态
    cronViewRefresh(true).catch(e => console.warn("[cron] 首次加载失败", e)).then(() => {
      try { if (tid) cronViewSelect(tid); } catch (e) { console.warn("[cron] 选中任务失败", e); }
      cronViewTick();
    });
    return tab;
  }
  function cronViewActive() { return !!findTab(CRON_VIEW_PATH) && active && active.path === CRON_VIEW_PATH; }
  function cronViewOnActivate() {
    // 延到下一个事件循环：DOM 刚切过来，避免和 activate 内部的渲染抢执行
    setTimeout(() => {
      if (!cronViewActive()) return;
      cronViewFitCols();                            // 后台标签页创建时宽度是 0，切回来要重算列
      cronTaskChannelsLoad();                       // 通知设置可能刚改过：刷一次渠道配置（详情里的「通知渠道」要用）
      cronViewRefresh().catch(() => {});
      cronViewTick();
    }, 0);
  }
  /* 自动刷新：运行中 1.5s 一次，空闲 5s 一次；
     无论这一轮成功还是抛异常都必须续上，否则一次渲染报错就会让界面永久停在旧状态。 */
  function cronViewTick() {
    clearTimeout(CRON.view.timer);
    if (!cronViewActive()) return;
    const runs = CRON.view.runs || [];
    const busy = (CRON.tasks || []).some(t => t.running) || runs.some(x => x.status === "running");
    CRON.view.timer = setTimeout(async () => {
      try { await cronViewRefresh(); } catch (e) { console.warn("[cron] 自动刷新失败", e); }
      cronViewTick();
    }, busy ? 1500 : 5000);
  }

  /* ---------- 数据 ---------- */
  async function cronViewRefresh(force) {
    if (!findTab(CRON_VIEW_PATH)) return;
    try {
      const r = await fetch("/api/cron/tasks");
      const d = await r.json();
      CRON.tasks = d.tasks || [];
      cronUpdateBadge();
    } catch (_) { /* 保留旧数据，不打断界面 */ }
    // 选中任务若已被删除：清掉详情
    if (CRON.view.cur && !(CRON.tasks || []).some(t => t.id === CRON.view.cur)) {
      CRON.view.cur = ""; CRON.view.runs = []; CRON.view.logRun = null;
      CRON.view.log = ""; CRON.view.logOffset = 0;
      clearTimeout(CRON.view.logTimer);
    }
    // 详情里的执行记录也要同步（执行中 → 成功 / 失败，否则会一直亮着「执行中」）
    if (CRON.view.cur) await cronViewRunsQuiet();
    try {
      if (force || !$("cvTbody")) cronViewRender();
      else { cronViewPaintHead(); cronViewPaintRows(); }
      if ($("cvDetail")) cronViewPaintDetail();
      // 侧栏面板也停在同一页时才重建（避免无谓重绘）
      if ($("cronPanel") && $("cronPanel").classList.contains("active")) renderCronList();
    } catch (e) {
      console.warn("[cron] 刷新界面失败", e);      // 渲染异常不能中断轮询，见 cronViewTick
    }
  }
  /* 只更新执行记录数据，不重建详情（避免日志框被反复重置滚动位置） */
  async function cronViewRunsQuiet() {
    const tid = CRON.view.cur;
    if (!tid) return;
    try {
      const r = await fetch("/api/cron/runs?task_id=" + encodeURIComponent(tid) + "&limit=80");
      const d = await r.json();
      if (CRON.view.cur !== tid) return;           // 期间切了任务：丢弃
      CRON.view.runs = d.runs || [];
    } catch (_) { /* 网络抖动：保留旧数据 */ }
  }
  /* 详情区的内容指纹：任务状态 / 统计 / 执行记录状态，任一变化才重建 */
  function cronViewDetailSig() {
    const t = (CRON.tasks || []).find(x => x.id === CRON.view.cur);
    if (!t) return CRON.view.cur ? "missing:" + CRON.view.cur : "";
    const runs = CRON.view.runs || [];
    return [t.id, t.running ? 1 : 0, t.last_status || "", t.run_count || 0,
            t.ok_count || 0, t.fail_count || 0, (CRON.view.logRun || {}).id || "",
            t.notify ? 1 : 0, t.notify_channels || "",       // 通知开关 / 渠道变了也要重绘详情
            runs.map(x => x.id + ":" + x.status + ":" + (x.duration || 0)).join("|")].join("~");
  }
  function cronViewPaintDetail(force) {
    const sig = cronViewDetailSig();
    if (!force && sig === CRON.view.dsig) return;
    CRON.view.dsig = sig;
    cronViewRenderDetail();
  }
  function cronViewStats() {
    const list = CRON.tasks || [];
    return {
      total: list.length,
      enabled: list.filter(t => t.enabled).length,
      running: list.filter(t => t.running).length,
      ok: list.reduce((a, t) => a + (t.ok_count || 0), 0),
      fail: list.reduce((a, t) => a + (t.fail_count || 0), 0),
    };
  }
  function cronViewFiltered() {
    const kw = (CRON.view.kw || "").trim().toLowerCase();
    const f = CRON.view.filter;
    return (CRON.tasks || []).filter(t => {
      if (f === "enabled" && !t.enabled) return false;
      if (f === "disabled" && t.enabled) return false;
      if (f === "running" && !t.running) return false;
      if (!kw) return true;
      return [t.name, t.command, t.cron, t.remark].some(v => String(v || "").toLowerCase().indexOf(kw) >= 0);
    });
  }

  /* ---------- 渲染 ---------- */
  function cronViewStatsHtml() {
    const s = cronViewStats();
    return '<span class="cv-stat"><b>' + s.total + '</b> 总任务</span>' +
      '<span class="cv-stat ok"><b>' + s.enabled + '</b> 已启用</span>' +
      '<span class="cv-stat run"><b>' + s.running + '</b> 运行中</span>' +
      '<span class="cv-stat ok"><b>' + s.ok + '</b> 成功</span>' +
      '<span class="cv-stat bad"><b>' + s.fail + '</b> 失败</span>';
  }
  function cronViewBatchHtml() {
    const n = Object.keys(CRON.view.sel).length;
    if (!n) return "";
    return '<div class="cv-batch" id="cvBatch">已选 <b>' + n + '</b> 项：' +
      '<button class="cv-btn" data-batch="enable"><i class="bi bi-toggle-on"></i> 启用</button>' +
      '<button class="cv-btn" data-batch="disable"><i class="bi bi-toggle-off"></i> 停用</button>' +
      '<button class="cv-btn" data-batch="run"><i class="bi bi-play-fill"></i> 立即运行</button>' +
      '<button class="cv-btn danger" data-batch="delete"><i class="bi bi-trash"></i> 删除</button>' +
      '<button class="cv-btn" data-batch="none">取消选择</button></div>';
  }
  function cronViewPaintHead() {
    const st = $("cvStats");
    if (st) {
      const html = cronViewStatsHtml();
      if (st.innerHTML !== html) st.innerHTML = html;   // 统计没变就不动，避免每次刷新都闪一下
    }
    const n = Object.keys(CRON.view.sel).length;
    const old = $("cvBatch");
    if (!n) {
      if (old) old.remove();
      CRON.view.batchN = 0;
      return;
    }
    // 勾选数量没变就不重建批量栏（重建会让整行布局抖一下）
    if (old && CRON.view.batchN === n) return;
    if (old) old.remove();
    const head = $("cvHead");
    if (head) head.insertAdjacentHTML("beforeend", cronViewBatchHtml());
    CRON.view.batchN = n;
    cronViewBindBatch();
  }
  /* 一行内容的签名：只有这些字段真的变了才替换这一行（运行中每 1.5s 刷新也不会整表重绘） */
  function cronViewRowSig(t) {
    return JSON.stringify([t.id, t.running ? 1 : 0, t.enabled ? 1 : 0, t.last_status || "",
                           t.last_at || 0, t.last_ms || 0, t.run_count || 0,
                           (t.next && t.next[0]) || "", CRON.view.cur === t.id ? 1 : 0,
                           t.name || "", t.remark || "", t.cron || "", t.command || ""]);
  }
  function cronViewPaintRows() {
    const tb = $("cvTbody");
    if (!tb) return;
    const list = cronViewFiltered();
    if (!list.length) {
      const html = '<tr><td colspan="7" class="cv-empty">没有匹配的任务。可点右上角「新建任务」，' +
        '或在资源管理器里右键文件 →「添加定时任务…」。</td></tr>';
      if (tb.innerHTML !== html) tb.innerHTML = html;
      const all0 = $("cvAll");
      if (all0) all0.checked = false;
      return;
    }
    const rows = tb.querySelectorAll("tr[data-tid]");
    let sameShape = rows.length === list.length;
    if (sameShape) {
      for (let i = 0; i < list.length; i++) {
        if (rows[i].dataset.tid !== list[i].id) { sameShape = false; break; }
      }
    }
    if (!sameShape) {                                  // 行数 / 顺序变了：整表重建
      tb.innerHTML = list.map(cronViewRowHtml).join("");
      const fresh = tb.querySelectorAll("tr[data-tid]");
      list.forEach((t, i) => { if (fresh[i]) fresh[i].dataset.sig = cronViewRowSig(t); });
      const all1 = $("cvAll");
      if (all1) all1.checked = list.length > 0 && list.every(t => CRON.view.sel[t.id]);
      cronViewBindRows();
      return;
    }
    let changed = false;
    list.forEach((t, i) => {
      const tr = rows[i];
      const sig = cronViewRowSig(t);
      if (tr.dataset.sig === sig) return;              // 这一行没变化：原样保留
      const tmp = document.createElement("tbody");
      tmp.innerHTML = cronViewRowHtml(t);
      const fresh = tmp.firstElementChild;
      if (!fresh) return;
      fresh.dataset.sig = sig;
      tr.replaceWith(fresh);
      changed = true;
    });
    if (changed) cronViewBindRows();
    const all2 = $("cvAll");
    if (all2) all2.checked = list.length > 0 && list.every(t => CRON.view.sel[t.id]);
  }
  function cronViewRender() {
    const box = $("cronView");
    if (!box) return;
    box.innerHTML =
      '<div class="cv-head" id="cvHead">' +
        '<div class="cv-title"><i class="bi bi-alarm"></i><span>定时任务</span>' +
          '<span class="cv-stats" id="cvStats">' + cronViewStatsHtml() + '</span></div>' +
        '<div class="cv-tools">' +
          '<input class="cv-search" id="cvSearch" placeholder="搜索名称 / 命令 / cron / 备注…" spellcheck="false" autocomplete="off" value="' + escAttr(CRON.view.kw) + '">' +
          '<select class="cv-filter" id="cvFilter">' +
            [["all", "全部"], ["enabled", "已启用"], ["disabled", "已停用"], ["running", "运行中"]]
              .map(x => '<option value="' + x[0] + '"' + (CRON.view.filter === x[0] ? " selected" : "") + '>' + x[1] + '</option>').join("") +
          '</select>' +
          '<button class="cv-btn" id="cvRefresh" title="刷新"><i class="bi bi-arrow-clockwise"></i></button>' +
          '<button class="cv-btn primary" id="cvNew" title="新建定时任务"><i class="bi bi-plus-lg"></i> 新建任务</button>' +
        '</div>' +
        cronViewBatchHtml() +
      '</div>' +
      '<div class="cv-body">' +
        '<div class="cv-table-wrap scroll-thin"><table class="cv-table"><thead><tr>' +
          '<th class="cv-c"><input type="checkbox" id="cvAll" title="全选"></th>' +
          '<th>名称</th><th>计划</th><th>状态</th><th>命令</th><th>上次运行</th><th class="cv-a">操作</th>' +
        '</tr></thead><tbody id="cvTbody"></tbody></table></div>' +
        '<div class="cv-detail" id="cvDetail"></div>' +
      '</div>';
    cdlSelUpgrade(box);       // 任务面板的状态筛选下拉
    cronViewBindHead();
    cronViewPaintRows();
    cronViewRenderDetail();
    cronViewWatchSize();
    cronTaskChannelsLoad();                         // 详情里的「通知渠道」要按全局启用渠道判断
  }
  /* 表格宽度自适应：右侧详情展开后主区会变窄（约 700px），固定列宽会把「计划」挤没，
     所以窄的时候把「命令」列折进名称下方，把宽度让给名称 / 计划；再窄就把「上次运行」也收起。 */
  var cronViewRO = null;
  function cronViewFitCols() {
    const view = $("cronView");
    const wrap = document.querySelector("#cronView .cv-table-wrap");
    if (!view || !wrap) return;
    const w = wrap.clientWidth || 0;
    view.classList.toggle("cv-narrow", w > 0 && w < 900);
    view.classList.toggle("cv-tiny", w > 0 && w < 640);
  }
  function cronViewWatchSize() {
    cronViewFitCols();
    const wrap = document.querySelector("#cronView .cv-table-wrap");
    if (!wrap || typeof ResizeObserver === "undefined") return;
    if (!cronViewRO) cronViewRO = new ResizeObserver(cronViewFitCols);
    cronViewRO.disconnect();                        // 整页重建过：旧节点已经不在文档里
    cronViewRO.observe(wrap);
  }
  function cronViewRowHtml(t) {
    const stKey = t.running ? "running" : (t.last_status || "");
    const si = stKey ? cronStatusInfo(stKey) : ["未运行", ""];
    const on = CRON.view.cur === t.id ? " on" : "";
    const off = t.enabled ? "" : " off";
    const sel = CRON.view.sel[t.id] ? " checked" : "";
    return '<tr class="cv-row' + on + off + '" data-tid="' + t.id + '">' +
      '<td class="cv-c"><input type="checkbox" data-sel="' + t.id + '"' + sel + '></td>' +
      '<td class="cv-name"><div class="cv-name-t" title="' + escAttr(t.name) + '">' + esc(t.name) + '</div>' +
        (t.remark ? '<div class="cv-sub" title="' + escAttr(t.remark) + '">' + esc(t.remark) + '</div>' : "") +
        /* 窄屏下命令列会被折叠，这里留一份，避免看不到执行命令 */
        '<div class="cv-sub cv-name-cmd" title="' + escAttr(t.command) + '">' + esc(t.command) + '</div></td>' +
      '<td class="cv-plan"><code>' + esc(t.cron) + '</code>' +
        (t.next && t.next.length
          ? '<div class="cv-next" title="接下来的运行时间：' + escAttr(t.next.join(" · ")) + '">下次 ' +
            esc(t.next[0]) + '</div>'
          : "") + '</td>' +
      '<td><span class="ci-st ' + si[1] + '">' + esc(si[0]) + '</span>' +
        '<div class="cv-tgl">' +
          '<button class="cv-tgl-btn ' + (t.enabled ? "off" : "on") + '" data-act="toggle" title="' +
            (t.enabled ? "停止：不再按 cron 计划自动触发（不影响手动运行）"
                       : "启动：按 cron 计划自动触发") + '">' +
            '<i class="bi ' + (t.enabled ? "bi-pause-circle" : "bi-play-circle") + '"></i>' +
            (t.enabled ? "停止" : "启动") + '</button>' +
        '</div></td>' +
      '<td class="cv-cmd" title="' + escAttr(t.command) + '"><span class="cv-cmd-t">' + esc(t.command) + '</span></td>' +
      /* 列宽有限：列表里只到分钟，完整到秒的时间放 title */
      '<td class="cv-last" title="' + (t.last_at ? escAttr(cronFmtTime(t.last_at)) : "从未运行") + '">' + (t.last_at
        ? esc(cronFmtTime(t.last_at).slice(0, 11)) + '<div class="cv-sub">' + cronFmtDur(t.last_ms) + ' · 共 ' + (t.run_count || 0) + ' 次</div>'
        : '<span class="cv-sub">从未运行</span>') + '</td>' +
      '<td class="cv-a">' +
        (t.running
          ? '<button class="cv-ico v-stop" data-act="stop" title="停止本次执行"><i class="bi bi-stop-fill"></i></button>'
          : '<button class="cv-ico v-run" data-act="run" title="立即运行一次"><i class="bi bi-play-fill"></i></button>') +
        '<button class="cv-ico v-edit" data-act="edit" title="编辑"><i class="bi bi-pencil-square"></i></button>' +
        '<button class="cv-ico v-copy" data-act="copy" title="复制一份（默认停用）"><i class="bi bi-copy"></i></button>' +
        '<button class="cv-ico v-del" data-act="del" title="删除"><i class="bi bi-trash"></i></button>' +
      '</td></tr>';
  }
  /* 详情里的「通知渠道」：与「通知记录」里的渠道一样用「图标 + 底色胶囊」展示，
     并把「不会发通知」的情况说清楚（否则关了通知还挂着渠道名，看着像会推送）：
     · 任务关了通知 / 全局没启用渠道 / 选的渠道都被关掉 → 灰胶囊「未通知」（原因放 title）
     · 任务没指定渠道 → 列出通知设置里已启用的渠道 */
  function cronViewNotifyChips(t) {
    const chipOf = (key) => {
      const hit = CRON_TASK_NOTIFY_CHANNELS.find(c => c[0] === key);
      const label = hit ? hit[1] : (CRON_NF_CH[key] || key);
      const icon = hit ? hit[2] : "bi-bell";
      return '<span class="cv-nf-ch" title="' + escAttr(label) + '">' +
        '<i class="bi ' + icon + '"></i>' + esc(label) + '</span>';
    };
    const offChip = (why) => '<span class="cv-nf-ch off" title="' + escAttr(why) + '">' +
      '<i class="bi bi-bell-slash"></i>未通知</span>';
    if (!t.notify) return offChip("已关闭「执行后发送通知」，不会推送");
    const chs = String(t.notify_channels || "").split(",").map(s => s.trim()).filter(Boolean);
    const cfg = CRON.chanCfg && typeof CRON.chanCfg === "object" ? CRON.chanCfg : null;
    const enabled = cfg ? Object.keys(cfg).filter(k => cfg[k]) : null;
    if (enabled && !enabled.length) return offChip("「设置 → 定时任务通知」里没有启用任何渠道");
    if (!chs.length) {
      return enabled && enabled.length ? enabled.map(chipOf).join("")
        : '<span class="cv-nf-ch" title="跟随通知设置里已启用的渠道"><i class="bi bi-bell"></i>跟随通知设置</span>';
    }
    if (enabled) {
      const hit = chs.filter(c => enabled.indexOf(c) >= 0);
      if (!hit.length) return offChip("所选渠道都已在「设置 → 定时任务通知」里关闭");
      return hit.map(chipOf).join("");
    }
    return chs.map(chipOf).join("");
  }
  /* 值里要放 HTML（渠道胶囊等）时用这个，普通 KV 会转义 */
  function cronViewKVHtml(k, html) {
    return '<div class="cv-kv"><span class="cv-k">' + esc(k) + '</span>' +
      '<span class="cv-v cv-v-html">' + html + '</span></div>';
  }
  function cronViewKV(k, v, mono) {
    return '<div class="cv-kv"><span class="cv-k">' + esc(k) + '</span>' +
      '<span class="cv-v' + (mono ? " mono" : "") + '">' +
      esc(String(v == null || v === "" ? "—" : v)) + '</span></div>';
  }
  function cronViewRenderDetail() {
    const box = $("cvDetail");
    if (!box) return;
    const t = (CRON.tasks || []).find(x => x.id === CRON.view.cur);
    if (!t) {
      CRON.view.dsig = cronViewDetailSig();
      box.innerHTML = '<div class="cv-d-empty"><i class="bi bi-list-ul"></i>' +
        '<div>点击左侧任意一行，查看任务详情、执行记录与日志</div></div>';
      return;
    }
    const si = cronStatusInfo(t.running ? "running" : (t.last_status || ""));
    const runs = CRON.view.runs || [];
    box.innerHTML =
      '<div class="cv-d-head">' +
        '<div class="cv-d-title" title="' + escAttr(t.name) + '">' + esc(t.name) + '</div>' +
        '<span class="ci-st ' + si[1] + '">' + esc(si[0]) + '</span>' +
        '<span class="cv-sp"></span>' +
        (t.running
          ? '<button class="cv-btn danger" data-dact="stop"><i class="bi bi-stop-fill"></i> 停止</button>'
          : '<button class="cv-btn primary" data-dact="run"><i class="bi bi-play-fill"></i> 运行</button>') +
        '<button class="cv-btn" data-dact="edit" title="编辑"><i class="bi bi-pencil-square"></i></button>' +
        '<button class="cv-btn" data-dact="weblink" title="复制网页通知地址（/n/…）"><i class="bi bi-globe2"></i></button>' +
        '<button class="cv-btn" data-dact="runs" title="刷新执行记录"><i class="bi bi-arrow-clockwise"></i></button>' +
      '</div>' +
      '<div class="cv-d-info">' +
        cronViewKV("cron 表达式", t.cron) +
        cronViewKV("下次运行", (t.next && t.next.length) ? t.next.join("   ·   ") : "") +
        cronViewKV("任务类型", cronKindLabel(t.kind) +
          (t.kind === "code" ? "（" + cronLangLabel(t.lang) + "）" : "")) +
        (t.kind === "code" ? cronViewKV("代码", t.content || "", true)
          : t.kind === "ai" ? cronViewKV("固定提示词", t.content || "", true)
            : cronViewKV("执行命令", t.command, true)) +
        cronViewKV("工作目录", t.cwd || "（默认：任务所在项目目录）", true) +
        cronViewKV("超时", t.timeout ? (t.timeout + " 秒") : "不限时") +
        cronViewKV("运行统计", "共 " + (t.run_count || 0) + " 次 · 成功 " + (t.ok_count || 0) + " · 失败 " + (t.fail_count || 0)) +
        cronViewKVHtml("通知渠道", '<span class="cv-nf-chs">' + cronViewNotifyChips(t) + '</span>') +
        (t.remark ? cronViewKV("备注", t.remark) : "") +
      '</div>' +
      '<div class="cv-d-sub">执行记录 <span class="cv-sub">（' + runs.length + ' 条，点一行看日志）</span>' +
        '<span class="cv-sp"></span>' +
        '<button class="cv-btn" data-dact="clearruns" title="清空非运行中的历史记录">清空记录</button></div>' +
      '<div class="cv-run-list scroll-thin" id="cvRunList">' + (runs.length ? runs.map(x => {
        const xi = cronStatusInfo(x.status);
        const on = (CRON.view.logRun && CRON.view.logRun.id === x.id) ? " on" : "";
        return '<div class="cv-run-row' + on + '" data-rid="' + x.id + '">' +
          '<span class="cr-dot ' + xi[1] + '"></span>' +
          '<span class="cv-run-t">' + esc(cronFmtTime(x.started_at)) + '</span>' +
          '<span class="cv-sub cv-trigger" title="' + (x.trigger === "manual" ? "手动触发" : "定时触发") + '">' +
            '<i class="bi ' + (x.trigger === "manual" ? "bi-hand-index" : "bi-clock") + '"></i>' +
            (x.trigger === "manual" ? "手动" : "定时") + '</span>' +
          '<span class="cv-sp"></span>' +
          '<span class="cv-run-s">' + esc(xi[0]) +
            (x.status !== "running" ? " · " + cronFmtDur(x.duration) : "") + '</span></div>';
      }).join("") : '<div class="cv-d-empty-line">还没有执行记录</div>') + '</div>' +
      '<div class="cv-d-sub">日志' +
        (CRON.view.logRun ? ' <span class="cv-sub">' + esc(cronFmtTime(CRON.view.logRun.started_at)) + '</span>' : "") +
        '<span class="cv-sp"></span>' +
        '<button class="cv-btn" data-dact="logrefresh" title="重新加载日志"><i class="bi bi-arrow-clockwise"></i></button></div>' +
      '<pre class="cv-log scroll-thin" id="cvLog">' + cronLogLinesHtml(CRON.view.log) + '</pre>' +
      '<div class="cv-d-sub">通知记录<span class="cv-sub" id="cvNotifySum">' + cronNotifySumInner() + '</span>' +
        '<span class="cv-sp"></span>' +
        '<button class="cv-btn" data-dact="notifyrefresh" title="刷新通知记录"><i class="bi bi-bell"></i></button>' +
        '<button class="cv-btn" data-dact="notifytoggle" title="折叠 / 展开通知记录"><i class="bi ' +
          (CRON.view.nfOpen === false ? "bi-chevron-right" : "bi-chevron-down") + '"></i></button></div>' +
      '<div class="cv-notify scroll-thin" id="cvNotify"' +
        (CRON.view.nfOpen === false ? ' style="display:none"' : "") + '>' +
        cronViewNotifyHtml() + '</div>';
    const pre = $("cvLog");
    if (pre) pre.scrollTop = pre.scrollHeight;
    cronViewBindDetail();
    CRON.view.dsig = cronViewDetailSig();           // 记下这一帧，避免轮询重复重建
  }

  /* ---------- 事件绑定 ---------- */
  function cronViewBindHead() {
    const se = $("cvSearch");
    if (se) se.oninput = () => { CRON.view.kw = se.value; cronViewPaintRows(); };
    const fl = $("cvFilter");
    if (fl) fl.onchange = () => { CRON.view.filter = fl.value; cronViewPaintRows(); };
    const rf = $("cvRefresh");
    if (rf) rf.onclick = () => cronViewRefresh(true);
    const nw = $("cvNew");
    if (nw) nw.onclick = () => cronOpenEditor(null);
    const all = $("cvAll");
    if (all) {
      all.onchange = () => {
        const list = cronViewFiltered();
        CRON.view.sel = {};
        if (all.checked) list.forEach(t => { CRON.view.sel[t.id] = 1; });
        cronViewPaintRows(); cronViewPaintHead();
      };
    }
    cronViewBindBatch();
  }
  function cronViewBindBatch() {
    const b = $("cvBatch");
    if (!b) return;
    b.querySelectorAll("[data-batch]").forEach(btn => { btn.onclick = () => cronViewBatch(btn.dataset.batch); });
  }
  function cronViewBindRows() {
    document.querySelectorAll("#cvTbody .cv-row").forEach(row => {
      const tid = row.dataset.tid;
      row.onclick = (e) => {
        if (e.target.closest("button") || e.target.closest("input")) return;
        cronViewSelect(tid);
      };
      const act = (name, fn) => {
        const el = row.querySelector('[data-act="' + name + '"]');
        if (el) el.onclick = (ev) => { ev.stopPropagation(); fn(); };
      };
      const task = () => (CRON.tasks || []).find(x => x.id === tid);
      act("run", () => cronViewRun(tid));
      act("stop", () => cronViewStop(tid));
      act("toggle", () => cronViewToggle(tid));
      act("edit", () => cronOpenEditor(task()));
      act("copy", () => cronViewCopy(task()));
      act("del", () => cronViewDelete(task()));
      const cb = row.querySelector("[data-sel]");
      if (cb) cb.onchange = () => {
        if (cb.checked) CRON.view.sel[tid] = 1; else delete CRON.view.sel[tid];
        cronViewPaintHead();
      };
    });
  }
  function cronViewBindDetail() {
    document.querySelectorAll("#cvDetail [data-dact]").forEach(btn => {
      btn.onclick = () => cronViewDetailAct(btn.dataset.dact);
    });
    const nfBox = $("cvNotify");
    if (nfBox) {
      // 点网页版渠道 / 「复制」→ 复制地址；点其它区域 → 展开明细
      nfBox.onclick = cronNotifyAreaClick;
    }
    const box = $("cvRunList");
    if (!box) return;
    box.querySelectorAll(".cv-run-row").forEach(row => {
      row.onclick = () => {
        const run = (CRON.view.runs || []).find(x => x.id === row.dataset.rid);
        if (!run) return;
        box.querySelectorAll(".cv-run-row").forEach(e => e.classList.toggle("on", e === row));
        cronViewLoadLog(run, true);
      };
    });
  }

  /* ---------- 操作 ---------- */
  function cronViewSelect(tid) {
    const same = CRON.view.cur === tid;
    CRON.view.cur = tid;
    if (!same) {                                 // 换任务才清空记录与日志；同一任务刷新时保留，避免闪空
      CRON.view.runs = []; CRON.view.logRun = null;
      CRON.view.log = ""; CRON.view.logOffset = 0;
      CRON.view.notify = null;
      CRON.view.dsig = "";
      clearTimeout(CRON.view.logTimer);
    }
    cronViewPaintRows();
    cronViewRenderDetail();
    cronViewLoadRuns(tid);
  }
  async function cronViewLoadRuns(tid) {
    if (!findTab(CRON_VIEW_PATH)) return;
    try {
      const r = await fetch("/api/cron/runs?task_id=" + encodeURIComponent(tid) + "&limit=80");
      const d = await r.json();
      if (CRON.view.cur !== tid) return;
      CRON.view.runs = d.runs || [];
    } catch (_) { CRON.view.runs = []; }
    cronViewRenderDetail();
    const first = (CRON.view.runs || [])[0];
    if (first) cronViewLoadLog(first, true);
  }
  function cronViewLoadLog(run, force) {
    if (!run) return;
    CRON.view.logRun = run;
    if (force) { CRON.view.log = ""; CRON.view.logOffset = 0; }
    clearTimeout(CRON.view.logTimer);
    const pre = $("cvLog");
    if (pre) cronPaintLog(pre, CRON.view.log);
    const pull = () => {
      if (!findTab(CRON_VIEW_PATH)) return;
      fetch("/api/cron/log?run_id=" + encodeURIComponent(run.id) + "&offset=" + CRON.view.logOffset)
        .then(r => r.json()).then(d => {
          if (d.error) { CRON.view.log += "\n[读取失败] " + d.error; }
          else if (d.text) { CRON.view.logOffset = d.offset; CRON.view.log += d.text; }
          /* 长任务每秒累加文本，整体重绘成本随之线性上升；只保留最近一段。
             logOffset 是服务端读取游标，裁剪本地显示串不影响它。 */
          const LOG_CAP = 200000;
          if (CRON.view.log.length > LOG_CAP) CRON.view.log = CRON.view.log.slice(-LOG_CAP);
          const el = $("cvLog");
          if (el && (d.text || d.error)) {
            const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
            const keep = el.scrollTop;
            cronPaintLog(el, CRON.view.log);
            el.scrollTop = nearBottom ? el.scrollHeight : keep;
          }
          if (d.running) CRON.view.logTimer = setTimeout(pull, 1000);
          else {
            // 这一轮结束了：立刻同步一次任务 / 执行记录状态，别等下一个轮询周期
            cronViewRefresh().catch(() => {});
            // 通知是在执行结束后才发的：稍等一下再拉一次
            setTimeout(() => {
              if (CRON.view.logRun && CRON.view.logRun.id === run.id) cronViewLoadNotify(run, true);
            }, 1200);
          }
        }).catch(() => { CRON.view.logTimer = setTimeout(pull, 1500); });
    };
    pull();
    cronViewLoadNotify(run);
  }
  /* ---------- 大页详情里的「通知记录」 ---------- */
  /* 摘要：条数 + 通知渠道成功 / 失败数（按渠道算，一条通知可能推了多个渠道，
     例如「钉钉成功 · Telegram 成功 · 网页版失败」→ 成功 2 / 失败 1） */
  function cronNotifySumInner() {
    const nf = CRON.view.notify, rid = (CRON.view.logRun || {}).id || "";
    if (!nf || nf.rid !== rid || !nf.recs) return "";
    let okN = 0, badN = 0;
    nf.recs.forEach(r => {
      Object.keys(r.channels || {}).forEach(k => {
        if ((r.channels[k] || {}).ok) okN++; else badN++;
      });
    });
    const tot = okN + badN;
    return '（' + nf.recs.length + ' 条' +
      (tot
        ? ' · <span class="' + (okN ? "cv-nf-ok" : "cv-nf-zero") + '">成功 ' + okN + '</span>' +
          ' · <span class="' + (badN ? "cv-nf-bad" : "cv-nf-zero") + '">失败 ' + badN + '</span>'
        : '') + '）';
  }
  function cronViewNotifyHtml() {
    const rid = (CRON.view.logRun || {}).id || "";
    if (!rid) return '<div class="cr-nf-empty">选择一条执行记录</div>';
    const nf = CRON.view.notify;
    if (!nf || nf.rid !== rid || !nf.recs) return '<div class="cr-nf-empty">加载中…</div>';
    if (!nf.recs.length) {
      return '<div class="cr-nf-empty">本次执行没有通知记录' +
        '<div>可能是该事件没勾选 / 通知总开关关闭，或这条执行早于功能更新。</div></div>';
    }
    return cronNotifyItemsHtml(nf.recs);
  }
  function cronViewPaintNotify() {
    const box = $("cvNotify");
    if (box) box.innerHTML = cronViewNotifyHtml();
    const sum = $("cvNotifySum");
    if (sum) sum.innerHTML = cronNotifySumInner();   // 摘要随数据到达即时更新
  }
  function cronViewLoadNotify(run, force) {
    if (!run) return;
    const rid = run.id;
    const cur = CRON.view.notify;
    if (!force && cur && cur.rid === rid && cur.recs) { cronViewPaintNotify(); return; }
    if (!cur || cur.rid !== rid) {                 // 换记录才显示「加载中」，同一条刷新保留旧内容
      CRON.view.notify = { rid: rid, recs: null };
      cronViewPaintNotify();
    }
    fetch("/api/cron/notify-log?run_id=" + encodeURIComponent(rid))
      .then(r => r.json()).then(d => {
        const nf = CRON.view.notify;
        if (!nf || nf.rid !== rid) return;
        const recs = (d && d.records) || [];
        if (nf.recs && JSON.stringify(nf.recs) === JSON.stringify(recs)) return;   // 没变化不重绘
        nf.recs = recs;
        cronViewPaintNotify();
      }).catch(() => {
        const nf = CRON.view.notify;
        if (!nf || nf.rid !== rid || nf.recs) return;
        nf.recs = [];
        cronViewPaintNotify();
      });
  }
  async function cronViewToggle(tid) {             // 状态列的快捷按钮：启动 / 停止定时调度
    const t = (CRON.tasks || []).find(x => x.id === tid);
    if (!t) return;
    const d = await cronAct("/api/cron/toggle", { id: tid, enabled: !t.enabled });
    if (d.error) { toast(d.error, "err"); return; }
    toast((t.enabled ? "已停止定时调度：" : "已启动定时调度：") + t.name, "ok");
    await cronViewRefresh();
  }
  async function cronViewRun(tid) {
    const t = (CRON.tasks || []).find(x => x.id === tid);
    const d = await cronAct("/api/cron/run", { id: tid });
    if (d.error) { toast(d.error, "err"); return; }
    toast("已开始执行：" + ((t && t.name) || tid), "ok");
    // 局部刷新：整页重建会让搜索框失焦、滚动位置跳动；同一任务只需重拉执行记录
    await cronViewRefresh();
    if (CRON.view.cur === tid) cronViewLoadRuns(tid);
    else cronViewSelect(tid);
  }
  async function cronViewStop(tid) {
    const d = await cronAct("/api/cron/stop", { id: tid });
    if (d.error) { toast(d.error, "err"); return; }
    toast("已停止", "warn");
    await cronViewRefresh();
    if (CRON.view.cur === tid) cronViewLoadRuns(tid);
  }
  async function cronViewCopy(t) {
    if (!t) return;
    const d = await cronAct("/api/cron/save", {
      name: t.name + " 副本", cron: t.cron, command: t.command, cwd: t.cwd || "",
      kind: t.kind || "command", lang: t.lang || "python",
      content: t.content || "", ai_sys: t.ai_sys || "",
      remark: t.remark || "", timeout: t.timeout || 0, enabled: false,
    });
    if (d.error) { toast(d.error, "err"); return; }
    toast("已复制为「" + d.task.name + "」（默认停用，改好再启用）", "ok");
    cronViewRefresh();
  }
  async function cronViewDelete(t) {
    if (!t) return;
    const ok = await uiConfirm("删除定时任务",
      "确定删除「" + t.name + "」吗？它的执行记录与日志文件会一起清掉，此操作不可撤销。", "删除", true);
    if (!ok) return;
    const d = await cronAct("/api/cron/delete", { id: t.id });
    if (d.error) { toast(d.error, "err"); return; }
    delete CRON.view.sel[t.id];
    if (CRON.view.cur === t.id) { CRON.view.cur = ""; CRON.view.runs = []; CRON.view.logRun = null; CRON.view.log = ""; }
    toast("已删除：" + t.name, "ok");
    cronViewRefresh();
  }
  async function cronViewBatch(action) {
    const ids = Object.keys(CRON.view.sel);
    if (action === "none") { CRON.view.sel = {}; cronViewPaintRows(); cronViewPaintHead(); return; }
    if (!ids.length) return;
    const tasks = ids.map(id => (CRON.tasks || []).find(x => x.id === id)).filter(Boolean);
    if (action === "delete") {
      const ok = await uiConfirm("批量删除", "确定删除选中的 " + tasks.length + " 个定时任务吗？执行记录与日志会一起清掉。", "删除", true);
      if (!ok) return;
    }
    if (action === "run") {
      const ok = await uiConfirm("批量运行", "立即运行选中的 " + tasks.length + " 个任务？", "运行", false);
      if (!ok) return;
    }
    let okN = 0, failN = 0;
    for (const t of tasks) {
      let d = null;
      if (action === "enable") d = await cronAct("/api/cron/toggle", { id: t.id, enabled: true });
      else if (action === "disable") d = await cronAct("/api/cron/toggle", { id: t.id, enabled: false });
      else if (action === "run") d = await cronAct("/api/cron/run", { id: t.id });
      else if (action === "delete") d = await cronAct("/api/cron/delete", { id: t.id });
      else break;
      if (d && d.error) failN++; else okN++;
    }
    if (action === "delete") CRON.view.sel = {};
    const label = { enable: "启用", disable: "停用", run: "运行", delete: "删除" }[action] || action;
    toast("批量" + label + "完成：" + okN + " 个成功" + (failN ? "，" + failN + " 个失败" : ""), failN ? "warn" : "ok");
    await cronViewRefresh();
    if (action === "run" && CRON.view.cur) cronViewSelect(CRON.view.cur);
  }
  /* 复制某任务的网页版通知地址（没有就现生成一个令牌，地址可长期收藏） */
  async function cronCopyWebLink(tid) {
    if (!tid) return;
    try {
      const r = await fetch("/api/cron/web-link?task_id=" + encodeURIComponent(tid));
      const d = await r.json();
      if (d.error) { toast(d.error, "err"); return; }
      const done = () => toast(d.enabled
        ? "网页通知地址已复制：" + d.url
        : "已复制地址：" + d.url + "（网页渠道还没在通知设置里开启）", d.enabled ? "ok" : "warn");
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(d.url).then(done).catch(() => cronTryCopyFallback(d.url, done));
      } else {
        cronTryCopyFallback(d.url, done);
      }
    } catch (e) {
      toast("获取网页地址失败：" + (e && e.message ? e.message : e), "err");
    }
  }

  async function cronViewDetailAct(act) {
    const t = (CRON.tasks || []).find(x => x.id === CRON.view.cur);
    if (!t) return;
    if (act === "run") return cronViewRun(t.id);
    if (act === "stop") return cronViewStop(t.id);
    if (act === "edit") return cronOpenEditor(t);
    if (act === "weblink") return cronCopyWebLink(t.id);
    if (act === "runs") return cronViewLoadRuns(t.id);
    if (act === "logrefresh") return cronViewLoadLog(CRON.view.logRun, true);
    if (act === "notifyrefresh") return cronViewLoadNotify(CRON.view.logRun, true);
    if (act === "notifytoggle") {                   // 折叠 / 展开通知记录（状态在重建详情后保留）
      CRON.view.nfOpen = CRON.view.nfOpen === false;
      const box = $("cvNotify");
      if (box) box.style.display = CRON.view.nfOpen ? "" : "none";
      const ico = document.querySelector('#cvDetail [data-dact="notifytoggle"] i');
      if (ico) ico.className = "bi " + (CRON.view.nfOpen ? "bi-chevron-down" : "bi-chevron-right");
      return;
    }
    if (act === "clearruns") {
      const ok = await uiConfirm("清空执行记录", "确定清空「" + t.name + "」的历史执行记录与日志吗？（正在运行的会保留）", "清空", true);
      if (!ok) return;
      const d = await cronAct("/api/cron/clear-runs", { id: t.id });
      if (d.error) { toast(d.error, "err"); return; }
      toast("已清空 " + (d.removed || 0) + " 条记录", "ok");
      CRON.view.logRun = null; CRON.view.log = ""; CRON.view.logOffset = 0;
      cronViewLoadRuns(t.id);
    }
  }

  /* ==================================================================
     设置弹窗（日志自动清理 + 通知渠道）与备份 / 恢复
     ================================================================== */
  const CRON_CH_NAMES = {
    desktop: "桌面通知", email: "邮件（SMTP）", dingtalk: "钉钉机器人",
    telegram: "Telegram", pushplus: "PushPlus", web: "网页版",
  };
  const CRON_CH_ICONS = {
    desktop: "bi-bell", email: "bi-envelope", telegram: "bi-telegram",
    dingtalk: "bi-chat-dots", pushplus: "bi-wechat", web: "bi-globe2",
  };
  const CRON_EV_NAMES = { fail: "执行失败", timeout: "执行超时", retry: "安排重试" };

  function cronOpenSettings() {
    const ov = cronEnsureModal();
    CRON.logRun = null;                            // 设置弹窗不涉及日志
    ov.innerHTML =
      '<div class="cron-dialog cd-settings">' +
        '<div class="cd-head"><i class="bi bi-gear"></i><span>定时任务设置</span>' +
          '<button class="cd-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="cd-body" id="cronSetBody"><div class="ph">加载中…</div></div>' +
        '<div class="cd-foot">' +
          '<span class="cd-spacer"></span>' +
          '<button class="cd-btn" id="cronSetCancel">取消</button>' +
          '<button class="cd-btn primary" id="cronSetSave">保存</button>' +
        '</div>' +
      '</div>';
    ov.style.display = "flex";
    ov.querySelector(".cd-x").onclick = cronCloseModal;
    $("cronSetCancel").onclick = cronCloseModal;
    $("cronSetSave").onclick = cronSaveSettings;
    Promise.all([
      fetch("/api/cron/settings").then(r => r.json()),
      fetch("/api/notify/channels").then(r => r.json()).catch(() => ({})),
    ]).then(([d, acc]) => {
      if (d.error) { $("cronSetBody").innerHTML = '<div class="ph">' + esc(d.error) + '</div>'; return; }
      cronRenderSettings(d, (acc && acc.channels) || {});
    }).catch(() => {
      $("cronSetBody").innerHTML = '<div class="ph">读取设置失败</div>';
    });
  }

  function cronRenderSettings(d, accounts) {
    const n = d.notify || {};
    const events = n.events || {};
    const targets = n.targets || {};
    const accs = accounts || {};
    // 每个渠道一组账号勾选（账号在「设置 → 通知渠道」维护，可多选）
    const chRows = Object.keys(CRON_CH_NAMES).map(ch => {
      const items = accs[ch] || [];
      const picked = Array.isArray(targets[ch]) ? targets[ch].map(String) : [];
      const opts = items.length
        ? items.map(a => '<label class="cd-check"><input type="checkbox" data-ctarget="' +
            escAttr(a.id) + '" data-cch="' + ch + '"' +
            (picked.indexOf(a.id) >= 0 ? " checked" : "") + '> ' +
            esc(a.name || a.id) + '</label>').join("")
        : '<span class="cd-hint" style="font-size:12px;color:#8b8b8b">未配置账号，' +
          '请到「设置 → 通知渠道」添加</span>';
      return '<div class="cs-ch" style="flex-direction:column;align-items:flex-start;gap:6px">' +
        '<div class="cs-ch-hd" style="display:flex;align-items:center;gap:6px;font-size:12.5px">' +
          '<i class="bi ' + (CRON_CH_ICONS[ch] || "bi-bell") + '"></i>' + esc(CRON_CH_NAMES[ch]) + '</div>' +
        '<div style="display:flex;flex-wrap:wrap;gap:6px 14px">' + opts + '</div>' +
        '<button class="cd-btn cs-test" data-test="' + ch + '" title="向该渠道已勾选的账号各发一条测试通知">测试</button>' +
      '</div>';
    }).join("");
    $("cronSetBody").innerHTML =
      '<div class="cs-sec">日志自动清理</div>' +
      '<div class="cd-row2">' +
        '<div class="cd-row cd-row-sm"><label>保留天数（0 = 永久保留）</label>' +
          '<input id="csLogDays" type="number" min="0" step="1" value="' + escAttr(d.log_days || 0) + '"></div>' +
        '<div class="cd-row cd-row-sm"><label>每任务保留执行记录（条）</label>' +
          '<input id="csKeepRuns" type="number" min="1" step="1" value="' + escAttr(d.keep_runs || 50) + '"></div>' +
      '</div>' +
      '<div class="cs-sec">通知推送</div>' +
      '<label class="cd-check"><input type="checkbox" id="csNotifyOn"' + (n.enabled ? " checked" : "") +
        '> 启用通知（任务失败 / 超时时按下面的事件与账号推送）</label>' +
      '<div class="cs-row-lbl">触发事件</div>' +
      '<div class="cs-ev">' + Object.keys(CRON_EV_NAMES).map(k =>
        '<label class="cd-check"><input type="checkbox" data-ev="' + k + '"' + (events[k] ? " checked" : "") +
          '> ' + esc(CRON_EV_NAMES[k]) + '</label>').join("") + '</div>' +
      '<div class="cs-row-lbl">推送账号（在「设置 → 通知渠道」里维护，同一渠道可多选）</div>' +
      '<div class="cs-chs">' + chRows + '</div>' +
      '<div class="cd-err" id="cronSetErr"></div>';
    const ov = cronEnsureModal();
    ov.querySelectorAll("[data-test]").forEach(b => {
      b.onclick = async () => {
        b.disabled = true; b.textContent = "发送中…";
        await cronSaveSettings(true);                 // 先保存，测试用的才是刚勾的账号
        const d2 = await cronAct("/api/cron/notify-test", { channel: b.dataset.test });
        b.disabled = false; b.textContent = "测试";
        const r = d2.results || {};
        const key = b.dataset.test;
        if (r[key] && r[key].ok) toast(CRON_CH_NAMES[key] + "：发送成功", "ok");
        else toast(CRON_CH_NAMES[key] + "：发送失败 " + ((r[key] && r[key].detail) || ""), "err");
      };
    });
  }

  async function cronSaveSettings(silent) {
    const err = $("cronSetErr");
    const ev = {}, targets = {};
    document.querySelectorAll("#cronModal [data-ev]").forEach(x => { ev[x.dataset.ev] = x.checked; });
    Object.keys(CRON_CH_NAMES).forEach(ch => { targets[ch] = []; });   // 取消全选也要能保存
    document.querySelectorAll("#cronModal [data-ctarget]").forEach(x => {
      const ch = x.dataset.cch;
      targets[ch] = targets[ch] || [];
      if (x.checked) targets[ch].push(x.dataset.ctarget);
    });
    const body = {
      log_days: parseInt($("csLogDays").value, 10) || 0,
      keep_runs: parseInt($("csKeepRuns").value, 10) || 50,
      notify: { enabled: $("csNotifyOn").checked, events: ev, targets: targets },
    };
    const d = await cronAct("/api/cron/settings", body);
    if (d.error) { if (!silent && err) err.textContent = d.error; toast(d.error, "err"); return false; }
    if (!silent) { cronCloseModal(); toast("设置已保存", "ok"); }
    return true;
  }

  /* ---------- 备份 / 恢复 ---------- */
  async function cronViewBackup() {
    try {
      const r = await fetch("/api/cron/backup");
      const d = await r.json();
      if (d.error) { toast(d.error, "err"); return; }
      const blob = new Blob([JSON.stringify(d, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      const dt = new Date(), p2 = n => String(n).padStart(2, "0");
      a.href = URL.createObjectURL(blob);
      a.download = "cron-backup-" + dt.getFullYear() + p2(dt.getMonth() + 1) + p2(dt.getDate()) +
        "-" + p2(dt.getHours()) + p2(dt.getMinutes()) + p2(dt.getSeconds()) + ".json";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 3000);
      toast("已导出 " + ((d.tasks || []).length) + " 个任务（通知密钥已脱敏）", "ok");
    } catch (e) {
      toast("备份失败：" + (e.message || e), "err");
    }
  }

  function cronViewRestore() {
    const inp = document.createElement("input");
    inp.type = "file";
    inp.accept = ".json,application/json";
    inp.onchange = async () => {
      const file = inp.files && inp.files[0];
      if (!file) return;
      let data = null;
      try { data = JSON.parse(await file.text()); } catch (e) { toast("备份文件解析失败", "err"); return; }
      const tasks = (data && Array.isArray(data.tasks)) ? data.tasks : (Array.isArray(data) ? data : []);
      if (!tasks.length) { toast("备份文件里没有任务数据", "err"); return; }
      const ok = await uiConfirm("恢复备份",
        "将从备份导入 " + tasks.length + " 个任务（保留现有任务；尽量沿用原任务 id，依赖关系一并恢复）。继续吗？",
        "恢复", false);
      if (!ok) return;
      const d = await cronAct("/api/cron/restore",
        { tasks: tasks, settings: (data && data.settings) || {}, mode: "merge" });
      if (d.error) { toast(d.error, "err"); return; }
      toast("已导入 " + d.imported + " 个任务" + (d.skipped ? "，跳过 " + d.skipped + " 条无效数据" : ""), "ok");
      cronViewRefresh();
    };
    inp.click();
  }

  /* 面板工具栏按钮 + 首屏同步一次（刷新后角标数量正确） */
  (function initCronPanel() {
    const add = $("cronNew");
    if (add) add.onclick = () => cronOpenEditor(null);
    const rf = $("cronRefresh");
    if (rf) rf.onclick = () => loadCron();
    const ov = $("cronOpenView");
    if (ov) ov.onclick = () => cronOpenView();
  })();
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => loadCron({ silent: true }));
  } else {
    setTimeout(() => loadCron({ silent: true }), 0);
  }
