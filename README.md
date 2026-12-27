# File_Flask — Web 文件管理器 & 在线 IDE

基于 Flask 的本地/内网文件管理可视化工具：浏览器中管理任意目录，集文件浏览、预览、压缩包、回收站、全文搜索、Git、在线 IDE、终端执行于一体，支持 PyInstaller 打包为独立可执行文件。

## 快速开始

```bash
pip install -r requirements.txt   # Flask>=2.0, Pillow>=9.0
python run.py                     # 默认 http://localhost:5001，自动打开浏览器
python run.py --port 8000         # 指定端口
python run.py --no-browser        # 不自动打开浏览器
python run.py --debug             # 调试模式（代码改动自动重载）
```

默认账号：`admin / admin123`（见 `app/config.py`）

### 远程服务器一键安装并运行

提供两个版本，均自动安装系统依赖、创建虚拟环境、生成 `.env`、后台启动服务：

**SQLite 版**（`STORE_BACKEND=sqlite`，无需数据库服务，开箱即用）：

```bash
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_sqlite.sh | bash
```

（`install.sh` 为 SQLite 版的兼容入口，与 `install_sqlite.sh` 内容一致。）

**MySQL 版**（`STORE_BACKEND=mysql`，自动安装并初始化本机 MariaDB/MySQL，创建专用库与账号；也可连接外部 MySQL）：

```bash
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_mysql.sh | bash
```

自定义端口 / 登录密码 / 安装目录 / 数据库参数：

```bash
# SQLite 版
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_sqlite.sh \
  | PORT=8080 AUTH_PASSWORD='你的密码' INSTALL_DIR=/opt/file_flask bash

# MySQL 版（不传 MYSQL_PASSWORD 时自动生成随机密码并写入 .env）
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_mysql.sh \
  | PORT=8080 MYSQL_PASSWORD='数据库密码' MYSQL_DB=file_flask bash

# MySQL 版连接已有外部 MySQL
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/install_mysql.sh \
  | MYSQL_HOST=10.0.0.10 MYSQL_USER=file_flask MYSQL_PASSWORD='数据库密码' bash
```

两个脚本都会自动选择 systemd（有权限时）或 nohup 后台运行并等待端口就绪；重复执行仅更新代码与依赖，保留 `.env` 与 `data/` 数据，遇到远端分支被强制更新时会安全重置代码并保留用户数据。国内网络下会自动探测 GitHub 加速镜像（ghproxy.net / gh-proxy.com / ghfast.top 等）用于 clone 与 fetch，镜像均不可用则回退官方；可用 `GIT_MIRROR=https://ghproxy.net/` 指定镜像、`GIT_AUTO_MIRROR=0` 关闭自动探测。PyPI 官方源不可达时会自动回退清华 / 阿里云 / 华为云镜像，也可用 `PIP_INDEX_URL` 指定源。全部选项见 `bash scripts/install_sqlite.sh --help` / `bash scripts/install_mysql.sh --help`。

**一键启动 / 重启 / 停止**（不重装依赖、不更新代码，读取 `.env` 中的 HOST/PORT，自动选择 systemd 或 nohup）：

```bash
bash scripts/start.sh                                     # 启动（已在运行则不重复启动）
bash scripts/start.sh restart                             # 重启
bash scripts/start.sh stop                                # 停止
INSTALL_DIR=/opt/file_flask bash scripts/start.sh         # 指定项目目录
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/start.sh \
  | INSTALL_DIR=/opt/file_flask bash              # 远程服务器
```

可选 `RUN_MODE=auto|systemd|nohup|foreground`、`PYTHON_BIN`、`OPEN_BROWSER=1`、`FORCE=1`，详见 `bash scripts/start.sh --help`。与 `install_*.sh` / `status.sh` 共用同一套 PID 文件与 systemd 服务名。

**检查运行状态**（Python 环境、依赖、.env、进程、端口/HTTP、SQLite/MySQL 后端、磁盘与日志）：

```bash
bash scripts/status.sh                                    # 本机项目目录
curl -fsSL --connect-timeout 10 --max-time 60 https://raw.githubusercontent.com/modefa888/File_Flask/main/scripts/status.sh \
  | INSTALL_DIR=/opt/file_flask bash              # 远程服务器
```

> 若服务暴露到公网，建议设置 `ENABLE_EXEC=false` 关闭在线命令执行能力，并修改默认账号密码。

