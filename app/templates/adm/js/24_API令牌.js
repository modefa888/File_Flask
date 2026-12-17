/* 后台管理：API 访问令牌（Bearer Token）—— 概览、创建、撤销、删除、调用示例。 */
ADM.modules.push({
    id: 'tokens',
    name: 'API 令牌',
    subtitle: '开放接口的 Bearer Token 凭证',
    icon: 'bi-key',
    async load(el) {
        el.innerHTML = ADM.loading('加载令牌列表…');
        await _tokLoadModules();   // 先拿模块名，列表里才能显示「模块权限」
        await refreshTokens(el);
    }
});

function _tokFmtTime(sec) {
    if (!sec) return '—';
    var d = new Date(sec * 1000);
    try {
        return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' +
            String(d.getDate()).padStart(2, '0') + ' ' + String(d.getHours()).padStart(2, '0') +
            ':' + String(d.getMinutes()).padStart(2, '0');
    } catch (e) { return ADM.esc(String(sec)); }
}

function _tokState(r) {
    if (r.revoked) return ADM.badge('已撤销', 'mute');
    if (r.expires_at && Date.now() / 1000 > r.expires_at) return ADM.badge('已过期', 'warn');
    return ADM.badge('有效', 'ok');
}

var _tokModules = null;
var _tokTokens = [];

async function _tokLoadModules() {
    if (_tokModules) return _tokModules;
    try {
        var d = await ADM.api('/api/adm/tokens/modules');
        _tokModules = d.modules || [];
    } catch (e) { _tokModules = []; }
    return _tokModules;
}

function _tokModuleName(id) {
    var m = (_tokModules || []).find(function (x) { return x.id === id; });
    return m ? m.name : id;
}

function _tokScopeLabel(t) {
    var ids = t.scopes || [];
    if (!ids.length) return ADM.badge('全部模块', 'mute');
    var names = ids.map(_tokModuleName);
    var short = names.slice(0, 3).map(function (n) { return ADM.esc(n); }).join('、');
    if (names.length > 3) short += ' 等 ' + names.length + ' 个';
    return '<span title="' + ADM.esc(names.join('、')) + '">' + short + '</span>';
}

/* 功能模块勾选区：勾选「全部模块」时禁用具体模块，空数组 = 不限制 */
function _tokScopeHtml(selected) {
    var ids = selected || [];
    var all = ids.length === 0;
    var html = '<div class="adm-field"><label>功能权限（模块）</label>' +
        '<label class="tok-scope-all"><input type="checkbox" name="tokScopeAll"' + (all ? ' checked' : '') +
        '> 全部模块（不限制，沿用角色权限）</label>' +
        '<div class="tok-scope-grid" id="tokScopeGrid">';
    (_tokModules || []).forEach(function (m) {
        html += '<label class="tok-scope-item"><input type="checkbox" name="tokScope" value="' + ADM.esc(m.id) + '"' +
            (ids.indexOf(m.id) >= 0 ? ' checked' : '') + ' disabled>' +
            '<span class="tok-scope-name">' + ADM.esc(m.name) + '</span>' +
            '<small>' + (m.total || 0) + ' 个接口</small></label>';
    });
    html += '</div><span class="adm-field-hint">只勾选令牌真正需要的模块；未勾选模块的接口一律返回 403。' +
        '角色权限仍然生效（最终权限 = 角色 ∩ 模块）。</span></div>';
    return html;
}

function _tokBindScope(box) {
    var all = box.querySelector('[name="tokScopeAll"]');
    var grid = box.querySelector('#tokScopeGrid');
    if (!all || !grid) return;
    function sync() {
        grid.classList.toggle('disabled', all.checked);
        box.querySelectorAll('[name="tokScope"]').forEach(function (cb) { cb.disabled = all.checked; });
    }
    all.addEventListener('change', sync);
    sync();
}

function _tokReadScopes(box) {
    var all = box.querySelector('[name="tokScopeAll"]');
    if (all && all.checked) return [];
    return Array.prototype.slice.call(box.querySelectorAll('[name="tokScope"]:checked'))
        .map(function (cb) { return cb.value; });
}

