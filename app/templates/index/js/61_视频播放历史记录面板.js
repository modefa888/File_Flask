        // ========== 视频播放历史记录模块（顶栏「视频播放历史记录」打开，数据来自 /api/video_play_stats） ==========
        (function () {
            const MASK_CHAR = '✴';
            let _maskTrie = null, _maskLoading = null, _maskCfg = null;
            let _panel = null, _detail = null, _detailOpen = false, _rows = [], _kw = '', _sort = 'last';

            function $(id) { return document.getElementById(id); }
            function esc(s) {
                return String(s == null ? '' : s)
                    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
                    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
            }
            function baseName(p) { return String(p || '').split(/[\\/]/).pop() || String(p || ''); }
            function fmtDur(sec) {
                sec = Math.max(0, Math.floor(+sec || 0));
                const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
                return h ? h + ' 小时 ' + m + ' 分' : m ? m + ' 分 ' + s + ' 秒' : s + ' 秒';
            }
            function fmtBytes(n) {
                n = Math.max(0, +n || 0);
                if (!n) return '0 B';
                const u = ['B', 'KB', 'MB', 'GB', 'TB'];
                let i = 0; while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
                return (i === 0 ? n : n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)) + ' ' + u[i];
            }
            function fmtTime(ts) {
                if (!ts) return '-';
                try {
                    const d = new Date(+ts);
                    return String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0') +
                        ' ' + String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0');
                } catch (e) { return '-'; }
            }
            function fmtFullTime(ts) {
                if (!ts) return '-';
                try {
                    const d = new Date(+ts);
                    return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
                        String(d.getDate()).padStart(2, '0') + ' ' + String(d.getHours()).padStart(2, '0') + ':' +
                        String(d.getMinutes()).padStart(2, '0') + ':' + String(d.getSeconds()).padStart(2, '0');
                } catch (e) { return '-'; }
            }
            function savedPosition(path) {
                try {
                    const m = JSON.parse(localStorage.getItem('ide.player.positions') || '{}');
                    return Math.max(0, +m[path] || 0);
                } catch (e) { return 0; }
            }
            function copyRealPath(text) {
                const done = () => showToast('已复制', '真实地址已复制到剪贴板', 'success');
                const fallback = () => {
                    try {
                        const ta = document.createElement('textarea');
                        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
                        document.body.appendChild(ta); ta.select();
                        document.execCommand('copy'); ta.remove(); done();
                    } catch (e) { showToast('复制失败', '请手动复制路径', 'error'); }
                };
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    navigator.clipboard.writeText(text).then(done).catch(fallback);
                } else fallback();
            }

            /* 与 IDE 播放器 / 下载中心共用违规字打码设置与词库 */
            function parseWords(text) {
                const root = Object.create(null);
                let maxLen = 0;
                String(text || '').split(/\r?\n/).forEach(line => {
                    if (!line || line.charAt(0) === '#') return;
                    line.split(/[,，、\s]+/).forEach(part => {
                        const w = part.trim().toLowerCase();
                        if (!w || (/^[\x00-\x7f]+$/.test(w) && w.length < 4)) return;
                        let node = root;
                        for (let i = 0; i < w.length; i++) {
                            const ch = w.charAt(i);
                            node = node[ch] || (node[ch] = Object.create(null));
                        }
                        node.__end = 1;
                        if (w.length > maxLen) maxLen = w.length;
                    });
                });
                return { root, maxLen };
            }
            function buildTrie(extra) {
                _maskTrie = parseWords((_maskBaseText || '') + '\n' + String(extra || ''));
                _maskTrie._extra = String(extra || '');
            }
            let _maskBaseText = '';
            function ensureMask() {
                if (!_maskCfg || !_maskCfg.mask_title) return Promise.resolve(false);
                if (_maskTrie) {
                    if (_maskTrie._extra !== String(_maskCfg.mask_extra || '')) buildTrie(_maskCfg.mask_extra);
                    return Promise.resolve(true);
                }
                if (_maskLoading) return _maskLoading;
                _maskLoading = fetch('/static/sensitive_words.txt', { cache: 'force-cache' })
                    .then(r => r && r.ok ? r.text() : '')
                    .then(txt => { _maskBaseText = txt; buildTrie(_maskCfg.mask_extra); return !!_maskTrie.maxLen; })
                    .catch(() => false)
                    .then(ok => { _maskLoading = null; renderRows(); return ok; });
                return _maskLoading;
            }
            function maskText(s) {
                if (!_maskCfg || !_maskCfg.mask_title || !_maskTrie || s == null) return s;
                const str = String(s);
                if (!str) return str;
                const low = str.toLowerCase(), root = _maskTrie.root, maxLen = _maskTrie.maxLen;
                let out = '', i = 0, hit = false;
                while (i < str.length) {
                    let node = root, m = 0;
                    for (let j = i; j < str.length && j - i < maxLen; j++) {
                        node = node[low.charAt(j)];
                        if (!node) break;
                        if (node.__end) m = j - i + 1;
                    }
                    if (m) { out += MASK_CHAR.repeat(m); i += m; hit = true; }
                    else { out += str.charAt(i); i++; }
                }
                if (!hit) return str;
                if (_maskCfg.mask_strict) {
                    const m = /(\.[a-z0-9]{1,8})$/i.exec(str);
                    return MASK_CHAR.repeat(m ? str.length - m[0].length : str.length) + (m ? m[0] : '');
                }
                return out;
            }

            async function api(url, opts) {
                const init = Object.assign({ credentials: 'same-origin' }, opts || {});
                const r = await fetch(url, init);
                return r.json();
            }

            function renderSummary() {
                const el = $('phSummary');
                if (!el) return;
                const secs = _rows.reduce((s, r) => s + r.seconds, 0);
                const plays = _rows.reduce((s, r) => s + r.plays, 0);
                const bytes = _rows.reduce((s, r) => s + r.bytes, 0);
                const today = _rows.reduce((s, r) => s + r.todayBytes, 0);
                const cards = [
                    ['bi-clock-history', '累计播放时长', fmtDur(secs), _rows.length + ' 个视频'],
                    ['bi-play-fill', '累计起播次数', plays + ' 次', '服务端统计'],
                    ['bi-arrow-down-circle', '累计播放流量', fmtBytes(bytes), '按文件内容去重统计'],
                    ['bi-calendar2-day', '今日播放流量', fmtBytes(today), '按本地日期统计'],
                ];
                el.innerHTML = cards.map(([ic, label, val, sub]) =>
                    '<div class="ph-stat"><i class="bi ' + ic + '"></i><div>' +
                    '<div class="ph-stat-t">' + esc(label) + '</div>' +
                    '<div class="ph-stat-v">' + esc(val) + '</div>' +
                    '<div class="ph-stat-s">' + esc(sub) + '</div></div></div>').join('');
            }

            function renderRows() {
                const wrap = $('phList');
                if (!wrap) return;
                const k = _kw.trim().toLowerCase();
                let list = _rows.filter(r => !k || (r.path + ' ' + r.name).toLowerCase().includes(k));
                if (_sort === 'seconds') list.sort((a, b) => b.seconds - a.seconds);
                else if (_sort === 'plays') list.sort((a, b) => b.plays - a.plays);
                else if (_sort === 'bytes') list.sort((a, b) => b.bytes - a.bytes);
                else list.sort((a, b) => b.lastAt - a.lastAt);
                const cnt = $('phCount');
                if (cnt) cnt.textContent = list.length + ' 条';
                if (!list.length) {
                    wrap.innerHTML = '<div class="ph-empty"><i class="bi bi-play-circle"></i> 暂无视频播放历史记录。播放视频后会自动记录在这里。</div>';
                    return;
                }
                wrap.innerHTML = list.map(r => {
                    const name = maskText(r.name), path = maskText(r.path);
                    const meta = '累计 ' + fmtDur(r.seconds) + ' · 起播 ' + r.plays + ' 次 · 流量 ' +
                        fmtBytes(r.bytes) + ' · 最近 ' + fmtTime(r.lastAt);
                    return '<div class="ph-row" data-path="' + esc(r.path) + '" title="点击查看详细信息">' +
                        '<div class="ph-ic"><i class="bi bi-film"></i></div>' +
                        '<div class="ph-info"><div class="ph-name" title="' + esc(name) + '">' + esc(name) +
                        '<span class="ph-badge">' + r.plays + ' 次</span></div>' +
                        '<div class="ph-path" title="' + esc(path) + '">' + esc(path) + '</div>' +
                        '<div class="ph-meta">' + esc(meta) + '</div></div>' +
                        '<div class="ph-acts"><button type="button" class="btn btn-sm btn-outline-secondary ph-info-btn" data-path="' + esc(r.path) + '" title="详细信息"><i class="bi bi-info-circle"></i></button>' +
                        '<button type="button" class="btn btn-sm btn-outline-primary ph-play" data-path="' + esc(r.path) + '"><i class="bi bi-play-fill"></i> 播放</button>' +
                        '<button type="button" class="btn btn-sm btn-outline-secondary ph-del" data-path="' + esc(r.path) + '" title="清零此视频记录"><i class="bi bi-trash3"></i></button></div></div>';
                }).join('');
            }

            async function load() {
                try {
                    const [s, t, cfg] = await Promise.all([
                        api('/api/video_play_stats'),
                        api('/api/video_play_stats/traffic'),
                        api('/api/dl/settings'),
                    ]);
                    if (cfg && cfg.settings) _maskCfg = cfg.settings;
                    const playFiles = (s && s.files) || {}, trafFiles = (t && t.files) || {};
                    const keys = Array.from(new Set(Object.keys(playFiles).concat(Object.keys(trafFiles))));
                    _rows = keys.map(p => {
                        const pl = playFiles[p] || {}, tr = trafFiles[p] || {};
                        return {
                            path: p, name: baseName(p),
                            seconds: Math.max(0, +pl.seconds || 0),
                            plays: Math.max(0, +pl.plays || 0),
                            bytes: Math.max(0, +tr.bytes || 0),
                            todayBytes: Math.max(0, +tr.todayBytes || 0),
                            lastAt: Math.max(+pl.lastAt || 0, +tr.lastAt || 0),
                        };
                    });
                    renderSummary();
                    renderRows();
                    ensureMask();
                } catch (e) {
                    const wrap = $('phList');
                    if (wrap) wrap.innerHTML = '<div class="ph-empty">加载播放历史失败，请稍后刷新重试</div>';
                }
            }

            async function resetOne(path) {
                await api('/api/video_play_stats/reset', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: path })
                });
                await api('/api/video_play_stats/traffic/reset', {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: path })
                });
                showToast('已清零', '已清零该视频的播放记录', 'success');
                load();
            }

            function onDetailKey(e) {
                if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeDetail(); }
            }
            function closeDetail() {
                if (_detail) { _detail.remove(); _detail = null; }
                _detailOpen = false;
                document.removeEventListener('keydown', onDetailKey, true);
            }
            function showDetail(path) {
                if (!path) return;
                if (_detail) closeDetail();
                const r = _rows.find(x => x.path === path) || {
                    path: path, name: baseName(path), seconds: 0, plays: 0,
                    bytes: 0, todayBytes: 0, lastAt: 0
                };
                const name = maskText(r.name), full = maskText(r.path);
                const pos = savedPosition(path);
                const items = [
                    ['bi-film', '文件名称', name],
                    ['bi-folder2', '完整路径', full],
                    ['bi-clock-history', '累计播放时长', fmtDur(r.seconds)],
                    ['bi-play-fill', '起播次数', r.plays + ' 次'],
                    ['bi-arrow-down-circle', '累计播放流量', fmtBytes(r.bytes)],
                    ['bi-calendar2-day', '今日播放流量', fmtBytes(r.todayBytes)],
                    ['bi-clock', '最近播放时间', fmtFullTime(r.lastAt)],
                ];
                if (pos > 0) items.push(['bi-skip-start', '上次播放位置', fmtDur(pos)]);
                const ov = document.createElement('div');
                ov.className = 'ph-detail-overlay';
                ov.innerHTML =
                    '<div class="ph-detail-box">' +
                      '<div class="ph-detail-head"><span class="ph-detail-title"><i class="bi bi-info-circle"></i> 播放详细信息</span>' +
                        '<button type="button" class="ph-detail-x" title="关闭"><i class="bi bi-x-lg"></i></button></div>' +
                      '<div class="ph-detail-body"><div class="ph-detail-grid">' +
                        items.map(([icon, label, val], idx) =>
                          '<div class="ph-detail-item"><div class="ph-detail-k"><i class="bi ' + icon + '"></i>' + esc(label) +
                          (idx === 1 ? '<button type="button" class="ph-detail-copy" title="复制未打码的真实地址"><i class="bi bi-clipboard"></i> 复制真实地址</button>' : '') +
                          '</div><div class="ph-detail-v" title="' + esc(val) + '">' + esc(val) + '</div></div>').join('') +
                      '</div></div>' +
                      '<div class="ph-detail-foot"><button type="button" class="btn btn-sm btn-secondary ph-detail-close">关闭</button>' +
                        '<button type="button" class="btn btn-sm btn-outline-danger ph-detail-reset"><i class="bi bi-trash3"></i> 清零此记录</button>' +
                        '<button type="button" class="btn btn-sm btn-primary ph-detail-open"><i class="bi bi-play-fill"></i> 打开视频</button></div>' +
                    '</div>';
                ($('playHistoryPanel') || document.body).appendChild(ov);
                _detail = ov;
                _detailOpen = true;
                document.addEventListener('keydown', onDetailKey, true);
                ov.addEventListener('mousedown', e => { if (e.target === ov) closeDetail(); });
                ov.querySelector('.ph-detail-x').onclick = closeDetail;
                ov.querySelector('.ph-detail-close').onclick = closeDetail;
                ov.querySelector('.ph-detail-copy').onclick = () => copyRealPath(path);
                ov.querySelector('.ph-detail-open').onclick = () => {
                    closeDetail(); close();
                    if (typeof previewFile === 'function') previewFile(path);
                };
                ov.querySelector('.ph-detail-reset').onclick = async () => {
                    try { closeDetail(); await resetOne(path); }
                    catch (err) { showToast('清零失败', String(err && err.message || err), 'error'); }
                };
            }

            function close() {
                closeDetail();
                if (_panel) { _panel.remove(); _panel = null; }
                document.removeEventListener('keydown', onKey, true);
                const btn = $('playHistoryBtn');
                if (btn) btn.classList.remove('active');
            }
            function onKey(e) {
                if (e.key === 'Escape' && !_detailOpen) { e.stopPropagation(); close(); }
            }

            function open() {
                const container = $('playHistoryPanel');
                if (!container) return;
                if (_panel) { close(); return; }
                const ov = document.createElement('div');
                ov.className = 'ph-overlay';
                ov.innerHTML =
                    '<div class="ph-panel">' +
                      '<div class="ph-header"><span class="ph-title"><i class="bi bi-play-circle"></i> 视频播放历史记录</span>' +
                        '<div class="ph-hacts"><button type="button" class="ph-hbtn" id="phRefreshBtn" title="刷新"><i class="bi bi-arrow-clockwise"></i></button>' +
                        '<button type="button" class="ph-hbtn" id="phCloseBtn" title="关闭"><i class="bi bi-x-lg"></i></button></div></div>' +
                      '<div class="ph-summary" id="phSummary"></div>' +
                      '<div class="ph-toolbar"><div class="ph-search"><i class="bi bi-search"></i><input type="search" id="phKeyword" placeholder="按文件名或路径过滤..." autocomplete="off"></div>' +
                        '<select class="ph-sort" id="phSort" title="排序"><option value="last">最近播放</option><option value="seconds">累计时长</option><option value="plays">起播次数</option><option value="bytes">播放流量</option></select>' +
                        '<span class="ph-count" id="phCount">0 条</span></div>' +
                      '<div class="ph-list" id="phList"><div class="ph-empty"><i class="bi bi-hourglass-split"></i> 正在加载...</div></div>' +
                      '<div class="ph-foot"><span class="ph-foot-note">记录来自服务端播放统计，违规字显示与下载中心共用设置</span>' +
                        '<button type="button" class="btn btn-sm btn-outline-danger" id="phClearBtn"><i class="bi bi-trash3"></i> 清空全部记录</button>' +
                        '<button type="button" class="btn btn-sm btn-secondary" id="phFootCloseBtn">关闭</button></div>' +
                    '</div>';
                container.appendChild(ov);
                _panel = ov;
                const btn = $('playHistoryBtn');
                if (btn) btn.classList.add('active');
                document.addEventListener('keydown', onKey, true);
                ov.addEventListener('mousedown', e => { if (e.target === ov) close(); });
                $('phCloseBtn').onclick = close;
                $('phFootCloseBtn').onclick = close;
                $('phRefreshBtn').onclick = load;
                $('phKeyword').oninput = e => { _kw = e.target.value; renderRows(); };
                $('phSort').onchange = e => { _sort = e.target.value; renderRows(); };
                $('phList').onclick = async e => {
                    const playBtn = e.target.closest('.ph-play');
                    if (playBtn) {
                        const p = playBtn.getAttribute('data-path');
                        if (p && typeof previewFile === 'function') { close(); previewFile(p); }
                        return;
                    }
                    const delBtn = e.target.closest('.ph-del');
                    if (delBtn) {
                        const p = delBtn.getAttribute('data-path');
                        if (!p) return;
                        try { await resetOne(p); }
                        catch (err) { showToast('操作失败', String(err && err.message || err), 'error'); }
                        return;
                    }
                    const row = e.target.closest('.ph-row');
                    if (row) showDetail(row.getAttribute('data-path'));
                };
                $('phClearBtn').onclick = async () => {
                    try {
                        await api('/api/video_play_stats/reset', {
                            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
                        });
                        await api('/api/video_play_stats/traffic/reset', {
                            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
                        });
                        try { localStorage.removeItem('videoPlayStats'); } catch (err) { /* ignore */ }
                        showToast('已清空', '视频播放历史记录已清空', 'success');
                        load();
                    } catch (err) { showToast('清空失败', String(err && err.message || err), 'error'); }
                };
                load();
            }

            window.__openPlayHistory = open;
            document.addEventListener('DOMContentLoaded', () => {
                const btn = $('playHistoryBtn');
                if (btn) btn.addEventListener('click', open);
            });
        })();
