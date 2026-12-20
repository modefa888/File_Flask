        // ========== 文件预览 ==========
        const _TEXT_EXTS = new Set(['txt', 'md', 'py', 'js', 'ts', 'jsx', 'tsx', 'html', 'htm', 'css', 'scss', 'less', 'json', 'xml', 'yml', 'yaml', 'ini', 'cfg', 'conf', 'env', 'sh', 'bat', 'ps1', 'rs', 'go', 'java', 'c', 'cpp', 'h', 'hpp', 'cs', 'rb', 'php', 'sql', 'log', 'csv', 'toml']);
        const _IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'gif', 'svg', 'webp', 'bmp', 'ico']);
        const _VIDEO_EXTS = new Set(['mp4', 'webm', 'mkv', 'avi', 'mov', 'm4v', 'ogg', 'flv']);
        const _AUDIO_EXTS = new Set(['mp3', 'wav', 'ogg', 'flac', 'aac', 'm4a', 'opus', 'wma', 'mp2']);
        // IPTV 频道列表：走 /api/iptv/playlist + hls.js，不能当普通文本或视频处理
        const _IPTV_EXTS = new Set(['m3u', 'm3u8']);
        // 表格文件：像 IDE 一样用数据网格打开，不再显示成一大坨纯文本
        const _SHEET_EXTS = new Set(['csv', 'tsv', 'xlsx', 'xlsm', 'xltx', 'xltm', 'xls', 'et', 'ett']);

        function _sheetColName(i) {
            let s = '';
            let n = i + 1;
            while (n > 0) {
                s = String.fromCharCode(65 + (n - 1) % 26) + s;
                n = Math.floor((n - 1) / 26);
            }
            return s;
        }

        // 只读表格视图：最多渲染 300 行 × 40 列，避免大表把浏览器卡死；
        // 需要看全量 / 编辑时点「用编辑器打开」进 IDE 的完整表格编辑器。
        function _renderSheetPreview(body, d, absPath) {
            const MAX_ROWS = 300, MAX_COLS = 40;
            const rows = Array.isArray(d.data) ? d.data : [];
            const shown = rows.slice(0, MAX_ROWS);
            let cols = Math.min(Math.max(d.cols || 0, ...rows.map(r => (r || []).length)), MAX_COLS);
            if (!isFinite(cols) || cols < 1) cols = 1;
            const heads = [];
            for (let c = 0; c < cols; c++) heads.push(`<th class="sh-col">${_sheetColName(c)}</th>`);
            const trs = shown.map((r, i) => {
                const tds = [];
                for (let c = 0; c < cols; c++) {
                    const v = r && r[c] != null ? String(r[c]) : '';
                    tds.push(`<td title="${_escapeHtml(v)}">${_escapeHtml(v)}</td>`);
                }
                return `<tr><th class="sh-row">${i + 1}</th>${tds.join('')}</tr>`;
            });
            const tsv = shown.map(r => (r || []).slice(0, cols)
                .map(v => v == null ? '' : String(v)).join('\t')).join('\n');
            const limited = rows.length > MAX_ROWS || (d.cols || 0) > MAX_COLS;
            body.className = 'preview-body preview-sheet';
            body.innerHTML = `
                <div class="sheetv-bar">
                    <span class="sheetv-stat"><i class="bi bi-table"></i> ${d.rows || 0} 行 × ${d.cols || 0} 列${d.truncated ? ' · 源文件已截断' : ''}${limited ? ' · 仅显示前 ' + MAX_ROWS + ' 行 / ' + MAX_COLS + ' 列' : ''}</span>
                    <button class="sheetv-ide" id="sheetOpenIdeBtn" title="在 IDE 中用完整表格编辑器打开"><i class="bi bi-pencil-square"></i> 用编辑器打开</button>
                </div>
                <div class="sheetv-scroll">
                    <table class="sheetv-table">
                        <thead><tr><th class="sh-corner"></th>${heads.join('')}</tr></thead>
                        <tbody>${trs.join('')}</tbody>
                    </table>
                </div>
                <pre style="display:none">${_escapeHtml(tsv)}</pre>`;
            const btn = document.getElementById('sheetOpenIdeBtn');
            if (btn) btn.addEventListener('click', () => {
                const parentDir = absPath.slice(0, absPath.lastIndexOf('/')) || '/';
                window.open('/ide?path=' + encodeURIComponent(parentDir) + '&file=' + encodeURIComponent(absPath), '_blank');
            });
            document.getElementById('previewCopyBtn').style.display = '';
        }

        // 视频预览的键盘监听清理函数：由 previewFile 内部赋值，closePreview 时调用
        let _videoPreviewUnbind = null;
        // 预览「收起」后的右下角悬浮胶囊
        let _previewCollapsedBtn = null;

        // ===== 外部预览队列（搜索结果顺序）=====
        // 搜索面板点预览时注入：让「上一张/下一张/播放下一个」按搜索结果顺序切换，
        // 而不是按文件所在目录（搜索结果常跨目录，目录列表可能还没加载，导致按钮点了没反应）。
        let _previewQueue = null;   // { paths: [...], current: '绝对路径' }

        function _setPreviewQueue(paths, current) {
            if (!Array.isArray(paths) || !paths.length) { _previewQueue = null; return; }
            _previewQueue = { paths: paths.slice(), current: current || '' };
        }

        // 返回队列中相对当前文件偏移 delta 的下一个路径；不在队列或无下一个时返回 null
        function _previewQueueStep(delta) {
            const q = _previewQueue;
            if (!q || !q.paths.length) return null;
            let idx = q.paths.indexOf(q.current);
            if (idx < 0) return null;
            const next = idx + delta;
            if (next < 0 || next >= q.paths.length) return null;
            return q.paths[next];
        }
        window._setPreviewQueue = _setPreviewQueue;

        // 安全取「已缓冲到的最大时间点」：media.buffered 是实时 TimeRanges，区间数随时可能
        // 被合并/回收，先读 length 再 end(length - 1) 会抛 IndexSizeError 打断回调
        function _bufferedEnd(media) {
            try {
                const b = media.buffered;
                const n = b.length;          // 只读一次
                return n > 0 ? b.end(n - 1) : 0;
            } catch (err) {
                return 0;
            }
        }

        function _canPreview(ext) {
            const e = (ext || '').toLowerCase();
            // 视频走 /api/stream 流式播放（支持 Range，边下边播），不会把整个文件读进内存
            return _TEXT_EXTS.has(e) || _IMAGE_EXTS.has(e) || _VIDEO_EXTS.has(e) || _AUDIO_EXTS.has(e) || _IPTV_EXTS.has(e);
        }

        // 点开头文件（.env / .env.example / .npmrc 等）没有常规扩展名，按首段名匹配视为文本
        const _DOTFILE_TEXT_STEMS = new Set(['env', 'npmrc', 'nvmrc', 'bashrc', 'zshrc', 'profile', 'vimrc', 'curlrc', 'wgetrc', 'gitignore', 'gitattributes', 'gitmodules', 'gitconfig', 'dockerignore', 'editorconfig', 'prettierrc', 'eslintrc', 'babelrc', 'stylelintrc', 'flake8', 'pypirc', 'htaccess', 'python-version']);
        function _isDotfileText(p) {
            const name = (String(p || '').split('/').pop() || '').toLowerCase();
            if (!name.startsWith('.')) return false;
            const segs = name.split('.').filter(Boolean);
            return segs.length > 0 && _DOTFILE_TEXT_STEMS.has(segs[0]);
        }

        // 按完整路径判定可预览性：先按扩展名，再按点文件名兜底（.env 这类后端 ext 为空）
        function _canPreviewPath(p) {
            if (_canPreview(String(p || '').split('.').pop())) return true;
            return _isDotfileText(p);
        }

        // 压缩包内成员：视频必须先整体解压才能播放，大文件会占满内存，因此仅支持下载
        function _canPreviewZipMember(ext) {
            const e = (ext || '').toLowerCase();
            return _TEXT_EXTS.has(e) || _IMAGE_EXTS.has(e);
        }

        function _escapeHtml(str) {
            return str.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
        }

        function previewFile(absPath) {
            const ext = (absPath.split('.').pop() || '').toLowerCase();
            // 上一次视频预览可能仍挂着方向键监听，切换前先清理
            if (_videoPreviewUnbind) {
                try { _videoPreviewUnbind(); } catch (err) { /* ignore */ }
                _videoPreviewUnbind = null;
            }
            if (_isZip(ext)) {
                openZipViewer(absPath, '');
                return;
            }
            if (!_canPreviewPath(absPath)) return;
            const container = document.getElementById('previewContainer');
            // innerHTML 重建会移除旧的收起胶囊/迷你窗，重置引用与监听，避免指向已卸载节点
            _previewCollapsedBtn = null;
            _detachPreviewCapsuleMedia();
            const extLabel = ext ? ext.toUpperCase() : '未知';
            const fileName = absPath.split('/').pop();
            const isTextFile = _TEXT_EXTS.has(ext) || _isDotfileText(absPath);
            const isMarkdown = ext === 'md' || ext === 'markdown';
            let _mdRaw = '';
            let _mdSourceMode = false;
            const isVideoFile = _VIDEO_EXTS.has(ext);
            const isImageFile = _IMAGE_EXTS.has(ext);
            const isIptvFile = _IPTV_EXTS.has(ext);
            container.innerHTML = `
            <div class="preview-overlay">
                <div class="preview-modal">
                    <div class="preview-header">
                        <div style="display:flex;align-items:center;justify-content:space-between;flex:1;min-width:0;">
                            <div class="preview-title" style="display:flex;align-items:center;gap:8px;overflow:hidden;">
                                <span><i class="bi bi-eye"></i></span>
                                <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${fileName}</span>
                            </div>
                            <div class="preview-actions">
                                ${isTextFile ? `<button class="btn" id="previewEditBtn" style="background:#2563eb;color:white;padding:4px 10px;border-radius:6px;border:none;cursor:pointer;font-size:0.78rem;display:flex;align-items:center;gap:4px;"><i class="bi bi-pencil-square"></i> 编辑</button>` : ''}
                                ${isMarkdown ? `<button class="btn" id="previewMdToggleBtn" title="切换渲染 / 源码"><i class="bi bi-code-slash"></i> 源码</button>` : ''}
                                <button class="btn btn-copy" id="previewCopyBtn"><i class="bi bi-clipboard"></i> 复制</button>
                                <button class="btn btn-share-preview" id="previewShareBtn" title="分享此文件"><i class="bi bi-share"></i></button>
                                <button class="btn btn-collapse-preview" id="previewMinBtn" title="收起（后台继续播放）"><i class="bi bi-arrows-angle-contract"></i></button>
                                <button class="btn btn-close-preview" id="previewCloseBtn"><i class="bi bi-x-lg"></i></button>
                            </div>
                        </div>
                    </div>
                    <div class="preview-body preview-loading">
                        <div class="spinner-border" role="status"></div>
                    </div>
                </div>
            </div>
        `;
            document.getElementById('previewMinBtn').addEventListener('click', _collapsePreview);
            document.getElementById('previewShareBtn').addEventListener('click', () => openShareDialog(absPath));
            document.getElementById('previewCloseBtn').addEventListener('click', _confirmClosePreview);
            document.getElementById('previewCopyBtn').addEventListener('click', _copyPreview);
            if (isMarkdown) {
                document.getElementById('previewMdToggleBtn').addEventListener('click', () => {
                    const target = document.getElementById('mdRenderTarget');
                    const btn = document.getElementById('previewMdToggleBtn');
                    if (!target || !btn) return;
                    _mdSourceMode = !_mdSourceMode;
                    if (_mdSourceMode) {
                        target.innerHTML = `<pre>${_escapeHtml(_mdRaw)}</pre>`;
                        btn.innerHTML = '<i class="bi bi-card-text"></i> 渲染';
                    } else {
                        target.innerHTML = '<div class="md-loading">正在渲染 Markdown…</div>';
                        window._mdRenderAsync(_mdRaw).then(html => {
                            if (target.isConnected) target.innerHTML = html;
                        });
                        btn.innerHTML = '<i class="bi bi-code-slash"></i> 源码';
                    }
                });
            }
            if (isTextFile) {
                document.getElementById('previewEditBtn').addEventListener('click', () => {
                    closePreview();
                    openEditor(absPath, false);
                });
            }
            // 只允许点右上角「×」关闭，点击遮罩/其他区域不关闭
            container.querySelector('.preview-overlay').addEventListener('click', (e) => e.stopPropagation());
            const body = container.querySelector('.preview-body');

            // 表格文件：走 /api/sheet/read，渲染成和 IDE 一致的数据网格
            if (_SHEET_EXTS.has(ext)) {
                body.classList.remove('preview-loading');
                fetch('/api/sheet/read?path=' + encodeURIComponent(absPath))
                    .then(r => r.json())
                    .then(d => {
                        if (!d || !d.ok) throw new Error((d && d.error) || '解析表格失败');
                        _renderSheetPreview(body, d, absPath);
                    })
                    .catch(err => {
                        body.className = 'preview-body preview-error';
                        body.innerHTML = `<i class="bi bi-exclamation-circle"></i><span>表格加载失败: ${_escapeHtml(err.message || String(err))}</span>`;
                        document.getElementById('previewCopyBtn').style.display = 'none';
                    });
                return;
            }
            // m3u / m3u8：复用 IDE 的 IPTV 播放器（频道分组、点台即播、HLS 代理、观看记录）
            if (isIptvFile) {
                body.classList.remove('preview-loading');
                if (typeof window.iptvBuildStandalone === 'function') {
                    body.appendChild(window.iptvBuildStandalone(body, absPath));
                } else {
                    body.innerHTML = '<div style="display:flex;align-items:center;justify-content:center;height:100%;gap:8px;color:#94a3b8;"><i class="bi bi-exclamation-triangle"></i> IPTV 播放器未加载，请硬刷新页面</div>';
                }
                return;
            }
            // 音乐文件：直接构建「封面 + 歌词滚动」播放器
            // （后端 /api/stream 原生支持音频流式播放，无需走 /api/preview）
            if (_AUDIO_EXTS.has(ext)) {
                document.getElementById('previewCopyBtn').style.display = 'none';
                _buildMusicPlayer(body, absPath);
                return;
            }

            // 视频键盘快进/快退：单击方向键 ±5s
            const SEEK_STEP = 5;
            let videoKeyHandler = null;
            let videoTipTimer = null;
            let videoTipHideTimer = null;
            // 自定义播放器的额外清理（空格/M/F 键、自动隐藏等），由 _bindVideoPlayer 返回
            let _videoExtraCleanup = null;

            // 快进/快退屏幕提示（显示在播放控制条上方）
            function showSeekTip(text, icon) {
                const tip = body.querySelector('.video-seek-tip');
                if (!tip) return;
                tip.innerHTML = `<i class="bi ${icon}"></i> ${text}`;
                tip.style.opacity = '1';
                tip.style.transform = 'translate(-50%, 0)';
                clearTimeout(videoTipTimer);
                videoTipTimer = setTimeout(() => {
                    tip.style.opacity = '0';
                    tip.style.transform = 'translate(-50%, 8px)';
                }, 800);
            }

            function bindVideoKeys() {
                const video = body.querySelector('video');
                if (!video || videoKeyHandler) return;
                // 锁定默认步长（部分浏览器/UA 下默认方向键步长为 10s，仅作用于本视频元素）
                try { video.setAttribute('data-seek-step', SEEK_STEP); } catch (err) { /* ignore */ }
                videoKeyHandler = function (e) {
                    if (e.key !== 'ArrowRight' && e.key !== 'ArrowLeft') return;
                    // 避免在输入框中触发
                    const tag = (e.target && e.target.tagName || '').toLowerCase();
                    if (tag === 'input' || tag === 'textarea' || (e.target && e.target.isContentEditable)) return;
                    // 阻止浏览器默认的 10s 步进，统一为 5s
                    e.preventDefault();
                    e.stopPropagation();
                    // 转码播放时不能直接改 currentTime（fMP4 流不支持 Range 定位），
                    // 由 _bindVideoPlayer 暴露的 _vpSeekBy 换算成 -ss 重新起流
                    if (typeof body._vpSeekBy === 'function') {
                        body._vpSeekBy(e.key === 'ArrowRight' ? SEEK_STEP : -SEEK_STEP);
                    } else {
                        const dur = isFinite(video.duration) ? video.duration : Infinity;
                        if (e.key === 'ArrowRight') video.currentTime = Math.min(dur, video.currentTime + SEEK_STEP);
                        else video.currentTime = Math.max(0, video.currentTime - SEEK_STEP);
                    }
                    showSeekTip(e.key === 'ArrowRight' ? '快进 5 秒' : '后退 5 秒',
                        e.key === 'ArrowRight' ? 'bi-chevron-double-right' : 'bi-chevron-double-left');
                };
                // 捕获阶段拦截，确保先于默认行为执行
                document.addEventListener('keydown', videoKeyHandler, true);
            }
            function unbindVideoKeys() {
                if (videoKeyHandler) {
                    document.removeEventListener('keydown', videoKeyHandler, true);
                    videoKeyHandler = null;
                }
                clearTimeout(videoTipTimer);
                videoTipTimer = null;
                clearTimeout(videoTipHideTimer);
                videoTipHideTimer = null;
                if (_videoExtraCleanup) {
                    try { _videoExtraCleanup(); } catch (err) { /* ignore */ }
                    _videoExtraCleanup = null;
                }
            }
            // 暴露给 closePreview：关闭预览时解绑方向键监听，避免方向键被全局拦截
            _videoPreviewUnbind = unbindVideoKeys;

            // 预览数据应用到界面（抽成函数：视频文件可直接喂数据，无需先请求 /api/preview）
            const applyPreviewData = (data) => {
                    if (data.error) {
                        body.className = 'preview-body preview-error';
                        // 后端统一提示：error=结论、hint=怎么处理（二进制 / 超大 / 无权限…）
                        const errHint = data.hint
                            ? `<div style="display:block;margin-top:8px;font-size:0.78rem;font-weight:400;line-height:1.7;opacity:0.8;">${_escapeHtml(data.hint)}</div>`
                            : '';
                        body.innerHTML = `<i class="bi bi-exclamation-circle"></i><span>${_escapeHtml(data.error)}${errHint}</span>`;
                        document.getElementById('previewCopyBtn').style.display = 'none';
                        return;
                    }
                    if (data.type === 'image') {
                        document.getElementById('previewCopyBtn').style.display = 'none';
                        body.className = 'preview-body preview-image has-playlist';
                        document.querySelector('#previewContainer .preview-modal').classList.add('preview-wide');
                        body.innerHTML = `
                        <div class="img-stage">
                            <div class="img-tip" style="position:absolute;top:10px;left:50%;transform:translateX(-50%);background:rgba(0,0,0,0.6);color:#fff;padding:4px 10px;border-radius:6px;font-size:0.72rem;z-index:10;pointer-events:none;white-space:nowrap;">
                                <i class="bi bi-mouse"></i> 滚轮缩放 · 拖拽平移 · 双击放大 · ← → 切换
                            </div>
                            <button class="img-nav prev" title="上一张 (←)"><i class="bi bi-chevron-left"></i></button>
                            <button class="img-nav next" title="下一张 (→)"><i class="bi bi-chevron-right"></i></button>
                            <img class="img-view" alt="${fileName}">
                            <div class="img-toolbar">
                                <button class="vpc-btn img-zout" title="缩小 (-)"><i class="bi bi-zoom-out"></i></button>
                                <span class="img-zoom-label">100%</span>
                                <button class="vpc-btn img-zin" title="放大 (+)"><i class="bi bi-zoom-in"></i></button>
                                <button class="vpc-btn img-fit" title="适应窗口 (0)"><i class="bi bi-arrows-angle-contract"></i></button>
                                <button class="vpc-btn img-11" title="原始尺寸 1:1"><i class="bi bi-aspect-ratio"></i></button>
                                <button class="vpc-btn img-rot" title="旋转 90°"><i class="bi bi-arrow-clockwise"></i></button>
                                <button class="vpc-btn img-del" title="删除此图片"><i class="bi bi-trash"></i></button>
                            </div>
                        </div>
                        <div class="video-playlist">
                            <div class="vp-head"><i class="bi bi-grid-3x3-gap"></i> 图片墙 <span class="vp-count">…</span></div>
                            <div class="vp-list"><div class="vp-empty"><i class="bi bi-hourglass-split"></i>正在加载图片墙…</div></div>
                        </div>`;
                        _bindImageViewer(body, absPath);
                        _buildImageWall(absPath, body);
                    } else if (data.type === 'video') {
                        document.getElementById('previewCopyBtn').style.display = 'none';
                        body.className = 'preview-body preview-video has-playlist';
                        // 视频弹窗加宽，给右侧播放列表留空间；列表条目绝对定位在「视频区」内
                        document.querySelector('#previewContainer .preview-modal').classList.add('preview-wide');
                        body.innerHTML = `
                        <div class="video-stage">
                            <div class="video-info" style="position:absolute;top:10px;left:10px;background:rgba(0,0,0,0.7);color:white;padding:4px 10px;border-radius:6px;font-size:0.75rem;z-index:10;">
                                ${data.size_str || ''}
                            </div>
                            <div class="video-poster" data-abs="${_escapeHtml(absPath)}" style="background-image:url('/api/thumbnail?path=${encodeURIComponent(absPath)}');background-color:#0b0f14;">
                                <div class="vpp-name">${_escapeHtml(absPath.split('/').pop() || '')}</div>
                            </div>
                            <canvas class="video-virtual-bg" aria-hidden="true"></canvas>
                            <video autoplay playsinline preload="metadata" style="width:100%;height:100%;">您的浏览器不支持视频播放</video>
                            <div class="video-loading"><div class="spinner-border" role="status"></div></div>
                            <div class="video-seek-tip" style="position:absolute;bottom:92px;left:50%;transform:translate(-50%,8px);background:rgba(0,0,0,0.72);color:#fff;padding:8px 16px;border-radius:8px;font-size:0.85rem;font-weight:600;z-index:20;pointer-events:none;opacity:0;transition:opacity .2s ease,transform .2s ease;display:flex;align-items:center;gap:6px;white-space:nowrap;"></div>
                            <button class="vp-panel-toggle" title="收起播放列表"><i class="bi bi-chevron-right"></i></button>
                            <div class="video-tip" style="position:absolute;bottom:72px;left:50%;transform:translateX(-50%);background:rgba(0,0,0,0.6);color:#fff;padding:4px 10px;border-radius:6px;font-size:0.72rem;z-index:10;opacity:0;transition:opacity .3s ease;pointer-events:none;">
                                <i class="bi bi-keyboard"></i> 空格 播放/暂停 &nbsp;·&nbsp; ← → 快退/快进 5s &nbsp;·&nbsp; M 静音 &nbsp;·&nbsp; F 全屏
                            </div>
                            <div class="vp-controls">
                                <div class="vpc-progress">
                                    <div class="vpc-track">
                                        <div class="vpc-buffered"></div>
                                        <div class="vpc-played"></div>
                                        <div class="vpc-knob"></div>
                                    </div>
                                </div>
                                <div class="vpc-row">
                                    <button class="vpc-btn vpc-play" title="播放/暂停 (空格)"><i class="bi bi-pause-fill"></i></button>
                                    <div class="vpc-vol">
                                        <button class="vpc-btn vpc-mute" title="静音 (M)"><i class="bi bi-volume-up-fill"></i></button>
                                        <input type="range" class="vpc-vol-range" min="0" max="1" step="0.01" value="1" title="音量旋钮">
                                    </div>
                                    <span class="vpc-time">00:00 / 00:00</span>
                                    <button class="vpc-btn vpc-watch" title="累计播放时长（点击查看统计）"><i class="bi bi-stopwatch"></i> <span class="vpc-watch-val">00:00</span></button>
                                    <div class="vpc-spacer"></div>
                                    <span class="vpc-netspeed" title="实时加载速度 · 点击查看视频缓存并保存"><i class="bi bi-arrow-down-circle"></i> <span class="vpc-netspeed-val">--</span></span>
                                    <div class="vpc-speed">
                                        <button class="vpc-btn vpc-speed-btn" title="倍速播放"><span class="vpc-speed-cur">1.0x</span></button>
                                        <div class="vpc-speed-menu">
                                            <button class="vpc-speed-item" data-rate="0.5">0.5x</button>
                                            <button class="vpc-speed-item" data-rate="0.75">0.75x</button>
                                            <button class="vpc-speed-item active" data-rate="1">1.0x</button>
                                            <button class="vpc-speed-item" data-rate="1.25">1.25x</button>
                                            <button class="vpc-speed-item" data-rate="1.5">1.5x</button>
                                            <button class="vpc-speed-item" data-rate="2">2.0x</button>
                                        </div>
                                    </div>
                                    <button class="vpc-btn vpc-mode" title="播放模式：顺序播放"><i class="bi bi-list-ol"></i></button>
                                    <button class="vpc-btn vpc-rotate" title="旋转画面 90°"><i class="bi bi-arrow-clockwise"></i></button>
                                    <button class="vpc-btn vpc-pip" title="画中画"><svg class="vpc-svg" viewBox="0 0 16 16" fill="currentColor" width="1em" height="1em" aria-hidden="true"><path d="M1.5 2A1.5 1.5 0 0 0 0 3.5v9A1.5 1.5 0 0 0 1.5 14h13a1.5 1.5 0 0 0 1.5-1.5v-9A1.5 1.5 0 0 0 14.5 2h-13zM1 3.5a.5.5 0 0 1 .5-.5h13a.5.5 0 0 1 .5.5v9a.5.5 0 0 1-.5.5h-13a.5.5 0 0 1-.5-.5v-9z"/><path d="M7.5 6a.5.5 0 0 0-.5.5v3a.5.5 0 0 0 .5.5h5a.5.5 0 0 0 .5-.5v-3a.5.5 0 0 0-.5-.5h-5z"/></svg></button>
                                    <button class="vpc-btn vpc-full" title="全屏 (F)"><i class="bi bi-fullscreen"></i></button>
                                </div>
                            </div>
                        </div>
                        <div class="video-playlist">
                            <div class="vp-head"><i class="bi bi-collection-play"></i> 播放列表 <span class="vp-count">…</span></div>
                            <div class="vp-list"><div class="vp-empty"><i class="bi bi-hourglass-split"></i>正在加载列表…</div></div>
                        </div>`;
                        bindVideoKeys();
                        _videoExtraCleanup = _bindVideoPlayer(body, showSeekTip, absPath);
                        _vpCurrentVideo = absPath;
                        _buildVideoPlaylist(absPath, body);
                        // 海报封面层：仅首次加载（视频未播放过）时显示封面；
                        // 一旦开始播放就永久隐藏，拖动进度条/缓冲卡顿不再浮现
                        const posterVideo = body.querySelector('video');
                        const posterEl = body.querySelector('.video-poster');
                        if (posterVideo && posterEl) {
                            posterVideo.addEventListener('playing', () => {
                                posterEl.dataset.played = '1';
                                posterEl.classList.add('hide');
                            });
                            posterVideo.addEventListener('canplay', () => posterEl.classList.add('hide'));
                            posterVideo.addEventListener('waiting', () => {
                                if (!posterEl.dataset.played) posterEl.classList.remove('hide');
                            });
                        }
                        // 播放列表面板收起/展开（隐藏式透明按钮）
                        const panelToggle = body.querySelector('.vp-panel-toggle');
                        if (panelToggle) {
                            panelToggle.addEventListener('click', (e) => {
                                e.stopPropagation();
                                const collapsed = body.classList.toggle('playlist-collapsed');
                                panelToggle.querySelector('i').className = collapsed ? 'bi bi-chevron-left' : 'bi bi-chevron-right';
                                panelToggle.title = collapsed ? '展开播放列表' : '收起播放列表';
                            });
                        }
                        // 播放前 3 秒显示快捷键提示，之后自动淡出
                        const tipEl = body.querySelector('.video-tip');
                        if (tipEl) {
                            tipEl.style.opacity = '1';
                            clearTimeout(videoTipHideTimer);
                            videoTipHideTimer = setTimeout(() => { tipEl.style.opacity = '0'; }, 3000);
                        }
                    } else if (data.type === 'sqlite') {
                        document.getElementById('previewCopyBtn').style.display = 'none';
                        body.className = 'preview-body preview-sqlite';
                        document.querySelector('#previewContainer .preview-modal').classList.add('preview-wide');
                        body.innerHTML = `
                        <div class="sqlite-view">
                            <div class="sq-side">
                                <div class="sq-title"><i class="bi bi-database"></i> ${data.tables.length} 个表/视图 · ${data.size_str || ''}</div>
                                <div class="sq-list">${data.tables.map(t => `
                                    <div class="sq-item" data-table="${_escapeHtml(t.name)}">
                                        <i class="bi ${t.kind === 'view' ? 'bi-eye' : 'bi-table'}"></i>
                                        <span class="sq-iname">${_escapeHtml(t.name)}</span>
                                        <span class="sq-icount">${t.rows == null ? '?' : t.rows.toLocaleString()}</span>
                                    </div>`).join('')}</div>
                            </div>
                            <div class="sq-main">
                                <div class="sq-toolbar">
                                    <span class="sq-tname">—</span><span class="sq-meta"></span><span class="sq-flex"></span>
                                    <button class="vpc-btn sq-prev" title="上一页"><i class="bi bi-chevron-left"></i></button>
                                    <span class="sq-page">0 / 0</span>
                                    <button class="vpc-btn sq-next" title="下一页"><i class="bi bi-chevron-right"></i></button>
                                    <select class="sq-size" title="每页行数"><option>50</option><option selected>100</option><option>200</option><option>500</option></select>
                                </div>
                                <div class="sq-grid"><div class="sq-empty">选择左侧的表查看数据</div></div>
                            </div>
                        </div>`;
                        _bindSqliteViewer(body, absPath, data.tables);
                    } else {
                        body.className = 'preview-body preview-text' + (isMarkdown ? ' preview-markdown' : '');
                        const bytes = Uint8Array.from(atob(data.content), c => c.charCodeAt(0));
                        const decoded = new TextDecoder('utf-8').decode(bytes);
                        if (isMarkdown) {
                            _mdRaw = decoded;
                            _mdSourceMode = false;
                            // 隐藏 pre 保留原文，供顶部「复制」按钮继续使用
                            body.innerHTML = `<pre style="display:none">${_escapeHtml(decoded)}</pre>` +
                                '<div id="mdRenderTarget" class="md-loading">正在渲染 Markdown…</div>';
                            window._mdRenderAsync(decoded).then(html => {
                                const target = document.getElementById('mdRenderTarget');
                                if (target) target.innerHTML = html;
                            });
                        } else {
                            body.innerHTML = `<pre>${_escapeHtml(decoded)}</pre>`;
                        }
                        document.getElementById('previewCopyBtn').style.display = '';
                    }
                    // 若用户在内容就绪前就点了「收起」，此时再绑定一次媒体（胶囊控制 + 歌词同步）
                    if (_previewCollapsedBtn && _previewCollapsedBtn.style.display !== 'none') _collapsePreview();
            };

            // 图片文件：直接渲染「大图 + 图片墙」骨架，跳过 /api/preview，
            // 这样不会先闪一屏加载动画，直接就是带图片列表的浏览页
            if (isImageFile) {
                applyPreviewData({ type: 'image' });
                return;
            }

            // 视频文件：直接用路径拼出流地址渲染播放器，跳过 /api/preview，
            // 这样不会先闪一屏加载动画，直接就是带播放列表的播放页
            if (isVideoFile) {
                const listItem = (Array.isArray(fileItems) ? fileItems : [])
                    .find(it => it && !it.is_dir && it.name === fileName);
                applyPreviewData({
                    type: 'video',
                    stream_url: '/api/stream?path=' + encodeURIComponent(absPath),
                    content_type: '',
                    size_str: (listItem && listItem.size_str) || '',
                });
            } else {
                fetch(`/api/preview?path=${encodeURIComponent(absPath)}`)
                    .then(r => r.json())
                    .then(applyPreviewData)
                    .catch(err => {
                        body.className = 'preview-body preview-error';
                        body.innerHTML = `<i class="bi bi-exclamation-circle"></i><span>加载失败: ${err.message}</span>`;
                        document.getElementById('previewCopyBtn').style.display = 'none';
                    });
            }
        }

        // ===== 自定义播放器控制条：进度拖拽 / 音量旋钮 / 倍速 / 播放模式 / 旋转 / 画中画 / 全屏 =====
        // 返回清理函数（解除空格、M、F 键等全局监听），由 previewFile 在关闭/切换时调用
        let _vpDocClickBound = false;   // 「点击空白处收起倍速菜单」的全局监听只绑一次
        // 播放器状态持久化：独立 JSON（localStorage["ide.videoPlayer"]，与 IDE 内嵌播放器共用），
        // 永久记住音量 / 静音 / 倍速 / 播放模式，下次打开视频预览沿用上次状态（如静音仍静音）
        let _vpvStore = (() => {
            const def = { volume: 1, muted: false, rate: 1, mode: 'order' };
            try { return Object.assign(def, JSON.parse(localStorage.getItem('ide.videoPlayer') || '{}')); }
            catch (_) { return def; }
        })();
        const _vpvSave = () => { try { localStorage.setItem('ide.videoPlayer', JSON.stringify(_vpvStore)); } catch (_) {} };
        let _vpPlayMode = _vpvStore.mode || 'order';   // 播放模式：order 顺序 / loop 循环 / shuffle 随机（与 _vpvStore.mode 同步）

        // ===== 播放时长统计：本地即时显示 + 服务端持久化 =====
        // 结构：{ files: { '绝对路径': { seconds, plays, lastAt } } }
        // 只在画面真正播放时计时：暂停 / 缓冲 / 拖动 / 切后台都不累计。
        // 服务端是权威数据：每段播放作为带随机 id 的增量上报，id 幂等，网络失败留待重试队列。
        const _PLAYSTAT_KEY = 'videoPlayStats';
        const _PLAYSTAT_OUTBOX_KEY = 'videoPlayStatsOutbox';
        const _PLAYSTAT_MIGRATED_KEY = 'videoPlayStatsMigrated';
        const _playStatsStore = (() => {
            try {
                const raw = JSON.parse(localStorage.getItem(_PLAYSTAT_KEY) || '{}');
                if (raw && raw.files && typeof raw.files === 'object') {
                    const files = {};
                    Object.keys(raw.files).forEach(p => {
                        const e = raw.files[p];
                        if (!e || typeof e !== 'object') return;
                        files[p] = {
                            seconds: Math.max(0, +e.seconds || 0),
                            plays: Math.max(0, +e.plays || 0),
                            lastAt: +e.lastAt || 0,
                        };
                    });
                    return { files: files };
                }
            } catch (_) { }
            return { files: {} };
        })();
        const _playStatsSave = () => {
            try { localStorage.setItem(_PLAYSTAT_KEY, JSON.stringify(_playStatsStore)); } catch (_) { }
        };
        let _playStatsOutbox = (() => {
            try {
                const a = JSON.parse(localStorage.getItem(_PLAYSTAT_OUTBOX_KEY) || '[]');
                return Array.isArray(a) ? a.filter(x => x && x.id && x.path) : [];
            } catch (_) { return []; }
        })();
        const _outboxSave = () => {
            try { localStorage.setItem(_PLAYSTAT_OUTBOX_KEY, JSON.stringify(_playStatsOutbox)); } catch (_) { }
        };
        const _playStatsClientId = (() => {
            try {
                const old = localStorage.getItem('videoPlayStatsClientId');
                if (old) return old;
                const id = 'c' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
                localStorage.setItem('videoPlayStatsClientId', id);
                return id;
            } catch (_) { return 'c' + Math.random().toString(36).slice(2); }
        })();
        const _newReportId = () => _playStatsClientId + '-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
        let _playStatsDraining = false;
        let _playStatsGeneration = 0;   // 清零后废弃之前在途的同步结果，避免旧数据回填
        const _playStatsNotify = () => {
            try { document.dispatchEvent(new CustomEvent('videoPlayStatsUpdated')); } catch (_) { }
        };
        let _playStatsSyncText = '连接中…', _playStatsSyncOk = false;
        const _playStatsSetSync = (text, ok) => {
            _playStatsSyncText = text;
            _playStatsSyncOk = ok;
            document.querySelectorAll('.vp-stats-sync').forEach(el => {
                el.textContent = text;
                el.classList.toggle('off', !ok);
            });
        };
        const _playStatsOf = p => _playStatsStore.files[p] || { seconds: 0, plays: 0, lastAt: 0 };
        const _playStatsAdd = (p, seconds) => {
            if (!p || !(seconds > 0)) return;
            const e = _playStatsStore.files[p] || (_playStatsStore.files[p] = { seconds: 0, plays: 0, lastAt: 0 });
            e.seconds = Math.round(((+e.seconds || 0) + seconds) * 100) / 100;
            e.lastAt = Date.now();
            _playStatsSave();
        };
        // 入队：本地先更新（显示不受网络影响），同时生成一条幂等上报
        const _playStatsQueue = (path, seconds, plays, countLocal) => {
            if (!path) return;
            if (countLocal !== false) {
                if (seconds > 0) _playStatsAdd(path, seconds);
                if (plays > 0) {
                    const e = _playStatsStore.files[path] ||
                        (_playStatsStore.files[path] = { seconds: 0, plays: 0, lastAt: 0 });
                    e.plays = (+e.plays || 0) + plays;
                    e.lastAt = Date.now();
                    _playStatsSave();
                }
            }
            _playStatsOutbox.push({ id: _newReportId(), path: path, seconds: +seconds || 0, plays: +plays || 0 });
            if (_playStatsOutbox.length > 500) _playStatsOutbox = _playStatsOutbox.slice(-500);
            _outboxSave();
            _playStatsNotify();
            _playStatsDrain();
        };
        // 服务端返回的是权威累计值；未上报的队列增量叠加上去，避免「刚播的几秒又变回去」
        const _playStatsApplyServer = files => {
            if (!files || typeof files !== 'object') return;
            const merged = {};
            Object.keys(files).forEach(p => {
                const e = files[p] || {};
                merged[p] = { seconds: Math.max(0, +e.seconds || 0), plays: Math.max(0, +e.plays || 0), lastAt: +e.lastAt || 0 };
            });
            _playStatsOutbox.forEach(it => {
                const e = merged[it.path] || (merged[it.path] = { seconds: 0, plays: 0, lastAt: 0 });
                e.seconds += +it.seconds || 0;
                e.plays += +it.plays || 0;
                e.lastAt = Date.now();
            });
            _playStatsStore.files = merged;
            _playStatsSave();
            _playStatsNotify();
        };
        const _playStatsDrain = async () => {
            if (_playStatsDraining || !_playStatsOutbox.length) return;
            _playStatsDraining = true;
            const gen = _playStatsGeneration;
            const batch = _playStatsOutbox.slice(0, 200);
            try {
                const r = await fetch('/api/video_play_stats/report', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'same-origin',
                    body: JSON.stringify({ items: batch }),
                });
                const d = await r.json();
                if (!r.ok || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
                const sent = new Set(batch.map(x => x.id));
                _playStatsOutbox = _playStatsOutbox.filter(x => !sent.has(x.id));
                _outboxSave();
                if (gen === _playStatsGeneration) {
                    _playStatsApplyServer(d.files || {});
                    _playStatsSetSync('服务端已同步', true);
                }
            } catch (_) {
                _playStatsSetSync('本地暂存 · 待同步', false);
            } finally {
                _playStatsDraining = false;
            }
        };
        const _playStatsLoadServer = async () => {
            const gen = _playStatsGeneration;
            try {
                const r = await fetch('/api/video_play_stats', { credentials: 'same-origin' });
                const d = await r.json();
                if (!r.ok || !d.ok) throw new Error((d && d.error) || ('HTTP ' + r.status));
                const server = d.files || {};
                // 一次性把之前的本地统计（含离线期间的差额）迁到服务端；只补差额，不重复计入
                if (localStorage.getItem(_PLAYSTAT_MIGRATED_KEY) !== '1') {
                    Object.keys(_playStatsStore.files).forEach(p => {
                        const local = _playStatsStore.files[p] || {};
                        const remote = server[p] || { seconds: 0, plays: 0 };
                        const ds = Math.max(0, (+local.seconds || 0) - (+remote.seconds || 0));
                        const dp = Math.max(0, (+local.plays || 0) - (+remote.plays || 0));
                        if (ds > 0.01 || dp > 0) _playStatsQueue(p, ds, dp, false);
                    });
                    try { localStorage.setItem(_PLAYSTAT_MIGRATED_KEY, '1'); } catch (_) { }
                }
                if (gen !== _playStatsGeneration) return;   // 期间用户清空过，丢弃这次旧快照
                _playStatsApplyServer(server);
                _playStatsSetSync('服务端已连接', true);
                _playStatsDrain();
            } catch (_) {
                _playStatsSetSync('本地模式 · 服务端不可用', false);
            }
        };
        const _playStatsResetServer = async path => {
            try {
                const r = await fetch('/api/video_play_stats/reset', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    credentials: 'same-origin',
                    body: JSON.stringify(path ? { path: path } : {}),
                });
                const d = await r.json();
                return !!r.ok && !!d.ok;
            } catch (_) { return false; }
        };
        const _playStatsAll = () => Object.keys(_playStatsStore.files)
            .reduce((sum, p) => sum + (+_playStatsStore.files[p].seconds || 0), 0);
        const _playStatsFmt = s => {
            s = Math.max(0, Math.floor(+s || 0));
            const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
            const mm = String(m).padStart(2, '0'), ss = String(sec).padStart(2, '0');
            return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
        };
        setInterval(() => { if (_playStatsOutbox.length) _playStatsDrain(); }, 15000);
        setTimeout(_playStatsLoadServer, 0);

        // 浏览器无法直接解码的容器（AVI / FLV / RMVB 等）：不给原生播放器试错的机会，
        // 直接走服务端转码，避免「点了没反应 / 一直转圈 / 只有声音没有画面」
        const _VP_TRANSCODE_FIRST = new Set(['avi', 'flv', 'wmv', 'rmvb', 'rm', 'mpg', 'mpeg', 'ts', 'vob', 'asf', '3gp', 'ogv']);

        function _bindVideoPlayer(body, showSeekTip, startPath) {
            const video = body.querySelector('video');
            const stage = body.querySelector('.video-stage');
            if (!video || !stage) return null;

            // 加载中旋转图标：换源 / 缓冲时显示，首帧可播后淡出
            const loadingEl = body.querySelector('.video-loading');
            const setLoading = on => { if (loadingEl) loadingEl.classList.toggle('show', !!on); };
            video.addEventListener('loadstart', () => setLoading(true));
            video.addEventListener('waiting', () => setLoading(true));
            video.addEventListener('stalled', () => setLoading(true));
            video.addEventListener('canplay', () => setLoading(false));
            video.addEventListener('playing', () => setLoading(false));
            video.addEventListener('loadeddata', () => setLoading(false));
            video.addEventListener('error', () => { if (transMode) setLoading(false); });

            // ===== 虚拟背景：把当前帧画到低分辨率 canvas，CSS 放大模糊后铺满两侧黑边 =====
            // 只用一个 video 解码源，canvas 每 50ms 取一帧，画布宽度取舞台的 1/4，开销很小。
            const bg = body.querySelector('.video-virtual-bg');
            const bgCtx = bg ? bg.getContext('2d', { alpha: false }) : null;
            let bgRaf = null, bgLast = 0, bgRO = null;
            const resizeBg = () => {
                if (!bg) return;
                const w = Math.max(160, Math.floor(stage.clientWidth / 4));
                const h = Math.max(90, Math.floor(stage.clientHeight / 4));
                if (bg.width !== w || bg.height !== h) { bg.width = w; bg.height = h; }
            };
            const drawVirtualBg = ts => {
                bgRaf = requestAnimationFrame(drawVirtualBg);
                if (!bgCtx || !bg.width || !bg.height) return;
                if (ts - bgLast < 50 || document.hidden || video.readyState < 2 || !video.videoWidth) return;
                bgLast = ts;
                const cw = bg.width, ch = bg.height;
                const vr = video.videoWidth / video.videoHeight, cr = cw / ch;
                let sx = 0, sy = 0, sw = video.videoWidth, sh = video.videoHeight;
                if (vr > cr) { sw = video.videoHeight * cr; sx = (video.videoWidth - sw) / 2; }
                else { sh = video.videoWidth / cr; sy = (video.videoHeight - sh) / 2; }
                try {
                    bgCtx.drawImage(video, sx, sy, sw, sh, 0, 0, cw, ch);
                    stage.classList.add('has-virtual-bg');
                    if (video.paused) stopVirtualBg();   // 暂停后画面不变，停掉循环省电
                } catch (_) { /* 换源瞬间可能抛错，下一帧重试即可 */ }
            };
            const startVirtualBg = () => {
                resizeBg();
                if (!bgRaf) bgRaf = requestAnimationFrame(drawVirtualBg);
            };
            const stopVirtualBg = () => {
                if (bgRaf) { cancelAnimationFrame(bgRaf); bgRaf = null; }
            };
            const resetVirtualBg = () => {
                stage.classList.remove('has-virtual-bg');
                if (bgCtx && bg.width) bgCtx.clearRect(0, 0, bg.width, bg.height);
            };
            if (bg) {
                resizeBg();
                if ('ResizeObserver' in window) { bgRO = new ResizeObserver(resizeBg); bgRO.observe(stage); }
                video.addEventListener('loadeddata', startVirtualBg);
                video.addEventListener('play', startVirtualBg);
                video.addEventListener('pause', stopVirtualBg);
                video.addEventListener('ended', stopVirtualBg);
            }

            // ===== 播放源状态：直连（/api/stream，支持 Range）/ 转码（/api/stream_transcode，边转边播）=====
            let curPath = startPath || _vpCurrentVideo || '';
            let transMode = false;    // 当前是否使用转码流
            let transStart = 0;       // 转码流 -ss 起播偏移（currentTime 从 0 计，显示要加回）
            let transDur = 0;         // 视频真实总时长（fMP4 流拿不到 duration）
            let cachePollTimer = null;
            const extOf = p => (String(p || '').split('.').pop() || '').toLowerCase();
            const streamUrlOf = p => '/api/stream?path=' + encodeURIComponent(p);
            const transUrlOf = (p, ss) => '/api/stream_transcode?path=' + encodeURIComponent(p) + '&ss=' + encodeURIComponent(String(ss || 0));
            const infoUrlOf = p => '/api/video_playback_info?path=' + encodeURIComponent(p);
            const stopCachePoll = () => { if (cachePollTimer) { clearInterval(cachePollTimer); cachePollTimer = null; } };
            // 拉取真实总时长：转码流 duration 为 Infinity，进度条/拖拽都靠它换算
            const fetchTransDuration = p => {
                fetch('/api/video_duration?path=' + encodeURIComponent(p))
                    .then(r => r.ok ? r.json() : null)
                    .then(d => {
                        if (d && d.duration && curPath === p) { transDur = d.duration; updateProgress(); }
                    })
                    .catch(() => { /* 拿不到时长时进度条退化为未知，不影响播放 */ });
            };

            // 后台转码缓存就绪后，自动从实时转码切回可拖动的直连流
            const watchCacheReady = p => {
                stopCachePoll();
                let ticks = 0;
                cachePollTimer = setInterval(() => {
                    if (curPath !== p || !transMode || ++ticks > 120) { stopCachePoll(); return; }
                    fetch(infoUrlOf(p)).then(r => r.ok ? r.json() : null)
                        .then(info => {
                            if (!info || !info.ready || curPath !== p || !transMode) return;
                            const at = transStart + (video.currentTime || 0);
                            stopCachePoll();
                            loadSource(p, { autoplay: !video.paused, seekTo: at });
                            if (showSeekTip) showSeekTip('已生成优化副本，现在可以直接播放和拖动了', 'bi-lightning-charge');
                        })
                        .catch(() => {});
                }, 5000);
            };

            // 切换到转码流（ss 为绝对起播秒数）
            const startTranscode = (p, ss, autoplay, silent) => {
                setLoading(true);
                const first = !transMode;
                transMode = true;
                curPath = p;
                transStart = Math.max(0, +ss || 0);
                resetVirtualBg();
                const rate = video.playbackRate || 1;   // load() 会把倍速重置为 1，换源后手动还原
                video.src = transUrlOf(p, transStart);
                video.load();
                video.playbackRate = rate;
                if (autoplay) video.play().catch(() => {});
                if (!transDur) fetchTransDuration(p);
                if (first && !silent && showSeekTip) {
                    showSeekTip('该视频浏览器无法直接解码，已切换服务器转码播放', 'bi-cpu');
                }
                updateProgress();
            };

            // 加载某个视频（初始化 / 播放列表切集共用）
            // 先直连 /api/stream 起播，不让 ffprobe 探测挡在前面：
            // 绝大多数 mp4 是浏览器原生支持的 H.264/AAC，直连最快且天然支持拖动。
            // 探测结果异步回来后，只有明确「必须转码」才切转码流；
            // 另有 error / checkDecodable 两道兜底应对解不了的编码。
            const loadSource = (p, opts) => {
                opts = opts || {};
                if (!p) return;
                const token = p;
                stopCachePoll();
                curPath = p;
                transMode = false;
                transStart = 0;
                transDur = 0;
                resetVirtualBg();
                setLoading(true);
                if (_VP_TRANSCODE_FIRST.has(extOf(p))) {
                    startTranscode(p, 0, opts.autoplay !== false);
                    watchCacheReady(p);
                    return;
                }
                const applySeek = () => {
                    if (opts.seekTo == null) return;
                    const go = () => { seekAbs(opts.seekTo); video.removeEventListener('loadedmetadata', go); };
                    if (video.readyState >= 1) go();
                    else video.addEventListener('loadedmetadata', go);
                };
                video.src = streamUrlOf(token);
                video.load();
                if (opts.autoplay !== false) video.play().catch(() => {});
                updateProgress();
                applySeek();
                // 探测只用于补一次主动转码切换，不再阻塞起播。
                fetch(infoUrlOf(p)).then(r => r.ok ? r.json() : null).then(info => {
                    if (!info || curPath !== token || transMode) return;
                    if (info.need_transcode && !info.ready) {
                        startTranscode(token, video.currentTime || 0, !video.paused);
                        watchCacheReady(token);
                    }
                }).catch(() => {});
            };

            // 直连源解码失败 / 出不了画面 → 自动切转码
            const fallbackToTranscode = () => {
                if (transMode) return;
                startTranscode(curPath, 0, !video.paused);
                watchCacheReady(curPath);
            };
            video.addEventListener('error', () => {
                if (transMode) {
                    if (showSeekTip) showSeekTip('视频加载失败，请确认文件可读', 'bi-exclamation-circle');
                } else {
                    fallbackToTranscode();
                }
            });
            // 症状二：有声音/有时长但 videoWidth 为 0（HEVC、10bit H.264 等解不出画面）
            const checkDecodable = () => {
                if (transMode || video.readyState < 2 || video.videoWidth !== 0) return;
                startTranscode(curPath, 0, !video.paused);
                watchCacheReady(curPath);
            };
            video.addEventListener('loadeddata', checkDecodable);
            video.addEventListener('playing', checkDecodable);

            const $ = sel => body.querySelector(sel);
            const playBtn = $('.vpc-play'), muteBtn = $('.vpc-mute'), volRange = $('.vpc-vol-range');
            const timeEl = $('.vpc-time'), progress = $('.vpc-progress');
            const played = $('.vpc-played'), buffered = $('.vpc-buffered'), knob = $('.vpc-knob');
            const speedWrap = $('.vpc-speed'), speedCur = $('.vpc-speed-cur');
            const modeBtn = $('.vpc-mode'), rotateBtn = $('.vpc-rotate'), pipBtn = $('.vpc-pip'), fullBtn = $('.vpc-full');

            const fmt = s => {
                if (!isFinite(s)) return '--:--';
                s = Math.max(0, Math.floor(s));
                const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
                const mm = String(m).padStart(2, '0'), ss = String(sec).padStart(2, '0');
                return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
            };
            const togglePlay = () => { video.paused ? video.play().catch(() => {}) : video.pause(); };

            // ===== 播放时长统计 =====
            // 只计「画面真的在播」的墙钟时间：暂停 / 缓冲 / 拖动 / 切后台 / 系统休眠都不计。
            // 每 2 秒落盘一次，暂停、切视频、关预览时立即落盘，刷新页面也不丢。
            const statBtn = $('.vpc-watch'), statVal = $('.vpc-watch-val');
            let watchActive = false, watchSince = 0, watchPending = 0;
            let watchSession = 0, watchCounted = false;   // 本次播放时长 / 本次是否已计入 plays
            let statsPanelOpen = false, statsPanel = null;

            const watchRender = () => {
                const total = (_playStatsOf(curPath).seconds || 0) + watchPending;
                if (statVal) statVal.textContent = _playStatsFmt(total);
                // 播放列表角标同步（不碰 .vp-sub，避免和异步探测的视频时长互相覆盖）
                body.querySelectorAll('.vp-item').forEach(el => {
                    const badge = el.querySelector('.vp-watched');
                    if (!badge) return;
                    const sec = _playStatsOf(el.dataset.path).seconds || 0;
                    badge.textContent = sec > 0 ? _playStatsFmt(sec) : '';
                    badge.hidden = !sec;
                });
                if (statsPanelOpen) renderStatsPanel();
            };
            const watchFlush = () => {
                if (watchPending <= 0) return;
                const seconds = watchPending;
                watchPending = 0;
                watchSession += seconds;
                _playStatsQueue(curPath, seconds, 0, true);   // 本地累加 + 入服务端上报队列
                watchRender();
            };
            const watchStop = () => {
                if (!watchActive) return;
                const dt = (performance.now() - watchSince) / 1000;
                watchActive = false;
                if (dt > 0 && dt < 10) watchPending += dt;   // ≥10s 视为后台冻结/休眠，丢弃
                watchFlush();
            };
            const watchStart = () => {
                if (watchActive || !curPath || video.paused || video.ended || video.seeking ||
                    document.hidden || video.readyState < 2) return;
                watchActive = true;
                watchSince = performance.now();
                if (!watchCounted) {
                    watchCounted = true;
                    _playStatsQueue(curPath, 0, 1, true);      // 起播次数同样上报服务端
                }
                watchRender();
            };
            const watchTick = () => {
                if (!watchActive) return;
                const now = performance.now();
                const dt = (now - watchSince) / 1000;
                watchSince = now;
                if (dt <= 0) return;
                if (dt >= 10) return;                        // 系统休眠 / 标签页冻结，不补计
                watchPending += dt;
                if (watchPending >= 2) watchFlush();
                else watchRender();
            };
            const watchTimer = setInterval(watchTick, 1000);
            video.addEventListener('playing', watchStart);
            video.addEventListener('canplay', watchStart);
            video.addEventListener('seeked', watchStart);
            video.addEventListener('play', watchStart);
            ['pause', 'waiting', 'stalled', 'seeking', 'ended', 'emptied'].forEach(evt =>
                video.addEventListener(evt, watchStop));
            document.addEventListener('videoPlayStatsUpdated', watchRender);  // 服务端数据回来后刷新面板/角标
            const onVisibility = () => { if (document.hidden) watchStop(); else watchStart(); };
            document.addEventListener('visibilitychange', onVisibility);
            // 播放列表切集时由外部调用：先落盘旧视频，再重置「本次播放」
            body._vpResetWatchStat = () => {
                watchStop();
                watchPending = 0; watchSession = 0; watchCounted = false;
                watchRender();
            };

            // 统计面板：当前视频 / 本次播放 / 全部视频 + 按文件明细
            const renderStatsPanel = () => {
                if (!statsPanel || !statsPanelOpen) return;
                const entry = _playStatsOf(curPath);
                statsPanel.querySelector('.vp-stats-current').textContent = _playStatsFmt((entry.seconds || 0) + watchPending);
                statsPanel.querySelector('.vp-stats-session').textContent = _playStatsFmt(watchSession + watchPending);
                statsPanel.querySelector('.vp-stats-all').textContent = _playStatsFmt(_playStatsAll() + watchPending);
                const rows = Object.keys(_playStatsStore.files)
                    .filter(p => (+_playStatsStore.files[p].seconds || 0) > 0)
                    .sort((a, b) => (_playStatsStore.files[b].seconds || 0) - (_playStatsStore.files[a].seconds || 0));
                const listEl = statsPanel.querySelector('.vp-stats-list');
                listEl.innerHTML = rows.length ? rows.map(p => {
                    const e = _playStatsStore.files[p];
                    const name = p.split('/').pop() || p;
                    const when = e.lastAt ? new Date(e.lastAt).toLocaleString('zh-CN') : '';
                    return `<div class="vp-stats-row${p === curPath ? ' cur' : ''}" title="${_escapeHtml(p)} · 最近播放 ${_escapeHtml(when)}">` +
                        `<i class="bi bi-play-circle"></i><span class="vp-stats-name">${_escapeHtml(name)}</span>` +
                        `<span class="vp-stats-count">${+e.plays || 0} 次</span><strong>${_playStatsFmt(e.seconds)}</strong></div>`;
                }).join('') : '<div class="vp-stats-empty">还没有播放记录，播放视频后自动累计</div>';
            };
            const closeStatsPanel = () => {
                statsPanelOpen = false;
                if (statsPanel) statsPanel.classList.remove('open');
            };
            const onStatsDocClick = e => {
                if (!statsPanelOpen) return;
                const t = e.target;
                if ((statsPanel && statsPanel.contains(t)) || (statBtn && statBtn.contains(t))) return;
                closeStatsPanel();
            };
            document.addEventListener('click', onStatsDocClick, true);

            if (statBtn) statBtn.addEventListener('click', async e => {
                e.stopPropagation();
                if (statsPanelOpen) { closeStatsPanel(); return; }
                if (!statsPanel) {
                    statsPanel = document.createElement('div');
                    statsPanel.className = 'vp-stats-panel';
                    statsPanel.innerHTML = `
                        <div class="vp-stats-title"><i class="bi bi-bar-chart-line"></i> 播放时长统计<span class="vp-stats-sync${_playStatsSyncOk ? '' : ' off'}">${_escapeHtml(_playStatsSyncText)}</span><button class="vp-stats-close" title="关闭"><i class="bi bi-x-lg"></i></button></div>
                        <div class="vp-stats-summary">
                            <div><span>当前视频</span><strong class="vp-stats-current">00:00</strong></div>
                            <div><span>本次播放</span><strong class="vp-stats-session">00:00</strong></div>
                            <div><span>全部视频</span><strong class="vp-stats-all">00:00</strong></div>
                        </div>
                        <div class="vp-stats-list"></div>
                        <div class="vp-stats-foot">
                            <button class="vp-stats-reset"><i class="bi bi-arrow-counterclockwise"></i> 清零当前</button>
                            <button class="vp-stats-clear"><i class="bi bi-trash3"></i> 清空全部</button>
                        </div>`;
                    statsPanel.addEventListener('click', ev => ev.stopPropagation());
                    statsPanel.querySelector('.vp-stats-close').addEventListener('click', closeStatsPanel);
                    statsPanel.querySelector('.vp-stats-reset').addEventListener('click', async ev => {
                        ev.stopPropagation();
                        watchStop();   // 先把未落盘的零头计入，避免数字回跳
                        const name = (curPath || '').split('/').pop() || '当前视频';
                        const ok = await showConfirm(`清零「${name}」的累计播放时长？服务端和本地会一起清除。`);
                        if (!ok) return;
                        _playStatsGeneration++;
                        delete _playStatsStore.files[curPath];
                        _playStatsOutbox = _playStatsOutbox.filter(x => x.path !== curPath);
                        _outboxSave(); _playStatsSave();
                        watchSession = 0;
                        watchRender();
                        const synced = await _playStatsResetServer(curPath);
                        if (synced && showSeekTip) showSeekTip('服务端统计已清零', 'bi-check-circle');
                        else if (showSeekTip) showSeekTip('服务端清零失败，仅本地已清除', 'bi-exclamation-circle');
                    });
                    statsPanel.querySelector('.vp-stats-clear').addEventListener('click', async ev => {
                        ev.stopPropagation();
                        watchStop();
                        const ok = await showConfirm('清空所有视频的播放时长统计？服务端和本地会一起清除，不可撤销。', '确认清空');
                        if (!ok) return;
                        _playStatsGeneration++;
                        _playStatsStore.files = {};
                        _playStatsOutbox = [];
                        _outboxSave(); _playStatsSave();
                        watchSession = 0;
                        watchRender();
                        const synced = await _playStatsResetServer(null);
                        if (synced && showSeekTip) showSeekTip('服务端统计已清空', 'bi-check-circle');
                        else if (showSeekTip) showSeekTip('服务端清空失败，仅本地已清除', 'bi-exclamation-circle');
                    });
                    stage.appendChild(statsPanel);
                }
                statsPanelOpen = true;
                statsPanel.classList.add('open');
                stage.classList.remove('idle');
                renderStatsPanel();
            });
            watchRender();

            // 播放/暂停：按钮 + 点击画面；双击画面全屏
            const setPlayIcon = () => {
                playBtn.innerHTML = `<i class="bi ${video.paused ? 'bi-play-fill' : 'bi-pause-fill'}"></i>`;
            };
            playBtn.addEventListener('click', togglePlay);
            video.addEventListener('click', togglePlay);
            video.addEventListener('dblclick', () => fullBtn.click());
            video.addEventListener('play', setPlayIcon);
            video.addEventListener('pause', setPlayIcon);
            setPlayIcon();

            // 进度条 + 时间显示（转码模式用「真实总时长 + ss 偏移」换算）
            const updateProgress = () => {
                const dur = transMode ? transDur : (video.duration || 0);
                const cur = transMode ? (transStart + (video.currentTime || 0)) : video.currentTime;
                const pct = dur ? cur / dur * 100 : 0;
                played.style.width = pct + '%';
                knob.style.left = pct + '%';
                timeEl.textContent = `${fmt(cur)} / ${fmt(dur)}`;
                const end = _bufferedEnd(video) + (transMode ? transStart : 0);
                if (dur && end > 0) {
                    buffered.style.width = Math.min(100, end / dur * 100) + '%';
                }
            };
            video.addEventListener('timeupdate', updateProgress);
            video.addEventListener('progress', updateProgress);
            video.addEventListener('loadedmetadata', updateProgress);

            // ===== 实时加载速度 =====
            // 浏览器不暴露 video 的网络速率，用「已缓冲时长的增长 × 文件平均码率」估算。
            // 文件大小从左上角 .video-info（切集时会同步更新）解析，无需额外请求。
            const netEl = $('.vpc-netspeed-val');
            const infoEl = $('.video-info');
            let netLastEnd = 0, netLastTs = 0, netSmooth = 0;
            const parseSizeStr = str => {
                const m = String(str || '').match(/([\d.]+)\s*(B|KB|MB|GB|TB)\b/i);
                if (!m) return 0;
                const mult = { b: 1, kb: 1024, mb: 1048576, gb: 1073741824, tb: 1099511627776 }[m[2].toLowerCase()] || 1;
                return parseFloat(m[1]) * mult;
            };
            const resetNetSpeed = () => {
                netLastEnd = _bufferedEnd(video);
                netLastTs = performance.now();
                netSmooth = 0;
                if (netEl) netEl.textContent = '--';
            };
            const netTimer = setInterval(() => {
                if (!netEl) return;
                const dur = (transMode ? transDur : video.duration) || 0;
                const bytes = parseSizeStr(infoEl && infoEl.textContent);
                if (!bytes || !(dur > 0)) { netEl.textContent = '--'; return; }
                const end = _bufferedEnd(video);
                const now = performance.now();
                if (end < netLastEnd - 0.5) { resetNetSpeed(); return; }  // 换源/拖动后缓冲回退，重置基准
                const dt = (now - netLastTs) / 1000;
                if (dt < 0.8) return;
                const bps = Math.max(0, end - netLastEnd) / dt * (bytes / dur);
                netSmooth = netSmooth ? netSmooth * 0.6 + bps * 0.4 : bps;  // 平滑阶梯式缓冲的跳变
                netEl.textContent = netSmooth >= 1048576
                    ? (netSmooth / 1048576).toFixed(1) + ' MB/s'
                    : Math.round(netSmooth / 1024) + ' KB/s';
                netLastEnd = end;
                netLastTs = now;
            }, 1000);
            video.addEventListener('emptied', resetNetSpeed);
            resetNetSpeed();

            // ===== 视频缓存面板：显示已缓冲比例，并可把视频保存到本地 =====
            const netSpeedEl = $('.vpc-netspeed');
            let cachePanel = null, cacheTimer = null, cachePanelOpen = false;
            const updateCachePanel = () => {
                if (!cachePanel || !cachePanelOpen) return;
                const dur = (transMode ? transDur : video.duration) || 0;
                const end = _bufferedEnd(video) + (transMode ? transStart : 0);
                const pct = dur > 0 ? Math.min(100, Math.max(0, end / dur * 100)) : 0;
                cachePanel.querySelector('.vp-cache-fill').style.width = pct.toFixed(1) + '%';
                cachePanel.querySelector('.vp-cache-pct').textContent = '已缓存 ' + Math.round(pct) + '%';
                cachePanel.querySelector('.vp-cache-name').textContent = (curPath || '').split('/').pop() || '视频';
                cachePanel.querySelector('.vp-cache-size').textContent = (infoEl && infoEl.textContent) || '';
                cachePanel.querySelector('.vp-cache-dur').textContent = fmt(dur);
            };
            const closeCachePanel = () => {
                cachePanelOpen = false;
                if (cachePanel) cachePanel.classList.remove('open');
                if (cacheTimer) { clearInterval(cacheTimer); cacheTimer = null; }
            };
            const saveVideo = async () => {
                const btn = cachePanel && cachePanel.querySelector('.vp-cache-save');
                if (!btn || btn.disabled) return;
                btn.disabled = true;
                try {
                    btn.innerHTML = '<i class="bi bi-hourglass-split"></i> 准备中…';
                    // 用与起播相同的 bytes=0- 区间请求，尽量命中浏览器已缓存的分片；
                    // 若服务端不支持该区间则回退为普通 GET。
                    let resp = await fetch(streamUrlOf(curPath), { headers: { Range: 'bytes=0-' } });
                    if (!resp.ok && resp.status !== 206) resp = await fetch(streamUrlOf(curPath));
                    if (!resp.ok) throw new Error('HTTP ' + resp.status);
                    const total = parseSizeStr(infoEl && infoEl.textContent) || Number(resp.headers.get('Content-Length')) || 0;
                    const chunks = [];
                    let received = 0;
                    if (resp.body && resp.body.getReader) {
                        const reader = resp.body.getReader();
                        while (true) {
                            const { done, value } = await reader.read();
                            if (done) break;
                            chunks.push(value);
                            received += value.length;
                            if (total) btn.innerHTML = `<i class="bi bi-hourglass-split"></i> 保存中 ${Math.round(received / total * 100)}%`;
                        }
                    } else {
                        const buf = await resp.arrayBuffer();
                        chunks.push(buf);
                    }
                    const blob = new Blob(chunks, { type: resp.headers.get('Content-Type') || 'video/mp4' });
                    const url = URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.href = url;
                    a.download = (curPath || 'video').split('/').pop();
                    document.body.appendChild(a);
                    a.click();
                    a.remove();
                    setTimeout(() => URL.revokeObjectURL(url), 60000);
                    btn.innerHTML = '<i class="bi bi-check-circle"></i> 已开始保存';
                } catch (err) {
                    btn.innerHTML = '<i class="bi bi-exclamation-circle"></i> 保存失败';
                } finally {
                    btn.disabled = false;
                    setTimeout(() => { if (!btn.disabled) btn.innerHTML = '<i class="bi bi-download"></i> 保存视频'; }, 2500);
                }
            };
            // 点击面板外部关闭：用捕获阶段，避免播放列表/控制条内部的 stopPropagation 拦截。
            // 点面板自身或速度文本不算「外部」（速度文本自身负责切换开关）。
            const onCacheDocClick = e => {
                if (!cachePanelOpen) return;
                const t = e.target;
                if (cachePanel && cachePanel.contains(t)) return;
                if (netSpeedEl && netSpeedEl.contains(t)) return;
                closeCachePanel();
            };
            document.addEventListener('click', onCacheDocClick, true);

            if (netSpeedEl) {
                netSpeedEl.addEventListener('click', e => {
                    e.stopPropagation();
                    if (cachePanelOpen) { closeCachePanel(); return; }
                    if (!cachePanel) {
                        cachePanel = document.createElement('div');
                        cachePanel.className = 'vp-cache-panel';
                        cachePanel.innerHTML = `
                            <div class="vp-cache-title"><i class="bi bi-collection-play"></i> 视频缓存</div>
                            <div class="vp-cache-name"></div>
                            <div class="vp-cache-meta"><span class="vp-cache-size"></span><span class="vp-cache-dur"></span></div>
                            <div class="vp-cache-track"><div class="vp-cache-fill"></div></div>
                            <div class="vp-cache-pct">已缓存 0%</div>
                            <button class="vp-cache-save"><i class="bi bi-download"></i> 保存视频</button>
                            <div class="vp-cache-hint">保存时优先复用浏览器已缓存的数据，不重复下载</div>`;
                        cachePanel.addEventListener('click', ev => ev.stopPropagation());
                        cachePanel.querySelector('.vp-cache-save').addEventListener('click', saveVideo);
                        stage.appendChild(cachePanel);
                    }
                    cachePanelOpen = true;
                    cachePanel.classList.add('open');
                    stage.classList.remove('idle');
                    updateCachePanel();
                    if (cacheTimer) clearInterval(cacheTimer);
                    cacheTimer = setInterval(updateCachePanel, 500);
                });
            }

            // 定位到绝对秒数：转码流不支持 Range，只能带 -ss 重新起流
            const seekAbs = sec => {
                if (transMode) {
                    let t = Math.max(0, +sec || 0);
                    if (transDur) t = Math.min(transDur, t);
                    startTranscode(curPath, t, !video.paused, true);
                } else {
                    const dur = isFinite(video.duration) ? video.duration : 0;
                    video.currentTime = Math.max(0, dur ? Math.min(dur, sec) : sec);
                    updateProgress();
                }
            };
            const seekBy = delta => {
                const cur = transMode ? (transStart + (video.currentTime || 0)) : (video.currentTime || 0);
                seekAbs(cur + delta);
            };
            body._vpSeekTo = seekAbs;
            body._vpSeekBy = seekBy;

            // 进度条点击/拖拽跳转
            let dragging = false;
            const seekTo = clientX => {
                const dur = transMode ? transDur : video.duration;
                if (!isFinite(dur) || !dur) return;
                const rect = progress.getBoundingClientRect();
                const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
                seekAbs(ratio * dur);
            };
            const onDragMove = e => { if (dragging) seekTo(e.clientX); };
            progress.addEventListener('pointerdown', e => {
                dragging = true;
                progress.classList.add('dragging');
                try { progress.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
                seekTo(e.clientX);
            });
            progress.addEventListener('pointermove', onDragMove);
            progress.addEventListener('pointerup', () => { dragging = false; progress.classList.remove('dragging'); });
            progress.addEventListener('pointercancel', () => { dragging = false; progress.classList.remove('dragging'); });

            // 音量旋钮：滑杆调音量，喇叭按钮静音（音量/静音持久化，下次打开沿用）
            const volIcon = () => {
                const v = video.muted ? 0 : video.volume;
                muteBtn.innerHTML = `<i class="bi ${v === 0 ? 'bi-volume-mute-fill' : v < 0.5 ? 'bi-volume-down-fill' : 'bi-volume-up-fill'}"></i>`;
            };
            const syncVolUi = () => {
                const v = video.muted ? 0 : video.volume;
                volRange.value = v;
                volRange.style.setProperty('--vol', (v * 100) + '%');
                volIcon();
            };
            const applyVol = () => {
                video.volume = +volRange.value;
                video.muted = false;                  // 主动拖动音量条视为解除静音
                _vpvStore.volume = video.volume;
                _vpvStore.muted = false;
                _vpvSave();
                syncVolUi();
            };
            volRange.addEventListener('input', applyVol);
            muteBtn.addEventListener('click', () => { video.muted = !video.muted; });
            video.addEventListener('volumechange', () => {
                _vpvStore.volume = video.volume;      // 静音键 / 快捷键 M 也走这里持久化
                _vpvStore.muted = video.muted;
                _vpvSave();
                syncVolUi();
            });
            // 恢复上次的音量与静音状态（不经过 applyVol，避免把静音强制解除）
            video.volume = Math.min(1, Math.max(0, +_vpvStore.volume || 1));
            video.muted = !!_vpvStore.muted;
            syncVolUi();

            // 倍速菜单：点击按钮弹出，选择后立即生效
            speedWrap.querySelector('.vpc-speed-btn').addEventListener('click', e => {
                e.stopPropagation();
                speedWrap.classList.toggle('open');
            });
            body.querySelectorAll('.vpc-speed-item').forEach(el => {
                el.addEventListener('click', e => {
                    e.stopPropagation();
                    const rate = +el.dataset.rate;
                    video.playbackRate = rate;
                    _vpvStore.rate = rate; _vpvSave();   // 倍速持久化
                    speedCur.textContent = el.textContent;   // 直接取菜单项文字，避免 0.75x 被 toFixed 成 0.8x
                    body.querySelectorAll('.vpc-speed-item').forEach(x => x.classList.toggle('active', x === el));
                    speedWrap.classList.remove('open');
                });
            });
            // 恢复上次的倍速状态
            const _initRate = Math.min(4, Math.max(0.25, +_vpvStore.rate || 1));
            video.playbackRate = _initRate;
            const _rateItem = body.querySelector('.vpc-speed-item[data-rate="' + _initRate + '"]');
            if (_rateItem) {
                speedCur.textContent = _rateItem.textContent;
                body.querySelectorAll('.vpc-speed-item').forEach(x => x.classList.toggle('active', x === _rateItem));
            } else {
                speedCur.textContent = _initRate + 'x';
            }
            if (!_vpDocClickBound) {
                _vpDocClickBound = true;
                // 点击弹窗其他区域时收起倍速菜单（元素随弹窗销毁，监听器常驻但只做收起操作，无泄漏）
                document.addEventListener('click', () => {
                    document.querySelectorAll('.vpc-speed.open').forEach(el => el.classList.remove('open'));
                });
            }

            // 播放模式三态循环：顺序播放（默认）→ 循环播放 → 随机播放 → 回到顺序；切视频时保留所选模式
            const MODES = [
                { key: 'order',   label: '顺序播放', icon: 'bi-list-ol' },
                { key: 'loop',    label: '循环播放', icon: 'bi-arrow-repeat' },
                { key: 'shuffle', label: '随机播放', icon: 'bi-shuffle' },
            ];
            let modeIdx = Math.max(0, MODES.findIndex(m => m.key === _vpPlayMode));
            const applyMode = (announce) => {
                const m = MODES[modeIdx];
                _vpPlayMode = m.key;
                _vpvStore.mode = m.key; _vpvSave();   // 播放模式持久化
                modeBtn.innerHTML = `<i class="bi ${m.icon}"></i>`;
                modeBtn.title = '播放模式：' + m.label;
                modeBtn.classList.toggle('active', m.key !== 'order');
                video.loop = m.key === 'loop';   // 循环模式交给原生 loop，播完不触发 ended
                if (announce && showSeekTip) showSeekTip(m.label, m.icon);
            };
            modeBtn.addEventListener('click', () => {
                modeIdx = (modeIdx + 1) % MODES.length;
                applyMode(true);
            });
            applyMode(false);

            // 旋转画面：每次 +90°（90→180→270→360…无限循环），横竖互换时自动缩放适配窗口
            let rotDeg = 0;
            const applyRotate = () => {
                const deg = ((rotDeg % 360) + 360) % 360;
                let scale = 1;
                if (deg === 90 || deg === 270) {
                    const r = stage.getBoundingClientRect();
                    if (r.width > 0 && r.height > 0) scale = Math.min(1, r.height / r.width);
                }
                video.style.transform = deg ? `rotate(${deg}deg) scale(${scale})` : '';
                // 虚拟背景跟随旋转，但额外放大 1.14 倍遮住模糊边缘
                if (bg) bg.style.transform = `${video.style.transform || ''} scale(1.14)`.trim();
            };
            rotateBtn.addEventListener('click', () => {
                rotDeg += 90;
                applyRotate();
                if (showSeekTip) showSeekTip(`已旋转 ${((rotDeg % 360) + 360) % 360}°`, 'bi-arrow-clockwise');
            });
            window.addEventListener('resize', applyRotate);
            document.addEventListener('fullscreenchange', applyRotate);
            // 暴露给 _switchVideoInPlace：换视频时还原旋转角度
            body._vpResetRotation = () => { rotDeg = 0; applyRotate(); };

            // 画中画：始终显示按钮，浏览器不支持时点击给出提示
            pipBtn.addEventListener('click', async () => {
                if (!document.pictureInPictureEnabled) {
                    if (showSeekTip) showSeekTip('当前浏览器不支持画中画', 'bi-display');
                    return;
                }
                try {
                    if (document.pictureInPictureElement) await document.exitPictureInPicture();
                    else await video.requestPictureInPicture();
                } catch (err) {
                    if (showSeekTip) showSeekTip('画中画暂不可用', 'bi-exclamation-circle');
                }
            });

            // 全屏
            fullBtn.addEventListener('click', () => {
                if (document.fullscreenElement) document.exitFullscreen();
                else if (stage.requestFullscreen) stage.requestFullscreen();
                else if (video.webkitEnterFullscreen) video.webkitEnterFullscreen();
            });

            // 控制条自动隐藏：播放中鼠标静止 2.5s 后淡出，移动鼠标恢复
            let idleTimer = null;
            const wake = () => {
                stage.classList.remove('idle');
                clearTimeout(idleTimer);
                idleTimer = setTimeout(() => {
                    if (!video.paused && !speedWrap.classList.contains('open') && !cachePanelOpen && !statsPanelOpen) stage.classList.add('idle');
                }, 2500);
            };
            stage.addEventListener('mousemove', wake);
            stage.addEventListener('mouseleave', () => { if (!video.paused && !statsPanelOpen) stage.classList.add('idle'); });
            video.addEventListener('pause', () => stage.classList.remove('idle'));
            wake();

            // 键盘增强：空格播放/暂停、M 静音、F 全屏（方向键 ±5s 由 bindVideoKeys 处理）
            const keyHandler = e => {
                const tag = (e.target && e.target.tagName || '').toLowerCase();
                if (tag === 'input' || tag === 'textarea' || (e.target && e.target.isContentEditable)) return;
                const k = e.key.toLowerCase();
                if (e.key === ' ') {
                    e.preventDefault();
                    e.stopPropagation();
                    togglePlay();
                } else if (k === 'm') {
                    e.preventDefault();
                    e.stopPropagation();
                    video.muted = !video.muted;
                } else if (k === 'f') {
                    e.preventDefault();
                    e.stopPropagation();
                    fullBtn.click();
                }
            };
            document.addEventListener('keydown', keyHandler, true);

            // 暴露给播放列表切集：由播放器自己决定走直连还是转码
            body._vpLoadVideo = loadSource;
            loadSource(curPath, { autoplay: true });

            // 清理函数：解除本视频相关的全局监听（元素本身随 innerHTML 重建自动回收）
            return () => {
                watchStop();                    // 关闭 / 切换预览前把播放时长落盘
                clearInterval(watchTimer);
                document.removeEventListener('visibilitychange', onVisibility);
                document.removeEventListener('click', onStatsDocClick, true);
                document.removeEventListener('videoPlayStatsUpdated', watchRender);
                closeStatsPanel();
                stopCachePoll();
                stopVirtualBg();
                if (bgRO) bgRO.disconnect();
                document.removeEventListener('keydown', keyHandler, true);
                document.removeEventListener('fullscreenchange', applyRotate);
                window.removeEventListener('resize', applyRotate);
                clearTimeout(idleTimer);
                clearInterval(netTimer);
                document.removeEventListener('click', onCacheDocClick, true);
                closeCachePanel();
                body._vpLoadVideo = null;
                body._vpSeekTo = null;
                body._vpSeekBy = null;
                body._vpResetWatchStat = null;
            };
        }

        // ===== 原位切换视频：不重建播放模块，仅换源 + 同步标题/大小/列表高亮 =====
        let _vpCurrentVideo = '';   // 当前正在播放的视频绝对路径
        const _vpDurCache = {};     // 播放列表视频时长缓存（path -> "07:18"），避免重复请求

        function _switchVideoInPlace(body, newPath) {
            // 收起时 video 会被搬进右下角迷你窗，因此从容器全局查找
            const video = document.querySelector('#previewContainer video');
            if (!video || newPath === _vpCurrentVideo) return;
            _vpCurrentVideo = newPath;
            if (body._vpResetRotation) body._vpResetRotation();   // 新视频还原旋转角度
            if (body._vpResetWatchStat) body._vpResetWatchStat(); // 落盘旧视频时长，重置「本次播放」

            // 并发点击防护：只让最后一次请求生效
            const token = (body._vpToken = (body._vpToken || 0) + 1);
            fetch(`/api/preview?path=${encodeURIComponent(newPath)}`)
                .then(r => r.json())
                .then(data => {
                    if (body._vpToken !== token) return;
                    if (data.error || !data.stream_url) {
                        video.pause();
                        const info = body.querySelector('.video-info');
                        if (info) info.textContent = data.error || '加载失败';
                        return;
                    }
                    // 切集时同步更新海报封面（waiting 事件会自动让海报重新浮现）
                    const posterEl = body.querySelector('.video-poster');
                    if (posterEl) {
                        posterEl.dataset.abs = newPath;
                        posterEl.style.backgroundImage = `url('/api/thumbnail?path=${encodeURIComponent(newPath)}')`;
                        const nameEl = posterEl.querySelector('.vpp-name');
                        if (nameEl)                         nameEl.textContent = newPath.split('/').pop() || '';
                        posterEl.classList.remove('hide');
                        delete posterEl.dataset.played; // 新视频重新允许首帧前显示封面
                    }
                    // 交给播放器自己选源：AVI/FLV 等直接走转码，MP4/WebM 先直连（失败自动转码）
                    if (typeof body._vpLoadVideo === 'function') {
                        body._vpLoadVideo(newPath, { autoplay: true });
                    } else {
                        video.src = data.stream_url;
                        video.load();
                        video.play().catch(() => {});
                    }
                    const info = body.querySelector('.video-info');
                    if (info) info.textContent = data.size_str || '';
                    // 同步弹窗标题与路径栏
                    const fileName = newPath.split('/').pop();
                    const extLabel = (newPath.split('.').pop() || '').toUpperCase();
                    const spans = document.querySelectorAll('#previewContainer .preview-title span');
                    if (spans.length > 1) spans[1].textContent = fileName;
                    const fp = document.querySelector('#previewContainer .file-path');
                    if (fp) fp.textContent = '.' + extLabel + ' · ' + newPath;
                    // 同步播放列表高亮
                    const listEl = body.querySelector('.vp-list');
                    if (listEl) {
                        listEl.querySelectorAll('.vp-item').forEach(el => {
                            const active = el.dataset.path === newPath;
                            el.classList.toggle('playing', active);
                            if (active) el.scrollIntoView({ block: 'nearest' });
                        });
                    }
                })
                .catch(() => {
                    if (body._vpToken !== token) return;
                    const info = body.querySelector('.video-info');
                    if (info) info.textContent = '加载失败';
                });
        }

        // ===== 音乐播放器：封面 + 标题/歌手 + LRC 歌词滚动 + 控制条 =====
        function _buildMusicPlayer(body, absPath) {
            const dir = absPath.slice(0, absPath.lastIndexOf('/')) || '/';
            const stem = absPath.split('/').pop().replace(/\.[^.]+$/, '');

            body.className = 'preview-body preview-music';
            body.innerHTML = `
            <div class="music-player">
                <div class="music-main">
                    <div class="music-cover">
                        <i class="bi bi-vinyl-fill music-cover-fallback"></i>
                        <img class="music-cover-img" alt="" style="display:none">
                    </div>
                    <div class="music-right">
                        <div class="music-title">${_escapeHtml(stem)}</div>
                        <div class="music-artist">未知歌手</div>
                        <div class="music-lyrics">
                            <div class="music-lyrics-inner">
                                <div class="lyric-line active"><i class="bi bi-hourglass-split"></i> 正在加载歌词…</div>
                            </div>
                        </div>
                    </div>
                </div>
                <div class="vp-controls music-controls">
                    <div class="mc-progress-row">
                        <span class="vpc-time mc-time-cur">00:00</span>
                        <div class="vpc-progress mc-progress">
                            <div class="vpc-track">
                                <div class="vpc-buffered"></div>
                                <div class="vpc-played"></div>
                                <div class="vpc-knob"></div>
                            </div>
                        </div>
                        <span class="vpc-time mc-time-dur">00:00</span>
                    </div>
                    <div class="mc-btn-row">
                        <div class="vpc-vol">
                            <button class="vpc-btn music-mute" title="静音"><i class="bi bi-volume-up-fill"></i></button>
                            <input type="range" class="vpc-vol-range" min="0" max="1" step="0.01" value="1" title="音量">
                        </div>
                        <div class="vpc-spacer"></div>
                        <button class="mc-play music-play" title="播放/暂停"><i class="bi bi-pause-fill"></i></button>
                        <div class="vpc-spacer"></div>
                        <button class="vpc-btn music-loop" title="单曲循环：关"><i class="bi bi-repeat"></i></button>
                    </div>
                </div>
                <audio class="music-audio" preload="metadata" autoplay></audio>
            </div>`;

            const audio = body.querySelector('.music-audio');
            const coverWrap = body.querySelector('.music-cover');
            const coverImg = body.querySelector('.music-cover-img');
            const coverFallback = body.querySelector('.music-cover-fallback');
            const titleEl = body.querySelector('.music-title');
            const artistEl = body.querySelector('.music-artist');
            const lyrBox = body.querySelector('.music-lyrics');
            const lyrInner = body.querySelector('.music-lyrics-inner');
            const playBtn = body.querySelector('.music-play');
            const muteBtn = body.querySelector('.music-mute');
            const volRange = body.querySelector('.vpc-vol-range');
            const timeEl = body.querySelector('.mc-time-cur');
            const durEl = body.querySelector('.mc-time-dur');
            const loopBtn = body.querySelector('.music-loop');
            const progress = body.querySelector('.vpc-progress');
            const playedEl = body.querySelector('.vpc-played');
            const bufferedEl = body.querySelector('.vpc-buffered');
            const knobEl = body.querySelector('.vpc-knob');

            // 音频走 /api/stream（Range 流式）
            audio.src = '/api/stream?path=' + encodeURIComponent(absPath);
            audio.play().catch(() => {});

            const fmt = s => {
                if (!isFinite(s)) return '--:--';
                s = Math.max(0, Math.floor(s));
                const m = Math.floor(s / 60), ss = s % 60;
                return `${String(m).padStart(2, '0')}:${String(ss).padStart(2, '0')}`;
            };

            // 播放/暂停 + 封面旋转
            const setPlayIcon = () => {
                playBtn.innerHTML = `<i class="bi ${audio.paused ? 'bi-play-fill' : 'bi-pause-fill'}"></i>`;
                coverWrap.classList.toggle('playing', !audio.paused);
            };
            const togglePlay = () => { audio.paused ? audio.play().catch(() => {}) : audio.pause(); };
            playBtn.addEventListener('click', togglePlay);
            audio.addEventListener('play', setPlayIcon);
            audio.addEventListener('pause', setPlayIcon);
            setPlayIcon();

            // 进度条 + 时间
            const updateProgress = () => {
                const dur = audio.duration || 0;
                const pct = dur ? audio.currentTime / dur * 100 : 0;
                playedEl.style.width = pct + '%';
                knobEl.style.left = pct + '%';
                timeEl.textContent = fmt(audio.currentTime);
                durEl.textContent = fmt(dur);
                const end = _bufferedEnd(audio);
                if (dur && end > 0) {
                    bufferedEl.style.width = Math.min(100, end / dur * 100) + '%';
                }
            };
            audio.addEventListener('timeupdate', () => { updateProgress(); syncLyrics(); });
            audio.addEventListener('progress', updateProgress);
            audio.addEventListener('loadedmetadata', updateProgress);

            // 进度条拖拽
            let dragging = false;
            const seekTo = clientX => {
                if (!isFinite(audio.duration)) return;
                const rect = progress.getBoundingClientRect();
                const ratio = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
                audio.currentTime = ratio * audio.duration;
                updateProgress();
            };
            progress.addEventListener('pointerdown', e => {
                dragging = true;
                progress.classList.add('dragging');
                try { progress.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
                seekTo(e.clientX);
            });
            progress.addEventListener('pointermove', e => { if (dragging) seekTo(e.clientX); });
            const endDrag = () => { dragging = false; progress.classList.remove('dragging'); };
            progress.addEventListener('pointerup', endDrag);
            progress.addEventListener('pointercancel', endDrag);

            // 音量
            const volIcon = () => {
                const v = audio.muted ? 0 : audio.volume;
                muteBtn.innerHTML = `<i class="bi ${v === 0 ? 'bi-volume-mute-fill' : v < 0.5 ? 'bi-volume-down-fill' : 'bi-volume-up-fill'}"></i>`;
            };
            volRange.addEventListener('input', () => {
                audio.volume = +volRange.value;
                audio.muted = false;
                volRange.style.setProperty('--vol', (volRange.value * 100) + '%');
                volIcon();
            });
            muteBtn.addEventListener('click', () => { audio.muted = !audio.muted; });
            audio.addEventListener('volumechange', () => {
                const v = audio.muted ? 0 : audio.volume;
                volRange.style.setProperty('--vol', (v * 100) + '%');
                volIcon();
            });
            volRange.style.setProperty('--vol', '100%');

            // 单曲循环
            loopBtn.addEventListener('click', () => {
                audio.loop = !audio.loop;
                loopBtn.classList.toggle('active', audio.loop);
                loopBtn.innerHTML = `<i class="bi bi-repeat${audio.loop ? '-1' : ''}"></i>`;
                loopBtn.title = audio.loop ? '单曲循环：开' : '单曲循环：关';
            });

            // ===== LRC 歌词解析与同步滚动 =====
            let lyricData = [], lyricIdx = -1;
            const applyLrc = (text) => {
                const entries = [];
                const tags = {};
                text.split(/\r?\n/).forEach(line => {
                    const ti = line.match(/^\s*\[ti:(.*?)\]/i);
                    if (ti) tags.ti = ti[1].trim();
                    const ar = line.match(/^\s*\[ar:(.*?)\]/i);
                    if (ar) tags.ar = ar[1].trim();
                    const times = [...line.matchAll(/\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]/g)];
                    if (!times.length) return;
                    const txt = line.replace(/\[[^\]]*\]/g, '').trim();
                    times.forEach(m => {
                        const frac = m[3] ? parseFloat('0.' + m[3]) : 0;
                        entries.push({ t: (+m[1]) * 60 + (+m[2]) + frac, txt });
                    });
                });
                if (!entries.length) {
                    lyrInner.innerHTML = '<div class="lyric-line">暂无歌词，请欣赏音乐</div>';
                    return;
                }
                entries.sort((a, b) => a.t - b.t);
                if (tags.ti) titleEl.textContent = tags.ti;
                if (tags.ar) artistEl.textContent = tags.ar;
                lyricData = entries;
                lyricIdx = -1;
                lyrInner.innerHTML = entries.map((e, i) =>
                    `<div class="lyric-line" data-i="${i}">${e.txt ? _escapeHtml(e.txt) : '♪ ♪ ♪'}</div>`
                ).join('');
                lyrInner.querySelectorAll('.lyric-line').forEach(el => {
                    el.addEventListener('click', () => {
                        const e = lyricData[+el.dataset.i];
                        if (e) { audio.currentTime = e.t; syncLyrics(); }
                    });
                });
                syncLyrics();
            };
            const syncLyrics = () => {
                if (!lyricData.length) return;
                const t = audio.currentTime + 0.2;
                let idx = lyricIdx < 0 ? 0 : lyricIdx;
                while (idx + 1 < lyricData.length && t >= lyricData[idx + 1].t) idx++;
                while (idx > 0 && t < lyricData[idx].t) idx--;
                if (idx === lyricIdx) return;
                lyricIdx = idx;
                lyrInner.querySelectorAll('.lyric-line').forEach(el => el.classList.toggle('active', +el.dataset.i === idx));
                const el = lyrInner.querySelector('.lyric-line.active');
                if (el && lyrBox.clientHeight > 0) {
                    const offset = el.offsetTop + el.offsetHeight / 2 - lyrBox.clientHeight / 2;
                    lyrInner.style.transform = `translateY(${-Math.max(0, offset)}px)`;
                }
            };

            // 封面 + 同名歌词：从目录列表找同名 .jpg/.png 与 .lrc
            fetch(`/api/files?path=${encodeURIComponent(dir)}`)
                .then(r => r.json())
                .then(d => {
                    const items = d.items || [];
                    const stemLower = stem.toLowerCase();
                    const IMG = ['jpg', 'jpeg', 'png', 'webp', 'bmp'];
                    const coverItem = items.find(it => it && !it.is_dir
                        && IMG.includes((it.ext || '').toLowerCase())
                        && (it.name || '').replace(/\.[^.]+$/, '').toLowerCase() === stemLower);
                    if (coverItem) {
                        coverImg.src = '/api/raw?path=' + encodeURIComponent(dir + '/' + coverItem.name);
                        coverImg.style.display = '';
                        coverFallback.style.display = 'none';
                        coverImg.onerror = () => { coverImg.style.display = 'none'; coverFallback.style.display = ''; };
                    }
                    const lrcItem = items.find(it => it && !it.is_dir
                        && (it.ext || '').toLowerCase() === 'lrc'
                        && (it.name || '').replace(/\.[^.]+$/, '').toLowerCase() === stemLower);
                    if (lrcItem) {
                        // 用 /api/raw/<path> 路径形式取歌词：该端点不做扩展名白名单校验，
                        // 兼容尚未重启（未放行 lrc）的旧后端；每段单独 URL 编码
                        const lrcPath = dir + '/' + lrcItem.name;
                        const lrcUrl = '/api/raw/' + lrcPath.replace(/^\/+/, '').split('/').map(encodeURIComponent).join('/');
                        fetch(lrcUrl)
                            .then(r => r.ok ? r.text() : Promise.reject(new Error(r.status)))
                            .then(applyLrc)
                            .catch(() => { lyrInner.innerHTML = '<div class="lyric-line">歌词加载失败</div>'; });
                    } else {
                        lyrInner.innerHTML = '<div class="lyric-line">未找到同名 .lrc 歌词文件</div>';
                    }
                })
                .catch(() => { lyrInner.innerHTML = '<div class="lyric-line">元数据加载失败</div>'; });
        }

        // ===== SQLite 数据库查看器：左侧表列表，右侧分页数据（只读） =====
        function _bindSqliteViewer(body, absPath, tables) {
            const grid = body.querySelector('.sq-grid');
            const tname = body.querySelector('.sq-tname');
            const meta = body.querySelector('.sq-meta');
            const pageEl = body.querySelector('.sq-page');
            const prevBtn = body.querySelector('.sq-prev');
            const nextBtn = body.querySelector('.sq-next');
            const sizeSel = body.querySelector('.sq-size');
            const state = { table: null, offset: 0, limit: 100, seq: 0 };

            function renderRows(d) {
                tname.textContent = d.table;
                meta.textContent = d.total.toLocaleString() + ' 行';
                const cols = d.columns.length ? d.columns : d.rows.map((_, i) => 'col' + (i + 1));
                let html = '<table class="sq-table"><thead><tr><th class="sq-rownum">#</th>' +
                    cols.map(c => `<th>${_escapeHtml(c)}</th>`).join('') + '</tr></thead><tbody>';
                if (!d.rows.length) {
                    html += `<tr><td class="sq-nodata" colspan="${cols.length + 1}">空表（0 行）</td></tr>`;
                }
                d.rows.forEach((row, ri) => {
                    html += `<tr><td class="sq-rownum">${d.offset + ri + 1}</td>` +
                        row.map(v => `<td>${v == null ? '<span class="sq-null">NULL</span>' : _escapeHtml(v)}</td>`).join('') + '</tr>';
                });
                html += '</tbody></table>';
                grid.innerHTML = html;
                grid.scrollTop = 0;
                pageEl.textContent = (Math.floor(d.offset / d.limit) + 1) + ' / ' + Math.max(1, Math.ceil(d.total / d.limit));
                prevBtn.disabled = d.offset <= 0;
                nextBtn.disabled = d.offset + d.limit >= d.total;
            }

            function loadRows(offset) {
                const seq = ++state.seq;
                state.offset = offset;
                grid.innerHTML = '<div class="sq-empty">加载中…</div>';
                fetch(`/api/sqlite/rows?path=${encodeURIComponent(absPath)}&table=${encodeURIComponent(state.table)}&limit=${state.limit}&offset=${offset}`)
                    .then(r => r.json())
                    .then(d => {
                        if (seq !== state.seq) return;
                        if (d.error) { grid.innerHTML = `<div class="sq-empty">${_escapeHtml(d.error)}</div>`; return; }
                        renderRows(d);
                    })
                    .catch(err => {
                        if (seq !== state.seq) return;
                        grid.innerHTML = `<div class="sq-empty">加载失败: ${_escapeHtml(err.message)}</div>`;
                    });
            }

            function selectTable(item) {
                body.querySelectorAll('.sq-item').forEach(el => el.classList.toggle('active', el === item));
                state.table = item.dataset.table;
                loadRows(0);
            }

            prevBtn.addEventListener('click', () => loadRows(Math.max(0, state.offset - state.limit)));
            nextBtn.addEventListener('click', () => loadRows(state.offset + state.limit));
            sizeSel.addEventListener('change', () => { state.limit = parseInt(sizeSel.value, 10) || 100; loadRows(0); });
            body.querySelectorAll('.sq-item').forEach(el => el.addEventListener('click', () => selectTable(el)));
            const first = body.querySelector('.sq-item');
            if (first) selectTable(first);
        }

        // ===== 图片查看器：滚轮缩放 / 拖拽平移 / 旋转 / 1:1 / 适应窗口 / 键盘切换 =====
        let _vpCurrentImage = '';   // 当前查看的图片绝对路径

        function _bindImageViewer(body, absPath) {
            const img = body.querySelector('.img-view');
            const stage = body.querySelector('.img-stage');
            if (!img || !stage) return;
            const zoomLabel = body.querySelector('.img-zoom-label');

            let scale = 1, tx = 0, ty = 0, rot = 0;
            const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
            const apply = () => {
                img.style.transform = `translate(${tx}px, ${ty}px) rotate(${rot}deg) scale(${scale})`;
                if (zoomLabel) zoomLabel.textContent = Math.round(scale * 100) + '%';
            };
            const setZoom = ns => { scale = clamp(ns, 0.1, 10); apply(); };
            const resetView = () => { scale = 1; tx = 0; ty = 0; rot = 0; apply(); };
            // 以光标为锚点缩放：光标下的图像点保持不动
            const zoomAt = (clientX, clientY, factor) => {
                const ns = clamp(scale * factor, 0.1, 10);
                if (ns === scale) return;
                const r = stage.getBoundingClientRect();
                const px = clientX - r.left - r.width / 2;
                const py = clientY - r.top - r.height / 2;
                tx += (scale - ns) * (px - tx) / scale;
                ty += (scale - ns) * (py - ty) / scale;
                scale = ns;
                apply();
            };

            // 工具条
            body.querySelector('.img-zin').addEventListener('click', () => setZoom(scale * 1.25));
            body.querySelector('.img-zout').addEventListener('click', () => setZoom(scale / 1.25));
            body.querySelector('.img-fit').addEventListener('click', resetView);
            body.querySelector('.img-rot').addEventListener('click', () => { rot += 90; apply(); });
            body.querySelector('.img-11').addEventListener('click', () => {
                if (!img.naturalWidth) return;   // 图片尚未加载完成
                const baseW = img.getBoundingClientRect().width / scale || 1;
                tx = 0; ty = 0;
                setZoom(img.naturalWidth / baseW);
            });

            // 滚轮缩放（以光标为中心）
            stage.addEventListener('wheel', e => {
                e.preventDefault();
                zoomAt(e.clientX, e.clientY, e.deltaY < 0 ? 1.2 : 1 / 1.2);
            }, { passive: false });

            // 拖拽平移
            let panning = false, lx = 0, ly = 0;
            img.addEventListener('pointerdown', e => {
                panning = true;
                lx = e.clientX; ly = e.clientY;
                img.classList.add('dragging');
                try { img.setPointerCapture(e.pointerId); } catch (err) { /* ignore */ }
            });
            img.addEventListener('pointermove', e => {
                if (!panning) return;
                tx += e.clientX - lx;
                ty += e.clientY - ly;
                lx = e.clientX; ly = e.clientY;
                apply();
            });
            const endPan = () => { panning = false; img.classList.remove('dragging'); };
            img.addEventListener('pointerup', endPan);
            img.addEventListener('pointercancel', endPan);
            img.addEventListener('dragstart', e => e.preventDefault());

            // 双击：放大 2.5x ↔ 复位
            img.addEventListener('dblclick', e => {
                if (scale > 1.01) resetView();
                else zoomAt(e.clientX, e.clientY, 2.5);
            });

            // 原位切换图片：换源 + 复位视图 + 同步标题/路径/图片墙高亮
            const applyImage = (p) => {
                if (!p || p === _vpCurrentImage) return;
                _vpCurrentImage = p;
                resetView();
                img.src = '/api/raw?path=' + encodeURIComponent(p);
                const fileName = p.split('/').pop();
                const spans = document.querySelectorAll('#previewContainer .preview-title span');
                if (spans.length > 1) spans[1].textContent = fileName;
                const iw = body._iw;
                if (iw) iw.idx = iw.imgs.findIndex(v => (iw.dir + '/' + v.name) === p);
                const listEl = body.querySelector('.vp-list');
                if (listEl) listEl.querySelectorAll('.vp-cell').forEach(el => {
                    const active = el.dataset.path === p;
                    el.classList.toggle('playing', active);
                    if (active) el.scrollIntoView({ block: 'nearest' });
                });
            };
            body._applyImage = applyImage;
            img.src = '/api/raw?path=' + encodeURIComponent(absPath);
            _vpCurrentImage = absPath;

            // 左右边缘透明切换按钮：与键盘 ← → 同一逻辑
            body.querySelectorAll('.img-nav').forEach(btn => {
                btn.addEventListener('click', (e) => {
                    e.stopPropagation();
                    const d = btn.classList.contains('next') ? 1 : -1;
                    // 优先按外部队列（搜索结果）切换；没有再退回目录图片墙
                    const queued = _previewQueueStep(d);
                    if (queued && _canPreviewPath(queued)) {
                        _previewQueue.current = queued;
                        if (_IMAGE_EXTS.has(String(queued).split('.').pop().toLowerCase())) {
                            applyImage(queued);
                            return;
                        }
                    }
                    const iw = body._iw;
                    if (!iw || !iw.imgs || iw.imgs.length < 2) return;
                    const ni = ((iw.idx + d) % iw.imgs.length + iw.imgs.length) % iw.imgs.length;
                    _previewQueue = null;   // 目录内切换后不再沿用搜索队列
                    applyImage(iw.dir + '/' + iw.imgs[ni].name);
                });
            });

            // 删除当前图片：弹窗二次确认 → 移入回收站（可撤销）→ 自动跳到下一张
            const delBtn = body.querySelector('.img-del');
            if (delBtn) delBtn.addEventListener('click', async (e) => {
                e.stopPropagation();
                const cur = _vpCurrentImage;
                if (!cur) return;
                const ok = await showConfirm('删除图片「' + (cur.split('/').pop() || '') + '」吗？\n将移入回收站，5 秒内可撤销。');
                if (!ok) return;
                const iw = body._iw;
                let nextPath = null;
                if (iw && Array.isArray(iw.imgs)) {
                    const pos = iw.imgs.findIndex(v => (iw.dir + '/' + v.name) === cur);
                    if (pos !== -1) {
                        iw.imgs.splice(pos, 1);
                        if (iw.imgs.length) {
                            iw.idx = Math.min(pos, iw.imgs.length - 1);
                            nextPath = iw.dir + '/' + iw.imgs[iw.idx].name;
                        }
                    }
                    const countEl = body.querySelector('.vp-count');
                    if (countEl) countEl.textContent = iw.imgs.length;
                    const cell = body.querySelector('.vp-cell[data-path="' + (window.CSS && CSS.escape ? CSS.escape(cur) : cur) + '"]');
                    if (cell) cell.remove();
                }
                if (nextPath) applyImage(nextPath);
                else closePreview();   // 目录里已无图片，直接关闭预览
                _bgStart('del', '/api/delete/start', { paths: [cur] }, {
                    title: '正在删除：' + (cur.split('/').pop() || ''),
                    onDone: (ok2, d) => {
                        const result = (d && d.result) || {};
                        if ((result.deleted || []).length > 0) {
                            localRemoveItems([cur]);
                            if (ok2) showToast('成功', '已删除（移入回收站）', 'success');
                            if (ok2 && (result.trash_items || []).length > 0) showUndoToast(result.trash_items);
                            // 媒体集合若开着，同步把对应卡片移除，避免还显示已删除的文件
                            if (typeof notifyMediaCollectionDeleted === 'function') {
                                notifyMediaCollectionDeleted(result.deleted || [cur]);
                            }
                        }
                    }
                });
            });

            // 键盘：← → 切换图片，+/- 缩放，0 复位（监听器交由 _videoPreviewUnbind 机制清理）
            const keyHandler = e => {
                const tag = (e.target && e.target.tagName || '').toLowerCase();
                if (tag === 'input' || tag === 'textarea' || (e.target && e.target.isContentEditable)) return;
                const iw = body._iw;
                if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
                    const d = e.key === 'ArrowRight' ? 1 : -1;
                    // 优先按外部队列（搜索结果）切换
                    const queued = _previewQueueStep(d);
                    if (queued && _IMAGE_EXTS.has(String(queued).split('.').pop().toLowerCase())) {
                        e.preventDefault();
                        e.stopPropagation();
                        _previewQueue.current = queued;
                        applyImage(queued);
                        return;
                    }
                    if (!iw || !iw.imgs || iw.imgs.length < 2) return;
                    e.preventDefault();
                    e.stopPropagation();
                    const ni = ((iw.idx + d) % iw.imgs.length + iw.imgs.length) % iw.imgs.length;
                    _previewQueue = null;
                    applyImage(iw.dir + '/' + iw.imgs[ni].name);
                } else if (e.key === '+' || e.key === '=') {
                    e.preventDefault();
                    e.stopPropagation();
                    setZoom(scale * 1.25);
                } else if (e.key === '-') {
                    e.preventDefault();
                    e.stopPropagation();
                    setZoom(scale / 1.25);
                } else if (e.key === '0') {
                    e.preventDefault();
                    e.stopPropagation();
                    resetView();
                }
            };
            document.addEventListener('keydown', keyHandler, true);
            _videoPreviewUnbind = () => document.removeEventListener('keydown', keyHandler, true);
        }

        // ===== 图片墙：当前目录下的所有图片文件 =====
        function _buildImageWall(absPath, body) {
            const dir = absPath.slice(0, absPath.lastIndexOf('/')) || '/';
            const listEl = body.querySelector('.vp-list');
            const countEl = body.querySelector('.vp-count');

            const apply = (items) => {
                const imgs = (items || [])
                    .filter(it => it && !it.is_dir && _IMAGE_EXTS.has((it.ext || '').toLowerCase()))
                    .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
                if (countEl) countEl.textContent = imgs.length;
                if (!listEl) return;
                if (!imgs.length) {
                    listEl.innerHTML = '<div class="vp-empty"><i class="bi bi-image"></i>当前目录没有其他图片</div>';
                    return;
                }
                const curIdx = Math.max(0, imgs.findIndex(v => v.name === absPath.split('/').pop()));
                listEl.innerHTML = `<div class="vp-grid">` + imgs.map((it, i) => {
                    const p = dir + '/' + it.name;
                    // 缩略图走 /api/thumbnail（磁盘缓存 + ETag），失败回落图片图标
                    return `<div class="vp-cell${i === curIdx ? ' playing' : ''}" data-path="${_escapeHtml(p)}" title="${_escapeHtml(it.name)}">
                        <i class="bi bi-image vp-thumb-fallback"></i>
                        <img loading="lazy" alt="" src="/api/thumbnail?path=${encodeURIComponent(p)}" onerror="this.remove()">
                    </div>`;
                }).join('') + `</div>`;
                body._iw = { dir, imgs, idx: curIdx };
                listEl.querySelectorAll('.vp-cell').forEach(el => {
                    el.addEventListener('click', () => body._applyImage(el.dataset.path));
                });
                const cur = listEl.querySelector('.vp-cell.playing');
                if (cur) cur.scrollIntoView({ block: 'nearest' });
            };

            if (dir === currentPath && Array.isArray(fileItems) && fileItems.length) {
                apply(fileItems);
            } else {
                fetch(`/api/files?path=${encodeURIComponent(dir)}`)
                    .then(r => r.json())
                    .then(d => apply(d.items || []))
                    .catch(() => {
                        if (listEl) listEl.innerHTML = '<div class="vp-empty"><i class="bi bi-wifi-off"></i>图片墙加载失败</div>';
                        if (countEl) countEl.textContent = '0';
                    });
            }
        }

        // ===== 视频播放列表：当前目录下的所有视频文件 =====
        // 数据优先取已加载的当前目录列表（fileItems），目录不一致时再请求 /api/files
        function _buildVideoPlaylist(absPath, body) {
            const dir = absPath.slice(0, absPath.lastIndexOf('/')) || '/';
            const listEl = body.querySelector('.vp-list');
            const countEl = body.querySelector('.vp-count');
            const curName = absPath.split('/').pop();

            const apply = (items) => {
                const vids = (items || [])
                    .filter(it => it && !it.is_dir && _VIDEO_EXTS.has((it.ext || '').toLowerCase()))
                    .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'));
                if (countEl) countEl.textContent = vids.length;
                if (!listEl) return;
                if (!vids.length) {
                    listEl.innerHTML = '<div class="vp-empty"><i class="bi bi-film"></i>当前目录没有其他视频</div>';
                    return;
                }
                const curIdx = vids.findIndex(v => v.name === curName);
                listEl.innerHTML = vids.map((it, i) => {
                    const playing = i === curIdx;
                    const p = dir + '/' + it.name;
                    const watched = _playStatsOf(p).seconds || 0;
                    // 封面走 /api/thumbnail（ffmpeg 抽帧 + 磁盘缓存 + ETag 协商缓存），失败回落胶片图标
                    return `<div class="vp-item${playing ? ' playing' : ''}" data-i="${i}" data-path="${_escapeHtml(p)}" title="${_escapeHtml(it.name)}">
                        <div class="vp-thumb-wrap">
                            <i class="bi bi-film vp-thumb-fallback"></i>
                            <span class="vp-thumb-loading"></span>
                            <img class="vp-thumb" loading="lazy" alt="" data-thumb="/api/thumbnail?path=${encodeURIComponent(p)}">
                            <span class="vp-watched"${watched > 0 ? '' : ' hidden'}>${watched > 0 ? _playStatsFmt(watched) : ''}</span>
                        </div>
                        <div class="vp-meta">
                            <div class="vp-name">${_escapeHtml(it.name)}</div>
                            <div class="vp-sub">${(it.ext || '').toUpperCase()} · ${it.size_str || '大小未知'}</div>
                        </div>
                        <div class="vp-eq"><span style="animation-delay:0s"></span><span style="animation-delay:.2s"></span><span style="animation-delay:.4s"></span></div>
                    </div>`;
                }).join('');
                // 点击原位切换视频（不重建播放模块，仅换源 + 更新高亮）
                listEl.querySelectorAll('.vp-item').forEach(el => {
                    el.addEventListener('click', () => {
                        _switchVideoInPlace(body, el.dataset.path);
                    });
                });
                // 异步获取各视频时长（ffprobe 后端探测 + 前端缓存），追加到副标题。
                // 必须等主视频起播后再探测：外置盘上单次 ffprobe 可达 5~7 秒，
                // 一次性并发几十个会抢光磁盘/CPU，主视频要等 20 秒才开始出画面。
                // 同时把探测并发限制为 2，避免后端 8 路 ffprobe 排队拖慢彼此。
                const fmtDur = (s) => {
                    s = Math.round(s);
                    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
                    return (h ? h + ':' + String(m).padStart(2, '0') : String(m)) + ':' + String(sec).padStart(2, '0');
                };
                const durJobs = vids.map((it, i) => ({
                    p: dir + '/' + it.name,
                    subEl: listEl.querySelector(`.vp-item[data-i="${i}"] .vp-sub`),
                }));
                let durCursor = 0, durRunning = 0, durStarted = false;
                const pumpDur = () => {
                    while (durRunning < 2 && durCursor < durJobs.length) {
                        const job = durJobs[durCursor++];
                        if (!job.subEl) continue;
                        if (_vpDurCache[job.p]) {
                            job.subEl.textContent += ' · ' + _vpDurCache[job.p];
                            continue;
                        }
                        durRunning++;
                        fetch(`/api/video_duration?path=${encodeURIComponent(job.p)}`)
                            .then(r => r.ok ? r.json() : null)
                            .then(d => {
                                if (!d || !d.duration) return;
                                const t = fmtDur(d.duration);
                                _vpDurCache[job.p] = t;
                                if (job.subEl.isConnected) job.subEl.textContent += ' · ' + t;
                            })
                            .catch(() => {})
                            .then(() => { durRunning--; pumpDur(); });
                    }
                };
                const startDur = () => {
                    if (durStarted) return;
                    durStarted = true;
                    pumpDur();
                };
                const mainVideo = document.querySelector('#previewContainer video');
                if (!mainVideo || mainVideo.readyState >= 2) startDur();
                else {
                    mainVideo.addEventListener('playing', startDur, { once: true });
                    mainVideo.addEventListener('canplay', startDur, { once: true });
                    setTimeout(startDur, 12000);   // 起播失败也要让时长最终显示出来
                }
                // 播完行为按播放模式处理：顺序=播下一个（末尾停止）、循环=原生 loop、随机=随机换一个
                const video = document.querySelector('#previewContainer video');
                // 封面与网格共用 /api/thumbnail（磁盘/浏览器两级缓存），没必要等主视频 canplay：
                // 之前等缓冲导致网格封面早就好了、列表还在转圈。这里改为仅加载列表可见项，
                // 未生成封面的视频也不会一次性发起几十个 ffmpeg 抽帧请求。
                const loadThumb = img => {
                    if (!img.dataset.thumb) return;
                    const wrap = img.closest('.vp-thumb-wrap');
                    const clearLoading = () => { const s = wrap && wrap.querySelector('.vp-thumb-loading'); if (s) s.remove(); };
                    img.onload = clearLoading;                       // 封面就绪，停掉加载动画
                    img.onerror = () => { clearLoading(); img.remove(); };  // 失败回落胶片图标
                    img.src = img.dataset.thumb;
                    img.removeAttribute('data-thumb');
                };
                const thumbImgs = listEl.querySelectorAll('img[data-thumb]');
                if ('IntersectionObserver' in window) {
                    const thumbIO = new IntersectionObserver(entries => {
                        entries.forEach(en => {
                            if (!en.isIntersecting) return;
                            thumbIO.unobserve(en.target);
                            loadThumb(en.target);
                        });
                    }, { root: listEl, rootMargin: '120px 0px', threshold: 0.01 });
                    thumbImgs.forEach(img => thumbIO.observe(img));
                } else {
                    thumbImgs.forEach(loadThumb);
                }
                if (video) {
                    video.addEventListener('ended', () => {
                        if (_vpPlayMode === 'loop') return;
                        // 当前索引必须动态取：切换视频是原位换源，不会重建列表，
                        // 闭包里的 curIdx 会永远停在打开时的位置，导致连播一次后就卡住
                        const playingEl = body.querySelector('.vp-item.playing');
                        const playingPath = playingEl ? playingEl.dataset.path : '';
                        let cur = vids.findIndex(v => dir + '/' + v.name === playingPath);
                        if (cur < 0) cur = vids.findIndex(v => dir + '/' + v.name === _vpCurrentVideo);
                        if (cur < 0) cur = curIdx;
                        let nextIdx;
                        if (_vpPlayMode === 'shuffle') {
                            if (vids.length <= 1) {
                                video.currentTime = 0;
                                video.play().catch(() => {});
                                return;
                            }
                            do { nextIdx = Math.floor(Math.random() * vids.length); } while (nextIdx === cur);
                        } else {
                            nextIdx = cur + 1;
                            if (nextIdx >= vids.length) nextIdx = 0;   // 末尾回到第一个，收起时也能自动连播
                        }
                        const nextPath = dir + '/' + vids[nextIdx].name;
                        if (nextPath === _vpCurrentVideo) {   // 列表只有一个视频：原地重播
                            video.currentTime = 0;
                            video.play().catch(() => {});
                            return;
                        }
                        _switchVideoInPlace(body, nextPath);
                    });
                }
                // 让正在播放的条目滚动到可视区
                const cur = listEl.querySelector('.vp-item.playing');
                if (cur) cur.scrollIntoView({ block: 'nearest' });
            };

            if (dir === currentPath && Array.isArray(fileItems) && fileItems.length) {
                apply(fileItems);
            } else {
                fetch(`/api/files?path=${encodeURIComponent(dir)}`)
                    .then(r => r.json())
                    .then(d => apply(d.items || []))
                    .catch(() => {
                        if (listEl) listEl.innerHTML = '<div class="vp-empty"><i class="bi bi-wifi-off"></i>列表加载失败</div>';
                        if (countEl) countEl.textContent = '0';
                    });
            }
        }

        function closePreview() {
            _closeMenus();
            _previewQueue = null;   // 关闭预览后清除搜索队列，恢复按目录顺序
            if (_videoPreviewUnbind) {
                try { _videoPreviewUnbind(); } catch (err) { /* ignore */ }
                _videoPreviewUnbind = null;
            }
            _zipViewerStack.length = 0;   // 清空压缩包查看器返回栈
            const container = document.getElementById('previewContainer');
            container.innerHTML = '';
            _detachPreviewCapsuleMedia();
            _previewCollapsedBtn = null;
        }

        // 关闭预览的二次确认：取消 / 收起（右下角胶囊，播放继续） / 彻底关闭
        // 处于画中画播放时不再提供「彻底关闭」：removing video 会让画中画窗口一并消失
        async function _confirmClosePreview() {
            const pipOn = !!document.pictureInPictureElement;
            const actions = [
                { value: 'collapse', text: '收起', cls: 'btn-ok', icon: 'bi-arrows-angle-contract' },
            ];
            if (!pipOn) {
                actions.push({ value: 'close', text: '彻底关闭', cls: 'btn-confirm', icon: 'bi-x-lg' });
            }
            const result = await showChoiceModal({
                title: '<i class="bi bi-x-square"></i> 关闭预览',
                message: pipOn
                    ? '当前正在画中画播放，请选择关闭方式：<br>· <strong>收起</strong>：隐藏预览窗口，画中画继续播放<br>（如需彻底关闭，请先退出画中画）'
                    : '请选择关闭方式：<br>· <strong>收起</strong>：缩小为右下角悬浮胶囊，播放继续进行，点击胶囊即可展开<br>· <strong>彻底关闭</strong>：停止播放并关闭预览窗口',
                actions,
            });
            if (result === 'collapse') _collapsePreview();
            else if (result === 'close') closePreview();
        }

        // 收起预览：隐藏弹窗（视频/音频继续播放），右下角显示迷你播放胶囊
        let _previewCollapsedMedia = null;      // 胶囊当前控制的 video/audio
        let _previewCollapsedCleanup = null;    // 解绑媒体监听
        let _previewCapsuleObserver = null;     // 监听预览歌词区变化（歌词异步加载）

        function _pccFmt(sec) {
            sec = Math.max(0, Math.floor(sec || 0));
            const h = Math.floor(sec / 3600);
            const m = Math.floor((sec % 3600) / 60);
            const s = sec % 60;
            return (h ? h + ':' + String(m).padStart(2, '0') : String(m)) + ':' + String(s).padStart(2, '0');
        }

        function _collapsePreview() {
            const container = document.getElementById('previewContainer');
            const overlay = container.querySelector('.preview-overlay');
            if (!overlay) return;
            overlay.style.display = 'none';

            let btn = _previewCollapsedBtn;
            if (!btn || !document.body.contains(btn)) {
                btn = document.createElement('div');
                btn.className = 'preview-collapsed';
                btn.title = '点击展开预览';
                btn.innerHTML = `
                    <div class="pcc-music">
                        <div class="pcc-cover-wrap">
                            <i class="bi bi-vinyl-fill pcc-cover-fallback"></i>
                            <img class="pcc-cover" alt="" style="display:none">
                        </div>
                        <div class="pcc-lyrics"><div class="pcc-lyrics-inner"></div></div>
                    </div>
                    <div class="pcc-row">
                        <button class="pcc-btn pcc-play" title="播放 / 暂停"><i class="bi bi-pause-fill"></i></button>
                        <span class="preview-collapsed-name"></span>
                        <button class="pcc-btn pcc-next" title="播放下一个"><i class="bi bi-skip-end-fill"></i></button>
                        <button class="pcc-btn pcc-expand" title="展开预览"><i class="bi bi-arrows-angle-expand"></i></button>
                    </div>
                    <div class="pcc-progress" title="点击跳转进度">
                        <div class="pcc-track"><div class="pcc-played"></div></div>
                    </div>
                    <div class="pcc-time"><span class="pcc-cur">00:00</span><span class="pcc-dur">00:00</span></div>`;
                btn.addEventListener('click', _expandPreview);
                // 播放 / 暂停
                btn.querySelector('.pcc-play').addEventListener('click', (e) => {
                    e.stopPropagation();
                    const m = _previewCollapsedMedia;
                    if (!m) return;
                    if (m.paused) m.play().catch(() => {}); else m.pause();
                });
                // 下一个
                btn.querySelector('.pcc-next').addEventListener('click', (e) => {
                    e.stopPropagation();
                    _playNextInPreview();
                });
                // 进度条点击跳转
                btn.querySelector('.pcc-progress').addEventListener('click', (e) => {
                    e.stopPropagation();
                    const m = _previewCollapsedMedia;
                    if (!m || !m.duration) return;
                    const r = e.currentTarget.getBoundingClientRect();
                    const ratio = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
                    m.currentTime = ratio * m.duration;
                    _syncPreviewCapsule();
                });
                container.appendChild(btn);
                _previewCollapsedBtn = btn;
            }

            // 绑定当前媒体（视频/音频）的状态同步
            _detachPreviewCapsuleMedia();
            const media = overlay.querySelector('video, audio');
            _previewCollapsedMedia = media;
            btn.classList.toggle('no-media', !media);
            btn.classList.toggle('music', !!media && media.tagName === 'AUDIO');
            if (media) {
                const sync = () => _syncPreviewCapsule();
                media.addEventListener('timeupdate', sync);
                media.addEventListener('progress', sync);
                media.addEventListener('durationchange', sync);
                media.addEventListener('loadedmetadata', sync);
                media.addEventListener('play', sync);
                media.addEventListener('pause', sync);
                _previewCollapsedCleanup = () => {
                    media.removeEventListener('timeupdate', sync);
                    media.removeEventListener('progress', sync);
                    media.removeEventListener('durationchange', sync);
                    media.removeEventListener('loadedmetadata', sync);
                    media.removeEventListener('play', sync);
                    media.removeEventListener('pause', sync);
                };
            }
            // 歌词是异步加载的：监听预览歌词区变化，暂停状态下也能同步到胶囊
            if (media && media.tagName === 'AUDIO' && typeof MutationObserver !== 'undefined') {
                const lyrBox = overlay.querySelector('.music-lyrics-inner');
                if (lyrBox) {
                    const mo = new MutationObserver(() => _syncPreviewCapsule());
                    mo.observe(lyrBox, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
                    _previewCapsuleObserver = mo;
                }
            }
            // 图片查看器可切换图片：跟进 .img-view 的 src，让迷你窗画面同步
            const imgViewEl = overlay.querySelector('.img-view');
            if (imgViewEl && typeof MutationObserver !== 'undefined') {
                const mo = new MutationObserver(() => _syncMiniImage(container, overlay, imgViewEl));
                mo.observe(imgViewEl, { attributes: true, attributeFilter: ['src'] });
                _previewCapsuleObserver = mo;
            }

            // 视频/图片：额外提供右下角迷你画面窗
            _syncMiniMediaWindow(container, overlay, media);

            btn.style.display = 'block';
            _syncPreviewCapsule();
        }

        // 收起时的迷你画面窗：视频搬移 <video>（同文档移动不中断播放）；图片显示缩小版画面
        function _syncMiniMediaWindow(container, overlay, media) {
            const isVideo = !!media && media.tagName === 'VIDEO';
            const imgView = overlay.querySelector('.img-view');
            if (!isVideo && !imgView) {
                _restoreMiniVideoWindow(container);
                return;
            }
            let mini = container.querySelector('.preview-mini-video');
            if (!mini) {
                mini = document.createElement('div');
                mini.className = 'preview-mini-video';
                mini.title = '点击展开预览';
                mini.innerHTML = '<button class="pmv-toggle" title="隐藏画面"><i class="bi bi-eye-slash"></i></button>'
                    + '<img class="pmv-image" alt="" style="display:none">';
                // 捕获阶段拦截：否则点击画面会先命中 video 自身的「点击=播放/暂停」，展开的同时被暂停
                mini.addEventListener('click', (e) => {
                    if (e.target.closest('.pmv-toggle')) return;   // 画面窗按钮交给它自己处理
                    e.stopPropagation();
                    _expandPreview();
                }, true);
                mini.addEventListener('dblclick', (e) => e.stopPropagation(), true);   // 避免触发画面双击全屏
                // 画面窗自身的收起/展开（只折叠画面，与「展开大播放器」区分开）
                mini.querySelector('.pmv-toggle').addEventListener('click', (e) => {
                    e.stopPropagation();
                    const collapsed = mini.classList.toggle('collapsed');
                    const toggle = mini.querySelector('.pmv-toggle');
                    toggle.title = collapsed ? '显示画面' : '隐藏画面';
                    toggle.querySelector('i').className = collapsed ? 'bi bi-eye' : 'bi bi-eye-slash';
                });
                container.appendChild(mini);
            }
            if (isVideo) {
                mini.classList.remove('mini-image');
                const imgEl = mini.querySelector('.pmv-image');
                if (imgEl) imgEl.style.display = 'none';
                if (media.parentNode !== mini) {
                    // 首次搬移时记住原位，展开时按原位放回
                    if (!media._homeParent) {
                        media._homeParent = media.parentNode;
                        media._homeNext = media.nextSibling;
                    }
                    const wasPaused = media.paused;
                    mini.appendChild(media);
                    if (!wasPaused) media.play().catch(() => {});
                }
            } else {
                mini.classList.add('mini-image');
                _syncMiniImage(container, overlay, imgView);
            }
            mini.style.display = 'block';
        }

        // 图片：迷你窗里的 <img> 跟随查看器当前图片的 src（同一 URL，浏览器缓存直接命中）
        function _syncMiniImage(container, overlay, imgView) {
            const img = container.querySelector('.preview-mini-video .pmv-image');
            const srcEl = imgView || overlay.querySelector('.img-view');
            if (!img || !srcEl) return;
            const src = srcEl.getAttribute('src') || '';
            if (src && img.dataset.src !== src) {
                img.dataset.src = src;
                img.src = src;
            }
            img.style.display = '';
        }

        // 把 video 放回播放舞台，并移除迷你窗
        function _restoreMiniVideoWindow(container) {
            const mini = container.querySelector('.preview-mini-video');
            if (!mini) return;
            const video = mini.querySelector('video');
            if (!video) { mini.remove(); return; }
            const wasPaused = video.paused;
            const home = video._homeParent;
            if (home && home.isConnected) {
                try { home.insertBefore(video, video._homeNext); } catch (err) { /* ignore */ }
            }
            if (video.parentNode === mini) {
                // 原位不可用：退回到舞台末尾，避免随迷你窗一起被删除
                const stage = container.querySelector('.video-stage');
                if (stage) stage.appendChild(video);
            }
            if (video.parentNode === mini) return;   // 仍移不出去：保留迷你窗
            if (!wasPaused) video.play().catch(() => {});
            video._homeParent = null;
            video._homeNext = null;
            mini.remove();
        }

        function _detachPreviewCapsuleMedia() {
            if (_previewCapsuleObserver) {
                try { _previewCapsuleObserver.disconnect(); } catch (err) { /* ignore */ }
                _previewCapsuleObserver = null;
            }
            if (_previewCollapsedCleanup) {
                try { _previewCollapsedCleanup(); } catch (err) { /* ignore */ }
                _previewCollapsedCleanup = null;
            }
            _previewCollapsedMedia = null;
        }

        // 同步胶囊上的播放状态 / 进度 / 时间 / 文件名
        function _syncPreviewCapsule() {
            const btn = _previewCollapsedBtn;
            const container = document.getElementById('previewContainer');
            if (!btn) return;
            const m = _previewCollapsedMedia;
            const nameEl = btn.querySelector('.preview-collapsed-name');
            if (nameEl) {
                const titleSpan = container.querySelector('.preview-title span:last-child');
                // 视频以当前播放路径为准（切换下一个后标题可能未同步）
                const fromVideo = (m && m.tagName === 'VIDEO' && _vpCurrentVideo) ? _vpCurrentVideo.split('/').pop() : '';
                nameEl.textContent = fromVideo || (titleSpan && titleSpan.textContent.trim()) || '预览';
            }
            if (!m) return;
            const playIcon = btn.querySelector('.pcc-play i');
            if (playIcon) playIcon.className = m.paused ? 'bi bi-play-fill' : 'bi bi-pause-fill';
            const d = m.duration || 0;
            const c = m.currentTime || 0;
            const played = btn.querySelector('.pcc-played');
            if (played) played.style.width = d ? Math.min(100, c / d * 100) + '%' : '0%';
            const curEl = btn.querySelector('.pcc-cur');
            const durEl = btn.querySelector('.pcc-dur');
            if (curEl) curEl.textContent = _pccFmt(c);
            if (durEl) durEl.textContent = _pccFmt(d);
            // 音乐：同步旋转封面 + 滚动歌词
            if (m.tagName === 'AUDIO') _syncCapsuleMusic(btn, container, m);
        }

        // 音乐收起时：封面旋转（播放中才转）+ 跟随当前句滚动的歌词
        function _syncCapsuleMusic(btn, container, audio) {
            const wrap = btn.querySelector('.pcc-cover-wrap');
            const img = btn.querySelector('.pcc-cover');
            const fallback = btn.querySelector('.pcc-cover-fallback');
            const srcImg = container.querySelector('.music-cover-img');
            const src = (srcImg && srcImg.style.display !== 'none') ? srcImg.getAttribute('src') : '';
            if (img) {
                if (src) {
                    if (img.dataset.src !== src) {
                        img.dataset.src = src;
                        img.src = src;
                        img.onerror = () => { img.style.display = 'none'; if (fallback) fallback.style.display = ''; };
                    }
                    img.style.display = '';
                    if (fallback) fallback.style.display = 'none';
                } else {
                    img.style.display = 'none';
                    if (fallback) fallback.style.display = '';
                }
            }
            if (wrap) wrap.classList.toggle('playing', !audio.paused);

            const inner = btn.querySelector('.pcc-lyrics-inner');
            if (!inner) return;
            const srcLines = container.querySelectorAll('.music-lyrics .lyric-line');
            if (!srcLines.length) {
                if (inner.dataset.count !== '0') {
                    inner.dataset.count = '0';
                    inner.innerHTML = '<div class="pcc-lyric-line active">♪ 暂无歌词</div>';
                    inner.style.transform = 'translateY(0)';
                }
                return;
            }
            if (inner.dataset.count !== String(srcLines.length)) {
                inner.innerHTML = Array.from(srcLines)
                    .map(el => `<div class="pcc-lyric-line">${_escapeHtml(el.textContent)}</div>`).join('');
                inner.dataset.count = String(srcLines.length);
            }
            let idx = 0;
            srcLines.forEach((el, i) => { if (el.classList.contains('active')) idx = i; });
            const lines = inner.children;
            for (let i = 0; i < lines.length; i++) lines[i].classList.toggle('active', i === idx);
            const lineH = lines[0] ? lines[0].offsetHeight : 22;
            const viewH = inner.parentElement ? inner.parentElement.clientHeight : 44;
            const offset = idx * lineH + lineH / 2 - viewH / 2;
            inner.style.transform = `translateY(${-Math.max(0, offset)}px)`;
        }

        // 收起状态下播放下一个：按播放列表顺序，末位回到第一个
        function _playNextInPreview() {
            const container = document.getElementById('previewContainer');
            if (!container) return;
            const body = container.querySelector('.preview-body');
            if (!body) return;
            // 优先按外部队列（搜索结果）切换到下一个可播放视频
            if (_previewQueue) {
                const cur = _previewQueue.current;
                const paths = _previewQueue.paths;
                let start = paths.indexOf(cur);
                if (start < 0) start = paths.findIndex(p => p === _vpCurrentVideo);
                for (let i = start + 1; i < paths.length; i++) {
                    if (_VIDEO_EXTS.has(String(paths[i]).split('.').pop().toLowerCase())) {
                        _previewQueue.current = paths[i];
                        _switchVideoInPlace(body, paths[i]);
                        return;
                    }
                }
                // 已到队尾：回到第一个可播放视频
                for (let i = 0; i < paths.length; i++) {
                    if (_VIDEO_EXTS.has(String(paths[i]).split('.').pop().toLowerCase())) {
                        _previewQueue.current = paths[i];
                        _switchVideoInPlace(body, paths[i]);
                        return;
                    }
                }
                return;
            }
            const items = container.querySelectorAll('.vp-item');
            if (!items.length) return;
            let idx = -1;
            items.forEach((el, i) => { if (el.classList.contains('playing')) idx = i; });
            const next = items[(idx + 1) % items.length];
            if (next && next.dataset.path) _switchVideoInPlace(body, next.dataset.path);
        }

        // 展开预览：恢复弹窗并移除悬浮胶囊
        function _expandPreview() {
            const container = document.getElementById('previewContainer');
            const overlay = container.querySelector('.preview-overlay');
            if (overlay) overlay.style.display = 'flex';
            _restoreMiniVideoWindow(container);
            _detachPreviewCapsuleMedia();
            if (_previewCollapsedBtn) {
                _previewCollapsedBtn.remove();
                _previewCollapsedBtn = null;
            }
        }
