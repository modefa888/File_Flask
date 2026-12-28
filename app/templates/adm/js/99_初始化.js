/* 后台管理：侧栏导航构建与初始化。 */
(function () {
    var nav = document.getElementById('admNav');

    /* ---------------- 所有模块：把每个后台功能作为独立卡片集中展示 ----------------
     * 分组与侧栏一致（复用下方 GROUPS）；点卡片即 ADM.render 跳转。
     * 注册在最前，导航与「功能搜索」会自动收录它。 */

    /* 模块卡片图标语义配色：按功能指定色调，未列出的模块回退到所属分组色调 */
    var AM_TONE = {
        overview: 'blue', videoplay: 'rose', allmodules: 'indigo', logs: 'slate', history: 'violet',
        users: 'green', register: 'teal', permissions: 'green', tokens: 'amber',
        shares: 'indigo', hints: 'sky', pages: 'indigo', collablogs: 'teal',
        cron: 'amber', runner: 'orange', notify: 'rose', webhooks: 'amber',
        db: 'teal', ssh: 'slate', v2ray: 'green', downloads: 'sky',
        aiusage: 'rose', aimodels: 'violet', websearch: 'cyan',
        workbuddy: 'orange', traecn: 'amber', codearts: 'sky',
        http: 'cyan', apis: 'violet', icons: 'indigo',
        plugins: 'violet', datasource: 'cyan', config: 'slate', update: 'green'
    };
    var AM_GROUP_TONE = {
        g_overview: 'blue', g_access: 'green', g_content: 'indigo', g_task: 'amber',
        g_conn: 'teal', g_ai: 'rose', g_points: 'orange', g_dev: 'violet', g_sys: 'slate'
    };

    ADM.modules.push({
        id: 'allmodules',
        name: '所有模块',
        subtitle: '全部后台功能一览，点击卡片快速打开',
        icon: 'bi-grid-1x2',
        async load(el) {
            el.innerHTML = '<div class="adm-section">' +
                ADM.sectionHead('bi-grid-1x2', '模块总览',
                    '<span class="adm-hint">共 ' + ADM.modules.length + ' 个功能 · ' + GROUPS.length + ' 个分类</span>') +
                '<div class="am-search"><i class="bi bi-search"></i>' +
                '<input id="amQ" type="text" placeholder="搜索模块名称或说明…" autocomplete="off" spellcheck="false">' +
                '</div></div><div id="amResult"></div>';
            var box = el.querySelector('#amResult');

            function renderResults(q) {
                var kw = String(q || '').trim().toLowerCase(), total = 0, html = '';
                GROUPS.forEach(function (g) {
                    var cards = '', count = 0;
                    g.ids.forEach(function (id) {
                        var m = ADM.modules.find(function (x) { return x.id === id; });
                        if (!m) return;
                        var hay = (m.name + ' ' + (m.subtitle || '') + ' ' + m.id).toLowerCase();
                        if (kw && hay.indexOf(kw) === -1) return;
                        count++; total++;
                        var tone = AM_TONE[m.id] || AM_GROUP_TONE[g.id] || 'blue';
                        cards += '<div class="am-card" data-id="' + ADM.esc(m.id) + '" role="button" tabindex="0">' +
                            '<div class="am-ic am-t-' + tone + '"><i class="bi ' + ADM.esc(m.icon || 'bi-grid') + '"></i></div>' +
                            '<div class="am-body"><div class="am-name">' + ADM.esc(m.name) + '</div>' +
                            '<div class="am-sub">' + ADM.esc(m.subtitle || '') + '</div></div>' +
                            '<i class="bi bi-arrow-right am-go"></i></div>';
                    });
                    if (!count) return;
                    html += '<div class="am-group">' +
                        '<div class="am-group-head am-t-' + (AM_GROUP_TONE[g.id] || 'blue') + '"><i class="bi ' + ADM.esc(g.icon) + '"></i>' +
                        '<span>' + ADM.esc(g.name) + '</span>' +
                        '<span class="am-group-count">' + count + ' 项</span></div>' +
                        '<div class="am-grid">' + cards + '</div></div>';
                });
                if (!total) {
                    html = '<div class="adm-card"><div class="adm-hint" style="padding:26px;text-align:center">没有匹配的模块</div></div>';
                }
                box.innerHTML = html;
                box.querySelectorAll('.am-card').forEach(function (c) {
                    var go = function () { ADM.render(c.dataset.id); };
                    c.addEventListener('click', go);
                    c.addEventListener('keydown', function (e) {
                        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
                    });
                });
            }
            el.querySelector('#amQ').addEventListener('input', function () {
                renderResults(this.value);
            });
            renderResults('');
        }
    });

    /* ---------------- 侧栏分组分类 ----------------
     * 把功能相近的模块归到同一组；ids 里没列出的模块会自动落进「其他」组，
     * 以后新增模块不会漏显示。折叠状态记忆在 localStorage。 */
    var GROUPS = [
        { id: 'g_overview', name: '系统总览', icon: 'bi-speedometer2', ids: ['overview', 'videoplay', 'allmodules', 'logs', 'history'] },
        { id: 'g_access', name: '账号与安全', icon: 'bi-shield-check', ids: ['users', 'register', 'permissions', 'tokens'] },
        { id: 'g_content', name: '分享与内容', icon: 'bi-share', ids: ['shares', 'hints', 'pages', 'collablogs'] },
        { id: 'g_task', name: '任务与通知', icon: 'bi-clock-history', ids: ['cron', 'runner', 'notify', 'webhooks'] },
        { id: 'g_conn', name: '连接与网络', icon: 'bi-hdd-network', ids: ['db', 'ssh', 'v2ray', 'downloads'] },
        { id: 'g_ai', name: 'AI 与模型', icon: 'bi-cpu', ids: ['aiusage', 'aimodels', 'websearch'] },
        { id: 'g_points', name: '积分签到', icon: 'bi-coin', ids: ['workbuddy', 'traecn', 'codearts'] },
        { id: 'g_dev', name: '开发者工具', icon: 'bi-code-slash', ids: ['http', 'apis', 'icons'] },
        { id: 'g_sys', name: '系统维护', icon: 'bi-gear', ids: ['plugins', 'datasource', 'config', 'update'] },
    ];
    var GROUP_KEY = 'adm_nav_groups';
    var collapsed = {};
    try { collapsed = JSON.parse(localStorage.getItem(GROUP_KEY) || '{}') || {}; } catch (e) { collapsed = {}; }
    function saveGroups() {
        try { localStorage.setItem(GROUP_KEY, JSON.stringify(collapsed)); } catch (e) { }
    }
    function groupOf(id) {
        for (var i = 0; i < GROUPS.length; i++) {
            if (GROUPS[i].ids.indexOf(id) !== -1) return GROUPS[i];
        }
        return null;
    }
    function isOpen(g) { return collapsed[g.id] !== true; }
    function setOpen(g, open) {
        if (open) delete collapsed[g.id]; else collapsed[g.id] = true;
        saveGroups();
        g._sec.classList.toggle('collapsed', !open);
    }
    function addItem(container, id) {
        var m = ADM.modules.find(function (x) { return x.id === id; });
        if (!m) return;
        var el = document.createElement('div');
        el.className = 'adm-nav-item';
        el.dataset.id = m.id;
        el.innerHTML = '<i class="bi ' + ADM.esc(m.icon || 'bi-grid') + '"></i><span>' + ADM.esc(m.name) + '</span>';
        el.title = m.name;              // 收起后只剩图标，靠悬浮提示识别
        el.addEventListener('click', function () {
            ADM.render(m.id);
            document.querySelector('.adm-shell').classList.remove('mobile-open');
        });
        container.appendChild(el);
    }
    /* 未被上面显式归类的模块统一放进「其他」，避免新增模块后漏显示 */
    var grouped = {};
    GROUPS.forEach(function (g) { g.ids.forEach(function (id) { grouped[id] = 1; }); });
    var rest = ADM.modules.filter(function (m) { return !grouped[m.id]; }).map(function (m) { return m.id; });
    if (rest.length) GROUPS.push({ id: 'g_other', name: '其他', icon: 'bi-three-dots', ids: rest });

    GROUPS.forEach(function (g) {
        var sec = document.createElement('div');
        sec.className = 'adm-nav-group';
        sec.dataset.group = g.id;
        var head = document.createElement('div');
        head.className = 'adm-nav-group-head';
        head.title = g.name + '（点击折叠 / 展开）';
        head.innerHTML = '<i class="bi ' + ADM.esc(g.icon) + '"></i><span>' + ADM.esc(g.name) +
            '</span><i class="bi bi-chevron-down adm-ng-arrow"></i>';
        var body = document.createElement('div');
        body.className = 'adm-nav-group-body';
        g.ids.forEach(function (id) { addItem(body, id); });
        sec.appendChild(head);
        sec.appendChild(body);
        nav.appendChild(sec);
        g._sec = sec;
        head.addEventListener('click', function () { setOpen(g, !isOpen(g)); });
        setOpen(g, isOpen(g));          // 应用记忆的折叠状态
    });

    /* 跳转到某模块时自动展开其所在分组，保证当前项可见（搜索 / hash 直达也生效） */
    var _render = ADM.render;
    ADM.render = function (id) {
        var ret = _render.apply(ADM, arguments);
        var g = groupOf(id);
        if (g && !isOpen(g)) setOpen(g, true);
        var cur = nav.querySelector('.adm-nav-item.active');
        if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
        return ret;
    };

    document.getElementById('admRefresh').addEventListener('click', function () {
        ADM.reload();
    });

    /* ---------------- 侧栏收起 / 展开 ----------------
     * 桌面端：点侧栏内的切换按钮把侧栏收成图标条，状态记忆在 localStorage；
     * 窄屏：改用顶部汉堡按钮唤出抽屉，折叠态在窄屏不生效。
     * 折叠标记挂在 <html> 上（同主题），可在首屏脚本里提前恢复、避免刷新时闪一下。 */
    var shell = document.querySelector('.adm-shell');
    var sideToggle = document.getElementById('admSideToggle');
    var root = document.documentElement;
    var SIDE_KEY = 'adm_side_collapsed';

    function isWide() { return window.innerWidth > 900; }
    function isCollapsed() { return root.classList.contains('adm-side-collapsed'); }
    function sidePref() {
        try { return localStorage.getItem(SIDE_KEY) === '1'; } catch (e) { return false; }
    }
    function paintSideToggle(collapsed) {
        if (!sideToggle) return;
        var ic = sideToggle.querySelector('i');
        if (ic) ic.className = 'bi ' + (collapsed ? 'bi-chevron-bar-right' : 'bi-chevron-bar-left');
        sideToggle.title = collapsed ? '展开侧栏' : '收起侧栏';
    }
    /* force 省略时按「上次状态 + 当前宽度」计算 */
    function applyCollapsed(force) {
        var on = (force === undefined ? sidePref() : !!force) && isWide();
        root.classList.toggle('adm-side-collapsed', on);
        paintSideToggle(on);
        return on;
    }
    /* 侧栏宽度变化会改变内容区可用宽度：清掉已冻结的列宽并重新测量，
     * 否则展开后表格可能残留横向滚动条、收起后右侧出现无谓空白。
     * 侧栏宽度是瞬时切换的（CSS 里没有 width 过渡，避免主区连续重排导致抖动），
     * 所以下一轮任务里重新测量即可，不需要等过渡结束。 */
    function refitAfterSideChange() {
        try {
            Object.keys(ADM._tables || {}).forEach(function (k) {
                if (ADM._tables[k]) ADM._tables[k].colW = null;
            });
            var serv = ADM._servTables || {};
            document.querySelectorAll('[data-adm-serv]').forEach(function (host) {
                var st = serv[host.dataset.admServ];
                if (!st || !host.querySelector('table')) return;   // 未渲染 / 隐藏：跳过
                st.colW = null;
                ADM._freezeCols(host, st);
                ADM._fitTable(host, st);
            });
            ADM.refitTables(document);
        } catch (e) { /* 重排失败不影响主流程 */ }
    }
    function setCollapsed(on) {
        var was = isCollapsed();
        var now = applyCollapsed(on);
        try { localStorage.setItem(SIDE_KEY, on ? '1' : '0'); } catch (e) { }
        if (now !== was) setTimeout(refitAfterSideChange, 0);
    }
    if (sideToggle) sideToggle.addEventListener('click', function () {
        setCollapsed(!isCollapsed());
    });

    var menuBtn = document.getElementById('admMenuBtn');
    if (menuBtn) menuBtn.addEventListener('click', function () {
        if (isWide()) setCollapsed(!isCollapsed());
        else shell.classList.toggle('mobile-open');
    });

    /* 窄屏抽屉打开时点遮罩关闭：遮罩是 .adm-shell::after 伪元素，事件落到 .adm-shell 上冒泡，
     * 统一在 document 拦截——点在抽屉（.adm-side）或汉堡按钮内不处理（汉堡自身负责 toggle） */
    document.addEventListener('click', function (ev) {
        if (!shell.classList.contains('mobile-open')) return;
        if (ev.target.closest('.adm-side') || ev.target.closest('#admMenuBtn')) return;
        shell.classList.remove('mobile-open');
    });

    /* 首屏状态已由 <head> 脚本恢复；这里把按钮图标对齐到当前状态（窄屏会自动取消折叠） */
    paintSideToggle(applyCollapsed());

    /* 主题切换：浅色 / 深色，选择持久化在 localStorage */
    var themeBtn = document.getElementById('admTheme');
    function currentTheme() {
        return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
    }
    function applyTheme(mode) {
        var light = (mode === 'light');
        if (light) {
            document.documentElement.setAttribute('data-theme', 'light');
        } else {
            document.documentElement.removeAttribute('data-theme');
        }
        var icon = themeBtn ? themeBtn.querySelector('i') : null;
        var text = document.getElementById('admThemeText');
        if (icon) icon.className = 'bi ' + (light ? 'bi-moon-stars' : 'bi-sun');
        if (text) text.textContent = light ? '深色' : '浅色';
        try { localStorage.setItem('adm_theme', mode); } catch (e) { }
    }
    if (themeBtn) themeBtn.addEventListener('click', function () {
        applyTheme(currentTheme() === 'light' ? 'dark' : 'light');
    });
    applyTheme(currentTheme());

    /* 窗口尺寸变化后重新适配表格高度（宽度变化会影响列宽 / 横向滚动条） */
    var resizeTimer = null;
    window.addEventListener('resize', function () {
        applyCollapsed();                       // 跨过 900px 断点时同步折叠态
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(function () { ADM.refitTables(document); }, 120);
    });

    /* 侧栏底部「设置」：默认收起，点一下在按钮上方弹出 桌面端 / IDE / 退出登录 */
    var footMore = document.getElementById('admFootMore');
    var footPop = document.getElementById('admFootPop');
    if (footMore && footPop) {
        function setFootPop(open) {
            footPop.hidden = !open;
            footMore.setAttribute('aria-expanded', open ? 'true' : 'false');
        }
        footMore.addEventListener('click', function (e) {
            e.stopPropagation();
            setFootPop(footPop.hidden);      // 展开 <-> 收起
        });
        document.addEventListener('click', function (e) {
            if (footPop.hidden) return;
            if (!footPop.contains(e.target) && !footMore.contains(e.target)) setFootPop(false);
        });
        document.addEventListener('keydown', function (e) {
            if (e.key === 'Escape' && !footPop.hidden) setFootPop(false);
        });
    }

    /* 初始模块优先级：#hash 直达 > 上次打开的模块（localStorage，刷新自动恢复） > 概览 */
    var initial = (location.hash || '').replace('#', '');
    if (!ADM.modules.some(function (m) { return m.id === initial; })) {
        try { initial = localStorage.getItem('adm_module') || ''; } catch (e) { initial = ''; }
    }
    var exists = ADM.modules.some(function (m) { return m.id === initial; });
    ADM.render(exists ? initial : 'overview');
})();

