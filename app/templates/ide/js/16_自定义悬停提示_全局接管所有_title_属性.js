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
      if (cur && tip.classList.contains("show")) place(cur);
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
  })();

  loadRecentFolders().then(() => loadSpecialHints()).then(async () => {  // 先取最近打开，再加载命名说明
    initTree();
    loadGitStatus();          // 启动时同步分支信息到状态栏
    loadGitignoreRules();     // 启动时加载 .gitignore 规则，文件树忽略条目置灰
    if (typeof sessionRestore === "function") await sessionRestore();
    // ?file= 自动打开文件时：展开侧栏、切到资源管理器并高亮该文件。
    // 放在 sessionRestore 之后，避免被恢复的旧面板覆盖；此时文件树也已建好。
    if (INITIAL_FILE) {
      const sb = $("sidebar");
      if (sb && sb.classList.contains("collapsed")) toggleSidebar();
      showPanel("explorer");
      revealInTree(INITIAL_FILE);
    }
  });
})();