### 存储后端（SQLite / MySQL）

统一存储库支持两套后端共存，通过环境变量或 `.env` 择一启用，默认 SQLite：

- `STORE_BACKEND=sqlite`（默认）：使用 `data/storage/store.db`（WAL 模式，无需额外服务）
- `STORE_BACKEND=mysql`：使用 MySQL / MariaDB；需 `pip install pymysql` 并配置：

```env
STORE_BACKEND=mysql
STORE_MYSQL_HOST=127.0.0.1
STORE_MYSQL_PORT=3306
STORE_MYSQL_USER=root
STORE_MYSQL_PASSWORD=你的密码
STORE_MYSQL_DB=file_flask
STORE_MYSQL_CHARSET=utf8mb4
STORE_MYSQL_AUTO_CREATE_DB=1     # 首次连接时自动建库（库不存在时）
# 走 Unix Socket 时可改填：STORE_MYSQL_UNIX_SOCKET=/var/run/mysqld/mysqld.sock
```

业务模块统一走 `app/services/common/store_db.py` 接口，切换后端无需改业务代码；
后台「在线更新」页的 store.db 快照导出 / 同步 / 备份在两种后端下均可用
（MySQL 下导出的是 SQLite `.db` 快照，同步时逐表写回 MySQL）。

后台「系统维护 → 数据源切换」页面提供可视化操作：选择目标 SQLite / MySQL、填写并测试
MySQL 连接、切换数据源，以及切换时勾选数据迁移（合并补齐 / 覆盖更新 / 整库替换）。
对应管理接口（仅管理员，切换立即生效并写回 `.env`）：

- `GET /api/adm/datasource`：当前后端、SQLite 文件与 MySQL 配置（密码只返回是否已设置）
- `POST /api/adm/datasource/test`：测试目标连通性 `{backend, mysql?}`
- `POST /api/adm/datasource/switch`：切换数据源
  `{backend: "sqlite"|"mysql", mysql?: {...}, migrate?: false, mode?: "merge", skip_cache?: false, persist?: true}`
  `migrate=true` 会先把当前数据导出快照并逐表写入目标库；失败自动回滚到原数据源。

## 功能总览

### 文件管理
- **多视图浏览**：图标 / 树 / 列表三种视图，可自由切换任意目录（含系统盘），路径自动记忆
- **预览**：文本（20MB 内可编辑）、图片、视频（分块流式播放）、音频、Markdown
- **视频缩略图**：系统 ffmpeg 抽帧生成封面，磁盘缓存（`data/.file_manager_thumbs/`）+ LRU 内存缓存，3 并发限制
- **收藏夹**：收藏目录并支持分组管理，最近文件夹快捷访问
- **文件操作**：新建 / 重命名 / 移动 / 复制等（`fileops`）
- **回收站**：删除进入回收站，支持撤销恢复、删除历史记录
- **分享链接**：生成 `/share/<token>` 下载链接
- **目录对比**：顶栏「目录对比」抽屉，选左右两个目录按相对路径对齐，复用去重的文件指纹缓存快速区分「仅左 / 仅右 / 内容不同 / 内容相同」；支持忽略小文件、在左侧文件管理打开差异文件所在位置、导出 CSV 结果
- **版本历史**：保存文件前自动留快照（内容寻址，相同内容只存一份），顶栏「版本历史」抽屉可看任意文件的版本列表、与当前内容逐行对比、一键恢复（恢复前先保住当前内容）、删除与清理；不依赖 Git
- **WebDAV**：`/dav/` 挂载点，用系统账号 HTTP Basic 认证，支持列目录、下载（含 Range 断点续传）、上传、建目录、删除、移动 / 复制；路径严格限制在数据根目录内
- **入站 WebHook**：后台「入站 WebHook」模块创建对外地址 `/hook/<token>`，外部系统（CI / 监控 / 表单）POST 即可触发定时任务 / 通知 / 刷新索引；支持 HMAC-SHA256 签名、来源 IP 白名单、调用日志；动作白名单，不执行任意命令。列表每行可「测试」调用（走真实动作链路、可编辑请求体、展示结果，不计入 hits，日志标记 test_ok/test_fail）；空状态可一键创建「刷新索引」测试 Hook
- **快捷键速查**：任意页面按 `?` 或 `Ctrl+/` 唤出，自动读取 IDE 的快捷键注册表（含用户自定义），可搜索、点击直接执行

