/* 后台管理：入站 WebHook（外部系统触发定时任务 / 通知 / 索引刷新）。 */
ADM.modules.push({
    id: 'webhooks',
    name: '入站 WebHook',
    subtitle: '外部系统通过 URL 触发预设动作',
    icon: 'bi-broadcast',
    async load(el) { await _whRefresh(el); }
});

function _whEsc(s) {
    return ADM.esc(s);
}

function _whFmt(sec) {
    if (!sec) return '—';
    var d = new Date(sec * 1000);
    try {
        return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
            String(d.getDate()).padStart(2, '0') + ' ' + String(d.getHours()).padStart(2, '0') +
            ':' + String(d.getMinutes()).padStart(2, '0');
    } catch (e) { return ADM.esc(String(sec)); }
}

function _whState(r) {
    if (!r.enabled) return ADM.badge('已停用', 'mute');
    if (r.last_status && r.last_status !== 'ok') return ADM.badge(r.last_status, 'warn');
    return ADM.badge('正常', 'ok');
}

function _whActionName(a) {
    return ({ cron: '触发定时任务', notify: '发送通知', reindex: '刷新索引' })[a] || a || '—';
}

async function _whRefresh(el) {
    el.innerHTML = ADM.loading('加载 WebHook…');
    try {
        var [d, acts] = await Promise.all([
            ADM.api('/api/hooks'),
            ADM.api('/api/hooks/actions')
        ]);
        var hooks = d.hooks || [];
        var actions = acts.actions || [];
        var html =
            '<div class="adm-toolbar" style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px">' +
            '<button class="adm-btn primary" id="whNew"><i class="bi bi-plus-lg"></i> 新建 WebHook</button>' +
            '<button class="adm-btn" id="whLogs"><i class="bi bi-list-ul"></i> 调用日志</button>' +
            '<span class="adm-hint">公开地址格式：<code>/hook/&lt;token&gt;</code>，支持 POST / GET / PUT。签名头：<code>X-WebHook-Signature: sha256=...</code></span>' +
            '</div>';
        if (!hooks.length) {
            html += '<div class="adm-empty">还没有 WebHook。点「新建」让外部系统（CI / 监控 / 表单）触发本系统动作；' +
                '或点下面按钮一键建好可直接测试的示例 Hook（动作 = 刷新索引）。</div>' +
                '<div style="text-align:center;padding:4px 0 12px">' +
                '<button class="adm-btn" id="whDemo"><i class="bi bi-magic"></i> 创建测试 Hook</button></div>';
        } else {
            html += '<table class="adm-table"><thead><tr><th>名称</th><th>动作</th><th>状态</th>' +
                '<th>调用次数</th><th>最近调用</th><th>地址前缀</th><th>操作</th></tr></thead><tbody>';
            hooks.forEach(function (h) {
                html += '<tr>' +
                    '<td>' + _whEsc(h.name) + (h.remark ? '<div class="adm-hint">' + _whEsc(h.remark) + '</div>' : '') + '</td>' +
                    '<td>' + _whEsc(_whActionName(h.action)) + '</td>' +
                    '<td>' + _whState(h) + '</td>' +
                    '<td>' + (h.hits || 0) + '</td>' +
                    '<td>' + _whFmt(h.last_at) + '</td>' +
                    '<td><code>' + _whEsc(h.token_prefix || '') + '…</code>' +
                    (h.secret_set ? ' <span class="adm-hint">已签名</span>' : '') + '</td>' +
                    '<td style="white-space:nowrap">' +
                    '<button class="adm-btn sm" data-wh-op="test" data-id="' + _whEsc(h.id) + '">测试</button> ' +
                    '<button class="adm-btn sm" data-wh-op="edit" data-id="' + _whEsc(h.id) + '">编辑</button> ' +
                    '<button class="adm-btn sm" data-wh-op="rotate" data-id="' + _whEsc(h.id) + '">重置 token</button> ' +
                    '<button class="adm-btn sm" data-wh-op="toggle" data-id="' + _whEsc(h.id) + '">' +
                    (h.enabled ? '停用' : '启用') + '</button> ' +
                    '<button class="adm-btn sm danger" data-wh-op="del" data-id="' + _whEsc(h.id) + '">删除</button>' +
                    '</td></tr>';
            });
            html += '</tbody></table>';
        }
        el.innerHTML = html;
        el.querySelector('#whNew').addEventListener('click', function () { _whEdit(null, actions, el); });
        var demoBtn = el.querySelector('#whDemo');
        if (demoBtn) demoBtn.addEventListener('click', function () { _whCreateDemo(el); });
        var logBtn = el.querySelector('#whLogs');
        if (logBtn) logBtn.addEventListener('click', function () { _whLogs('', hooks, el); });
        el.querySelectorAll('[data-wh-op]').forEach(function (b) {
            b.addEventListener('click', function () { _whOp(b.dataset.whOp, b.dataset.id, hooks, actions, el); });
        });
    } catch (e) {
        el.innerHTML = '<div class="adm-empty">加载失败：' + _whEsc(e.message || e) + '</div>';
    }
}

