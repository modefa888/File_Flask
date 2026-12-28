// ========== 快捷键速查面板（? 或 Ctrl+/ 唤出；面板数据优先取 IDE 真实命令表） ==========
(function () {
    if (window.__kbPanelReady) return;
    window.__kbPanelReady = true;

    const GROUPS = [
        { name: '文件与标签', test: id => /save|new|close|tab|wrap|font|sel-match/.test(id) },
        { name: '查找与替换', test: id => /find|replace|search/.test(id) },
        { name: '编辑增强', test: id => /comment|move-|dup-line|del-line|sel-all-occ/.test(id) },
        { name: '导航与视图', test: id => /goto|side|bottom|back|fwd|split|output|settings|jump-bracket|doc-start|doc-end/.test(id) },
        { name: '运行与调试', test: id => /run|debug|gen-commit/.test(id) },
        { name: '面板与对话', test: id => /cmd|term|md-|inline-chat/.test(id) },
    ];

    // 非 IDE 页面（文件管理首页 / 后台）没有命令表，给一份真实的静态速查
    const FALLBACK = [
        { id: '?', label: '打开本快捷键面板', key: '?', exec: () => true },
        { id: 'slash', label: '打开本快捷键面板', key: 'Mod+/', exec: () => true },
    ];

    let _built = false;
    let _open = false;
    let _items = [];

    function $(id) { return document.getElementById(id); }

    function esc(s) {
        return String(s == null ? '' : s)
            .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    }

    function isMac() { return /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent || ''); }

    function keyParts(key) {
        const s = String(key || '');
        if (!s) return ['—'];
        // IDE 自定义格式 "Mod+K S" / "Alt+ArrowLeft" → 逐段展示为 kbd 胶囊
        return s.split(/\s+|\+/).filter(Boolean).map(seg => {
            const l = seg.toLowerCase();
            if (l === 'mod') return isMac() ? '⌘' : 'Ctrl';
            if (l === 'shift') return 'Shift';
            if (l === 'alt') return isMac() ? 'Option' : 'Alt';
            const map = { arrowleft: '←', arrowright: '→', arrowup: '↑', arrowdown: '↓',
                enter: 'Enter', escape: 'Esc', delete: 'Del', backspace: '⌫' };
            if (map[l]) return map[l];
            return seg.length === 1 ? seg.toUpperCase() : seg;
        });
    }

    function kbdHtml(key) {
        return '<span class="kbp-key">' + keyParts(key).map(k => '<kbd>' + esc(k) + '</kbd>').join('') + '</span>';
    }

    function collect() {
        const live = window.__ideKeybinds && typeof window.__ideKeybinds.list === 'function'
            ? window.__ideKeybinds.list() : null;
        if (live && live.length) {
            _items = live.map(c => ({
                id: c.id, label: c.label, key: c.key, def: c.def, custom: c.custom,
                executable: typeof window.__ideKeybinds.run === 'function'
            }));
        } else {
            _items = FALLBACK.slice();
        }
        const meta = $('kbpMeta');
        if (meta) {
            meta.textContent = live && live.length
                ? '共 ' + _items.length + ' 项 · 数据来自 IDE 快捷键设置（含自定义绑定）· 点击行可直接执行'
                : '当前页面没有 IDE 命令表，以下为通用快捷键；进入 /ide 可查看完整清单';
        }
        const foot = document.querySelector('#kbPanel .kbp-foot span');
        if (foot) {
            foot.textContent = live && live.length
                ? '点按某行可直接执行对应功能'
                : '进入 /ide 可查看并直接执行完整快捷键清单';
        }
    }

    function groupFor(id) {
        for (const g of GROUPS) if (g.test(id)) return g.name;
        return '其它';
    }

    function render(filter) {
        const q = String(filter || '').trim().toLowerCase();
        const shown = _items.filter(c => !q ||
            c.label.toLowerCase().includes(q) || String(c.key).toLowerCase().includes(q) ||
            groupFor(c.id).toLowerCase().includes(q));
        const box = $('kbpList');
        if (!shown.length) { box.innerHTML = '<div class="kbp-empty">没有匹配的快捷键</div>'; return; }

        const buckets = {};
        shown.forEach(c => { (buckets[groupFor(c.id)] = buckets[groupFor(c.id)] || []).push(c); });
        let html = '';
        GROUPS.map(g => g.name).concat(['其它']).forEach(name => {
            const list = buckets[name];
            if (!list || !list.length) return;
            html += '<div class="kbp-group"><div class="kbp-group-title">' + esc(name) + '</div>';
            list.forEach(c => {
                html += '<div class="kbp-row' + (c.executable ? ' executable' : '') + '" data-kbp-id="' + esc(c.id) + '">' +
                    '<span class="kbp-label">' + esc(c.label) +
                    (c.custom ? '<span class="kbp-custom">已自定义</span>' : '') + '</span>' +
                    kbdHtml(c.key) + '</div>';
            });
            html += '</div>';
        });
        box.innerHTML = html;
        box.querySelectorAll('[data-kbp-id]').forEach(row => {
            row.addEventListener('click', () => run(row.dataset.kbpId));
        });
    }

    function run(id) {
        if (window.__ideKeybinds && typeof window.__ideKeybinds.run === 'function'
            && window.__ideKeybinds.run(id)) {
            close();
        }
    }

    function build() {
        if (_built) return;
        _built = true;

        const fab = document.createElement('button');
        fab.id = 'kbPanelFab';
        fab.type = 'button';
        fab.title = '快捷键速查（? 或 Ctrl+/）';
        fab.innerHTML = '<i class="bi bi-question-lg"></i>';
        document.body.appendChild(fab);

        const mask = document.createElement('div');
        mask.id = 'kbPanelMask';
        mask.innerHTML =
            '<div id="kbPanel" role="dialog" aria-modal="true" aria-label="快捷键速查">' +
            '<div class="kbp-head">' +
            '<span class="kbp-title"><i class="bi bi-command"></i> 快捷键速查</span>' +
            '<span class="kbp-hint">按 ? 或 Ctrl+/ 打开 · Esc 关闭</span>' +
            '<button class="kbp-close" id="kbpClose" title="关闭"><i class="bi bi-x-lg"></i></button>' +
            '</div>' +
            '<div class="kbp-search-wrap"><input class="kbp-search" id="kbpSearch" ' +
            'placeholder="搜索功能名或按键，例如：保存 / Mod+S" autocomplete="off" /></div>' +
            '<div class="kbp-meta" id="kbpMeta"></div>' +
            '<div class="kbp-list" id="kbpList"></div>' +
            '<div class="kbp-foot"><span>点按某行可直接执行对应功能</span>' +
            '<span>在 IDE 的「设置 → 快捷键」中可自定义绑定</span></div>' +
            '</div>';
        document.body.appendChild(mask);

        fab.addEventListener('click', open);
        $('kbpClose').addEventListener('click', close);
        mask.addEventListener('mousedown', e => { if (e.target === mask) close(); });
        $('kbpSearch').addEventListener('input', e => render(e.target.value));
    }

    function open() {
        build();
        collect();
        _open = true;
        $('kbPanelMask').classList.add('open');
        const s = $('kbpSearch');
        s.value = '';
        render('');
        setTimeout(() => { try { s.focus(); } catch (e) { } }, 0);
    }

    function close() {
        if (!_built) return;
        _open = false;
        $('kbPanelMask').classList.remove('open');
    }

    function toggle() { if (_open) close(); else open(); }

    // 全局唤出：?（Shift+/）与 Ctrl/Cmd+/；输入框里只认 Ctrl+/，避免打字误触
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && _open) { e.preventDefault(); close(); return; }
        const mod = e.ctrlKey || e.metaKey;
        if (mod && (e.key === '/' || e.code === 'Slash')) {
            // 若 IDE 命令表占用了 Mod+/ 给别的功能，让面板优先（面板是速查总入口）
            e.preventDefault(); e.stopPropagation(); toggle(); return;
        }
        if (_open) return;
        if (e.key === '?' || (e.shiftKey && e.code === 'Slash')) {
            const t = e.target;
            const tag = t && (t.tagName || '').toLowerCase();
            if (tag === 'input' || tag === 'textarea' || (t && t.isContentEditable)) return;
            e.preventDefault();
            open();
        }
    }, true);

    window.__kbPanelToggle = toggle;
})();