### 压缩包
- 浏览 zip 内容、在线预览包内文件、解压、创建压缩包
- 支持**嵌套 zip** 逐层浏览
- 创建 / 解压均为后台任务，带实时进度条；保留压缩历史

### 搜索与索引
- **持久化索引**：SQLite 索引（`data/.file_manager_index.db`），后台定时扫描增量更新，支持文件名搜索
- **grep 内容搜索**：按正则在指定目录内搜索文件内容

### 开发者功能
- **在线 IDE**（`/ide`）：CodeMirror 编辑器，多标签、语法高亮
- **运行代码**（F5）：实时推送运行日志（SSE 流），30s 超时后自动转后台运行（Web 服务不被误杀），可配置 kill
- **终端**：在服务器上执行命令，内置危险命令拦截与二次确认规则（见 `app/config.py` 的 `EXEC_BLOCK_PATTERNS` / `EXEC_CONFIRM_PATTERNS`）
- **终端 AI 助手**：内置终端和 SSH 远程终端都能用中文说需求（如「查看当前ip」；SSH 里点右上角 `AI` 打开可拖动的助手面板，`Ctrl+Shift+I` 也可开关），AI 给出「风险判断 + 推荐命令 + 说明」卡片，一键执行后自动流式解读输出；危险命令照常被拦截 / 二次确认（`/api/term/ai/plan`、`/api/term/ai/analyze`）。浮层可拖动，并带历史记录列表（存 `store.db`，可回填 / 复用 / 删除 / 清空）
- **Git 集成**：status / diff / log / stage / commit / push / pull / remote / init / .gitignore 管理
- **运行环境面板**：探测系统 Python / Node 等运行时，支持一键安装到 `~/.local`（白名单方案，无需管理员）
- **端口管理**：查看端口占用并杀进程
- **定时任务**（参考青龙面板）：用 cron 表达式（`0 9 * * *`）定时执行命令，支持启停 / 立即运行 / 停止 / 超时终止，每次执行留记录并可回看完整日志（每任务保留最近 50 次）

### 在线更新
- 后台管理 →「在线更新」模块（`/admin#update`，旧地址 `/admin/update` 自动跳转），仅管理员可用
- 三个 Tab：「Git / GitHub 更新」（版本对比 + 提交列表）、「ZIP 包更新」（上传源码包覆盖）、「备份」（备份记录 + 一键回滚），执行进度面板三者共用
- 检查方式：GitHub API（能看到提交列表 / 作者 / 时间）、仅 git（`ls-remote` + `fetch`，不占 API 限额）、自动（先 API 失败回退 git）
- 私有仓库支持访问令牌：加密落库，Git 认证通过环境变量注入，不出现在命令行参数与页面回显里
- 更新流程：`git fetch` → `merge --ff-only`（可选 `reset --hard` 强制覆盖）→ 依赖文件变化时 `pip install -r requirements.txt` → 重启
- 重启方式：原地替换进程（`os.execv`，适合 `python run.py` / 打包产物）、退出进程由守护进程拉起（systemd / supervisor / pm2）、执行自定义命令、不重启
- 默认在本地有未提交改动时中止更新，需在配置里显式开启「允许强制覆盖」
- 下载 ZIP 解压安装的目录没有 `.git`（页面上显示「非 Git 仓库」）：点「初始化 Git 仓库」即可自动执行 `git init` → 关联 `origin` → `git fetch` → 强制对齐远端分支；`data/`、`.env`、虚拟环境等不在版本库内的文件不受影响
- ZIP 包更新（不依赖 Git / 外网）：直接上传源码压缩包，服务端校验后解压覆盖；自动剥掉 GitHub 包的 `repo-main/` 外层目录，跳过 `data/`、`.env`、虚拟环境、日志、`__pycache__`，之后按配置的重启方式重启
- 更新前自动备份：拉代码 / 解压覆盖之前，把当前代码整份打包成 `data/update_backup/pre_时间.zip`（不含 `data/`、日志、虚拟环境、`.git`；单文件 >30MB 跳过；保留最近 10 份），备份失败会中止更新；也可点「备份代码」随时手动备份，出问题解压该包即可回滚
- 备份 Tab：列出 `data/update_backup/` 里的全部备份（类型 / 时间 / 大小 / 文件数），可一键「恢复」到该版本、下载到本地或删除；恢复前会自动再做一份 `restore_*.zip` 快照，备份之后新增的文件不会被删除
- 服务重启期间页面自动等待恢复并刷新；上次更新结果落库，重启后仍可回看

