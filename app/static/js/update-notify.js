/* ==========================================================================
   后台页面自动检测 GitHub 更新
   --------------------------------------------------------------------------
   任意后台页面打开后：
     1. 请求 GET /api/adm/update/auto（后端缓存结果，过期时后台线程检测，不阻塞页面）；
     2. 检测仍在进行时轮询本接口，直到拿到结果；
     3. 远程有更新时在页面中间弹出更新信息悬浮框，可一键更新并展示实时进度条与详细日志。
   弹窗 DOM 完全自包含（ugn- 前缀），不依赖各页面框架 / 图标库。
   ========================================================================== */
(function () {
    'use strict';

    if (window.__ffUpdateNotifyLoaded) return;
    window.__ffUpdateNotifyLoaded = true;

    var AUTO_URL = '/api/adm/update/auto';
    var STATUS_URL = '/api/adm/update/status?run_id=';
    var APPLY_URL = '/api/adm/update/apply';
    var DISMISS_KEY = 'ff_update_dismissed_sha';
    var AUTO_CHECK_INTERVAL = 30 * 60 * 1000;   // 页面长期停留时每 30 分钟重新请求一次检测
    var MAX_AUTO_POLLS = 180;          // 检测最长等待约 7.5 分钟（网络差时检测可能较慢）
    var MAX_RESTART_TRIES = 90;        // 等待服务恢复最长约 3 分钟

    /* 与后端 update worker 的 step 名称一一对应（按实际执行顺序） */
    var STEPS = [
        ['init', '准备'],
        ['fetch', '拉取代码'],
        ['backup', '备份'],
        ['merge', '合并'],
        ['deps', '依赖'],
        ['restart', '重启']
    ];

    var S = {
        modal: null,
        overlay: null,
        info: null,
        meta: null,
        autoTimer: null,
        autoTries: 0,
        runId: '',
        runTimer: null,
        runErrs: 0,
        waitTimer: null,
        busy: false,
        finished: false,
        prevOverflow: ''
    };

    /* ---------------------------------------------------------------- 工具 */
    function esc(v) {
        return String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function safeUrl(u) {
        return /^https?:\/\//i.test(u || '') ? u : '';
    }

    function pad2(n) {
        return (n < 10 ? '0' : '') + n;
    }

    function fmtClock(ts) {
        var d = new Date(Number(ts || 0) * 1000);
        if (isNaN(d.getTime())) return '';
        return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
    }

    function fmtDate(s) {
        if (!s) return '';
        var d = new Date(s);
        if (isNaN(d.getTime())) return String(s).slice(0, 10);
        return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
    }

    /* 升级信息保存在数据库，每次打开网站都依据库里的结果弹出提示，不再按 SHA 屏蔽 */
    function getDismissed() {
        return '';
    }

    function setDismissed(sha) {
        /* 保留空实现：关闭弹窗时不再记住 SHA，下次请求仍会提示 */
    }

    function reqJson(url, opts) {
        opts = opts || {};
        opts.cache = 'no-store';
        opts.credentials = opts.credentials || 'same-origin';
        if (opts.body && typeof opts.body !== 'string') {
            opts.headers = opts.headers || {};
            opts.headers['Content-Type'] = 'application/json';
            opts.body = JSON.stringify(opts.body);
        }
        return fetch(url, opts).then(function (res) {
            return res.text().then(function (text) {
                var data = {};
                if (text) {
                    try { data = JSON.parse(text); } catch (e) { data = {}; }
                }
                if (!res.ok) {
                    var err = new Error((data && (data.error || data.message)) ||
                        ('请求失败（HTTP ' + res.status + '）'));
                    err.status = res.status;
                    err.data = data;
                    throw err;
                }
                return data;
            });
        });
    }

    /* 判断当前页面是浅色还是深色主题（不同页面主题标记不同） */
    function isLightTheme() {
        var de = document.documentElement;
        var attr = (de.getAttribute('data-theme') || '').toLowerCase();
        if (attr === 'light') return true;
        if (attr === 'dark') return false;
        if (de.classList && de.classList.contains('theme-light')) return true;
        if (de.classList && de.classList.contains('theme-dark')) return false;
        if (document.body && document.body.classList &&
            document.body.classList.contains('adm')) {
            return false;      // 后台管理默认深色
        }
        try {
            var bg = getComputedStyle(document.body).backgroundColor || '';
            var m = bg.match(/rgba?\((\d+)\s*,\s*(\d+)\s*,\s*(\d+)/);
            if (m) {
                var lum = Number(m[1]) * 0.299 + Number(m[2]) * 0.587 + Number(m[3]) * 0.114;
                return lum > 140;
            }
        } catch (e) { /* ignore */ }
        return false;
    }

    /* ---------------------------------------------------------- 自动检测 */
    function scheduleAuto(ms) {
        if (S.modal || S.busy) return;
        if (S.autoTimer) clearTimeout(S.autoTimer);
        S.autoTimer = setTimeout(function () {
            S.autoTimer = null;
            fetchAutoStatus();
        }, ms);
    }

    function showIfUpdate(data) {
        var res = data && data.result;
        if (!res || !res.ok || !res.update_available) return false;
        var target = res.remote_sha || res.remote_short || '';
        if (target && getDismissed() === target) return false;
        showUpdate(res, data);
        return true;
    }

    function fetchAutoStatus() {
        if (S.modal || S.busy) return;
        reqJson(AUTO_URL + '?ts=' + Date.now()).then(function (data) {
            if (S.modal || S.busy) return;
            /* 自动检查更新被关闭：不弹窗、不轮询，仍可在「在线更新」页手动检查 */
            if (data && data.auto_enabled === false) return;
            /* 数据库里已有「有更新」结果时，即使后台正在重新检测也立即弹窗，无需等待 */
            if (showIfUpdate(data)) return;
            if (data && data.checking) {
                S.autoTries++;
                if (S.autoTries < MAX_AUTO_POLLS) scheduleAuto(2500);
                return;
            }
            if (data && data.has_running) {
                S.autoTries++;
                if (S.autoTries < MAX_AUTO_POLLS) scheduleAuto(5000);
                return;
            }
            if (!(data && data.result)) {
                /* 后端因任务占用跳过了检测：稍后再试几次 */
                S.autoTries++;
                if (S.autoTries < 12) scheduleAuto(5000);
            }
        }).catch(function () {
            /* 未登录 / 无权限 / 网络失败：静默忽略，不影响页面本身 */
        });
    }

    /* ---------------------------------------------------------- 弹窗绘制 */
    function commitsHtml(res) {
        var list = Array.isArray(res.commits) ? res.commits.slice() : [];
        list.reverse();                     // 后端按 旧 → 新 返回，弹窗里最新在前
        if (!list.length && res.remote_message) {
            list = [{ short: res.remote_short, message: res.remote_message }];
        }
        if (!list.length) {
            return '<div class="ugn-commits-empty">没有可展示的提交说明</div>';
        }
        return list.map(function (c) {
            var sha = c.short || String(c.sha || '').slice(0, 7);
            var by = [c.author || '', fmtDate(c.date) || ''].filter(Boolean).join(' · ');
            return '<div class="ugn-commit">' +
                '<span class="ugn-commit-sha">' + esc(sha) + '</span>' +
                '<span class="ugn-commit-msg">' + esc(c.message || '(无提交说明)') + '</span>' +
                (by ? '<span class="ugn-commit-by" title="' + esc(by) + '">' + esc(by) + '</span>' : '') +
                '</div>';
        }).join('');
    }

    function metaHtml(res) {
        var parts = [];
        if (res.repo) {
            parts.push('<span class="ugn-pill">' + esc(res.repo) +
                (res.branch ? ' @ ' + esc(res.branch) : '') + '</span>');
        }
        var behind = Number(res.behind || 0);
        if (behind > 0) {
            parts.push('<span class="ugn-pill ok">远端领先 ' + behind + ' 个提交</span>');
        } else if (res.remote_short) {
            parts.push('<span class="ugn-pill ok">远端有新版本</span>');
        }
        if (res.dirty) {
            var files = (res.dirty_files || []).slice(0, 3).join('、');
            parts.push('<span class="ugn-pill warn">本地有未提交改动' +
                (files ? '：' + esc(files) + ((res.dirty_files || []).length > 3 ? ' 等' : '') : '') +
                '</span>');
        }
        if (res.hint) {
            parts.push('<div class="ugn-hint-line">' + esc(res.hint) + '</div>');
        }
        return parts.join('');
    }

    function modalHtml(res) {
        var repoWeb = safeUrl(res.repo_web);
        var localSha = esc(res.local_short || '未知');
        var remoteSha = esc(res.remote_short || String(res.remote_sha || '').slice(0, 7) || '未知');
        var subText = '远程 GitHub 仓库检测到新提交，可直接一键更新到最新版本';
        var link = repoWeb
            ? '<a class="ugn-link" href="' + esc(repoWeb) + '" target="_blank" rel="noopener noreferrer">查看 GitHub 仓库 ↗</a>'
            : '<span></span>';
        return '' +
            '<div class="ugn-modal" role="dialog" aria-modal="true" aria-labelledby="ugnTitle">' +
                '<div class="ugn-head">' +
                    '<div class="ugn-ico" aria-hidden="true">' +
                        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" ' +
                        'stroke-linecap="round" stroke-linejoin="round">' +
                        '<path d="M12 3v12"></path><path d="m7 10 5 5 5-5"></path>' +
                        '<path d="M5 21h14"></path></svg>' +
                    '</div>' +
                    '<div class="ugn-head-txt">' +
                        '<div class="ugn-title" id="ugnTitle">发现新版本</div>' +
                        '<div class="ugn-sub">' + esc(subText) + '</div>' +
                    '</div>' +
                    '<button class="ugn-x" type="button" data-ugn="close" aria-label="关闭">×</button>' +
                '</div>' +
                '<div class="ugn-body">' +
                    '<div class="ugn-vers">' +
                        '<div class="ugn-ver"><div class="ugn-ver-label">当前版本</div>' +
                            '<div class="ugn-ver-sha">' + localSha + '</div></div>' +
                        '<div class="ugn-arrow" aria-hidden="true">→</div>' +
                        '<div class="ugn-ver new"><div class="ugn-ver-label">最新版本</div>' +
                            '<div class="ugn-ver-sha">' + remoteSha + '</div></div>' +
                    '</div>' +
                    '<div class="ugn-meta">' + metaHtml(res) + '</div>' +
                    '<div class="ugn-commits">' +
                        '<div class="ugn-commits-title">更新内容</div>' +
                        commitsHtml(res) +
                    '</div>' +
                    '<div class="ugn-note" hidden></div>' +
                    '<div class="ugn-prog" hidden>' +
                        '<div class="ugn-prog-head">' +
                            '<span class="ugn-prog-state">准备更新…</span>' +
                            '<span class="ugn-prog-pct">0%</span>' +
                        '</div>' +
                        '<div class="ugn-bar"><div class="ugn-bar-in"></div></div>' +
                        '<div class="ugn-steps"></div>' +
                        '<div class="ugn-log"></div>' +
                    '</div>' +
                '</div>' +
                '<div class="ugn-foot">' +
                    link +
                    '<div class="ugn-foot-btns">' +
                        '<button class="ugn-btn" type="button" data-ugn="later">稍后</button>' +
                        '<button class="ugn-btn ugn-btn-primary" type="button" data-ugn="update">一键更新</button>' +
                    '</div>' +
                '</div>' +
            '</div>';
    }

    function onKeyDown(e) {
        if (e && (e.key === 'Escape' || e.key === 'Esc') && S.modal && !S.busy) {
            dismissAndClose();
        }
    }

    function showUpdate(res, meta) {
        if (S.modal) return;
        S.info = res;
        S.meta = meta || {};
        S.busy = false;
        S.finished = false;
        S.runId = '';
        S.runErrs = 0;

        var ov = document.createElement('div');
        ov.className = 'ugn-overlay' + (isLightTheme() ? ' ugn-light' : '');
        ov.innerHTML = modalHtml(res);
        document.body.appendChild(ov);

        S.overlay = ov;
        S.modal = ov.querySelector('.ugn-modal');

        try {
            S.prevOverflow = document.body.style.overflow;
            document.body.style.overflow = 'hidden';
        } catch (e) { /* ignore */ }

        ov.addEventListener('click', function (e) {
            var t = e.target;
            if (t === ov) {
                if (!S.busy) dismissAndClose();
                return;
            }
            var btn = t && t.closest ? t.closest('[data-ugn]') : null;
            if (!btn) return;
            var act = btn.getAttribute('data-ugn');
            if (act === 'close' || act === 'later') {
                if (!S.busy) dismissAndClose();
            } else if (act === 'update') {
                if (S.finished) {
                    location.reload();
                } else if (!S.busy) {
                    startUpdate(false);
                }
            } else if (act === 'force') {
                if (!S.busy) startUpdate(true);
            }
        });
        document.addEventListener('keydown', onKeyDown);
    }

    function closeModal() {
        if (S.autoTimer) { clearTimeout(S.autoTimer); S.autoTimer = null; }
        if (S.runTimer) { clearInterval(S.runTimer); S.runTimer = null; }
        if (S.waitTimer) { clearInterval(S.waitTimer); S.waitTimer = null; }
        document.removeEventListener('keydown', onKeyDown);
        if (S.overlay && S.overlay.parentNode) {
            S.overlay.parentNode.removeChild(S.overlay);
        }
        try {
            if (document.body) document.body.style.overflow = S.prevOverflow || '';
        } catch (e) { /* ignore */ }
        S.overlay = null;
        S.modal = null;
        S.busy = false;
        S.finished = false;
        S.runId = '';
        S.info = null;
        S.meta = null;
    }

    function dismissAndClose() {
        if (S.info) {
            setDismissed(S.info.remote_sha || S.info.remote_short || '');
        }
        closeModal();
    }

    /* ---------------------------------------------------------- 进度展示 */
    function q(sel) {
        return S.modal ? S.modal.querySelector(sel) : null;
    }

    function setProgState(text, pct) {
        var el = q('.ugn-prog-state');
        if (el) el.textContent = text;
        if (pct !== undefined && pct !== null) setPct(pct);
    }

    function setPct(p) {
        p = Math.max(0, Math.min(100, Math.round(Number(p) || 0)));
        var el = q('.ugn-prog-pct');
        if (el) el.textContent = p + '%';
    }

    function appendLog(text, level, t) {
        var log = q('.ugn-log');
        if (!log) return;
        var line = document.createElement('div');
        line.className = 'ugn-log-line';
        line.innerHTML = '<span class="ugn-log-t">' + esc(fmtClock(t || Date.now() / 1000)) + '</span>' +
            '<span class="ugn-log-text ugn-' + esc(level || 'info') + '">' + esc(text) + '</span>';
        log.appendChild(line);
        log.scrollTop = log.scrollHeight;
    }

    function showProgress() {
        var prog = q('.ugn-prog');
        if (prog) prog.hidden = false;
    }

    function hideNote() {
        var note = q('.ugn-note');
        if (note) {
            note.hidden = true;
            note.innerHTML = '';
        }
    }

    function showError(msg, allowForce) {
        var note = q('.ugn-note');
        if (!note) return;
        note.hidden = false;
        var html = '<div>' + esc(msg || '操作失败') + '</div>';
        if (allowForce) {
            html += '<div class="ugn-note-act">' +
                '<button class="ugn-btn ugn-btn-danger" type="button" data-ugn="force">' +
                '强制覆盖本地改动并更新</button></div>';
        }
        note.innerHTML = html;
    }

    function updateControls(mode) {
        if (!S.modal) return;
        var x = S.modal.querySelector('[data-ugn="close"]');
        var later = S.modal.querySelector('[data-ugn="later"]');
        var update = S.modal.querySelector('[data-ugn="update"]');
        if (mode === 'busy') {
            S.busy = true;
            if (x) x.disabled = true;
            if (later) later.disabled = true;
            if (update) {
                update.disabled = true;
                update.textContent = '正在更新…';
            }
        } else if (mode === 'error') {
            S.busy = false;
            if (x) x.disabled = false;
            if (later) later.disabled = false;
            if (update) {
                update.disabled = false;
                update.textContent = '重试更新';
            }
        } else if (mode === 'done') {
            S.busy = false;
            S.finished = true;
            if (x) x.disabled = false;
            if (later) later.textContent = '关闭';
            if (update) {
                update.disabled = false;
                update.textContent = '刷新页面';
            }
        } else {
            S.busy = false;
            if (x) x.disabled = false;
            if (later) later.disabled = false;
            if (update) update.disabled = false;
        }
    }

    function renderRun(run) {
        if (!run || !S.modal) return;
        var prog = q('.ugn-prog');
        if (prog) prog.hidden = false;

        var p = Math.max(0, Math.min(100, Number(run.progress) || 0));
        var bar = q('.ugn-bar-in');
        if (bar) {
            bar.style.width = p + '%';
            bar.className = 'ugn-bar-in' +
                (run.status === 'error' ? ' ugn-error' : (run.status === 'done' ? ' ugn-done' : ''));
        }
        setPct(p);

        var stateMap = {
            running: '正在更新',
            done: '更新完成',
            error: '更新失败',
            restarting: '正在重启服务…'
        };
        setProgState((stateMap[run.status] || run.status || '执行中') +
            (run.status === 'running' ? '' : ''));

        var stepsEl = q('.ugn-steps');
        if (stepsEl) {
            var order = STEPS.map(function (x) { return x[0]; });
            var cur = order.indexOf(run.step);
            stepsEl.innerHTML = STEPS.map(function (step, i) {
                var cls = 'ugn-step';
                if (run.status === 'done' || (cur >= 0 && i < cur)) cls += ' ugn-done';
                else if (i === cur && run.status !== 'done' && run.status !== 'error') cls += ' ugn-active';
                else if (i === cur && run.status === 'error') cls += ' ugn-active';
                return '<span class="' + cls + '">' + esc(step[1]) + '</span>';
            }).join('');
        }

        var log = q('.ugn-log');
        if (log) {
            var events = Array.isArray(run.events) ? run.events : [];
            log.innerHTML = events.map(function (ev) {
                return '<div class="ugn-log-line">' +
                    '<span class="ugn-log-t">' + esc(fmtClock(ev.t)) + '</span>' +
                    '<span class="ugn-log-text ugn-' + esc(ev.level || 'info') + '">' +
                    esc(ev.text || '') + '</span></div>';
            }).join('') || '<div class="ugn-log-line"><span class="ugn-log-text ugn-dim">等待输出…</span></div>';
            log.scrollTop = log.scrollHeight;
        }
    }

    /* ---------------------------------------------------------- 更新流程 */
    function startUpdate(reset) {
        if (S.busy || !S.modal) return;
        hideNote();
        showProgress();
        updateControls('busy');
        S.finished = false;
        S.runId = '';
        S.runErrs = 0;
        setProgState('正在启动更新任务…', 0);

        var stepsEl = q('.ugn-steps');
        if (stepsEl) stepsEl.innerHTML = '';
        var log = q('.ugn-log');
        if (log) log.innerHTML = '';
        var bar = q('.ugn-bar-in');
        if (bar) {
            bar.style.width = '0%';
            bar.className = 'ugn-bar-in';
        }
        appendLog('正在启动更新任务…', 'info');

        reqJson(APPLY_URL, {
            method: 'POST',
            body: { reset: !!reset }
        }).then(function (data) {
            if (!data || !data.run_id) {
                throw new Error((data && data.error) || '更新任务启动失败');
            }
            if (!S.modal) return;
            S.runId = data.run_id;
            appendLog('更新任务已启动，正在拉取并应用最新代码…', 'info');
            startRunPoll();
        }).catch(function (e) {
            if (!S.modal) return;
            updateControls('error');
            var canForce = !!(e && e.status === 409 && !reset && S.info && S.info.dirty &&
                S.meta && S.meta.hard_reset);
            showError((e && e.message) || '启动更新失败', canForce);
            appendLog((e && e.message) || '启动更新失败', 'error');
        });
    }

    function stopRunPoll() {
        if (S.runTimer) {
            clearInterval(S.runTimer);
            S.runTimer = null;
        }
    }

    function startRunPoll() {
        stopRunPoll();
        S.runErrs = 0;
        S.runTimer = setInterval(pollRun, 1000);
        pollRun();
    }

    function pollRun() {
        if (!S.runId || !S.modal) return;
        reqJson(STATUS_URL + encodeURIComponent(S.runId) + '&ts=' + Date.now()).then(function (run) {
            if (!S.modal || !run) return;
            S.runErrs = 0;
            renderRun(run);
            if (run.status === 'done') {
                stopRunPoll();
                updateControls('done');
                setProgState('更新完成', 100);
            } else if (run.status === 'error') {
                stopRunPoll();
                updateControls('error');
                setProgState('更新失败', run.progress || 0);
                showError(run.error || '更新失败，请查看日志');
            } else if (run.status === 'restarting') {
                stopRunPoll();
                waitServer();
            }
        }).catch(function (e) {
            if (!S.modal) return;
            if (e && e.status === 404) {
                stopRunPoll();
                waitServer();
                return;
            }
            /* 网络抖动先重试几次；连续失败多半是进程正在重启 */
            S.runErrs++;
            if (S.runErrs >= 3) {
                stopRunPoll();
                waitServer();
            }
        });
    }

    function waitServer() {
        if (S.waitTimer || !S.modal) return;
        setProgState('正在重启服务，等待恢复…', 100);
        var bar = q('.ugn-bar-in');
        if (bar) {
            bar.style.width = '100%';
            bar.className = 'ugn-bar-in ugn-done';
        }
        appendLog('服务正在重启，等待恢复后自动刷新页面…', 'warn');

        var tries = 0;
        S.waitTimer = setInterval(function () {
            if (!S.modal) {
                clearInterval(S.waitTimer);
                S.waitTimer = null;
                return;
            }
            tries++;
            reqJson('/api/adm/update?ts=' + Date.now()).then(function (d) {
                if (!S.modal) return;
                var r = d && d.run;
                if (r && (r.status === 'running' || r.status === 'restarting')) {
                    /* 旧进程还没真正退出重启，继续等，避免刷新到旧代码 */
                    if (tries >= MAX_RESTART_TRIES) failWait();
                    return;
                }
                clearInterval(S.waitTimer);
                S.waitTimer = null;
                setProgState('服务已恢复，正在刷新页面…', 100);
                appendLog('服务已恢复，即将刷新页面…', 'ok');
                setTimeout(function () {
                    if (S.modal) location.reload();
                }, 900);
            }).catch(function () {
                if (tries >= MAX_RESTART_TRIES) failWait();
            });
        }, 2000);
    }

    function failWait() {
        if (S.waitTimer) {
            clearInterval(S.waitTimer);
            S.waitTimer = null;
        }
        if (!S.modal) return;
        updateControls('error');
        setProgState('等待服务恢复超时', 100);
        var bar = q('.ugn-bar-in');
        if (bar) bar.className = 'ugn-bar-in ugn-error';
        showError('服务在约 3 分钟内没有恢复，请到服务器检查日志或手动访问页面确认。', false);
        appendLog('等待服务恢复超时，请检查服务状态', 'error');
    }

    /* ---------------------------------------------------------- 入口 */
    function boot() {
        if (!document.body) return;
        if (document.getElementById('ugnTitle')) return;
        S.autoTries = 0;
        fetchAutoStatus();
        /* 页面一直开着时每 30 分钟再向后台问一次；后台同样按 30 分钟缓存，
           到期后才会真正请求 GitHub 检查 */
        setInterval(function () {
            if (S.modal || S.busy || S.autoTimer) return;
            S.autoTries = 0;
            fetchAutoStatus();
        }, AUTO_CHECK_INTERVAL);
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
