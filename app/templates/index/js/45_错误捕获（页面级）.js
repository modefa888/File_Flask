        // ========== 错误捕获（页面级） ==========
        (function () {
            const MAX_BANNERS = 5;      // 横幅上限，防止常驻定时器里的错误不断堆叠 DOM
            const _seen = Object.create(null);   // 按「消息+位置」去重，同一错误只显示一次
            function showErrorBanner(text) {
                if (_seen[text]) return;
                _seen[text] = true;
                const box = document.getElementById('_jsErrBox');
                if (!box) return;
                while (box.children.length >= MAX_BANNERS) box.removeChild(box.firstChild);
                const errDiv = document.createElement('div');
                errDiv.style.cssText = 'padding:6px 16px;border-bottom:1px solid rgba(255,255,255,.3);';
                errDiv.textContent = text;
                box.appendChild(errDiv);
                setTimeout(function () { if (errDiv.parentNode) errDiv.parentNode.removeChild(errDiv); }, 8000);
            }
            window.addEventListener('error', (e) => {
                // 忽略良性告警：pdf.js 等第三方组件触发的 ResizeObserver 循环通知，不影响功能
                const msg = e.message || '';
                if (msg.indexOf('ResizeObserver loop') !== -1) {
                    console.warn('[忽略良性告警]', msg);
                    return;
                }
                const text = 'JS 错误: ' + (e.message || '未知错误') + ' (' + (e.filename || '') + ':' + (e.lineno || '') + ')';
                let box = document.getElementById('_jsErrBox');
                if (!box) {
                    box = document.createElement('div');
                    box.id = '_jsErrBox';
                    box.style.cssText = 'position:fixed;top:0;left:0;right:0;background:#dc2626;color:white;font-size:0.85rem;z-index:99999;text-align:center;';
                    (document.body || document.documentElement).appendChild(box);
                }
                showErrorBanner(text);
                console.error('JS Error:', e.message, e.filename + ':' + e.lineno);
            });
        })();

        function initLiveClock() {
            const dateEl = document.getElementById('liveClockDate');
            const timeEl = document.getElementById('liveClockTime');
            if (!dateEl || !timeEl) return;
            function tick() {
                const now = new Date();
                const pad = (n) => String(n).padStart(2, '0');
                dateEl.textContent = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
                timeEl.textContent = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
            }
            tick();
            setInterval(tick, 1000);
        }

        // 立即执行初始化（不依赖 window.onload，也不等 Bootstrap）
        try {
            initEvents();
        } catch (e) {
            console.error('[initEvents]', e);
        }
        try {
            initApp();
        } catch (e) {
            console.error('[initApp]', e);
        }
        try {
            initLiveClock();
        } catch (e) {
            console.error('[initLiveClock]', e);
        }
