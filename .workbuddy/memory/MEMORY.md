# File_Flask 项目长期备注

## 关键教训
- **前端改动必须在真实 /ide 页面验证**，隔离 harness（/tmp stub 页）不能覆盖 IDE 大 IIFE 闭包依赖：ide js 文件复用前言闭包内的 $ / esc / toast / uiModal 等，闭包里没有全局 on；harness stub 恰好定义了 on 导致 `on is not defined` 类错误长期漏测（69_TG_Bot 卡片拖拽失效即此因，2026-12-29 根治）。
- IDE 的 js/css 由 app/assets.py 按源文件 mtime+size 签名自动重建 dist bundle（含 .gz/.br），改完源码无需手动构建，浏览器刷新即可；后端改动需重启 5001。
- 5001 有单设备登录（同账号顶号前有 kick 确认页，不点确认不会踢掉用户）。测试用 Playwright 登录可注册临时账号并在 store_db 的 users 表提权 admin，用完删除，绝不点击「退出另一处并登录」。
- TG Bot 可视化编排：文件头注明须放在 16_（关闭大 IIFE）之前；新增事件绑定时每个函数各自定义局部 `const on = function(id,ev,fn){...}`（参考 tgbBindWorkbench / tgbBindSidebar / tgbBindSim）。
- 模拟窗口音视频用本地 Plyr（`app/static/vendor/plyr/`），`iconPrefix` 保持默认 `plyr`（写成 `plyr-` 会拼出 `plyr--play` 导致图标空白）；重绘消息前先 `destroy` 旧 Plyr 实例。

## 用户习惯
- 用户通过局域网 192.168.31.107:5001 访问，中文交流，反馈常配截图红框标注。
- 反复报同一问题时优先怀疑：浏览器未刷新拿到新 bundle、或后端未重启。
