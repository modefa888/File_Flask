        // ========== 图标视图：悬浮预览（大图） ==========
        const _hoverPreview = document.createElement('div');
        _hoverPreview.className = 'icon-hover-preview';
        _hoverPreview.innerHTML = `
        <div class="ihp-stage">
            <img class="ihp-img" alt="" />
        </div>
        <span class="ihp-dur" style="display:none"></span>
        <div class="ihp-meta">
            <div class="ihp-name"></div>
            <div class="ihp-info"><span class="ihp-size"></span><span class="ihp-date"></span></div>
        </div>`;
        document.body.appendChild(_hoverPreview);
        let _hoverHideTimer = null;
        let _hoverShowTimer = null;
        let _hoverHideDelay = 120; // ms：移开后尽快收起，避免遮挡邻近卡片的操作按钮
        let _hoverShowDelay = 320; // ms：停留片刻再弹出，鼠标划过时不再瞬间盖住别的卡片

        function _showHoverPreview(card, path, name, sizeStr, mtime) {
            clearTimeout(_hoverHideTimer);
            // 框选拖动经过卡片时不弹预览（见 51_框选多选）
            if (document.body.classList.contains('fm-marquee-hold')) return;
            // 无路径（非图片/视频文件）不请求缩略图，避免产生 /api/thumbnail?path= 的无效请求
            if (!path) return;
            // 若缩略图已缓存，立即显示
            const dataUrl = _thumbnailCache[path];
            const img = _hoverPreview.querySelector('.ihp-img');
            const stage = _hoverPreview.querySelector('.ihp-stage');
            const nameEl = _hoverPreview.querySelector('.ihp-name');
            const sizeEl = _hoverPreview.querySelector('.ihp-size');
            const dateEl = _hoverPreview.querySelector('.ihp-date');
            _hoverPreview._path = path;
            // 内存缓存命中直接显示；否则交给浏览器 HTTP 缓存（已由服务端 ETag/强缓存处理），
            // 不再单独 fetch + FileReader，避免同一张封面被重复请求和重复解码。
            const finalSrc = dataUrl || _thumbUrl(path);
            // 竖版封面完整显示时，左右用同图模糊放大填充（虚拟背景）
            stage.style.setProperty('--cover-url', 'url("' + finalSrc + '")');
            stage.classList.remove('has-cover');
            img.onload = () => stage.classList.add('has-cover');
            img.src = finalSrc;
            nameEl.textContent = name;
            sizeEl.textContent = sizeStr || '';
            dateEl.textContent = mtime || '';
            // 视频时长角标：优先用卡片上已加载的时长，否则复用缓存/异步获取
            const durEl = _hoverPreview.querySelector('.ihp-dur');
            const srcThumb = card.querySelector('.icon-thumb[data-thumb-type="video"]');
            const cardDur = srcThumb ? srcThumb.querySelector('.thumb-duration') : null;
            if (cardDur) {
                durEl.textContent = cardDur.textContent;
                durEl.style.display = 'block';
            } else if (srcThumb && _durationCache[srcThumb.dataset.thumbPath]) {
                durEl.textContent = _durationCache[srcThumb.dataset.thumbPath];
                durEl.style.display = 'block';
            } else if (srcThumb) {
                durEl.style.display = 'none';
                const dp = srcThumb.dataset.thumbPath;
                fetch(`/api/video_duration?path=${encodeURIComponent(dp)}`)
                    .then(r => r.ok ? r.json() : null)
                    .then(d => {
                        if (d && typeof d.duration === 'number' && _hoverPreview._path === path) {
                            const txt = _fmtDur(d.duration);
                            _durationCache[dp] = txt;
                            durEl.textContent = txt;
                            durEl.style.display = 'block';
                        }
                    })
                    .catch(() => {});
            } else {
                durEl.style.display = 'none';
            }
            _positionHoverPreview(card);
            _hoverPreview.classList.add('visible');
        }

        function _hideHoverPreview() {
            clearTimeout(_hoverHideTimer);
            _hoverHideTimer = setTimeout(() => {
                _hoverPreview.classList.remove('visible');
                _hoverPreview._path = null;
            }, _hoverHideDelay);
        }

        // 立即收起（用于指针移到菜单按钮/勾选框、打开操作菜单、页面滚动等场景）
        function _hideHoverPreviewNow() {
            clearTimeout(_hoverShowTimer);
            _hoverShowTimer = null;
            clearTimeout(_hoverHideTimer);
            _hoverHideTimer = null;
            _hoverPreview.classList.remove('visible');
            _hoverPreview._path = null;
        }

        function _positionHoverPreview(card) {
            const rect = card.getBoundingClientRect();
            let top = rect.bottom + 8;
            let left = rect.left + rect.width / 2 - 180;
            if (left < 8) left = 8;
            if (left + 360 > window.innerWidth - 8) left = window.innerWidth - 368;
            if (top + 280 > window.innerHeight) {
                top = rect.top - 280;
                if (top < 8) top = rect.bottom + 8;
            }
            _hoverPreview.style.top = top + 'px';
            _hoverPreview.style.left = left + 'px';
        }

        // 页面滚动/缩放时隐藏悬浮预览
        window.addEventListener('scroll', () => {
            clearTimeout(_hoverShowTimer);
            _hoverShowTimer = null;
            if (_hoverPreview.classList.contains('visible')) {
                _hoverPreview.classList.remove('visible');
                _hoverPreview._path = null;
            }
        }, { passive: true });

        // 当 icon-view 渲染时，为带缩略图的卡片绑定悬浮预览
        function _bindHoverPreviews(grid) {
            const cards = grid.querySelectorAll('.icon-item[data-thumb-abs-path]');
            cards.forEach(card => {
                const absPath = card.dataset.thumbAbsPath;
                const nameEl = card.querySelector('.icon-name');
                const sizeEl = card.querySelector('.icon-size');
                const name = nameEl ? nameEl.textContent : '';
                const sizeStr = sizeEl ? sizeEl.textContent : '';
                // mtime 从 fileItems 取
                const absNorm = absPath.replace(/\\/g, '/').replace(/\/+/g, '/');
                let mtime = '';
                for (const it of fileItems) {
                    const p = currentPath ? (currentPath + '/' + it.path).replace(/\\/g, '/').replace(/\/+/g, '/') : it.path;
                    if (p === absNorm) { mtime = it.mtime || ''; break; }
                }
                if (card._boundHover) return;
                card._boundHover = true;
                card.addEventListener('mouseenter', (e) => {
                    // 指针直接落在“更多/勾选框”上时不弹预览
                    if (e.target && e.target.closest && e.target.closest('.icon-more, .icon-check')) return;
                    // 停留片刻再显示，鼠标快速划过卡片不会弹出遮挡相邻卡片
                    clearTimeout(_hoverShowTimer);
                    clearTimeout(_hoverHideTimer);
                    _hoverShowTimer = setTimeout(() => {
                        _hoverShowTimer = null;
                        if (card.matches(':hover')) _showHoverPreview(card, absPath, name, sizeStr, mtime);
                    }, _hoverShowDelay);
                });
                card.addEventListener('mouseleave', () => {
                    clearTimeout(_hoverShowTimer);
                    _hoverShowTimer = null;
                    _hideHoverPreview();
                });
                // 指针移到更多按钮 / 勾选框上时立刻收起预览，避免遮挡邻近卡片的菜单按钮
                card.addEventListener('mouseover', (e) => {
                    if (e.target && e.target.closest && e.target.closest('.icon-more, .icon-check')) {
                        _hideHoverPreviewNow();
                    }
                });
            });
        }
