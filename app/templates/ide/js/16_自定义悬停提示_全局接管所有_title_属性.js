  /* ==================================================================
     自定义悬停提示：全局接管所有 title 属性
     —— 悬停时把 title 摘下来（原生气泡就不会再弹），改由 #ideTip 统一显示，
        离开时再还原，所以页面里原有的 title 文案完全不用改。
        想单独定制某处文案，直接改它的 title（或动态赋值）即可。
     ================================================================== */
  (function initHoverTip() {
    const tip = document.createElement("div");
    tip.className = "ide-tip";
    document.body.appendChild(tip);
    let cur = null, timer = null, mx = 0, my = 0, hasMouse = false;

    function hide() {
      clearTimeout(timer); timer = null;
      tip.classList.remove("show");
      if (cur) {
        // 还原 title（期间若被代码改成了新文案，则不覆盖）
        if (cur.dataset.tipText !== undefined) {
          if (!cur.getAttribute("title")) cur.setAttribute("title", cur.dataset.tipText);
          delete cur.dataset.tipText;
        }
        cur = null;
      }
    }
    /* 定位：跟着鼠标走（默认落在指针右下方，贴边自动翻到左侧/上方并夹回可视区）；
       没有鼠标坐标时（比如键盘触发的悬停）退回「元素下方」。
       元素带 data-tip-pos="top" 时强制显示在指针上方（弹层顶部工具栏等场景，
       避免气泡压住下方内容）。 */
    function place(el) {
      const tr = tip.getBoundingClientRect();
      const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
      const wantTop = !!(el && el.dataset && el.dataset.tipPos === "top");
      let left, top;
      if (hasMouse) {
        left = mx + 14;
        top = wantTop ? (my - tr.height - 14) : (my + 18);
        if (left + tr.width > vw - 6) left = mx - tr.width - 12;      // 右边放不下 → 移到指针左侧
        if (!wantTop && top + tr.height > vh - 6) top = my - tr.height - 12;  // 下面放不下 → 移到指针上方
        if (wantTop && top < 6) top = my + 18;                        // 上方放不下 → 退回下方
      } else {
        const r = el.getBoundingClientRect();
        left = r.left + Math.min(6, r.width / 2);
        top = r.bottom + 8;
        if (top + tr.height > vh - 6) top = r.top - tr.height - 8;
      }
      tip.style.left = Math.round(Math.max(6, Math.min(left, vw - tr.width - 6))) + "px";
      tip.style.top = Math.round(Math.max(6, Math.min(top, vh - tr.height - 6))) + "px";
    }
    function show(el) {
      const text = el.getAttribute("title") || el.dataset.tipText || "";
      if (!text.trim()) return;
      if (el.dataset.tipText === undefined) el.dataset.tipText = text;
      el.removeAttribute("title");            // 让浏览器原生提示闭嘴
      tip.textContent = text;
      tip.classList.add("show");
      place(el);
    }

    // 记录指针位置：显示中跟着走，避免气泡停在原地、离鼠标很远
    document.addEventListener("mousemove", (e) => {
      mx = e.clientX; my = e.clientY; hasMouse = true;
      if (cur && !cur.isConnected) hide();     // 目标被 DOM 重建移除时立刻收起，不做无效跟随/重排
      else if (cur && tip.classList.contains("show")) place(cur);
    }, true);
    document.addEventListener("mouseover", (e) => {
      const el = e.target && e.target.closest ? e.target.closest("[title]") : null;
      if (!el || el === cur) return;
      hide();
      cur = el;
      timer = setTimeout(() => { if (cur === el) show(el); }, 300);   // 稍作延迟，快速划过不弹
    });
    document.addEventListener("mouseout", (e) => {
      if (!cur) return;
      if (e.relatedTarget && cur.contains(e.relatedTarget)) return;   // 还在同一元素内部移动
      hide();
    });
    document.addEventListener("mousedown", hide, true);
    document.addEventListener("keydown", hide, true);
    window.addEventListener("scroll", hide, true);
    window.addEventListener("blur", hide);
    // 目标元素被移除（树刷新/标签重建等）时浏览器不会派发 mouseout，气泡会残留；
    // 定期检查，元素已不在文档中就收起
    setInterval(() => { if (cur && !cur.isConnected) hide(); }, 300);
    window.hideIdeTip = hide;   // 供动态重建 DOM 的模块主动收起提示
  })();

  /* 启动顺序优化：文件树不等「最近目录 / 文件说明」两个接口。
     这两个请求在慢盘上可能要 7-8 秒，之前串行 await 完才 initTree()，
     表现为打开 IDE 后左侧资源管理器一片空白。现在树第一帧就建，
     辅助数据并行加载，晚到的说明就地补到已渲染的节点上。 */
  Promise.resolve().then(() => initTree()).catch(() => { });
  loadGitStatus();          // 启动时同步分支信息到状态栏
  loadGitignoreRules();     // 启动时加载 .gitignore 规则，文件树忽略条目置灰

  Promise.all([
    loadRecentFolders().catch(() => { }),
    loadSpecialHints().catch(() => { }),
  ]).then(() => {
    // 说明比树晚到：只补文字，不重建树（避免树闪第二遍）
    try { Object.keys(SPECIAL_NAME_HINTS).forEach(refreshNameHintInTree); } catch (_) { }
  });

  Promise.resolve().then(async () => {
    if (typeof sessionRestore === "function") await sessionRestore();
    // ?file= 自动打开文件时：展开侧栏、切到资源管理器并高亮该文件。
    // 放在 sessionRestore 之后，避免被恢复的旧面板覆盖。
    if (INITIAL_FILE) {
      const sb = $("sidebar");
      if (sb && sb.classList.contains("collapsed")) toggleSidebar();
      showPanel("explorer");
      revealInTree(INITIAL_FILE);
    }
  }).catch(() => { });
})();
