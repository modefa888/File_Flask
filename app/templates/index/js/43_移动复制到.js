        // ========== 移动/复制到（文件与文件夹通用） ==========
        function showMoveCopyDialog(absPath, mode, isDir) {
            const isMove = mode === 'move';
            const title = isMove ? '移动到' : '复制到';
            const name = absPath.split('/').pop();
            const srcNorm = String(absPath).replace(/[\\/]+$/, '');
            const lastSlash = Math.max(absPath.lastIndexOf('/'), absPath.lastIndexOf('\\'));
            const srcParent = lastSlash > 0 ? absPath.substring(0, lastSlash) : '';
            const overlay = document.createElement('div');
            overlay.className = 'custom-modal-overlay';
            overlay.innerHTML = `
            <div class="mv-modal">
                <div class="mv-title"><i class="bi ${isMove ? 'bi-arrow-right' : 'bi-plus-square'}"></i> ${title}${isDir ? '文件夹' : ''}</div>
                <div class="mv-info">正在${title}: <code>${name}</code>${isDir ? ' <span class="text-muted">（含全部子目录）</span>' : ''}</div>
                <div class="mv-path-input">
                    <input type="text" id="mvDestInput" placeholder="目标目录绝对路径，如 /home/user/Downloads" />
                    <button class="btn btn-go" id="mvBrowseBtn">当前目录</button>
                </div>
                <div class="mv-preview" id="mvPreview" style="display:none;"></div>
                <div class="mv-footer">
                    <button class="btn btn-cancel" id="mvCancel">取消</button>
                    <button class="btn btn-ok" id="mvOk" disabled>${isMove ? '移动' : '复制'}</button>
                </div>
            </div>
        `;
            document.body.appendChild(overlay);

            const input = overlay.querySelector('#mvDestInput');
            const preview = overlay.querySelector('#mvPreview');
            const okBtn = overlay.querySelector('#mvOk');

            // 目标目录合法性校验：不能原地移动，也不能把文件夹放进自身/子目录
            function _destError(destDir) {
                const d = destDir.replace(/[\\/]+$/, '');
                if (!d) return '请输入目标目录绝对路径';
                if (srcParent && d === srcParent.replace(/[\\/]+$/, '')) {
                    return '目标目录与源目录相同，请选择其他目录';
                }
                if (isDir && (d === srcNorm || d.indexOf(srcNorm + '/') === 0 || d.indexOf(srcNorm + '\\') === 0)) {
                    return `不能把文件夹${isMove ? '移动' : '复制'}到自身或其子目录中`;
                }
                return '';
            }

            input.addEventListener('input', () => {
                const val = input.value.trim();
                const err = val ? _destError(val) : '';
                if (err) {
                    preview.textContent = err;
                    preview.style.display = '';
                    okBtn.disabled = true;
                } else if (val) {
                    const d = val.replace(/[\\/]+$/, '');
                    preview.textContent = `目标路径: ${d}/${name}`;
                    preview.style.display = '';
                    okBtn.disabled = false;
                } else {
                    preview.style.display = 'none';
                    okBtn.disabled = true;
                }
            });

            // 填入当前浏览目录（避免误跳转，也避免异步加载导致的路径不同步）
            overlay.querySelector('#mvBrowseBtn').addEventListener('click', () => {
                input.value = currentPath || '';
                input.dispatchEvent(new Event('input'));
            });

            okBtn.addEventListener('click', () => {
                const destDir = input.value.trim().replace(/[\\/]+$/, '');
                const err = _destError(destDir);
                if (err) { showToast('提示', err, 'warning'); return; }
                overlay.remove();

                // 文件夹可能很大：走后台任务，带进度弹窗、可暂停/停止，避免同步请求超时
                if (isDir && typeof _bgStart === 'function') {
                    _bgStart(isMove ? 'mv' : 'cp', isMove ? '/api/move/start' : '/api/copy/start',
                        { paths: [absPath], dest_dir: destDir }, {
                        title: (isMove ? '正在移动文件夹：' : '正在复制文件夹：') + name,
                        legacy: () => _legacyMoveCopy(isMove, [absPath], destDir),
                        onDone: (ok, d) => {
                            if (ok) {
                                showToast('成功', `已${isMove ? '移动' : '复制'}到 ${destDir}`, 'success');
                                loadFiles(currentPath);
                            }
                        }
                    });
                    return;
                }

                fetch(`/api/${isMove ? 'move' : 'copy'}`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ path: absPath, dest_dir: destDir })
                }).then(r => r.json()).then(data => {
                    if (data.error) { showToast('错误', data.error, 'danger'); return; }
                    showToast('成功', `已${isMove ? '移动' : '复制'}到 ${destDir}`, 'success');
                    loadFiles(currentPath);
                }).catch(e => { showToast('错误', e.message, 'danger'); });
            });

            overlay.querySelector('#mvCancel').addEventListener('click', () => overlay.remove());
            overlay.addEventListener('click', (e) => { if (e.target === overlay) overlay.remove(); });
        }
