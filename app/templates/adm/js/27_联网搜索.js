/* 后台管理：联网搜索设置 —— 默认引擎 / 每页条数 / 超时 / 开关，并可直接测试搜索。
 * 配置读写走 /api/web_search/config（落在 store_meta），与 IDE「联网搜索」面板共用。
 * 修改默认值后，IDE 面板在未单独选引擎时会跟随这里的设置。 */
ADM.modules.push({
    id: 'websearch',
    name: '联网搜索',
    subtitle: '搜索引擎 / 各引擎独立设置 / 条数 / 超时与测试',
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
    { id: 'searxng', name: 'SearXNG', desc: '本地自建 SearXNG 聚合搜索（Bing / 360）' },
    { id: 'google', name: 'Google', desc: 'Google 自定义搜索：JSON API（需 API Key + CX）或网页搜索爬虫（免 Key）' }
];

var WBS_CFG_ENGINES = ['bing', '360', 'searxng', 'google'];
var WBS_ENGINE_DEFAULTS = {
    bing:     { enabled: true, priority: 1, timeout: 0, proxy_mode: 'global', proxy_url: '' },
    '360':    { enabled: true, priority: 1, timeout: 0, proxy_mode: 'global', proxy_url: '' },
    searxng:  { enabled: true, priority: 1, timeout: 0, proxy_mode: 'global', proxy_url: '', base_url: '' },
    google:   { enabled: false, priority: 1, timeout: 0, proxy_mode: 'global', proxy_url: '', mode: 'api', api_key: '', cx: '' }
};

function wbsEngCfg(cfg, id) {
    var saved = (cfg && cfg.engine_settings && cfg.engine_settings[id]) || {};
    return Object.assign({}, WBS_ENGINE_DEFAULTS[id] || {}, saved);
}

function wbsEngineDesc(id) {
    var e = WBS_ENGINES.find(function (x) { return x.id === id; });
    return e ? e.desc : '';
}

function wbsProxyOptions(current) {
    var opts = [
        ['global', '跟随全局'],
        ['system', '系统代理'],
        ['none', '直连'],
        ['custom', '自定义']
    ];
    return opts.map(function (o) {
        return '<option value="' + o[0] + '"' + (current === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
    }).join('');
}

async function wbsRefresh() {
    var el = WBS.el;
    if (!el) return;
    el.innerHTML = ADM.loading('读取联网搜索设置…');
    var cfg = null, err = '';
    try {
        var d = await ADM.api('/api/web_search/config');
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
    var pm = cfg.proxy_mode || 'system';
    var proxyLabel = pm === 'custom' ? '自定义' : (pm === 'none' ? '直连' : '系统代理');
    var proxySub = pm === 'custom' ? (cfg.proxy_url || '未填写地址')
        : (pm === 'none' ? '忽略系统环境变量' : '跟随系统环境变量');
    html += ADM.stat('bi-router', '网络代理', proxyLabel, proxySub);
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
        /* 代理设置 */
        '<div class="adm-setting-row" style="margin-top:14px">' +
        '<div class="adm-setting-text">' +
        '<div class="adm-setting-title">网络代理</div>' +
        '<div class="adm-hint">系统代理=跟随服务器环境变量；直连=忽略系统代理；' +
        '自定义=用下面填写的代理地址。当前网络若缓存了搜索结果或用不了某引擎，可切「直连」或换代理试试。</div>' +
        '</div></div>' +
        '<div class="adm-form-grid">' +
        '<div class="adm-field"><label>代理模式</label>' +
        '<select class="adm-select" id="wbsProxyMode">' +
        '<option value="system"' + (pm === 'system' ? ' selected' : '') + '>系统代理（默认）</option>' +
        '<option value="none"' + (pm === 'none' ? ' selected' : '') + '>直连（不用代理）</option>' +
        '<option value="custom"' + (pm === 'custom' ? ' selected' : '') + '>自定义代理</option>' +
        '</select></div>' +
        '<div class="adm-field"><label>代理地址（自定义模式必填）</label>' +
        '<input class="adm-input" id="wbsProxyUrl" value="' + ADM.esc(cfg.proxy_url || '') +
        '" placeholder="http://127.0.0.1:7890" spellcheck="false">' +
        '<div class="adm-hint">支持 http / https 代理（可只填 host:port，默认按 http 处理）；' +
        'Clash / V2Ray 的 HTTP 混合端口填法如上。</div>' +
        '</div>' +
        '</div>' +
        '<div style="margin-top:12px;display:flex;gap:8px;align-items:center">' +
        '<span class="adm-hint"><i class="bi bi-check2-circle"></i> 修改后自动保存</span>' +
        '<button class="adm-btn ghost" id="wbsReset" type="button">' +
        '<i class="bi bi-arrow-counterclockwise"></i> 恢复默认</button>' +
        '</div>' +
        '</div></div></div>';

    /* ---- 各引擎独立设置（Tab 切换） ---- */
    var sxPanel = '<div class="adm-card" style="margin-bottom:14px;padding:12px 14px">' +
        '<div id="wbsSxState" class="adm-hint">正在检测 SearXNG 环境…</div>' +
        '<div id="wbsSxLogWrap" style="display:none;margin-top:8px">' +
        '<button class="adm-btn sm ghost" id="wbsSxLogToggle" type="button"><i class="bi bi-terminal"></i> 查看最近日志</button>' +
        '<pre id="wbsSxLog" class="adm-cell-mono" style="display:none;max-height:220px;overflow:auto;margin-top:8px;padding:10px;background:rgba(0,0,0,.18);border-radius:8px;font-size:11.5px;white-space:pre-wrap;word-break:break-all"></pre>' +
        '</div>' +
        '<div class="adm-btn-row" style="margin-top:10px;flex-wrap:wrap;gap:8px">' +
        '<button class="adm-btn sm" id="wbsSxRefresh" type="button"><i class="bi bi-arrow-clockwise"></i> 刷新状态</button>' +
        '<button class="adm-btn sm primary" id="wbsSxInstall" type="button"><i class="bi bi-download"></i> 一键安装 / 修复</button>' +
        '<button class="adm-btn sm" id="wbsSxStart" type="button"><i class="bi bi-play-circle"></i> 启动</button>' +
        '<button class="adm-btn sm danger" id="wbsSxStop" type="button"><i class="bi bi-stop-circle"></i> 停止</button>' +
        '<button class="adm-btn sm" id="wbsSxRestart" type="button"><i class="bi bi-arrow-repeat"></i> 重启</button>' +
        '<button class="adm-btn sm ghost" id="wbsSxFill" type="button"><i class="bi bi-clipboard-check"></i> 填入地址</button>' +
        '</div>' +
        '<div id="wbsSxJob" class="adm-hint" style="margin-top:8px;white-space:pre-line"></div>' +
        '</div>';
    var engineTabIcons = {
        bing: 'bi-search', '360': 'bi-globe2', searxng: 'bi-router', google: 'bi-google'
    };
    var engineTabs = WBS_CFG_ENGINES.map(function (id) {
        var ec = wbsEngCfg(cfg, id);
        var p = 'wbsEng-' + id + '-';
        var content = (id === 'searxng' ? sxPanel : '') + '<div class="adm-form">' +
            '<div class="adm-setting-row">' +
            '<div class="adm-setting-text">' +
            '<div class="adm-setting-title">' + ADM.esc(wbsEngineName(id)) + '</div>' +
            '<div class="adm-hint">' + ADM.esc(wbsEngineDesc(id)) + '</div>' +
            '</div>' +
            '<label class="adm-switch"><input type="checkbox" id="' + p + 'enabled"' +
            (ec.enabled ? ' checked' : '') + '></label>' +
            '</div>' +
            '<div class="adm-form-grid">' +
            '<div class="adm-field"><label>优先级（0~9，越小越先）</label>' +
            '<input class="adm-input" type="number" min="0" max="9" id="' + p + 'priority" value="' +
            ADM.esc(String(ec.priority)) + '"></div>' +
            '<div class="adm-field"><label>单次超时（0=用全局，1~15 秒）</label>' +
            '<input class="adm-input" type="number" min="0" max="15" step="1" id="' + p + 'timeout" value="' +
            ADM.esc(String(ec.timeout)) + '"></div>' +
            '<div class="adm-field"><label>代理模式</label>' +
            '<select class="adm-select" id="' + p + 'proxyMode">' + wbsProxyOptions(ec.proxy_mode) + '</select></div>' +
            '<div class="adm-field"><label>代理地址（自定义时必填）</label>' +
            '<input class="adm-input" id="' + p + 'proxyUrl" value="' + ADM.esc(ec.proxy_url || '') +
            '" placeholder="http://127.0.0.1:7890" spellcheck="false"></div>' +
            (id === 'searxng'
                ? '<div class="adm-field"><label>SearXNG 服务地址</label>' +
                  '<input class="adm-input" id="' + p + 'baseUrl" value="' + ADM.esc(ec.base_url || '') +
                  '" placeholder="http://127.0.0.1:8081" spellcheck="false"></div>'
                : '') +
            (id === 'google'
                ? '<div class="adm-field"><label>搜索方式</label>' +
                  '<select class="adm-select" id="' + p + 'mode">' +
                  '<option value="api"' + ((ec.mode || 'api') === 'api' ? ' selected' : '') + '>JSON API（官方接口，需 API Key + CX）</option>' +
                  '<option value="crawler"' + (ec.mode === 'crawler' ? ' selected' : '') + '>网页搜索爬虫（抓取搜索结果页，免 API Key）</option>' +
                  '</select>' +
                  '<div class="adm-hint">网页搜索爬虫直接抓取 Google 结果页，无需 API Key；受网络与风控影响，失败时可切回 JSON API 或换代理。</div></div>' +
                  '<div class="adm-field"><label>Google API Key</label>' +
                  '<input class="adm-input" id="' + p + 'apiKey" type="password" value="' +
                  ADM.esc(ec.api_key || '') + '" placeholder="留空表示不修改" autocomplete="off">' +
                  '<div class="adm-hint">个人使用：在 Google Cloud 启用 Custom Search API 并创建密钥；保存后显示掩码。</div></div>' +
                  '<div class="adm-field"><label>搜索引擎 ID（CX）</label>' +
                  '<input class="adm-input" id="' + p + 'cx" value="' + ADM.esc(ec.cx || '') +
                  '" placeholder="xxxxxxxxxx:yyyyyyyyyyy" spellcheck="false"></div>'
                : '') +
            '</div>' +
            '<div style="margin-top:12px;display:flex;gap:8px;align-items:center">' +
            '<button class="adm-btn primary" id="' + p + 'apply" type="button">' +
            '<i class="bi bi-check2"></i> 应用</button>' +
            '<span class="adm-hint">只保存当前引擎的设置</span>' +
            '</div>' +
            '</div>';
        return { id: id, name: wbsEngineName(id), icon: engineTabIcons[id] || '', content: content };
    });
    html += '<div class="adm-section">' + ADM.sectionHead('bi-sliders', '各引擎独立设置',
        '<span class="adm-hint">单独开关 / 优先级 / 超时 / 代理；点标签切换引擎，点「应用」保存当前引擎设置</span>') +
        '<div class="adm-card" style="padding:14px 16px">' +
        ADM.tabs(engineTabs, { key: 'websearch-engine-tabs' }) +
        '</div></div>';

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
    ADM.mountTabs(el);
    wbsSxBind();
    wbsSxLoad();

    el.querySelector('#wbsReset').addEventListener('click', wbsReset);
    // 主设置字段：变更即自动保存（校验仍走 wbsSave 里的规则，仅去掉 toast/重绘）
    ADM.autoFields(el, '#wbsEnabled,#wbsEngine,#wbsMax,#wbsDeadline,#wbsProxyMode,#wbsProxyUrl', function () {
        wbsSave(true);
    });
    // 非自定义模式下让代理地址框变淡（仍可填，保存时只在 custom 强制校验）
    var pmSel = el.querySelector('#wbsProxyMode');
    var urlInput = el.querySelector('#wbsProxyUrl');
    function paintProxyUrl() {
        urlInput.style.opacity = (pmSel.value === 'custom') ? '1' : '0.55';
    }
    pmSel.addEventListener('change', paintProxyUrl);
    paintProxyUrl();
    WBS_CFG_ENGINES.forEach(function (id) {
        var sel = el.querySelector('#wbsEng-' + id + '-proxyMode');
        var inp = el.querySelector('#wbsEng-' + id + '-proxyUrl');
        function paint() { inp.style.opacity = (sel.value === 'custom') ? '1' : '0.55'; }
        sel.addEventListener('change', paint);
        paint();
    });
    WBS_CFG_ENGINES.forEach(function (id) {
        var btn = el.querySelector('#wbsEng-' + id + '-apply');
        if (btn) btn.addEventListener('click', function () { wbsApplyEngine(id); });
    });
    var gModeSel = el.querySelector('#wbsEng-google-mode');
    if (gModeSel) {
        var gKeyInp = el.querySelector('#wbsEng-google-apiKey');
        var gCxInp = el.querySelector('#wbsEng-google-cx');
        var paintGoogleMode = function () {
            var crawler = gModeSel.value === 'crawler';
            if (gKeyInp) gKeyInp.style.opacity = crawler ? '0.55' : '1';
            if (gCxInp) gCxInp.style.opacity = crawler ? '0.55' : '1';
        };
        gModeSel.addEventListener('change', paintGoogleMode);
        paintGoogleMode();
    }
    var q = el.querySelector('#wbsQ');
    q.addEventListener('keydown', function (e) { if (e.key === 'Enter') wbsTest(); });
    el.querySelector('#wbsGo').addEventListener('click', wbsTest);
}

/* ---------------- SearXNG 环境检测 / 一键安装 / 启停 ---------------- */
function wbsSxMark(ok, label) {
    return '<span style="color:' + (ok ? '#4ade80' : '#fca5a5') + '">' +
        (ok ? '✓' : '✗') + ' ' + ADM.esc(label) + '</span>';
}

function wbsSxBind() {
    var el = WBS.el;
    if (!el) return;
    [['wbsSxRefresh', function () { wbsSxLoad(); }],
     ['wbsSxInstall', function () { wbsSxInstall(); }],
     ['wbsSxStart', function () { wbsSxAction('start'); }],
     ['wbsSxStop', function () { wbsSxAction('stop'); }],
     ['wbsSxRestart', function () { wbsSxAction('restart'); }],
     ['wbsSxLogToggle', function () {
         var pre = el.querySelector('#wbsSxLog');
         if (!pre) return;
         var show = pre.style.display === 'none';
         pre.style.display = show ? '' : 'none';
         this.innerHTML = show
             ? '<i class="bi bi-terminal"></i> 收起日志'
             : '<i class="bi bi-terminal"></i> 查看最近日志';
     }],
     ['wbsSxFill', function () {
         var d = (WBS.sxStatus || {});
         var inp = el.querySelector('#wbsEng-searxng-baseUrl');
         if (inp && d.url) { inp.value = d.url; ADM.toast('已填入 ' + d.url, 'ok'); }
         else ADM.toast('尚未检测到服务地址', 'warn');
     }]].forEach(function (pair) {
        var btn = el.querySelector('#' + pair[0]);
        if (btn) btn.addEventListener('click', pair[1]);
    });
}

async function wbsSxAction(act) {
    var el = WBS.el;
    var btn = el && el.querySelector('#wbsSx' + act.charAt(0).toUpperCase() + act.slice(1));
    if (btn) btn.disabled = true;
    try {
        var d = await ADM.api('/api/web_search/searxng/' + act, { method: 'POST', body: {} });
        ADM.toast(act === 'stop' ? 'SearXNG 已停止' : 'SearXNG 已' + (act === 'start' ? '启动' : '重启'), 'ok');
        await wbsSxLoad();
    } catch (e) {
        ADM.toast((e && e.message) || String(e), 'err');
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function wbsSxInstall() {
    var el = WBS.el;
    var btn = el && el.querySelector('#wbsSxInstall');
    var out = el && el.querySelector('#wbsSxJob');
    if (!out) return;
    if (btn) btn.disabled = true;
    out.textContent = '正在启动安装任务…';
    try {
        var d = await ADM.api('/api/web_search/searxng/install', { method: 'POST', body: {} });
        wbsSxPoll(d.job);
    } catch (e) {
        out.textContent = '安装失败：' + ((e && e.message) || e);
        ADM.toast((e && e.message) || String(e), 'err');
        if (btn) btn.disabled = false;
    }
}

function wbsSxPoll(jid) {
    var el = WBS.el;
    var out = el && el.querySelector('#wbsSxJob');
    if (!out) return;
    var n = 0;
    var timer = setInterval(async function () {
        try {
            var d = await ADM.api('/api/web_search/searxng/job/' + encodeURIComponent(jid));
            var j = d.job || {};
            out.textContent = (j.step || '处理中') + ' · ' + (j.percent || 0) + '%' +
                ((j.log && j.log.length) ? '\n' + j.log.slice(-4).join('\n') : '');
            n++;
            if (j.state === 'done' || j.state === 'error' || n > 900) {
                clearInterval(timer);
                var btn = el.querySelector('#wbsSxInstall');
                if (btn) btn.disabled = false;
                ADM.toast(j.state === 'done' ? 'SearXNG 环境安装完成' :
                    ('安装失败：' + (j.error || '超时')), j.state === 'done' ? 'ok' : 'err');
                await wbsSxLoad();
            }
        } catch (e) {
            clearInterval(timer);
            out.textContent = '进度读取失败：' + ((e && e.message) || e);
            var btn2 = el.querySelector('#wbsSxInstall');
            if (btn2) btn2.disabled = false;
        }
    }, 1000);
}

async function wbsSxLoad() {
    var el = WBS.el;
    var out = el && el.querySelector('#wbsSxState');
    if (!out) return;
    try {
        var d = await ADM.api('/api/web_search/searxng/status');
        var st = d.status || {};
        WBS.sxStatus = st;
        var c = st.checks || {};
        var parts = [
            wbsSxMark(c.python && c.python.ok, 'Python ' + ((c.python && c.python.detail) || '-')),
            wbsSxMark(c.venv && c.venv.ok, '虚拟环境'),
            wbsSxMark(c.source && c.source.ok, '源码'),
            wbsSxMark(c.settings && c.settings.ok, '配置'),
            wbsSxMark(c.port && c.port.ok, '端口 ' + ((c.port && c.port.detail) || '-')),
            wbsSxMark(st.installed, '环境已安装'),
            wbsSxMark(!!st.running, st.running
                ? ('运行中 ' + (st.url || '') + (st.pid ? (' · PID ' + st.pid) : ' · 非托管进程'))
                : '未运行'),
            st.version ? '<span class="adm-hint">版本 ' + ADM.esc(st.version) + '</span>' : ''
        ];
        out.innerHTML = parts.join('　');
        /* 最近日志（后端已下发 log_tail，原界面未展示） */
        var logWrap = el.querySelector('#wbsSxLogWrap');
        var logPre = el.querySelector('#wbsSxLog');
        if (logWrap) {
            logWrap.style.display = st.log_tail ? '' : 'none';
            if (logPre) logPre.textContent = st.log_tail || '';
        }
        var startBtn = el.querySelector('#wbsSxStart');
        var stopBtn = el.querySelector('#wbsSxStop');
        if (startBtn) startBtn.disabled = !!st.running;
        if (stopBtn) stopBtn.disabled = !st.running || !st.managed;
    } catch (e) {
        out.innerHTML = '<span style="color:#fca5a5">环境检测失败：' + ADM.esc((e && e.message) || e) + '</span>';
    }
}

function wbsCollectEngine(el, id) {
    var p = '#wbsEng-' + id + '-';
    var one = {
        enabled: !!(el.querySelector(p + 'enabled').checked),
        priority: parseInt(el.querySelector(p + 'priority').value, 10),
        timeout: parseFloat(el.querySelector(p + 'timeout').value),
        proxy_mode: el.querySelector(p + 'proxyMode').value,
        proxy_url: (el.querySelector(p + 'proxyUrl').value || '').trim()
    };
    if (id === 'searxng') one.base_url = (el.querySelector(p + 'baseUrl').value || '').trim();
    if (id === 'google') {
        one.mode = el.querySelector(p + 'mode').value;
        one.api_key = (el.querySelector(p + 'apiKey').value || '').trim();
        one.cx = (el.querySelector(p + 'cx').value || '').trim();
    }
    var err = '';
    if (isNaN(one.priority) || one.priority < 0 || one.priority > 9) err = '优先级需在 0~9 之间';
    else if (isNaN(one.timeout) || one.timeout < 0 || one.timeout > 15) err = '单次超时需在 0~15 秒之间';
    else if (one.proxy_mode === 'custom' && !one.proxy_url) err = '自定义代理需要填写代理地址';
    return { one: one, err: err };
}

async function wbsApplyEngine(id) {
    var el = WBS.el;
    if (!el) return;
    var r = wbsCollectEngine(el, id);
    if (r.err) { ADM.toast(wbsEngineName(id) + '：' + r.err, 'warn'); return; }
    var btn = el.querySelector('#wbsEng-' + id + '-apply');
    if (btn) btn.disabled = true;
    try {
        var settings = {};
        settings[id] = r.one;
        var d = await ADM.api('/api/web_search/config', {
            method: 'POST', body: { engine_settings: settings }
        });
        if (d && d.config) WBS.cfg = d.config;
        ADM.toast(wbsEngineName(id) + ' 设置已应用', 'ok');
    } catch (e) {
        ADM.toast((e && e.message) || String(e), 'err');
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function wbsSave(silent) {
    var el = WBS.el;
    var body = {
        enabled: !!(el.querySelector('#wbsEnabled').checked),
        engine: el.querySelector('#wbsEngine').value,
        max_results: parseInt(el.querySelector('#wbsMax').value, 10),
        deadline: parseFloat(el.querySelector('#wbsDeadline').value),
        proxy_mode: el.querySelector('#wbsProxyMode').value,
        proxy_url: (el.querySelector('#wbsProxyUrl').value || '').trim()
    };
    if (isNaN(body.max_results) || body.max_results < 1 || body.max_results > 10) {
        if (!silent) ADM.toast('每页条数需在 1~10 之间', 'warn'); return;
    }
    if (isNaN(body.deadline) || body.deadline < 5 || body.deadline > 30) {
        if (!silent) ADM.toast('超时预算需在 5~30 秒之间', 'warn'); return;
    }
    if (body.proxy_mode === 'custom' && !body.proxy_url) {
        if (!silent) ADM.toast('自定义代理模式需要填写代理地址', 'warn'); return;
    }
    var bad = '';
    body.engine_settings = {};
    WBS_CFG_ENGINES.forEach(function (id) {
        var r = wbsCollectEngine(el, id);
        if (r.err && !bad) bad = wbsEngineName(id) + '：' + r.err;
        body.engine_settings[id] = r.one;
    });
    if (bad) { if (!silent) ADM.toast(bad, 'warn'); return; }
    try {
        await ADM.api('/api/web_search/config', { method: 'POST', body: body });
        // 不重绘：只更新内存配置与总览统计卡，保持页面/输入焦点不动
        WBS.cfg = Object.assign({}, WBS.cfg || {}, body);
        wbsPatchStats(el);
        ADM.toast(silent ? '设置已自动保存' : '设置已保存', 'ok');
    } catch (e) {
        ADM.toast((e && e.message) || String(e), 'err');
    }
}

/* 局部更新总览统计卡的数值，替代整页 wbsRefresh() */
function wbsPatchStats(el) {
    var cfg = WBS.cfg || {};
    var stats = el.querySelectorAll('.adm-stat');
    function setVal(idx, v) { var n = stats[idx] && stats[idx].querySelector('.adm-stat-val'); if (n) n.textContent = v; }
    function setSub(idx, v) { var n = stats[idx] && stats[idx].querySelector('.adm-stat-sub'); if (n) n.textContent = v; }
    setVal(0, cfg.enabled === false ? '已关闭' : '已开启');
    setSub(0, cfg.enabled === false ? '搜索接口当前拒绝请求' : '搜索接口正常可用');
    setVal(1, wbsEngineName(cfg.engine));
    setVal(2, cfg.max_results || 10);
    setVal(3, (cfg.deadline || 12) + ' 秒');
    var pm = cfg.proxy_mode || 'system';
    setVal(4, pm === 'custom' ? '自定义' : (pm === 'none' ? '直连' : '系统代理'));
    setSub(4, pm === 'custom' ? (cfg.proxy_url || '未填写地址') : (pm === 'none' ? '忽略系统环境变量' : '跟随系统环境变量'));
}

async function wbsReset() {
    var ok = await ADM.confirm('恢复默认设置',
        '把引擎恢复为「自动」、每页 10 条、超时 12 秒、代理回到「系统代理」，并重置各引擎独立设置？', '恢复默认');
    if (!ok) return;
    try {
        await ADM.api('/api/web_search/config', {
            method: 'POST',
            body: { enabled: true, engine: 'auto', max_results: 10, deadline: 12,
                    proxy_mode: 'system', proxy_url: '', engine_settings: {} }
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
        var d = await ADM.api('/api/web_search?query=' + encodeURIComponent(q));
        var results = d.results || [];
        var valid = results.filter(function (r) { return !r.error; });
        var engine = d.engine_used || d.engine || '-';
        var h = '<div class="adm-hint" style="margin-bottom:8px">' +
            '关键词「' + wbsEsc(q) + '」· 引擎：' +
            ADM.badge(engine, 'ok') + ' · 返回 ' + valid.length + ' 条</div>';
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
