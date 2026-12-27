        // ========== 顶部工具栏图标按钮：按住拖动排序（顺序本地保存，可恢复默认） ==========
        (function initNavbarIconSort() {
            const STORE_KEY = 'fm_navbar_icon_order_v1';
            const DEFAULT_ORDER = ['fav', 'vault', 'media', 'playhist', 'share', 'upload', 'dup', 'dcmp', 'ver', 'delhist', 'refresh', 'workbuddy'];
            const THRESHOLD = 5;   // 移动超过 5px 才算拖动，原地点按仍然是按钮点击

            function _buttons() {
                return Array.from(document.querySelectorAll('.navbar .tb-sort-btn'));
            }

            function _currentKeys() {
                return _buttons().map(b => b.dataset.tbKey);
            }

            // 按给定 key 顺序重排；未知/新增按钮放在已排好的按钮后面（账户菜单保持在最右）
            function _applyOrder(order) {
                const btns = _buttons();
                if (!btns.length) return;
                const map = {};
                btns.forEach(b => { map[b.dataset.tbKey] = b; });
                const keys = [];
                (order || []).forEach(k => {
                    if (map[k] && keys.indexOf(k) === -1) keys.push(k);
                });
                btns.forEach(b => {
                    if (keys.indexOf(b.dataset.tbKey) === -1) keys.push(b.dataset.tbKey);
                });
                const parent = btns[0].parentNode;
                const anchor = document.getElementById('userMenuWrap');
                const ref = (anchor && anchor.parentNode === parent) ? anchor : null;
                keys.forEach(k => {
                    const el = map[k];
                    if (!el) return;
                    if (ref) parent.insertBefore(el, ref);
                    else parent.appendChild(el);
                });
            }

            function _loadOrder() {
                try {
                    const raw = JSON.parse(localStorage.getItem(STORE_KEY) || 'null');
                    return Array.isArray(raw) ? raw : null;
                } catch (err) {
                    return null;
                }
            }

            function _saveOrder() {
                try { localStorage.setItem(STORE_KEY, JSON.stringify(_currentKeys())); }
                catch (err) { /* 隐私模式等忽略 */ }
            }

            let drag = null;

            function _onPointerMove(e) {
                if (!drag || (drag.pointerId != null && e.pointerId !== drag.pointerId)) return;
                const dx = e.clientX - drag.startX;
                const dy = e.clientY - drag.startY;
                if (!drag.moved) {
                    if (Math.abs(dx) < THRESHOLD && Math.abs(dy) < THRESHOLD) return;
                    drag.moved = true;
                    drag.btn.classList.add('tb-sort-dragging');
                    document.body.classList.add('tb-sort-active');
                }
                e.preventDefault();
                // 找离指针最近的兄弟按钮，根据指针在其左/右半区决定插入位置
                const others = _buttons().filter(b => b !== drag.btn);
                let best = null, bestDist = Infinity;
                others.forEach(b => {
                    const r = b.getBoundingClientRect();
                    const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                    const d = Math.abs(e.clientX - cx) + Math.abs(e.clientY - cy) * 1.6;
                    if (d < bestDist) { bestDist = d; best = { b, cx }; }
                });
                if (!best || bestDist > 140) return;
                const before = e.clientX < best.cx;
                if (before && best.b.previousElementSibling === drag.btn) return;
                if (!before && best.b.nextElementSibling === drag.btn) return;
                const refNode = before ? best.b : best.b.nextSibling;
                if (refNode === drag.btn) return;
                best.b.parentNode.insertBefore(drag.btn, refNode);
            }

            function _onPointerUp() {
                if (!drag) return;
                document.removeEventListener('pointermove', _onPointerMove, true);
                document.removeEventListener('pointerup', _onPointerUp, true);
                document.removeEventListener('pointercancel', _onPointerUp, true);
                const btn = drag.btn;
                const moved = drag.moved;
                drag = null;
                btn.classList.remove('tb-sort-dragging');
                document.body.classList.remove('tb-sort-active');
                if (moved) {
                    _saveOrder();
                    // 拖动松手后紧接着会触发一次 click，拦截掉避免误开面板
                    const kill = (ev) => { ev.stopPropagation(); ev.preventDefault(); };
                    document.addEventListener('click', kill, true);
                    setTimeout(() => document.removeEventListener('click', kill, true), 60);
                }
            }

            function _onPointerDown(e) {
                if (e.pointerType === 'mouse' && e.button !== 0) return;
                const btn = e.currentTarget;
                drag = { btn, startX: e.clientX, startY: e.clientY, moved: false, pointerId: e.pointerId };
                document.addEventListener('pointermove', _onPointerMove, true);
                document.addEventListener('pointerup', _onPointerUp, true);
                document.addEventListener('pointercancel', _onPointerUp, true);
            }

            function _init() {
                _buttons().forEach(btn => {
                    btn.setAttribute('draggable', 'false');
                    if (btn.title && btn.title.indexOf('拖动') === -1) btn.title = btn.title + '（可拖动排序）';
                    btn.addEventListener('pointerdown', _onPointerDown);
                });
                window.addEventListener('blur', _onPointerUp);
                const saved = _loadOrder();
                if (saved && saved.length) _applyOrder(saved);

                const resetBtn = document.getElementById('userResetSortBtn');
                if (resetBtn) {
                    resetBtn.addEventListener('click', () => {
                        try { localStorage.removeItem(STORE_KEY); } catch (err) { /* ignore */ }
                        _applyOrder(DEFAULT_ORDER);
                        const wrap = document.getElementById('userMenuWrap');
                        const menu = document.getElementById('userMenuPop');
                        const mainBtn = document.getElementById('userMenuBtn');
                        if (menu) menu.hidden = true;
                        if (wrap) wrap.classList.remove('open');
                        if (mainBtn) mainBtn.setAttribute('aria-expanded', 'false');
                        if (typeof showToast === 'function') showToast('成功', '已恢复默认图标顺序', 'success');
                    });
                }
            }

            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', _init);
            } else {
                _init();
            }
        })();
