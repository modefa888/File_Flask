/* 后台管理：协作聊天 / 批注记录（实时落库，持久化审计）。 */
ADM.modules.push({
    id: 'collablogs',
    name: '协作记录',
    subtitle: '实时协作聊天与批注的持久化记录',
    icon: 'bi-chat-dots',
    async load(el) { await _clRefresh(el); }
});

function _clEsc(s) { return ADM.esc(s); }
function _clDt(ms) { return ADM.dt(Math.floor(Number(ms || 0) / 1000)); }
function _clRoom() {
    var s = document.getElementById('clRoom');
    return s ? s.value : '';
}

var _clLiveTimer = null;

function _clSetText(node, text) {
    if (node && node.textContent !== text) node.textContent = text;
}

function _clRoomSig(r) {
    var peers = r.peers_info || [];
    return [r.token, r.name, r.path, r.max_peers, r.created, r.expires_at, r.view,
        peers.map(function (p) {
            return (p.host ? 'H:' : '') + (p.name || '') + ':' + (p.color || '');
        }).join('|')
    ].join('\u0001');
}

function _clLiveSkeleton() {
    return '<div class="adm-table-wrap cl-live-table-wrap">' +
        '<table class="adm-table cl-live-table"><colgroup>' +
        '<col style="width:11%"><col style="width:21%"><col style="width:15%">' +
        '<col style="width:9%"><col style="width:11%"><col style="width:11%">' +
        '<col style="width:8%"><col style="width:14%">' +
        '</colgroup><thead><tr>' +
        '<th>房间</th><th>协作文件</th><th>在线成员</th><th>在线人数</th><th>创建时间</th><th>有效期</th><th>状态</th><th>操作</th>' +
        '</tr></thead><tbody></tbody></table></div>' +
        '<div class="adm-table-wrap adm-table-empty cl-live-empty" hidden>当前没有进行中的协作房间</div>';
}

function _clFindRow(tbody, token) {
    for (var i = 0; i < tbody.children.length; i++) {
        if (tbody.children[i].dataset.token === token) return tbody.children[i];
    }
    return null;
}

function _clCreateRow(token) {
    var tr = document.createElement('tr');
    tr.dataset.token = token;
    tr.innerHTML =
        '<td><div class="adm-cell-strong cl-live-name"></div>' +
        '<div class="adm-cell-mono cl-room-token cl-live-token"></div></td>' +
        '<td><div class="cl-text cl-live-path"></div></td>' +
        '<td><div class="cl-peers cl-live-peers"></div></td>' +
        '<td><span class="adm-cell-mono cl-live-count"></span></td>' +
        '<td><span class="adm-cell-mono cl-live-created"></span></td>' +
        '<td><span class="adm-cell-mono cl-live-expire"></span></td>' +
        '<td><span class="cl-live-status"></span></td>' +
        '<td><span class="adm-btn-row cl-live-actions"></span></td>';
    return tr;
}

function _clUpdateRow(tr, r) {
    var sig = _clRoomSig(r);
    if (tr.dataset.sig === sig) return;
    tr.dataset.sig = sig;
    var peers = r.peers_info || [];
    _clSetText(tr.querySelector('.cl-live-name'), r.name || '-');
    _clSetText(tr.querySelector('.cl-live-token'), (r.token || '').slice(0, 12) + '…');
    var pathEl = tr.querySelector('.cl-live-path');
    _clSetText(pathEl, r.path || '-');
    if (pathEl.getAttribute('title') !== (r.path || '')) pathEl.setAttribute('title', r.path || '');
    var peersEl = tr.querySelector('.cl-live-peers');
    if (peersEl.dataset.sig !== sig) {
        peersEl.dataset.sig = sig;
        peersEl.innerHTML = peers.length
            ? peers.map(function (p) {
                return ADM.badge((p.host ? '★ ' : '') + (p.name || '协作者'), p.host ? 'ok' : 'info');
            }).join('')
            : '<span class="adm-hint">暂无成员在线</span>';
    }
    _clSetText(tr.querySelector('.cl-live-count'),
        peers.length + ' / ' + (r.max_peers ? r.max_peers : '不限'));
    // created / expires_at 后端已是秒级时间戳，不能再走 _clDt（它会再除 1000）
    _clSetText(tr.querySelector('.cl-live-created'), ADM.dt(r.created));
    _clSetText(tr.querySelector('.cl-live-expire'),
        r.expires_at ? '至 ' + ADM.dt(r.expires_at) : '永久');
    tr.querySelector('.cl-live-status').innerHTML =
        ADM.badge(peers.length ? '在线' : '待加入', peers.length ? 'ok' : 'warn') +
        (r.view ? ADM.badge('仅查看', 'mute') : '');
    var tok = _clEsc(r.token || '');
    tr.querySelector('.cl-live-actions').innerHTML =
        '<button class="adm-btn sm ghost" data-cl-live-act="open" data-token="' + tok + '">打开</button>' +
        '<button class="adm-btn sm ghost" data-cl-live-act="copy" data-token="' + tok + '">复制</button>' +
        '<button class="adm-btn sm danger" data-cl-live-act="close" data-token="' + tok + '">结束</button>';
}