/* 代码里只转义 & < >，不转义引号（<pre> 内的引号应原样显示） */
function _tokCode(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/* 使用说明书：三步上手 + 多语言示例 + 接口速查 + 权限 / 错误码 / FAQ */
function _tokGuideHtml() {
    var base = location.origin || '';
    var demos = [
        {
            id: 'curl', label: 'cURL', icon: 'bi-terminal',
            code: '# 1) 列出用户（把 YOUR_TOKEN 换成你创建的令牌）\n' +
                'curl -H "Authorization: Bearer YOUR_TOKEN" ' + base + '/api/adm/users\n\n' +
                '# 2) 浏览文件目录（path 为空表示数据根目录）\n' +
                'curl -H "Authorization: Bearer YOUR_TOKEN" "' + base + '/api/files?path="\n\n' +
                '# 3) 也可以改用 X-API-Token 请求头\n' +
                'curl -H "X-API-Token: YOUR_TOKEN" ' + base + '/api/adm/overview'
        },
        {
            id: 'js', label: 'JavaScript', icon: 'bi-braces',
            code: 'const TOKEN = "YOUR_TOKEN";\n' +
                'const BASE  = "' + base + '";\n\n' +
                'async function api(path, options = {}) {\n' +
                '  const res = await fetch(BASE + path, {\n' +
                '    ...options,\n' +
                '    headers: { "Authorization": "Bearer " + TOKEN,\n' +
                '               "Content-Type": "application/json" }\n' +
                '  });\n' +
                '  if (res.status === 401) throw new Error("令牌无效/过期/已撤销");\n' +
                '  if (res.status === 403) throw new Error("权限不足：检查角色与模块");\n' +
                '  return res.json();\n' +
                '}\n\n' +
                'api("/api/adm/users").then(d => console.log(d.users));'
        },
        {
            id: 'python', label: 'Python', icon: 'bi-file-code',
            code: 'import requests\n\n' +
                'TOKEN = "YOUR_TOKEN"\n' +
                'BASE  = "' + base + '"\n' +
                'HEADERS = {"Authorization": "Bearer " + TOKEN}\n\n' +
                'r = requests.get(BASE + "/api/adm/users", headers=HEADERS, timeout=10)\n' +
                'if r.status_code == 401: raise SystemExit("令牌无效/过期/已撤销")\n' +
                'if r.status_code == 403: raise SystemExit("权限不足：检查角色与模块")\n' +
                'r.raise_for_status()\n' +
                'print(r.json()["users"])'
        },
        {
            id: 'ps', label: 'PowerShell', icon: 'bi-window',
            code: '$token = "YOUR_TOKEN"\n' +
                '$base  = "' + base + '"\n' +
                '$headers = @{ Authorization = "Bearer $token" }\n\n' +
                '$users = Invoke-RestMethod -Uri "$base/api/adm/users" -Headers $headers\n' +
                '$users.users | Format-Table -AutoSize'
        }
    ];

    var html = '<div class="tok-guide">' +
        '<div class="tok-guide-lead">' +
        '<i class="bi bi-info-circle"></i><span>令牌用于脚本 / 定时任务 / 外部工具<b>免浏览器登录</b>调用本系统的 ' +
        '<code>/api/</code> 接口。创建时明文<b class="tok-guide-red">只显示一次</b>，请立即复制保存。' +
        '令牌受 <b>角色上限 ∩ 功能模块白名单 ∩ 后台接口权限表</b> 三重限制；' +
        '出于防提权考虑，令牌本身<b>不能</b>创建/管理令牌或修改权限，这类操作请在浏览器会话中完成。</span></div>';

    // 三步上手
    html += '<div class="tok-guide-steps">' +
        '<div class="tok-guide-step"><span class="tok-guide-num">1</span>' +
        '<div><b>新建令牌</b><small>右上角「新建令牌」，按需选角色、有效期与功能模块</small></div></div>' +
        '<div class="tok-guide-step"><span class="tok-guide-num">2</span>' +
        '<div><b>复制保存</b><small>创建成功后立即复制明文，关闭后无法再查看</small></div></div>' +
        '<div class="tok-guide-step"><span class="tok-guide-num">3</span>' +
        '<div><b>带上请求头调用</b><small>在请求头加 Authorization 或 X-API-Token</small></div></div>' +
        '</div>';

    // 请求头说明
    html += '<div class="tok-guide-auth">' +
        '<div class="tok-guide-auth-title"><i class="bi bi-key"></i> 两种认证请求头（二选一）</div>' +
        '<div class="tok-guide-auth-row"><code>Authorization: Bearer &lt;你的令牌&gt;</code>' +
        '<span class="tok-guide-or">或</span><code>X-API-Token: &lt;你的令牌&gt;</code></div>' +
        '<div class="tok-guide-auth-tip">令牌仅对 <code>/api/</code> 开头的接口生效；普通页面仍需浏览器登录。</div>' +
        '</div>';

    // 代码示例 Tab
    html += '<div class="tok-guide-code"><div class="tok-guide-code-head">' +
        '<span class="tok-guide-code-label"><i class="bi bi-code-square"></i> 调用示例</span>' +
        '<span class="tok-guide-tabs">';
    demos.forEach(function (d, i) {
        html += '<button type="button" class="tok-guide-tab' + (i === 0 ? ' active' : '') +
            '" data-guide-tab="' + d.id + '"><i class="bi ' + d.icon + '"></i> ' + d.label + '</button>';
    });
    html += '</span>' +
        '<button type="button" class="tok-guide-copy" data-guide-copy title="复制当前代码"><i class="bi bi-clipboard"></i> 复制</button>' +
        '</div>';
    demos.forEach(function (d, i) {
        html += '<pre class="tok-guide-pre' + (i === 0 ? ' active' : '') + '" data-guide-panel="' + d.id + '">' +
            _tokCode(d.code) + '</pre>';
    });
    html += '</div>';

    // 接口目录速查：从 /api/adm/apis 拉全量真实接口，前端本地搜索 + 分页
    html += '<div class="tok-guide-block"><div class="tok-guide-block-title">' +
        '<i class="bi bi-list-check"></i> 接口目录速查' +
        '<span class="tok-guide-iface-count" data-guide-iface-count></span></div>' +
        '<div class="tok-guide-search"><i class="bi bi-search"></i>' +
        '<input type="text" data-guide-iface-search placeholder="搜索接口：路径 / 说明 / 模块，例如 files、去重、token" autocomplete="off" spellcheck="false">' +
        '<button type="button" data-guide-iface-clear title="清空搜索"><i class="bi bi-x"></i></button></div>' +
        '<div class="adm-table-wrap"><table class="adm-table tok-guide-table"><thead><tr>' +
        '<th>方法</th><th>路径</th><th>说明</th><th>模块 / 级别</th><th style="width:64px">调试</th></tr></thead>' +
        '<tbody data-guide-iface-body><tr><td colspan="5" class="adm-hint" style="text-align:center;padding:14px">' +
        '<i class="bi bi-hourglass-split"></i> 正在加载接口目录…</td></tr></tbody></table></div>' +
        '<div class="tok-guide-auth-tip" data-guide-iface-tip>搜索结果实时过滤；未被授予的模块一律返回 403。' +
        '完整权限设置见左侧「接口模块」。</div></div>';

    // 权限规则 + 错误码 两栏
    html += '<div class="tok-guide-two">' +
        '<div class="tok-guide-block"><div class="tok-guide-block-title"><i class="bi bi-shield-check"></i> 权限如何判定</div>' +
        '<div class="tok-guide-rule">最终权限 = <b>角色上限</b> ∩ <b>模块白名单</b> ∩ <b>接口权限表</b></div>' +
        '<ul class="tok-guide-ul">' +
        '<li>角色：admin（全部）/ member（受限），不可超过创建者自身角色</li>' +
        '<li>模块白名单：勾选「全部模块」不限制；否则只能访问勾选的模块</li>' +
        '<li>接口权限表：后台「权限模块」对每个接口的角色设置仍生效</li>' +
        '<li>三者取交集，任一不满足即拒绝</li>' +
        '</ul></div>' +
        '<div class="tok-guide-block"><div class="tok-guide-block-title"><i class="bi bi-exclamation-diamond"></i> 常见状态码</div>' +
        '<ul class="tok-guide-ul">' +
        '<li><span class="tok-guide-code-inline">401</span> 未提供 / 无效 / 过期 / 已撤销的令牌</li>' +
        '<li><span class="tok-guide-code-inline">403</span> 角色不足，或该接口不在模块白名单内</li>' +
        '<li><span class="tok-guide-code-inline">400</span> 请求参数错误（如路径非法）</li>' +
        '<li><span class="tok-guide-code-inline">200</span> 成功，响应 JSON；分页接口含 <code>total</code></li>' +
        '</ul></div>' +
        '</div>';

    // FAQ
    html += '<details class="tok-guide-faq"><summary><i class="bi bi-question-circle"></i> 常见问题（点击展开）</summary>' +
        '<ul class="tok-guide-ul">' +
        '<li><b>明文忘了复制怎么办？</b>无法找回，只能撤销后重新创建一个。</li>' +
        '<li><b>为什么返回 403？</b>先用本页「模块权限」确认该接口所属模块已勾选，再确认角色是否为 admin。</li>' +
        '<li><b>令牌能改权限 / 建子令牌吗？</b>不能，所有令牌管理接口都禁止令牌访问，仅浏览器登录可用。</li>' +
        '<li><b>怎么停用令牌？</b>点列表里的「撤销」即时失效但保留记录，可恢复；「删除」则彻底移除。</li>' +
        '<li><b>令牌放前端安全吗？</b>不安全。令牌等同账号凭证，请只放在服务端脚本 / 环境变量中，不要写进网页。</li>' +
        '</ul></details>';

    html += '</div>';
    return html;
}

/* 接口目录：一次性拉全量真实接口，缓存在模块内；本地过滤 + 渲染上限，避免大 DOM */
var _tokIfaces = null;

async function _tokLoadIfaces() {
    if (_tokIfaces) return _tokIfaces;
    try {
        var d = await ADM.api('/api/adm/apis');
        _tokIfaces = (d.items || []).filter(function (r) { return !r.orphan; });
    } catch (e) {
        _tokIfaces = [];
    }
    return _tokIfaces;
}

function _tokRenderIfaces(guide, keyword) {
    var body = guide.querySelector('[data-guide-iface-body]');
    var cnt = guide.querySelector('[data-guide-iface-count]');
    if (!body) return;
    var q = (keyword || '').trim().toLowerCase();
    var rows = _tokIfaces || [];
    var matched = !q ? rows : rows.filter(function (r) {
        return (r.path || '').toLowerCase().indexOf(q) >= 0 ||
            (r.desc || '').toLowerCase().indexOf(q) >= 0 ||
            (r.module_name || '').toLowerCase().indexOf(q) >= 0 ||
            (r.method || '').toLowerCase().indexOf(q) >= 0;
    });
    var LIMIT = 200;  // DOM 上限：最多渲染 200 行，防止接口多时撑爆页面
    var shown = matched.slice(0, LIMIT);
    if (cnt) cnt.textContent = '共 ' + matched.length + ' 个' +
        (matched.length > LIMIT ? '（显示前 ' + LIMIT + ' 条，请输入关键词缩小范围）' : '');

    if (!matched.length) {
        body.innerHTML = '<tr><td colspan="5" class="adm-hint" style="text-align:center;padding:14px">' +
            '没有匹配的接口' + (q ? '（关键词：' + ADM.esc(keyword) + '）' : '') + '</td></tr>';
        return;
    }
    var html = '';
    shown.forEach(function (r, i) {
        html += '<tr>' +
            '<td><span class="tok-guide-method m-' + String(r.method || 'get').toLowerCase() + '">' +
            ADM.esc(r.method || 'GET') + '</span></td>' +
            '<td><code>' + ADM.esc(r.path || '') + '</code></td>' +
            '<td class="tok-guide-desc" title="' + ADM.esc(r.desc || '') + '">' +
            ADM.esc(r.desc || '—') + '</td>' +
            '<td class="adm-hint">' + ADM.esc(r.module_name || '其他') +
            (r.access_label ? ' · ' + ADM.esc(r.access_label) : '') + '</td>' +
            '<td><button type="button" class="tok-guide-try" data-iface-idx="' + i + '" title="填入参数并发送请求">' +
            '<i class="bi bi-play-fill"></i> 调试</button></td>' +
            '</tr>';
    });
    if (matched.length > LIMIT) {
        html += '<tr><td colspan="5" class="adm-hint" style="text-align:center;padding:10px">' +
            '还有 ' + (matched.length - LIMIT) + ' 条未显示，请输入关键词缩小范围</td></tr>';
    }
    body.innerHTML = html;

    // 调试按钮：把当前 shown 列表挂到 body 上供事件读取
    body._tokShown = shown;
    body.querySelectorAll('[data-iface-idx]').forEach(function (btn) {
        btn.addEventListener('click', function () {
            var r = shown[Number(btn.dataset.ifaceIdx)];
            if (r) _tokOpenTry(r);
        });
    });
}

/* 解析 Flask 路由里的路径参数：<path:fspath>、<int:id>、<token> → 参数名列表 */
function _tokPathParams(path) {
    var out = [];
    var re = /<(?:(?:[^:<>]+):)?([^<>]+)>/g;
    var m;
    while ((m = re.exec(path || '')) !== null) {
        if (out.indexOf(m[1]) < 0) out.push(m[1]);
    }
    return out;
}

/* 接口调试弹窗：填路径参数 / Query / Body / 令牌，真实发送请求 */
function _tokOpenTry(r) {
    var method = String(r.method || 'GET').toUpperCase();
    var pathParams = _tokPathParams(r.path);
    var isBody = method === 'POST' || method === 'PUT' || method === 'PATCH';
    var f = r.fields || {};
    var jsonFields = (f.json || []).filter(function (p) { return pathParams.indexOf(p) < 0; });
    var queryFields = (f.query || []).filter(function (p) { return pathParams.indexOf(p) < 0; });
    var formFields = (f.form || []).filter(function (p) { return pathParams.indexOf(p) < 0; });
    var paramHint = (r.params || []).filter(function (p) { return pathParams.indexOf(p) < 0; });
    var detected = jsonFields.length + queryFields.length + formFields.length;

    var html = '<div class="tok-try">' +
        '<div class="tok-try-bar"><span class="tok-guide-method m-' + method.toLowerCase() + '">' + method + '</span>' +
        '<code>' + ADM.esc(r.path || '') + '</code></div>' +
        (r.desc ? '<div class="tok-try-desc">' + ADM.esc(r.desc) + '</div>' : '') +
        '<div class="tok-try-tip"><i class="bi bi-shield-check"></i> ' +
        '浏览器已登录时会用当前会话直接调用；如需测试令牌权限，在下方填入令牌。' +
        '<b>注意：写操作（新增/删除/修改）会真实生效，请谨慎测试。</b></div>';

    // 令牌
    html += '<div class="adm-field"><label>访问令牌（可选）</label>' +
        '<input type="text" class="adm-input" data-try-token placeholder="留空 = 使用当前浏览器会话">' +
        '<span class="adm-field-hint">填明文令牌则带上 Authorization: Bearer；留空用浏览器 cookie 会话</span></div>';

    // 路径参数
    if (pathParams.length) {
        html += '<div class="tok-try-sec-title"><i class="bi bi-signpost-split"></i> 路径参数' +
            '<small>替换 URL 中的占位符</small></div><div class="tok-try-grid">';
        pathParams.forEach(function (p) {
            html += '<div class="adm-field"><label>' + ADM.esc(p) + '</label>' +
                '<input type="text" class="adm-input" data-try-path="' + ADM.esc(p) + '" placeholder="请输入 ' + ADM.esc(p) + '"></div>';
        });
        html += '</div>';
    }

    // 请求字段（自动检测）：GET/DELETE 走 Query，POST/PUT/PATCH 走 Body
    if (isBody) {
        if (jsonFields.length || formFields.length) {
            html += '<div class="tok-try-sec-title"><i class="bi bi-card-list"></i> 请求字段' +
                '<small>已从代码识别 ' + (jsonFields.length + formFields.length) + ' 个字段，填值后自动生成 JSON</small></div>';
            html += '<div class="tok-try-fields">';
            jsonFields.concat(formFields).forEach(function (p) {
                html += '<div class="adm-field"><label>' + ADM.esc(p) + '</label>' +
                    '<input type="text" class="adm-input" data-try-field="' + ADM.esc(p) + '" placeholder="留空则不发送（可填 true / 数字 / 文本 / JSON）"></div>';
            });
            html += '</div>';
            html += '<details class="tok-try-raw"><summary>高级：直接编辑原始 JSON</summary>' +
                '<textarea class="adm-textarea tok-try-body" data-try-body spellcheck="false" placeholder=\'{"key": "value"}\'></textarea>' +
                '<div class="tok-try-hint">在此直接编辑会覆盖上方字段表单生成的内容</div></details>';
        } else {
            html += '<div class="tok-try-sec-title"><i class="bi bi-braces"></i> 请求体 JSON' +
                '<small>未识别到字段，请手动填写</small></div>' +
                '<textarea class="adm-textarea tok-try-body" data-try-body spellcheck="false" placeholder=\'{"key": "value"}\'></textarea>';
        }
    } else {
        html += '<div class="tok-try-sec-title"><i class="bi bi-list-ul"></i> Query 参数' +
            '<small>' + (queryFields.length ? '已识别 ' + queryFields.length + ' 个字段' : '拼到 URL 问号后') + '</small>' +
            '<button type="button" class="tok-try-add" data-try-add-q><i class="bi bi-plus-lg"></i> 添加一行</button></div>' +
            '<div data-try-query></div>';
    }
    if (paramHint.length) {
        html += '<div class="tok-try-hint">路由占位参数：' +
            paramHint.map(function (p) { return '<code>' + ADM.esc(p) + '</code>'; }).join('、') + '</div>';
    }

    // 预览 + 结果
    html += '<div class="tok-try-sec-title"><i class="bi bi-link-45deg"></i> 请求预览</div>' +
        '<pre class="tok-try-preview" data-try-preview>—</pre>' +
        '<div class="tok-try-sec-title"><i class="bi bi-terminal"></i> 响应结果</div>' +
        '<div class="tok-try-result" data-try-result><span class="adm-hint">点「发送」后显示状态码、耗时与响应内容</span></div>';

    html += '</div>';

    ADM.modal({
        title: '接口调试', icon: 'bi-play-circle', size: 'big', noOk: true,
        cancelText: '关闭', html: html,
        footer: '<button class="adm-btn primary" data-try-send><i class="bi bi-send"></i> 发送请求</button>',
        onOpen: function (box) {
            var $ = function (s) { return box.querySelector(s); };
            var $$ = function (s) { return Array.prototype.slice.call(box.querySelectorAll(s)); };

            // Query 行
            function addQuery(k, v) {
                var wrap = $('[data-try-query]');
                if (!wrap) return;
                var row = document.createElement('div');
                row.className = 'tok-try-qrow';
                row.innerHTML = '<input type="text" class="adm-input" data-q-key placeholder="参数名" value="' +
                    ADM.esc(k || '') + '"><input type="text" class="adm-input" data-q-val placeholder="值" value="' +
                    ADM.esc(v || '') + '"><button type="button" class="tok-try-qdel" title="删除"><i class="bi bi-x"></i></button>';
                row.querySelector('[data-q-key]').addEventListener('input', updatePreview);
                row.querySelector('[data-q-val]').addEventListener('input', updatePreview);
                row.querySelector('.tok-try-qdel').addEventListener('click', function () {
                    row.remove(); updatePreview();
                });
                wrap.appendChild(row);
            }
            // 预填识别出的 query 字段
            (queryFields.length ? queryFields : ['']).forEach(function (k) { addQuery(k, ''); });
            var addBtn = $('[data-try-add-q]');
            if (addBtn) addBtn.addEventListener('click', function () { addQuery('', ''); });

            function buildUrl() {
                var url = r.path || '';
                // 替换路径参数（含 <path:xxx> 形式）
                url = url.replace(/<(?:(?:[^:<>]+):)?([^<>]+)>/g, function (full, name) {
                    var inp = box.querySelector('[data-try-path="' + name + '"]');
                    var val = inp ? inp.value.trim() : '';
                    return val ? encodeURIComponent(val).replace(/%2F/g, '/') : full;
                });
                if (!isBody) {
                    var qs = [];
                    $$('[data-try-query] .tok-try-qrow').forEach(function (row) {
                        var k = row.querySelector('[data-q-key]').value.trim();
                        var v = row.querySelector('[data-q-val]').value.trim();
                        if (k) qs.push(encodeURIComponent(k) + '=' + encodeURIComponent(v));
                    });
                    if (qs.length) url += (url.indexOf('?') >= 0 ? '&' : '?') + qs.join('&');
                }
                return url;
            }

            // 字段表单 → JSON。值尝试解析为 JSON 标量/结构，失败则当字符串
            function parseVal(s) {
                s = s.trim();
                if (s === '') return undefined;
                if (s === 'true') return true;
                if (s === 'false') return false;
                if (s === 'null') return null;
                if (/^-?\d+(\.\d+)?$/.test(s)) return Number(s);
                if ((s.charAt(0) === '{' && s.charAt(s.length - 1) === '}') ||
                    (s.charAt(0) === '[' && s.charAt(s.length - 1) === ']')) {
                    try { return JSON.parse(s); } catch (e) { return s; }
                }
                return s;
            }
            function buildBody() {
                var rawEl = $('[data-try-body]');
                var raw = rawEl ? rawEl.value.trim() : '';
                var fields = $$('[data-try-field]');
                // 原始 JSON 有内容则优先
                if (raw) return { raw: raw, obj: null };
                if (!fields.length) return { raw: '', obj: null };
                var obj = {};
                fields.forEach(function (inp) {
                    var v = parseVal(inp.value);
                    if (v !== undefined) obj[inp.getAttribute('data-try-field')] = v;
                });
                return { raw: JSON.stringify(obj), obj: obj };
            }
            function updatePreview() {
                var url = buildUrl();
                var line = method + ' ' + url;
                if (isBody) {
                    var b = buildBody().raw;
                    if (b) line += '\nContent-Type: application/json\n\n' + b;
                }
                $('[data-try-preview]').textContent = line;
            }
            $$('[data-try-path]').forEach(function (i) { i.addEventListener('input', updatePreview); });
            $$('[data-try-field]').forEach(function (i) { i.addEventListener('input', updatePreview); });
            var bodyEl = $('[data-try-body]');
            if (bodyEl) bodyEl.addEventListener('input', updatePreview);
            updatePreview();

            var sendBtn = $('[data-try-send]');
            sendBtn.addEventListener('click', async function () {
                var url = buildUrl();
                if (url.indexOf('<') >= 0) {
                    ADM.toast('请先填写所有路径参数', 'warn'); return;
                }
                var headers = {};
                var token = ($('[data-try-token]') || {}).value || '';
                if (token.trim()) headers['Authorization'] = 'Bearer ' + token.trim();
                var opts = { method: method, headers: headers, credentials: 'same-origin' };
                if (isBody) {
                    var built = buildBody();
                    var raw = built.raw;
                    if (raw) {
                        try { JSON.parse(raw); }
                        catch (e) { ADM.toast('请求体不是合法 JSON：' + e.message, 'err'); return; }
                        headers['Content-Type'] = 'application/json';
                        opts.body = raw;
                    }
                }
                var result = $('[data-try-result]');
                sendBtn.disabled = true;
                result.innerHTML = '<span class="adm-hint"><i class="bi bi-hourglass-split"></i> 请求中…</span>';
                var t0 = performance.now();
                try {
                    var res = await fetch(url, opts);
                    var ms = Math.round(performance.now() - t0);
                    var text = await res.text();
                    var shownText = text;
                    try { shownText = JSON.stringify(JSON.parse(text), null, 2); } catch (e) { }
                    if (shownText.length > 20000) shownText = shownText.slice(0, 20000) + '\n…（已截断，共 ' + text.length + ' 字符）';
                    var tone = res.ok ? 'ok' : 'err';
                    result.innerHTML = '<div class="tok-try-status"><span class="tok-code-inline ' + tone + '">' +
                        res.status + ' ' + ADM.esc(res.statusText || '') + '</span>' +
                        '<span class="adm-hint">' + ms + ' ms · ' + ADM.esc(url) + '</span></div>' +
                        '<pre class="tok-try-response">' + ADM.esc(shownText) + '</pre>';
                } catch (e) {
                    result.innerHTML = '<div class="tok-try-status"><span class="tok-code-inline err">请求失败</span></div>' +
                        '<pre class="tok-try-response">' + ADM.esc((e && e.message) || String(e)) + '</pre>';
                } finally {
                    sendBtn.disabled = false;
                }
            });
        }
    });
}

function _tokBindIfaces(guide) {
    var input = guide.querySelector('[data-guide-iface-search]');
    var clear = guide.querySelector('[data-guide-iface-clear]');
    var tip = guide.querySelector('[data-guide-iface-tip]');
    if (!input) return;
    _tokLoadIfaces().then(function () {
        _tokRenderIfaces(guide, input.value);
    });
    var timer = 0;
    input.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(function () { _tokRenderIfaces(guide, input.value); }, 120);
    });
    if (clear) clear.addEventListener('click', function () {
        input.value = '';
        _tokRenderIfaces(guide, '');
        input.focus();
    });
}

