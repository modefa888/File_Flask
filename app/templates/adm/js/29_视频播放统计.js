/* 后台管理：视频播放统计（独立模块）。
 * 数据来自 /api/video_play_stats（服务端 video_play_stats 表），与播放器本地统计无关。 */
ADM.modules.push({
    id: 'videoplay',
    name: '视频播放统计',
    subtitle: '按文件累计的真实播放时长与起播次数（服务端统计）',
    icon: 'bi-play-circle',
    async load(el) {
        el.innerHTML = ADM.loading('正在汇总播放统计…');
        var d = await ADM.api('/api/video_play_stats');
        var files = d.files || {}, total = d.total || 0;

        /* files: { path: {seconds, plays, lastAt} }，lastAt 为毫秒时间戳 */
        var rows = Object.keys(files).map(function (path) {
            var f = files[path] || {};
            return {
                path: path,
                name: path.split(/[\\/]/).pop() || path,
                seconds: Number(f.seconds) || 0,
                plays: Number(f.plays) || 0,
                last_at: (Number(f.lastAt) || 0) / 1000,   // 毫秒 → 秒，与 ADM.dt 一致
            };
        });
        rows.sort(function (a, b) { return b.seconds - a.seconds; });

        var totalPlays = rows.reduce(function (s, r) { return s + r.plays; }, 0);
        var lastAt = rows.reduce(function (m, r) { return Math.max(m, r.last_at); }, 0);

        var html = '';
        html += '<div class="adm-section">' + ADM.sectionHead('bi-play-circle', '播放总览',
            '<span class="adm-hint">按文件累计真实播放时长 · 服务端统计</span>' +
            '<button class="adm-btn ghost" id="vpReset" type="button"><i class="bi bi-trash3"></i> 清空统计</button>') +
            '<div class="adm-stat-grid">';
        html += ADM.stat('bi-clock-history', '累计播放时长', ADM.dur(total),
            rows.length + ' 个视频 · ' + totalPlays + ' 次起播');
        html += ADM.stat('bi-camera-video', '统计视频数', rows.length, '有播放记录的视频');
        html += ADM.stat('bi-play-fill', '累计起播次数', totalPlays, '开始播放次数');
        html += ADM.stat('bi-calendar2-check', '最近播放', lastAt ? ADM.dt(lastAt) : '-', '最后一次播放时间');
        html += '</div></div>';

        html += '<div class="adm-section">' + ADM.sectionHead('bi-list-ul', '按文件明细') +
            '<div class="adm-card">';
        html += ADM.table([
            { label: '视频文件', render: function (r) {
                return '<span class="adm-cell-strong" title="' + ADM.esc(r.path) + '">' + ADM.esc(r.name) + '</span>';
            } },
            { label: '累计时长', render: function (r) {
                return '<span class="adm-cell-mono">' + ADM.dur(r.seconds) + '</span>';
            } },
            { label: '播放次数', render: function (r) { return (r.plays || 0) + ' 次'; } },
            { label: '最近播放', render: function (r) { return ADM.dt(r.last_at); } },
            { label: '路径', render: function (r) {
                return '<span class="adm-cell-mono" title="' + ADM.esc(r.path) + '">' + ADM.esc(r.path) + '</span>';
            } }
        ], rows, { key: 'vp-files', pageSize: 10, empty: '暂无播放记录' });
        html += '</div></div>';

        el.innerHTML = html;
        ADM.mountTables(el);

        var resetBtn = document.getElementById('vpReset');
        if (resetBtn) resetBtn.addEventListener('click', async function () {
            var ok = await ADM.confirm('清空播放统计',
                '将清空服务端所有视频的累计播放时长与起播次数，此操作不可撤销。', '确认清空');
            if (!ok) return;
            try {
                await ADM.api('/api/video_play_stats/reset', { method: 'POST', body: {} });
                ADM.toast('播放统计已清空', 'ok');
                ADM.reload();
            } catch (e) { ADM.toast('清空失败：' + e.message, 'err'); }
        });
    }
});
