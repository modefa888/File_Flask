/* ==================================================================
   联网搜索侧栏面板：通过服务端（Bing / 360 / SearXNG / Google）搜索关键词，结果可点开。
   自包含模块，只依赖全局 fetch / DOM；放在 16_ 关闭大 IIFE 之后加载。
   对面板注册侧暴露 window.toolsLoad（02_ 的 showPanel 会调用）。
   交互：输入关键词搜索；结果向下滚动到底自动加载下一页（无限滚动）。
   ================================================================== */
(function () {
  "use strict";

  const PAGE_SIZE = 10;                 // 与后端 max_results 上限一致
  const SCROLL_TRIGGER = 80;            // 距底部多少像素触发加载更多
  const $ = (id) => document.getElementById(id);
  function esc(s) { return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
  function toast(msg, type) {
    // 大 IIFE 在 16_ 处已关闭，闭包内的 toast() 拿不到；直接操作同一个 #toast 节点，
    // 与 00_preamble.js 里的 toast() 行为保持一致（类名 ide-toast show <type>）。
    type = type || '';
    const t = $('toast');
    if (!t) { console.log('[websearch]', msg); return; }
    t.textContent = msg;
    t.className = 'ide-toast show ' + type;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => { t.className = 'ide-toast ' + type; }, 2200);
  }
  async function api(path) {
    const r = await fetch(path);
    let d = {};
    try { d = await r.json(); } catch (e) { d = {}; }
    if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
    if (d.error) throw new Error(d.error);
    return d;
  }
  function hostOf(href) {
    try { return new URL(href).hostname.replace(/^www\./, ''); } catch (e) { return ''; }
  }
  function markKeyword(text, kw) {
    // 仅转义后做关键字高亮，kw 经过 esc 处理，无注入风险
    const safe = esc(text);
    const k = esc(kw || '').trim();
    if (!k) return safe;
    try {
      return safe.replace(new RegExp('(' + k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + ')', 'ig'), '<mark>$1</mark>');
    } catch (e) { return safe; }
  }

  const ENGINE_KEY = 'ide.websearch.engine';
  const VALID_ENGINES = ['auto', 'bing', '360', 'searxng', 'google'];
  // 本机是否显式选过引擎：没选过就用后台「联网搜索」设置里的默认引擎
  let engineCustom = false;
  let initialEngine = 'auto';
  try {
    const e = localStorage.getItem(ENGINE_KEY);
    if (VALID_ENGINES.indexOf(e) >= 0) { engineCustom = true; initialEngine = e; }
  } catch (err) { }
  let state = {
    query: '', page: 0, hasMore: false, loading: false,
    results: [], seen: null,
    engine: initialEngine
  };
  let disabledEngines = {};
  const ENGINE_BTNS = [
    ['auto', '自动', '自动：优先最快可用的引擎'],
    ['bing', 'Bing', 'Bing 搜索'],
    ['360', '360', '360 搜索'],
    ['searxng', 'SearXNG', '本地 SearXNG 聚合搜索（Bing / 360）'],
    ['google', 'Google', 'Google 搜索（JSON API / 网页搜索爬虫）']
  ];

  // 渲染前向服务端取配置：先确定哪些引擎被后台禁用，避免按钮先显示后消失导致抖动
  async function loadServerConfig() {
    try {
      const d = await api('/api/web_search/config');
      const cfg = d.config || {};
      const es = cfg.engine_settings || {};
      const disabled = {};
      ['bing', '360', 'searxng', 'google'].forEach((id) => {
        const one = es[id];
        if (one && one.enabled === false) disabled[id] = true;
      });
      disabledEngines = disabled;
      const usable = (e) => VALID_ENGINES.indexOf(e) >= 0 && !disabled[e];
      // 本机选的引擎被后台禁用时，回退到后台默认引擎（若也禁用则用自动）
      if (disabled[state.engine]) {
        state.engine = usable(cfg.engine) ? cfg.engine : 'auto';
      } else if (!engineCustom && usable(cfg.engine)) {
        state.engine = cfg.engine;
      }
    } catch (err) { disabledEngines = {}; }
  }

  function render(el) {
    const engineBtns = ENGINE_BTNS.filter((it) => it[0] === 'auto' || !disabledEngines[it[0]])
      .map((it) => '<button type="button" class="ws-engine' + (it[0] === state.engine ? ' active' : '') +
        '" data-engine="' + it[0] + '" title="' + esc(it[2]) + '">' + it[1] + '</button>').join('');
    el.innerHTML =
      '<div class="ws-wrap">' +
        '<div class="ws-head">' +
          '<form class="ws-bar" id="wsForm">' +
            '<div class="ws-field">' +
              '<input class="ws-input" id="webQ" placeholder="输入关键词，回车搜索…" autocomplete="off" spellcheck="false">' +
              '<button type="button" class="ws-clear" id="wsClear" title="清空" hidden><i class="bi bi-x"></i></button>' +
            '</div>' +
            '<button type="submit" class="ws-go" id="webGo"><i class="bi bi-search"></i><span>搜索</span></button>' +
          '</form>' +
          '<div class="ws-engines" id="wsEngines">' +
            '<span class="ws-engines-l"><i class="bi bi-sliders2"></i> 引擎</span>' +
            engineBtns +
          '</div>' +
          '<div class="ws-status" id="wsStatus" hidden></div>' +
        '</div>' +
        '<div class="ws-scroll" id="wsScroll">' +
          '<div class="ws-list" id="webOut"></div>' +
          '<div class="ws-foot" id="wsFoot" hidden></div>' +
        '</div>' +
      '</div>';

    const form = $('wsForm'), input = $('webQ');
    form.onsubmit = (e) => { e.preventDefault(); doSearch(input.value.trim()); };
    $('wsClear').onclick = () => { input.value = ''; $('wsClear').hidden = true; input.focus(); };
    input.oninput = () => { $('wsClear').hidden = !input.value; };

    // 引擎切换：高亮当前选择、持久化；已有结果时用新引擎重新搜索
    function applyEngineUI() {
      $('wsEngines').querySelectorAll('.ws-engine').forEach(b =>
        b.classList.toggle('active', b.dataset.engine === state.engine));
    }
    applyEngineUI();
    $('wsEngines').querySelectorAll('.ws-engine').forEach(b => b.onclick = () => {
      const eng = b.dataset.engine;
      if (eng === state.engine) return;
      state.engine = eng;
      engineCustom = true;
      try { localStorage.setItem(ENGINE_KEY, eng); } catch (err) { }
      applyEngineUI();
      if (state.query) doSearch(state.query);   // 已有结果：按新引擎重新搜
    });

    // 每次 render 都会重建 #wsScroll，所以每次都给这个新元素绑定滚动监听
    // （不能用全局标志跳过，否则重建后的容器没有监听，滚到底不会加载）
    const scroller = $('wsScroll');
    if (scroller) {
      scroller.addEventListener('scroll', () => {
        if (state.loading || !state.query || !state.hasMore) return;
        if (scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - SCROLL_TRIGGER) loadMore();
      }, { passive: true });
    }
    // 重新渲染后恢复已有结果（例如切到别的面板再切回来）
    if (state.query && state.results.length) {
      $('webQ').value = state.query; $('wsClear').hidden = !state.query;
      setStatus('<div class="ws-meta"><i class="bi bi-globe2"></i> 「' + esc(state.query) + '」· 已加载 ' + state.results.length + ' 条结果</div>');
      drawCards(state.results, state.query);
      setFoot();
    }
  }

  function setStatus(html) {
    const s = $('wsStatus');
    if (!html) { s.hidden = true; s.innerHTML = ''; return; }
    s.hidden = false; s.innerHTML = html;
  }
  function setFoot() {
    const f = $('wsFoot');
    if (!state.query || !state.results.length) { f.hidden = true; f.innerHTML = ''; return; }
    f.hidden = false;
    f.onclick = null;
    if (state.loading) {
      f.className = 'ws-foot loading';
      f.innerHTML = '<span class="ws-spin"></span> 正在加载更多…';
    } else if (state.hasMore) {
      f.className = 'ws-foot more';
      f.innerHTML = '<i class="bi bi-arrow-down"></i> 向下滚动加载更多，或点击加载';
      f.onclick = () => loadMore();   // 点击兜底：滚动检测失效时也能手动加载
    } else {
      f.className = 'ws-foot done';
      f.innerHTML = '— 已加载全部 ' + state.results.length + ' 条结果 —';
    }
  }

  function drawCards(results, query) {
    if (!results.length) {
      $('webOut').innerHTML = '<div class="ws-empty"><i class="bi bi-search"></i><p>没有找到相关结果</p><span>换个关键词试试</span></div>';
      return;
    }
    $('webOut').innerHTML = results.map((r, i) => {
      const host = hostOf(r.href);
      // 域名 + 实际命中引擎并排显示：auto 以服务端返回的 engine_used 为准
      const meta = [];
      if (host) meta.push('<span class="ws-host"><i class="bi bi-link-45deg"></i>' + esc(host) + '</span>');
      if (r.__engine) meta.push('<span class="ws-source"><i class="bi bi-globe2"></i>来自 ' + esc(r.__engine) + '</span>');
      return '<a class="ws-card" href="' + esc(r.href) + '" target="_blank" rel="noopener">' +
        '<span class="ws-rank">' + (i + 1) + '</span>' +
        '<span class="ws-card-main">' +
          '<span class="ws-title">' + markKeyword(r.title, query) + '<i class="bi bi-box-arrow-up-right ws-ext"></i></span>' +
          (meta.length ? '<span class="ws-meta-row">' + meta.join('') + '</span>' : '') +
          (r.body ? '<span class="ws-snippet">' + markKeyword(r.body, query) + '</span>' : '') +
        '</span>' +
      '</a>';
    }).join('');
  }

  // 新关键词搜索：重置状态并加载第一页
  async function doSearch(query) {
    if (!query) { toast('请输入关键词', 'err'); return; }
    state.query = query; state.page = 0; state.results = [];
    state.seen = new Set(); state.hasMore = true;
    $('webQ').value = query; $('wsClear').hidden = !query;
    setStatus('<div class="ws-loading"><span class="ws-spin"></span> 正在搜索「' + esc(query) + '」…</div>');
    $('webOut').innerHTML = '';
    setFoot();
    const scroller0 = $('wsScroll'); if (scroller0) scroller0.scrollTop = 0;
    await loadPage(0);
  }

  // 滚动到底加载下一页
  function loadMore() {
    if (state.loading || !state.hasMore) return;
    loadPage(state.page + 1);
  }

  async function loadPage(page) {
    if (state.loading) return;
    state.loading = true;
    setFoot();
    const query = state.query;
    try {
      const d = await api('/api/web_search?query=' + encodeURIComponent(query) +
        '&max_results=' + PAGE_SIZE + '&offset=' + (page * PAGE_SIZE) +
        '&engine=' + encodeURIComponent(state.engine));
      const all = d.results || [];
      const errs = all.filter(r => r.error);
      // auto 显示实际命中引擎；指定引擎失败时也回显该引擎，便于展示“当前引擎不可用”
      const engineUsed = d.engine_used || d.engine || state.engine;
      // 去重：搜索源翻页可能返回重复项（某些源不真正分页），只保留没见过的结果
      let added = 0;
      for (const r of all) {
        if (r.error) continue;
        const key = (r.href || '') + '|' + (r.title || '');
        if (state.seen.has(key)) continue;
        state.seen.add(key);
        r.__engine = engineUsed;   // 跟随结果保存，卡片渲染 / 面板切回都还在
        state.results.push(r);
        added++;
      }
      // 指定引擎禁用/失败/无结果时直接展示后端错误，不再显示“没有找到相关结果”
      if (errs.length && !state.results.length) {
        state.hasMore = false;
        const title = state.engine === 'auto' ? '搜索失败' : '当前引擎不可用';
        $('webOut').innerHTML = '<div class="ws-empty err"><i class="bi bi-exclamation-circle"></i><p>' + title + '</p><span>' + esc(errs[0].error) + '</span></div>';
        setStatus('');
        setFoot();
        return;
      }
      state.page = page;
      // 本页没有新增（全是重复或空）→ 判定没有更多，停止继续加载。
      // 注意：360 每页返回条数不固定（约 7~13），不能用「满 10 条」当还有更多的条件；
      // 只要拿到新结果就允许继续翻，直到某页无新增为止。
      const validCount = all.filter(r => !r.error).length;
      const hadDupes = added < validCount;
      state.hasMore = !hadDupes && added > 0;
      setStatus('<div class="ws-meta"><i class="bi bi-globe2"></i> 「' + esc(query) + '」· 已加载 ' + state.results.length + ' 条结果' +
        (!state.hasMore ? ' · 已全部加载' : '') + '</div>');
      drawCards(state.results, query);
      if (errs.length) toast(errs[0].error, 'warn');
      setFoot();
      // 首屏结果不足以撑满容器时，继续自动补几页，避免出现「明明还能滚却提示到底」
      if (state.hasMore) {
        const sc = $('wsScroll');
        if (sc && sc.scrollHeight <= sc.clientHeight + SCROLL_TRIGGER) {
          setTimeout(loadMore, 120);
        }
      }
    } catch (e) {
      state.hasMore = false;
      setStatus('');
      $('webOut').innerHTML = '<div class="ws-empty err"><i class="bi bi-exclamation-circle"></i><p>搜索失败</p><span>' + esc(e.message) + '</span></div>';
      setFoot();
    } finally {
      state.loading = false;
      setFoot();
    }
  }

  window.toolsLoad = async function () {
    const bodyEl = $('tbBody');
    if (!bodyEl) return;
    bodyEl.innerHTML = '';
    await loadServerConfig();
    render(bodyEl);
  };
})();