async function refreshTokens(el) {
    var data = await ADM.api('/api/adm/tokens');
    var tokens = data.tokens || [];
    _tokTokens = tokens;
    var active = tokens.filter(function (t) { return !t.revoked && (!t.expires_at || Date.now() / 1000 <= t.expires_at); }).length;

    var html = '<div class="adm-section">' +
        ADM.sectionHead('bi-key', 'API 访问令牌',
            '<button class="adm-btn primary" data-tok-act="create"><i class="bi bi-plus-lg"></i> 新建令牌</button>') +
        '<div class="adm-stat-grid">' +
        ADM.stat('bi-key', '令牌总数', tokens.length, '含已撤销 / 已过期') +
        ADM.stat('bi-check-circle', '有效中', active, '可正常调用 API') +
        '</div></div>';

    html += '<div class="adm-section">' +
        ADM.sectionHead('bi-info-circle', '使用说明书 / Demo') +
        _tokGuideHtml() +
        '</div>';

    html += '<div class="adm-section">' + ADM.sectionHead('bi-list-ul', '令牌列表');
    if (!tokens.length) {
        html += '<div class="adm-card"><div class="adm-hint">还没有令牌，点右上角「新建令牌」创建一个。</div></div>';
    } else {
        html += '<div class="adm-table-wrap"><table class="adm-table"><thead><tr>' +
            '<th>备注名</th><th>前缀</th><th>角色</th><th>模块权限</th><th>状态</th>' +
            '<th>创建</th><th>到期</th><th>最近使用</th><th>次数</th><th>操作</th>' +
            '</tr></thead><tbody>';
        tokens.forEach(function (t) {
            html += '<tr>' +
                '<td><span class="adm-cell-strong">' + ADM.esc(t.name || '（未命名）') + '</span></td>' +
                '<td><code>' + ADM.esc(t.prefix) + '…</code></td>' +
                '<td>' + (t.role === 'admin' ? ADM.badge('管理员', 'info') : ADM.badge('协作者', 'mute')) + '</td>' +
                '<td>' + _tokScopeLabel(t) + '</td>' +
                '<td>' + _tokState(t) + '</td>' +
                '<td class="adm-hint">' + ADM.esc(_tokFmtTime(t.created_at)) + '</td>' +
                '<td class="adm-hint">' + (t.expires_at ? ADM.esc(_tokFmtTime(t.expires_at)) : '永不过期') + '</td>' +
                '<td class="adm-hint">' + ADM.esc(_tokFmtTime(t.last_used_at)) +
                    (t.last_used_ip ? '<br>' + ADM.esc(t.last_used_ip) : '') + '</td>' +
                '<td>' + (t.use_count || 0) + '</td>' +
                '<td><div class="adm-btn-row">' +
                '<button class="adm-btn sm" data-tok-act="rename" data-id="' + t.id + '" data-name="' + ADM.esc(t.name || '') + '" title="修改备注名"><i class="bi bi-pencil"></i></button>' +
                '<button class="adm-btn sm" data-tok-act="scopes" data-id="' + t.id + '" title="修改模块权限"><i class="bi bi-diagram-3"></i></button>' +
                (t.revoked
                    ? '<button class="adm-btn sm" data-tok-act="restore" data-id="' + t.id + '">恢复</button>'
                    : '<button class="adm-btn sm" data-tok-act="revoke" data-id="' + t.id + '">撤销</button>') +
                '<button class="adm-btn sm danger" data-tok-act="del" data-id="' + t.id + '"><i class="bi bi-trash"></i></button>' +
                '</div></td>' +
                '</tr>';
        });
        html += '</tbody></table></div>';
    }
    html += '</div>';
    el.innerHTML = html;

    el.querySelectorAll('[data-tok-act]').forEach(function (btn) {
        btn.addEventListener('click', function () { handleTokAction(el, btn); });
    });

    // 说明书：多语言示例 Tab 切换 + 复制当前代码
    var guide = el.querySelector('.tok-guide');
    if (guide) {
        guide.querySelectorAll('[data-guide-tab]').forEach(function (tab) {
            tab.addEventListener('click', function () {
                var id = tab.dataset.guideTab;
                guide.querySelectorAll('[data-guide-tab]').forEach(function (t) {
                    t.classList.toggle('active', t === tab);
                });
                guide.querySelectorAll('[data-guide-panel]').forEach(function (p) {
                    p.classList.toggle('active', p.dataset.guidePanel === id);
                });
            });
        });
        var copyBtn = guide.querySelector('[data-guide-copy]');
        if (copyBtn) copyBtn.addEventListener('click', function () {
            var panel = guide.querySelector('[data-guide-panel].active');
            var text = panel ? panel.textContent : '';
            ADM.copy(text);
            ADM.toast('示例已复制，记得把 YOUR_TOKEN 换成你的令牌', 'ok');
        });
        _tokBindIfaces(guide);
    }
}

