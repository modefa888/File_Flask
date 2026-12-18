/* 后台管理：联网搜索设置 —— 默认引擎 / 每页条数 / 超时 / 开关，并可直接测试搜索。
 * 配置读写走 /api/ai/web_search/config（落在 store_meta），与 IDE「联网搜索」面板共用。
 * 修改默认值后，IDE 面板在未单独选引擎时会跟随这里的设置。 */
ADM.modules.push({
    id: 'websearch',
    name: '联网搜索',
    subtitle: '搜索引擎 / 条数 / 超时设置与测试',
    icon: 'bi-globe2',
    async load(el) {
        WBS.el = el;
        await wbsRefresh();
    }
});

var WBS = { el: null, cfg: null };

var WBS_ENGINES = [
    { id: 'auto', name: '自动', desc: '优先最快可用：首页 Bing、翻页 360，失败自动回退' },
    { id: 'bing', name: 'Bing', desc: '微软 Bing 网页搜索（当前网络翻页会回退 360）' },
    { id: '360', name: '360 搜索', desc: '360 搜索，可稳定分页' },
    { id: 'ddg', name: 'DuckDuckGo', desc: 'DuckDuckGo；部分网络不可用，自动回退其它引擎' }
];

async function wbsRefresh() {
    var el = WBS.el;
    if (!el) return;
    el.innerHTML = ADM.loading('读取联网搜索设置…');
    var cfg = null, err = '';
    try {
        var d = await ADM.api('/api/ai/web_search/config');
        cfg = d.config || d;
    } catch (e) {
        err = (e && e.message) || String(e);
    }
    WBS.cfg = cfg;
    wbsRender(err);
}

function wbsEngineName(id) {
    var e = WBS_ENGINES.find(function (x) { return x.id === id; });
    return e ? e.name : (id || '-');
}

function wbsRender(err) {
    var el = WBS.el;
    var cfg = WBS.cfg || {};
    var html = '';

    if (err) {
        html += '<div class="adm-section"><div class="adm-card" style="padding:14px 16px;color:#fca5a5">' +
            '读取设置失败：' + ADM.esc(err) + '</div></div>';
    }

    /* ---- 总览 ---- */
    html += '<div class="adm-section">' + ADM.sectionHead('bi-globe2', '联网搜索总览',
        '<span class="adm-hint">配置存于 store.db（websearch.config），IDE 面板与 AI 联网共用</span>') +
        '<div class="adm-stat-grid">';
    html += ADM.stat('bi-toggles', '功能状态', cfg.enabled === false ? '已关闭' : '已开启',
        cfg.enabled === false ? '搜索接口当前拒绝请求' : '搜索接口正常可用');
    html += ADM.stat('bi-sliders2', '默认引擎', ADM.esc(wbsEngineName(cfg.engine)),
        '未单独指定引擎时采用');
    html += ADM.stat('bi-list-ol', '每页条数', (cfg.max_results || 10),
        '单次搜索返回的结果数');
    html += ADM.stat('bi-stopwatch', '超时预算', (cfg.deadline || 12) + ' 秒',
        '单次搜索最长时间');
    html += '</div></div>';

    /* ---- 设置表单 ---- */
    var engineOpts = WBS_ENGINES.map(function (e) {
        var on = (cfg.engine === e.id) ? ' selected' : '';
        return '<option value="' + ADM.esc(e.id) + '"' + on + '>' + ADM.esc(e.name) + '</option>';
    }).join('');

    html += '<div class="adm-section">' + ADM.sectionHead('bi-sliders2', '搜索设置',
        '<span class="adm-hint">修改后点「保存设置」生效</span>') +
        '<div class="adm-card"><div class="adm-form">' +
        '<div class="adm-setting-row">' +
        '<div class="adm-setting-text">' +
        '<div class="adm-setting-title">启用联网搜索</div>' +
        '<div class="adm-hint">关闭后，IDE 联网搜索与 AI 联网工具都会拒绝搜索请求。</div>' +
        '</div>' +
        '<label class="adm-switch"><input type="checkbox" id="wbsEnabled"' +
        (cfg.enabled !== false ? ' checked' : '') + '></label>' +
        '</div>' +
        '<div class="adm-form-grid">' +
        '<div class="adm-field"><label>默认搜索引擎</label>' +
        '<select class="adm-select" id="wbsEngine">' + engineOpts + '</select>' +
        '<div class="adm-hint">IDE 面板未在本机单独选引擎时，使用此默认；auto 会自动择优与回退。</div>' +
        '</div>' +
        '<div class="adm-field"><label>每页结果条数（1~10）</label>' +
        '<input class="adm-input" id="wbsMax" type="number" min="1" max="10" value="' +
        ADM.esc(String(cfg.max_results == null ? 10 : cfg.max_results)) + '">' +
        '</div>' +
        '<div class="adm-field"><label>超时预算（5~30 秒）</label>' +
        '<input class="adm-input" id="wbsDeadline" type="number" min="5" max="30" step="1" value="' +
        ADM.esc(String(cfg.deadline == null ? 12 : cfg.deadline)) + '">' +
        '</div>' +
        '</div>' +
        '<div style="margin-top:12px;display:flex;gap:8px;align-items:center">' +
        '<button class="adm-btn primary" id="wbsSave" type="button">' +
        '<i class="bi bi-check2"></i> 保存设置</button>' +
        '<button class="adm-btn ghost" id="wbsReset" type="button">' +
        '<i class="bi bi-arrow-counterclockwise"></i> 恢复默认</button>' +
        '</div>' +
        '</div></div></div>';

    /* ---- 引擎说明 ---- */
    html += '<div class="adm-section">' + ADM.sectionHead('bi-info-circle', '引擎说明') +
        '<div class="adm-card"><div class="adm-kv">';
    WBS_ENGINES.forEach(function (e) {
        html += '<dt>' + ADM.esc(e.name) + ' <span class="adm-hint">(' + ADM.esc(e.id) + ')</span></dt>' +
            '<dd>' + ADM.esc(e.desc) + '</dd>';
    });
    html += '</div></div></div>';

    /* ---- 测试搜索 ---- */
    html += '<div class="adm-section">' + ADM.sectionHead('bi-search', '测试搜索',
        '<span class="adm-hint">用当前配置实搜一次，检查引擎与网络是否正常</span>') +
        '<div class="adm-card">' +
        '<div style="display:flex;gap:8px;align-items:center">' +
        '<input class="adm-input" id="wbsQ" placeholder="输入关键词，例如：空姐" spellcheck="false" style="max-width:360px">' +
        '<button class="adm-btn primary" id="wbsGo" type="button">' +
        '<i class="bi bi-search"></i> 搜索</button>' +
        '</div>' +
        '<div id="wbsResult" style="margin-top:12px"></div>' +
        '</div></div>';

    el.innerHTML = html;

    el.querySelector('#wbsSave').addEventListener('click', wbsSave);
    el.querySelector('#wbsReset').addEventListener('click', wbsReset);
    var q = el.querySelector('#wbsQ');
    q.addEventListener('keydown', function (e) { if (e.key === 'Enter') wbsTest(); });
    el.querySelector('#wbsGo').addEventListener('click', wbsTest);
}