async function _whOp(op, id, hooks, actions, el) {
    var h = (hooks || []).find(function (x) { return x.id === id; }) || {};
    if (op === 'edit') return _whEdit(h, actions, el);
    if (op === 'test') return _whTest(h, el);
    if (op === 'rotate') {
        var ok = await ADM.confirm('重置后旧地址立即失效，确定继续？');
        if (!ok) return;
        var d = await ADM.api('/api/hooks/rotate', { method: 'POST', body: { id: id } });
        ADM.modal({
            title: '新的 WebHook 地址', size: 'mid',
            html: '<p class="adm-hint">旧 token 已失效，请复制新地址（只显示这一次）：</p>' +
                '<pre class="adm-code">' + _whEsc(d.url) + '</pre>',
            okText: '完成'
        });
        _whRefresh(el);
        return;
    }
    if (op === 'toggle') {
        await ADM.api('/api/hooks/update', { method: 'POST', body: { id: id, enabled: !h.enabled } });
        _whRefresh(el);
        return;
    }
    if (op === 'del') {
        var yes = await ADM.confirm('确定删除「' + _whEsc(h.name) + '」？调用日志一并清除。');
        if (!yes) return;
        await ADM.api('/api/hooks/delete', { method: 'POST', body: { id: id } });
        _whRefresh(el);
    }
}

/* 一键创建测试 Hook：动作固定为 reindex（无外部副作用），随后弹窗展示地址与测试入口 */
async function _whCreateDemo(el) {
    try {
        var d = await ADM.api('/api/hooks', {
            method: 'POST',
            body: { name: '测试 Hook（刷新索引）', action: 'reindex',
                    remark: '后台一键创建的测试 Hook，点「测试」可验证执行链路' }
        });
        _whRefresh(el);
        ADM.modal({
            title: '测试 Hook 已创建', size: 'mid',
            html: '<p class="adm-hint">已创建一个动作为「刷新索引」的测试 Hook，点列表里的「测试」即可验证链路。</p>' +
                '<p class="adm-hint">公开地址（只显示这一次）：</p><pre class="adm-code">' + _whEsc(d.url) + '</pre>',
            okText: '知道了',
            onOk: function () { _whTest(d.hook, el); return true; }
        });
    } catch (e) {
        ADM.toast(e.message || '创建测试 Hook 失败', 'err');
    }
}