async function handleTokAction(el, btn) {
    var act = btn.dataset.tokAct;
    var id = btn.dataset.id;

    if (act === 'create') {
        var fields = [
            { name: 'name', label: '备注名', placeholder: '例如：备份脚本 / 手机自动化', hint: '便于识别这个令牌的用途' },
            { name: 'role', label: '权限角色', type: 'select', value: 'admin',
                options: [{ value: 'admin', label: '管理员（角色上限）' }, { value: 'member', label: '协作者（角色上限）' }],
                hint: '令牌角色不能超过你自身的角色；具体能访问哪些接口还看下面的模块权限' },
            { name: 'ttl_days', label: '有效期（天）', type: 'number', value: 0,
                hint: '0 = 永不过期；建议按需设置，用完及时撤销' }
        ];
        var html = '<div class="adm-fields">' +
            fields.map(function (f) { return ADM.fieldHtml(f); }).join('') + _tokScopeHtml([]) + '</div>';
        var ok = await ADM.modal({
            title: '新建 API 令牌', icon: 'bi-key', okText: '创建令牌',
            html: html, onOpen: _tokBindScope,
            onOk: async function (box) {
                var form = ADM.readForm(box);
                if (!(form.name || '').trim()) { ADM.toast('请填写备注名', 'warn'); return false; }
                var scopes = _tokReadScopes(box);
                if (!box.querySelector('[name="tokScopeAll"]').checked && !scopes.length) {
                    ADM.toast('请至少勾选一个功能模块', 'warn'); return false;
                }
                var d = await ADM.api('/api/adm/tokens/create', {
                    method: 'POST',
                    body: { name: form.name, role: form.role, ttl_days: form.ttl_days, scopes: scopes }
                });
                _tokShowSecret(d.token, d.info);
                return true;
            }
        });
        await refreshTokens(el);
        return;
    }

    if (act === 'rename') {
        var ok2 = await ADM.modal({
            title: '修改备注名', icon: 'bi-pencil',
            html: '<div class="adm-fields">' + ADM.fieldHtml({ name: 'name', label: '备注名', value: btn.dataset.name || '' }) + '</div>',
            onOk: async function (box) {
                var f = ADM.readForm(box);
                await ADM.api('/api/adm/tokens/rename', { method: 'POST', body: { id: Number(id), name: f.name } });
                ADM.toast('已修改', 'ok');
                return true;
            }
        });
        if (ok2) await refreshTokens(el);
        return;
    }

    if (act === 'scopes') {
        var cur = _tokTokens.find(function (t) { return String(t.id) === String(id); }) || {};
        var okScope = await ADM.modal({
            title: '设置模块权限', icon: 'bi-diagram-3', okText: '保存',
            html: '<div class="adm-hint" style="margin-bottom:10px;color:var(--adm-text-dim)">' +
                '令牌：' + ADM.esc(cur.name || '') + '（' + ADM.esc(cur.prefix || '') + '…）</div>' +
                '<div class="adm-fields">' + _tokScopeHtml(cur.scopes || []) + '</div>',
            onOpen: _tokBindScope,
            onOk: async function (box) {
                var scopes = _tokReadScopes(box);
                if (!box.querySelector('[name="tokScopeAll"]').checked && !scopes.length) {
                    ADM.toast('请至少勾选一个功能模块', 'warn'); return false;
                }
                await ADM.api('/api/adm/tokens/scopes', {
                    method: 'POST', body: { id: Number(id), scopes: scopes }
                });
                ADM.toast('已更新模块权限', 'ok');
                return true;
            }
        });
        if (okScope) await refreshTokens(el);
        return;
    }

    if (act === 'revoke') {
        var c1 = await ADM.confirm('撤销令牌', '撤销后该令牌立即失效，记录保留。之后可以恢复。', '确认撤销');
        if (!c1) return;
        await ADM.api('/api/adm/tokens/revoke', { method: 'POST', body: { id: Number(id), revoked: true } });
        ADM.toast('已撤销', 'ok');
        await refreshTokens(el);
        return;
    }

    if (act === 'restore') {
        await ADM.api('/api/adm/tokens/revoke', { method: 'POST', body: { id: Number(id), revoked: false } });
        ADM.toast('已恢复', 'ok');
        await refreshTokens(el);
        return;
    }

    if (act === 'del') {
        var c2 = await ADM.confirm('删除令牌', '彻底删除该令牌记录，不可恢复。', '确认删除');
        if (!c2) return;
        await ADM.api('/api/adm/tokens/delete', { method: 'POST', body: { id: Number(id) } });
        ADM.toast('已删除', 'ok');
        await refreshTokens(el);
    }
}