### 其他
- 移动端适配页面（`/m`）
- JSON 结构化日志，每日轮转保留 15 天：`logs/app.log` 记录全部 INFO 及以上（含每次 HTTP 请求/响应），`logs/error.log` 只记录 ERROR / CRITICAL 与异常堆栈，方便快速排查报错；控制台 / nohup 输出在 `logs/run.log`
- PyInstaller 打包支持（`FileManager.spec`，产物在 `dist/`）

## 目录结构

```
File_Flask/
├── run.py                        # 启动入口（默认自动开浏览器）
├── file_manager.py               # 旧版单文件实现（已由 app/ 包重构替代，保留备份）
├── FileManager.spec              # PyInstaller 打包配置
├── requirements.txt
├── app/                          # 重构后的模块化应用
│   ├── __init__.py               # create_app()：注册 23 个蓝图、中间件、索引初始化
│   ├── config.py                 # 集中配置（端口 / 认证 / 执行权限 / 安全规则 / 缓存路径）
│   ├── log.py                    # JSON 请求日志 + 每日轮转
│   ├── routes/                   # 业务蓝图（22 个，按功能分 3 层）
│   │   ├── progress_stream.py    # SSE 进度推送（扁平，跨模块共用）
│   │   ├── common/               # 文件管理核心（9 个）
│   │   │   ├── pages.py           # 首页与模板装配
│   │   │   ├── auth.py            # 登录认证
│   │   │   ├── browser.py         # 目录浏览 / 上传 / 下载 / 预览
│   │   │   ├── zip.py             # 打包 / 解压（zip / tar）
│   │   │   ├── delete.py          # 回收站：删除 / 恢复 / 永久删除
│   │   │   ├── fileops.py         # 重命名 / 移动 / 复制
│   │   │   ├── index.py           # SQLite FTS5 全文索引 + 后台扫描
│   │   │   ├── shares.py          # 分享链接
│   │   │   └── archive_history.py # 操作 / 归档历史
│   │   └── ide/                  # IDE / 运行 / 集成（10 个）
│   │   │   │   ├── grep.py            # 代码 grep 搜索
│   │   │   │   ├── git.py             # Git 集成
│   │   │   │   ├── term.py            # 终端执行（WebSocket）
│   │   │   │   ├── run.py             # 运行代码（前台 / 后台 / SSE 日志）
│   │   │   │   ├── port.py            # 端口占用查询 & 释放
│   │   │   │   ├── ai.py              # AI 助手（流式 SSE）
│   │   │   │   ├── agent.py           # Agent 智能体（多步工具调用）
│   │   │   │   ├── chat_history.py    # AI 对话历史（SQLite）
│   │   │   │   ├── pip.py             # pip 包管理
│   │   │   │   └── env.py             # IDE 环境探测 / 安装
│   ├── services/                 # 无状态 / 持久化工具
│   │   ├── common/               # 文件管理底层
│   │   │   ├── safety.py          # 路径越权检查（防 ../ 逃逸）
│   │   │   ├── filecore.py        # 文件 / 目录操作底层
│   │   │   ├── indexer.py         # 全文索引构建与查询
│   │   │   ├── thumbnail.py       # ffmpeg 缩略图（信号量限 3 并发）
│   │   │   ├── trash.py           # 回收站机制
│   │   │   ├── undo.py            # 撤销操作
│   │   │   ├── archive_history.py # 归档历史
│   │   │   ├── notifications.py   # 通知中心
│   │   │   └── db.py              # SQLite 通用封装
│   │   └── ide/                  # IDE 底层
│   │   │   │   ├── portinfo.py        # 端口占用查询（ss / /proc 双源）
│   │   │   │   ├── chatdb.py          # AI 对话历史 SQLite 存储
│   │   │   │   ├── envprobe.py        # IDE 环境探测
│   │   │   │   ├── envinstall.py      # IDE 环境安装
│   │   │   │   ├── web_search.py      # 联网搜索
│   │   │   │   └── agent/             # Agent 工具集（fs / shell / editor / browser）
│   ├── templates/                # 两套模板：桌面 (index/) + 移动端 (mobile/)
│   │   ├── base.html
│   │   ├── index/                 # 桌面端模板（含 ide/ 子目录）
│   │   ├── mobile/                # 移动端模板
│   │   └── markdown_view.html     # Markdown 预览页
│   └── static/                   # 前端资源（含 vendor 本地化依赖）
├── data/                         # 运行时数据（已 gitignore）：缓存 / 索引 / 回收站 / 任务注册表
├── logs/                         # JSON 日志（每日轮转）
└── demo/                         # 演示素材
```