/* 测试调用弹窗：可编辑示例 payload，执行后展示动作链路结果（不计入 hits） */
function _whTest(h, el) {
    var demo = { event: 'test', source: 'admin', message: '来自后台的测试调用' };
    var html =
        '<div class="adm-field"><label>WebHook</label><div class="adm-hint">' +
        _whEsc(h.name || '') + ' · 动作：' + _whEsc(_whActionName(h.action)) +
        (h.task_id ? ' · 任务：' + _whEsc(h.task_id) : '') + '</div></div>' +
        '<div class="adm-field"><label>测试请求体（JSON，可选）</label>' +
        '<textarea class="adm-input" id="whTestPayload" rows="4" spellcheck="false">' +
        _whEsc(JSON.stringify(demo, null, 2)) + '</textarea></div>' +
        '<div class="adm-field"><div id="whTestResult" class="adm-hint">点「执行测试」走一遍真实动作链路。</div></div>' +
        '<p class="adm-hint">测试调用不校验签名 / IP 白名单、不计入调用次数；执行结果与失败原因会写入调用日志（标记 test_ok / test_fail）。</p>';
    ADM.modal({
        title: '测试 WebHook — ' + _whEsc(h.name || ''), size: 'mid', html: html,
        footer: '<button class="adm-btn primary" id="whTestRun" type="button">' +
            '<i class="bi bi-play-fill"></i> 执行测试</button>',
        cancelText: '关闭', noOk: true,
        onOpen: function (box) {
            var run = box.querySelector('#whTestRun');
            var out = box.querySelector('#whTestResult');
            if (!run || !out) return;
            run.addEventListener('click', async function () {
                var payload = box.querySelector('#whTestPayload').value.trim();
                try { JSON.parse(payload || '{}'); }
                catch (e) { out.innerHTML = '<span style="color:#fca5a5">请求体不是合法 JSON：' + _whEsc(e.message) + '</span>'; return; }
                run.disabled = true;
                out.textContent = '执行中…';
                try {
                    var d = await ADM.api('/api/hooks/test', {
                        method: 'POST', body: { id: h.id, payload: payload || '{}' }
                    });
                    out.innerHTML = d.ok
                        ? '<span style="color:#86efac">✓ 成功</span> · ' + _whEsc(_whActionName(d.action)) +
                          ' · ' + _whEsc(d.result || '')
                        : '<span style="color:#fca5a5">✗ 失败</span> · ' + _whEsc(d.detail || d.error || '未知错误');
                } catch (e) {
                    out.innerHTML = '<span style="color:#fca5a5">✗ ' + _whEsc(e.message || e) + '</span>';
                } finally {
                    run.disabled = false;
                }
            });
        }
    });
}

function _whEdit(h, actions, el) {
    h = h || {};                       // 新建时传 null：统一兜底成空对象，避免读 h.action 报错
    var isNew = !h.id;
    var opts = (actions || []).map(function (a) {
        return '<option value="' + _whEsc(a.id) + '"' + (h.action === a.id ? ' selected' : '') + '>' +
            _whEsc(a.label) + '</option>';
    }).join('');
    var html =
        '<div class="adm-field"><label>名称</label><input class="adm-input" data-wh="name" value="' +
        _whEsc(h.name || '') + '" placeholder="例如：CI 部署完成通知"></div>' +
        '<div class="adm-field"><label>动作</label><select class="adm-select" data-wh="action">' + opts + '</select></div>' +
        '<div class="adm-field"><label>定时任务 ID（动作=触发定时任务时必填）</label>' +
        '<input class="adm-input" data-wh="task_id" value="' + _whEsc(h.task_id || '') + '" placeholder="任务的 id"></div>' +
        '<div class="adm-field"><label>通知配置（动作=发送通知，JSON）</label>' +
        '<input class="adm-input" data-wh="notify_cfg" value="' +
        _whEsc(JSON.stringify(h.notify_cfg || {})) + '" placeholder=\'{"channel":"desktop","title":"提示","body":"内容"}\'></div>' +
        '<div class="adm-field"><label>签名密钥（HMAC-SHA256，留空 = 不校验）</label>' +
        '<input class="adm-input" data-wh="secret" type="password" placeholder="' +
        (h.secret_set ? '已设置，留空表示不修改' : '例如：a-long-random-secret') + '"></div>' +
        '<div class="adm-field"><label>来源 IP 白名单（逗号分隔，支持 CIDR；留空 = 不限）</label>' +
        '<input class="adm-input" data-wh="allow_ips" value="' + _whEsc(h.allow_ips || '') +
        '" placeholder="127.0.0.1, 10.0.0.0/8"></div>' +
        '<div class="adm-field"><label>备注</label><input class="adm-input" data-wh="remark" value="' +
        _whEsc(h.remark || '') + '"></div>' +
        '<p class="adm-hint">提示：token 只在新建 / 重置时完整显示一次；外部请求体原样参与 HMAC 签名，' +
        '签名为 <code>sha256=hex(hmac_sha256(secret, body))</code>。动作是白名单，不执行任意命令。</p>';
    ADM.modal({
        title: isNew ? '新建 WebHook' : '编辑 WebHook — ' + _whEsc(h.name),
        size: 'mid', html: html, okText: isNew ? '创建' : '保存',
        onOk: async function (modalEl) {
            var body = {};
            modalEl.querySelectorAll('[data-wh]').forEach(function (i) { body[i.dataset.wh] = i.value.trim(); });
            try {
                var notify = JSON.parse(body.notify_cfg || '{}');
                if (!isNew) delete body.notify_cfg;
                else body.notify_cfg = notify;
                if (!body.secret && !isNew) delete body.secret;
                if (isNew) {
                    var d = await ADM.api('/api/hooks', { method: 'POST', body: body });
                    ADM.modal({
                        title: '创建成功 — 请保存地址', size: 'mid',
                        html: '<p class="adm-hint">下面地址只完整显示这一次：</p><pre class="adm-code">' +
                            _whEsc(d.url) + '</pre>', okText: '完成'
                    });
                } else {
                    body.id = h.id;
                    await ADM.api('/api/hooks/update', { method: 'POST', body: body });
                }
                _whRefresh(el);
                return true;
            } catch (e) {
                ADM.toast(e.message || '保存失败', 'error');
                return false;
            }
        }
    });
}

