        // ========== 自定义弹窗 ==========
        const _toastIcons = { success: '✅', danger: '❌', warning: '⚠️', info: 'ℹ️' };

        /* 记录顶部导航栏的真实高度到 CSS 变量 --fm-navbar-h：
           提示气泡据此贴在导航栏下方弹出，导航栏换行变高也不会被遮挡 */
        (function () {
            const nav = document.querySelector('nav.navbar.sticky-top');
            if (!nav) return;
            const sync = () => document.documentElement.style.setProperty(
                '--fm-navbar-h', nav.offsetHeight + 'px');
            sync();
            window.addEventListener('resize', sync);
            // 导航栏高度变化（窗口缩放换行、徽章内容变化）时同步更新
            if (window.ResizeObserver) {
                try { new ResizeObserver(sync).observe(nav); } catch (e) { }
            }
        })();

        function showToast(title, message, type = 'info') {
            const container = document.getElementById('customToastContainer');
            const icon = _toastIcons[type] || _toastIcons.info;
            const toast = document.createElement('div');
            toast.className = `custom-toast ${type}`;
            toast.innerHTML = `
            <span class="toast-icon">${icon}</span>
            <div class="toast-content">
                <strong>${title}</strong>
                <div class="toast-message">${message.replace(/\n/g, '<br>')}</div>
            </div>
        `;
            container.appendChild(toast);
            setTimeout(() => {
                toast.style.opacity = '0';
                toast.style.transform = 'translateY(-8px)';
                toast.style.transition = 'all 0.25s ease';
                setTimeout(() => toast.remove(), 250);
            }, 3000);
        }

        function showConfirm(message, okText) {
            return new Promise((resolve) => {
                const container = document.getElementById('customModalContainer');
                const overlay = document.createElement('div');
                overlay.className = 'custom-modal-overlay';
                overlay.innerHTML = `
                <div class="custom-modal">
                    <div class="modal-title">⚠️ 确认操作</div>
                    <div class="modal-body">${message}</div>
                    <div class="modal-footer">
                        <button class="btn btn-cancel" data-result="false">取消</button>
                        <button class="btn btn-confirm" data-result="true">${okText || '确认删除'}</button>
                    </div>
                </div>
            `;
                container.appendChild(overlay);
                const onKey = (e) => { if (e.key === 'Escape') done(false); };
                const done = (result) => {
                    // 所有关闭路径（按钮 / 遮罩 / Esc）统一解绑 keydown，
                    // 否则每次点「确认/取消」都会在 document 上遗留一个监听器。
                    document.removeEventListener('keydown', onKey);
                    if (document.body.contains(overlay)) overlay.remove();
                    resolve(result);
                };
                overlay.querySelectorAll('[data-result]').forEach(btn => {
                    btn.addEventListener('click', () => {
                        done(btn.dataset.result === 'true');
                    });
                });
                overlay.addEventListener('click', (e) => {
                    if (e.target === overlay) { done(false); }
                });
                document.addEventListener('keydown', onKey);
            });
        }

        /**
         * 多选确认框：在「取消」之外提供多个操作按钮。
         * @param {Object} opts
         * @param {string} opts.title    标题（可含 HTML）
         * @param {string} opts.message  正文（可含 HTML，注意 modal-body 为 pre-wrap，避免缩进换行）
         * @param {Array}  opts.actions  [{ value, text, cls, icon }]，cls 默认 btn-ok
         * @returns {Promise<string>} 'cancel' 或某个 action.value
         */
        function showChoiceModal(opts) {
            const o = opts || {};
            return new Promise((resolve) => {
                const container = document.getElementById('customModalContainer');
                if (!container) { resolve('cancel'); return; }
                const actions = o.actions || [];
                const btns = actions.map(a =>
                    `<button class="btn ${a.cls || 'btn-ok'}" data-result="${a.value}">${a.icon ? `<i class="bi ${a.icon}"></i> ` : ''}${a.text}</button>`
                ).join('');
                const overlay = document.createElement('div');
                overlay.className = 'custom-modal-overlay';
                overlay.innerHTML = `
                <div class="custom-modal">
                    <div class="modal-title">${o.title || '请选择操作'}</div>
                    <div class="modal-body">${o.message || ''}</div>
                    <div class="modal-footer">
                        <button class="btn btn-cancel" data-result="cancel">${o.cancelText || '取消'}</button>
                        ${btns}
                    </div>
                </div>`;
                const onKey = (e) => { if (e.key === 'Escape') done('cancel'); };
                const done = (result) => {
                    document.removeEventListener('keydown', onKey);
                    if (document.body.contains(overlay)) overlay.remove();
                    resolve(result);
                };
                container.appendChild(overlay);
                overlay.querySelectorAll('[data-result]').forEach(btn => {
                    btn.addEventListener('click', () => done(btn.dataset.result));
                });
                overlay.addEventListener('click', (e) => { if (e.target === overlay) done('cancel'); });
                document.addEventListener('keydown', onKey);
            });
        }
