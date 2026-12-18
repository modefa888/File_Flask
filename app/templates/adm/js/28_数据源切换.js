/* 后台管理：数据源切换（SQLite / MySQL 后端切换与数据迁移）。
 * 后端接口：/api/adm/datasource（状态）、/tables（双数据源表行数统计）、
 *          /test（连通性）、/switch 与 /switch/start + /switch/progress（切换 + 可选迁移）。
 */
(function () {
    var DS = window.DS = {
        el: null,
        state: null,
        target: '',
        result: null,
        busy: false,
        stats: null,
        statsBusy: false,
        statsSeq: 0,
        tableFilter: 'all'
    };

    var DS_BACKEND_NAME = { sqlite: 'SQLite', mysql: 'MySQL' };
    var DS_MODE_NAME = {
        merge: '合并补齐（保留目标已有）',
        replace: '覆盖更新（同主键以来源为准）',
        overwrite: '整库替换（先清空目标表）'
    };
    var DS_MODE_TIP = {
        merge: '合并补齐：目标库已有记录保留，缺少的记录从当前数据源补齐。',
        replace: '覆盖更新：主键 / 唯一键相同的记录以来源为准，其余目标记录保留。',
        overwrite: '整库替换：先清空目标表再写入来源数据，风险较高，请确认已备份。'
    };

    function dsEsc(v) {
        return ADM.esc(v === null || v === undefined ? '' : v);
    }

    function dsName(backend) {
        return DS_BACKEND_NAME[backend] || backend || '-';
    }

    function dsVal(el, id) {
        var n = el && el.querySelector('#' + id);
        return n ? String(n.value === undefined || n.value === null ? '' : n.value).trim() : '';
    }

    ADM.modules.push({
        id: 'datasource',
        name: '数据源切换',
        subtitle: 'SQLite / MySQL 后端切换、连通性测试与数据迁移',
        icon: 'bi-arrow-left-right',
        async load(el) {
            DS.el = el;
            DS.probe = null;
            DS.stats = null;
            DS.statsBusy = false;
            DS.statsSeq++;
            DS.tableFilter = 'all';
            await dsLoad(el);
        }
    });

    async function dsLoad(el) {
        el.innerHTML = ADM.loading('读取数据源状态…');
        try {
            var st = await ADM.api('/api/adm/datasource');
            DS.state = st;
            DS.target = st.backend || 'sqlite';
            dsRender(el);
        } catch (e) {
            var msg = (e && e.message) || String(e);
            el.innerHTML = '<div class="adm-section"><div class="adm-card">' +
                '<div class="ds-notice err"><i class="bi bi-x-circle"></i><div>读取数据源状态失败：' +
                dsEsc(msg) + '</div></div></div></div>';
        }
    }

    function dsTargetCard(id, icon, title, desc, selected, isCurrent) {
        return '<label class="ds-target' + (selected ? ' active' : '') +
            '" data-ds-target="' + id + '">' +
            '<input type="radio" name="dsTarget" value="' + id + '"' + (selected ? ' checked' : '') + '>' +
            '<span class="ds-target-ic"><i class="bi ' + icon + '"></i></span>' +
            '<span class="ds-target-main">' +
                '<span class="ds-target-name">' + title +
                    (isCurrent ? ' <span class="adm-badge ok">当前使用</span>' : '') +
                '</span>' +
                '<span class="ds-target-desc">' + desc + '</span>' +
            '</span>' +
            '<i class="bi bi-check-circle-fill ds-target-check"></i>' +
            '</label>';
    }

    function dsMysqlCardHtml(mysql) {
        mysql = mysql || {};
        var passHint = mysql.password_set ? '已保存，留空保持不变' : '未设置，可留空';
        return '<div class="adm-card ds-card" id="dsMysqlCard">' +
            '<div class="ds-card-head">' +
                '<span class="ds-card-title"><i class="bi bi-hdd-stack"></i> MySQL 连接配置</span>' +
                '<span class="ds-card-sub">' +
                    (mysql.password_set ? ADM.badge('密码已保存', 'ok') : ADM.badge('未保存密码', 'mute')) +
                '</span>' +
            '</div>' +
            '<div class="ds-form-grid">' +
                '<label class="ds-field"><span class="ds-label">主机 HOST</span>' +
                    '<input class="adm-input mono" id="dsMysqlHost" type="text" value="' +
                    dsEsc(mysql.host || '127.0.0.1') + '" placeholder="127.0.0.1" spellcheck="false"></label>' +
                '<label class="ds-field"><span class="ds-label">端口 PORT</span>' +
                    '<input class="adm-input mono" id="dsMysqlPort" type="number" min="1" max="65535" value="' +
                    dsEsc(mysql.port || 3306) + '" placeholder="3306"></label>' +
                '<label class="ds-field"><span class="ds-label">用户 USER</span>' +
                    '<input class="adm-input mono" id="dsMysqlUser" type="text" value="' +
                    dsEsc(mysql.user || 'root') + '" placeholder="root" spellcheck="false" autocomplete="off"></label>' +
                '<label class="ds-field"><span class="ds-label">密码 PASSWORD</span>' +
                    '<input class="adm-input mono" id="dsMysqlPassword" type="password" value="" placeholder="' +
                    passHint + '" autocomplete="new-password"></label>' +
                '<label class="ds-field"><span class="ds-label">数据库 DATABASE</span>' +
                    '<input class="adm-input mono" id="dsMysqlDb" type="text" value="' +
                    dsEsc(mysql.database || 'file_flask') + '" placeholder="file_flask" spellcheck="false"></label>' +
                '<label class="ds-field"><span class="ds-label">字符集 CHARSET</span>' +
                    '<input class="adm-input mono" id="dsMysqlCharset" type="text" value="' +
                    dsEsc(mysql.charset || 'utf8mb4') + '" placeholder="utf8mb4" spellcheck="false"></label>' +
                '<label class="ds-field wide"><span class="ds-label">Unix Socket（可选）</span>' +
                    '<input class="adm-input mono" id="dsMysqlSocket" type="text" value="' +
                    dsEsc(mysql.unix_socket || '') + '" placeholder="留空则按 HOST:PORT 连接" spellcheck="false"></label>' +
                '<label class="ds-checkline ds-field wide"><input type="checkbox" id="dsAutoCreateDb"' +
                    (mysql.auto_create_db ? ' checked' : '') + '>' +
                    '<span><b>库不存在时自动创建</b>（首次连接时执行 CREATE DATABASE，需要建库权限）</span></label>' +
                (mysql.password_set
                    ? '<label class="ds-checkline ds-field wide"><input type="checkbox" id="dsClearPassword">' +
                      '<span><b>清空已保存的密码</b>（勾选后改用空密码连接，不勾选则密码留空保持不变）</span></label>'
                    : '') +
            '</div>' +
            '<div class="ds-note">配置在点击「切换数据源」后生效并写入项目根 .env；密码只保存在服务端配置中，页面不会回显。</div>' +
            '</div>';
    }

    function dsResultHtml() {
        var r = DS.result;
        if (!r) return '';
        var h = '<div class="ds-notice ok"><i class="bi bi-check-circle"></i><div>' +
            '<b>数据源已生效：' + dsEsc(dsName(r.from)) + ' → ' + dsEsc(dsName(r.backend || r.to)) + '</b>';
        var bits = [];
        if (r.persisted) bits.push('已写入 .env');
        if (r.migration) {
            var m = r.migration;
            bits.push('迁移 ' + (m.tables || 0) + ' 张表 · ' + (m.rows || 0) + ' 行' +
                (m.skipped ? '（跳过 ' + m.skipped + ' 张缓存表）' : ''));
        } else {
            bits.push('未迁移数据');
        }
        if (bits.length) {
            h += '<div class="ds-notice-sub">' + dsEsc(bits.join(' · ')) + '</div>';
        }
        return h + '</div></div>';
    }

    function dsNum(v) {
        var n = Number(v || 0);
        if (!isFinite(n)) n = 0;
        return n.toLocaleString();
    }

    function dsTablesLoadingHtml() {
        return '<div class="ds-tables-loading"><i class="bi bi-hourglass-split"></i>' +
            '<span>正在统计两个数据源的表清单与行数（表较多时可能需要几秒）…</span></div>';
    }

    function dsTableSourceHtml(key, data, isActive) {
        data = data || {};
        var label = data.label || dsName(key);
        var ok = !!data.ok;
        var exists = key === 'sqlite' ? !!data.exists : !!data.database_exists;
        var badge;
        if (!ok) badge = ADM.badge('不可用', 'bad');
        else if (!exists) badge = ADM.badge('未创建', 'mute');
        else badge = ADM.badge(dsNum(data.table_count || 0) + ' 张表', 'info');
        var sub = key === 'sqlite'
            ? (data.path || 'data/storage/store.db')
            : ((data.host || '-') + ':' + (data.port || '-') + ' / ' + (data.database || '-'));
        var thirdLabel = key === 'sqlite' ? '文件大小' : '数据库';
        var thirdVal = key === 'sqlite'
            ? (data.exists ? ADM.bytes(data.size || 0) : '未创建')
            : (data.database || '-');
        var err = (!ok || !exists) && data.error
            ? '<div class="ds-tbl-source-err"><i class="bi bi-exclamation-circle"></i>' +
                dsEsc(data.error) + '</div>'
            : '';
        return '<div class="ds-tbl-source' + (isActive ? ' active' : '') + (ok ? '' : ' bad') + '">' +
            '<div class="ds-tbl-source-head">' +
                '<span class="ds-tbl-source-name"><i class="bi ' +
                    (key === 'sqlite' ? 'bi-database' : 'bi-hdd-stack') + '"></i>' +
                    dsEsc(label) + '</span>' +
                '<span class="ds-tbl-source-badges">' +
                    (isActive ? ADM.badge('当前使用', 'ok') : '') + badge +
                '</span>' +
            '</div>' +
            '<div class="ds-tbl-source-path" title="' + dsEsc(sub) + '">' + dsEsc(sub) + '</div>' +
            '<div class="ds-tbl-source-stats">' +
                '<div><span>表数量</span><b>' +
                    (ok && exists ? dsNum(data.table_count || 0) : '—') + '</b></div>' +
                '<div><span>总行数</span><b>' +
                    (ok && exists ? dsNum(data.row_count || 0) : '—') + '</b></div>' +
                '<div><span>' + thirdLabel + '</span><b>' + dsEsc(thirdVal) + '</b></div>' +
            '</div>' +
            err +
        '</div>';
    }

    function dsTableFilterMatch(t, filter) {
        if (!filter || filter === 'all') return true;
        if (filter === 'common') return t.status === 'same' || t.status === 'diff';
        return t.status === filter;
    }

    function dsTablesChipHtml(key, label, count, tone, activeFilter) {
        var active = activeFilter === key;
        return '<button type="button" class="ds-tbl-chip' + (tone ? ' ' + tone : '') +
            (active ? ' active' : '') + '" data-ds-tbl-filter="' + key +
            '" title="点击筛选下方表格' + (active && key !== 'all' ? '（再次点击取消）' : '') + '">' +
            label + ' <b>' + dsNum(count) + '</b></button>';
    }

    function dsTablesHtml(res, st) {
        res = res || {};
        var active = (st && st.backend) || 'sqlite';
        var sqlite = res.sqlite || {};
        var mysql = res.mysql || {};
        var allTables = res.tables || [];
        var sum = res.summary || {};
        var filterLabels = {
            all: '合并表',
            common: '两库共有',
            same: '行数一致',
            diff: '行数不同',
            sqlite_only: '仅 SQLite',
            mysql_only: '仅 MySQL'
        };
        var filter = DS.tableFilter || 'all';
        if (!filterLabels[filter]) filter = 'all';
        var tables = allTables.filter(function (t) {
            return dsTableFilterMatch(t, filter);
        });
        var html = '<div class="ds-tbl-source-grid">' +
            dsTableSourceHtml('sqlite', sqlite, active === 'sqlite') +
            dsTableSourceHtml('mysql', mysql, active === 'mysql') +
            '</div>';

        var warnings = [];
        if (!sqlite.ok) warnings.push('SQLite：' + (sqlite.error || '不可用'));
        if (!mysql.ok) warnings.push('MySQL：' + (mysql.error || '不可用'));
        if (warnings.length) {
            html += '<div class="ds-notice warn"><i class="bi bi-exclamation-triangle"></i><div>' +
                '部分数据源暂时无法统计，对应表行数显示为“—”。' +
                '<div class="ds-notice-sub">' + dsEsc(warnings.join('；')) + '</div></div></div>';
        }

        html += '<div class="ds-tbl-chipbar">' +
            dsTablesChipHtml('all', '合并表', allTables.length, '', filter) +
            dsTablesChipHtml('common', '两库共有', sum.common || 0, '', filter) +
            dsTablesChipHtml('same', '行数一致', sum.same || 0, 'ok', filter) +
            dsTablesChipHtml('diff', '行数不同', sum.diff || 0, 'warn', filter) +
            dsTablesChipHtml('sqlite_only', '仅 SQLite', sum.sqlite_only || 0, '', filter) +
            dsTablesChipHtml('mysql_only', '仅 MySQL', sum.mysql_only || 0, '', filter) +
            '<span class="ds-tbl-updated">统计时间：' + dsEsc(ADM.dt(res.generated_at)) + '</span>' +
            '</div>';

        if (!allTables.length) {
            return html + '<div class="ds-tbl-empty">两个数据源目前都没有可统计的表。</div>';
        }
        if (!tables.length) {
            return html + '<div class="ds-tbl-filter-note">当前筛选：<b>' +
                dsEsc(filterLabels[filter]) + '</b> · 显示 0 / ' + dsNum(allTables.length) +
                ' 张表</div>' +
                '<div class="ds-tbl-empty">当前筛选条件下没有对应的表，点击上方「合并表」或再次点击已选标签查看全部。</div>';
        }
        html += '<div class="ds-tbl-filter-note">当前筛选：<b>' + dsEsc(filterLabels[filter]) +
            '</b> · 显示 ' + dsNum(tables.length) + ' / ' + dsNum(allTables.length) + ' 张表</div>';

        var statusMeta = {
            same: ['一致', 'ok'],
            diff: ['行数不同', 'warn'],
            sqlite_only: ['仅 SQLite', 'info'],
            mysql_only: ['仅 MySQL', 'info']
        };
        var rowsHtml = tables.map(function (t) {
            var meta = statusMeta[t.status] || [t.status || '-', 'mute'];
            var cls = t.status === 'diff' ? ' is-diff' :
                ((t.status === 'sqlite_only' || t.status === 'mysql_only') ? ' is-only' : '');
            var sHtml = (t.sqlite_rows === null || t.sqlite_rows === undefined)
                ? '<span class="ds-tbl-miss">—</span>'
                : dsNum(t.sqlite_rows);
            var mHtml = (t.mysql_rows === null || t.mysql_rows === undefined)
                ? '<span class="ds-tbl-miss">—</span>'
                : dsNum(t.mysql_rows);
            var dHtml = '<span class="ds-tbl-miss">—</span>';
            if (t.status === 'diff' && t.diff !== null && t.diff !== undefined) {
                var d = Number(t.diff || 0);
                dHtml = '<span class="' + (d > 0 ? 'ds-tbl-diff-pos' : 'ds-tbl-diff-neg') + '">' +
                    (d > 0 ? '+' : '') + dsNum(d) + '</span>';
            }
            return '<tr class="ds-tbl-row' + cls + '">' +
                '<td><span class="ds-tbl-name">' + dsEsc(t.name) + '</span></td>' +
                '<td class="num">' + sHtml + '</td>' +
                '<td class="num">' + mHtml + '</td>' +
                '<td class="num">' + dHtml + '</td>' +
                '<td>' + ADM.badge(meta[0], meta[1]) + '</td>' +
                '</tr>';
        }).join('');

        html += '<div class="ds-tbl-scroll"><table class="ds-tbl-table">' +
            '<thead><tr>' +
                '<th>表名</th>' +
                '<th class="num">SQLite 行数</th>' +
                '<th class="num">MySQL 行数</th>' +
                '<th class="num">差值（SQLite - MySQL）</th>' +
                '<th>状态</th>' +
            '</tr></thead><tbody>' + rowsHtml + '</tbody></table></div>';
        return html;
    }

    async function dsLoadTables(el) {
        var out = el.querySelector('#dsTablesOut');
        if (!out) return;
        var hint = el.querySelector('#dsTablesHint');
        var btn = el.querySelector('#dsBtnRefreshTables');
        var seq = ++DS.statsSeq;
        DS.statsBusy = true;
        if (btn) btn.disabled = true;
        out.innerHTML = dsTablesLoadingHtml();
        if (hint) hint.textContent = '正在读取 SQLite / MySQL 表与行数…';
        try {
            var res = await ADM.api('/api/adm/datasource/tables?_=' + Date.now());
            if (seq !== DS.statsSeq || DS.el !== el) return;
            DS.stats = res;
            out.innerHTML = dsTablesHtml(res, DS.state || {});
            var total = (res && res.tables) ? res.tables.length : 0;
            if (hint) {
                hint.textContent = '只读统计 · 两库合并共 ' + total + ' 张表 · 点击标签筛选';
            }
        } catch (e) {
            if (seq !== DS.statsSeq || DS.el !== el) return;
            var msg = (e && e.message) || String(e);
            out.innerHTML = '<div class="ds-notice err"><i class="bi bi-x-circle"></i><div>' +
                '表数据统计失败：' + dsEsc(msg) + '</div></div>';
            if (hint) hint.textContent = '读取失败，可点击刷新重试';
        } finally {
            if (seq === DS.statsSeq) {
                DS.statsBusy = false;
                if (btn) btn.disabled = false;
            }
        }
    }

    function dsRender(el) {
        var st = DS.state || {};
        var sqlite = st.sqlite || {};
        var mysql = st.mysql || {};
        var active = st.backend || 'sqlite';
        if (!DS.target) DS.target = active;
        var selected = DS.target;
        var activeInfo = st.active_info || {};
        var mysqlSub = dsName('mysql') + ' · ' + (mysql.host || '-') + ':' + (mysql.port || '-') +
            ' / ' + (mysql.database || '-');
        var sqliteSub = sqlite.exists
            ? ('已存在 · ' + ADM.bytes(sqlite.size || 0) + ' · ' + (sqlite.path || ''))
            : ('尚未创建 · ' + (sqlite.path || ''));

        var html = '<div class="adm-section">' +
            ADM.sectionHead('bi-graph-up', '数据源总览',
                '<span class="adm-hint">当前运行后端与已保存配置</span>') +
            '<div class="adm-stat-grid">' +
            ADM.stat('bi-database', '当前数据源', dsEsc(dsName(active)),
                active === 'mysql'
                    ? ((activeInfo.version ? activeInfo.version + ' · ' : '') +
                        (mysql.host || '') + ':' + (mysql.port || '') + ' / ' + (mysql.database || ''))
                    : 'data/storage/store.db · 本地 SQLite') +
            ADM.stat('bi-file-earmark-binary', 'SQLite 文件',
                dsEsc(sqlite.exists ? ADM.bytes(sqlite.size || 0) : '未创建'),
                sqliteSub) +
            ADM.stat('bi-hdd-stack', 'MySQL 配置',
                dsEsc(mysql.database || '-'),
                mysqlSub + (mysql.password_set ? ' · 密码已保存' : ' · 未设置密码')) +
            ADM.stat('bi-gear', '配置持久化', '热切换',
                st.env_file || '.env') +
            '</div></div>';

        html += '<div class="adm-section">' +
            ADM.sectionHead('bi-table', '表数据对比',
                '<button class="adm-btn sm ghost" id="dsBtnRefreshTables" type="button">' +
                    '<i class="bi bi-arrow-clockwise"></i> 刷新统计</button>') +
            '<div class="adm-card ds-card">' +
                '<div class="ds-card-head">' +
                    '<span class="ds-card-title"><i class="bi bi-list-columns-reverse"></i> 两个数据源的表与行数</span>' +
                    '<span class="ds-card-sub" id="dsTablesHint">只读统计 SQLite / MySQL 的表清单与行数</span>' +
                '</div>' +
                '<div id="dsTablesOut">' + dsTablesLoadingHtml() + '</div>' +
            '</div>' +
            '</div>';

        html += '<div class="adm-section">' +
            ADM.sectionHead('bi-arrow-left-right', '切换数据源',
                '<span class="adm-hint">无需重启服务；失败自动回滚到当前数据源</span>') +
            '<div class="adm-card ds-card">' +
                '<div class="ds-card-head">' +
                    '<span class="ds-card-title"><i class="bi bi-hdd-network"></i> 目标数据源</span>' +
                    '<span class="ds-card-sub">当前：' +
                        ADM.badge(dsName(active), active === 'mysql' ? 'info' : 'ok') +
                    '</span>' +
                '</div>' +
                '<div class="ds-target-grid">' +
                    dsTargetCard('sqlite', 'bi-database', 'SQLite',
                        '本地文件 data/storage/store.db · 零配置、单机使用', selected === 'sqlite', active === 'sqlite') +
                    dsTargetCard('mysql', 'bi-hdd-stack', 'MySQL / MariaDB',
                        '外部数据库 · 在下方填写连接信息，支持自动建库', selected === 'mysql', active === 'mysql') +
                '</div>' +
                '<div class="ds-note" id="dsTargetNote"></div>' +
            '</div>' +
            dsMysqlCardHtml(mysql) +
            '<div class="adm-card ds-card">' +
                '<div class="ds-card-head">' +
                    '<span class="ds-card-title"><i class="bi bi-arrow-left-right"></i> 数据迁移</span>' +
                    '<span class="ds-card-sub">' + ADM.badge('可选', 'mute') + '</span>' +
                '</div>' +
                '<label class="ds-checkline"><input type="checkbox" id="dsMigrate" checked>' +
                    '<span><b>切换时把当前数据迁移到目标库</b><br>' +
                    '先导出当前数据源快照，再把共有的表逐表写入目标库；不勾选则只切换数据源，目标库已有数据保持不变。</span></label>' +
                '<div class="ds-subgrid" id="dsMigrateOpts">' +
                    '<label class="ds-field"><span class="ds-label">迁移模式</span>' +
                        '<select class="adm-select" id="dsMigrateMode">' +
                            '<option value="merge">合并补齐（保留目标已有）</option>' +
                            '<option value="replace">覆盖更新（同主键以来源为准）</option>' +
                            '<option value="overwrite">整库替换（先清空目标表）</option>' +
                        '</select></label>' +
                    '<div class="ds-field"><span class="ds-label">选项</span>' +
                        '<label class="ds-checkline"><input type="checkbox" id="dsSkipCache">' +
                        '<span>跳过可重建的缓存 / 日志表（目录缓存、操作日志等）</span></label>' +
                    '</div>' +
                    '<div class="ds-tip ds-field wide" id="dsModeTip"></div>' +
                '</div>' +
            '</div>' +
            '<div class="adm-card ds-card">' +
                '<div id="dsResultOut">' + dsResultHtml() + '</div>' +
                '<div id="dsProbeOut" class="ds-probe" hidden></div>' +
                '<div class="ds-actions">' +
                    '<button class="adm-btn ghost" id="dsBtnTest" type="button">' +
                        '<i class="bi bi-plug"></i> 测试目标连接</button>' +
                    '<button class="adm-btn primary" id="dsBtnSwitch" type="button">' +
                        '<i class="bi bi-arrow-left-right"></i> 切换数据源</button>' +
                    '<span class="adm-hint" id="dsActionHint"></span>' +
                '</div>' +
            '</div>' +
            '</div>';

        html += '<div class="adm-section">' +
            ADM.sectionHead('bi-info-circle', '使用说明', '') +
            '<div class="adm-card ds-card">' +
                '<div class="ds-note" style="margin-top:0">' +
                    '1. 选择目标数据源并填写 MySQL 配置（切换到 MySQL 时显示），可先点「测试目标连接」确认可连通。<br>' +
                    '2. 勾选「切换时把当前数据迁移到目标库」可把当前数据搬到新库；目标为空时推荐保留默认的「合并补齐」。<br>' +
                    '3. 点击「切换数据源」后立即生效并写回 <code>.env</code>，无需重启；切换失败会自动回滚，不会丢当前数据源。<br>' +
                    '4. 首次迁移建议先通过「在线更新 → 下载快照 / 备份」留一份快照。' +
                '</div>' +
            '</div>' +
            '</div>';

        el.innerHTML = html;
        dsBind(el);
        dsLoadTables(el);
    }

    function dsBind(el) {
        var mysqlCard = el.querySelector('#dsMysqlCard');
        if (mysqlCard) mysqlCard.style.display = DS.target === 'mysql' ? '' : 'none';

        el.querySelectorAll('input[name="dsTarget"]').forEach(function (radio) {
            radio.addEventListener('change', function () {
                if (!radio.checked) return;
                DS.target = radio.value;
                el.querySelectorAll('.ds-target').forEach(function (card) {
                    card.classList.toggle('active', card.dataset.dsTarget === DS.target);
                });
                if (mysqlCard) mysqlCard.style.display = DS.target === 'mysql' ? '' : 'none';
                dsUpdateHint(el);
            });
        });

        var mig = el.querySelector('#dsMigrate');
        var opts = el.querySelector('#dsMigrateOpts');
        if (mig && opts) {
            var syncMig = function () {
                opts.hidden = !mig.checked;
            };
            mig.addEventListener('change', syncMig);
            syncMig();
        }
        var modeSel = el.querySelector('#dsMigrateMode');
        if (modeSel) modeSel.addEventListener('change', function () { dsUpdateModeTip(el); });

        var btnTest = el.querySelector('#dsBtnTest');
        if (btnTest) btnTest.addEventListener('click', function () { dsTest(el, btnTest); });
        var btnSwitch = el.querySelector('#dsBtnSwitch');
        if (btnSwitch) btnSwitch.addEventListener('click', function () {
            dsSwitch(el, btnTest, btnSwitch);
        });
        var btnRefreshTables = el.querySelector('#dsBtnRefreshTables');
        if (btnRefreshTables) btnRefreshTables.addEventListener('click', function () {
            dsLoadTables(el);
        });
        var tablesOut = el.querySelector('#dsTablesOut');
        if (tablesOut) tablesOut.addEventListener('click', function (e) {
            var chip = (e.target && e.target.closest)
                ? e.target.closest('[data-ds-tbl-filter]') : null;
            if (!chip || !tablesOut.contains(chip)) return;
            var f = chip.getAttribute('data-ds-tbl-filter') || 'all';
            if (f !== 'all' && DS.tableFilter === f) f = 'all';
            DS.tableFilter = f;
            dsRefreshTablesView(el);
        });

        dsUpdateHint(el);
        dsUpdateModeTip(el);
    }

    function dsRefreshTablesView(el) {
        if (!DS.stats) return;
        var out = el.querySelector('#dsTablesOut');
        if (!out) return;
        out.innerHTML = dsTablesHtml(DS.stats, DS.state || {});
    }

    function dsUpdateHint(el) {
        var note = el.querySelector('#dsTargetNote');
        var hint = el.querySelector('#dsActionHint');
        if (DS.target === 'mysql') {
            if (note) note.textContent = '将切换为 MySQL：请确认下方连接配置，测试通过后再切换。';
            if (hint) hint.textContent = '切换后会写回项目根 .env（重启后保持）';
        } else {
            if (note) note.textContent = '将切换为本地 SQLite（data/storage/store.db）；当前 MySQL 配置会保留在 .env 中，之后可随时切回。';
            if (hint) hint.textContent = '切换后会写回项目根 .env（重启后保持）';
        }
    }

    function dsUpdateModeTip(el) {
        var tip = el.querySelector('#dsModeTip');
        var sel = el.querySelector('#dsMigrateMode');
        if (!tip || !sel) return;
        tip.textContent = DS_MODE_TIP[sel.value] || '';
    }

    function dsCollectMysql(el) {
        var host = dsVal(el, 'dsMysqlHost');
        var port = parseInt(dsVal(el, 'dsMysqlPort'), 10);
        var user = dsVal(el, 'dsMysqlUser');
        var database = dsVal(el, 'dsMysqlDb');
        var charset = dsVal(el, 'dsMysqlCharset') || 'utf8mb4';
        var socket = dsVal(el, 'dsMysqlSocket');
        if (!host) { ADM.toast('请填写 MySQL 主机', 'warn'); return null; }
        if (!isFinite(port) || port < 1 || port > 65535) {
            ADM.toast('MySQL 端口需为 1~65535 的整数', 'warn'); return null;
        }
        if (!user) { ADM.toast('请填写 MySQL 用户名', 'warn'); return null; }
        if (!database) { ADM.toast('请填写 MySQL 数据库名', 'warn'); return null; }
        var obj = {
            host: host,
            port: port,
            user: user,
            database: database,
            charset: charset,
            unix_socket: socket,
            auto_create_db: !!(el.querySelector('#dsAutoCreateDb') && el.querySelector('#dsAutoCreateDb').checked)
        };
        var passEl = el.querySelector('#dsMysqlPassword');
        var pass = passEl ? passEl.value : '';
        var clearEl = el.querySelector('#dsClearPassword');
        if (pass) obj.password = pass;
        else if (clearEl && clearEl.checked) obj.password = '';
        return obj;
    }

    function dsProbeHtml(target, r) {
        if (target === 'mysql') {
            var db = r.database_exists
                ? ADM.badge('数据库已存在', 'ok')
                : ADM.badge(r.will_create ? '不存在，切换时自动创建' : '数据库不存在', 'warn');
            return '<i class="bi bi-check-circle"></i><span>MySQL 可连接 ' +
                ADM.badge((r.flavor || 'mysql') + (r.version ? ' ' + r.version : ''), 'info') +
                ' · ' + dsEsc((r.host || '') + ':' + (r.port || '') + ' / ' + (r.database || '')) +
                ' · ' + db + '</span>';
        }
        return '<i class="bi bi-check-circle"></i><span>SQLite 可访问 · <span class="adm-cell-mono">' +
            dsEsc(r.path || '') + '</span>' +
            (r.exists ? ' · ' + ADM.bytes(r.size || 0) : ' · 将新建') + '</span>';
    }

    async function dsTest(el, btn) {
        if (DS.busy) return;
        var target = DS.target || 'sqlite';
        var body = { backend: target };
        if (target === 'mysql') {
            var cfg = dsCollectMysql(el);
            if (!cfg) return;
            body.mysql = cfg;
        }
        var out = el.querySelector('#dsProbeOut');
        var old = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = '<i class="bi bi-hourglass-split"></i> 测试中…';
        if (out) {
            out.hidden = false;
            out.className = 'ds-probe';
            out.innerHTML = '<i class="bi bi-hourglass-split"></i><span>正在测试目标连接…</span>';
        }
        try {
            var r = await ADM.api('/api/adm/datasource/test', { method: 'POST', body: body });
            if (out) {
                out.className = 'ds-probe ok';
                out.innerHTML = dsProbeHtml(target, r || {});
            }
            ADM.toast(target === 'mysql' ? 'MySQL 连接成功' : 'SQLite 可访问', 'ok');
        } catch (e) {
            var msg = (e && e.message) || String(e);
            if (out) {
                out.className = 'ds-probe err';
                out.innerHTML = '<i class="bi bi-x-circle"></i><span>测试失败：' + dsEsc(msg) + '</span>';
            }
            ADM.toast('连接测试失败', 'err');
        } finally {
            btn.disabled = false;
            btn.innerHTML = old;
        }
    }

    function dsSleep(ms) {
        return new Promise(function (resolve) { setTimeout(resolve, ms); });
    }

    function dsElapsedText(sec) {
        sec = Math.max(0, Math.floor(Number(sec) || 0));
        if (sec < 60) return sec + ' 秒';
        var m = Math.floor(sec / 60), s = sec % 60;
        return m + ' 分 ' + (s < 10 ? '0' : '') + s + ' 秒';
    }

    function dsOpenProgressModal(target, targetLabel, from, migrate, mode, skipCache) {
        var root = document.getElementById('admModalRoot');
        if (!root) {
            root = document.createElement('div');
            root.id = 'admModalRoot';
            document.body.appendChild(root);
        }
        var mask = document.createElement('div');
        mask.className = 'adm-modal-mask ds-progress-mask';
        var migDesc = migrate ? (DS_MODE_NAME[mode] || mode) : '不迁移数据';
        var targetText = dsName(target) + (targetLabel ? ' · ' + targetLabel : '');
        mask.innerHTML =
            '<div class="adm-modal ds-progress-box" role="dialog" aria-modal="true" aria-live="polite">' +
                '<div class="adm-modal-head">' +
                    '<i class="bi bi-arrow-repeat ds-prog-spin" id="dsProgIcon"></i>' +
                    '<span id="dsProgTitle">正在切换数据源</span>' +
                '</div>' +
                '<div class="adm-modal-body">' +
                    '<div class="ds-prog-top">' +
                        '<span id="dsProgMsg">任务已提交，正在准备执行…</span>' +
                        '<b id="dsProgPct">0%</b>' +
                    '</div>' +
                    '<div class="ds-prog-bar"><div class="ds-prog-fill" id="dsProgFill"></div></div>' +
                    '<div class="ds-prog-grid">' +
                        '<div class="ds-prog-item"><span>当前数据源</span><b>' + dsEsc(dsName(from)) + '</b></div>' +
                        '<div class="ds-prog-item"><span>目标数据源</span><b>' + dsEsc(targetText) + '</b></div>' +
                        '<div class="ds-prog-item"><span>数据迁移</span><b>' + dsEsc(migDesc) +
                            (migrate && skipCache ? ' · 跳过缓存表' : '') + '</b></div>' +
                        '<div class="ds-prog-item"><span>当前表</span><b id="dsProgTable">-</b></div>' +
                        '<div class="ds-prog-item"><span>表进度</span><b id="dsProgTables">-</b></div>' +
                        '<div class="ds-prog-item"><span>复制进度</span><b id="dsProgRows">-</b></div>' +
                        '<div class="ds-prog-item"><span>已用时间</span><b id="dsProgElapsed">0 秒</b></div>' +
                    '</div>' +
                    '<div class="ds-prog-log" id="dsProgLog"><div class="ds-prog-logline">等待任务启动…</div></div>' +
                '</div>' +
                '<div class="adm-modal-foot ds-prog-foot">' +
                    '<span class="adm-hint" id="dsProgHint">正在执行中，请勿关闭页面或重复提交，全部完成后才能继续。</span>' +
                    '<button class="adm-btn primary" id="dsProgDone" type="button" disabled>执行中…</button>' +
                '</div>' +
            '</div>';
        root.appendChild(mask);
        return mask;
    }

    function dsUpdateProgressModal(mask, p) {
        p = p || {};
        var pct = Math.max(0, Math.min(100, Number(p.percent || 0)));
        var fill = mask.querySelector('#dsProgFill');
        var pctEl = mask.querySelector('#dsProgPct');
        if (fill) fill.style.width = pct + '%';
        if (pctEl) pctEl.textContent = pct + '%';

        var msgEl = mask.querySelector('#dsProgMsg');
        if (msgEl) {
            msgEl.textContent = p.message || (p.status === 'done' ? '全部完成' : '正在处理…');
        }
        var tableEl = mask.querySelector('#dsProgTable');
        if (tableEl) {
            if (p.table) {
                var tr = '';
                if (p.table_rows_total) {
                    tr = '（' + (p.table_rows || 0) + ' / ' + p.table_rows_total + ' 行）';
                } else if (p.table_rows) {
                    tr = '（' + p.table_rows + ' 行）';
                }
                tableEl.textContent = p.table + tr;
            } else {
                tableEl.textContent = p.status === 'done' ? '全部完成' : '-';
            }
        }
        var tablesEl = mask.querySelector('#dsProgTables');
        if (tablesEl) {
            if (p.tables_total) {
                tablesEl.textContent = Math.min(p.tables_done || 0, p.tables_total) +
                    ' / ' + p.tables_total + ' 张表';
            } else {
                tablesEl.textContent = p.phase === 'done' ? '无待迁移表' : '-';
            }
        }
        var rowsEl = mask.querySelector('#dsProgRows');
        if (rowsEl) {
            if (p.rows || p.rows_changed) {
                rowsEl.textContent = '已处理 ' + (p.rows || 0) + ' 行 · 新写入 ' +
                    (p.rows_changed || 0) + ' 行';
            } else if (p.tables_total) {
                rowsEl.textContent = '已处理 0 行';
            } else {
                rowsEl.textContent = '-';
            }
        }
        var elapsedEl = mask.querySelector('#dsProgElapsed');
        if (elapsedEl && p.started_at) {
            var endTs = p.finished_at || (Date.now() / 1000);
            elapsedEl.textContent = dsElapsedText(endTs - p.started_at);
        }

        var evs = p.events;
        if (!Array.isArray(evs)) return;
        var lastEv = evs.length ? evs[evs.length - 1] : null;
        var logKey = (p.run_id || '') + ':' + evs.length + ':' +
            (lastEv ? (lastEv.t + ':' + lastEv.text) : '');
        if (mask._dsLogKey === logKey) return;
        mask._dsLogKey = logKey;
        var log = mask.querySelector('#dsProgLog');
        if (!log) return;
        if (!evs.length) {
            log.innerHTML = '<div class="ds-prog-logline">等待任务启动…</div>';
            return;
        }
        log.innerHTML = evs.map(function (ev) {
            var lv = ev.level === 'error' ? ' err' : (ev.level === 'ok' ? ' ok' :
                (ev.level === 'warn' ? ' warn' : ''));
            var t = ev.t ? new Date(ev.t * 1000).toLocaleTimeString() : '';
            return '<div class="ds-prog-logline' + lv + '"><time>' + dsEsc(t) + '</time><span>' +
                dsEsc(ev.text || '') + '</span></div>';
        }).join('');
        log.scrollTop = log.scrollHeight;
    }

    function dsFinishProgressModal(mask, p, ok) {
        var box = mask.querySelector('.ds-progress-box');
        if (box) box.classList.add(ok ? 'done' : 'error');
        var icon = mask.querySelector('#dsProgIcon');
        if (icon) {
            icon.classList.remove('ds-prog-spin');
            icon.className = 'bi ' + (ok ? 'bi-check-circle-fill' : 'bi-x-circle-fill');
        }
        var title = mask.querySelector('#dsProgTitle');
        if (title) title.textContent = ok ? '数据源切换完成' : '数据源切换失败';
        var fill = mask.querySelector('#dsProgFill');
        if (fill) fill.classList.add(ok ? 'done' : 'err');
        if (ok) {
            var pctEl = mask.querySelector('#dsProgPct');
            if (pctEl) pctEl.textContent = '100%';
            if (fill) fill.style.width = '100%';
        }
        var msgEl = mask.querySelector('#dsProgMsg');
        if (msgEl) {
            msgEl.textContent = ok ? (p.message || '全部完成') :
                (p.message || ('切换失败：' + (p.error || '未知错误')));
        }
        var hint = mask.querySelector('#dsProgHint');
        if (hint) {
            hint.textContent = ok
                ? '全部操作已完成，点击「完成」关闭并查看结果。'
                : '切换失败，当前数据源已保留或已回滚。';
        }
        var btn = mask.querySelector('#dsProgDone');
        if (btn) {
            btn.disabled = false;
            btn.textContent = ok ? '完成' : '关闭';
        }
    }

    async function dsSwitch(el, btnTest, btnSwitch) {
        if (DS.busy) return;
        var st = DS.state || {};
        var target = DS.target || 'sqlite';
        var from = st.backend || 'sqlite';
        var mysqlCfg = null;
        if (target === 'mysql') {
            mysqlCfg = dsCollectMysql(el);
            if (!mysqlCfg) return;
        }
        var migEl = el.querySelector('#dsMigrate');
        var migrate = !!(migEl && migEl.checked);
        var modeSel = el.querySelector('#dsMigrateMode');
        var mode = modeSel ? modeSel.value : 'merge';
        var skipEl = el.querySelector('#dsSkipCache');
        var skipCache = !!(skipEl && skipEl.checked);

        var desc = '当前数据源：<b>' + dsEsc(dsName(from)) + '</b><br>' +
            '目标数据源：<b>' + dsEsc(dsName(target)) + '</b>';
        if (target === 'mysql' && mysqlCfg) {
            desc += '<br><span class="adm-hint">' + dsEsc(mysqlCfg.host + ':' + mysqlCfg.port +
                ' / ' + mysqlCfg.database) + '</span>';
        }
        if (migrate) {
            desc += '<br>数据迁移：<b>' + dsEsc(DS_MODE_NAME[mode] || mode) + '</b>';
            if (mode === 'overwrite') {
                desc += '<br><span style="color:#fca5a5">注意：整库替换会清空目标表已有数据！</span>';
            }
            desc += '<br><span class="adm-hint">' +
                (skipCache ? '将跳过缓存 / 日志表。' : '将迁移全部表数据（含缓存 / 日志表）。') +
                '</span>';
        } else {
            desc += '<br><span class="adm-hint">不迁移数据：保留目标库已有数据；目标为空时仅自动建表与管理员账号。</span>';
        }
        desc += '<br><span class="adm-hint">切换立即生效并写回 .env（重启后保持）；失败会自动回滚到当前数据源。</span>';
        desc += '<br><span class="adm-hint">确认后将实时显示复制进度，全部完成后才可继续操作。</span>';

        var ok = await ADM.confirm('切换数据源', desc, '确认切换');
        if (!ok) return;

        DS.busy = true;
        var oldTxt = btnSwitch.innerHTML;
        btnSwitch.disabled = true;
        if (btnTest) btnTest.disabled = true;
        btnSwitch.innerHTML = '<i class="bi bi-hourglass-split"></i> 提交切换任务…';
        var resBox = el.querySelector('#dsResultOut');
        if (resBox) {
            resBox.innerHTML = '<div class="ds-notice info"><i class="bi bi-hourglass-split"></i><div>' +
                '正在提交切换到 ' + dsEsc(dsName(target)) + ' 的任务…</div></div>';
        }

        var body = {
            backend: target,
            migrate: migrate,
            mode: mode,
            skip_cache: skipCache,
            persist: true
        };
        if (mysqlCfg) body.mysql = mysqlCfg;

        var job;
        try {
            job = await ADM.api('/api/adm/datasource/switch/start', { method: 'POST', body: body });
        } catch (e) {
            DS.busy = false;
            var msg = (e && e.message) || String(e);
            if (resBox) {
                resBox.innerHTML = '<div class="ds-notice err"><i class="bi bi-x-circle"></i><div>' +
                    '提交切换任务失败：' + dsEsc(msg) + '<br><span class="adm-hint">当前仍使用 ' +
                    dsEsc(dsName(from)) + '</span></div></div>';
            }
            ADM.toast('提交数据源切换失败', 'err');
            btnSwitch.disabled = false;
            if (btnTest) btnTest.disabled = false;
            btnSwitch.innerHTML = oldTxt;
            return;
        }
        var runId = job && job.run_id;
        if (!runId) {
            DS.busy = false;
            if (resBox) {
                resBox.innerHTML = '<div class="ds-notice err"><i class="bi bi-x-circle"></i><div>' +
                    '提交切换任务失败：服务端未返回任务编号<br><span class="adm-hint">当前仍使用 ' +
                    dsEsc(dsName(from)) + '</span></div></div>';
            }
            ADM.toast('提交数据源切换失败', 'err');
            btnSwitch.disabled = false;
            if (btnTest) btnTest.disabled = false;
            btnSwitch.innerHTML = oldTxt;
            return;
        }

        var targetLabel = target === 'mysql' && mysqlCfg
            ? (mysqlCfg.host + ':' + mysqlCfg.port + ' / ' + mysqlCfg.database)
            : (target === 'sqlite' ? 'data/storage/store.db' : '');
        var mask = dsOpenProgressModal(target, targetLabel, from, migrate, mode, skipCache);
        if (job.progress) dsUpdateProgressModal(mask, job.progress);

        var resultP = null;
        var failures = 0;
        var missing = 0;
        var shouldReload = false;
        while (!resultP) {
            await dsSleep(300);
            var resp;
            try {
                resp = await ADM.api('/api/adm/datasource/switch/progress?run_id=' +
                    encodeURIComponent(runId) + '&_=' + Date.now());
                failures = 0;
            } catch (e) {
                failures++;
                if (failures >= 8) {
                    resultP = {
                        status: 'error',
                        message: '无法获取切换进度：' + ((e && e.message) || String(e)),
                        error: (e && e.message) || String(e)
                    };
                    shouldReload = true;
                    break;
                }
                var hintEl = mask.querySelector('#dsProgHint');
                if (hintEl) hintEl.textContent = '获取进度失败，正在重试（' + failures + '/8）…';
                continue;
            }
            var p = resp && resp.progress ? resp.progress : null;
            if (!p) {
                missing++;
                if (missing >= 3) {
                    resultP = {
                        status: 'error',
                        message: '无法获取切换进度（任务可能已结束或服务已重启），请刷新页面确认当前数据源状态。',
                        error: '切换进度不存在'
                    };
                    shouldReload = true;
                    break;
                }
                continue;
            }
            missing = 0;
            dsUpdateProgressModal(mask, p);
            if (p.status === 'done' || p.status === 'error') resultP = p;
        }

        if (resultP.status === 'done') {
            dsUpdateProgressModal(mask, resultP);
            dsFinishProgressModal(mask, resultP, true);
        } else {
            if (!resultP.message) {
                resultP.message = '切换失败：' + (resultP.error || '未知错误');
            }
            dsUpdateProgressModal(mask, resultP);
            dsFinishProgressModal(mask, resultP, false);
        }

        var doneBtn = mask.querySelector('#dsProgDone');
        await new Promise(function (resolve) {
            doneBtn.addEventListener('click', function () {
                if (doneBtn.disabled) return;
                mask.remove();
                resolve();
            });
        });
        DS.busy = false;

        if (resultP.status === 'done') {
            var r = resultP.result || resultP;
            DS.result = r;
            DS.state = r;
            DS.target = r.backend || target;
            dsRender(el);
            ADM.toast('已切换到 ' + dsName(r.backend || target), 'ok');
        } else if (shouldReload) {
            await dsLoad(el);
            ADM.toast('未获取到完整切换进度，已刷新当前数据源状态', 'warn');
        } else {
            var box = el.querySelector('#dsResultOut');
            if (box) {
                box.innerHTML = '<div class="ds-notice err"><i class="bi bi-x-circle"></i><div>' +
                    '切换失败：' + dsEsc(resultP.error || resultP.message || '未知错误') +
                    '<br><span class="adm-hint">当前仍使用 ' + dsEsc(dsName(from)) + '</span></div></div>';
            }
            if (btnSwitch) { btnSwitch.disabled = false; btnSwitch.innerHTML = oldTxt; }
            if (btnTest) btnTest.disabled = false;
            ADM.toast('数据源切换失败', 'err');
        }
    }
})();