async function _whLogs(id, hooks, el) {
    try {
        var d = await ADM.api('/api/hooks/logs' + (id ? '?id=' + encodeURIComponent(id) : '?limit=100'));
        var logs = d.logs || [];
        var html = '<div style="display:flex;gap:8px;align-items:center;margin-bottom:8px">' +
            '<select class="adm-select" id="whLogFilter"><option value="">全部 WebHook</option>' +
            (hooks || []).map(function (h) {
                return '<option value="' + _whEsc(h.id) + '"' + (h.id === id ? ' selected' : '') + '>' +
                    _whEsc(h.name) + '</option>';
            }).join('') + '</select>' +
            '<button class="adm-btn sm danger" id="whLogClear">清空日志</button></div>';
        if (!logs.length) html += '<div class="adm-empty">暂无调用日志</div>';
        else {
            html += '<div style="max-height:420px;overflow:auto"><table class="adm-table"><thead><tr>' +
                '<th>时间</th><th>状态</th><th>来源 IP</th><th>动作</th><th>结果 / 原因</th><th>请求体</th></tr></thead><tbody>';
            logs.forEach(function (l) {
                html += '<tr><td>' + _whFmt(l.created_at) + '</td><td>' +
                    _whEsc(l.status) + '</td><td>' + _whEsc(l.ip || '—') + '</td><td>' +
                    _whEsc(_whActionName(l.action)) + '</td><td>' +
                    _whEsc((l.reason || l.result || '—').slice(0, 160)) + '</td><td>' +
                    '<code>' + _whEsc((l.payload || '').slice(0, 120)) + '</code></td></tr>';
            });
            html += '</tbody></table></div>';
        }
        ADM.modal({ title: 'WebHook 调用日志', size: 'big', html: html, noOk: true, cancelText: '关闭' });
        var sel = document.getElementById('whLogFilter');
        if (sel) sel.addEventListener('change', function () { _whLogs(sel.value, hooks, el); });
        var clear = document.getElementById('whLogClear');
        if (clear) clear.addEventListener('click', async function () {
            var yes = await ADM.confirm('确定清空调用日志？');
            if (!yes) return;
            await ADM.api('/api/hooks/logs/clear', { method: 'POST', body: { id: id } });
            _whLogs(id, hooks, el);
        });
    } catch (e) {
        ADM.toast(e.message || '加载日志失败', 'error');
    }
}