function _clRenderOnline(items) {
    var host = document.getElementById('clLiveRooms');
    if (!host) return;
    if (!host.querySelector('table.cl-live-table')) {
        host.innerHTML = _clLiveSkeleton();
    }
    var table = host.querySelector('table.cl-live-table');
    var wrap = table.parentNode;
    var empty = host.querySelector('.cl-live-empty');
    var tbody = table.tBodies[0];
    if (!items || !items.length) {
        wrap.hidden = true;
        empty.hidden = false;
        if (tbody.children.length) tbody.innerHTML = '';
        return;
    }
    wrap.hidden = false;
    empty.hidden = true;
    var wanted = {};
    items.forEach(function (r) {
        var token = r.token || '';
        wanted[token] = true;
        var tr = _clFindRow(tbody, token);
        if (!tr) {
            tr = _clCreateRow(token);
            tbody.appendChild(tr);
        }
        _clUpdateRow(tr, r);
    });
    Array.prototype.slice.call(tbody.children).forEach(function (tr) {
        if (!wanted[tr.dataset.token]) tbody.removeChild(tr);
    });
    var current = Array.prototype.map.call(tbody.children, function (tr) { return tr.dataset.token; });
    var desired = items.map(function (r) { return r.token || ''; });
    if (current.join('\u0001') !== desired.join('\u0001')) {
        desired.forEach(function (token, i) {
            var tr = _clFindRow(tbody, token);
            if (tr && tbody.children[i] !== tr) tbody.insertBefore(tr, tbody.children[i] || null);
        });
    }
}

async function _clLoadOnline(el, quiet) {
    var host = document.getElementById('clLiveRooms');
    if (!host || host.dataset.busy === '1') return;
    host.dataset.busy = '1';
    try {
        var res = await ADM.api('/api/adm/collab/rooms');
        if (document.getElementById('clLiveRooms') !== host) return;
        var items = res.items || [];
        _clRenderOnline(items);
        var count = document.getElementById('clLiveCount');
        if (count) count.textContent = '在线房间 ' + items.length + ' 个';
        var updated = document.getElementById('clLiveUpdated');
        if (updated) updated.textContent = '已同步 ' + new Date().toLocaleTimeString('zh-CN', { hour12: false });
    } catch (e) {
        if (!quiet) {
            host.innerHTML = '<div class="adm-table-wrap adm-table-empty">加载失败：' +
                _clEsc(e && e.message ? e.message : e) + '</div>';
        }
    } finally {
        host.dataset.busy = '0';
    }
}

function _clServSig(res, key) {
    var st = ADM._servTables[key];
    var ik = (st && st.opts.itemsKey) || 'items';
    var tk = (st && st.opts.totalKey) || 'total';
    var items = (res && res[ik]) || [];
    var total = (res && res[tk] != null) ? res[tk] : items.length;
    return JSON.stringify({ items: items, total: total });
}