## 运行模块 & 端口管理

按文件扩展名调用本机解释器运行代码，实时看输出。日志与任务注册表都持久化到磁盘，**关掉浏览器、甚至重启本服务，后台程序都照常在跑**。

| 能力 | 说明 |
|---|---|
| 🧰 支持的运行时 | `py` / `js` / `mjs` / `cjs` / `sh` / `bash` / `rb` / `php` / `pl` / `lua` / `r`（找不到解释器时给出可读错误） |
| ⏱ 前台 / 后台 | 前台默认 30s 超时（`RUN_TIMEOUT` 可调，上限 `RUN_TIMEOUT_MAX`）；超时后按 `RUN_TIMEOUT_ACTION` 自动转后台（推荐，Web 服务 / 常驻程序不会被打断）或直接 kill |
| 📡 实时日志 | SSE 长连接（`/api/run/stream`）首选，`/api/run/log` 轮询兜底；日志同时写入 `data/run_logs/<task-id>.log` |
| 💾 跨重启存活 | 任务注册表在 `data/storage/.file_runner_tasks.json`；服务重启后自动「重新接管」仍存活的进程，继续跟踪日志与结束事件 |
| 🛟 EADDRINUSE 提示 | 日志里检测到 "address already in use" 时自动补一条操作指引，避免「明明上次启动成功，这次却莫名其妙秒退」的困惑 |
| 🔌 端口占用面板 | `GET /api/port/list` 列出本机监听端口 + 占用进程（pid / 进程名 / 启动命令 / 工作目录）；`POST /api/port/kill` 强制释放。信息源 `ss` 优先、`/proc/net/tcp*` 回退，兼容精简系统 |

相关端点：`/api/run/runtimes`、`POST /api/run`（前台/后台）、`/api/run/stream`、`/api/run/log`、`/api/run/tasks`、`POST /api/run/stop`、`POST /api/run/remove`、`POST /api/run/prune`。

底层实现：`app/routes/ide/run.py`、`app/routes/ide/port.py`、`app/services/ide/portinfo.py`。

> ⚠️ 该接口会在服务器所在机器上执行代码，仅应在受信任的本地 / 内网环境中使用。

## 技术要点

- **应用工厂 + 蓝图**：`create_app()` 统一装配 23 个蓝图，请求中间件记录每个 HTTP 请求的 JSON 日志（状态码、耗时）
- **threaded=True**：Flask 开发服务器多线程处理并发请求
- **三级缓存**：缩略图走 磁盘缓存 → 内存 LRU → 浏览器 HTTP 缓存；目录大小/列表缓存持久化在 `data/`
- **索引后台调度**：启动时加载索引元信息，每 30s 调度一次增量扫描，首次启动 2s 后自动全量建索引
- **安全设计**：
  - 系统关键目录（/etc /usr /boot 等）删除/改权限直接拦截
  - 路径越权拦截（`services/common/safety.py`：防 `../` 逃逸）
  - 危险命令正则拦截（关机、格式化、fork 炸弹、提权等）+ 高风险操作二次确认
  - 请求体上限 32MB；登录认证
- **打包**：PyInstaller 冻结运行时数据写到可执行文件旁的 `data/`、`logs/`，避免写入临时目录丢失

## 注意事项

- 服务默认监听 `0.0.0.0:5001`，**仅建议在本机 / 内网受信任环境使用**；若暴露公网，请修改 `app/config.py` 中的账号密码并设置 `ENABLE_EXEC = False` 关闭命令执行能力
- 视频缩略图依赖**系统完整版 ffmpeg**（IDE 自带的精简 ffmpeg 缺图片编码器会生成失败）
- `.gitignore` 已排除 `data/`、`logs/`、`build/`、`dist/`、`.venv/`
