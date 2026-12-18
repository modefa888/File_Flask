        // ========== 文件去重（右侧抽屉，顶栏「文件去重」打开） ==========
        (function () {
            const DEF_W = 820;
            const MAX_GROUPS = 80;          // DOM 上限：只渲染前 N 组，避免大目录把页面撑爆
            const MAX_FILES_PER_GROUP = 60; // 单组最多渲染 N 个文件

            let _built = false;
            let _open = false;
            let _token = '';
            let _rawGroups = [];        // 后端返回的原始分组（按可省空间排序）
            let _groups = [];           // 当前展示顺序（应用大小排序后）
            let _pollTimer = 0;
            let _rootTouched = false;   // 用户手动改过扫描目录后，打开抽屉不再覆盖
            let _allExpanded = false;
            let _sizeSort = 0;          // 0=默认 1=大小降序 -1=大小升序
            let _scanStartedAt = 0;     // 前端自己计时，老后端不回传 elapsed 也能显示
            let _flashTimer = 0;        // 左侧目录加载完后再高亮文件

            function $(id) { return document.getElementById(id); }

            function esc(s) {
                return String(s == null ? '' : s)
                    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
                    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
            }

            function fmtSize(n) {
                n = Number(n) || 0;
                if (n < 1024) return n + ' B';
                if (n < 1048576) return (n / 1024).toFixed(1) + ' KB';
                if (n < 1073741824) return (n / 1048576).toFixed(1) + ' MB';
                return (n / 1073741824).toFixed(2) + ' GB';
            }

            function fmtTime(sec) {
                sec = Number(sec) || 0;
                if (!sec) return '-';
                const d = new Date(sec * 1000);
                return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') +
                    '-' + String(d.getDate()).padStart(2, '0') + ' ' +
                    String(d.getHours()).padStart(2, '0') + ':' +
                    String(d.getMinutes()).padStart(2, '0');
            }

            function _sysRoot() {
                try { return (typeof systemInfo !== 'undefined' && systemInfo.root) || ''; }
                catch (e) { return ''; }
            }

            function _curPath() {
                try { return (typeof currentPath !== 'undefined' && currentPath) || ''; }
                catch (e) { return ''; }
            }

            // 当前打开的文件夹：优先取主页地址栏真实显示的值（currentPath 有时还是上一目录）
            function _openFolderPath() {
                const input = $('pathInput');
                const shown = input && (input.value || '').trim();
                return shown || _curPath() || _sysRoot() || '/';
            }

            async function api(url, opts) {
                opts = opts || {};
                const init = { method: opts.method || 'GET', credentials: 'same-origin', headers: {} };
                if (opts.body !== undefined) {
                    init.headers['Content-Type'] = 'application/json';
                    init.body = JSON.stringify(opts.body);
                }
                const res = await fetch(url, init);
                const text = await res.text();
                let data = {};
                try { data = text ? JSON.parse(text) : {}; }
                catch (e) { data = { raw: text }; }
                if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
                return data;
            }

            function build() {
                if (_built) return;
                _built = true;

                const dr = document.createElement('div');
                dr.id = 'dupDrawer';
                dr.innerHTML = `
                    <div class="dupd-resizer" title="拖动调整宽度（双击复位）"></div>
                    <div class="dupd-head">
                        <span class="dupd-title"><i class="bi bi-files"></i> 文件去重</span>
                        <span class="dupd-sub">按大小分组 + 内容指纹，找出真正相同的文件</span>
                        <span class="dupd-hbtns">
                            <button class="dupd-hbtn" id="dupdRefresh" title="刷新"><i class="bi bi-arrow-clockwise"></i></button>
                            <button class="dupd-hbtn" id="dupdClose" title="关闭"><i class="bi bi-x-lg"></i></button>
                        </span>
                    </div>
                    <div class="dupd-body">
                        <div class="dupd-card dupd-card-pad">
                            <div class="dupd-row dupd-scan-line">
                                <span class="dupd-label">扫描目录</span>
                                <input type="text" class="dupd-input" id="dupdRoot" placeholder="输入绝对路径，默认取当前目录" />
                                <button class="dupd-btn primary" id="dupdStart"><i class="bi bi-search"></i> 开始扫描</button>
                                <button class="dupd-btn" id="dupdCancel" disabled>取消</button>
                            </div>
                            <div class="dupd-row" style="margin-top:8px">
                                <span class="dupd-hint">快捷目录：</span>
                                <button class="dupd-chip" data-dupd-path="system">数据根目录</button>
                                <button class="dupd-chip" data-dupd-path="current">当前目录</button>
                                <span class="dupd-min-group">
                                    <span class="dupd-hint">忽略小于</span>
                                    <input type="number" class="dupd-num" id="dupdMin" value="1" min="1" />
                                    <span class="dupd-hint">字节</span>
                                </span>
                            </div>
                            <div class="dupd-progress" id="dupdProgress">
                                <div class="dupd-bar"><i id="dupdBar"></i></div>
                                <div class="dupd-ptext"><span id="dupdPhase">准备扫描</span><span id="dupdPct">0%</span></div>
                            </div>
                            <div class="dupd-stats" id="dupdStats">
                                <div class="dupd-stat"><span>扫描文件</span><b id="dupdFound">0</b></div>
                                <div class="dupd-stat"><span>已算指纹</span><b id="dupdHashed">0</b></div>
                                <div class="dupd-stat" title="本次扫描复用指纹缓存的文件数（含修改时间变化但首尾抽样一致的文件），首次扫描通常为 0"><span>缓存命中</span><b id="dupdHits">0</b></div>
                                <div class="dupd-stat warn" title="扫描完成后才会统计重复组"><span>重复组</span><b id="dupdGroupsNum">0</b></div>
                                <div class="dupd-stat" title="实时耗时"><span>耗时</span><b id="dupdElapsed">0s</b></div>
                            </div>
                        </div>

                        <div class="dupd-card">
                            <div class="dupd-list-head">
                                <span class="dupd-list-title"><i class="bi bi-columns-gap"></i> 重复文件</span>
                                <span class="dupd-list-actions">
                                    <button class="dupd-btn sm" id="dupdToggleAll" title="展开 / 收起全部可见分组">
                                        <i class="bi bi-chevron-double-down"></i> 全部展开
                                    </button>
                                    <button class="dupd-btn sm" id="dupdSortSize" title="按单文件大小排序：默认 / 降序 / 升序">
                                        <i class="bi bi-sort-down"></i> 大小排序
                                    </button>
                                    <span class="dupd-hint">默认不勾选建议保留项</span>
                                    <button class="dupd-btn danger sm" id="dupdDeleteSel" disabled>
                                        <i class="bi bi-trash"></i> 删除所选 (<span id="dupdSelCount">0</span>)
                                    </button>
                                </span>
                            </div>
                            <div class="dupd-groups" id="dupdResultBox">
                                <div class="dupd-empty"><i class="bi bi-files"></i><p>设置目录后点「开始扫描」，结果会显示在这里</p></div>
                            </div>
                        </div>

                        <div class="dupd-card dupd-card-pad">
                            <div class="dupd-cache">
                                <span><i class="bi bi-database"></i> 指纹缓存：<b id="dupdCacheTotal">-</b> 个文件，<b id="dupdCacheDup">-</b> 组重复</span>
                                <span class="dupd-cache-actions">
                                    <button class="dupd-btn sm" id="dupdClearOld">清理 30 天前</button>
                                    <button class="dupd-btn danger sm" id="dupdClearAll">清空缓存</button>
                                </span>
                            </div>
                            <div class="dupd-hint" style="margin-top:6px">文件被修改后会自动重新计算指纹，无需手动维护。删除的文件进入回收站，可恢复。</div>
                        </div>
                    </div>`;
                document.body.appendChild(dr);

                $('dupdClose').addEventListener('click', close);
                $('dupdRefresh').addEventListener('click', onRefresh);
                $('dupdStart').addEventListener('click', startScan);
                $('dupdCancel').addEventListener('click', cancelScan);
                $('dupdDeleteSel').addEventListener('click', deleteSelected);
                $('dupdToggleAll').addEventListener('click', toggleAllGroups);
                $('dupdSortSize').addEventListener('click', toggleSizeSort);
                $('dupdClearOld').addEventListener('click', function () { clearCache(30); });
                $('dupdClearAll').addEventListener('click', function () { clearCache(0); });

                $('dupdResultBox').addEventListener('click', function (e) {
                    const openBtn = e.target.closest('.dupd-open-pos');
                    if (openBtn) {
                        // 按钮在 <label> 里，必须拦住默认勾选行为
                        e.preventDefault();
                        e.stopPropagation();
                        openInLeft(openBtn.dataset.openPath || '');
                        return;
                    }
                    const head = e.target.closest('.dupd-group-head');
                    if (head) {
                        const box = head.nextElementSibling;
                        if (!box) return;
                        const show = !box.classList.contains('show');
                        box.classList.toggle('show', show);
                        const arrow = head.querySelector('.dupd-arrow');
                        if (arrow) arrow.className = 'bi ' + (show ? 'bi-chevron-down' : 'bi-chevron-right') + ' dupd-arrow';
                        syncToggleAllState();
                        return;
                    }
                    const chk = e.target.closest('.dupd-chk');
                    if (chk && chk.dataset.keep === '1' && chk.checked) {
                        chk.checked = false;
                        showToast('提示', '建议保留项不可删除', 'warning');
                        updateSel();
                        return;
                    }
                    if (chk) updateSel();
                });

                $('dupdRoot').addEventListener('input', function () { _rootTouched = true; });
                dr.querySelectorAll('[data-dupd-path]').forEach(function (chip) {
                    chip.addEventListener('click', function () {
                        const isCurrent = chip.dataset.dupdPath === 'current';
                        const v = isCurrent ? _openFolderPath() : _sysRoot();
                        if (!v) { showToast('提示', '当前没有可用目录，请手动填写', 'warning'); return; }
                        $('dupdRoot').value = v;
                        _rootTouched = !isCurrent;   // 选「当前目录」后仍跟随后续目录切换
                    });
                });

                // 左边缘拖动改宽度，双击复位
                const rz = dr.querySelector('.dupd-resizer');
                let dragging = false, startX = 0, startW = 0;
                rz.addEventListener('mousedown', function (e) {
                    e.preventDefault();
                    dragging = true;
                    startX = e.clientX;
                    startW = dr.getBoundingClientRect().width;
                    dr.classList.add('resizing');
                    document.body.style.userSelect = 'none';
                });
                document.addEventListener('mousemove', function (e) {
                    if (!dragging) return;
                    const w = Math.min(Math.max(420, startW + (startX - e.clientX)), window.innerWidth - 40);
                    dr.style.width = w + 'px';
                });
                document.addEventListener('mouseup', function () {
                    if (!dragging) return;
                    dragging = false;
                    dr.classList.remove('resizing');
                    document.body.style.userSelect = '';
                });
                rz.addEventListener('dblclick', function () { dr.style.width = DEF_W + 'px'; });

                document.addEventListener('keydown', function (e) {
                    // 确认弹窗自己也要处理 Esc，别顺手把抽屉关了
                    if (e.key === 'Escape' && _open && !document.querySelector('.custom-modal-overlay')) close();
                });
            }

            function setBusy(on) {
                $('dupdStart').disabled = !!on;
                $('dupdCancel').disabled = !on;
                $('dupdProgress').classList.toggle('show', !!on);
            }

            function updateToggleAllBtn() {
                const btn = $('dupdToggleAll');
                if (!btn) return;
                btn.innerHTML = '<i class="bi ' +
                    (_allExpanded ? 'bi-chevron-double-up' : 'bi-chevron-double-down') + '"></i> ' +
                    (_allExpanded ? '全部收起' : '全部展开');
            }

            function syncToggleAllState() {
                const boxes = Array.from(boxQuery('.dupd-files'));
                _allExpanded = boxes.length > 0 && boxes.every(function (b) { return b.classList.contains('show'); });
                updateToggleAllBtn();
            }

            function toggleAllGroups() {
                const boxes = Array.from(boxQuery('.dupd-files'));
                if (!boxes.length) return;
                _allExpanded = !_allExpanded;
                boxes.forEach(function (box) {
                    box.classList.toggle('show', _allExpanded);
                    const head = box.previousElementSibling;
                    const arrow = head && head.querySelector('.dupd-arrow');
                    if (arrow) arrow.className = 'bi ' +
                        (_allExpanded ? 'bi-chevron-down' : 'bi-chevron-right') + ' dupd-arrow';
                });
                updateToggleAllBtn();
            }

            function applySort(list) {
                if (!_sizeSort) return list.slice();
                return list.map(function (g, i) { return { g: g, i: i }; })
                    .sort(function (a, b) {
                        return _sizeSort * (b.g.size - a.g.size) || a.i - b.i;
                    })
                    .map(function (x) { return x.g; });
            }

            function updateSortBtn() {
                const btn = $('dupdSortSize');
                if (!btn) return;
                const desc = _sizeSort === 1, asc = _sizeSort === -1;
                btn.innerHTML = '<i class="bi ' +
                    (desc ? 'bi-sort-down' : asc ? 'bi-sort-up' : 'bi-sort-down-alt') + '"></i> ' +
                    (desc ? '大小 ↓' : asc ? '大小 ↑' : '大小排序');
                btn.classList.toggle('active', _sizeSort !== 0);
            }

            function toggleSizeSort() {
                const picked = selectedPaths();
                _sizeSort = _sizeSort === 0 ? 1 : (_sizeSort === 1 ? -1 : 0);
                _groups = applySort(_rawGroups);
                renderGroups();
                const keep = new Set(picked);
                boxQuery('.dupd-chk:not([data-keep="1"])').forEach(function (c) {
                    const g = _groups[Number(c.dataset.g)];
                    const it = g && g.items[Number(c.dataset.i)];
                    c.checked = !!(it && keep.has(it.path));
                });
                updateSel();
            }

            function resetResult(html) {
                _rawGroups = [];
                _groups = [];
                _allExpanded = false;
                $('dupdResultBox').innerHTML = html ||
                    '<div class="dupd-empty"><i class="bi bi-files"></i><p>设置目录后点「开始扫描」，结果会显示在这里</p></div>';
                $('dupdGroupsNum').textContent = '0';
                updateToggleAllBtn();
                updateSortBtn();
                updateSel();
            }

            function startScan() {
                const root = ($('dupdRoot').value || '').trim();
                if (!root) { showToast('提示', '请填写扫描目录', 'warning'); return; }
                const min = Math.max(1, parseInt($('dupdMin').value, 10) || 1);

                clearTimeout(_pollTimer);
                _token = '';
                _scanStartedAt = Date.now();
                setBusy(true);
                $('dupdStats').classList.add('show');
                ['dupdFound', 'dupdHashed', 'dupdHits', 'dupdGroupsNum', 'dupdElapsed'].forEach(function (id) {
                    $(id).textContent = '0';
                });
                $('dupdBar').style.width = '0%';
                $('dupdPct').textContent = '0%';
                $('dupdPhase').textContent = '准备扫描';
                resetResult('<div class="dupd-empty"><i class="bi bi-hourglass-split"></i><p>正在扫描，请稍候…</p></div>');

                api('/api/dup/scan', { method: 'POST', body: { root: root, min_size: min } })
                    .then(function (d) {
                        _token = d.token || '';
                        poll();
                    })
                    .catch(function (e) {
                        setBusy(false);
                        showToast('失败', e.message || '启动扫描失败', 'warning');
                    });
            }

            function cancelScan() {
                if (!_token) return;
                api('/api/dup/cancel', { method: 'POST', body: { token: _token } })
                    .catch(function () { });
            }

            function poll() {
                clearTimeout(_pollTimer);
                if (!_token || !_open) return;
                const token = _token;
                api('/api/dup/progress?token=' + encodeURIComponent(token))
                    .then(function (p) {
                        if (!_open || token !== _token) return;
                        $('dupdPhase').textContent = p.phase || '';
                        $('dupdFound').textContent = p.files_found || 0;
                        $('dupdHashed').textContent = p.files_hashed || 0;
                        $('dupdHits').textContent = p.cache_hits || 0;

                        // 耗时：后端只在完成时写 elapsed，运行中前端自己计时，避免一直 0.0s
                        const backendElapsed = Number(p.elapsed || 0);
                        const liveElapsed = _scanStartedAt ? (Date.now() - _scanStartedAt) / 1000 : backendElapsed;
                        const elapsed = (p.status === 'done' && backendElapsed > 0) ? backendElapsed : liveElapsed;
                        $('dupdElapsed').textContent = elapsed.toFixed(1) + 's';

                        // 重复组只在扫描结束后才有结果，运行中明确提示，别显示成 0 让人误解
                        if (p.status === 'running') $('dupdGroupsNum').textContent = '计算中';

                        const total = Number(p.files_total || 0);
                        const found = Number(p.files_found || 0);
                        const hashed = Number(p.files_hashed || 0);
                        let pct = 1;
                        if (p.status === 'done') pct = 100;
                        else if (total > 0 && hashed) pct = Math.min(99, 10 + Math.round(hashed * 90 / total));
                        else if (found && hashed) pct = Math.min(95, 5 + Math.round(hashed * 85 / found));
                        else if (found) pct = 5;
                        $('dupdBar').style.width = pct + '%';
                        $('dupdPct').textContent = pct + '%';

                        if (p.status === 'done' || p.status === 'cancelled' || p.status === 'failed') {
                            setBusy(false);
                            if (p.status === 'failed') {
                                $('dupdGroupsNum').textContent = '0';
                                showToast('失败', '扫描失败：' + (p.error || '未知错误'), 'warning');
                                _token = '';
                                return;
                            }
                            if (p.status === 'cancelled') {
                                $('dupdGroupsNum').textContent = '0';
                                showToast('提示', '已取消扫描', 'info');
                                _token = '';
                                return;
                            }
                            loadGroups(token);
                            loadCacheStats();
                            return;
                        }
                        _pollTimer = setTimeout(poll, 500);
                    })
                    .catch(function (e) {
                        if (!_open || token !== _token) return;
                        setBusy(false);
                        showToast('失败', e.message || '读取进度失败', 'warning');
                    });
            }

            function loadGroups(token, excludePaths) {
                api('/api/dup/groups?token=' + encodeURIComponent(token))
                    .then(function (d) {
                        const gone = new Set(excludePaths || []);
                        _groups = (d.groups || []).map(function (g) {
                            const items = (g.items || []).filter(function (it) { return !gone.has(it.path); });
                            if (items.length < 2) return null;
                            let keep = 0;
                            items.forEach(function (it, i) {
                                if (it.path.length < items[keep].path.length) keep = i;
                            });
                            return Object.assign({}, g, { items: items, count: items.length, suggest_keep: keep });
                        }).filter(Boolean);
                        _rawGroups = _groups;
                        _groups = applySort(_rawGroups);
                        $('dupdGroupsNum').textContent = _groups.length;
                        renderGroups();
                        if (!_groups.length) showToast('提示', '没有发现重复文件', 'info');
                    })
                    .catch(function (e) { showToast('失败', e.message || '读取结果失败', 'warning'); });
            }

            function renderGroups() {
                const box = $('dupdResultBox');
                if (!_groups.length) {
                    box.innerHTML = '<div class="dupd-empty"><i class="bi bi-check2-circle"></i><p>没有发现内容重复的文件</p></div>';
                    _allExpanded = false;
                    updateToggleAllBtn();
                    updateSortBtn();
                    updateSel();
                    return;
                }
                const totalSaved = _groups.reduce(function (a, g) { return a + g.size * (g.count - 1); }, 0);
                const shown = Math.min(_groups.length, MAX_GROUPS);
                let html = '<div class="dupd-summary">共 <b>' + _groups.length +
                    '</b> 组重复，删除重复副本预计可释放约 <b>' + fmtSize(totalSaved) + '</b>。</div>';

                for (let gi = 0; gi < shown; gi++) {
                    const g = _groups[gi];
                    const waste = g.size * (g.count - 1);
                    html += '<div class="dupd-group">' +
                        '<div class="dupd-group-head">' +
                            '<i class="bi bi-chevron-right dupd-arrow"></i>' +
                            '<span class="dupd-gtitle">' + g.count + ' 个相同文件 · ' + fmtSize(g.size) + ' / 个</span>' +
                            '<span class="dupd-waste">可省 ' + fmtSize(waste) + '</span>' +
                            '<span class="dupd-hash">' + esc((g.hash || '').slice(0, 16)) + '…</span>' +
                        '</div><div class="dupd-files">';
                    const n = Math.min(g.items.length, MAX_FILES_PER_GROUP);
                    for (let i = 0; i < n; i++) {
                        const it = g.items[i];
                        const keep = i === g.suggest_keep;
                        html += '<label class="dupd-file">' +
                            '<input type="checkbox" class="dupd-chk" data-g="' + gi + '" data-i="' + i + '"' +
                            (keep ? ' checked disabled data-keep="1"' : ' checked') + '>' +
                            '<span class="dupd-path" title="' + esc(it.path) + '">' + esc(it.path) + '</span>' +
                            (keep ? '<span class="dupd-keep">建议保留</span>' : '') +
                            '<span class="dupd-file-tail">' +
                                '<span class="dupd-meta">' + fmtTime(it.mtime) + '</span>' +
                                '<button type="button" class="dupd-open-pos" data-open-path="' + esc(it.path) +
                                '" title="在左侧打开该文件所在目录并高亮"><i class="bi bi-folder2-open"></i> 打开位置</button>' +
                            '</span>' +
                        '</label>';
                    }
                    if (g.items.length > n) {
                        html += '<div class="dupd-more">该组还有 ' + (g.items.length - n) + ' 个文件未显示，请缩小扫描范围查看</div>';
                    }
                    html += '</div></div>';
                }
                if (_groups.length > shown) {
                    html += '<div class="dupd-more">结果较多，仅显示前 ' + shown + ' 组；缩小扫描目录可查看其余分组</div>';
                }
                box.innerHTML = html;
                _allExpanded = false;
                updateToggleAllBtn();
                updateSortBtn();
                const first = box.querySelector('.dupd-group-head');
                if (first) first.click(); else syncToggleAllState();
                updateSel();
            }

            function selectedPaths() {
                const out = [];
                boxQuery('.dupd-chk:checked:not([data-keep="1"])').forEach(function (c) {
                    const g = _groups[Number(c.dataset.g)];
                    const it = g && g.items[Number(c.dataset.i)];
                    if (it) out.push(it.path);
                });
                return out;
            }

            function boxQuery(sel) {
                return ($('dupdResultBox') || document).querySelectorAll(sel);
            }

            function _samePath(a, b) {
                const norm = function (p) {
                    return String(p == null ? '' : p).replace(/\\/g, '/')
                        .replace(/\/{2,}/g, '/').replace(/\/+$/, '');
                };
                const x = norm(a), y = norm(b);
                return !!x && (x === y || x.toLowerCase() === y.toLowerCase());
            }

            function _parentDir(path) {
                const p = String(path || '').replace(/\\/g, '/');
                const i = Math.max(p.lastIndexOf('/'), p.lastIndexOf('\\'));
                if (i < 0) return '';
                if (i === 0) return '/';
                // Windows 盘符根 C:/file → C:/
                if (i === 2 && p.charAt(1) === ':') return p.slice(0, i + 1);
                return p.slice(0, i) || '/';
            }

            function _flashDupFile(path) {
                if (!path) return false;
                const nodes = document.querySelectorAll('tr[data-path], .icon-item[data-path], .tree-line[data-path]');
                let el = null;
                for (const n of nodes) {
                    if (_samePath(n.dataset.path, path)) { el = n; break; }
                }
                if (!el) return false;
                try { el.scrollIntoView({ block: 'nearest', behavior: 'auto' }); } catch (e) { }
                el.classList.remove('fav-highlight');
                void el.offsetWidth;   // 强制重排，让动画能重复触发
                el.classList.add('fav-highlight');
                setTimeout(function () { el.classList.remove('fav-highlight'); }, 3000);
                return true;
            }

            function _watchDupFlash(path) {
                clearInterval(_flashTimer);
                const startedItems = (typeof fileItems !== 'undefined') ? fileItems : null;
                const started = Date.now();
                _flashTimer = setInterval(function () {
                    const loading = (typeof _currentFetchController !== 'undefined') && _currentFetchController;
                    const items = (typeof fileItems !== 'undefined') ? fileItems : null;
                    const loaded = !loading && items && items !== startedItems;
                    if (!loaded && Date.now() - started < 12000) return;
                    clearInterval(_flashTimer);
                    if (loaded) _flashDupFile(path);
                }, 200);
            }

            // 在左侧文件管理打开该文件所在目录并高亮；抽屉保持打开
            function openInLeft(path) {
                const dir = _parentDir(path);
                if (!dir) { showToast('提示', '无法解析该文件所在目录', 'warning'); return; }
                if (typeof navigateTo !== 'function') {
                    showToast('提示', '当前页面没有目录导航功能', 'warning');
                    return;
                }
                navigateTo(dir);
                _watchDupFlash(path);
            }

            function updateSel() {
                const n = selectedPaths().length;
                $('dupdSelCount').textContent = n;
                $('dupdDeleteSel').disabled = n === 0;
            }

            async function deleteSelected() {
                const paths = selectedPaths();
                if (!paths.length) return;
                const ok = await showConfirm(
                    '确定删除选中的 ' + paths.length + ' 个文件？<br>文件将进入回收站，可随时恢复。');
                if (!ok) return;
                $('dupdDeleteSel').disabled = true;
                try {
                    await api('/api/delete', { method: 'POST', body: { paths: paths } });
                    await api('/api/dup/cache/remove', { method: 'POST', body: { paths: paths } }).catch(function () { });
                    showToast('成功', '已删除 ' + paths.length + ' 个文件（在回收站可恢复）', 'success');
                    if (_token) loadGroups(_token, paths);
                    loadCacheStats();
                } catch (e) {
                    showToast('失败', e.message || '删除失败', 'warning');
                    updateSel();
                }
            }

            function loadCacheStats() {
                return api('/api/dup/cache/stats')
                    .then(function (d) {
                        const st = d.stats || {};
                        $('dupdCacheTotal').textContent = st.cached_files || 0;
                        $('dupdCacheDup').textContent = st.hashed_groups || 0;
                    })
                    .catch(function () { });
            }

            async function clearCache(days) {
                const msg = days ? '确定清理 ' + days + ' 天前的指纹缓存？' : '确定清空全部指纹缓存？下次扫描会重新计算。';
                const ok = await showConfirm(msg);
                if (!ok) return;
                try {
                    const d = await api('/api/dup/cache/clear', {
                        method: 'POST', body: { older_than_days: days }
                    });
                    showToast('成功', '已清理 ' + (d.removed || 0) + ' 条缓存', 'success');
                    loadCacheStats();
                } catch (e) {
                    showToast('失败', e.message || '清理缓存失败', 'warning');
                }
            }

            function onRefresh() {
                loadCacheStats();
                if (_token) poll();
            }

            function open() {
                build();
                if (window.__dcmpCloseIfOpen) window.__dcmpCloseIfOpen();
                if (window.__verCloseIfOpen) window.__verCloseIfOpen();
                if (window.__upRecCloseIfOpen) window.__upRecCloseIfOpen();
                _open = true;
                $('dupDrawer').classList.add('open');
                const btn = $('dupPanelBtn');
                if (btn) btn.classList.add('active');
                // 默认跟随主页地址栏里真正打开的文件夹；用户手动改过则保留他的输入
                if (!_rootTouched) $('dupdRoot').value = _openFolderPath();
                loadCacheStats();
                if (_token) poll();
            }

            function close() {
                _open = false;
                clearTimeout(_pollTimer);
                const dr = $('dupDrawer');
                if (dr) dr.classList.remove('open');
                const btn = $('dupPanelBtn');
                if (btn) btn.classList.remove('active');
            }

            function toggle() {
                if (_open) close(); else open();
            }

            const btn = $('dupPanelBtn');
            if (btn) btn.addEventListener('click', toggle);

            // 供上传记录抽屉打开时调用，避免两个抽屉叠在一起
            window.__dupCloseIfOpen = function () { if (_open) close(); };
        })();