function _clSilentServ(key) {
    var st = ADM._servTables[key];
    var host = document.querySelector('[data-adm-serv="' + key + '"]');
    if (!st || !host || host.dataset.clBusy === '1') return;
    if (host.contains(document.activeElement)) return;   // 正在搜索/翻页输入时不打断
    host.dataset.clBusy = '1';
    Promise.resolve()
        .then(function () {
            return st.opts.fetch({
                q: st.q, page: st.page, size: st.size,
                sort: st.sort ? st.sort.key : '',
                order: st.sort ? st.sort.dir : ''
            });
        })
        .then(function (res) {
            if (!host.isConnected || ADM._servTables[key] !== st) return;
            var sig = _clServSig(res, key);
            if (sig === st._clSig) return;             // 数据没变：完全不碰 DOM
            var ik = st.opts.itemsKey || 'items';
            var tk = st.opts.totalKey || 'total';
            var items = res[ik] || [];
            var total = (res[tk] != null) ? res[tk] : items.length;
            var oldWrap = host.querySelector('.adm-table-wrap');
            var scrollTop = oldWrap ? oldWrap.scrollTop : 0;
            st.last = res;
            st._clSig = sig;
            ADM._renderServ(host, key, st, items, total);
            var newWrap = host.querySelector('.adm-table-wrap');
            if (newWrap) newWrap.scrollTop = scrollTop;
        })
        .catch(function () { /* 轮询失败静默，下一轮重试 */ })
        .then(function () { host.dataset.clBusy = '0'; });
}

function _clBindLiveActions(host, el) {
    host.addEventListener('click', async function (e) {
        var btn = e.target.closest('[data-cl-live-act]');
        if (!btn) return;
        var token = btn.dataset.token || '';
        var act = btn.dataset.clLiveAct;
        var url = location.origin + '/ide?collab=' + encodeURIComponent(token);
        if (act === 'open') {
            window.open(url, '_blank', 'noopener');
            return;
        }
        if (act === 'copy') {
            try {
                if (navigator.clipboard && navigator.clipboard.writeText) {
                    await navigator.clipboard.writeText(url);
                } else {
                    var ta = document.createElement('textarea');
                    ta.value = url;
                    ta.style.position = 'fixed';
                    ta.style.opacity = '0';
                    document.body.appendChild(ta);
                    ta.select();
                    document.execCommand('copy');
                    document.body.removeChild(ta);
                }
                ADM.toast('邀请链接已复制', 'ok');
            } catch (err) {
                ADM.toast('复制失败，请手动复制', 'warn');
            }
            return;
        }
        if (act === 'close') {
            if (!await ADM.confirm('确定结束该协作房间？所有在线成员将被断开，聊天/批注记录会保留。')) return;
            try {
                await ADM.api('/api/adm/collab/rooms/close', { method: 'POST', body: { token: token } });
                ADM.toast('房间已结束', 'ok');
                var liveHost = document.getElementById('clLiveRooms');
                if (liveHost) liveHost.dataset.busy = '0';
                _clLoadOnline(el);
            } catch (err) {
                ADM.toast('结束失败：' + (err && err.message ? err.message : err), 'warn');
            }
        }
    });
}

function _clStartAutoTimer(el) {
    if (_clLiveTimer) { clearInterval(_clLiveTimer); _clLiveTimer = null; }
    _clLiveTimer = setInterval(function () {
        if (!document.getElementById('clLiveRooms') || !el.isConnected) {
            clearInterval(_clLiveTimer);
            _clLiveTimer = null;
            return;
        }
        _clLoadOnline(el, true);
        _clSilentServ('collab-chats');
        _clSilentServ('collab-anns');
    }, 3000);
}

