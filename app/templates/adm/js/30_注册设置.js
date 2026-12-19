/* 后台管理：注册设置（总开关 + 邮箱 / 用户名 / 密码 / 邀请码要求）。修改即自动保存。 */
ADM.modules.push({
    id: 'register',
    name: '注册设置',
    subtitle: '开放注册与账号要求（邮箱、用户名、密码、邀请码）',
    icon: 'bi-person-plus',
    async load(el) {
        el.innerHTML = ADM.loading('读取注册策略…');
        var p = await ADM.api('/api/adm/settings/register-policy');

        function sw(name, label, on, hint) {
            return '<div class="adm-setting-row"><div class="adm-setting-text">' +
                '<div class="adm-setting-title">' + ADM.esc(label) + '</div>' +
                (hint ? '<div class="adm-hint">' + hint + '</div>' : '') +
                '</div><label class="adm-switch"><input type="checkbox" name="' + name + '"' +
                (on ? ' checked' : '') + '></label></div>';
        }
        function flag(v, okText, noText) {
            return v ? ADM.badge(okText || '开启', 'ok') : ADM.badge(noText || '关闭', 'mute');
        }

        function buildHead(d) {
            var emailLabel = d.email_mode === 'required' ? '邮箱必填' :
                (d.email_mode === 'optional' ? '邮箱选填' : '不收集邮箱');
            var s = ADM.sectionHead('bi-person-plus', '注册设置',
                '<span class="adm-hint">修改后自动保存，注册页即时生效，无需重启</span>') +
                '<div class="adm-stat-grid">';
            s += ADM.stat('bi-door-open', '自助注册', d.enabled ? '开放中' : '已关闭',
                d.enabled ? '登录页显示注册入口' : '仅管理员可创建账号');
            s += ADM.stat('bi-envelope', '邮箱要求', emailLabel,
                (d.email_verify ? '须邮箱验证码 · ' : '') + (d.email_unique ? '邮箱需唯一' : '邮箱可重复'));
            s += ADM.stat('bi-person-badge', '用户名规则',
                d.username_use_email ? '邮箱即用户名' : d.username_min + '-' + d.username_max + ' 位',
                ADM.esc(d.username_hint || ''));
            s += ADM.stat('bi-key', '邀请码', d.invite_code ? '已启用' : '未启用',
                d.invite_code ? '注册须输入正确邀请码' : '无需邀请码');
            return s + '</div>';
        }

        /* ---- Tab 1：基础设置 ---- */
        var basic = '<div class="adm-col-grid">';
        basic += '<div class="adm-card">' + sw('enabled', '允许前端自助注册', p.enabled,
            '关闭后，登录页不再显示「注册新账号」入口，/register 直接提示已关闭；新账号只能由管理员在「用户管理」创建。') +
            ADM.fieldHtml({
                name: 'default_role', label: '新账号默认角色', type: 'select',
                value: p.default_role || 'member',
                options: [
                    { value: 'member', label: '普通成员（推荐）' },
                    { value: 'admin', label: '管理员（拥有全部后台权限，谨慎开放）' }
                ],
                hint: '通过自助注册创建的账号将获得此角色。'
            }) + '</div>';

        basic += '<div class="adm-card">' + ADM.fieldHtml({
            name: 'email_mode', label: '邮箱要求', type: 'select', value: p.email_mode || 'off',
            options: [
                { value: 'off', label: '不收集邮箱' },
                { value: 'optional', label: '选填（用户可填可不填）' },
                { value: 'required', label: '必填（注册必须提供邮箱）' }
            ],
            hint: '选择「选填 / 必填」后，注册页会多出邮箱输入框。'
        }) + sw('email_unique', '邮箱唯一', p.email_unique,
            '开启后同一邮箱不能重复注册（大小写不敏感）。') +
            sw('email_verify', '邮箱验证码验证', p.email_verify,
                '开启后注册须先获取并填写邮箱验证码（6 位数字，10 分钟内有效，60 秒内限发一次）。' +
                '需先在「通知中心 → 邮件」配置好 SMTP。') +
            '<div class="adm-hint" style="margin-top:8px">SMTP 状态：' +
            (p.smtp && p.smtp.ready
                ? ADM.badge('已配置 · ' + (p.smtp.host || ''), 'ok')
                : ADM.badge('未就绪，请先在「通知中心 → 邮件」配置 SMTP', 'warn')) +
            '</div>' + '</div>';
        basic += '</div>';

        /* ---- Tab 2：用户名与密码 ---- */
        var rules = '<div class="adm-col-grid">';
        rules += '<div class="adm-card"><div class="adm-setting-title" style="margin-bottom:10px">用户名规则</div>' +
            sw('username_use_email', '强制使用邮箱作为用户名', p.username_use_email,
                '开启后注册页用户名字段随邮箱自动填充并只读，登录用户名就是注册邮箱；' +
                '邮箱将自动设为必填且唯一，以下字符与长度规则不再生效。') +
            '<div class="adm-hint" style="margin:8px 0 12px">示例：邮箱 <span class="adm-cell-mono">alice@example.com</span>' +
            ' → 登录用户名 <span class="adm-cell-mono">alice@example.com</span></div>' +
            ADM.fieldHtml({ name: 'username_min', label: '最短位数', type: 'number', value: p.username_min, hint: '1-32' }) +
            ADM.fieldHtml({ name: 'username_max', label: '最长位数', type: 'number', value: p.username_max, hint: '最多 64' }) +
            sw('username_allow_cn', '允许中文', p.username_allow_cn) +
            sw('username_allow_latin', '允许字母', p.username_allow_latin) +
            sw('username_allow_digit', '允许数字', p.username_allow_digit) +
            sw('username_allow_underscore', '允许下划线', p.username_allow_underscore) +
            '<div class="adm-hint" style="margin-top:8px">当前提示文案：<span class="adm-cell-mono" id="regUserHint">' +
            ADM.esc(p.username_hint || '') + '</span>（修改后自动更新）</div>' +
            '</div>';

        rules += '<div class="adm-card"><div class="adm-setting-title" style="margin-bottom:10px">密码规则</div>' +
            ADM.fieldHtml({ name: 'password_min', label: '最短位数', type: 'number', value: p.password_min, hint: '4-64 位' }) +
            sw('password_require_letter', '必须包含字母', p.password_require_letter) +
            sw('password_require_digit', '必须包含数字', p.password_require_digit) +
            '<div class="adm-hint" style="margin-top:8px">当前提示文案：<span class="adm-cell-mono" id="regPwHint">' +
            ADM.esc(p.password_hint || '') + '</span></div>' +
            '</div>';
        rules += '</div>';

        /* ---- Tab 3：邀请码 ---- */
        var invite = '<div class="adm-col-grid"><div class="adm-card">' +
            ADM.fieldHtml({
                name: 'invite_code', label: '邀请码', value: p.invite_code || '',
                placeholder: '留空表示不需要邀请码',
                hint: '设置后，注册页会显示邀请码输入框，且必须输入一致才能注册。邀请码以明文保存，请勿使用重要密码。'
            }) +
            '<div class="adm-hint">使用场景：仅允许受邀用户注册时填一个固定邀请码并对外分发。' +
            '需要每人不同邀请码的场景暂不支持（邮箱验证码已在「基础设置」中支持）。</div>' +
            '</div></div>';

        el.innerHTML = '<div class="adm-section" id="regHead">' + buildHead(p) + '</div>' +
            '<div class="adm-section">' + ADM.tabs([
                { id: 'basic', name: '基础设置', icon: 'bi-sliders', content: basic },
                { id: 'rules', name: '用户名与密码', icon: 'bi-shield-lock', content: rules },
                { id: 'invite', name: '邀请码', icon: 'bi-key', content: invite }
            ], { key: 'regpolicy' }) + '</div>';
        ADM.mountTabs(el);

        /* ---- 修改即自动保存（单字段提交，服务端合并语义，不会互相覆盖） ---- */
        var saveChain = Promise.resolve();   // 串行化，避免快速切换多个开关时乱序
        var lastToast = 0;
        var syncing = false;                 // 同步后端归一化值时避免触发自动保存循环
        function noteSaved() {
            var now = Date.now();
            if (now - lastToast > 1200) { lastToast = now; ADM.toast('已自动保存', 'ok'); }
        }
        function refreshHead() {
            var h = el.querySelector('#regHead');
            if (h) h.innerHTML = buildHead(p);
            var u = el.querySelector('#regUserHint'); if (u) u.textContent = p.username_hint || '';
            var w = el.querySelector('#regPwHint'); if (w) w.textContent = p.password_hint || '';
        }
        function setField(name, value) {
            var f = el.querySelector('[name="' + name + '"]');
            if (!f) return;
            if (f.type === 'checkbox') {
                if (f.checked !== !!value) f.checked = !!value;
            } else {
                var s = value === null || value === undefined ? '' : String(value);
                if (f.value !== s) f.value = s;
            }
        }
        // 后端会对部分字段做归一化（如开启邮箱即用户名时强制邮箱必填/唯一），
        // 局部同步显示值即可，绝不重绘整个模块，避免页面"刷新"闪动。
        function syncFields() {
            syncing = true;
            try {
                ['enabled', 'default_role', 'email_mode', 'email_unique', 'email_verify',
                 'username_use_email', 'username_min', 'username_max', 'username_allow_cn',
                 'username_allow_latin', 'username_allow_digit', 'username_allow_underscore',
                 'password_min', 'password_require_letter', 'password_require_digit', 'invite_code'
                ].forEach(function (k) { if (k in p) setField(k, p[k]); });
                refreshHead();
            } finally {
                syncing = false;
            }
        }
        function sendField(name, value) {
            var body = {}; body[name] = value;
            saveChain = saveChain.then(function () {
                return ADM.api('/api/adm/settings/register-policy', { method: 'POST', body: body });
            }).then(function (saved) {
                p = saved;
                syncFields();   // 只更新受影响的字段，不重绘、不刷新页面
                noteSaved();
            }).catch(function (e) {
                ADM.toast('自动保存失败：' + (e && e.message ? e.message : e), 'err');
            });
        }

        el.querySelectorAll('input[name], select[name]').forEach(function (f) {
            var name = f.name;
            function commit() {
                if (syncing) return;   // 程序同步字段值时不触发保存
                var value = f.type === 'checkbox' ? !!f.checked : String(f.value || '').trim();
                if (name === 'enabled' && value && !p.enabled) {
                    ADM.confirm('开启开放注册',
                        '开启后任何人都能在登录页按当前规则注册新账号。<br>' +
                        '<span class="adm-hint">请确认邮箱 / 邀请码等要求已按预期设置。</span>', '开启注册')
                        .then(function (ok) { if (!ok) f.checked = false; else sendField(name, value); });
                    return;
                }
                if (name === 'email_verify' && value && !(p.smtp && p.smtp.ready)) {
                    ADM.toast('请先在「通知中心 → 邮件」配置 SMTP 后再开启邮箱验证', 'err');
                    f.checked = false;
                    return;
                }
                if (name === 'username_use_email' && value && !p.username_use_email) {
                    ADM.confirm('强制邮箱作为用户名',
                        '开启后新注册用户将以邮箱作为登录名，邮箱自动变为必填且唯一。<br>' +
                        '<span class="adm-hint">已注册的老账号不受影响，确认开启？</span>', '确认开启')
                        .then(function (ok) { if (!ok) f.checked = false; else sendField(name, value); });
                    return;
                }
                sendField(name, value);
            }
            if (f.type === 'checkbox' || f.tagName === 'SELECT') {
                f.addEventListener('change', commit);
            } else {
                var timer = null;
                f.addEventListener('input', function () {
                    clearTimeout(timer);
                    timer = setTimeout(commit, 500);   // 文本框停手半秒后保存
                });
                f.addEventListener('change', function () { clearTimeout(timer); commit(); });
            }
        });
    }
});