/* ---------------- 功能搜索（Ctrl / ⌘ + K）----------------
 * 数据源直接用 ADM.modules（本文件在所有模块注册之后加载），
 * 复用 ADM.render(id) 跳转，保证与左侧导航行为一致。 */
(function () {
    var mask = document.getElementById('admSearchMask');
    var input = document.getElementById('admSearchInput');
    var results = document.getElementById('admSearchResults');
    var hint = document.getElementById('admSearchHint');
    var openBtn = document.getElementById('admSearchOpen');
    if (!mask || !input || !results) return;

    var filtered = [];   // 当前结果 [{mod, name, sub}]
    var active = 0;      // 当前高亮序号

    /* 把命中片段包成 <mark>，文本一律先转义，避免 XSS */
    function highlight(text, kws) {
        text = String(text == null ? '' : text);
        var lower = text.toLowerCase(), spans = [];
        (kws || []).forEach(function (k) {
            k = k.toLowerCase();
            if (!k) return;
            var from = 0, i;
            while ((i = lower.indexOf(k, from)) !== -1) {
                spans.push([i, i + k.length]);
                from = i + k.length;
            }
        });
        if (!spans.length) return ADM.esc(text);
        spans.sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
        var merged = [];
        spans.forEach(function (s) {
            var last = merged[merged.length - 1];
            if (last && s[0] <= last[1]) last[1] = Math.max(last[1], s[1]);
            else merged.push(s.slice());
        });
        var html = '', pos = 0;
        merged.forEach(function (s) {
            html += ADM.esc(text.slice(pos, s[0]));
            html += '<mark>' + ADM.esc(text.slice(s[0], s[1])) + '</mark>';
            pos = s[1];
        });
        return html + ADM.esc(text.slice(pos));
    }

    function keywords() {
        return input.value.trim().toLowerCase().split(/\s+/).filter(function (x) { return !!x; });
    }

    function paint() {
        if (!filtered.length) {
            results.innerHTML = '<div class="adm-search-empty">没有匹配的功能</div>';
            hint.textContent = '共 0 个结果';
            return;
        }
        if (active >= filtered.length) active = 0;
        if (active < 0) active = filtered.length - 1;
        var html = '';
        filtered.forEach(function (it, i) {
            var m = it.mod;
            html += '<div class="adm-search-item' + (i === active ? ' active' : '') +
                '" data-idx="' + i + '" data-id="' + ADM.esc(m.id) + '">' +
                '<i class="bi ' + ADM.esc(m.icon || 'bi-grid') + '"></i>' +
                '<div class="as-body">' +
                '<div class="as-name">' + highlight(m.name, _kws) + '</div>' +
                (it.sub ? '<div class="as-sub">' + highlight(it.sub, _kws) + '</div>' : '') +
                '</div>' +
                '<i class="bi bi-arrow-return-right as-go"></i></div>';
        });
        results.innerHTML = html;
        hint.textContent = '共 ' + filtered.length + ' 个结果';
        var cur = results.querySelector('.adm-search-item.active');
        if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest' });
    }

    var _kws = [];
    function search() {
        _kws = keywords();
        filtered = [];
        ADM.modules.forEach(function (m) {
            var name = String(m.name || '');
            var sub = String(m.subtitle || '');
            var hay = (name + ' ' + sub + ' ' + m.id).toLowerCase();
            var ok = _kws.every(function (k) { return hay.indexOf(k) !== -1; });
            if (ok) filtered.push({ mod: m, sub: sub });
        });
        active = 0;
        paint();
    }

    function open() {
        mask.hidden = false;
        input.value = '';
        search();
        setTimeout(function () { input.focus(); input.select(); }, 0);
    }
    function close() { mask.hidden = true; }
    function go(idx) {
        var it = filtered[idx];
        if (!it) return;
        close();
        ADM.render(it.mod.id);
        document.querySelector('.adm-shell').classList.remove('mobile-open');
    }

    if (openBtn) openBtn.addEventListener('click', open);
    input.addEventListener('input', search);
    results.addEventListener('click', function (e) {
        var item = e.target.closest('.adm-search-item');
        if (item) go(parseInt(item.dataset.idx, 10));
    });
    results.addEventListener('mousemove', function (e) {
        var item = e.target.closest('.adm-search-item');
        if (!item) return;
        var idx = parseInt(item.dataset.idx, 10);
        if (idx === active) return;
        active = idx;
        results.querySelectorAll('.adm-search-item').forEach(function (el) {
            el.classList.toggle('active', parseInt(el.dataset.idx, 10) === active);
        });
    });
    mask.addEventListener('mousedown', function (e) { if (e.target === mask) close(); });
    var escEl = mask.querySelector('.adm-search-esc');
    if (escEl) escEl.addEventListener('click', close);

    document.addEventListener('keydown', function (e) {
        var k = e.key.toLowerCase();
        /* Ctrl / ⌘ + K 打开（全局） */
        if ((e.ctrlKey || e.metaKey) && k === 'k') {
            e.preventDefault();
            if (mask.hidden) open(); else close();
            return;
        }
        if (mask.hidden) return;
        if (e.key === 'Escape') { e.preventDefault(); close(); }
        else if (e.key === 'ArrowDown') { e.preventDefault(); active++; paint(); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); active--; paint(); }
        else if (e.key === 'Enter') { e.preventDefault(); go(active); }
    });
})();
