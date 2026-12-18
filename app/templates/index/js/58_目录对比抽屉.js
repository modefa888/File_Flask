        // ========== 目录对比（右侧抽屉，顶栏「目录对比」打开） ==========
        (function () {
            const DEF_W = 900;
            const MAX_PER_GROUP = 300;      // 每组最多渲染 N 行，避免大目录撑爆 DOM
            const POLL_MS = 600;

            let _built = false;
            let _open = false;
            let _token = '';
            let _timer = 0;
            let _flashTimer = 0;
            let _startedAt = 0;
            let _result = null;
            let _leftTouched = false;
            let _rightTouched = false;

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
                return String(d.getMonth() + 1).padStart(2, '0') + '-' +
                    String(d.getDate()).padStart(2, '0') + ' ' +
                    String(d.getHours()).padStart(2, '0') + ':' +
                    String(d.getMinutes()).padStart(2, '0');
            }

            function _sysRoot() {
                try { return (typeof systemInfo !== 'undefined' && systemInfo.root) || ''; }
                catch (e) { return ''; }
            }

            function _openFolderPath() {
                const input = $('pathInput');
                const shown = input && (input.value || '').trim();
                try { return shown || (typeof currentPath !== 'undefined' && currentPath) || _sysRoot() || '/'; }
                catch (e) { return shown || _sysRoot() || '/'; }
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
                dr.id = 'dcmpDrawer';
                dr.innerHTML = `
                    <div class="dcmp-resizer" title="拖动调整宽度（双击复位）"></div>
                    <div class="dcmp-head">
                        <span class="dcmp-title"><i class="bi bi-file-earmark-diff"></i> 目录对比</span>
                        <span class="dcmp-sub">按相对路径对齐，复用文件指纹快速找差异</span>
                        <span class="dcmp-hbtns">
                            <button class="dcmp-hbtn" id="dcmpExport" title="导出结果为 CSV" disabled><i class="bi bi-download"></i></button>
                            <button class="dcmp-hbtn" id="dcmpRefresh" title="刷新"><i class="bi bi-arrow-clockwise"></i></button>
                            <button class="dcmp-hbtn" id="dcmpClose" title="关闭"><i class="bi bi-x-lg"></i></button>
                        </span>
                    </div>
                    <div class="dcmp-body">
                        <div class="dcmp-card dcmp-card-pad">
                            <div class="dcmp-row dcmp-path-row">
                                <span class="dcmp-label">左目录</span>
                                <input type="text" class="dcmp-input" id="dcmpLeft" placeholder="基准目录（例如原版）" />
                                <button class="dcmp-chip" data-dcmp-side="left" data-dcmp-path="current">当前目录</button>
                                <button class="dcmp-chip" data-dcmp-side="left" data-dcmp-path="system">数据根目录</button>
                            </div>
                            <div class="dcmp-row dcmp-path-row" style="margin-top:7px">
                                <span class="dcmp-label right">右目录</span>
                                <input type="text" class="dcmp-input" id="dcmpRight" placeholder="对比目录（例如副本）" />
                                <button class="dcmp-chip" data-dcmp-side="right" data-dcmp-path="current">当前目录</button>
                                <button class="dcmp-chip" data-dcmp-side="right" data-dcmp-path="system">数据根目录</button>
                            </div>
                            <div class="dcmp-row" style="margin-top:9px">
                                <button class="dcmp-btn primary" id="dcmpStart"><i class="bi bi-arrow-left-right"></i> 开始对比</button>
                                <button class="dcmp-btn" id="dcmpCancel" disabled>取消</button>
                                <span class="dcmp-min-group">
                                    <span class="dcmp-hint">忽略小于</span>
                                    <input type="number" class="dcmp-num" id="dcmpMin" value="0" min="0" />
                                    <span class="dcmp-hint">字节</span>
                                </span>
                            </div>
                            <div class="dcmp-progress" id="dcmpProgress">
                                <div class="dcmp-bar"><i id="dcmpBar"></i></div>
                                <div class="dcmp-ptext"><span id="dcmpPhase">准备对比</span><span id="dcmpPct">0%</span></div>
                            </div>
                            <div class="dcmp-stats">
                                <div class="dcmp-stat blue"><span>左侧文件</span><b id="dcmpFoundL">0</b></div>
                                <div class="dcmp-stat purple"><span>右侧文件</span><b id="dcmpFoundR">0</b></div>
                                <div class="dcmp-stat"><span>已对比</span><b id="dcmpCompared">0</b></div>
                                <div class="dcmp-stat red"><span>内容不同</span><b id="dcmpDiffNum">0</b></div>
                                <div class="dcmp-stat green"><span>内容相同</span><b id="dcmpSameNum">0</b></div>
                                <div class="dcmp-stat" title="复用已缓存内容指纹的次数（含修改时间变化但首尾抽样一致的文件）"><span>缓存命中</span><b id="dcmpHits">0</b></div>
                                <div class="dcmp-stat"><span>耗时</span><b id="dcmpElapsed">0s</b></div>
                            </div>
                        </div>

                        <div class="dcmp-card">
                            <div class="dcmp-list-head">
                                <span class="dcmp-list-title"><i class="bi bi-list-check"></i> 对比结果</span>
                                <span class="dcmp-list-actions">
                                    <button class="dcmp-btn sm" id="dcmpToggleAll" title="展开 / 收起全部分组"><i class="bi bi-chevron-double-down"></i> 全部收起</button>
                                </span>
                            </div>
                            <div id="dcmpGroups">
                                <div class="dcmp-empty">选择左右两个目录后点「开始对比」<br>仅左侧 / 仅右侧 / 内容不同 / 内容相同 一目了然</div>
                            </div>
                        </div>
                    </div>`;
                document.body.appendChild(dr);
                bind();
                initResizer();
            }

            function bind() {
                $('dcmpClose').addEventListener('click', close);
                $('dcmpRefresh').addEventListener('click', function () { if (_token) poll(); });
                $('dcmpExport').addEventListener('click', exportCsv);
                $('dcmpStart').addEventListener('click', start);
                $('dcmpCancel').addEventListener('click', cancel);
                $('dcmpToggleAll').addEventListener('click', toggleAll);
                $('dcmpLeft').addEventListener('input', function () { _leftTouched = true; });
                $('dcmpRight').addEventListener('input', function () { _rightTouched = true; });
                document.querySelectorAll('[data-dcmp-side]').forEach(function (b) {
                    b.addEventListener('click', function () {
                        const side = b.dataset.dcmpSide;
                        const p = b.dataset.dcmpPath === 'current' ? _openFolderPath() : (_sysRoot() || '/');
                        $('dcmp' + (side === 'left' ? 'Left' : 'Right')).value = p;
                        if (side === 'left') _leftTouched = true; else _rightTouched = true;
                    });
                });
            }

            function initResizer() {
                const dr = $('dcmpDrawer');
                const rz = dr.querySelector('.dcmp-resizer');
                let sx = 0, sw = 0;
                rz.addEventListener('pointerdown', function (e) {
                    e.preventDefault();
                    try { rz.setPointerCapture(e.pointerId); } catch (err) { }
                    sx = e.clientX;
                    sw = dr.getBoundingClientRect().width;
                    dr.classList.add('resizing');
                });
                rz.addEventListener('pointermove', function (e) {
                    if (!dr.classList.contains('resizing')) return;
                    const w = Math.min(window.innerWidth * 0.96, Math.max(430, sw + sx - e.clientX));
                    dr.style.width = w + 'px';
                });
                rz.addEventListener('pointerup', function () { dr.classList.remove('resizing'); });
                rz.addEventListener('pointercancel', function () { dr.classList.remove('resizing'); });
                rz.addEventListener('dblclick', function () { dr.style.width = DEF_W + 'px'; });
            }

            function setBusy(busy) {
                $('dcmpStart').disabled = busy;
                $('dcmpCancel').disabled = !busy;
            }

            function updateProgress(d) {
                const total = Number(d.files_total) || 0;
                const done = Number(d.files_compared) || 0;
                const pct = d.status === 'done' ? 100 :
                    (total > 0 ? Math.min(99, Math.round(done * 100 / total)) :
                        (d.status === 'running' ? 4 : 0));
                $('dcmpBar').style.width = pct + '%';
                $('dcmpPct').textContent = pct + '%';
                $('dcmpPhase').textContent = d.phase || '准备对比';
                $('dcmpFoundL').textContent = d.scan_left || 0;
                $('dcmpFoundR').textContent = d.scan_right || 0;
                $('dcmpCompared').textContent = total ? (done + '/' + total) : done;
                $('dcmpHits').textContent = d.cache_hits || 0;
                const elapsed = d.status === 'running' && _startedAt
                    ? Math.max(d.elapsed || 0, (Date.now() - _startedAt) / 1000) : (d.elapsed || 0);
                $('dcmpElapsed').textContent = elapsed ? elapsed.toFixed(1) + 's' : '0s';
                if (d.status === 'done' && d.result) {
                    const c = d.result.counts || {};
                    $('dcmpDiffNum').textContent = c.different || 0;
                    $('dcmpSameNum').textContent = c.same || 0;
                }
            }

            async function start() {
                const left = ($('dcmpLeft').value || '').trim();
                const right = ($('dcmpRight').value || '').trim();
                if (!left || !right) { showToast('提示', '请填写左右两个目录', 'warning'); return; }
                try {
                    const minSize = Math.max(0, parseInt($('dcmpMin').value, 10) || 0);
                    const d = await api('/api/dircompare/scan', {
                        method: 'POST', body: { left: left, right: right, min_size: minSize }
                    });
                    _token = d.token;
                    _result = null;
                    _startedAt = Date.now();
                    $('dcmpGroups').innerHTML = '<div class="dcmp-empty">正在对比，请稍候…</div>';
                    ['dcmpDiffNum', 'dcmpSameNum'].forEach(function (id) { $(id).textContent = '0'; });
                    $('dcmpExport').disabled = true;
                    setBusy(true);
                    poll();
                } catch (e) {
                    showToast('失败', e.message || '启动对比失败', 'warning');
                }
            }

            async function cancel() {
                try {
                    await api('/api/dircompare/cancel', { method: 'POST', body: { token: _token } });
                } catch (e) { }
                setBusy(false);
                poll();
            }

            async function poll() {
                clearTimeout(_timer);
                if (!_token || !_open) return;
                try {
                    const d = await api('/api/dircompare/progress?token=' + encodeURIComponent(_token));
                    updateProgress(d);
                    if (d.status === 'running') {
                        _timer = setTimeout(poll, POLL_MS);
                        return;
                    }
                    setBusy(false);
                    if (d.status === 'done') await loadResult();
                    else if (d.error) showToast('对比失败', d.error, 'warning');
                } catch (e) {
                    setBusy(false);
                }
            }

            async function loadResult() {
                const d = await api('/api/dircompare/result?token=' + encodeURIComponent(_token));
                _result = d.result || null;
                if (!_result) return;
                $('dcmpExport').disabled = false;
                render();
            }

            function fileRow(rel, item, kind) {
                const lf = item.left || null;
                const rf = item.right || null;
                const size = lf ? lf.size : (rf ? rf.size : 0);
                const primary = lf ? lf.path : rf.path;
                let pair = '';
                if (kind === 'diff') {
                    pair = '<span class="dcmp-pair">' +
                        '<button class="dcmp-side-btn" data-open-path="' + esc(lf.path) + '" title="在左侧文件管理打开左目录文件">左</button> ' +
                        '<button class="dcmp-side-btn" data-open-path="' + esc(rf.path) + '" title="在左侧文件管理打开右目录文件">右</button>' +
                        '</span>';
                }
                const openBtn = kind === 'diff' ? '' :
                    '<button class="dcmp-open-pos" data-open-path="' + esc(primary) + '" title="在左侧文件管理打开所在位置（抽屉不关闭）">打开位置</button>';
                return '<div class="dcmp-file">' +
                    '<span class="dcmp-rel" title="' + esc(primary) + '"><i class="bi bi-file-earmark"></i>' + esc(rel) + '</span>' +
                    pair +
                    '<span class="dcmp-file-tail">' +
                    '<span class="dcmp-meta">' + fmtSize(size) + ' · ' + esc(fmtTime(lf ? lf.mtime : rf.mtime)) + '</span>' +
                    openBtn +
                    '</span></div>';
            }

            function groupHtml(key, title, desc, items, count, truncated) {
                const rows = items.slice(0, MAX_PER_GROUP).map(function (it) {
                    return fileRow(it.rel, it, key);
                }).join('');
                const more = count > MAX_PER_GROUP
                    ? '<div class="dcmp-more">仅显示前 ' + MAX_PER_GROUP + ' 项，共 ' + count + ' 项（缩小对比范围查看全部）</div>'
                    : '';
                return '<details class="dcmp-group" open data-dcmp-group="' + key + '">' +
                    '<summary class="dcmp-group-head">' +
                    '<span class="dcmp-dot ' + key + '"></span>' +
                    '<span class="dcmp-group-name">' + title + '</span>' +
                    '<span class="dcmp-group-desc">' + desc + '</span>' +
                    '<span class="dcmp-group-num">' + count + (truncated ? '+' : '') + '</span>' +
                    '</summary>' +
                    '<div class="dcmp-rows">' + (rows || '<div class="dcmp-empty">无</div>') + more + '</div>' +
                    '</details>';
            }

            function render() {
                const r = _result;
                const c = r.counts || {};
                const tr = !!r.truncated;
                let html = groupHtml('left', '仅左侧', '右目录缺少的文件', r.only_left || [], c.only_left || 0, tr);
                html += groupHtml('right', '仅右侧', '左目录缺少的文件', r.only_right || [], c.only_right || 0, tr);
                html += groupHtml('diff', '内容不同', '同名但内容有差异（大小或指纹不同）', r.different || [], c.different || 0, tr);
                html += '<div class="dcmp-group"><div class="dcmp-group-head">' +
                    '<span class="dcmp-dot same"></span><span class="dcmp-group-name">内容相同</span>' +
                    '<span class="dcmp-group-desc">两侧同名且内容一致，只统计数量</span>' +
                    '<span class="dcmp-group-num">' + (c.same || 0) + '</span></div></div>';
                const box = $('dcmpGroups');
                box.innerHTML = html;
                box.querySelectorAll('[data-open-path]').forEach(function (b) {
                    b.addEventListener('click', function (e) {
                        e.stopPropagation();
                        openInLeft(b.dataset.openPath);
                    });
                });
                updateToggleLabel();
            }

            function toggleAll() {
                const groups = Array.prototype.slice.call($('dcmpGroups').querySelectorAll('details.dcmp-group'));
                if (!groups.length) return;
                const shouldOpen = groups.some(function (g) { return !g.open; });
                groups.forEach(function (g) { g.open = shouldOpen; });
                updateToggleLabel();
            }

            function updateToggleLabel() {
                const groups = $('dcmpGroups').querySelectorAll('details.dcmp-group');
                const allOpen = groups.length > 0 && Array.prototype.every.call(groups, function (g) { return g.open; });
                $('dcmpToggleAll').innerHTML = allOpen
                    ? '<i class="bi bi-chevron-double-up"></i> 全部收起'
                    : '<i class="bi bi-chevron-double-down"></i> 全部展开';
            }

            function _parentDir(path) {
                const p = String(path || '').replace(/\\/g, '/');
                const i = p.lastIndexOf('/');
                if (i < 0) return '';
                if (i === 0) return '/';
                if (i === 2 && p.charAt(1) === ':') return p.slice(0, i + 1);
                return p.slice(0, i) || '/';
            }

            function _samePath(a, b) {
                return String(a || '').replace(/\\/g, '/').replace(/\/+$/, '') ===
                    String(b || '').replace(/\\/g, '/').replace(/\/+$/, '');
            }

            function _flashFile(path) {
                const nodes = document.querySelectorAll('tr[data-path], .icon-item[data-path], .tree-line[data-path]');
                let el = null;
                for (const n of nodes) {
                    if (_samePath(n.dataset.path, path)) { el = n; break; }
                }
                if (!el) return false;
                try { el.scrollIntoView({ block: 'nearest', behavior: 'auto' }); } catch (e) { }
                el.classList.remove('fav-highlight');
                void el.offsetWidth;
                el.classList.add('fav-highlight');
                setTimeout(function () { el.classList.remove('fav-highlight'); }, 3000);
                return true;
            }

            function _watchFlash(path) {
                clearInterval(_flashTimer);
                const startedItems = (typeof fileItems !== 'undefined') ? fileItems : null;
                const started = Date.now();
                _flashTimer = setInterval(function () {
                    const loading = (typeof _currentFetchController !== 'undefined') && _currentFetchController;
                    const items = (typeof fileItems !== 'undefined') ? fileItems : null;
                    const loaded = !loading && items && items !== startedItems;
                    if (!loaded && Date.now() - started < 12000) return;
                    clearInterval(_flashTimer);
                    if (loaded) _flashFile(path);
                }, 200);
            }

            function openInLeft(path) {
                const dir = _parentDir(path);
                if (!dir) { showToast('提示', '无法解析该文件所在目录', 'warning'); return; }
                if (typeof navigateTo !== 'function') {
                    showToast('提示', '当前页面没有目录导航功能', 'warning');
                    return;
                }
                navigateTo(dir);
                _watchFlash(path);
            }

            function csvCell(v) {
                const s = String(v == null ? '' : v);
                return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
            }

            function exportCsv() {
                if (!_result) return;
                const rows = [['类型', '相对路径', '左侧路径', '左侧大小(字节)', '右侧路径', '右侧大小(字节)', '修改时间']];
                const push = function (kind, list) {
                    (list || []).forEach(function (it) {
                        const lf = it.left || {}, rf = it.right || {};
                        rows.push([kind, it.rel, lf.path || '', lf.size || '', rf.path || '', rf.size || '',
                            fmtTime(lf.mtime || rf.mtime)]);
                    });
                };
                push('仅左侧', _result.only_left);
                push('仅右侧', _result.only_right);
                push('内容不同', _result.different);
                const csv = '\ufeff' + rows.map(function (r) {
                    return r.map(csvCell).join(',');
                }).join('\r\n');
                const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
                const a = document.createElement('a');
                a.href = url;
                a.download = '目录对比_' + new Date().toISOString().slice(0, 10) + '.csv';
                document.body.appendChild(a);
                a.click();
                a.remove();
                setTimeout(function () { URL.revokeObjectURL(url); }, 2000);
                showToast('成功', '对比结果已导出 CSV', 'success');
            }

            function open() {
                build();
                if (window.__dupCloseIfOpen) window.__dupCloseIfOpen();
                if (window.__verCloseIfOpen) window.__verCloseIfOpen();
                if (window.__upRecCloseIfOpen) window.__upRecCloseIfOpen();
                _open = true;
                $('dcmpDrawer').classList.add('open');
                const btn = $('dcmpPanelBtn');
                if (btn) btn.classList.add('active');
                if (!_leftTouched) $('dcmpLeft').value = _openFolderPath();
                if (!_rightTouched) $('dcmpRight').value = _sysRoot() || '/';
                if (_token) poll();
            }

            function close() {
                _open = false;
                clearTimeout(_timer);
                const dr = $('dcmpDrawer');
                if (dr) dr.classList.remove('open');
                const btn = $('dcmpPanelBtn');
                if (btn) btn.classList.remove('active');
            }

            function toggle() { if (_open) close(); else open(); }

            const btn = $('dcmpPanelBtn');
            if (btn) btn.addEventListener('click', toggle);

            window.__dcmpCloseIfOpen = function () { if (_open) close(); };
        })();