/* 创建成功后展示一次性明文，带复制按钮 */
function _tokShowSecret(token, info) {
    ADM.modal({
        title: '令牌已创建', icon: 'bi-check-circle', okText: '我已保存', cancelText: '关闭',
        html: '<div class="adm-hint" style="line-height:1.7;color:var(--adm-text-dim)">' +
            '请立即复制下面的令牌并妥善保存 —— ' +
            '<b style="color:#dc2626">明文只显示这一次，关闭后无法再次查看。</b></div>' +
            '<div class="adm-field" style="margin-top:12px"><label>令牌（备注：' + ADM.esc(info.name || '') + '）</label>' +
            '<textarea class="adm-textarea" id="tokSecret" readonly style="word-break:break-all">' + ADM.esc(token) + '</textarea>' +
            '<span class="adm-field-hint">请求头写法：Authorization: Bearer &lt;令牌&gt;</span></div>',
        footer: '<button class="adm-btn" data-tok-copy><i class="bi bi-clipboard"></i> 复制令牌</button>',
        onOpen: function (box) {
            var copyBtn = box.querySelector('[data-tok-copy]');
            if (copyBtn) copyBtn.addEventListener('click', function () {
                var ta = box.querySelector('#tokSecret');
                ADM.copy(ta ? ta.value : '');
            });
        }
    });
}