async function _clRefresh(el) {
    el.innerHTML = ADM.loading('加载协作记录…');
    var stats = { chats: 0, annotations: 0, rooms: 0, today: 0, room_list: [] };
    try {
        stats = (await ADM.api('/api/adm/collab/chats?page=1&page_size=1')).stats || stats;
    } catch (e) { /* 统计失败不阻塞列表 */ }

    var roomOpts = '<option value="">全部房间</option>' +
        (stats.room_list || []).map(function (r) {
            return '<option value="' + _clEsc(r.token) + '">' + _clEsc(r.name) + '</option>';
        }).join('');

    var chatCols = [
        { label: '时间', render: function (r) { return '<span class="adm-cell-mono">' + _clDt(r.ts) + '</span>'; } },
        { label: '房间', render: function (r) { return '<span class="adm-cell-strong">' + _clEsc(r.room || '-') + '</span>'; } },
        { label: '发送者', render: function (r) { return ADM.badge(r.name || '协作者', 'info'); } },
        { label: '内容', render: function (r) { return '<div class="cl-text">' + _clEsc(r.text) + '</div>'; } },
        { label: '操作', render: function (r) {
            return '<button class="adm-btn sm danger" data-cl-del-chat="' + _clEsc(r.mid) + '">删除</button>';
        } }
    ];
    var annCols = [
        { label: '时间', render: function (r) { return '<span class="adm-cell-mono">' + _clDt(r.ts) + '</span>'; } },
        { label: '房间', render: function (r) { return '<span class="adm-cell-strong">' + _clEsc(r.room || '-') + '</span>'; } },
        { label: '作者', render: function (r) { return ADM.badge(r.name || '协作者', 'info'); } },
        { label: '代码位置', render: function (r) {
            var a = r.anchor || {};
            return '<span class="adm-cell-mono">第 ' + _clEsc(a.sl || 1) + ':' + _clEsc(a.sc || 1) +
                '–' + _clEsc(a.el || 1) + ':' + _clEsc(a.ec || 1) + ' 行</span>';
        } },
        { label: '批注内容', render: function (r) { return '<div class="cl-text">' + _clEsc(r.text) + '</div>'; } },
        { label: '状态', render: function (r) {
            return r.deleted ? ADM.badge('已删除', 'mute') : ADM.badge('正常', 'ok');
        } },
        { label: '操作', render: function (r) {
            return '<button class="adm-btn sm danger" data-cl-del-ann="' + _clEsc(r.id) + '">删除</button>';
        } }
    ];

    var chatTable = ADM.servTable(chatCols, {
        key: 'collab-chats',
        onRender: function (host, last) {
            var st = ADM._servTables['collab-chats'];
            if (st) st._clSig = _clServSig(last, 'collab-chats');
            _clBindRows(host, el);
        },
        fetch: function (p) {
            return ADM.api('/api/adm/collab/chats?q=' + encodeURIComponent(p.q) +
                '&token=' + encodeURIComponent(_clRoom()) + '&page=' + p.page + '&page_size=' + p.size);
        },
        pageSize: 10, searchPlaceholder: '搜索发送者 / 内容 / 消息 ID…'
    });
    var annTable = ADM.servTable(annCols, {
        key: 'collab-anns',
        onRender: function (host, last) {
            var st = ADM._servTables['collab-anns'];
            if (st) st._clSig = _clServSig(last, 'collab-anns');
            _clBindRows(host, el);
        },
        fetch: function (p) {
            return ADM.api('/api/adm/collab/annotations?q=' + encodeURIComponent(p.q) +
                '&token=' + encodeURIComponent(_clRoom()) + '&page=' + p.page + '&page_size=' + p.size);
        },
        pageSize: 10, searchPlaceholder: '搜索作者 / 批注内容 / 消息 ID…'
    });

    el.innerHTML =
        '<div class="adm-section">' +
        ADM.sectionHead('bi-chat-dots', '协作记录',
            '<span class="adm-hint">' + ADM.sourceHint('collab_chat_log / collab_annotations 表') + '</span>') +
        '<div class="adm-stat-grid cl-stats">' +
        ADM.stat('bi-chat-left-text', '聊天消息', stats.chats, '累计持久化') +
        ADM.stat('bi-stickies', '批注', stats.annotations, '含已删除') +
        ADM.stat('bi-people', '涉及房间', stats.rooms, '有聊天记录的房间') +
        ADM.stat('bi-clock', '近 24 小时', stats.today, '新消息') +
        '</div>' +
        '<div class="adm-toolbar cl-toolbar">' +
        '<label class="adm-field-inline">房间 <select class="adm-select" id="clRoom">' + roomOpts + '</select></label>' +
        '<button class="adm-btn danger sm" id="clClearChats"><i class="bi bi-eraser"></i> 清空聊天</button>' +
        '<button class="adm-btn danger sm" id="clClearAnns"><i class="bi bi-eraser"></i> 清空批注</button>' +
        '<button class="adm-btn sm" id="clRefresh"><i class="bi bi-arrow-clockwise"></i> 刷新</button>' +
        '</div></div>' +
        '<div class="adm-section" id="clLiveWrap">' +
        ADM.sectionHead('bi-people', '实时在线房间',
            '<div class="adm-btn-row"><span class="adm-hint cl-live-count-hint" id="clLiveCount"></span>' +
            '<span class="adm-hint cl-live-updated" id="clLiveUpdated"></span>' +
            '<button class="adm-btn sm ghost" id="clLiveRefresh"><i class="bi bi-arrow-clockwise"></i> 刷新</button></div>') +
        '<div id="clLiveRooms">' + ADM.loading('加载实时房间…') + '</div>' +
        '</div>' +
        ADM.tabs([
            { id: 'chats', name: '聊天记录', icon: 'bi-chat-left-text', content: chatTable },
            { id: 'anns', name: '批注记录', icon: 'bi-stickies', content: annTable }
        ], { key: 'collab-records' });

    ADM.mountTabs(el);
    ADM.mountServTables(el);

    el.querySelector('#clLiveRefresh').addEventListener('click', function () { _clLoadOnline(el); });
    _clBindLiveActions(el.querySelector('#clLiveRooms'), el);
    _clLoadOnline(el);
    _clStartAutoTimer(el);

    el.querySelector('#clRefresh').addEventListener('click', function () { _clRefresh(el); });
    el.querySelector('#clRoom').addEventListener('change', function () {
        ['collab-chats', 'collab-anns'].forEach(function (k) {
            var st = ADM._servTables[k];
            if (st) st.page = 1;
        });
        ADM.mountServTables(el);
    });
    el.querySelector('#clClearChats').addEventListener('click', async function () {
        var token = _clRoom();
        var yes = await ADM.confirm(token ? '确定清空该房间的全部聊天记录？删除后不可恢复。'
            : '确定清空全部聊天记录？删除后不可恢复。');
        if (!yes) return;
        await ADM.api('/api/adm/collab/chats/clear', { method: 'POST', body: { token: token } });
        ADM.toast('聊天记录已清空', 'ok');
        _clRefresh(el);
    });
    el.querySelector('#clClearAnns').addEventListener('click', async function () {
        var token = _clRoom();
        var yes = await ADM.confirm(token ? '确定清空该房间的全部批注记录？删除后不可恢复。'
            : '确定清空全部批注记录？删除后不可恢复。');
        if (!yes) return;
        await ADM.api('/api/adm/collab/annotations/clear', { method: 'POST', body: { token: token } });
        ADM.toast('批注记录已清空', 'ok');
        _clRefresh(el);
    });
}

function _clBindRows(host, el) {
    host.querySelectorAll('[data-cl-del-chat]').forEach(function (b) {
        b.addEventListener('click', async function () {
            if (!await ADM.confirm('确定删除这条聊天记录？')) return;
            await ADM.api('/api/adm/collab/chats/delete', {
                method: 'POST', body: { ids: [b.dataset.clDelChat] }
            });
            ADM.toast('已删除', 'ok');
            _clRefresh(el);
        });
    });
    host.querySelectorAll('[data-cl-del-ann]').forEach(function (b) {
        b.addEventListener('click', async function () {
            if (!await ADM.confirm('确定删除这条批注记录？')) return;
            await ADM.api('/api/adm/collab/annotations/delete', {
                method: 'POST', body: { ids: [b.dataset.clDelAnn] }
            });
            ADM.toast('已删除', 'ok');
            _clRefresh(el);
        });
    });
}
