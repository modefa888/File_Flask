/* 后台管理：其他模块历史记录
 * 把散落在各功能页里的「历史记录」集中到「操作历史」里的一个标签页统一查看。
 * 每个来源把原始记录映射成统一结构：{ ts, title, sub, ok, status, detail HTML }，
 * 再交给 ADM.table 做前端搜索 / 分页 / 行详情。 */
(function () {
    /* 各数据源定义：
     *   url     接口地址（返回数组，或 items/records/logs 字段）
     *   pick    从响应里取数组
     *   map     原始记录 → 统一结构；返回 null 表示丢弃该条 */
    var SOURCES = [
        {
            id: 'git', name: 'Git 推送', icon: 'bi-github',
            url: '/api/git/push/history?limit=500', pick: 'items',
            map: function (r) {
                var ok = !!r.ok;
                return {
                    ts: r.ts,
                    title: (r.repo || '-') + ' · ' + (r.branch || '-'),
                    sub: (r.commits != null ? r.commits + ' 个提交' : ''),
                    ok: ok,
                    status: r.status || (ok ? '成功' : '失败'),
                    detail: [
                        ['仓库', r.repo], ['分支', r.branch], ['提交数', r.commits],
                        ['状态', r.status], ['详情', r.detail], ['时间', r.ts]
                    ]
                };
            }
        },
        {
            id: 'cron', name: '定时通知', icon: 'bi-alarm',
            url: '/api/cron/notify-history?page=1&page_size=500', pick: 'records',
            map: function (r) {
                return notifyMap(r, '定时任务');
            }
        },
        {
            id: 'ainotify', name: 'AI 通知', icon: 'bi-send',
            url: '/api/ai/notify/history?page=1&page_size=500', pick: 'items',
            map: function (r) { return notifyMap(r, 'AI 助手'); }
        },
        {
            id: 'dlnotify', name: '下载通知', icon: 'bi-download',
            url: '/api/dl/notify/history?limit=300', pick: 'items',
            map: function (r) { return notifyMap(r, '下载'); }
        },
        {
            id: 'hook', name: 'WebHook 日志', icon: 'bi-broadcast',
            url: '/api/hooks/logs?limit=500', pick: 'logs',
            map: function (r) {
                var ok = r.ok !== false && r.status !== 'fail' && r.success !== false;
                return {
                    ts: r.created_at || r.ts || r.time,
                    title: r.hook_name || r.name || r.hook_id || 'WebHook',
                    sub: r.event || r.action || r.url || '',
                    ok: ok,
                    status: r.status || r.result || (ok ? '成功' : '失败'),
                    detail: pairsOf(r, ['created_at', 'hook_id', 'hook_name', 'event', 'status', 'ok', 'detail', 'payload', 'error'])
                };
            }
        },
        {
            id: 'env', name: '环境安装', icon: 'bi-tools',
            url: '/api/env/install/history?limit=300', pick: 'items',
            map: function (r) {
                var ok = !!r.ok;
                return {
                    ts: r.started_at,
                    title: r.label || r.rid || '安装任务',
                    sub: [r.version, r.mode, r.source].filter(Boolean).join(' · '),
                    ok: ok,
                    status: r.cancelled ? '已取消' : (ok ? '成功' : (r.error || '失败')),
                    detail: pairsOf(r, ['label', 'rid', 'version', 'mode', 'source', 'ok', 'cancelled', 'error', 'installed', 'elapsed', 'started_at', 'finished_at'])
                };
            }
        },
        {
            id: 'wb', name: 'WorkBuddy 签到', icon: 'bi-coin',
            url: '/api/workbuddy/history?page=1&page_size=500', pick: 'items',
            map: checkinMap
        },
        {
            id: 'trae', name: 'Trae CN 签到', icon: 'bi-lightning-charge',
            url: '/api/traecn/history?page=1&page_size=500', pick: 'items',
            map: checkinMap
        },
        {
            id: 'codearts', name: 'CodeArts 签到', icon: 'bi-cloud',
            url: '/api/codearts/history?page=1&page_size=500', pick: 'items',
            map: checkinMap
        }
    ];

    /* 通知类记录统一映射（定时 / AI / 下载共用 notifications 的结构） */
    function notifyMap(r, fallbackKind) {
        var ok = r.ok !== false;
        var channels = r.channels || {};
        var chNames = Object.keys(channels).filter(function (k) { return channels[k] && channels[k].ok; });
        var detail = [
            ['来源', r.source || r.kind || fallbackKind],
            ['类型', r.kind || '-'],
            ['通道', chNames.join(', ') || r.channel || '-'],
            ['标题', r.title],
            ['内容', r.body],
            ['时间', ADM.dt(r.ts)],
            ['任务', r.task_id || '-'], ['执行', r.run_id || '-']
        ];
        Object.keys(channels).forEach(function (k) {
            detail.push([k, channels[k] && channels[k].ok ? '成功' : (channels[k] && channels[k].detail) || '失败']);
        });
        return {
            ts: r.ts,
            title: r.title || (r.kind || fallbackKind) + ' 通知',
            sub: (r.body || '').slice(0, 80),
            ok: ok,
            status: ok ? '已发送' : '失败',
            detail: detail
        };
    }

    /* 签到记录统一映射 */
    function checkinMap(r) {
        var ok = r.status === 'success' || r.status === '已签到';
        return {
            ts: r.at || (r.day ? r.day + ' 00:00:00' : ''),
            title: r.status_text || r.status || '签到',
            sub: [r.uid, r.credit != null ? '+' + r.credit + ' 积分' : '',
                  r.streak_days ? '连签 ' + r.streak_days + ' 天' : ''].filter(Boolean).join(' · '),
            ok: ok,
            status: r.status_text || r.status || '-',
            detail: pairsOf(r, ['day', 'at_text', 'uid', 'status_text', 'credit', 'streak_days', 'source', 'message'])
        };
    }

    /* 把对象按给定字段列表转成 [[label, value]...] */
    function pairsOf(obj, keys) {
        return keys.filter(function (k) { return obj[k] !== undefined && obj[k] !== null && obj[k] !== ''; })
            .map(function (k) {
                var v = obj[k];
                if (typeof v === 'boolean') v = v ? '是' : '否';
                else if (typeof v === 'object') { try { v = JSON.stringify(v); } catch (e) { v = String(v); } }
                return [k, v];
            });
    }

    /* 时间排序（统一 ts 可能是秒级时间戳或日期字符串） */
    function tsValue(ts) {
        if (!ts) return 0;
        if (/^\d+$/.test(String(ts))) return Number(ts) * 1000;
        var t = Date.parse(String(ts).replace(' ', 'T'));
        return isNaN(t) ? 0 : t;
    }

    /* 把每个来源都作为一个独立标签交给操作历史页：
     * 页面按 sources 生成 tab，onShow 时调用 render(host, src) 懒加载。 */
    window.ADM_OTHER_HISTORY = {
        sources: SOURCES,
        render: renderSource
    };

    async function renderSource(host, src) {
        host.innerHTML = ADM.loading('正在加载「' + ADM.esc(src.name) + '」记录…');
        var rows = [];
        try {
            var d = await ADM.api(src.url);
            var raw = src.pick ? (d[src.pick] || []) : (Array.isArray(d) ? d : []);
            rows = (raw || []).map(src.map).filter(Boolean);
        } catch (e) {
            host.innerHTML = '<div class="adm-card"><div class="adm-hint" style="padding:20px">' +
                '读取「' + ADM.esc(src.name) + '」记录失败：' + ADM.esc((e && e.message) || e) + '</div></div>';
            return;
        }
        rows.sort(function (a, b) { return tsValue(b.ts) - tsValue(a.ts); });

        var cols = [
            { label: '时间', render: function (r) {
                var t = ADM.dt(r.ts);
                if (t === '-' && r.ts) t = ADM.tsText(r.ts);
                return '<span class="adm-cell-mono">' + ADM.esc(t) + '</span>';
            } },
            { label: '项目', render: function (r) {
                return '<span class="adm-cell-strong">' + ADM.esc(r.title || '-') + '</span>' +
                    (r.sub ? '<div class="adm-hint" style="margin-top:2px">' + ADM.esc(r.sub) + '</div>' : '');
            } },
            { label: '状态', render: function (r) {
                return ADM.badge(r.status || '-', r.ok ? 'ok' : 'bad');
            } }
        ];
        host.innerHTML = ADM.table(cols, rows, {
            key: 'other-history-' + src.id,
            pageSize: 15,
            reset: true,
            empty: '该模块暂无历史记录',
            detailTitle: function (r) { return r.title || src.name; },
            detail: function (r) {
                return '<div style="font-size:12.5px;line-height:1.7">' + (r.detail || []).map(function (p) {
                    return '<div class="adm-op-line"><span class="adm-op-line-k">' + ADM.esc(p[0]) +
                        '</span><span class="adm-op-line-v">' + ADM.esc(String(p[1])) + '</span></div>';
                }).join('') + '</div>';
            }
        });
        ADM.mountTables(host);
    }

    window.ADM_OTHER_HISTORY_RENDER = renderSource;
})();
