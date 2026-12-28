/* ==================================================================
   命令面板（Ctrl / Cmd + Shift + P）：聚合所有侧栏面板 + 常用命令，键盘直达。
   自包含全局模块，不依赖大 IIFE 闭包。
   ================================================================== */
(function () {
  "use strict";
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
  const $ = id => document.getElementById(id);

  const PANELS = [
    ['explorer', '资源管理器', 'bi-files'], ['search', '搜索', 'bi-search'],
    ['git', '源代码管理', 'bi-git'], ['run', '运行和调试', 'bi-bug'],
    ['runner', '后台任务', 'bi-play-btn'], ['env', '运行环境', 'bi-cpu'],
    ['api', 'API 调试', 'bi-send'], ['cron', '定时任务', 'bi-alarm'],
    ['dbconn', '数据库', 'bi-database'], ['sshconn', 'SSH 连接', 'bi-hdd-network'],
    ['fm', '文件夹管理器', 'bi-folder2-open'], ['v2ray', 'V2Ray 代理', 'bi-shield-shaded'],
    ['tunnel', '内网穿透', 'bi-broadcast-pin'], ['downloads', '下载中心', 'bi-cloud-arrow-down'],
    ['tools', '联网搜索', 'bi-globe2'], ['ext', '扩展', 'bi-puzzle'],
  ];
  const CMDS = [
    { name: '切换浅色 / 深色主题', icon: 'bi-sun', run: () => { const b = $('tbTheme'); if (b) b.click(); } },
    { name: '打开设置', icon: 'bi-gear', run: () => { const b = $('actSettings'); if (b) b.click(); } },
    // refreshTree 在大 IIFE 内，命令面板加载于 16_ 之后拿不到；改为点击资源管理器里的刷新按钮
    { name: '刷新文件树', icon: 'bi-arrow-clockwise', run: () => {
      const b = $('sideRefresh');
      if (b) b.click();
      else if (typeof window.uiAlert === 'function') window.uiAlert('提示', '请先打开资源管理器');
      else window.alert('请先打开资源管理器');
    } },
    { name: '打开命令面板帮助', icon: 'bi-question-circle', run: () => {
      const msg = '输入关键字过滤，↑↓ 选择，Enter 执行，Esc 关闭。';
      if (typeof window.uiAlert === 'function') window.uiAlert('命令面板帮助', msg);
      else window.alert(msg);
    } },
  ];

  /* 图标语义配色：与菜单栏 02_ 里的 MENU_ICON_TONE / 16_ 的 mi-ic-* 保持一致 */
  const ICON_TONE = {
    'bi-files': 'task', 'bi-folder2-open': 'env', 'bi-search': 'param',
    'bi-git': 'run', 'bi-bug': 'debug', 'bi-play-btn': 'task',
    'bi-cpu': 'env', 'bi-send': 'bg', 'bi-alarm': 'clean',
    'bi-database': 'bg', 'bi-hdd-network': 'param', 'bi-shield-shaded': 'run',
    'bi-broadcast-pin': 'bg', 'bi-cloud-arrow-down': 'param',
    'bi-globe2': 'bg', 'bi-puzzle': 'debug',
    'bi-sun': 'env', 'bi-gear': 'muted', 'bi-arrow-clockwise': 'param',
    'bi-question-circle': 'muted', 'bi-terminal': 'bg',
  };
  function iconHtml(icon) {
    const name = icon || 'bi-terminal';
    const tone = ICON_TONE[name];
    return '<i class="bi ' + esc(name) + (tone ? ' mi-ic-' + tone : '') + '"></i>';
  }

  let items = [], active = 0, mask, input, list;
  function build() {
    if (mask) return;
    mask = document.createElement('div');
    mask.className = 'cmdk-mask';
    mask.innerHTML = '<div class="cmdk-panel" role="dialog" aria-modal="true">' +
      '<div class="cmdk-bar"><i class="bi bi-search"></i>' +
      '<input id="cmdkInput" placeholder="输入命令或面板名…" autocomplete="off" spellcheck="false">' +
      '<kbd>Esc</kbd></div><div class="cmdk-list" id="cmdkList"></div>' +
      '<div class="cmdk-foot"><span><kbd>↑</kbd><kbd>↓</kbd> 选择</span><span><kbd>Enter</kbd> 执行</span><span id="cmdkHint"></span></div></div>';
    document.body.appendChild(mask);
    input = $('cmdkInput'); list = $('cmdkList');
    mask.addEventListener('mousedown', e => { if (e.target === mask) close(); });
    input.addEventListener('input', render);
    list.addEventListener('click', e => {
      const it = e.target.closest('.cmdk-item');
      if (it) run(parseInt(it.dataset.idx, 10));
    });
    list.addEventListener('mousemove', e => {
      const it = e.target.closest('.cmdk-item');
      if (!it) return; const i = parseInt(it.dataset.idx, 10);
      if (i === active) return; active = i;
      list.querySelectorAll('.cmdk-item').forEach(x => x.classList.toggle('active', parseInt(x.dataset.idx, 10) === active));
    });
  }
  function allItems() {
    const arr = [];
    PANELS.forEach(p => arr.push({ name: '打开面板：' + p[1], icon: p[2], run: () => { if (typeof window.showPanel === 'function') window.showPanel(p[0]); } }));
    CMDS.forEach(c => arr.push(c));
    return arr;
  }
  function render() {
    const q = input.value.trim().toLowerCase();
    items = allItems().filter(x => !q || x.name.toLowerCase().indexOf(q) !== -1);
    if (active >= items.length) active = 0;
    if (active < 0) active = items.length - 1;
    list.innerHTML = items.length ? items.map((x, i) =>
      '<div class="cmdk-item' + (i === active ? ' active' : '') + '" data-idx="' + i + '">' +
      iconHtml(x.icon) + '<span>' + esc(x.name) + '</span></div>'
    ).join('') : '<div class="cmdk-empty">没有匹配的命令</div>';
    $('cmdkHint').textContent = '共 ' + items.length + ' 项';
    const cur = list.querySelector('.cmdk-item.active');
    if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
  }
  function open() {
    build(); mask.hidden = false; input.value = ''; active = 0; render();
    setTimeout(() => { input.focus(); input.select(); }, 0);
  }
  function close() { if (mask) mask.hidden = true; }
  window.__cmdkOpen = open;     // 供「查看 / 帮助」菜单直接调起
  function run(i) {
    const x = items[i];
    if (x && typeof x.run === 'function') { try { x.run(); } catch (e) { console.error(e); } }
    // 命令若弹出了自定义悬浮框（如「打开命令面板帮助」/ 提示），保留命令面板不自动关闭；
    // 只有执行的是打开面板、切主题等无需继续停留在命令面板的命令时才收起它。
    const ov = $('modalOverlay');
    if (!(ov && ov.classList.contains('show'))) close();
  }

  document.addEventListener('keydown', e => {
    if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'p') {
      e.preventDefault(); open(); return;
    }
    if (!mask || mask.hidden) return;
    // 自定义悬浮框打开时让它独占 Esc / Enter / ↑↓，避免同时操作命令面板
    const ov = $('modalOverlay');
    if (ov && ov.classList.contains('show')) return;
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); active++; render(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); active--; render(); }
    else if (e.key === 'Enter') { e.preventDefault(); run(active); }
  });
})();
