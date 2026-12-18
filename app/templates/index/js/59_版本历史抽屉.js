        // ========== 版本历史（右侧抽屉，顶栏「版本历史」打开） ==========
        (function () {
            const MAX_ROWS = 200;
            let _built = false;
            let _open = false;
            let _touched = false;
            let _versions = [];
            let _curId = '';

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
                return (n / 1048576).toFixed(1) + ' MB';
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
            function _openFolderPath() {
                const input = $('pathInput');
                const shown = input && (input.value || '').trim();
                try { return shown || (typeof currentPath !== 'undefined' && currentPath) || ''; }
                catch (e) { return shown || ''; }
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
                dr.id = 'verDrawer';
                dr.innerHTML = `
                    <div class="verd-resizer" title="拖动调整宽度（双击复位）"></div>
                    <div class="verd-head">
                        <span class="verd-title"><i class="bi bi-clock-history"></i> 版本历史</span>
                        <span class="verd-sub">保存文件前自动留快照 · 可对比 / 恢复任意版本</span>
                        <span class="verd-hbtns">
                            <button class="verd-hbtn" id="verdRefresh" title="刷新"><i class="bi bi-arrow-clockwise"></i></button>
                            <button class="verd-hbtn" id="verdClose" title="关闭"><i class="bi bi-x-lg"></i></button>
                        </span>
                    </div>
                    <div class="verd-body">
                        <div class="verd-card verd-card-pad">
                            <div class="verd-row">
                                <span class="verd-label">文件路径</span>
                                <input type="text" class="verd-input" id="verdPath" placeholder="输入已打开文件的绝对路径" />
                                <button class="verd-btn primary" id="verdLoad"><i class="bi bi-search"></i> 查看版本</button>
                            </div>
                            <div class="verd-row" style="margin-top:8px">
                                <span class="verd-hint">默认取主页当前预览/编辑的文件；也可手动输入。保存前会自动留一份旧内容。</span>
                                <button class="verd-btn sm" id="verdSnap" style="margin-left:auto"><i class="bi bi-camera"></i> 手动留版本</button>
                            </div>
                        </div>
                        <div class="verd-card">
                            <div class="verd-list-head">
                                <span class="verd-list-title"><i class="bi bi-list-ul"></i> 版本列表</span>
                                <span class="verd-list-actions">
                                    <button class="verd-btn sm" id="verdPrune" title="每文件只保留最近 30 个版本"><i class="bi bi-broom"></i> 清理旧版本</button>
                                </span>
                            </div>
                            <div id="verdList"><div class="verd-empty">输入文件路径后点「查看版本」</div></div>
                        </div>
                    </div>`;
                document.body.appendChild(dr);
                $('verdClose').addEventListener('click', close);
                $('verdRefresh').addEventListener('click', load);
                $('verdLoad').addEventListener('click', load);
                $('verdPath').addEventListener('input', function () { _touched = true; });
                $('verdSnap').addEventListener('click', snapshot);
                $('verdPrune').addEventListener('click', prune);
                initResizer();
            }

            function initResizer() {
                const dr = $('verDrawer'), rz = dr.querySelector('.verd-resizer');
                let sx = 0, sw = 0;
                rz.addEventListener('pointerdown', function (e) {
                    e.preventDefault();
                    try { rz.setPointerCapture(e.pointerId); } catch (err) { }
                    sx = e.clientX; sw = dr.getBoundingClientRect().width;
                    dr.classList.add('resizing');
                });
                rz.addEventListener('pointermove', function (e) {
                    if (!dr.classList.contains('resizing')) return;
                    dr.style.width = Math.min(window.innerWidth * .96, Math.max(400, sw + sx - e.clientX)) + 'px';
                });
                rz.addEventListener('pointerup', function () { dr.classList.remove('resizing'); });
                rz.addEventListener('pointercancel', function () { dr.classList.remove('resizing'); });
                rz.addEventListener('dblclick', function () { dr.style.width = '780px'; });
            }

            function currentPath() {
                return ($('verdPath').value || '').trim();
            }

            async function load() {
                const path = currentPath();
                if (!path) { showToast('提示', '请输入文件路径', 'warning'); return; }
                try {
                    const d = await api('/api/versions/list?path=' + encodeURIComponent(path));
                    _versions = d.versions || [];
                    render();
                } catch (e) {
                    showToast('失败', e.message || '读取版本失败', 'warning');
                }
            }

            function render() {
                const box = $('verdList');
                if (!_versions.length) {
                    box.innerHTML = '<div class="verd-empty">这个文件还没有版本记录<br>编辑保存时会自动留快照，也可点「手动留版本」</div>';
                    return;
                }
                const srcName = { auto: '自动', manual: '手动', restore: '恢复前' };
                let html = '<div class="verd-meta">共 ' + _versions.length + ' 个版本' +
                    (_versions.length > MAX_ROWS ? '（仅显示最近 ' + MAX_ROWS + ' 个）' : '') + '</div>';
                _versions.slice(0, MAX_ROWS).forEach(v => {
                    const active = v.id === _curId;
                    html += '<div class="verd-item" data-vid="' + esc(v.id) + '">' +
                        '<span class="verd-badge ' + esc(v.source) + '">v' + v.ver + '</span>' +
                        '<span class="verd-info">' +
                        '<span class="verd-note">' + esc(v.note || (srcName[v.source] || '快照') + ' · ' + fmtSize(v.size)) + '</span>' +
                        '<span class="verd-sub-line">' + esc(srcName[v.source] || v.source) + ' · ' +
                        esc(fmtTime(v.created_at)) + ' · ' + esc(v.user || '—') + '</span>' +
                        '</span>' +
                        '<span class="verd-ops">' +
                        '<button class="verd-btn sm" data-op="diff">对比</button>' +
                        '<button class="verd-btn sm" data-op="restore">恢复</button>' +
                        '<button class="verd-btn sm danger" data-op="del">删除</button>' +
                        '</span></div>' +
                        (active ? '<div class="verd-diff" id="verdDiff">加载中…</div>' : '');
                });
                box.innerHTML = html;
                box.querySelectorAll('[data-op]').forEach(b => {
                    b.addEventListener('click', function (e) {
                        e.stopPropagation();
                        const vid = b.closest('[data-vid]').dataset.vid;
                        const op = b.dataset.op;
                        if (op === 'diff') showDiff(vid);
                        else if (op === 'restore') doRestore(vid);
                        else doDelete(vid);
                    });
                });
            }

            async function showDiff(vid) {
                if (_curId === vid) { _curId = ''; render(); return; }
                _curId = vid;
                render();
                try {
                    const d = await api('/api/versions/compare?id=' + encodeURIComponent(vid));
                    const el = $('verdDiff');
                    if (!el) return;
                    const lines = (d.diff || []).map(function (l) {
                        const c = l.charAt(0);
                        const cls = c === '+' ? 'add' : (c === '-' ? 'del' : (c === '@' ? 'at' : ''));
                        return '<span class="' + cls + '">' + esc(l || ' ') + '</span>';
                    });
                    el.innerHTML = lines.join('\n') || '<span class="verd-hint">没有差异</span>';
                } catch (e) {
                    const el = $('verdDiff');
                    if (el) el.textContent = e.message || '对比失败';
                }
            }

            async function doRestore(vid) {
                const ok = await showConfirm('确定恢复该版本？<br>恢复前会先把当前内容存成一个新版本，误操作也能找回。');
                if (!ok) return;
                try {
                    await api('/api/versions/restore', { method: 'POST', body: { id: vid } });
                    showToast('成功', '已恢复到所选版本', 'success');
                    _curId = '';
                    load();
                } catch (e) {
                    showToast('失败', e.message || '恢复失败', 'warning');
                }
            }

            async function doDelete(vid) {
                const ok = await showConfirm('确定删除这个版本？删除后不可恢复。');
                if (!ok) return;
                try {
                    await api('/api/versions/delete', { method: 'POST', body: { id: vid } });
                    _curId = '';
                    load();
                } catch (e) {
                    showToast('失败', e.message || '删除失败', 'warning');
                }
            }

            async function snapshot() {
                const path = currentPath();
                if (!path) { showToast('提示', '请输入文件路径', 'warning'); return; }
                try {
                    const d = await api('/api/versions/snapshot', {
                        method: 'POST', body: { path: path, note: '手动留版本' }
                    });
                    showToast('成功', '已留版本 v' + (d.version || {}).ver, 'success');
                    load();
                } catch (e) {
                    showToast('失败', e.message || '留版本失败', 'warning');
                }
            }

            async function prune() {
                const ok = await showConfirm('清理每个文件的旧版本，只保留最近 30 个？');
                if (!ok) return;
                try {
                    const d = await api('/api/versions/prune', {
                        method: 'POST', body: { path: currentPath(), keep: 30 }
                    });
                    showToast('成功', '已清理 ' + (d.removed || 0) + ' 个旧版本', 'success');
                    load();
                } catch (e) {
                    showToast('失败', e.message || '清理失败', 'warning');
                }
            }

            function open() {
                build();
                if (window.__dupCloseIfOpen) window.__dupCloseIfOpen();
                if (window.__dcmpCloseIfOpen) window.__dcmpCloseIfOpen();
                if (window.__upRecCloseIfOpen) window.__upRecCloseIfOpen();
                _open = true;
                $('verDrawer').classList.add('open');
                const btn = $('verPanelBtn');
                if (btn) btn.classList.add('active');
                if (!_touched) $('verdPath').value = _openFolderPath();
                if (currentPath()) load();
            }

            function close() {
                _open = false;
                const dr = $('verDrawer');
                if (dr) dr.classList.remove('open');
                const btn = $('verPanelBtn');
                if (btn) btn.classList.remove('active');
            }

            const btn = $('verPanelBtn');
            if (btn) btn.addEventListener('click', function () { if (_open) close(); else open(); });

            window.__verCloseIfOpen = function () { if (_open) close(); };
        })();