async function wbsSave() {
    var el = WBS.el;
    var body = {
        enabled: !!(el.querySelector('#wbsEnabled').checked),
        engine: el.querySelector('#wbsEngine').value,
        max_results: parseInt(el.querySelector('#wbsMax').value, 10),
        deadline: parseFloat(el.querySelector('#wbsDeadline').value)
    };
    if (isNaN(body.max_results) || body.max_results < 1 || body.max_results > 10) {
        ADM.toast('每页条数需在 1~10 之间', 'warn'); return;
    }
    if (isNaN(body.deadline) || body.deadline < 5 || body.deadline > 30) {
        ADM.toast('超时预算需在 5~30 秒之间', 'warn'); return;
    }
    try {
        await ADM.api('/api/ai/web_search/config', { method: 'POST', body: body });
        ADM.toast('设置已保存', 'ok');
        await wbsRefresh();
    } catch (e) {
        ADM.toast((e && e.message) || String(e), 'err');
    }
}

async function wbsReset() {
    var ok = await ADM.confirm('恢复默认设置',
        '把引擎恢复为「自动」、每页 10 条、超时 12 秒并重新启用联网搜索？', '恢复默认');
    if (!ok) return;
    try {
        await ADM.api('/api/ai/web_search/config', {
            method: 'POST',
            body: { enabled: true, engine: 'auto', max_results: 10, deadline: 12 }
        });
        ADM.toast('已恢复默认设置', 'ok');
        await wbsRefresh();
    } catch (e) {
        ADM.toast((e && e.message) || String(e), 'err');
    }
}

function wbsEsc(s) { return ADM.esc(s == null ? '' : s); }

async function wbsTest() {
    var el = WBS.el;
    var q = (el.querySelector('#wbsQ').value || '').trim();
    var out = el.querySelector('#wbsResult');
    if (!q) { ADM.toast('请输入关键词', 'warn'); return; }
    out.innerHTML = ADM.loading('正在搜索「' + wbsEsc(q) + '」…');
    try {
        var d = await ADM.api('/api/ai/web_search?query=' + encodeURIComponent(q));
        var results = d.results || [];
        var engine = d.engine_used || d.engine || '-';
        var h = '<div class="adm-hint" style="margin-bottom:8px">' +
            '关键词「' + wbsEsc(q) + '」· 实际引擎：' +
            ADM.badge(engine, 'ok') + ' · 返回 ' + results.length + ' 条</div>';
        h += '<div class="adm-kv">';
        results.forEach(function (r, i) {
            if (r.error) {
                h += '<dt>' + (i + 1) + '.</dt><dd style="color:#fca5a5">' + wbsEsc(r.error) + '</dd>';
                return;
            }
            var title = r.title || r.href || '-';
            var link = /^https?:\/\//i.test(r.href || '')
                ? ' <a href="' + wbsEsc(r.href) + '" target="_blank" rel="noopener">' +
                  '<i class="bi bi-box-arrow-up-right"></i></a>'
                : '';
            h += '<dt>' + (i + 1) + '.</dt><dd>' + wbsEsc(title) + link +
                (r.body ? '<div class="adm-hint">' + wbsEsc(r.body.slice(0, 140)) + '</div>' : '') + '</dd>';
        });
        h += '</div>';
        out.innerHTML = h;
    } catch (e) {
        out.innerHTML = '<div class="adm-card" style="padding:12px;color:#fca5a5">' +
            '搜索失败：' + wbsEsc((e && e.message) || e) + '</div>';
    }
}
