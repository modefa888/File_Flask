  /* ================================================================
     设置页（仿 Trae / VS Code：以「设置」标签页形式打开，可与文件标签并存）
     ================================================================ */
  const IDE_SETTINGS = Object.assign(
    { fontSize: 13, lineWrap: false, activeLine: true, indent: 4, hints: true,
      codeComplete: true, autoComplete: true,
      showAllFiles: false, gitViewMode: "list", gitCommitFileMode: "tree", restoreSession: true,
      httpProxyMode: "", httpProxy: "", httpNoProxy: "", httpTimeout: 20,
      httpInsecure: false, httpFilterMode: "", httpFilterList: "",
      httpForApiDebug: false, httpTestUrl: "",
      // 外观：界面主题支持跟随系统；代码主题分别对应浅色 / 深色界面
      theme: "dark", playerTheme: "auto", actOrder: [],
      uiFontSize: 14, cmThemeLight: "default", cmThemeDark: "material-darker",
      showLineNumbers: true,
      // 界面背景：Bing 每日壁纸图库 / 自定义地址，68_图片背景.js 实时读取
      bgEnabled: false, bgMode: "bing", bgUrl: "", bgId: "",
      bgVeil: 45, bgAlpha: 86, bgFit: "cover",
      // 界面稳定性 / 看门狗（99_ 实时读取，改完即生效）
      wdEnabled: true, wdFreezeSec: 3, wdAutoRecover: true,
      wdToast: true, wdToastSec: 8, wdAutoHeal: true,
      wdVersionCheck: true, wdHistory: true,
      // 播放器模块（22_ 实时读取）
      pvAutoHide: true, pvHideSec: 3, pvRememberPos: true },
    (() => { try { return JSON.parse(localStorage.getItem("ide.settings") || "{}"); } catch (_) { return {}; } })()
  );
  let wdSyncControls = null;   // 看门狗分区控件同步回调（由 watchdogMountSettings 注册）
  // 设置 → 播放器「打开」按钮用的桥接（16_ 关闭大 IIFE 后，22_ 无法直接调用 openFile）
  window.__ideOpenFileByPath = (path, name) => {
    if (path) openFile(path, name || String(path).split(/[\\/]/).pop(), null, false);
  };
  /* 可选 CodeMirror 主题：前 3 个来自 vendor 自带主题，其余见 59_代码主题扩展.css。
     浅色 / 深色各自独立一组：下拉只列本组主题，预览也只按本组配色渲染。 */
  const CM_LIGHT_THEMES = ["default", "eclipse", "idea", "github-light", "vitesse-light",
    "minimal-light", "github-hc-light", "catppuccin-latte"];
  const CM_DARK_THEMES = ["material-darker", "dracula", "monokai", "github-dark", "vitesse-dark",
    "minimal-dark", "github-hc-dark", "catppuccin-mocha"];
  const CM_ALL_THEMES = CM_LIGHT_THEMES.concat(CM_DARK_THEMES);
  /* 预览卡片上显示的简短主题名（下拉里可带「默认」等说明，预览只显示名字） */
  const CM_THEME_LABELS = {
    "default": "Default", "eclipse": "Eclipse", "idea": "IDEA Light",
    "github-light": "GitHub Light", "vitesse-light": "Vitesse Light",
    "minimal-light": "Minimal Light", "github-hc-light": "GitHub HC Light",
    "catppuccin-latte": "Catppuccin Latte",
    "material-darker": "Material Darker", "dracula": "Dracula", "monokai": "Monokai",
    "github-dark": "GitHub Dark", "vitesse-dark": "Vitesse Dark",
    "minimal-dark": "Minimal Dark", "github-hc-dark": "GitHub HC Dark",
    "catppuccin-mocha": "Catppuccin Mocha"
  };
  /* ---------- 网络 / 代理：模式与出站策略（设置页、插件宿主 API、API 调试共用） ---------- */
  // 代理模式：none 直连 / manual 用自定义地址 / system 跟随系统环境变量。
  // 未显式设置时按「填了地址就算 manual」推断，兼容旧版本只有 httpProxy 的存储。
  function httpProxyMode() {
    const m = IDE_SETTINGS.httpProxyMode;
    if (m === "none" || m === "manual" || m === "system") return m;
    return String(IDE_SETTINGS.httpProxy || "").trim() ? "manual" : "none";
  }
  // 网站过滤：off 不启用 / block 名单内禁止访问 / allow 仅名单内允许访问
  function httpFilterMode() {
    const m = IDE_SETTINGS.httpFilterMode;
    return (m === "block" || m === "allow") ? m : "off";
  }
  function httpProxySettings() {
    const t = parseInt(IDE_SETTINGS.httpTimeout, 10);
    return {
      mode: httpProxyMode(),
      proxy: String(IDE_SETTINGS.httpProxy || "").trim(),
      noProxy: String(IDE_SETTINGS.httpNoProxy || "").trim(),
      timeout: Math.max(1, Math.min(120, isNaN(t) ? 20 : t)),
      insecure: !!IDE_SETTINGS.httpInsecure,
      filterMode: httpFilterMode(),
      filterList: String(IDE_SETTINGS.httpFilterList || "").trim(),
    };
  }
  // 当前是否浅色（白底）主题：system 时跟随操作系统的 prefers-color-scheme
  function ideIsLight() {
    if (IDE_SETTINGS.theme === "system")
      return !(window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    return IDE_SETTINGS.theme === "light";
  }
  // 代码主题名：浅色 / 深色界面各存一个选择，严格限制在本组主题内；
  // 非法值（旧数据 / 导入脏数据 / 之前允许跨组时存的值）退回该组默认
  function ideCmThemeValue(light) {
    const list = light ? CM_LIGHT_THEMES : CM_DARK_THEMES;
    const v = light ? IDE_SETTINGS.cmThemeLight : IDE_SETTINGS.cmThemeDark;
    return list.indexOf(v) >= 0 ? v : list[0];
  }
  function ideCmTheme() { return ideCmThemeValue(ideIsLight()); }
  window.ideCmTheme = ideCmTheme;       // 供大 IIFE 关闭后加载的模块（压缩包预览等）复用
  /* ---------- 设置 → 外观 → 代码预览 ----------
     两张卡片分别用当前「浅色代码主题」「深色代码主题」渲染同一段示例代码；
     当前界面主题对应的那张标记为「当前生效」。用 document.getElementById 查询，
     这样界面主题变化（含跟随系统）也能从模块级直接刷新，而不依赖设置页是否已打开。 */
  function renderAppPreview() {
    const light = ideIsLight();
    [
      { p: "Light", theme: ideCmThemeValue(true), isLight: true },
      { p: "Dark", theme: ideCmThemeValue(false), isLight: false },
    ].forEach(x => {
      const name = document.getElementById("appPreview" + x.p + "Name");
      const code = document.getElementById("appPreview" + x.p + "Code");
      const badge = document.getElementById("appPreview" + x.p + "Badge");
      if (name) name.textContent = CM_THEME_LABELS[x.theme] || x.theme;
      if (code) {
        [...code.classList].forEach(c => { if (c.indexOf("cm-s-") === 0) code.classList.remove(c); });
        code.classList.add("cm-s-" + x.theme);
      }
      if (badge) {
        const active = x.isLight === light;
        badge.textContent = active ? "当前生效" : (x.isLight ? "浅色" : "深色");
        badge.classList.toggle("on", active);
      }
    });
  }
  function uiFontSize() {
    const n = parseInt(IDE_SETTINGS.uiFontSize, 10);
    return isNaN(n) ? 14 : Math.max(11, Math.min(20, n));
  }
  function saveIdeSettings() {
    // 合并写入：保留其它模块通过 ideSettingSet 写入的开关键，避免整对象覆盖丢失
    let cur = {};
    try { cur = JSON.parse(localStorage.getItem("ide.settings") || "{}"); } catch (_) { }
    localStorage.setItem("ide.settings", JSON.stringify(Object.assign(cur, IDE_SETTINGS)));
  }
  function applyIdeSettings() {
    const light = ideIsLight(), cmTheme = ideCmTheme(), fs = uiFontSize();
    document.documentElement.style.setProperty("--cm-font-size", IDE_SETTINGS.fontSize + "px");
    // 界面字号：只覆盖文字，不改图标与布局；保持默认值时不挂类，避免改变既有外观
    document.documentElement.style.setProperty("--ui-font-size", fs + "px");
    document.documentElement.style.setProperty("--ui-font-size-sm", (fs - 1) + "px");
    document.documentElement.classList.toggle("ui-font-custom", fs !== 14);
    document.body.classList.toggle("hide-nm-hints", !IDE_SETTINGS.hints);
    // 界面主题：在 <html> 上加 theme-light 类，浅色样式表 (29_浅色主题.css) 据此覆盖
    document.documentElement.classList.toggle("theme-light", light);
    // 广播给插件：iframe 插件页面的主题跟随（20_ 会同步 pl-light/pl-dark 类）
    if (typeof ideEmit === "function") ideEmit("themeChanged", { light: light, cmTheme: cmTheme });
    const lineNumbers = IDE_SETTINGS.showLineNumbers !== false;
    tabs.forEach(t => {
      if (!t.cm) return;
      t.cm.setOption("lineWrapping", IDE_SETTINGS.lineWrap);
      t.cm.setOption("lineNumbers", lineNumbers);
      // 关掉行号时一并去掉行号 gutter，否则左侧会留一条空白列（折叠栏按原有状态保留）。
      // 只增删折叠 / 行号两列，其余模块注册的自定义列（▶ 启动按钮、pip 安装状态等）必须保留：
      // 整份覆盖会抹掉它们的列宽，图标又会溢出去压住行号。
      const cur = t.cm.getOption("gutters") || [];
      const fold = "CodeMirror-foldgutter", ln = "CodeMirror-linenumbers";
      const AFTER_LN = ["pip-status-gutter"];        // 设计上排在行号右侧的列
      const li = cur.indexOf(ln), before = [], after = [];
      cur.forEach((g, i) => {
        if (g === fold || g === ln) return;
        (AFTER_LN.includes(g) || (li >= 0 && i > li) ? after : before).push(g);
      });
      const list = before.concat(lineNumbers ? [ln] : [], after);
      t.cm.setOption("gutters", typeof window.ideGutters === "function" ? window.ideGutters(t.cm, list) : list);
      t.cm.setOption("styleActiveLine", IDE_SETTINGS.activeLine && !t.big);
      t.cm.setOption("indentUnit", IDE_SETTINGS.indent);
      t.cm.setOption("tabSize", IDE_SETTINGS.indent);
      t.cm.setOption("theme", cmTheme);
      t.cm.refresh();
    });
    // 已打开的差异视图：清掉旧主题类再挂当前代码主题，让语法着色跟随深浅与用户选择
    document.querySelectorAll(".sd-grid").forEach(g => {
      CM_ALL_THEMES.forEach(n => g.classList.remove("cm-s-" + n));
      g.classList.add("cm-s-" + cmTheme);
    });
    // 视频播放器皮肤：白天 / 黑夜 / 跟随编辑器（auto 时界面主题一变播放器跟着变）
    if (typeof applyVideoPlayerTheme === "function") applyVideoPlayerTheme();
    renderAppPreview();   // 界面主题 / 代码主题一变，预览卡片与「当前生效」标记同步刷新
    // 标题栏主题切换按钮：图标显隐由 CSS 跟随 .theme-light，这里同步悬浮提示
    const tbTheme = document.getElementById("tbTheme");
    if (tbTheme) tbTheme.title = light ? "当前浅色主题，点击切换到深色" : "当前深色主题，点击切换到浅色";
    // 界面图片背景：由 68_图片背景.js 按当前设置实时应用
    if (typeof window.ideApplyBgSettings === "function") window.ideApplyBgSettings(IDE_SETTINGS);
  }

  /* ---------- 活动栏图标顺序（设置 → 外观 可修改） ----------
   顺序存 ide.settings.actOrder（data-panel 组成的数组），启动时按它重排活动栏；
   插件运行期注册的图标不在数组里，保持在末尾（底部图标组之前），用户拖动后即被记入。 */
const ACT_SHORT = { explorer: "资源管理器", search: "搜索", git: "源代码管理", run: "运行和调试",
  ext: "扩展", runner: "后台任务", cron: "定时任务", env: "运行环境", api: "API 调试",
  scraper: "数据采集", dbconn: "数据库", sshconn: "SSH 连接", v2ray: "V2Ray 代理",
  tunnel: "内网穿透", tgbot: "TG Bot 机器人", fm: "文件夹管理器", downloads: "下载中心", tools: "联网搜索" };
// 默认顺序（与 partials/body.html 的书写顺序一致）：按五类分组
// ① 编辑器核心 → ② 任务与自动化 → ③ 开发辅助工具 → ④ 连接与网络 → ⑤ 文件与资源
// 「恢复默认顺序」即回到这里，而不是回到「当前看到的顺序」
const ACT_DEFAULT_ORDER = [
  "explorer", "search", "git", "run", "ext",           // ① 编辑器核心
  "runner", "cron",                                    // ② 任务与自动化
  "env", "api", "scraper",                             // ③ 开发辅助工具
  "dbconn", "sshconn", "v2ray", "tunnel", "tgbot",     // ④ 连接与网络（含 TG Bot 机器人）
  "fm", "downloads", "tools"                           // ⑤ 文件与资源（含联网搜索）
];
// 默认顺序方案版本：升级分类排序后，旧版用户已保存的 actOrder 不再适用，
// 需要忽略它、改用新的 ACT_DEFAULT_ORDER；用户之后重新拖动排序会写入当前版本号。
const ACT_ORDER_VER = "v4-tgbot";
function actOrderVer() { return ideSettingGet("actOrderVer", ""); }
function actOrderSaved() {
  const v = ideSettingGet("actOrder", []);
  return Array.isArray(v) ? v.filter(x => typeof x === "string" && x) : [];
}
function actOrderEffective() {
  // 版本不匹配（含旧版自定义顺序）→ 一律用新默认，保证分类排序能看到
  if (actOrderVer() !== ACT_ORDER_VER) return ACT_DEFAULT_ORDER;
  const saved = actOrderSaved();
  return saved.length ? saved : ACT_DEFAULT_ORDER;   // 未自定义（含已恢复默认）→ 用内置默认顺序
}
function actDisabledSaved() {   // 被停用的活动栏图标（不在左侧列表显示）
  const v = ideSettingGet("actDisabled", []);
  return Array.isArray(v) ? v.filter(x => typeof x === "string" && x) : [];
}
function actEnabled(panel) { return actDisabledSaved().indexOf(panel) < 0; }
function actOrderLabel(act) {   // 活动栏 title 里常带括号说明，列表只取短名
  const id = act.dataset.panel;
  return ACT_SHORT[id] || String(act.title || id).replace(/（.*$/, "");
}
function applyActOrder() {
  const bar = document.getElementById("activitybar");
  if (!bar) return;
  const acts = [...bar.querySelectorAll(".act[data-panel]")];
  if (!acts.length) return;
  // 排序锚点 = 底部图标组里的第一个（进程资源管理器图标），锚点之后的「设置」永远在最底下。
  // 不能用 #actSettings 当锚点：那样被插入的图标会落到锚点之后的底部图标下面去，整列图标会被挤到底部。
  const anchor = bar.querySelector(".act.bottom") || document.getElementById("actSettings") || null;
  const rank = new Map();
  actOrderEffective().forEach((id, i) => { if (!rank.has(id)) rank.set(id, i); });
  const BIG = 1e9;
  acts.map((a, i) => ({ a: a, i: i }))
    .sort((x, y) => {
      const rx = rank.has(x.a.dataset.panel) ? rank.get(x.a.dataset.panel) : BIG;
      const ry = rank.has(y.a.dataset.panel) ? rank.get(y.a.dataset.panel) : BIG;
      return (rx - ry) || (x.i - y.i);   // 未记录的图标（插件新增）保持原相对位置，排在最后
    })
    .forEach(o => bar.insertBefore(o.a, anchor));
  // 启用开关：停用的图标直接从左侧活动栏隐藏（设置 → 外观 里可重新打开）
  const off = new Set(actDisabledSaved());
  let firstOn = null;
  acts.forEach(a => {
    const dis = off.has(a.dataset.panel);
    a.style.display = dis ? "none" : "";
    if (!dis && !firstOn) firstOn = a;
  });
  // 当前激活的面板被停用时，自动切到排序最靠前的仍启用面板，避免侧栏空白
  const cur = bar.querySelector(".act.active");
  if (cur && off.has(cur.dataset.panel) && firstOn && typeof showPanel === "function") showPanel(firstOn.dataset.panel);
}
window.applyActOrder = applyActOrder;   // 插件注册 / 移除面板后由 20_ 插件系统补调一次

const SETTINGS_PATH = "\u0000settings";   // 设置页虚拟路径（不与真实文件冲突）
  function openSettingsTab(section) {
    let tab = findTab(SETTINGS_PATH);
    if (!tab) {
      const host = document.createElement("div");
      host.className = "cm-host set-host";
      tab = { path: SETTINGS_PATH, displayPath: "设置", name: "设置", host, cm: null,
              original: "", dirty: false, big: false, group: curGroup, isSettings: true,
              // 左侧固定显示齿轮图标（颜色与活动栏底部「设置」一致），而非默认文件图标
              iconHtml: '<i class="bi bi-gear" style="color:var(--ide-c-settings)"></i>' };
      tabs.push(tab);
      renderTabsAll();
      buildSettingsContent(host);
    }
    activate(tab);   // 已打开则直接聚焦；正常文件仍可随时打开
    if (section) {
      // 旧会话里可能还存着已删除的「编辑器」分区，回退到外观，避免导航点了却没内容
      const nav = tab.host.querySelector('.set-navitem[data-sec="' + section + '"]') ||
                  tab.host.querySelector('.set-navitem[data-sec="sec-appearance"]');
      if (nav) nav.click();
    }
  }
  function buildSettingsContent(host) {
    /* 外观分区：大标题 + 分组说明 + 圆角卡片，每行「标题 / 说明 / 控件」三段式。
       仍用 .set-row + data-kw，保证设置搜索过滤与标签页模式完全复用原有逻辑。 */
    const appRow = (label, desc, ctl, kw) =>
      '<div class="set-row" data-kw="' + kw + '"><div class="set-info"><div class="set-label">' + label +
      '</div><div class="set-desc">' + desc + '</div></div><div class="app-ctl">' + ctl + '</div></div>';
    const appSel = (id, icon, opts, narrow) =>
      '<div class="app-select' + (icon ? '' : ' no-ic') + (narrow ? ' narrow' : '') + '">' +
        (icon ? '<i class="bi ' + icon + ' app-ic"></i>' : '') +
        '<select id="' + id + '">' + opts + '</select>' +
        '<i class="bi bi-chevron-down app-chev"></i></div>';
    const appNum = (id, min, max, unit) =>
      '<div class="app-num"><input type="number" id="' + id + '" min="' + min + '" max="' + max +
      '" step="1" title="可直接输入，也可用鼠标滚轮增减"><span class="app-unit">' + unit + '</span></div>';
    const appSwitch = (id) => '<label class="app-switch"><input type="checkbox" id="' + id + '"><span></span></label>';
    // 两个下拉各自只列本组主题：浅色下拉不出现深色主题，深色下拉不出现浅色主题
    const CM_LIGHT_OPTIONS =
      '<option value="default">Default（默认浅色）</option>' +
      '<option value="github-light">GitHub Light</option>' +
      '<option value="vitesse-light">Vitesse Light</option>' +
      '<option value="minimal-light">Minimal Light</option>' +
      '<option value="github-hc-light">GitHub HC Light</option>' +
      '<option value="catppuccin-latte">Catppuccin Latte</option>' +
      '<option value="eclipse">Eclipse</option>' +
      '<option value="idea">IDEA Light</option>';
    const CM_DARK_OPTIONS =
      '<option value="material-darker">Material Darker（默认深色）</option>' +
      '<option value="github-dark">GitHub Dark</option>' +
      '<option value="vitesse-dark">Vitesse Dark</option>' +
      '<option value="minimal-dark">Minimal Dark</option>' +
      '<option value="github-hc-dark">GitHub HC Dark</option>' +
      '<option value="catppuccin-mocha">Catppuccin Mocha</option>' +
      '<option value="dracula">Dracula</option>' +
      '<option value="monokai">Monokai</option>';
    /* 代码预览：同一段示例代码，用 span.cm-* 复用各主题的 token 配色 */
    const APP_PREVIEW_LINES = [
      '<span class="cm-keyword">const</span> <span class="cm-def">themePreview</span>: <span class="cm-type">ThemeConfig</span> = {',
      '    <span class="cm-property">surface</span>: <span class="cm-string">"sidebar"</span>,',
      '    <span class="cm-property">accent</span>: <span class="cm-string">"#339CFF"</span>,',
      '    <span class="cm-property">contrast</span>: <span class="cm-number">45</span>,',
      '};'
    ].map((line, i) => '<div class="pv-line"><span class="pv-ln">' + (i + 1) +
      '</span><span class="pv-tx">' + line + '</span></div>').join("");
    const appPreviewCard = (prefix, title, tag, pvClass) =>
      '<div class="app-preview-card">' +
        '<div class="app-preview-hd"><div class="app-preview-tt">' + title + '</div>' +
          '<span class="app-preview-badge" id="appPreview' + prefix + 'Badge">' + tag + '</span></div>' +
        '<div class="app-preview-theme" id="appPreview' + prefix + 'Name">—</div>' +
        '<div class="app-preview-code ' + pvClass + ' cm-s-default" id="appPreview' + prefix + 'Code">' +
          APP_PREVIEW_LINES + '</div>' +
      '</div>';
    host.innerHTML =
    // 诱饵字段：Chrome / Edge 的密码管理器会把「文档里第一个文本框」当成登录表单的用户名，
    // 从而把已保存的账号（如 admin）自动填进下面的「搜索设置项」甚至 AI 接口地址里。
    // 这里放一对离屏的诱饵用户名 + 密码框，让自动填充落到诱饵上，不污染真实输入框。
    '<div class="pwd-decoy" aria-hidden="true" style="position:fixed;left:0;top:0;width:1px;height:1px;opacity:.01;overflow:hidden;pointer-events:none;z-index:-1;">' +
      '<input type="text" name="pwd-decoy-username" tabindex="-1" autocomplete="off" data-lpignore="true" data-1p-ignore data-form-type="other">' +
      '<input type="text" name="pwd-decoy-password" tabindex="-1" autocomplete="off" data-lpignore="true" data-1p-ignore data-form-type="other">' +
    '</div>' +
    '<div class="set-layout">' +
      '<div class="set-nav"><input class="set-search" type="search" name="ide-settings-filter" placeholder="搜索设置项" autocomplete="off" spellcheck="false" data-lpignore="true" data-1p-ignore>' +
        '<div class="set-navitem" data-sec="sec-appearance"><i class="bi bi-palette"></i>外观</div>' +
        '<div class="set-navitem" data-sec="sec-player"><i class="bi bi-camera-video"></i>播放器</div>' +
        '<div class="set-navitem" data-sec="sec-files"><i class="bi bi-folder2"></i>文件</div>' +
        '<div class="set-navitem" data-sec="sec-keys"><i class="bi bi-keyboard"></i>快捷键</div>' +
        '<div class="set-navitem" data-sec="sec-data"><i class="bi bi-database"></i>数据</div>' +
        '<div class="set-navitem" data-sec="sec-ai"><i class="bi bi-stars"></i>AI 助手</div>' +
        '<div class="set-navitem" data-sec="sec-sysai"><i class="bi bi-cpu"></i>系统 AI</div>' +
        '<div class="set-navitem" data-sec="sec-channels"><i class="bi bi-hdd-network"></i>通知渠道</div>' +
        '<div class="set-navitem" data-sec="sec-notify"><i class="bi bi-bell"></i>AI 通知</div>' +
        '<div class="set-navitem" data-sec="sec-cron-notify"><i class="bi bi-alarm"></i>定时任务通知</div>' +
        '<div class="set-navitem" data-sec="sec-dl-notify"><i class="bi bi-cloud-arrow-down"></i>下载通知</div>' +
        '<div class="set-navitem" data-sec="sec-git-creds"><i class="bi bi-git"></i>Git 认证</div>' +
        '<div class="set-navitem" data-sec="sec-network"><i class="bi bi-globe2"></i>网络/代理</div>' +
        '<div class="set-navitem" data-sec="sec-cmdguard"><i class="bi bi-shield-shaded"></i>命令安全</div>' +
        '<div class="set-navitem" data-sec="sec-chat"><i class="bi bi-chat-square-text"></i>对话</div>' +
        '<div class="set-navitem" data-sec="sec-hints"><i class="bi bi-card-text"></i>文件说明</div>' +
        '<div class="set-navitem" data-sec="sec-watchdog"><i class="bi bi-activity"></i>界面稳定性</div>' +
      '</div>' +
      '<div class="set-content">' +
        '<div class="set-sec" id="sec-appearance"><h2 data-kw="外观 主题 背景 颜色 深色 浅色 白 黑 白天 黑夜 theme dark light">外观</h2>' +
          '<div class="app-group">' +
            '<h3 class="app-group-hd">界面设置</h3>' +
            '<p class="app-group-desc">设置应用主题、界面文字大小与内嵌播放器皮肤。</p>' +
            '<div class="app-card">' +
              appRow("界面主题", "选择浅色、深色或跟随系统主题，立即生效并记住选择。",
                appSel("setTheme", "bi-sun", '<option value="dark">深色（黑夜）</option><option value="light">浅色（白天）</option><option value="system">跟随系统</option>'),
                "外观 主题 界面 颜色 背景 深色 浅色 白 黑 白天 黑夜 跟随系统 theme dark light system") +
              appRow("界面字号", "调整应用界面的文字大小，图标和布局尺寸不受影响；可直接输入或用鼠标滚轮增减（11–20）。",
                appNum("setUiFontSize", 11, 20, "px"),
                "外观 界面 字号 文字 大小 ui font size") +
              appRow("播放器主题", "标签页内嵌视频 / 音频播放器的皮肤；「跟随编辑器」跟随上面的界面主题。",
                appSel("setPlayerTheme", "bi-play-circle", '<option value="auto">跟随编辑器</option><option value="light">白天（浅色）</option><option value="dark">黑夜（深色）</option>'),
                "外观 主题 播放器 视频 音频 皮肤 白天 黑夜 跟随编辑器 player video theme skin light dark auto") +
            '</div>' +
          '</div>' +
          '<div class="app-group">' +
            '<h3 class="app-group-hd">界面背景</h3>' +
            '<p class="app-group-desc">用图片装点 IDE 界面。壁纸由本服务代理 Bing 每日图库并缓存，也支持上传多张本地背景图随时可视化切换。</p>' +
            '<div class="app-card">' +
              appRow("启用图片背景", "开启后界面半透明并透出所选背景图，可调节遮罩与面板透明度兼顾可读性。",
                appSwitch("setBgEnable"),
                "外观 背景 图片 壁纸 开启 关闭 background wallpaper enable") +
              appRow("背景来源", "Bing 每日图库可挑选最近 8 天壁纸；本地背景图可上传多张图片并可视化切换；也可填写自定义图片地址。",
                appSel("setBgMode", "bi-image", '<option value="bing">Bing 每日图库</option><option value="local">本地背景图</option><option value="custom">自定义图片地址</option>'),
                "外观 背景 来源 图库 bing 本地 上传 自定义 URL background source") +
              appRow("自定义图片地址", "填写 http(s) 图片 URL 或站内 /static/ 路径；选择「自定义图片地址」时生效。",
                '<div class="bg-url"><input id="setBgCustomUrl" type="text" placeholder="https://... 或 /static/..." spellcheck="false"></div>',
                "外观 背景 图片 地址 URL 自定义 custom background") +
              appRow("背景遮罩", "在背景图上叠加一层遮罩，数值越大文字越清晰（0–90%）。",
                appNum("setBgVeil", 0, 90, "%"),
                "外观 背景 遮罩 暗度 对比度 veil overlay opacity") +
              appRow("面板透明度", "侧栏、标题栏、底部面板的不透明度；数值越小背景透出越多（40–100%）。",
                appNum("setBgAlpha", 40, 100, "%"),
                "外观 背景 面板 透明度 alpha opacity") +
              appRow("图片铺放", "背景图适应窗口的方式：填满、完整显示或原始尺寸。",
                appSel("setBgFit", "bi-aspect-ratio", '<option value="cover">填满（cover）</option><option value="contain">完整显示（contain）</option><option value="auto">原始尺寸</option>'),
                "外观 背景 铺放 适应 填满 拉伸 fit cover contain") +
              '<div class="set-row actord" data-kw="外观 背景 图片 图库 bing 壁纸 缩略图 换一张 gallery wallpaper">' +
                '<div class="set-label">Bing 壁纸图库</div>' +
                '<div class="set-desc" style="margin-bottom:12px;">点选缩略图立即应用；刷新可获取最新每日壁纸。</div>' +
                '<div class="bg-toolbar" style="margin-bottom:12px;">' +
                  '<button class="bg-btn" id="bgRefreshBtn" type="button"><i class="bi bi-arrow-clockwise"></i> 刷新图库</button>' +
                  '<span class="bg-status" id="bgStatus">点击刷新加载 Bing 壁纸</span>' +
                '</div>' +
                '<div class="bg-gallery" id="bgGallery"></div>' +
              '</div>' +
              '<div class="set-row actord" data-kw="外观 背景 图片 本地 上传 图库 缩略图 切换 删除 缓存 gallery upload local wallpaper">' +
                '<div class="set-label">本地背景图</div>' +
                '<div class="set-desc" style="margin-bottom:12px;">支持一次上传多张图片（JPG / PNG / WebP / GIF，单张不超过 12MB），点选缩略图即可可视化切换本地背景。</div>' +
                '<div class="bg-toolbar" style="margin-bottom:12px;">' +
                  '<button class="bg-btn" id="bgUploadBtn" type="button"><i class="bi bi-cloud-arrow-up"></i> 上传背景图</button>' +
                  '<button class="bg-btn" id="bgLocalBtn" type="button"><i class="bi bi-arrow-clockwise"></i> 刷新本地</button>' +
                  '<input id="bgUploadInput" type="file" accept="image/jpeg,image/png,image/webp,image/gif" multiple hidden>' +
                  '<span class="bg-status" id="bgLocalStatus">正在加载本地背景…</span>' +
                '</div>' +
                '<div class="bg-gallery" id="bgLocalGallery"></div>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="app-group">' +
            '<h3 class="app-group-hd">代码设置</h3>' +
            '<p class="app-group-desc">设置代码内容的高亮主题、字号和显示方式，不受界面字号影响。</p>' +
            '<div class="app-card">' +
              appRow("浅色代码主题", "浅色界面下代码内容、差异视图与文件预览使用的高亮主题。",
                appSel("setCmThemeLight", "bi-brightness-high", CM_LIGHT_OPTIONS),
                "外观 代码 高亮 主题 浅色 白天 github vitesse minimal catppuccin eclipse idea default") +
              appRow("深色代码主题", "深色界面下代码内容、差异视图与文件预览使用的高亮主题。",
                appSel("setCmThemeDark", "bi-moon-stars", CM_DARK_OPTIONS),
                "外观 代码 高亮 主题 深色 黑夜 github vitesse minimal catppuccin material dracula monokai") +
              appRow("显示行号", "在编辑器、差异视图与代码预览左侧显示行号。",
                appSwitch("setAppLineNumbers"),
                "外观 代码 行号 显示 隐藏 line numbers gutter") +
              appRow("长行自动换行", "代码内容过长时自动折行，不出现横向滚动条。",
                appSwitch("setAppLineWrap"),
                "外观 代码 换行 折行 自动换行 wrap line") +
              appRow("代码字号", "编辑器与差异视图的代码字号（10–24，可用鼠标滚轮增减）。",
                appNum("setAppFontSize", 10, 24, "px"),
                "外观 代码 字体 字号 font size") +
              appRow("高亮当前行", "光标所在行加背景色。",
                appSwitch("setActiveLine"),
                "外观 代码 高亮 当前行 active line") +
              appRow("缩进空格数", "Tab 与自动缩进的空格宽度。",
                appSel("setIndent", "", '<option value="2">2</option><option value="4">4</option><option value="8">8</option>', true),
                "外观 代码 缩进 tab indent 空格") +
              appRow("代码补全", "输入时联想文件名内符号、语言关键字、模块/类成员与文档中出现过的词；手动触发键 <kbd>Ctrl+Space</kbd>（也可用 <kbd>Alt+/</kbd>）。",
                appSwitch("setCodeComplete"),
                "外观 代码 补全 智能 提示 自动 联想 IntelliSense autocomplete suggest") +
              appRow("输入时自动弹出补全", "关闭后只在按 Ctrl+Space 时弹出候选列表。",
                appSwitch("setAutoComplete"),
                "外观 代码 自动 弹出 补全 输入 触发 suggest") +
            '</div>' +
          '</div>' +
          '<div class="app-group">' +
            '<h3 class="app-group-hd">代码预览</h3>' +
            '<p class="app-group-desc">同时预览浅色与深色代码主题，当前界面使用的主题会标记为「当前生效」。</p>' +
            '<div class="app-preview-grid">' +
              appPreviewCard("Light", "浅色预览", "浅色", "pv-light") +
              appPreviewCard("Dark", "深色预览", "深色", "pv-dark") +
            '</div>' +
          '</div>' +
          '<div class="app-group">' +
            '<h3 class="app-group-hd">活动栏设置</h3>' +
            '<p class="app-group-desc">调整左侧活动栏图标的显示顺序与启用状态，改动立即生效并记住。</p>' +
            '<div class="app-card">' +
              '<div class="set-row actord" data-kw="外观 活动栏 图标 顺序 排序 排列 拖动 启用 停用 activity bar order sort"><div class="set-info"><div class="set-label">活动栏图标顺序</div><div class="set-desc">拖动条目（或点 ↑ ↓）调整左侧活动栏图标的上下顺序；点条目右侧的电源开关启用 / 停用图标，停用后左侧活动栏不再显示；立即生效并记住选择，插件添加的图标也可一起调整</div></div><div class="actord-box"><div class="actord-list" id="setActOrder"></div><button class="set-btn" id="setActOrderReset">恢复默认顺序</button></div></div>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="set-sec" id="sec-files"><h2>文件</h2>' +
          '<div class="set-row" data-kw="显示 全部 依赖 隐藏 node_modules eye"><div class="set-info"><div class="set-label">显示全部文件</div><div class="set-desc">资源管理器中显示依赖目录（node_modules 等）与点开头隐藏文件（.gitignore、.env 等），与「眼睛」图标按钮联动</div></div><input type="checkbox" id="setShowAll"></div>' +
          '<div class="set-row" data-kw="源代码管理 git 视图 树形 列表"><div class="set-info"><div class="set-label">源代码管理视图</div><div class="set-desc">更改文件清单的展示方式</div></div><select id="setGitView"><option value="list">列表（平铺）</option><option value="tree">树形（按目录）</option></select></div>' +
          '<div class="set-row" data-kw="图形 提交 文件 清单 视图 树形 列表"><div class="set-info"><div class="set-label">图形提交文件清单</div><div class="set-desc">「图形」中每个提交的文件展示方式</div></div><select id="setGitCommitMode"><option value="tree">树形（默认）</option><option value="list">列表</option></select></div>' +
          '<div class="set-row" data-kw="提示 注释 命名 hint"><div class="set-info"><div class="set-label">文件树命名提示</div><div class="set-desc">在文件名后显示说明注释（如 README → 项目说明）</div></div><input type="checkbox" id="setHints"></div>' +
          '<div class="set-row" data-kw="恢复 会话 刷新 重启 标签 侧边栏 restore session"><div class="set-info"><div class="set-label">刷新/重启后恢复会话</div><div class="set-desc">重新加载后自动恢复上次打开的侧边栏面板与文件标签</div></div><input type="checkbox" id="setRestoreSession"></div>' +
        '</div>' +
        '<div class="set-sec" id="sec-keys"><h2 class="set-extra">快捷键</h2>' +
          '<div class="set-desc set-extra" style="margin-bottom:10px;">点击「修改」后按下新组合键即可重新绑定；「清除」禁用该快捷键；冲突时原命令自动禁用。</div>' +
          '<div id="setKeybinds"></div>' +
          '<button class="set-btn set-extra" id="setKbReset" style="margin-top:8px;">恢复默认快捷键</button>' +
          '<h2 style="font-size:15px;margin-top:26px;">系统快捷键（固定）</h2>' +
          '<div class="set-desc" style="margin-bottom:10px;">以下在左侧文件树获得焦点（点击文件树后）时生效：</div>' +
          '<div class="set-keys" id="setSysKeys"></div>' +
        '</div>' +
        '<div class="set-sec" id="sec-data"><h2>数据</h2>' +
          '<div class="set-row" data-kw="最近 打开 记录 清除 recent"><div class="set-info"><div class="set-label">清除最近打开记录</div><div class="set-desc">清空 Quick Open 面板的「最近打开」列表</div></div><button class="set-btn" id="setClearRecent">清除</button></div>' +
          '<div class="set-row" data-kw="会话 状态 面板 标签 布局 恢复 session"><div class="set-info"><div class="set-label">清除界面会话状态</div><div class="set-desc">清空记录的面板、打开的标签页、底部高度等，下次刷新回到初始界面</div></div><button class="set-btn" id="setClearSession">清除</button></div>' +
          '<div class="set-row" data-kw="ai 助手 技能 待发 清除 custom skills"><div class="set-info"><div class="set-label">清除 AI 助手数据</div><div class="set-desc">删除自定义技能、技能开关覆盖与未发送的待发消息</div></div><button class="set-btn" id="setClearAI">清除</button></div>' +
          '<div class="set-row" data-kw="布局 窗口 宽度 高度 浮窗 播放器 清除"><div class="set-info"><div class="set-label">清除窗口布局记录</div><div class="set-desc">重置侧边栏宽度、底部高度、浮窗位置与播放器记忆</div></div><button class="set-btn" id="setClearLayout">清除</button></div>' +
          '<div class="set-row" data-kw="导出 备份 设置 下载 export"><div class="set-info"><div class="set-label">导出设置备份</div><div class="set-desc">将所有设置与自定义快捷键下载为 JSON 文件</div></div><button class="set-btn" id="setExport">导出</button></div>' +
          '<div class="set-row" data-kw="导入 恢复 备份 设置 上传 import"><div class="set-info"><div class="set-label">导入设置备份</div><div class="set-desc">从导出的 JSON 文件恢复设置与快捷键</div></div><button class="set-btn" id="setImport">导入</button><input type="file" id="setImportFile" accept=".json,application/json" style="display:none"></div>' +
          '<div class="set-row" data-kw="存储 占用 空间 磁盘 storage"><div class="set-info"><div class="set-label">本地存储占用</div><div class="set-desc">浏览器 localStorage 中本 IDE 相关数据的体积</div><div class="stor-list" id="setStorageInfo"></div></div></div>' +
          '<div class="set-row" data-kw="默认 重置 设置 reset"><div class="set-info"><div class="set-label">恢复默认设置</div><div class="set-desc">将所有设置项恢复为默认值</div></div><button class="set-btn" id="setReset">重置</button></div>' +
        '</div>' +
        '<div class="set-sec" id="sec-ai"><h2 data-kw="ai 助手 接口 token 模型 api">AI 助手</h2>' +
          '<div class="set-desc" data-kw="ai 助手 接口 token 模型 api" style="margin-bottom:10px;">配置 OpenAI 兼容接口（DeepSeek / SenseNova / OpenAI / Ollama 等），可添加多个。API Key 只保存在服务器本地 data/ 目录，不会回传浏览器。模型列表逗号分隔可填多个，保存后在 AI 面板顶部下拉切换。</div>' +
          '<div class="ai-prov-list" id="aiProvList" data-kw="ai 助手 接口 token 模型 api"></div>' +
          '<div class="ai-set-acts" data-kw="ai 助手 接口 token 模型 api"><button class="ai-set-btn" id="aiProvAdd">+ 添加接口</button><span class="ai-spacer"></span><button class="ai-set-btn primary" id="aiCfgSave">保存全部</button></div>' +
          '<div class="ai-set-tip" id="aiCfgTip"></div>' +
        '</div>' +
        '<div class="set-sec" id="sec-sysai"><h2 data-kw="系统 ai token 接口 模型 提交信息 生成">系统 AI</h2>' +
          '<div class="set-desc" data-kw="系统 ai token 接口 模型 提交信息 生成" style="margin-bottom:10px;">供「生成提交内容」等系统功能使用。与 AI 助手共用同一份接口配置（API Key 只保存在服务器本地），这里只选择用哪个接口与模型；选「跟随 AI 助手」时使用 AI 面板当前选中的接口。</div>' +
          '<div class="set-row" data-kw="系统 ai token 接口 模型 提交信息 生成"><div class="set-info"><div class="set-label">使用的接口 / 模型</div><div class="set-desc">生成提交信息时调用的接口与模型</div></div><select id="sysAiPick"></select></div>' +
          '<div class="ai-set-acts" data-kw="系统 ai token 接口 模型 保存"><span class="ai-spacer"></span><button class="ai-set-btn primary" id="sysAiSave">保存</button></div>' +
          '<div class="ai-set-tip" id="sysAiTip"></div>' +
          '<div class="sysai-mods" data-kw="系统 ai 使用模块 功能 清单 提交信息 sql agent 插件 摘要 模型">' +
            '<div class="sysai-mods-hd"><i class="bi bi-diagram-3"></i>使用系统 AI 的模块' +
              '<span class="sysai-mods-sp"></span>' +
              '<button class="ai-set-btn sysai-all" id="sysAiBoard" title="所有模块的调用汇总（成功 / 失败 / 耗时 / tokens），点行看明细"><i class="bi bi-table"></i> 总统计</button>' +
              '<button class="ai-set-btn sysai-all" id="sysAiUsageReset" title="把各模块的成功 / 失败次数清零">重置统计</button>' +
              '<button class="ai-set-btn sysai-all" id="sysAiAllOn" title="把所有已停用的模块重新启用">全部启用</button>' +
            '</div>' +
            '<div class="sysai-mods-desc">下面这些功能共用同一套 AI 接口配置；未单独指定时跟随 AI 助手当前选中的接口与模型。右侧开关可单独停用某个功能（停用后它不会再调用 AI）。</div>' +
            '<div class="sysai-group"><i class="bi bi-chat-square-text"></i>对话与代理</div>' +
            '<div class="sysai-mod"><i class="bi bi-chat-left-quote"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">AI 助手对话<span class="sysai-stat" data-stat="chat"></span></div>' +
              '<div class="sysai-mod-desc">右侧 AI 面板的提问、代码解释与整段改写</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/ai/chat</code>' +
              '<label class="set-switch sysai-sw" data-mod="chat" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-cpu"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">Agent 任务<span class="sysai-stat" data-stat="agent"></span></div>' +
              '<div class="sysai-mod-desc">让 AI 自动读写多个文件、连续执行任务</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/ai/agent</code>' +
              '<label class="set-switch sysai-sw" data-mod="agent" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-collection"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">对话记忆压缩<span class="sysai-stat" data-stat="summary"></span></div>' +
              '<div class="sysai-mod-desc">长对话自动压缩成记忆摘要，节省上下文</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/ai/summarize</code>' +
              '<label class="set-switch sysai-sw" data-mod="summary" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-group"><i class="bi bi-code-square"></i>代码与项目</div>' +
            '<div class="sysai-mod"><i class="bi bi-git"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">生成提交信息<span class="sysai-stat" data-stat="commit"></span></div>' +
              '<div class="sysai-mod-desc">源代码管理里按本次改动生成 Git 提交说明</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/ai/commit-message</code>' +
              '<label class="set-switch sysai-sw" data-mod="commit" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-diagram-3"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">新建项目 AI<span class="sysai-stat" data-stat="scaffold"></span></div>' +
              '<div class="sysai-mod-desc">新建项目时按一句话描述生成项目初始框架</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/projects/create</code>' +
              '<label class="set-switch sysai-sw" data-mod="scaffold" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-palette"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">AI 生成图标<span class="sysai-stat" data-stat="icon"></span></div>' +
              '<div class="sysai-mod-desc">管理页规则图标库里的「AI 生成」：按一句话描述生成 SVG 图标</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/adm/icons/ai/generate</code>' +
              '<label class="set-switch sysai-sw" data-mod="icon" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-group"><i class="bi bi-database"></i>数据与查询</div>' +
            '<div class="sysai-mod"><i class="bi bi-search"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">一句话生成查询<span class="sysai-stat" data-stat="nl2sql"></span></div>' +
              '<div class="sysai-mod-desc">数据库查看器 / 连接工具里把自然语言翻译成 SQL、Redis 命令或 Mongo 查询</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/db/nl2sql</code>' +
              '<label class="set-switch sysai-sw" data-mod="nl2sql" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-table"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">AI 推荐表设计<span class="sysai-stat" data-stat="tabledesign"></span></div>' +
              '<div class="sysai-mod-desc">表结构设计弹窗里按一句话描述推荐表名与列定义</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/db/table/ai-design</code>' +
              '<label class="set-switch sysai-sw" data-mod="tabledesign" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-group"><i class="bi bi-tools"></i>系统与工具</div>' +
            '<div class="sysai-mod"><i class="bi bi-puzzle"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">插件宿主 AI<span class="sysai-stat" data-stat="plugin"></span></div>' +
              '<div class="sysai-mod-desc">插件通过 host.ai 调用当前接口与模型</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/ai/plugin</code>' +
              '<label class="set-switch sysai-sw" data-mod="plugin" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-cloud-download"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">拉取模型列表<span class="sysai-stat" data-stat="models"></span></div>' +
              '<div class="sysai-mod-desc">设置里「拉取模型」按钮探测接口有哪些模型可用</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/ai/models</code>' +
              '<label class="set-switch sysai-sw" data-mod="models" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-activity"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">资源占用诊断<span class="sysai-stat" data-stat="proc"></span></div>' +
              '<div class="sysai-mod-desc">进程资源管理器里的「AI 诊断」：把本机 CPU / 内存 / 磁盘 / 网络与高占用进程交给 AI 分析</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/proc/diagnose</code>' +
              '<label class="set-switch sysai-sw" data-mod="proc" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-box-seam"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">运行环境 AI 安装<span class="sysai-stat" data-stat="envinstall"></span></div>' +
              '<div class="sysai-mod-desc">运行环境 / 运行管理里的「AI 安装」：按本机系统与缺失的运行时给出可直接执行的安装步骤</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/env/ai-install</code>' +
              '<label class="set-switch sysai-sw" data-mod="envinstall" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-terminal"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">终端 AI 助手<span class="sysai-stat" data-stat="term"></span></div>' +
              '<div class="sysai-mod-desc">终端里用自然语言生成命令、判断风险，并在执行后解读输出</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/term/ai/plan</code>' +
              '<label class="set-switch sysai-sw" data-mod="term" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-alarm"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">定时任务通知文案<span class="sysai-stat" data-stat="cron"></span></div>' +
              '<div class="sysai-mod-desc">定时任务编辑里的「AI 生成文案」：按脚本输出写一版带 emoji 的通知标题与正文</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/cron/notify-ai</code>' +
              '<label class="set-switch sysai-sw" data-mod="cron" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-stars"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">定时任务 AI 提示词<span class="sysai-stat" data-stat="crontask"></span></div>' +
              '<div class="sysai-mod-desc">「AI 提示词」类型的定时任务：到点把固定提示词发给模型，输出写进执行日志并推送通知</div></div>' +
              '<div class="sysai-mod-ctl"><code>定时任务执行</code>' +
              '<label class="set-switch sysai-sw" data-mod="crontask" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-magic"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">定时任务一键生成<span class="sysai-stat" data-stat="crongen"></span></div>' +
              '<div class="sysai-mod-desc">新建定时任务时的「一句话生成」：把自然语言需求翻译成任务类型 / 运行时间 / 代码或提示词</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/cron/ai-draft</code>' +
              '<label class="set-switch sysai-sw" data-mod="crongen" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
            '<div class="sysai-mod"><i class="bi bi-stars"></i><div class="sysai-mod-main">' +
              '<div class="sysai-mod-name">TG Bot AI 生成机器人<span class="sysai-stat" data-stat="tgbotgen"></span></div>' +
              '<div class="sysai-mod-desc">新建 TG Bot 时的「AI 一句话生成画布」：按功能描述生成节点图与连线</div></div>' +
              '<div class="sysai-mod-ctl"><code>POST /api/tgbot/ai_generate</code>' +
              '<label class="set-switch sysai-sw" data-mod="tgbotgen" title="启用 / 停用"><input type="checkbox"><span></span></label></div></div>' +
          '</div>' +
          '<div class="sysai-mods ai-live" id="sysAiLive" data-kw="系统 ai 实时 进度 使用 状态 运行 中 任务 今日 调用 token 监控 日志">' +
            '<div class="sysai-mods-hd"><i class="bi bi-broadcast"></i>AI 使用实时进度' +
              '<span class="ai-live-state" id="sysAiLiveState"><span class="ai-live-dot"></span><span id="sysAiLiveStateTxt">连接中…</span></span>' +
              '<span class="sysai-mods-sp"></span>' +
              '<button class="ai-set-btn sysai-all" id="sysAiLiveToggle" title="暂停 / 继续实时刷新">暂停</button>' +
              '<button class="ai-set-btn sysai-all" id="sysAiLiveRefresh" title="立即刷新一次"><i class="bi bi-arrow-clockwise"></i> 刷新</button>' +
            '</div>' +
            '<div class="sysai-mods-desc">实时展示正在运行的 AI 调用（模块 / 模型 / 当前阶段 / 已运行时间 / 输出字数）、今日调用统计与最近调用记录，每 2 秒自动刷新。</div>' +
            '<div class="ai-live-tiles" id="sysAiLiveTiles"></div>' +
            '<div class="ai-live-block">' +
              '<div class="ai-live-block-hd"><i class="bi bi-activity"></i>运行中的调用<span class="ai-live-count" id="sysAiLiveRunCount">0</span></div>' +
              '<div class="ai-live-active" id="sysAiLiveActive"><div class="sysai-detail-none">暂无运行中的 AI 调用</div></div>' +
            '</div>' +
            '<div class="ai-live-block">' +
              '<div class="ai-live-block-hd"><i class="bi bi-clock-history"></i>最近调用记录<span class="ai-live-count" id="sysAiLiveRecentCount">0</span></div>' +
              '<div class="ai-live-recent" id="sysAiLiveRecent"><div class="sysai-detail-none">加载中…</div></div>' +
            '</div>' +
          '</div>' +
        '</div>' +

        '<div class="set-sec" id="sec-git-creds" data-kw="git 认证 token 远程仓库 密钥">' +
          '<h2>Git 认证</h2>' +
          '<div class="set-desc" style="margin-bottom:10px;">配置 push / pull / fetch 时的远程仓库认证信息。Token 仅保存在服务器本地，不会回传浏览器。</div>' +
          '<div class="gc-card">' +
            '<div id="gcSummary" class="gc-summary"></div>' +
            '<div class="gc-row">' +
              '<label>认证方式</label>' +
              '<select id="gcType">' +
                '<option value="none">不启用</option>' +
                '<option value="https_token">HTTPS Token</option>' +
              '</select>' +
            '</div>' +
            '<div class="gc-row gc-field" id="gcTokenWrap">' +
              '<label>Personal Access Token</label>' +
              '<input type="password" id="gcToken" name="git-access-token" placeholder="输入 Token" autocomplete="new-password" spellcheck="false" data-lpignore="true" data-1p-ignore>' +
              '<div class="gc-hint">' +
                'GitHub 推荐使用 classic token，至少勾选 repo 权限。' +
                '<a class="gc-link" href="https://github.com/settings/tokens/new?scopes=repo&description=File_Flask_IDE" target="_blank" rel="noopener">' +
                  '<i class="bi bi-box-arrow-up-right"></i> 前往 GitHub 创建 Token' +
                '</a>' +
              '</div>' +
            '</div>' +
            '<div class="gc-row gc-field" id="gcUsernameWrap">' +
              '<label>用户名（可选）</label>' +
              '<input type="text" id="gcUsername" placeholder="GitHub 用户名，留空则使用 Token 作为用户名" autocomplete="off" spellcheck="false">' +
            '</div>' +
            '<div class="gc-row gc-field" id="gcHostWrap">' +
              '<label>限定主机（可选）</label>' +
              '<input type="text" id="gcHost" placeholder="例如 github.com，留空则对所有 HTTPS 远程生效" autocomplete="off" spellcheck="false">' +
            '</div>' +
            '<div class="gc-row gc-field" id="gcProxyWrap">' +
              '<label class="gc-check"><input type="checkbox" id="gcProxyFallback"> 直连失败时改用代理（兜底）</label>' +
              '<input type="text" id="gcProxyUrl" placeholder="http://127.0.0.1:7890" autocomplete="off" spellcheck="false">' +
              '<div class="gc-hint">push / pull / fetch 与「测试连接」都先走直连；超时或无法连接时，才自动改用此代理重试一次。支持 http / https / socks5，需要认证写成 socks5://用户:密码@主机:端口；本机 V2Ray 内核默认是 socks5://127.0.0.1:10808。仅对 HTTPS 远程生效，SSH 远程不走此代理</div>' +
            '</div>' +
            '<div class="gc-actions">' +
              '<button class="gc-btn secondary" id="gcTest"><i class="bi bi-wifi"></i> 测试认证</button>' +
              '<button class="gc-btn primary" id="gcSave">保存</button>' +
            '</div>' +
            '<div id="gcTip" class="gc-tip"></div>' +
          '</div>' +
        '</div>' +

        '<div class="set-sec" id="sec-network"><h2 data-kw="网络 代理 proxy 插件 接口 请求 超时 证书 socks 直连 系统 环境变量 网站过滤 黑名单 白名单 屏蔽 拦截 禁止">网络 / 代理</h2>' +
          '<div class="set-desc" data-kw="网络 代理 proxy 插件 接口 请求 超时 证书 socks 直连 系统 环境变量 网站过滤 黑名单 白名单 屏蔽 拦截 禁止" style="margin-bottom:10px;">插件通过 <code>IDE.api.proxy()</code>、「API 调试」代发请求时使用的代理与出站策略。支持 <code>http</code> / <code>https</code> / <code>socks5</code> / <code>socks5h</code> 代理，可为内网地址设置例外，也可按网站过滤访问。</div>' +
          '<div class="set-row" data-kw="代理 模式 直连 系统 环境变量 proxy mode direct system"><div class="set-info"><div class="set-label">代理模式</div><div class="set-desc">不使用代理（直连）/ 自定义代理（用下面的地址）/ 跟随系统环境变量（http_proxy、https_proxy、all_proxy）</div></div><select id="setHttpProxyMode"><option value="none">不使用代理（直连）</option><option value="manual">自定义代理</option><option value="system">跟随系统环境变量</option></select></div>' +
          '<div class="set-row" data-kw="代理 地址 http https socks5 socks5h proxy 认证 用户名 密码"><div class="set-info"><div class="set-label">代理地址</div><div class="set-desc">如 <code>http://127.0.0.1:7890</code>、<code>socks5://127.0.0.1:1080</code>；需认证写成 <code>socks5://用户:密码@主机:端口</code>。仅「自定义代理」模式生效</div></div><input type="text" id="setHttpProxy" placeholder="http://127.0.0.1:7890" autocomplete="off" spellcheck="false" style="width:300px"></div>' +
          '<div class="set-row" data-kw="不走代理 例外 白名单 内网 no_proxy bypass 直连"><div class="set-info"><div class="set-label">不走代理的地址</div><div class="set-desc">逗号分隔，命中则直连。支持域名后缀（<code>internal</code>）、通配（<code>*.corp.com</code>）与 IP，例如 <code>localhost,127.0.0.1,*.internal</code></div></div><input type="text" id="setHttpNoProxy" placeholder="localhost,127.0.0.1" autocomplete="off" spellcheck="false" style="width:300px"></div>' +
          '<div class="set-row" data-kw="网站过滤 黑名单 白名单 屏蔽 拦截 禁止 域名 规则 filter blocklist allowlist site"><div class="set-info"><div class="set-label">网站过滤</div><div class="set-desc">对经服务端转发的请求生效（插件 <code>IDE.api.proxy()</code>、「API 调试」、连通性测试）：黑名单 = 名单内禁止访问，白名单 = 只允许访问名单内的网站，命中时直接拒绝、不发请求</div></div><select id="setHttpFilterMode"><option value="off">不启用</option><option value="block">黑名单（禁止访问名单内的网站）</option><option value="allow">白名单（只允许访问名单内的网站）</option></select></div>' +
          '<div class="set-row" data-kw="网站过滤 名单 域名 后缀 通配 规则 filter list"><div class="set-info"><div class="set-label">过滤名单</div><div class="set-desc">逗号分隔。支持域名后缀（<code>ads.com</code> 同时匹配其子域名）、通配（<code>*.doubleclick.net</code>）与 IP，例如 <code>*.ads.com,doubleclick.net,127.0.0.1</code></div></div><input type="text" id="setHttpFilterList" placeholder="*.ads.com,example.net" autocomplete="off" spellcheck="false" style="width:300px"></div>' +
          '<div class="set-row" data-kw="超时 timeout 秒 连接 读取"><div class="set-info"><div class="set-label">请求超时（秒）</div><div class="set-desc">出站请求的连接 / 读取超时，1–120</div></div><input type="number" min="1" max="120" id="setHttpTimeout"></div>' +
          '<div class="set-row" data-kw="ssl 证书 校验 跳过 insecure https 自签名"><div class="set-info"><div class="set-label">跳过 SSL 证书校验</div><div class="set-desc">自签名 / 内网证书时勾选（存在中间人风险，请仅在可信网络下使用）</div></div><input type="checkbox" id="setHttpInsecure"></div>' +
          '<div class="set-row" data-kw="api 调试 接口 请求 postman 走代理"><div class="set-info"><div class="set-label">「API 调试」也走此代理</div><div class="set-desc">开启后，仿 Postman 的接口调试代发请求同样套用上面的代理与出站策略</div></div><input type="checkbox" id="setHttpForApiDebug"></div>' +
          '<div class="set-row" data-kw="测试 代理 连通 检测 可用 test"><div class="set-info"><div class="set-label">连通性测试</div><div class="set-desc">用当前设置请求下面的地址，检验代理是否可用</div></div>' +
            '<div class="net-test-row"><input type="text" class="set-text" id="setHttpTestUrl" placeholder="https://www.google.com/generate_204" autocomplete="off" spellcheck="false"><button class="set-btn" id="setHttpTestBtn">测试</button><span class="net-test-res" id="setHttpTestRes"></span></div></div>' +
        '</div>' +

        notifyChannelsBuildSectionHTML() +
        notifyBuildSectionHTML() +
        cronNotifyBuildSectionHTML() +
        dlNotifyBuildSectionHTML() +
        cmdGuardBuildSectionHTML() +
        chatBuildSectionHTML() +
        hintsBuildSectionHTML() +
        playerBuildSectionHTML() +
        watchdogBuildSectionHTML() +
      '</div>' +
    '</div>';
    const q = (s) => host.querySelector(s);
    const setSearchInput = q(".set-search");
    // 仅「自定义代理」模式允许编辑代理地址；「网站过滤」关闭时名单置灰
    function syncProxyAddrUI() {
      const el = q("#setHttpProxy");
      if (el) {
        const manual = httpProxyMode() === "manual";
        el.disabled = !manual;
        el.style.opacity = manual ? "" : ".55";
      }
      const fl = q("#setHttpFilterList");
      if (fl) {
        const on = httpFilterMode() !== "off";
        fl.disabled = !on;
        fl.style.opacity = on ? "" : ".55";
      }
    }
    // 网络 / 代理相关的设置项统一落盘，避免漏存某一项
    function saveProxySettings() {
      saveIdeSettings();
      ideSettingSet("httpProxyMode", IDE_SETTINGS.httpProxyMode || "");
      ideSettingSet("httpProxy", IDE_SETTINGS.httpProxy || "");
      ideSettingSet("httpNoProxy", IDE_SETTINGS.httpNoProxy || "");
      ideSettingSet("httpTimeout", httpProxySettings().timeout);
      ideSettingSet("httpInsecure", !!IDE_SETTINGS.httpInsecure);
      ideSettingSet("httpFilterMode", IDE_SETTINGS.httpFilterMode || "");
      ideSettingSet("httpFilterList", IDE_SETTINGS.httpFilterList || "");
      ideSettingSet("httpForApiDebug", !!IDE_SETTINGS.httpForApiDebug);
      ideSettingSet("httpTestUrl", IDE_SETTINGS.httpTestUrl || "");
    }

  const SYS_KEYS = [
    ["重命名", "F2"], ["删除", "Delete"], ["属性", "Alt Enter"],
    ["打开 / 展开目录", "Enter"], ["在侧边打开", "Ctrl Enter"],
    ["复制文件", "Ctrl C"], ["剪切文件", "Ctrl X"], ["粘贴", "Ctrl V"],
    ["复制绝对路径", "Ctrl Alt C"], ["复制相对路径", "Ctrl Alt Shift C"],
    ["关闭下拉菜单", "Esc"],
  ];

    // ---- 标签页模式：右侧只显示当前选中的分区，其余隐藏，靠左侧导航切换 ----
    let activeSetSec = "sec-appearance";   // 默认选中「外观」
    function showSettingsSec(secId) {
      activeSetSec = secId;
      host.querySelectorAll(".set-sec").forEach(sec => {
        sec.style.display = (sec.id === secId) ? "" : "none";
      });
      const content = host.querySelector(".set-content");
      if (content) content.scrollTop = 0;   // 切换后回到顶部
    }
    function filterSettingsRows(kw) {
      const k = kw.trim().toLowerCase();
      if (!k) {
        // 搜索清空：恢复所有行，回到「只显示当前分区」的标签页模式
        host.querySelectorAll(".set-row, .set-key, .kb-row, .set-extra").forEach(r => { r.style.display = ""; });
        host.querySelectorAll(".app-group").forEach(g => { g.style.display = ""; });
        showSettingsSec(activeSetSec);
        return;
      }
      // 搜索时跨全部分区匹配（不受当前标签限制）
      host.querySelectorAll(".set-row, .cg-group, .cg-crow, .cg-arow").forEach(r => {
        r.style.display = ((r.dataset.kw || "").includes(k) || r.textContent.toLowerCase().includes(k)) ? "" : "none";
      });
      host.querySelectorAll(".set-key, .kb-row").forEach(r => {
        r.style.display = ((r.dataset.kw || "").includes(k) || r.textContent.toLowerCase().includes(k)) ? "" : "none";
      });
      host.querySelectorAll(".set-extra").forEach(r => {
        r.style.display = r.textContent.toLowerCase().includes(k) ? "" : "none";
      });
      host.querySelectorAll(".set-sec").forEach(sec => {
        const any = [...sec.querySelectorAll(".set-row, .set-key, .kb-row, .cg-group, .cg-crow")].some(el => el.style.display !== "none");
        sec.style.display = any ? "" : "none";
      });
      // 外观分组：整组没有命中项时连标题一起藏掉，避免搜索结果里出现空分组
      host.querySelectorAll("#sec-appearance .app-group").forEach(g => {
        const any = [...g.querySelectorAll(".set-row")].some(el => el.style.display !== "none");
        g.style.display = any ? "" : "none";
      });
    }
    function setNavActive(secId) {
      host.querySelectorAll(".set-navitem").forEach(n => n.classList.toggle("on", n.dataset.sec === secId));
    }
    host.querySelectorAll(".set-navitem").forEach(n => {
      n.onclick = () => {
        showSettingsSec(n.dataset.sec);
        setNavActive(n.dataset.sec);
        try { localStorage.setItem("ide.session.settingsSec", n.dataset.sec); } catch (_) {}
        if (typeof sessionSaveTabs === "function") sessionSaveTabs();
      };
    });
    setNavActive(activeSetSec);
    showSettingsSec(activeSetSec);   // 初始只显示「外观」分区
    setSearchInput.addEventListener("input", () => filterSettingsRows(setSearchInput.value));
    setSearchInput.addEventListener("keydown", e => e.stopPropagation());   // 面板内按键不触发全局快捷键；关闭走标签页 ×
    /* 外观分区：控件与设置值同步（代码字号 / 自动换行等原先「编辑器」分区的设置已并入此处） */
    const appVal = (id, v) => { const el = q(id); if (el) el.value = v; };
    const appChk = (id, v) => { const el = q(id); if (el) el.checked = !!v; };
    // 界面背景控件引用：须在首次 syncAppControls() 之前声明，避免暂时性死区
    const bgGallery = q("#bgGallery"), bgStatus = q("#bgStatus");
    const bgLocalGallery = q("#bgLocalGallery"), bgLocalStatus = q("#bgLocalStatus"), bgUploadInput = q("#bgUploadInput");
    let bgImages = [];
    let bgLocalImages = [];
    let bgUploading = false;
    // 同步原生 select 的值与自绘下拉按钮文字（程序化改值不会触发 change，自绘下拉不会自动刷新）
    function appSelSet(id, v) {
      const el = q(id);
      if (!el) return;
      el.value = v;
      const wrap = el.closest ? el.closest(".cselect") : null;
      const lab = wrap && wrap.querySelector(".cselect-label");
      const opt = el.options ? el.options[el.selectedIndex] : null;
      if (lab && opt) lab.textContent = opt.text;
    }
    function syncAppControls() {
      appVal("#setTheme", ["dark", "light", "system"].indexOf(IDE_SETTINGS.theme) >= 0 ? IDE_SETTINGS.theme : "dark");
      appVal("#setUiFontSize", uiFontSize());
      appVal("#setPlayerTheme", ["light", "dark"].indexOf(IDE_SETTINGS.playerTheme) >= 0 ? IDE_SETTINGS.playerTheme : "auto");
      appVal("#setCmThemeLight", ideCmThemeValue(true));
      appVal("#setCmThemeDark", ideCmThemeValue(false));
      appChk("#setAppLineNumbers", IDE_SETTINGS.showLineNumbers !== false);
      appVal("#setAppFontSize", IDE_SETTINGS.fontSize);
      appChk("#setAppLineWrap", IDE_SETTINGS.lineWrap);
      // 界面背景控件同步
      appChk("#setBgEnable", !!IDE_SETTINGS.bgEnabled);
      appSelSet("#setBgMode", ["bing", "local", "custom"].indexOf(IDE_SETTINGS.bgMode) >= 0 ? IDE_SETTINGS.bgMode : "bing");
      appVal("#setBgCustomUrl", IDE_SETTINGS.bgMode === "custom" ? (IDE_SETTINGS.bgUrl || "") : "");
      appVal("#setBgVeil", Math.max(0, Math.min(90, parseInt(IDE_SETTINGS.bgVeil, 10) || 0)));
      appVal("#setBgAlpha", Math.max(40, Math.min(100, parseInt(IDE_SETTINGS.bgAlpha, 10) || 86)));
      appSelSet("#setBgFit", ["cover", "contain", "auto"].indexOf(IDE_SETTINGS.bgFit) >= 0 ? IDE_SETTINGS.bgFit : "cover");
      syncBgGallerySelection();
      renderAppPreview();
    }
    function applyCodeFontSize(v) {
      const n = Math.max(10, Math.min(24, parseInt(v, 10) || 13));
      IDE_SETTINGS.fontSize = n; saveIdeSettings(); applyIdeSettings();
      appVal("#setAppFontSize", n);
    }
    function applyUiFontSize(v) {
      const raw = parseInt(v, 10);
      IDE_SETTINGS.uiFontSize = isNaN(raw) ? 14 : Math.max(11, Math.min(20, raw));
      appVal("#setUiFontSize", uiFontSize());
      saveIdeSettings(); applyIdeSettings();
    }
    // 数字框上滚鼠标：向上 +1 / 向下 -1，按 input 自身的 min/max 夹取，并立即保存生效。
    // preventDefault 同时避免 Chrome 原生 number 输入「聚焦时滚轮改值」与页面一起滚动。
    function bindNumWheel(id, commit, def) {
      const el = q(id);
      if (!el) return;
      const target = el.closest(".app-num") || el;   // 整个数字框（含 px 区域）都能滚
      let acc = 0;
      target.addEventListener("wheel", e => {
        e.preventDefault();
        acc += e.deltaY;
        if (Math.abs(acc) < 20) return;             // 触控板细碎滚动累积成一格，避免一次跳很多
        const dir = acc < 0 ? 1 : -1;
        acc = 0;
        const min = parseInt(el.min, 10), max = parseInt(el.max, 10);
        const lo = isNaN(min) ? 1 : min, hi = isNaN(max) ? 99 : max;
        const cur = parseInt(el.value, 10);
        const next = Math.max(lo, Math.min(hi, (isNaN(cur) ? def : cur) + dir));
        el.value = next;
        commit(next);
      }, { passive: false });
    }
    function applyLineWrap(on) {
      IDE_SETTINGS.lineWrap = !!on; saveIdeSettings(); applyIdeSettings();
      appChk("#setAppLineWrap", on);
    }
    // 当前值填入（每次重建标签页内容时都会刷新）
    q("#setActiveLine").checked = IDE_SETTINGS.activeLine;
    q("#setIndent").value = IDE_SETTINGS.indent;
    q("#setCodeComplete").checked = IDE_SETTINGS.codeComplete !== false;
    q("#setAutoComplete").checked = IDE_SETTINGS.autoComplete !== false;
    q("#setHints").checked = IDE_SETTINGS.hints;
    q("#setShowAll").checked = !!IDE_SETTINGS.showAllFiles;
    q("#setGitView").value = IDE_SETTINGS.gitViewMode === "tree" ? "tree" : "list";
    q("#setGitCommitMode").value = IDE_SETTINGS.gitCommitFileMode === "list" ? "list" : "tree";
    q("#setRestoreSession").checked = IDE_SETTINGS.restoreSession !== false;
    q("#setHttpProxyMode").value = httpProxyMode();
    q("#setHttpProxy").value = IDE_SETTINGS.httpProxy || "";
    q("#setHttpNoProxy").value = IDE_SETTINGS.httpNoProxy || "";
    q("#setHttpTimeout").value = httpProxySettings().timeout;
    q("#setHttpInsecure").checked = !!IDE_SETTINGS.httpInsecure;
    q("#setHttpFilterMode").value = httpFilterMode();
    q("#setHttpFilterList").value = IDE_SETTINGS.httpFilterList || "";
    q("#setHttpForApiDebug").checked = !!IDE_SETTINGS.httpForApiDebug;
    q("#setHttpTestUrl").value = IDE_SETTINGS.httpTestUrl || "";
    syncProxyAddrUI();
    syncAppControls();
    q("#setAppFontSize").addEventListener("change", e => applyCodeFontSize(e.target.value));
    q("#setAppLineWrap").addEventListener("change", e => applyLineWrap(e.target.checked));
    bindNumWheel("#setUiFontSize", applyUiFontSize, 14);
    bindNumWheel("#setAppFontSize", applyCodeFontSize, 13);
    q("#setActiveLine").addEventListener("change", e => { IDE_SETTINGS.activeLine = e.target.checked; saveIdeSettings(); applyIdeSettings(); });
    q("#setIndent").addEventListener("change", e => { IDE_SETTINGS.indent = parseInt(e.target.value, 10) || 4; saveIdeSettings(); applyIdeSettings(); });
    // 代码补全：关闭时顺手收起已弹出的候选列表（触发逻辑实时判断开关，无需重建编辑器）
    q("#setCodeComplete").addEventListener("change", e => {
      IDE_SETTINGS.codeComplete = e.target.checked;
      saveIdeSettings();
      if (!e.target.checked) ideCompleteCloseAll();
      toast(e.target.checked ? "已开启代码补全" : "已关闭代码补全", "ok");
    });
    q("#setAutoComplete").addEventListener("change", e => {
      IDE_SETTINGS.autoComplete = e.target.checked;
      saveIdeSettings();
      toast(e.target.checked ? "输入时将自动弹出补全列表" : "已改为仅 Ctrl+Space 手动触发", "ok");
    });
    q("#setHints").addEventListener("change", e => { IDE_SETTINGS.hints = e.target.checked; saveIdeSettings(); applyIdeSettings(); });
    // 显示全部文件：与资源管理器「眼睛」图标同源（showAllFiles/showHidden），改动即时刷新文件树
    q("#setShowAll").addEventListener("change", e => {
      const on = e.target.checked;
      IDE_SETTINGS.showAllFiles = on;
      saveIdeSettings(); ideSettingSet("showAllFiles", on);
      showAllFiles = on; showHidden = on;
      const btn = $("sideShowAll");
      if (btn) {
        btn.querySelector("i").className = on ? "bi bi-eye" : "bi bi-eye-slash";
        btn.classList.toggle("on", on);
        btn.title = on ? "隐藏全部（依赖目录与隐藏文件）" : "显示全部（含 node_modules、.gitignore 等）";
      }
      refreshTree(ROOT);
    });
    // 源代码管理视图：list/tree，同步头部切换按钮图标并重渲染
    q("#setGitView").addEventListener("change", e => {
      const v = e.target.value === "tree" ? "tree" : "list";
      IDE_SETTINGS.gitViewMode = v;
      saveIdeSettings(); ideSettingSet("gitViewMode", v);
      gitViewMode = v;
      const tg = $("gitViewToggle");
      if (tg) {
        tg.innerHTML = '<i class="bi ' + (v === "tree" ? "bi-list-ul" : "bi-diagram-3") + '"></i>';
        tg.title = v === "tree" ? "切换到列表视图" : "切换到树形视图";
      }
      if (gitState.isRepo && gitState.last) renderGitStatus(gitState.last);
    });
    // 图形提交文件清单：tree/list，改动后重载提交文件列表
    q("#setGitCommitMode").addEventListener("change", e => {
      const v = e.target.value === "list" ? "list" : "tree";
      IDE_SETTINGS.gitCommitFileMode = v;
      saveIdeSettings(); ideSettingSet("gitCommitFileMode", v);
      gitCommitFileMode = v;
      if (typeof reloadCommitLists === "function") reloadCommitLists();
    });
    q("#setRestoreSession").addEventListener("change", e => {
      const on = e.target.checked;
      IDE_SETTINGS.restoreSession = on;
      saveIdeSettings(); ideSettingSet("restoreSession", on);
      if (!on) {
        try {
          localStorage.removeItem("ide.session.panel");
          localStorage.removeItem("ide.session.tabs");
          localStorage.removeItem("ide.session.activeTab");
          localStorage.removeItem("ide.session.bottom");
          localStorage.removeItem("ide.session.settingsSec");
          localStorage.removeItem("ide.session.search");
        } catch (_) {}
      }
    });
    // ---- 网络 / 代理：模式 / 地址 / 例外 / 超时 / 证书 / API 调试 / 连通性测试 ----
    q("#setHttpProxyMode").addEventListener("change", e => {
      IDE_SETTINGS.httpProxyMode = e.target.value;
      saveProxySettings();
      syncProxyAddrUI();
      toast(e.target.value === "system" ? "代理已跟随系统环境变量"
          : e.target.value === "manual" ? "代理已改为自定义地址"
          : "代理已关闭（直连）", "ok");
    });
    q("#setHttpProxy").addEventListener("change", e => {
      IDE_SETTINGS.httpProxy = e.target.value.trim();
      // 填了地址但模式还停在「直连 / 跟随系统」→ 自动切到「自定义代理」，省一步
      if (IDE_SETTINGS.httpProxy && httpProxyMode() !== "manual") {
        IDE_SETTINGS.httpProxyMode = "manual";
        q("#setHttpProxyMode").value = "manual";
        syncProxyAddrUI();
      }
      saveProxySettings();
      toast(IDE_SETTINGS.httpProxy ? "已保存代理地址" : "已清空代理地址", "ok");
    });
    q("#setHttpNoProxy").addEventListener("change", e => {
      IDE_SETTINGS.httpNoProxy = e.target.value.trim();
      saveProxySettings();
      toast("已保存「不走代理」列表", "ok");
    });
    q("#setHttpFilterMode").addEventListener("change", e => {
      IDE_SETTINGS.httpFilterMode = e.target.value;
      saveProxySettings();
      syncProxyAddrUI();
      const hasList = String(IDE_SETTINGS.httpFilterList || "").trim().length > 0;
      toast(e.target.value === "off" ? "已关闭网站过滤"
          : e.target.value === "block" ? (hasList ? "已启用黑名单：名单内网站将被拒绝访问"
                                                  : "已启用黑名单，请填写要屏蔽的网站")
          : (hasList ? "已启用白名单：只允许访问名单内的网站"
                     : "已启用白名单，请填写允许访问的网站"),
          e.target.value === "off" ? "ok" : "warn");
    });
    q("#setHttpFilterList").addEventListener("change", e => {
      IDE_SETTINGS.httpFilterList = e.target.value.trim();
      saveProxySettings();
      toast("已保存网站过滤名单", "ok");
    });
    q("#setHttpTimeout").addEventListener("change", e => {
      const v = Math.max(1, Math.min(120, parseInt(e.target.value, 10) || 20));
      IDE_SETTINGS.httpTimeout = v; e.target.value = v;
      saveProxySettings();
    });
    q("#setHttpInsecure").addEventListener("change", e => {
      IDE_SETTINGS.httpInsecure = e.target.checked;
      saveProxySettings();
      toast(e.target.checked ? "已跳过 SSL 证书校验（请注意安全）" : "已恢复 SSL 证书校验",
            e.target.checked ? "warn" : "ok");
    });
    q("#setHttpForApiDebug").addEventListener("change", e => {
      IDE_SETTINGS.httpForApiDebug = e.target.checked;
      saveProxySettings();
      toast(e.target.checked ? "「API 调试」将使用此代理" : "「API 调试」已恢复直连", "ok");
    });
    q("#setHttpTestUrl").addEventListener("change", e => {
      IDE_SETTINGS.httpTestUrl = e.target.value.trim();
      saveProxySettings();
    });
    q("#setHttpTestBtn").addEventListener("click", () => {
      const btn = q("#setHttpTestBtn"), res = q("#setHttpTestRes");
      const url = (q("#setHttpTestUrl").value || "").trim() || "https://www.google.com/generate_204";
      const cfg = httpProxySettings();
      res.className = "net-test-res busy"; res.textContent = "测试中…";
      btn.disabled = true;
      fetch("/api/plugins/http", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url, method: "GET", mode: cfg.mode, proxy: cfg.proxy,
                               noProxy: cfg.noProxy, timeout: cfg.timeout, insecure: cfg.insecure,
                               filterMode: cfg.filterMode, filterList: cfg.filterList }),
      }).then(r => r.json()).then(d => {
        btn.disabled = false;
        if (d && d.success) {
          res.className = "net-test-res ok";
          res.textContent = "可用 · HTTP " + d.status +
            (d.elapsed ? " · " + d.elapsed + " ms" : "") + (d.proxy ? " · 经 " + d.proxy : " · 直连");
        } else {
          res.className = "net-test-res bad";
          res.textContent = "失败：" + ((d && d.error) || "未知错误");
        }
      }).catch(err => {
        btn.disabled = false;
        res.className = "net-test-res bad";
        res.textContent = "失败：" + ((err && err.message) || err);
      });
    });
    // 界面主题：深色 / 浅色 / 跟随系统，立即生效
    q("#setTheme").addEventListener("change", e => {
      const v = e.target.value;
      IDE_SETTINGS.theme = (v === "light" || v === "system") ? v : "dark";
      saveIdeSettings(); applyIdeSettings();
      toast(IDE_SETTINGS.theme === "system" ? "已跟随系统主题" :
        (ideIsLight() ? "已切换到浅色主题" : "已切换到深色主题"), "ok");
    });
    // 界面字号：只改界面文字，不改图标与布局（change 与滚轮都走 applyUiFontSize）
    q("#setUiFontSize").addEventListener("change", e => applyUiFontSize(e.target.value));
    // 浅色 / 深色代码主题：两套独立，切换界面主题时自动取对应的一套
    const bindCmTheme = (id, key, light) => {
      q(id).addEventListener("change", e => {
        IDE_SETTINGS[key] = e.target.value;
        saveIdeSettings(); applyIdeSettings();
        toast((light ? "浅色" : "深色") + "代码主题已切换", "ok");
      });
    };
    bindCmTheme("#setCmThemeLight", "cmThemeLight", true);
    bindCmTheme("#setCmThemeDark", "cmThemeDark", false);
    // 显示行号：对已打开的编辑器与差异视图即时生效
    q("#setAppLineNumbers").addEventListener("change", e => {
      IDE_SETTINGS.showLineNumbers = e.target.checked;
      saveIdeSettings(); applyIdeSettings();
    });
    // 播放器主题：白天 / 黑夜 / 跟随编辑器（auto 跟随「界面主题」，界面一换播放器跟着换）
    q("#setPlayerTheme").addEventListener("change", e => {
      const v = e.target.value === "light" ? "light" : (e.target.value === "dark" ? "dark" : "auto");
      IDE_SETTINGS.playerTheme = v;
      saveIdeSettings(); ideSettingSet("playerTheme", v);
      if (typeof applyVideoPlayerTheme === "function") applyVideoPlayerTheme();
      toast(v === "auto" ? "播放器已跟随编辑器主题" : (v === "light" ? "播放器已切换到白天皮肤" : "播放器已切换到黑夜皮肤"), "ok");
    });
    // ---- 界面背景（Bing 图库 / 本地上传与切换 / 自定义地址 / 遮罩 / 面板透明度）----
    const bgEsc = s => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const bgAttr = s => bgEsc(s).replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    function syncBgGallerySelection() {
      [bgGallery, bgLocalGallery].forEach(g => {
        if (!g) return;
        g.querySelectorAll(".bg-thumb").forEach(el => {
          el.classList.toggle("on", !!IDE_SETTINGS.bgUrl && el.dataset.url === IDE_SETTINGS.bgUrl);
        });
      });
    }
    function applyBgImage(url, id, mode, name, title, silent) {
      IDE_SETTINGS.bgUrl = url || "";
      IDE_SETTINGS.bgId = id || "";
      IDE_SETTINGS.bgMode = mode === "local" ? "local" : (mode === "custom" ? "custom" : "bing");
      IDE_SETTINGS.bgEnabled = true;
      saveIdeSettings();
      appChk("#setBgEnable", true);
      appSelSet("#setBgMode", IDE_SETTINGS.bgMode);
      applyIdeSettings();
      syncBgGallerySelection();
      if (!silent) toast("已应用背景：" + (title || "壁纸"), "ok");
    }
    function bgThumbHtml(im, localGallery) {
      const isUpload = im.kind === "upload";
      let badge = "";
      if (localGallery) {
        badge = '<span class="bg-badge' + (isUpload ? '' : ' bg-badge-cache') + '">' + (isUpload ? '上传' : '缓存') + '</span>';
      } else if (im.local) {
        badge = '<span class="bg-badge">本地</span>';
      }
      const del = localGallery && isUpload
        ? '<button class="bg-del" type="button" data-name="' + bgAttr(im.name || "") + '" title="删除这张背景图"><i class="bi bi-x-lg"></i></button>'
        : "";
      const tip = [im.title, im.copyright].filter(Boolean).join(" · ");
      return '<div class="bg-thumb' + (im.url === IDE_SETTINGS.bgUrl ? ' on' : '') + '" data-url="' + bgAttr(im.url) +
        '" data-id="' + bgAttr(im.id || "") + '" data-name="' + bgAttr(im.name || "") + '" title="' + bgAttr(tip) + '">' +
        '<img src="' + bgAttr(im.url) + '" alt="' + bgAttr(im.title || "壁纸") + '" loading="lazy">' +
        badge + del +
        (im.title ? '<span class="bg-tt">' + bgEsc(im.title) + '</span>' : '') +
        '</div>';
    }
    function bindBgGallery(container, images, mode, localGallery) {
      if (!container) return;
      container.querySelectorAll(".bg-thumb").forEach(el => {
        el.addEventListener("click", e => {
          if (e.target && e.target.closest && e.target.closest(".bg-del")) return;
          const url = el.dataset.url || "";
          if (!url) return;
          const picked = (images || []).find(x => x.url === url) || {};
          applyBgImage(url, el.dataset.id || "", mode, el.dataset.name || "", picked.title || "壁纸");
        });
      });
      if (!localGallery) return;
      container.querySelectorAll(".bg-del").forEach(btn => {
        btn.addEventListener("click", e => {
          e.preventDefault();
          e.stopPropagation();
          const name = btn.dataset.name || "";
          if (!name || typeof window.ideBgDelete !== "function") return;
          const doDel = () => {
            window.ideBgDelete(name).then(() => window.ideBgLocalList().then(list => {
              list = list || [];
              renderLocalGallery(list);
              const wasCurrent = !!IDE_SETTINGS.bgUrl && IDE_SETTINGS.bgUrl.indexOf("/api/ide/wallpaper/local/" + name) >= 0;
              let hasBg = wasCurrent;
              if (wasCurrent) {
                const next = list.find(x => x.url && x.url.indexOf(name) < 0);
                if (next) {
                  applyBgImage(next.url, next.id || "", "local", next.name || "", next.title || "本地背景", true);
                } else {
                  hasBg = false;
                  IDE_SETTINGS.bgUrl = ""; IDE_SETTINGS.bgId = "";
                  saveIdeSettings(); applyIdeSettings(); syncBgGallerySelection();
                }
              }
              toast(hasBg ? "已删除背景图" : "已删除背景图，当前未设置背景", "ok");
            })).catch(err => {
              toast("删除失败：" + ((err && err.message) || "未知错误"), "err");
            });
          };
          if (typeof uiConfirm === "function") {
            uiConfirm("删除背景图", "确定删除这张本地上传的背景图？", "删除", true).then(ok => { if (ok) doDel(); });
          } else {
            doDel();
          }
        });
      });
    }
    function renderBgGallery(images, label) {
      bgImages = images || [];
      if (!bgGallery) return;
      bgGallery.innerHTML = bgImages.map(im => bgThumbHtml(im, false)).join("");
      bindBgGallery(bgGallery, bgImages, "bing", false);
      if (bgStatus) {
        bgStatus.className = "bg-status" + (bgImages.length ? "" : " err");
        bgStatus.textContent = bgImages.length ? (label + " · 共 " + bgImages.length + " 张") : "暂无可显示的壁纸";
      }
    }
    function renderLocalGallery(images) {
      bgLocalImages = images || [];
      if (!bgLocalGallery) return;
      bgLocalGallery.innerHTML = bgLocalImages.map(im => bgThumbHtml(im, true)).join("");
      bindBgGallery(bgLocalGallery, bgLocalImages, "local", true);
      if (bgLocalStatus) {
        const upCount = bgLocalImages.filter(x => x.kind === "upload").length;
        bgLocalStatus.className = "bg-status" + (bgLocalImages.length ? "" : " err");
        bgLocalStatus.textContent = bgLocalImages.length
          ? "本地背景 · 共 " + bgLocalImages.length + " 张（上传 " + upCount + " 张）"
          : "还没有本地背景，点击「上传背景图」添加";
      }
    }
    function loadBingGallery() {
      if (typeof window.ideBgFetchBing !== "function") return;
      if (bgStatus) { bgStatus.className = "bg-status"; bgStatus.textContent = "正在获取 Bing 壁纸…"; }
      q("#bgRefreshBtn").disabled = true;
      window.ideBgFetchBing(8).then(list => {
        renderBgGallery(list, "Bing 每日图库");
        // 开启背景但未选图时，默认应用第一张
        if (list.length && IDE_SETTINGS.bgEnabled && !IDE_SETTINGS.bgUrl) {
          IDE_SETTINGS.bgUrl = list[0].url; IDE_SETTINGS.bgId = list[0].id;
          saveIdeSettings(); applyIdeSettings(); syncBgGallerySelection();
        }
      }).catch(err => {
        if (bgStatus) {
          bgStatus.className = "bg-status err";
          bgStatus.textContent = "获取失败：" + ((err && err.message) || "网络不可用") + "，可点「刷新图库」重试或使用本地背景";
        }
      }).finally(() => { q("#bgRefreshBtn").disabled = false; });
    }
    function loadLocalGallery() {
      if (typeof window.ideBgLocalList !== "function") return Promise.resolve();
      if (bgLocalStatus) { bgLocalStatus.className = "bg-status"; bgLocalStatus.textContent = "正在加载本地背景…"; }
      return window.ideBgLocalList().then(list => {
        renderLocalGallery(list);
        return list;
      }).catch(() => {
        if (bgLocalStatus) { bgLocalStatus.className = "bg-status err"; bgLocalStatus.textContent = "读取本地背景失败"; }
        return null;
      });
    }
    function uploadBgFiles(fileList) {
      const files = Array.from(fileList || []);
      if (!files.length || bgUploading || typeof window.ideBgUpload !== "function") return;
      bgUploading = true;
      const upBtn = q("#bgUploadBtn");
      if (upBtn) upBtn.disabled = true;
      if (bgLocalStatus) { bgLocalStatus.className = "bg-status"; bgLocalStatus.textContent = "正在上传 " + files.length + " 张图片…"; }
      window.ideBgUpload(files).then(res => {
        const imgs = (res && res.images) || [], errs = (res && res.errors) || [];
        if (imgs.length) {
          const first = imgs[0];
          applyBgImage(first.url, first.id || "", "local", first.name || "", first.title || "本地背景", true);
          toast("已上传 " + imgs.length + " 张背景图" + (errs.length ? "（" + errs.length + " 张未上传：" + errs[0] + "）" : "") +
            "，已应用「" + (first.title || "本地背景") + "」", errs.length ? "info" : "ok");
        } else if (errs.length) {
          toast("上传失败：" + errs[0], "err");
          if (bgLocalStatus) { bgLocalStatus.className = "bg-status err"; bgLocalStatus.textContent = "上传失败：" + errs[0]; }
        }
        return loadLocalGallery();
      }).catch(err => {
        const msg = (err && err.message) || "网络错误";
        toast("上传失败：" + msg, "err");
        if (bgLocalStatus) { bgLocalStatus.className = "bg-status err"; bgLocalStatus.textContent = "上传失败：" + msg; }
      }).finally(() => {
        bgUploading = false;
        if (upBtn) upBtn.disabled = false;
        if (bgUploadInput) bgUploadInput.value = "";
      });
    }
    q("#setBgEnable").addEventListener("change", e => {
      IDE_SETTINGS.bgEnabled = e.target.checked;
      saveIdeSettings(); applyIdeSettings();
      if (e.target.checked && IDE_SETTINGS.bgMode === "bing" && !bgImages.length) loadBingGallery();
      if (e.target.checked && IDE_SETTINGS.bgMode === "local" && !bgLocalImages.length) loadLocalGallery();
      toast(e.target.checked ? "已启用图片背景" : "已关闭图片背景", "ok");
    });
    q("#setBgMode").addEventListener("change", e => {
      const v = e.target.value;
      IDE_SETTINGS.bgMode = ["bing", "local", "custom"].indexOf(v) >= 0 ? v : "bing";
      saveIdeSettings(); syncAppControls(); applyIdeSettings();
      if (IDE_SETTINGS.bgMode === "bing" && !bgImages.length) loadBingGallery();
      if (IDE_SETTINGS.bgMode === "local") loadLocalGallery();
    });
    q("#setBgCustomUrl").addEventListener("change", e => {
      IDE_SETTINGS.bgUrl = e.target.value.trim();
      IDE_SETTINGS.bgMode = "custom";
      if (IDE_SETTINGS.bgUrl) IDE_SETTINGS.bgEnabled = true;
      saveIdeSettings(); appChk("#setBgEnable", !!IDE_SETTINGS.bgEnabled);
      appSelSet("#setBgMode", "custom");
      applyIdeSettings(); syncBgGallerySelection();
    });
    const commitBgNum = (id, key, lo, hi, def) => {
      const raw = parseInt(q(id).value, 10);
      IDE_SETTINGS[key] = isNaN(raw) ? def : Math.max(lo, Math.min(hi, raw));
      q(id).value = IDE_SETTINGS[key];
      saveIdeSettings(); applyIdeSettings();
    };
    q("#setBgVeil").addEventListener("change", () => commitBgNum("#setBgVeil", "bgVeil", 0, 90, 45));
    q("#setBgAlpha").addEventListener("change", () => commitBgNum("#setBgAlpha", "bgAlpha", 40, 100, 86));
    bindNumWheel("#setBgVeil", v => commitBgNum("#setBgVeil", "bgVeil", 0, 90, 45), 45);
    bindNumWheel("#setBgAlpha", v => commitBgNum("#setBgAlpha", "bgAlpha", 40, 100, 86), 86);
    q("#setBgFit").addEventListener("change", e => {
      IDE_SETTINGS.bgFit = e.target.value;
      saveIdeSettings(); applyIdeSettings();
    });
    q("#bgRefreshBtn").addEventListener("click", loadBingGallery);
    q("#bgLocalBtn").addEventListener("click", loadLocalGallery);
    q("#bgUploadBtn").addEventListener("click", () => { if (bgUploadInput) bgUploadInput.click(); });
    if (bgUploadInput) bgUploadInput.addEventListener("change", e => uploadBgFiles(e.target.files));
    // 打开设置页即加载本地背景缩略图（便于直接可视化切换）
    loadLocalGallery();
    if (IDE_SETTINGS.bgMode === "bing" || IDE_SETTINGS.bgEnabled) loadBingGallery();
    // ---- 活动栏图标顺序（外观）：拖动 / 上下移动，改动即时保存并应用到左侧活动栏 ----
    const actList = q("#setActOrder");
    function actOrderIds() { return [...actList.querySelectorAll(".actord-item:not(.actord-ph)")].map(el => el.dataset.panel); }
    function actOrderCommit() {
      const ids = actOrderIds();
      IDE_SETTINGS.actOrder = ids;
      saveIdeSettings(); ideSettingSet("actOrder", ids);
      ideSettingSet("actOrderVer", ACT_ORDER_VER);
      applyActOrder();
    }
    function actOrderRender() {
      if (!actList) return;
      const bar = $("activitybar");
      if (!bar) return;
      // 列表按活动栏当前实际顺序渲染（applyActOrder 已把 DOM 排好）；停用的图标仍在列表里，可重新启用
      const acts = [...bar.querySelectorAll(".act[data-panel]")];
      const offIds = actDisabledSaved();
      actList.innerHTML = acts.map(a => {
        const ic = a.querySelector("i");
        const en = offIds.indexOf(a.dataset.panel) < 0;
        return '<div class="actord-item' + (en ? "" : " actord-off") + '" draggable="true" data-panel="' + esc(a.dataset.panel) + '" title="' + esc(a.title || a.dataset.panel) + '">' +
          '<span class="actord-grip"><i class="bi bi-grip-vertical"></i></span>' +
          '<span class="actord-ic">' + (ic ? ic.outerHTML : '<i class="bi bi-square"></i>') + '</span>' +
          '<span class="actord-nm">' + esc(actOrderLabel(a)) + '</span>' +
          '<button class="actord-tgl' + (en ? " on" : "") + '" data-tgl="' + esc(a.dataset.panel) + '" title="' + (en ? "已启用，点击停用（左侧活动栏隐藏该图标）" : "已停用，点击启用") + '"><i class="bi bi-power"></i></button>' +
          '<button class="actord-mv" data-mv="-1" title="上移"><i class="bi bi-chevron-up"></i></button>' +
          '<button class="actord-mv" data-mv="1" title="下移"><i class="bi bi-chevron-down"></i></button>' +
        '</div>';
      }).join("");
      // 上移 / 下移按钮
      actList.querySelectorAll(".actord-mv").forEach(b => {
        b.onclick = (e) => {
          e.stopPropagation();
          const it = b.closest(".actord-item");
          const up = b.dataset.mv === "-1";
          const sib = up ? it.previousElementSibling : it.nextElementSibling;
          if (!sib) return;
          if (up) actList.insertBefore(it, sib); else actList.insertBefore(sib, it);
          actOrderCommit(); actOrderRender();
        };
      });
      // 启用 / 停用开关：停用后图标从左侧活动栏隐藏；至少保留一个启用的图标
      actList.querySelectorAll(".actord-tgl").forEach(b => {
        b.onclick = (e) => {
          e.stopPropagation();
          const id = b.dataset.tgl;
          const off = actDisabledSaved();
          const i = off.indexOf(id);
          if (i >= 0) {
            off.splice(i, 1);
            toast("已启用，左侧活动栏已显示", "ok");
          } else {
            const onCnt = [...$("activitybar").querySelectorAll(".act[data-panel]")].filter(a => off.indexOf(a.dataset.panel) < 0).length;
            if (onCnt <= 1) { toast("至少保留一个启用的图标", "warn"); return; }
            off.push(id);
            toast("已停用，左侧活动栏已隐藏", "ok");
          }
          IDE_SETTINGS.actDisabled = off;
          saveIdeSettings(); ideSettingSet("actDisabled", off);
          applyActOrder(); actOrderRender();
        };
      });
      // 拖动排序：拖动期间用占位块标出落点（不移动被拖元素本身，避免 Firefox 中断拖拽），
      // 松手后再把条目挪到占位块处；拖到条目下半区 = 插到该条目之后
      let ph = null;
      actList.querySelectorAll(".actord-item").forEach(it => {
        it.addEventListener("dragstart", (e) => {
          it.classList.add("dragging");
          ph = document.createElement("div");
          ph.className = "actord-item actord-ph";
          actList.insertBefore(ph, it.nextElementSibling);
          try { e.dataTransfer.setData("text/plain", it.dataset.panel); e.dataTransfer.effectAllowed = "move"; } catch (_) {}
        });
        it.addEventListener("dragover", (e) => {
          if (!ph || it.classList.contains("actord-ph")) return;
          e.preventDefault();
          const r = it.getBoundingClientRect();
          actList.insertBefore(ph, (e.clientY - r.top) > r.height / 2 ? it.nextElementSibling : it);
        });
        it.addEventListener("dragend", () => {
          it.classList.remove("dragging");
          if (ph && ph.parentNode) { actList.insertBefore(it, ph); ph.remove(); }
          ph = null;
          actOrderCommit(); actOrderRender();
        });
      });
    }
    actOrderRender();
    q("#setActOrderReset").onclick = () => {
      IDE_SETTINGS.actOrder = [];
      saveIdeSettings(); ideSettingSet("actOrder", []);
      ideSettingSet("actOrderVer", ACT_ORDER_VER);
      IDE_SETTINGS.actDisabled = [];                     // 顺带把停用的图标全部恢复启用
      saveIdeSettings(); ideSettingSet("actDisabled", []);
      applyActOrder(); actOrderRender();
      toast("活动栏图标已恢复默认顺序", "ok");
    };
    q("#setClearRecent").onclick = () => { localStorage.removeItem("ide.recentFiles"); toast("已清除最近打开记录", "ok"); renderStorageInfo(); };
    /* ---- 数据：分类清除 / 备份导入导出 / 存储占用 ---- */
    const rmKeys = (keys, msg) => { keys.forEach(k => localStorage.removeItem(k)); toast(msg, "ok"); renderStorageInfo(); };
    q("#setClearSession").onclick = () => rmKeys(
      ["ide.session.panel", "ide.session.tabs", "ide.session.activeTab", "ide.session.bottom", "ide.session.settingsSec", "ide.session.search"],
      "已清除界面会话状态，刷新后回到初始界面");
    q("#setClearAI").onclick = () => rmKeys(
      ["ide.ai.customSkills", "ide.ai.skillOverrides", "ide.ai.pendingTurn", "ide.aiTodoCollapsed"],
      "已清除 AI 助手数据");
    q("#setClearLayout").onclick = () => rmKeys(
      ["ide.sidebarWidth", "ide.bottomHeight", "ide.ai.width", "ide.procpm.pos", "ide.procpm.max", "ide.procdiag.pos", "ide.procdiag.max", "ide.videoPlayer"],
      "已清除窗口布局记录，刷新后生效");
    q("#setExport").onclick = () => {
      const data = { exportedAt: new Date().toISOString(), settings: {}, keybinds: {} };
      try { data.settings = JSON.parse(localStorage.getItem("ide.settings") || "{}"); } catch (_) {}
      try { data.keybinds = JSON.parse(localStorage.getItem("ide.keybinds") || "{}"); } catch (_) {}
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "ide-settings-" + new Date().toISOString().slice(0, 10) + ".json";
      a.click(); URL.revokeObjectURL(a.href);
      toast("设置已导出为 JSON 文件", "ok");
    };
    q("#setImport").onclick = () => q("#setImportFile").click();
    q("#setImportFile").onchange = (e) => {
      const f = e.target.files && e.target.files[0];
      e.target.value = "";
      if (!f) return;
      const rd = new FileReader();
      rd.onload = () => {
        try {
          const d = JSON.parse(rd.result);
          if (!d || typeof d !== "object" || Array.isArray(d)) throw new Error("bad");
          if (d.settings && typeof d.settings === "object" && !Array.isArray(d.settings))
            localStorage.setItem("ide.settings", JSON.stringify(d.settings));
          if (d.keybinds && typeof d.keybinds === "object" && !Array.isArray(d.keybinds)) {
            kbCustom = d.keybinds; saveKeybinds(); applyKeybinds(); renderKeybinds();
          }
          // 导入后用磁盘里的最新值刷新内存设置对象，再同步外观分区控件
          try { Object.assign(IDE_SETTINGS, JSON.parse(localStorage.getItem("ide.settings") || "{}")); } catch (_) {}
          applyIdeSettings(); syncAppControls();
          if (wdSyncControls) wdSyncControls();
          toast("设置已导入，部分项刷新页面后生效", "ok");
          renderStorageInfo();
        } catch (_) { toast("导入失败：不是有效的设置备份文件", "err"); }
      };
      rd.readAsText(f);
    };
    function renderStorageInfo() {
      const box = q("#setStorageInfo");
      if (!box) return;
      const rows = []; let total = 0;
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (!k || !(k.startsWith("ide.") || k.startsWith("cb-") || k.startsWith("git"))) continue;
        const n = k.length + (localStorage.getItem(k) || "").length;
        total += n; rows.push([k, n]);
      }
      const fmt = (n) => n < 1024 ? n + " B" : (n / 1024).toFixed(1) + " KB";
      rows.sort((a, b) => b[1] - a[1]);
      box.innerHTML = '<div class="stor-total">共 ' + rows.length + ' 项，占用约 ' + fmt(total) + '</div>' +
        rows.slice(0, 10).map(r => '<div class="stor-row"><span class="stor-k">' + esc(r[0]) + '</span><span class="stor-s">' + fmt(r[1]) + '</span></div>').join("") +
        (rows.length > 10 ? '<div class="stor-total">…以及 ' + (rows.length - 10) + ' 个更小的项</div>' : '');
    }
    renderStorageInfo();
    q("#setReset").onclick = () => {
      Object.assign(IDE_SETTINGS, { fontSize: 13, lineWrap: false, activeLine: true, indent: 4, hints: true,
        codeComplete: true, autoComplete: true,
        showAllFiles: false, gitViewMode: "list", gitCommitFileMode: "tree", restoreSession: true,
        httpProxyMode: "", httpProxy: "", httpNoProxy: "", httpTimeout: 20, httpInsecure: false,
        httpFilterMode: "", httpFilterList: "",
        httpForApiDebug: false, httpTestUrl: "",
        theme: "dark", playerTheme: "auto", actOrder: [], actDisabled: [],
        uiFontSize: 14, cmThemeLight: "default", cmThemeDark: "material-darker",
        showLineNumbers: true,
        wdEnabled: true, wdFreezeSec: 3, wdAutoRecover: true,
        wdToast: true, wdToastSec: 8, wdAutoHeal: true,
        wdVersionCheck: true, wdHistory: true });
      saveIdeSettings(); applyIdeSettings();
      ideSettingSet("actOrder", []); ideSettingSet("actDisabled", []);    // 顺序与启用状态都恢复默认
      applyActOrder(); actOrderRender(); syncAppControls();
      q("#setActiveLine").checked = true;
      q("#setIndent").value = 4; q("#setHints").checked = true;
      q("#setCodeComplete").checked = true; q("#setAutoComplete").checked = true;
      q("#setShowAll").checked = false; q("#setGitView").value = "list"; q("#setGitCommitMode").value = "tree";
      q("#setRestoreSession").checked = true;
      q("#setHttpProxyMode").value = "none";
      q("#setHttpProxy").value = ""; q("#setHttpNoProxy").value = ""; q("#setHttpTimeout").value = 20;
      q("#setHttpInsecure").checked = false; q("#setHttpForApiDebug").checked = false;
      q("#setHttpFilterMode").value = "off"; q("#setHttpFilterList").value = "";
      q("#setHttpTestUrl").value = ""; q("#setHttpTestRes").textContent = "";
      q("#setHttpTestRes").className = "net-test-res";
      syncProxyAddrUI();
      if (wdSyncControls) wdSyncControls();
      // 同步重置各开关的运行时状态
      showAllFiles = false; showHidden = false;
      gitViewMode = "list"; gitCommitFileMode = "tree";
      const btn = $("sideShowAll");
      if (btn) { btn.querySelector("i").className = "bi bi-eye-slash"; btn.classList.remove("on"); btn.title = "显示全部（含 node_modules、.gitignore 等）"; }
      const tg = $("gitViewToggle");
      if (tg) { tg.innerHTML = '<i class="bi bi-diagram-3"></i>'; tg.title = "切换到树形视图"; }
      refreshTree(ROOT);
      if (gitState.isRepo && gitState.last) renderGitStatus(gitState.last);
      if (typeof reloadCommitLists === "function") reloadCommitLists();
      toast("已恢复默认设置", "ok");
    };
    // ---- 自定义快捷键：渲染 + 捕获新组合键 ----
    let kbCapture = null;
    const KB_MOD_KEY = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent) ? "Cmd" : "Ctrl";   // Mod 仅内部存储，展示时按平台翻译
    const KEY_PRETTY = { arrowleft: "ArrowLeft", arrowright: "ArrowRight", arrowup: "ArrowUp", arrowdown: "ArrowDown",
      escape: "Esc", backspace: "Backspace", pageup: "PageUp", pagedown: "PageDown", enter: "Enter", tab: "Tab", space: "Space" };
    const fmtBind = (b) => b.split(" ").map(p => {
      if (p === "Mod") return KB_MOD_KEY;
      return p.replace(/^Mod\+/, KB_MOD_KEY + "+").split("+")
        .map(s => KEY_PRETTY[s.toLowerCase()] || (s.length === 1 ? s.toUpperCase() : s)).join("+");
    }).join(" ");
    function renderKeybinds() {
      const box = q("#setKeybinds");
      box.innerHTML = KEY_COMMANDS.map(c => {
        const cur = effBind(c);
        const cap = kbCapture === c.id;
        const off = !cur && typeof kbCustom[c.id] === "string";
        const keysHtml = cap ? '<kbd style="color:#7ab8ff;">按下新组合键…</kbd>'
          : (cur ? fmtBind(cur).split(" ").map(p => "<kbd>" + esc(p) + "</kbd>").join("")
                 : (off ? fmtBind(c.def).split(" ").map(p => "<kbd>" + esc(p) + "</kbd>").join("")
                    : '<span style="color:#777;font-size:11px;">未设置</span>'));
        return '<div class="kb-row' + (cap ? " capturing" : "") + (off ? " kb-off" : "") + '" data-kw="快捷键 ' + esc(c.label) + '">' +
          '<span class="set-label">' + esc(c.label) + (off ? ' <span class="kb-off-tag">已禁用</span>' : '') + '</span>' +
          '<div class="kb-foot"><span class="kb-keys">' + keysHtml + '</span>' +
          '<span class="kb-acts"><button class="kb-btn" data-kb="' + c.id + '">' + (cap ? "取消" : "修改") + '</button>' +
          (cur ? '<button class="kb-btn kb-danger" data-kbclr="' + c.id + '">禁用</button>'
               : (typeof kbCustom[c.id] === "string" ? '<button class="kb-btn" data-kbdef="' + c.id + '">默认</button>' : '')) + '</span></div>' +
        '</div>';
      }).join("");
      box.querySelectorAll("[data-kb]").forEach(b => { b.onclick = () => startKbCapture(b.dataset.kb); });
      box.querySelectorAll("[data-kbclr]").forEach(b => {
        b.onclick = () => { kbCustom[b.dataset.kbclr] = ""; saveKeybinds(); applyKeybinds(); renderKeybinds(); toast("已禁用该快捷键", "ok"); };
      });
      box.querySelectorAll("[data-kbdef]").forEach(b => {
        b.onclick = () => { delete kbCustom[b.dataset.kbdef]; saveKeybinds(); applyKeybinds(); renderKeybinds(); toast("已恢复默认快捷键", "ok"); };
      });
    }
    function stopKbCapture() {
      kbCapture = null;
      document.removeEventListener("keydown", kbCaptureHandler, true);
    }
    function kbCaptureHandler(e) {
      e.preventDefault(); e.stopPropagation();
      if (e.key === "Escape") { stopKbCapture(); renderKeybinds(); return; }
      if (["Control", "Meta", "Alt", "Shift"].includes(e.key)) return;   // 只按了修饰键，继续等待
      const parts = [];
      if (e.ctrlKey || e.metaKey) parts.push("Mod");
      if (e.altKey) parts.push("Alt");
      if (e.shiftKey) parts.push("Shift");
      let k = e.key || "";
      if (k === "+") k = "=";
      if (k === "~") k = "`";
      parts.push(k.toLowerCase());
      const sig = parts.join("+");
      const clash = KEY_COMMANDS.find(c => c.id !== kbCapture && effBind(c) && effBind(c).toLowerCase() === sig.toLowerCase());
      if (clash) { kbCustom[clash.id] = ""; toast("与「" + clash.label + "」冲突，原命令快捷键已禁用", "err"); }
      const target = KEY_COMMANDS.find(c => c.id === kbCapture);
      kbCustom[kbCapture] = sig;
      stopKbCapture(); saveKeybinds(); applyKeybinds(); renderKeybinds();
      toast("「" + target.label + "」已绑定 " + fmtBind(sig), "ok");
    }
    function startKbCapture(id) {
      if (kbCapture === id) { stopKbCapture(); renderKeybinds(); return; }   // 再次点击 = 取消
      if (kbCapture) stopKbCapture();
      kbCapture = id;
      renderKeybinds();
      document.addEventListener("keydown", kbCaptureHandler, true);
    }
    q("#setKbReset").onclick = () => {
      kbCustom = {}; saveKeybinds(); applyKeybinds(); renderKeybinds();
      toast("已恢复默认快捷键", "ok");
    };
    renderKeybinds();
    q("#setSysKeys").innerHTML = SYS_KEYS.map(k => '<div class="set-key"><span>' + k[0] + "</span><kbd>" + k[1] + "</kbd></div>").join("");
    aiMountSettings();   // 挂载 AI 助手接口配置（设置 → AI 助手）
    sysAiEnsure();       // 挂载「系统 AI」分区（设置 → 系统 AI）
    notifyMountSettings(); // 挂载「通知」分区（设置 → 通知）
    cmdGuardMountSettings(host); // 挂载「命令安全」分区（设置 → 命令安全）
    chatMountSettings(host);   // 挂载「对话」分区（设置 → 对话）
    hintsMountSettings(host);  // 挂载「文件说明」分区（设置 → 文件说明）
    playerMountSettings(host);   // 挂载「播放器」分区（播放记录、设置、流量统计）
    watchdogMountSettings(host); // 挂载「界面稳定性」分区（看门狗参数与历史）
    if (typeof gitCredsMountSettings === "function") gitCredsMountSettings(host); // 挂载「Git 认证」分区
  }
  /* ---------- 命令注册表 + 自定义快捷键（设置 → 快捷键 可视化修改，localStorage 持久化） ---------- */
  /* 当前激活的是没有代码编辑器的自定义视图（后台任务等）时，Ctrl+F / F3 / Shift+F3
     交给视图自己的搜索（40_ 的日志内置搜索），别再弹「请先打开一个文件」 */
  function kbViewFind(dir) {
    if (!active || active.cm) return false;
    if (!dir) return typeof rvFindOpen === "function" && runnerViewOpen() ? (rvFindOpen(), true) : false;
    return typeof rvFindStep === "function" && rvFindStep(dir);
  }
  const KEY_COMMANDS = [
    { id: "kb-save",        label: "保存当前文件",       def: "Mod+S",        run: () => { if (active) saveTab(active); } },
    { id: "kb-save-all",    label: "保存全部",           def: "Mod+K S",      run: () => saveAllTabs() },
    { id: "kb-close-all",   label: "关闭所有标签",       def: "Mod+K W",      run: () => closeGroupTabs(curGroup) },
    { id: "kb-close-saved", label: "关闭已保存标签",     def: "Mod+K U",      run: () => closeGroupTabs(curGroup, true) },
    { id: "kb-cmd",         label: "命令面板",           def: "Mod+P",        run: () => quickOpen() },
    { id: "kb-search",      label: "搜索文件内容",       def: "Mod+Shift+F",  run: () => openSearch() },
    { id: "kb-goto",        label: "跳转到行",           def: "Mod+G",        run: () => gotoLine() },
    { id: "kb-gen-commit",  label: "生成提交内容",       def: "Mod+Alt+G",    run: () => gitGenerateCommitMsg() },
    { id: "kb-find",        label: "文件内查找",         def: "Mod+F",        run: () => { if (!kbViewFind(0)) ffOpen(false); } },
    { id: "kb-replace",     label: "文件内替换",         def: "Mod+H",        run: () => { if (active && !active.cm) return; ffOpen(true); } },   // 自定义视图没有替换概念，静默忽略
    { id: "kb-find-next",   label: "查找下一个",         def: "F3",           run: () => { if (!kbViewFind(1)) ffNext(1); } },
    { id: "kb-find-prev",   label: "查找上一个",         def: "Shift+F3",     run: () => { if (!kbViewFind(-1)) ffNext(-1); } },
    { id: "kb-new",         label: "新建文件",           def: "Mod+N",        run: () => newInRoot(false) },
    { id: "kb-close-tab",   label: "关闭标签",           def: "Mod+W",        run: () => { if (active) closeTab(active); } },
    { id: "kb-sidebar",     label: "切换侧边栏",         def: "Mod+B",        run: () => toggleSidebar() },
    { id: "kb-bottom",      label: "切换底部面板",       def: "Mod+J",        run: () => toggleBottom() },
    { id: "kb-back",        label: "后退",               def: "Alt+ArrowLeft",  run: () => navGo(-1) },
    { id: "kb-fwd",         label: "前进",               def: "Alt+ArrowRight", run: () => navGo(1) },
    { id: "kb-split-r",     label: "向右拆分编辑器",     def: "Mod+\\",       run: () => splitEditor(null, "right") },
    { id: "kb-split-d",     label: "向下拆分编辑器",     def: "Alt+\\",       run: () => splitEditor(null, "down") },
    { id: "kb-wrap",        label: "切换自动换行",       def: "Alt+Z",        run: () => toggleWrap() },
    { id: "kb-font-up",     label: "放大字体",           def: "Mod+=",        run: () => chFont(1) },
    { id: "kb-font-down",   label: "缩小字体",           def: "Mod+-",        run: () => chFont(-1) },
    { id: "kb-sel-match",   label: "查找：匹配选定内容", def: "Alt+L",        run: () => ffToggleInSelection() },
    { id: "kb-run",         label: "运行当前文件",       def: "F5",           run: () => runCurrentFile() },
    { id: "kb-run-bg",      label: "后台运行当前文件",   def: "Mod+F5",       run: () => runBackground() },
    { id: "kb-debug",       label: "调试运行当前文件（pdb）", def: "Alt+F5",  run: () => dbgStart() },
    { id: "kb-debug-bp",    label: "切换断点（光标行）", def: "F9",           run: () => dbgToggleBpAtCursor() },
    { id: "kb-md-preview",  label: "Markdown 预览",      def: "Mod+Shift+V",  run: () => mdTogglePreview() },
    { id: "kb-md-split",    label: "Markdown 分屏",      def: "Mod+Shift+M",  run: () => mdSetMode("split") },
    { id: "kb-term-new",    label: "新建终端",           def: "Mod+Shift+`",  run: () => { if (curTerm) selectTerm(curTerm); else termNew(); } },
    { id: "kb-output",      label: "切换输出面板",       def: "Mod+`",        run: () => toggleOutput() },
    { id: "kb-settings",    label: "打开设置",           def: "Mod+,",        run: () => openSettingsTab() },
    { id: "kb-inline-chat", label: "内联对话（编辑器 / 终端）", def: "Mod+I",   run: () => inlineChatDispatch() },
    // 编辑增强（与「编辑」菜单共用同一批函数）
    { id: "kb-toggle-comment", label: "切换行注释",       def: "Mod+Alt+/",              run: () => editToggleComment() },
    { id: "kb-move-up",        label: "向上移动行",       def: "Alt+ArrowUp",            run: () => editMoveLine(-1) },
    { id: "kb-move-down",      label: "向下移动行",       def: "Alt+ArrowDown",          run: () => editMoveLine(1) },
    { id: "kb-dup-line",       label: "复制行",           def: "Mod+Shift+Alt+ArrowDown",run: () => editDuplicateLine() },
    { id: "kb-del-line",       label: "删除行",           def: "Mod+Shift+K",            run: () => editDeleteLine() },
    // 选择与跳转增强（与「选择 / 转到」菜单共用同一批函数）
    { id: "kb-sel-all-occ",    label: "选中所有相同匹配", def: "Mod+Shift+L",            run: () => selAllOccurrences() },
    { id: "kb-jump-bracket",   label: "跳转到匹配括号",   def: "Mod+Shift+\\",            run: () => editJumpToBracket() },
    { id: "kb-doc-start",      label: "跳转到文件开头",   def: "Mod+Home",               run: () => cmCmd("goDocStart") },
    { id: "kb-doc-end",        label: "跳转到文件结尾",   def: "Mod+End",                run: () => cmCmd("goDocEnd") },
  ];
  let kbCustom = (() => {
    try {
      const raw = JSON.parse(localStorage.getItem("ide.keybinds") || "{}");
      const out = {};
      if (raw && typeof raw === "object" && !Array.isArray(raw)) {
        for (const k in raw) if (typeof raw[k] === "string") out[k] = raw[k];   // 空字符串 = 已禁用，也要保留
      }
      return out;
    } catch (_) { return {}; }
  })();
  function saveKeybinds() { localStorage.setItem("ide.keybinds", JSON.stringify(kbCustom)); }
  function effBind(c) { const v = kbCustom[c.id]; return typeof v === "string" ? v : c.def; }   // "" = 已禁用，不再回退默认
  let kbMap = new Map();
  function applyKeybinds() {
    kbMap = new Map();
    for (const c of KEY_COMMANDS) {
      // 统一为分发器的空格分隔格式："Mod+K S" → "mod k s"，"Alt+ArrowLeft" → "alt arrowleft"
      const b = (effBind(c) || "").trim().toLowerCase().replace(/\+/g, " ").replace(/\s+/g, " ");
      if (b && !kbMap.has(b)) kbMap.set(b, c);   // 重复组合时按注册顺序优先
    }
  }
  applyKeybinds();

  // 供「快捷键速查面板」读取真实命令（含用户自定义绑定），不重复维护第二份清单
  window.__ideKeybinds = {
    list: function () {
      return KEY_COMMANDS.map(function (c) {
        return { id: c.id, label: c.label, key: effBind(c), def: c.def,
                 custom: Object.prototype.hasOwnProperty.call(kbCustom, c.id) };
      });
    },
    run: function (id) {
      const c = KEY_COMMANDS.find(function (x) { return x.id === id; });
      if (c) { c.run(); return true; }
      return false;
    }
  };

  applyIdeSettings();   // 启动时应用一次（新开编辑器读取 IDE_SETTINGS 默认值）
  applyActOrder();      // 活动栏图标顺序（设置 → 外观 可修改；插件注册的图标稍后由 20_ 补调）
  // 「跟随系统」：操作系统切换深浅时即时重刷界面主题与代码主题
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onSysTheme = () => { if (IDE_SETTINGS.theme === "system") applyIdeSettings(); };
    if (mq.addEventListener) mq.addEventListener("change", onSysTheme);
    else if (mq.addListener) mq.addListener(onSysTheme);
  }

  /* ---------- 标题栏主题切换图标 ----------
     和「设置 → 外观 → 界面主题」共用同一套保存 / 应用逻辑，避免两处状态不一致。
     点一下在深色 / 浅色间切换；原本「跟随系统」时按当前实际显示取反并固定下来。 */
  function toggleIdeTheme() {
    const next = ideIsLight() ? "dark" : "light";
    IDE_SETTINGS.theme = next;
    saveIdeSettings();
    applyIdeSettings();
    const sel = document.getElementById("setTheme");
    if (sel) sel.value = next;                 // 设置页若已打开，下拉跟着同步
    toast(next === "light" ? "已切换到浅色主题" : "已切换到深色主题", "ok");
  }
  window.ideToggleTheme = toggleIdeTheme;       // 供插件 / 其它模块调用
  const tbThemeBtn = document.getElementById("tbTheme");
  if (tbThemeBtn) tbThemeBtn.addEventListener("click", toggleIdeTheme);

  /* ---------- 键盘快捷键 ---------- */
  let chordK = false;   // Ctrl+K 两段式快捷键（仿 VS Code）
  document.addEventListener("keydown", (e) => {
    const mod = e.ctrlKey || e.metaKey;
    if (e.key === "Escape" && openMenuKey) { e.preventDefault(); closeDrop(); return; }   // Esc 收起下拉/右键菜单
    // 资源管理器聚焦时：F2 重命名 / Delete 删除 / Ctrl+Enter 侧边打开 / Ctrl+C/X/V 文件复制剪切粘贴 / Ctrl+Alt+C 复制路径
    const ae = document.activeElement;
    if (ae && ae.classList && ae.classList.contains("tree-row") && treeSel) {
      const k = (e.key || "").toLowerCase();
      if (e.key === "F2") { e.preventDefault(); ctxTarget = treeSel; ctxAction("rename"); return; }
      if (e.altKey && e.key === "Enter") { e.preventDefault(); ctxTarget = treeSel; ctxAction("props"); return; }
      if (e.key === "Delete") { e.preventDefault(); ctxTarget = treeSel; ctxAction("delete"); return; }
      if (e.key === "Enter" && !mod) { e.preventDefault(); ae.click(); return; }          // 文件=打开，目录=展开/收起
      if (mod && e.key === "Enter") { e.preventDefault(); ctxTarget = treeSel; ctxAction("open-side"); return; }
      if (mod && e.altKey && e.shiftKey && k === "c") { e.preventDefault(); copyText(relPathOf(treeSel.path)); return; }
      if (mod && e.altKey && k === "c") { e.preventDefault(); copyText(treeSel.path); return; }
      if (mod && k === "c" && !treeSel.isDir) { e.preventDefault(); ctxTarget = treeSel; ctxAction("copy"); return; }
      if (mod && k === "x" && !treeSel.isDir) { e.preventDefault(); ctxTarget = treeSel; ctxAction("cut"); return; }
      if (mod && k === "v") { e.preventDefault(); ctxTarget = treeSel; ctxAction("paste"); return; }
    }
    if (chordK) {   // Ctrl+K 两段式的第二段
      chordK = false;
      if (mod || e.altKey) return;
      const ccmd = kbMap.get("mod k " + (e.key || "").toLowerCase());
      if (ccmd) { e.preventDefault(); ccmd.run(); }
      return;
    }
    if (mod && (e.key || "").toLowerCase() === "k") { e.preventDefault(); chordK = true; return; }
    // 通用命令分发（组合键签名 → 设置页可自定义）
    const parts = [];
    if (mod) parts.push("mod");
    if (e.altKey) parts.push("alt");
    if (e.shiftKey) parts.push("shift");
    let kk = e.key || "";
    if (kk === "+") kk = "=";   // Ctrl+= 与 Ctrl++ 视为同一组合
    if (kk === "~") kk = "`";   // Shift+` 在多数键盘布局产生 ~
    parts.push(kk.toLowerCase());
    const cmd = kbMap.get(parts.join(" "));
    if (cmd) { e.preventDefault(); cmd.run(); }
  });

  // 窗口尺寸变化时重新测量所有已打开的编辑器，避免行号/内容错位
  let _resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(_resizeTimer);
    _resizeTimer = setTimeout(() => {
      const w = parseInt($("sidebar").style.width, 10);      // 窗口变窄时收敛已拖动的宽度
      if (w) applySidebarWidth(w, false);
      const ap = $("aiPanel");                               // AI 面板同样在窗口变窄 / 变宽时收敛
      if (ap && ap.classList.contains("open")) applyAiWidth(parseInt(ap.style.width, 10) || AI_DEFAULT_W, false);
      const bp = $("bottomPanel");                           // 窗口变矮时重新夹取底部面板高度
      if (bp && bp.classList.contains("show")) applyBottomHeight(bp.offsetHeight, false);
      refreshAllEditors();
    }, 150);
  });
  // 页面完全加载（字体/CSS 就绪）后再统一重绘一次
  window.addEventListener("load", () => { refreshAllEditors(); });

  window.openSettingsTab = openSettingsTab;

  /* ================================================================
   * 设置 → 文件说明：管理资源管理器文件名后显示的中文说明。
   * 内置基础说明来自 static/special_hints.json（只读，随代码维护）；
   * 此处新增 / 修改的说明保存到数据库（/api/file_hints），同名时覆盖内置说明。
   * ================================================================ */
  function hintsBuildSectionHTML() {
    return '<div class="set-sec" id="sec-hints">' +
      '<h2 data-kw="文件说明 注释 命名 提示 hint 说明 自定义 内置">文件说明</h2>' +
      '<div class="set-desc" data-kw="文件说明 注释 命名 提示 hint 说明 自定义 内置" style="margin-bottom:12px;">' +
        '资源管理器中文件名后显示的灰色说明。内置基础说明来自 <code>static/special_hints.json</code>（只读）；' +
        '此处新增或修改的说明会保存到数据库，同名时覆盖内置说明（留空保存 = 恢复默认）。</div>' +
      '<div class="fh-add" data-kw="文件说明 新增 添加 名称 说明 hint add">' +
        '<input type="text" class="fh-name" id="fhName" placeholder="文件名 / 文件夹名（如 requirements.txt）" autocomplete="off" spellcheck="false">' +
        '<input type="text" class="fh-text" id="fhText" placeholder="说明（如 依赖列表）" autocomplete="off" spellcheck="false">' +
        '<button class="set-btn" id="fhSaveBtn">添加 / 更新</button>' +
      '</div>' +
      '<div class="fh-tip" id="fhTip"></div>' +
      '<div class="fh-toolbar" data-kw="文件说明 筛选 搜索 filter 自定义 内置">' +
        '<div class="fh-seg" id="fhSeg">' +
          '<button type="button" class="fh-seg-btn on" data-view="all">全部</button>' +
          '<button type="button" class="fh-seg-btn" data-view="custom">自定义</button>' +
          '<button type="button" class="fh-seg-btn" data-view="base">内置</button>' +
        '</div>' +
        '<input type="text" id="fhFilter" placeholder="筛选说明…" autocomplete="off" spellcheck="false">' +
        '<span class="fh-count" id="fhCount"></span>' +
      '</div>' +
      '<div class="fh-list" id="fhList"></div>' +
    '</div>';
  }

  function hintsMountSettings(host) {
    const q = (s) => host.querySelector(s);
    const listEl = q("#fhList"), nameEl = q("#fhName"), textEl = q("#fhText"),
          tipEl = q("#fhTip"), countEl = q("#fhCount"), filterEl = q("#fhFilter");
    let tipTimer = null;
    let fhView = "all";                        // 列表视图：all 全部 / custom 仅自定义 / base 仅内置

    const tip = (msg, isErr) => {
      if (!tipEl) return;
      tipEl.textContent = msg || "";
      tipEl.style.color = isErr ? "#f14c4c" : "#7fd88f";
      clearTimeout(tipTimer);
      if (msg) tipTimer = setTimeout(() => { tipEl.textContent = ""; }, 2600);
    };

    // 保存一条说明（hint 为空 = 删除自定义项、恢复内置默认），并同步文件树与该列表
    const doSave = async (name, hint) => {
      name = (name || "").trim();
      hint = (hint == null ? "" : String(hint)).trim();
      if (!name) { tip("请输入文件名 / 文件夹名", true); if (nameEl) nameEl.focus(); return false; }
      try {
        await saveFileHint(name, hint);          // 存数据库 + 合并 + 刷新文件树
        tip(hint ? ("已保存：" + name) : ("已恢复默认：" + name), false);
        renderHintsList();
        toast(hint ? "已保存说明" : "已恢复默认说明", "ok");
        return true;
      } catch (e) {
        tip("保存失败：" + (e.message || e), true);
        toast("保存说明失败：" + (e.message || e), "err");
        return false;
      }
    };

    const doEdit = async (name) => {
      const cur = SPECIAL_NAME_CUSTOM[name] || SPECIAL_NAME_BASE[name] || "";
      const v = await uiPrompt("编辑说明：" + name, cur, "输入说明文字（留空恢复默认）");
      if (v === null) return;                    // 取消
      await doSave(name, v);
    };

    function renderHintsList() {
      if (!listEl) return;
      const kw = ((filterEl && filterEl.value) || "").trim().toLowerCase();
      const names = {};
      if (fhView !== "custom") Object.keys(SPECIAL_NAME_BASE).forEach((n) => { names[n] = 1; });
      if (fhView !== "base") Object.keys(SPECIAL_NAME_CUSTOM).forEach((n) => { names[n] = 1; });
      const rows = Object.keys(names)
        .sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()))
        .filter((n) => {
          if (!kw) return true;
          const h = SPECIAL_NAME_CUSTOM[n] || SPECIAL_NAME_BASE[n] || "";
          return n.toLowerCase().includes(kw) || h.toLowerCase().includes(kw);
        });
      if (countEl) countEl.textContent = rows.length + " 项";
      if (!rows.length) {
        listEl.innerHTML = '<div class="fh-empty">' + (fhView === "custom"
          ? "还没有自定义说明：在上方填写后点「添加 / 更新」，或右键文件 → 编辑说明"
          : "没有匹配的说明") + '</div>';
        return;
      }
      listEl.innerHTML = rows.map((n) => {
        const custom = Object.prototype.hasOwnProperty.call(SPECIAL_NAME_CUSTOM, n);
        const h = custom ? SPECIAL_NAME_CUSTOM[n] : (SPECIAL_NAME_BASE[n] || "");
        return '<div class="set-row fh-row" data-name="' + esc(n) + '" data-kw="' +
            esc((n + " " + h + " 文件说明 说明").toLowerCase()) + '">' +
          '<div class="set-info"><div class="set-label">' + esc(n) +
            '<span class="fh-badge' + (custom ? " on" : "") + '">' + (custom ? "自定义" : "内置") + '</span></div>' +
            '<div class="set-desc">' + esc(h) + '</div></div>' +
          '<div class="fh-acts">' +
            '<button class="set-btn" data-fh="edit">' + (custom ? "编辑" : "覆盖") + '</button>' +
            (custom ? '<button class="set-btn fh-danger" data-fh="del">恢复默认</button>' : "") +
          '</div></div>';
      }).join("");
    }

    if (listEl) listEl.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-fh]"); if (!btn) return;
      const row = btn.closest(".fh-row"); if (!row) return;
      const name = row.dataset.name;
      if (btn.dataset.fh === "edit") doEdit(name);
      else if (btn.dataset.fh === "del") doSave(name, "");
    });

    const saveBtn = q("#fhSaveBtn");
    const submitForm = async () => {
      const ok = await doSave(nameEl ? nameEl.value : "", textEl ? textEl.value : "");
      if (ok) { if (nameEl) nameEl.value = ""; if (textEl) textEl.value = ""; }
    };
    if (saveBtn) saveBtn.onclick = submitForm;
    [nameEl, textEl].forEach((el) => {
      if (el) el.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); submitForm(); } });
    });
    const segEl = q("#fhSeg");
    if (segEl) segEl.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-view]"); if (!btn) return;
      fhView = btn.dataset.view;
      segEl.querySelectorAll("[data-view]").forEach((b) => b.classList.toggle("on", b === btn));
      renderHintsList();
    });
    if (filterEl) filterEl.addEventListener("input", renderHintsList);

    renderHintsList();
    // 极端情况下（设置页比说明数据先就绪）再补拉一次
    if (!Object.keys(SPECIAL_NAME_BASE).length && !Object.keys(SPECIAL_NAME_CUSTOM).length) {
      try { loadSpecialHints().then(renderHintsList); } catch (_) {}
    }
  }

  /* ================================================================
   * 设置 → 界面稳定性：全局看门狗（99_ 全局看门狗_主线程卡顿与点击失效监测_自动恢复.js）
   * 参数保存在 ide.settings（wd* 键），99_ 实时读取、改完即生效；
   * 「卡顿 / 恢复历史」保存在浏览器 localStorage["ide.watchdog.history"]，不污染服务端日志。
   * ================================================================ */
  const WD_KW = "看门狗 界面稳定性 卡顿 卡住 无响应 自动恢复 监测 提示条 历史 记录 watchdog freeze recover";
  function watchdogBuildSectionHTML() {
    return '<div class="set-sec" id="sec-watchdog">' +
      '<h2 data-kw="' + WD_KW + '">界面稳定性</h2>' +
      '<div class="wd-status" id="wdStatus" data-kw="' + WD_KW + '"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 启用 开关 关闭 enabled">' +
        '<div class="set-info"><div class="set-label">启用卡顿监测</div>' +
        '<div class="set-desc">监测主线程卡顿、点击无响应、浮层遮挡与渲染停摆。关闭后停止自动监测、自动恢复与提示条；手动恢复（连按两次 Esc / 下方按钮）仍可用</div></div>' +
        '<input type="checkbox" id="wdEnabled"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 自动恢复 自愈 auto recover">' +
        '<div class="set-info"><div class="set-label">自动恢复响应</div>' +
        '<div class="set-desc">检测到卡顿时自动清理导航锁、拖拽残留、遮挡层并重激活当前标签，不修改文件内容、不刷新页面</div></div>' +
        '<input type="checkbox" id="wdAutoRecover"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 阈值 秒 心跳 判定 freeze sec">' +
        '<div class="set-info"><div class="set-label">卡顿判定阈值（秒）</div>' +
        '<div class="set-desc">主线程心跳间隔超过该秒数即判定为卡顿并触发恢复，范围 1–15，默认 3</div></div>' +
        '<input type="number" min="1" max="15" id="wdFreezeSec"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 自动自愈 遮挡 拖拽 pointer events auto heal">' +
        '<div class="set-info"><div class="set-label">自动清理遮挡与拖拽残留</div>' +
        '<div class="set-desc">每 2 秒自检：让不可见全屏遮罩让出点击、清理鼠标松开后残留的 resizing/dragging 状态、修复容器 pointer-events:none</div></div>' +
        '<input type="checkbox" id="wdAutoHeal"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 版本 更新 刷新 rev version check">' +
        '<div class="set-info"><div class="set-label">检查脚本版本更新</div>' +
        '<div class="set-desc">每 30 秒比对服务端脚本指纹，标签页脚本落后时提示「刷新页面」</div></div>' +
        '<input type="checkbox" id="wdVersionCheck"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 提示条 toast 通知 气泡">' +
        '<div class="set-info"><div class="set-label">显示恢复提示条</div>' +
        '<div class="set-desc">右下角弹出「资源管理器卡住了 X 秒，已自动恢复」等提示与「恢复响应 / 刷新页面」按钮</div></div>' +
        '<input type="checkbox" id="wdToast"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 提示条 停留 时长 秒 toast sec">' +
        '<div class="set-info"><div class="set-label">提示条停留时长（秒）</div>' +
        '<div class="set-desc">0–60；设为 0 表示不自动隐藏，需手动关闭。即时生效</div></div>' +
        '<input type="number" min="0" max="60" id="wdToastSec"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 历史 记录 保存 history">' +
        '<div class="set-info"><div class="set-label">记录卡顿 / 恢复历史</div>' +
        '<div class="set-desc">把卡顿、点击无响应、遮挡自愈与恢复动作记到浏览器本地（最多 100 条），可在下方查看与清空</div></div>' +
        '<input type="checkbox" id="wdHistory"></div>' +
      '<div class="set-row" data-kw="' + WD_KW + ' 立即恢复 手动 按钮 manual recover">' +
        '<div class="set-info"><div class="set-label">手动恢复响应</div>' +
        '<div class="set-desc">立即执行一次强制恢复（等价于连按两次 Esc），用于界面已卡住时</div></div>' +
        '<button class="set-btn" id="wdRecoverBtn">立即恢复</button></div>' +
      '<div class="wd-hd" data-kw="' + WD_KW + ' 历史 记录 查看 清空">' +
        '<span>卡顿 / 恢复历史 <em id="wdHistCount">0 条</em></span>' +
        '<span class="wd-hd-acts"><button class="set-btn" id="wdHistRefresh">刷新</button>' +
        '<button class="set-btn" id="wdHistClear">清空历史</button></span></div>' +
      '<div class="fh-list wd-hist" id="wdHistList"></div>' +
    '</div>';
  }

  function watchdogMountSettings(host) {
    const q = (s) => host.querySelector(s);
    // 本地转义含引号：history 的 detail 可能来自 DOM 描述，需安全放进 data-kw 属性
    const wdEsc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const statusEl = q("#wdStatus"), countEl = q("#wdHistCount"), listEl = q("#wdHistList");
    const CHK = [["#wdEnabled", "wdEnabled"], ["#wdAutoRecover", "wdAutoRecover"],
      ["#wdAutoHeal", "wdAutoHeal"], ["#wdVersionCheck", "wdVersionCheck"],
      ["#wdToast", "wdToast"], ["#wdHistory", "wdHistory"]];
    const NUM = [["#wdFreezeSec", "wdFreezeSec", 1, 15, 3], ["#wdToastSec", "wdToastSec", 0, 60, 8]];
    const KIND_LABEL = {
      freeze: "卡顿", jank: "渲染", blocker: "遮挡", autofix: "自愈",
      recover: "恢复", deadclick: "点击", blocked: "点击", rev: "版本"
    };
    const ALERT_KIND = { freeze: 1, jank: 1, blocker: 1, deadclick: 1, blocked: 1 };

    function syncWDControls() {
      CHK.forEach(([sel, key]) => { const el = q(sel); if (el) el.checked = IDE_SETTINGS[key] !== false; });
      NUM.forEach(([sel, key, lo, hi, def]) => {
        const el = q(sel);
        if (!el) return;
        const n = parseInt(IDE_SETTINGS[key], 10);
        el.value = isNaN(n) ? def : Math.max(lo, Math.min(hi, n));
      });
    }
    wdSyncControls = syncWDControls;
    syncWDControls();

    function wdSave(key, val) {
      IDE_SETTINGS[key] = val;
      saveIdeSettings();     // 99_ 以 localStorage 原文作缓存键，改完即刻生效
    }
    CHK.forEach(([sel, key]) => {
      const el = q(sel);
      if (el) el.addEventListener("change", (e) => wdSave(key, !!e.target.checked));
    });
    NUM.forEach(([sel, key, lo, hi, def]) => {
      const el = q(sel);
      if (el) el.addEventListener("change", (e) => {
        const n = parseInt(e.target.value, 10);
        const v = isNaN(n) ? def : Math.max(lo, Math.min(hi, n));
        e.target.value = v;
        wdSave(key, v);
      });
    });

    function renderStatus() {
      if (!statusEl) return;
      const st = (typeof window.__ideWatchdogStatus === "function") ? window.__ideWatchdogStatus() : null;
      if (!st) { statusEl.textContent = "看门狗模块未加载"; return; }
      const c = st.config || {};
      const on = c.enabled !== false;
      const state = on ? (c.autoRecover !== false ? "监测中 · 自动恢复已开启" : "监测中 · 仅告警") : "已关闭（手动恢复仍可用）";
      statusEl.innerHTML =
        '<span class="wd-dot' + (on ? " on" : "") + '"></span>' +
        '<span class="wd-state">' + wdEsc(state) + '</span>' +
        '<span class="wd-metrics">运行 ' + wdEsc(st.uptimeSec) + ' 秒 · 卡顿 ' + wdEsc(st.freezeCount) +
        ' 次 · 恢复 ' + wdEsc(st.recoverCount) + ' 次 · 最大心跳间隔 ' +
        wdEsc((st.maxGapMs / 1000).toFixed(1)) + ' 秒</span>';
    }
    function fmtTime(ts) {
      try {
        return new Date(ts).toLocaleString("zh-CN", {
          hour12: false, month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit", second: "2-digit"
        });
      } catch (_) { return String(ts || ""); }
    }
    function renderHistory() {
      if (!listEl) return;
      const arr = (typeof window.__ideWatchdogHistory === "function") ? window.__ideWatchdogHistory() : [];
      if (countEl) countEl.textContent = arr.length + " 条";
      if (!arr.length) {
        listEl.innerHTML = '<div class="fh-empty">暂无卡顿 / 恢复记录。界面发生卡顿、点击无响应或自动自愈时会记录在这里。</div>';
        return;
      }
      listEl.innerHTML = arr.slice(0, 100).map((h) => {
        const kind = String(h.kind || "");
        const kindName = KIND_LABEL[kind] || kind || "事件";
        const title = String(h.title || kindName);
        const detail = String(h.detail || "");
        const sec = Number(h.sec) || 0;
        return '<div class="set-row wd-hrow" data-kw="' + wdEsc((title + " " + detail + " " + kindName + " " + WD_KW).toLowerCase()) + '">' +
          '<div class="set-info"><div class="set-label">' + wdEsc(title) +
            '<span class="fh-badge' + (ALERT_KIND[kind] ? " on" : "") + '">' + wdEsc(kindName) + '</span></div>' +
          (detail ? '<div class="set-desc">' + wdEsc(detail) + '</div>' : '') + '</div>' +
          '<div class="wd-hmeta">' + (sec ? '<span class="wd-sec">' + wdEsc(sec) + ' 秒</span>' : '') +
            '<span class="wd-time">' + wdEsc(fmtTime(h.ts)) + '</span></div></div>';
      }).join("");
    }
    renderStatus();
    renderHistory();

    const recBtn = q("#wdRecoverBtn");
    if (recBtn) recBtn.onclick = () => {
      if (typeof window.__ideRecover !== "function") { toast("看门狗模块未加载", "err"); return; }
      try { window.__ideRecover("settings"); } catch (_) {}
      toast("已执行恢复响应", "ok");
      renderStatus(); renderHistory();
    };
    const refreshBtn = q("#wdHistRefresh");
    if (refreshBtn) refreshBtn.onclick = () => { renderStatus(); renderHistory(); };
    const clearBtn = q("#wdHistClear");
    if (clearBtn) clearBtn.onclick = () => {
      if (typeof window.__ideWatchdogClearHistory === "function") window.__ideWatchdogClearHistory();
      renderHistory();
      toast("已清空卡顿 / 恢复历史", "ok");
    };
    window.addEventListener("storage", (e) => {
      if (e.key === "ide.settings") { syncWDControls(); renderStatus(); }
      else if (e.key === "ide.watchdog.history") renderHistory();
    });
    setInterval(() => {
      if (!host.isConnected) return;
      const sec = q("#sec-watchdog");
      if (sec && sec.style.display !== "none") { renderStatus(); renderHistory(); }
    }, 4000);
  }

  /* ================================================================
   * 设置 → 播放器：播放记录 / 播放器设置 / 流量使用统计
   * 播放时长与流量来自服务端 /api/video_play_stats*（与文件预览、后台统计同源）；
   * 最近打开记录与续播位置保存在 localStorage（ide.player.history / positions）。
   * ================================================================ */
  const PV_KW = "播放器 视频 播放记录 播放统计 时长 流量 使用统计 字节 续播 控制条 自动隐藏 设置 player traffic";
  function playerBuildSectionHTML() {
    return '<div class="set-sec" id="sec-player">' +
      '<h2 data-kw="' + PV_KW + '">播放器</h2>' +
      '<div class="pv-stats" id="pvStats" data-kw="' + PV_KW + '"></div>' +

      '<div class="set-row" data-kw="' + PV_KW + ' 控制条 自动隐藏 进度条 按钮">' +
        '<div class="set-info"><div class="set-label">播放中自动隐藏控制条</div>' +
        '<div class="set-desc">播放时鼠标静止后淡出底部进度条与按钮，移动鼠标立即唤回；关闭后控制条始终显示</div></div>' +
        '<input type="checkbox" id="pvAutoHide"></div>' +
      '<div class="set-row" data-kw="' + PV_KW + ' 控制条 隐藏 延迟 秒">' +
        '<div class="set-info"><div class="set-label">控制条隐藏延迟（秒）</div>' +
        '<div class="set-desc">鼠标静止多久后隐藏控制条，范围 1–15，默认 3；指针按住或拖拽进度条期间绝不隐藏</div></div>' +
        '<input type="number" min="1" max="15" id="pvHideSec"></div>' +
      '<div class="set-row" data-kw="' + PV_KW + ' 记住进度 续播 位置">' +
        '<div class="set-info"><div class="set-label">记住播放进度</div>' +
        '<div class="set-desc">再次打开同一视频时从上次暂停处继续播放（距结尾 3% 内视为已看完，从头播放）</div></div>' +
        '<input type="checkbox" id="pvRememberPos"></div>' +

      '<div class="wd-hd" data-kw="' + PV_KW + ' 流量限制 上限 无法播放 配额">' +
        '<span>流量限制 <em>超限后无法播放视频</em></span></div>' +
      '<div class="set-row" data-kw="' + PV_KW + ' 流量限制 启用 上限 无法播放">' +
        '<div class="set-info"><div class="set-label">启用播放流量上限</div>' +
        '<div class="set-desc">达到设定上限后，服务端拒绝音视频流请求，视频将无法播放；关闭或清零流量后恢复</div></div>' +
        '<input type="checkbox" id="pvLimitEnabled"></div>' +
      '<div class="set-row" data-kw="' + PV_KW + ' 流量上限 MB 配额">' +
        '<div class="set-info"><div class="set-label">流量上限（MB）</div>' +
        '<div class="set-desc">允许播放的最大流量，范围 1–1000000 MB，默认 500 MB</div></div>' +
        '<input type="number" min="1" max="1000000" id="pvLimitMB"></div>' +
      '<div class="set-row" data-kw="' + PV_KW + ' 统计范围 今日 累计">' +
        '<div class="set-info"><div class="set-label">统计范围</div>' +
        '<div class="set-desc">「仅今日」按本地日期统计；「累计」从开始统计起的总流量</div></div>' +
        '<select id="pvLimitScope"><option value="today">仅今日流量</option><option value="total">累计总流量</option></select></div>' +
      '<div class="pv-quota" id="pvQuota"></div>' +

      '<div class="wd-hd" data-kw="' + PV_KW + ' 播放记录 清空 刷新">' +
        '<span>播放记录 <em id="pvPlayCount">0 条</em></span>' +
        '<span class="wd-hd-acts"><button class="set-btn" id="pvPlayRefresh">刷新</button>' +
        '<button class="set-btn" id="pvPlayClear">清空记录</button></span></div>' +
      '<div class="fh-list pv-list" id="pvPlayList"></div>' +

      '<div class="wd-hd" data-kw="' + PV_KW + ' 流量使用统计 清零 刷新">' +
        '<span>流量使用统计 <em id="pvTrafficTotal">0 B</em></span>' +
        '<span class="wd-hd-acts"><button class="set-btn" id="pvTrafficRefresh">刷新</button>' +
        '<button class="set-btn" id="pvTrafficClear">清零流量</button></span></div>' +
      '<div class="fh-list pv-list" id="pvTrafficList"></div>' +
    '</div>';
  }

  function playerMountSettings(host) {
    const q = (s) => host.querySelector(s);
    const pvEsc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const fmtDur = (sec) => {
      sec = Math.max(0, Math.floor(+sec || 0));
      const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
      return h ? h + " 小时 " + m + " 分" : m ? m + " 分 " + s + " 秒" : s + " 秒";
    };
    const fmtBytes = (n) => {
      n = Math.max(0, +n || 0);
      if (!n) return "0 B";
      const u = ["B", "KB", "MB", "GB", "TB"];
      let i = 0; while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
      return (i === 0 ? n : n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)) + " " + u[i];
    };
    const fmtTime = (ts) => {
      if (!ts) return "-";
      try { return new Date(ts).toLocaleString("zh-CN", { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }); }
      catch (_) { return "-"; }
    };
    const baseName = (p) => String(p || "").split(/[\\/]/).pop() || String(p || "");
    // 与下载中心共用 mask_title / mask_strict / mask_extra 设置与词库（仅在显示层替换）
    const pvMask = (s) => (typeof dlMaskTitle === "function" ? dlMaskTitle(s) : s);
    const pvEnsureMask = () => {
      if (typeof dlMaskLoadCfg !== "function" || typeof dlEnsureMaskWords !== "function") return Promise.resolve();
      return dlMaskLoadCfg().then(() => dlEnsureMaskWords()).then(() => renderAll());
    };
    window.__idePlayerMaskRefresh = () => { pvEnsureMask(); renderAll(); };

    const statsEl = q("#pvStats"), playCountEl = q("#pvPlayCount"), playListEl = q("#pvPlayList");
    const trafTotalEl = q("#pvTrafficTotal"), trafListEl = q("#pvTrafficList"), quotaEl = q("#pvQuota");
    let playData = {}, trafData = {}, recent = [], quotaStatus = null;

    function syncControls() {
      const a = q("#pvAutoHide"); if (a) a.checked = IDE_SETTINGS.pvAutoHide !== false;
      const b = q("#pvRememberPos"); if (b) b.checked = IDE_SETTINGS.pvRememberPos !== false;
      const n = q("#pvHideSec");
      if (n) { const v = parseInt(IDE_SETTINGS.pvHideSec, 10); n.value = isNaN(v) ? 3 : Math.max(1, Math.min(15, v)); }
    }
    syncControls();
    [["#pvAutoHide", "pvAutoHide"], ["#pvRememberPos", "pvRememberPos"]].forEach(([sel, key]) => {
      const el = q(sel);
      if (el) el.addEventListener("change", (e) => {
        IDE_SETTINGS[key] = !!e.target.checked; saveIdeSettings();
      });
    });
    const hideEl = q("#pvHideSec");
    if (hideEl) hideEl.addEventListener("change", (e) => {
      const v = parseInt(e.target.value, 10);
      e.target.value = isNaN(v) ? 3 : Math.max(1, Math.min(15, v));
      IDE_SETTINGS.pvHideSec = e.target.value; saveIdeSettings();
    });

    function renderStats() {
      if (!statsEl) return;
      const paths = Object.keys(playData);
      const totalSec = paths.reduce((s, p) => s + (+playData[p].seconds || 0), 0);
      const totalPlays = paths.reduce((s, p) => s + (+playData[p].plays || 0), 0);
      const totalBytes = Object.keys(trafData).reduce((s, p) => s + (+trafData[p].bytes || 0), 0);
      const todayBytes = Object.keys(trafData).reduce((s, p) => s + (+trafData[p].todayBytes || 0), 0);
      const cards = [
        ["c-dur", "bi-clock-history", "累计播放时长", fmtDur(totalSec), paths.length + " 个视频"],
        ["c-plays", "bi-play-fill", "累计起播次数", totalPlays + " 次", "服务端统计"],
        ["c-traf", "bi-arrow-down-circle", "累计播放流量", fmtBytes(totalBytes), "按文件内容去重统计"],
        ["c-today", "bi-calendar2-day", "今日播放流量", fmtBytes(todayBytes), "按本地日期统计"],
        ["c-recent", "bi-list-ul", "最近打开", recent.length + " 条", "浏览器本地记录"],
      ];
      statsEl.innerHTML = cards.map(([cls, icon, label, val, sub]) =>
        '<div class="pv-stat ' + cls + '"><i class="bi ' + icon + '"></i>' +
        '<div class="pv-stat-t">' + pvEsc(label) + '</div>' +
        '<div class="pv-stat-v">' + pvEsc(val) + '</div>' +
        '<div class="pv-stat-s">' + pvEsc(sub) + '</div></div>').join("");
      if (trafTotalEl) trafTotalEl.textContent = "累计 " + fmtBytes(totalBytes) + " · 今日 " + fmtBytes(todayBytes);
    }

    function renderPlayList() {
      if (!playListEl) return;
      const paths = Object.keys(playData).sort((a, b) => (+playData[b].lastAt || 0) - (+playData[a].lastAt || 0));
      if (playCountEl) playCountEl.textContent = paths.length + " 条";
      if (!paths.length) {
        playListEl.innerHTML = '<div class="fh-empty">暂无播放记录。打开并播放视频后，累计时长与起播次数会自动记录在这里。</div>';
        return;
      }
      playListEl.innerHTML = paths.map((p) => {
        const it = playData[p] || {};
        const name = pvMask(baseName(p));
        const pathText = pvMask(p);
        const meta = "累计 " + fmtDur(it.seconds) + " · 起播 " + (+it.plays || 0) +
          " 次 · 最近 " + fmtTime(it.lastAt);
        return '<div class="set-row pv-hrow c-play" data-pv-path="' + pvEsc(p) + '" data-kw="' + pvEsc((name + " " + pathText + " " + PV_KW).toLowerCase()) + '">' +
          '<div class="set-info"><div class="set-label" title="' + pvEsc(name) + '">' +
            '<i class="bi bi-film pv-ric"></i><span class="pv-name">' + pvEsc(name) + '</span>' +
            '<span class="fh-badge on">' + (+it.plays || 0) + ' 次</span></div>' +
          '<div class="set-desc pv-meta">' +
            '<span class="pv-path" title="' + pvEsc(pathText) + '">' + pvEsc(pathText) + '</span>' +
            '<span class="pv-meta-tags">' + pvEsc(meta) + '</span></div></div>' +
          '<div class="pv-acts"><button class="set-btn" data-pv-open="' + pvEsc(p) + '" data-pv-name="' + pvEsc(name) + '">打开</button>' +
          '<button class="set-btn" data-pv-reset="' + pvEsc(p) + '">清零</button></div></div>';
      }).join("");
    }

    function renderTrafficList() {
      if (!trafListEl) return;
      const paths = Object.keys(trafData).sort((a, b) => (+trafData[b].bytes || 0) - (+trafData[a].bytes || 0));
      const max = paths.reduce((m, p) => Math.max(m, +trafData[p].bytes || 0), 0) || 1;
      if (!paths.length) {
        trafListEl.innerHTML = '<div class="fh-empty">暂无流量统计。播放音视频后，服务端会按实际传输字节数累计在这里。</div>';
        return;
      }
      trafListEl.innerHTML = paths.map((p) => {
        const it = trafData[p] || {};
        const b = +it.bytes || 0, tb = +it.todayBytes || 0;
        const name = pvMask(baseName(p));
        const pathText = pvMask(p);
        const meta = "今日 " + fmtBytes(tb) + " · 最近 " + fmtTime(it.lastAt);
        return '<div class="set-row pv-hrow c-traf" data-pv-path="' + pvEsc(p) + '" data-kw="' + pvEsc((name + " " + pathText + " " + PV_KW).toLowerCase()) + '">' +
          '<div class="set-info"><div class="set-label" title="' + pvEsc(name) + '">' +
            '<i class="bi bi-arrow-down-circle pv-ric"></i><span class="pv-name">' + pvEsc(name) + '</span>' +
            '<span class="fh-badge">' + pvEsc(fmtBytes(b)) + '</span></div>' +
          '<div class="set-desc pv-meta">' +
            '<span class="pv-path" title="' + pvEsc(pathText) + '">' + pvEsc(pathText) + '</span>' +
            '<span class="pv-meta-tags">' + pvEsc(meta) + '</span></div>' +
          '<div class="pv-bar"><span style="width:' + Math.max(2, Math.round(b / max * 100)) + '%"></span></div></div>' +
          '<div class="pv-acts"><button class="set-btn" data-pv-treset="' + pvEsc(p) + '">清零</button></div></div>';
      }).join("");
    }

    function renderQuota() {
      if (!quotaEl || !quotaStatus) return;
      const c = quotaStatus.config || {}, used = +quotaStatus.usedBytes || 0, limit = +quotaStatus.limitBytes || 1;
      const pct = Math.min(100, Math.round(used / limit * 100));
      const blocked = !!quotaStatus.blocked;
      quotaEl.innerHTML =
        '<div class="pv-quota-hd"><span>' +
          (blocked ? '<span class="pv-quota-badge on">已超限 · 无法播放视频</span>'
                   : (c.enabled ? '<span class="pv-quota-badge">限额生效中</span>' : '<span class="pv-quota-badge off">未启用</span>')) +
          '</span><span class="pv-quota-num">' + pvEsc(fmtBytes(used)) + ' / ' + pvEsc(fmtBytes(limit)) +
          '（' + pct + '%）</span></div>' +
        '<div class="pv-quota-bar' + (blocked ? " blocked" : "") + '"><span style="width:' + pct + '%"></span></div>';
    }
    async function loadQuota() {
      try {
        const r = await fetch("/api/video_play_stats/traffic/settings", { credentials: "same-origin" });
        const d = await r.json();
        if (!r.ok || !d.ok) return;
        quotaStatus = d;
        const c = d.config || {};
        const en = q("#pvLimitEnabled"), mb = q("#pvLimitMB"), sc = q("#pvLimitScope");
        if (en) en.checked = !!c.enabled;
        if (mb && document.activeElement !== mb) mb.value = c.limitMB || 500;
        if (sc) sc.value = c.scope || "today";
        renderQuota();
      } catch (_) {}
    }
    async function saveQuota(patch) {
      try {
        const r = await fetch("/api/video_play_stats/traffic/settings", {
          method: "POST", headers: { "Content-Type": "application/json" },
          credentials: "same-origin", body: JSON.stringify(patch)
        });
        const d = await r.json();
        if (!r.ok || !d.ok) throw new Error(d.error || "HTTP " + r.status);
        quotaStatus = d;
        renderQuota();
        if ("enabled" in patch) toast(cfgEnabledText(d), "ok");
        loadAll();
      } catch (err) { toast("保存流量限制失败：" + (err.message || err), "err"); }
    }
    function cfgEnabledText(d) {
      return d.config && d.config.enabled ? "已启用播放流量上限" : "已关闭播放流量上限";
    }
    const pvLimitEnabled = q("#pvLimitEnabled");
    if (pvLimitEnabled) pvLimitEnabled.addEventListener("change", (e) => saveQuota({ enabled: !!e.target.checked }));
    const pvLimitMB = q("#pvLimitMB");
    if (pvLimitMB) pvLimitMB.addEventListener("change", (e) => {
      const v = Math.max(1, Math.min(1000000, parseInt(e.target.value, 10) || 500));
      e.target.value = v;
      saveQuota({ limitMB: v });
    });
    const pvLimitScope = q("#pvLimitScope");
    if (pvLimitScope) pvLimitScope.addEventListener("change", (e) => saveQuota({ scope: e.target.value }));

    function renderAll() { renderStats(); renderPlayList(); renderTrafficList(); renderQuota(); }

    async function loadAll() {
      recent = (typeof window.__idePlayerHistory === "function") ? window.__idePlayerHistory() : [];
      try {
        const r = await fetch("/api/video_play_stats", { credentials: "same-origin" });
        const d = await r.json();
        if (r.ok && d.ok) playData = d.files || {};
      } catch (_) {}
      try {
        const r = await fetch("/api/video_play_stats/traffic", { credentials: "same-origin" });
        const d = await r.json();
        if (r.ok && d.ok) trafData = d.files || {};
      } catch (_) {}
      renderAll();
      pvEnsureMask();
      loadQuota();
    }
    loadAll();

    function pvShowDetail(path, mode) {
      const ov = document.getElementById("modalOverlay");
      if (!ov) return;
      const pl = playData[path] || {}, tr = trafData[path] || {};
      const name = pvMask(baseName(path)), full = pvMask(path);
      const pos = (typeof window.__idePlayerPosition === "function") ? window.__idePlayerPosition(path) : 0;
      const lastAt = pl.lastAt || tr.lastAt || 0;
      const rows = [
        ["bi-film", "文件名称", name],
        ["bi-folder2", "完整路径", full],
        ["bi-clock-history", "累计播放时长", fmtDur(pl.seconds)],
        ["bi-play-fill", "起播次数", (+pl.plays || 0) + " 次"],
        ["bi-arrow-down-circle", "累计播放流量", fmtBytes(tr.bytes)],
        ["bi-calendar2-day", "今日播放流量", fmtBytes(tr.todayBytes)],
        ["bi-clock", "最近播放时间", fmtTime(lastAt)],
      ];
      if (pos > 0) rows.push(["bi-skip-start", "上次播放位置", fmtDur(pos)]);
      const box = document.createElement("div");
      box.className = "ide-modal wide pv-detail-modal";
      box.innerHTML =
        '<div class="m-title"><i class="bi ' + (mode === "traf" ? "bi-arrow-down-circle" : "bi-film") + '"></i>' +
        '<span>播放详细信息</span>' +
        '<button class="m-tbtn pv-detail-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
        '<div class="m-body"><div class="pv-detail-grid">' +
        rows.map(([icon, label, val]) =>
          '<div class="pv-detail-item"><div class="pv-detail-k"><i class="bi ' + icon + '"></i>' + pvEsc(label) +
          (label === "完整路径"
            ? '<button class="pv-detail-copy" title="复制未打码的真实地址"><i class="bi bi-clipboard"></i> 复制真实地址</button>'
            : '') + '</div>' +
          '<div class="pv-detail-v" title="' + pvEsc(val) + '">' + pvEsc(val) + '</div></div>').join("") +
        '</div></div>' +
        '<div class="m-foot"><button class="m-cancel pv-detail-close">关闭</button>' +
        '<button class="m-extra pv-detail-reset">清零此' + (mode === "traf" ? "流量" : "记录") + '</button>' +
        '<button class="m-ok pv-detail-open">打开视频</button></div>';
      const close = () => {
        document.removeEventListener("keydown", onKey, true);
        ov.removeEventListener("mousedown", onBackdrop);
        box.remove();
        if (!ov.querySelector(".ide-modal")) ov.classList.remove("show");
      };
      const onKey = (e) => { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); } };
      const onBackdrop = (e) => { if (e.target === ov) close(); };
      ov.appendChild(box);
      ov.classList.add("show");
      document.addEventListener("keydown", onKey, true);
      ov.addEventListener("mousedown", onBackdrop);
      box.querySelector(".pv-detail-x").onclick = close;
      box.querySelector(".pv-detail-close").onclick = close;
      box.querySelector(".pv-detail-copy").onclick = () => {
        if (typeof copyText === "function") copyText(path);
        else if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(path).then(() => toast("已复制到剪贴板", "ok"));
      };
      box.querySelector(".pv-detail-open").onclick = () => {
        close();
        if (typeof window.__idePlayerOpen === "function") window.__idePlayerOpen(path, baseName(path));
      };
      box.querySelector(".pv-detail-reset").onclick = async () => {
        const url = mode === "traf" ? "/api/video_play_stats/traffic/reset" : "/api/video_play_stats/reset";
        try {
          const r = await fetch(url, {
            method: "POST", headers: { "Content-Type": "application/json" },
            credentials: "same-origin", body: JSON.stringify({ path: path })
          });
          const d = await r.json();
          if (!r.ok || !d.ok) throw new Error(d.error || "HTTP " + r.status);
          toast("已清零", "ok");
          close(); loadAll();
        } catch (err) { toast("清零失败：" + (err.message || err), "err"); }
      };
    }

    function bindList(listEl, mode) {
      if (!listEl) return;
      listEl.addEventListener("click", async (e) => {
        const btn = e.target.closest("button");
        if (!btn) {
          const row = e.target.closest(".pv-hrow");
          if (row) {
            const p = row.getAttribute("data-pv-path");
            if (p) pvShowDetail(p, mode);
          }
          return;
        }
        const open = btn.getAttribute("data-pv-open");
        if (open != null) {
          if (typeof window.__idePlayerOpen === "function") window.__idePlayerOpen(open, btn.getAttribute("data-pv-name") || "");
          return;
        }
        const reset = btn.getAttribute("data-pv-reset");
        const treset = btn.getAttribute("data-pv-treset");
        if (reset == null && treset == null) return;
        const url = reset == null ? "/api/video_play_stats/traffic/reset" : "/api/video_play_stats/reset";
        const p = reset == null ? treset : reset;
        try {
          const r = await fetch(url, {
            method: "POST", headers: { "Content-Type": "application/json" },
            credentials: "same-origin", body: JSON.stringify(p ? { path: p } : {})
          });
          const d = await r.json();
          if (!r.ok || !d.ok) throw new Error(d.error || "HTTP " + r.status);
          toast("已清零", "ok");
          loadAll();
        } catch (err) { toast("清零失败：" + (err.message || err), "err"); }
      });
    }
    bindList(playListEl, "play"); bindList(trafListEl, "traf");

    const playRefresh = q("#pvPlayRefresh"), trafRefresh = q("#pvTrafficRefresh");
    if (playRefresh) playRefresh.onclick = loadAll;
    if (trafRefresh) trafRefresh.onclick = loadAll;
    const playClear = q("#pvPlayClear");
    if (playClear) playClear.onclick = async () => {
      try {
        const r = await fetch("/api/video_play_stats/reset", {
          method: "POST", headers: { "Content-Type": "application/json" },
          credentials: "same-origin", body: JSON.stringify({})
        });
        const d = await r.json();
        if (!r.ok || !d.ok) throw new Error(d.error || "HTTP " + r.status);
        if (typeof window.__idePlayerHistoryClear === "function") window.__idePlayerHistoryClear();
        if (typeof window.__idePlayerPositionsClear === "function") window.__idePlayerPositionsClear();
        toast("已清空播放记录", "ok");
        loadAll();
      } catch (err) { toast("清空失败：" + (err.message || err), "err"); }
    };
    const trafClear = q("#pvTrafficClear");
    if (trafClear) trafClear.onclick = async () => {
      try {
        const r = await fetch("/api/video_play_stats/traffic/reset", {
          method: "POST", headers: { "Content-Type": "application/json" },
          credentials: "same-origin", body: JSON.stringify({})
        });
        const d = await r.json();
        if (!r.ok || !d.ok) throw new Error(d.error || "HTTP " + r.status);
        toast("已清零流量统计", "ok");
        loadAll();
      } catch (err) { toast("清零失败：" + (err.message || err), "err"); }
    };

    window.addEventListener("storage", (e) => {
      if (e.key === "ide.settings") syncControls();
      else if (e.key === "ide.player.history") loadAll();
    });
    setInterval(() => {
      if (!host.isConnected) return;
      const sec = q("#sec-player");
      if (sec && sec.style.display !== "none") loadAll();
    }, 8000);
  }

